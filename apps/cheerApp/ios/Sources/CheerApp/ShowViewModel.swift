import Foundation
import os
import SwiftUI

enum SeatFeedback { case saving, recognized, notRecognized, offline }

/// Join-flow progress; ShowView maps each to a localized status line.
enum Phase: Equatable {
    case joining
    case syncing(eventName: String)
    case waiting(zoneId: String, confidenceMs: Int)
    case downloading(zoneId: String, done: Int, total: Int)
    case countdown(zoneId: String, playName: String, seconds: Int)
    case live(zoneId: String, playName: String)
    case ended(zoneId: String)
    case failed(String)
}

/// Same join flow as web/src/main.js and the Android ShowViewModel: event -> join as a user ->
/// clock sync -> zone check-in -> wait for the program -> pre-fetch assets -> one CueEngine per
/// scheduled run. The program is re-fetched every 30s, so plays scheduled, edited or removed
/// after joining are picked up.
@MainActor
final class ShowViewModel: ObservableObject {
    private static let log = Logger(subsystem: "com.guyshachar.cheerapp", category: "Show")
    private static let programPollNs: UInt64 = 5_000_000_000
    private static let programRefreshNs: UInt64 = 30_000_000_000

    static let defaultServer = (Bundle.main.object(forInfoDictionaryKey: "API_BASE_URL") as? String) ?? "http://localhost:5100"

    @Published private(set) var serverUrl: String = UserDefaults.standard.string(forKey: "serverUrl") ?? ShowViewModel.defaultServer
    @Published private(set) var target: JoinTarget?
    @Published private(set) var phase: Phase = .joining
    @Published private(set) var backgroundedWarning = false
    @Published private(set) var qrNotRecognized = false
    @Published private(set) var zoneId = "ALL"
    @Published private(set) var location: LocationResult?
    @Published private(set) var seat: SeatReport?
    @Published private(set) var seatFeedback: SeatFeedback?

    let stage = StageState()
    /// Optional fan sign-in (Auth.swift); joining works without it.
    let auth = AuthStore()

    private var runTask: Task<Void, Never>?
    private var refreshTask: Task<Void, Never>?
    private var timeSync: TimeSync?
    /// scheduleId -> (version, engine) for every scheduled run of the program.
    private var engines: [String: (version: String, engine: CueEngine)] = [:]
    private var assets: AssetStore?
    private var renderers: Renderers?
    private var reporter: LocationReporter?
    private var presence: URLSessionWebSocketTask?
    private var wasBackgrounded = false

    func updateServerUrl(_ url: String) {
        serverUrl = url.trimmingCharacters(in: .whitespacesAndNewlines)
        UserDefaults.standard.set(serverUrl, forKey: "serverUrl")
    }

    /// Client for sign-in calls (the server URL can change on the Join screen).
    var api: ApiClient { ApiClient(baseUrl: serverUrl) }

    func join(_ t: JoinTarget) {
        leave()
        target = t
        seat = t.seat
        phase = .joining
        UIApplication.shared.isIdleTimerDisabled = true
        runTask = Task { [weak self] in
            do {
                try await self?.run(t)
            } catch is CancellationError {
            } catch {
                guard let self, self.target == t else { return }
                self.phase = .failed(error.localizedDescription)
            }
        }
    }

    func retry() { if let t = target { join(t) } }

    func leave() {
        runTask?.cancel(); runTask = nil
        refreshTask?.cancel(); refreshTask = nil
        engines.values.forEach { $0.engine.stop() }
        engines.removeAll()
        timeSync?.stop(); timeSync = nil
        presence?.cancel(with: .normalClosure, reason: nil); presence = nil
        reporter?.stop(); reporter = nil
        zoneId = "ALL"
        location = nil
        seat = nil
        seatFeedback = nil
        renderers?.release(); renderers = nil
        assets?.release(); assets = nil
        stage.clear()
        target = nil
        backgroundedWarning = false
        qrNotRecognized = false
        wasBackgrounded = false
        UIApplication.shared.isIdleTimerDisabled = false
    }

    func saveSeat(_ newSeat: SeatReport?) {
        seat = newSeat
        guard let r = reporter else {
            seatFeedback = nil // reporter not started yet: the seat goes with its first report
            return
        }
        seatFeedback = .saving
        Task {
            let result = await r.setSeat(newSeat)
            if result == nil { seatFeedback = .offline }
            else if newSeat == nil { seatFeedback = nil }
            else if result?.seatRecognized == false { seatFeedback = .notRecognized }
            else { seatFeedback = .recognized }
        }
    }

    func onBackgrounded() { if !engines.isEmpty { wasBackgrounded = true } }

    func onForegrounded() {
        guard wasBackgrounded else { return }
        wasBackgrounded = false
        backgroundedWarning = true
        Task {
            try? await Task.sleep(nanoseconds: 8_000_000_000)
            backgroundedWarning = false
        }
    }

