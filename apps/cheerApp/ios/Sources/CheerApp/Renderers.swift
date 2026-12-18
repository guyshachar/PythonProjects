import AVFoundation
import SwiftUI
import UIKit

/// What the full-screen stage shows right now. Each screen cue takes a token; its own timeout
/// only resets the stage if no later cue has taken over since, so overlapping cues don't
/// clobber each other.
@MainActor
final class StageState: ObservableObject {
    @Published var background: Color = .black
    @Published var image: UIImage?
    @Published var videoPlayer: AVPlayer?
    @Published var hint: String?
    private var token = 0
    private var hintToken = 0

    /// Caption over the stage; the newest hint wins and each only clears itself.
    func showHint(_ text: String, forMs ms: Int64) -> Int {
        hintToken += 1
        let mine = hintToken
        hint = text
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(Int(ms))) { [weak self] in self?.clearHint(mine) }
        return mine
    }

    func clearHint(_ t: Int) { if t == hintToken { hint = nil } }

    func take() -> Int { token += 1; return token }
    func resetIf(_ t: Int) { if t == token { clear() } }
    func clear() {
        hint = nil
        background = .black
        image = nil
        videoPlayer = nil
    }
}

/// Builds the per-type renderers for one event. Main thread only.
@MainActor
final class Renderers {
    private let stage: StageState
    private let assets: AssetStore
    private let torch = Torch()

    init(stage: StageState, assets: AssetStore) {
        self.stage = stage
        self.assets = assets
    }

    func all() -> [String: CueRenderer] {
        [
            "flash": { [weak self] in self?.flash($0) },
            "screen_paint": { [weak self] in self?.color($0) },
            "photo": { [weak self] in self?.image($0) },
            "video": { [weak self] in self?.video($0) },
            "audio": { [weak self] in self?.audio($0) },
        ]
    }

    func release() { torch.set(false) }

    /// Real camera LED where the phone has one (the platform edge over web's screen strobe);
    /// falls back to a white/black screen strobe without one.
    private func flash(_ cue: Cue) -> () -> Void {
        let halfPeriod = max(0.025, 1.0 / cue.frequencyHz / 2)
        let endAt = Date().addingTimeInterval(Double(cue.durationMs) / 1000)
        let useTorch = torch.available
        let t = stage.take()
        var on = false
        let timer = Timer(timeInterval: halfPeriod, repeats: true) { [weak self] timer in
            MainActor.assumeIsolated {
                guard let self else { timer.invalidate(); return }
                on.toggle()
                let done = Date() >= endAt
                if done { on = false }
                if useTorch { self.torch.set(on) } else { self.stage.background = on ? .white : .black }
                if done {
                    timer.invalidate()
                    if !useTorch { self.stage.resetIf(t) }
                }
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        timer.fire()
        return { [weak self] in
            timer.invalidate()
            if useTorch { self?.torch.set(false) } else { self?.stage.resetIf(t) }
        }
    }

    private func color(_ cue: Cue) -> () -> Void {
        let t = stage.take()
        stage.clear()
        stage.background = Color(hex: cue.hex) ?? .black
        return resetAfter(cue, t)
    }

    private func image(_ cue: Cue) -> (() -> Void)? {
        guard let id = cue.assetId, let img = assets.image(id) else { return nil }
        let t = stage.take()
        stage.clear()
        stage.image = img
        return resetAfter(cue, t)
    }

    private func video(_ cue: Cue) -> (() -> Void)? {
        guard let id = cue.assetId, let player = assets.player(id) else { return nil }
        let t = stage.take()
        stage.clear()
        stage.videoPlayer = player
        play(player, cue)
        let stop = DispatchWorkItem { [weak self] in
            player.pause()
            self?.stage.resetIf(t)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(Int(cue.durationMs)), execute: stop)
        return {
            stop.cancel()
            stop.perform()
        }
    }

    private func audio(_ cue: Cue) -> (() -> Void)? {
        guard let id = cue.assetId, let player = assets.player(id) else { return nil }
        play(player, cue)
        let stop = DispatchWorkItem { player.pause() }
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(Int(cue.durationMs)), execute: stop)
        return {
            stop.cancel()
            player.pause()
        }
    }

    private func play(_ player: AVPlayer, _ cue: Cue) {
        if let v = cue.volume { player.volume = v }
        player.isMuted = UserDefaults.standard.bool(forKey: ActionPermissions.mutedKey) // the fan's Mute switch
        player.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero)
        player.play()
    }

    private func resetAfter(_ cue: Cue, _ t: Int) -> () -> Void {
        let reset = DispatchWorkItem { [weak self] in self?.stage.resetIf(t) }
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(Int(cue.durationMs)), execute: reset)
        return { [weak self] in
            reset.cancel()
            self?.stage.resetIf(t)
        }
    }
}

/// Camera LED via AVCaptureDevice torch mode - no camera permission needed.
@MainActor
final class Torch {
    private let device = AVCaptureDevice.default(for: .video)

    var available: Bool { device?.hasTorch == true && device?.isTorchAvailable == true }

    func set(_ on: Bool) {
        guard let device, device.hasTorch else { return }
        do {
            try device.lockForConfiguration()
            if on { try device.setTorchModeOn(level: AVCaptureDevice.maxAvailableTorchLevel) } else { device.torchMode = .off }
            device.unlockForConfiguration()
        } catch {}
    }
}

extension Color {
    /// "#RRGGBB" or "#RRGGBBAA" (also without '#').
    init?(hex: String?) {
        guard var s = hex?.trimmingCharacters(in: .whitespaces) else { return nil }
        if s.hasPrefix("#") { s.removeFirst() }
        guard s.count == 6 || s.count == 8, let v = UInt64(s, radix: 16) else { return nil }
        let r, g, b, a: Double
        if s.count == 6 {
            r = Double((v >> 16) & 0xFF) / 255; g = Double((v >> 8) & 0xFF) / 255; b = Double(v & 0xFF) / 255; a = 1
        } else {
            r = Double((v >> 24) & 0xFF) / 255; g = Double((v >> 16) & 0xFF) / 255; b = Double((v >> 8) & 0xFF) / 255; a = Double(v & 0xFF) / 255
        }
        self.init(.sRGB, red: r, green: g, blue: b, opacity: a)
    }
}