    private func run(_ t: JoinTarget) async throws {
        let api = ApiClient(baseUrl: serverUrl)
        let event = try await api.getEvent(t.eventId)
        phase = .syncing(eventName: event.name)
        openPresence(api, t.eventId)

        guard let timeURL = api.timeURL else { throw ApiError(message: "Bad server URL", status: 0) }
        let sync = TimeSync(url: timeURL)
        timeSync = sync
        try await sync.start()

        zoneId = "ALL"
        if let token = t.qrToken {
            // An unrecognized token falls back to the whole venue rather than blocking the join.
            if let r = try? await api.checkin(t.eventId, qrToken: token) { zoneId = r.zoneId } else { qrNotRecognized = true }
        }

        // Continuous location: QR + beacons + GPS (+ typed seat) fused server-side.
        let rep = LocationReporter(api: api, eventId: t.eventId, qrToken: t.qrToken, beaconUuid: event.beaconUuid) { [weak self] result in
            self?.location = result
            if let z = result.zoneId { self?.zoneId = z }
        }
        reporter = rep
        // Register with the link's user type (or the event default). Best-effort: location
        // reports would create the user anyway.
        let auth = self.auth
        Task {
            let token = await auth.accessToken(api)
            _ = try? await api.joinEvent(t.eventId, userId: rep.userId, userType: t.userType, accessToken: token)
        }
        if let s = seat { _ = await rep.setSeat(s) }
        rep.start()

        var program = try await api.getProgram(t.eventId)
        while program.plays.isEmpty {
            phase = .waiting(zoneId: zoneId, confidenceMs: Int((sync.confidenceMs ?? 0).rounded()))
            try await Task.sleep(nanoseconds: Self.programPollNs)
            program = try await api.getProgram(t.eventId)
        }

        let store = AssetStore(session: api.session, resolveUrl: api.resolveAssetUrl)
        assets = store
        var loadedPlays: [String: String?] = [:] // playId -> updatedAt whose assets are loaded
        func prepare(_ p: Program, onProgress: @escaping (Int, Int) -> Void = { _, _ in }) async throws {
            var seen = Set<String>()
            let changed = p.plays.map(\.play).filter { seen.insert($0.playId).inserted && loadedPlays[$0.playId] != .some($0.updatedAt) }
            try await store.preload(changed.flatMap { $0.namespacedAssets() }, onProgress: onProgress)
            changed.forEach { loadedPlays[$0.playId] = .some($0.updatedAt) }
        }
        try await prepare(program) { [weak self] done, total in
            guard let self else { return }
            self.phase = .downloading(zoneId: self.zoneId, done: done, total: total)
        }

        let r = Renderers(stage: stage, assets: store)
        renderers = r
        func syncEngines(_ p: Program) {
            let wanted = Dictionary(p.plays.map { ($0.scheduleId, $0) }, uniquingKeysWith: { a, _ in a })
            for (id, run) in engines where wanted[id]?.version != run.version {
                run.engine.stop()
                engines[id] = nil
            }
            for sp in p.plays where engines[sp.scheduleId] == nil {
                let engine = CueEngine(timeline: sp.timeline(), zoneId: { [weak self] in self?.zoneId ?? "ALL" },
                                       serverNow: sync.serverNow, renderers: r.all())
                engines[sp.scheduleId] = (sp.version, engine)
                engine.start()
            }
        }
        syncEngines(program)

        // Pick up plays scheduled/edited/removed after joining. A failed refresh keeps running
        // what we have.
        refreshTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: Self.programRefreshNs)
                guard !Task.isCancelled, let self, self.target == t else { return }
                do {
                    let next = try await api.getProgram(t.eventId)
                    try await prepare(next)
                    guard !Task.isCancelled else { return }
                    syncEngines(next)
                    program = next
                    Self.log.info("program refreshed: \(next.plays.count) runs, \(self.engines.count) engines")
                } catch {
                    Self.log.warning("program refresh failed: \(error.localizedDescription, privacy: .public)")
                }
            }
        }

        while !Task.isCancelled {
            phase = programPhase(program, now: sync.serverNow())
            try await Task.sleep(nanoseconds: 250_000_000)
        }
    }

    /// Live while any run is playing; otherwise counting down to the next run; else ended.
    private func programPhase(_ program: Program, now: Double) -> Phase {
        var next: (start: Double, name: String)?
        for sp in program.plays {
            let tl = sp.timeline()
            guard let start = CueScheduling.startMs(tl) else { continue }
            if now >= start && now <= CueScheduling.endMs(tl) { return .live(zoneId: zoneId, playName: sp.play.name) }
            if start > now && (next == nil || start < next!.start) { next = (start, sp.play.name) }
        }
        if let next { return .countdown(zoneId: zoneId, playName: next.name, seconds: Int(((next.start - now) / 1000).rounded(.up))) }
        return .ended(zoneId: zoneId)
    }

    /// Presence for the admin's device count only; reconnects quietly every 5s.
    private func openPresence(_ api: ApiClient, _ eventId: String) {
        guard let url = api.presenceURL(eventId) else { return }
        let ws = api.session.webSocketTask(with: url)
        presence = ws
        ws.resume()
        func listen() {
            ws.receive { [weak self] result in
                Task { @MainActor in
                    guard let self, self.presence === ws else { return }
                    switch result {
                    case .success: listen()
                    case .failure:
                        try? await Task.sleep(nanoseconds: 5_000_000_000)
                        if self.presence === ws, self.target?.eventId == eventId { self.openPresence(api, eventId) }
                    }
                }
            }
        }
        listen()
    }
}
