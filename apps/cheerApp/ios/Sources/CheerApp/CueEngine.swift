import Foundation
import os

struct PlannedCue: Equatable { let cue: Cue; let targetServerMs: Double }

enum Decision: Equatable { case coarseWait, fine, drop }

/// Pure scheduling rules, shared in spirit with web/src/cueEngine.js and the Android CueEngine
/// (docs/SYNC_DESIGN.md §3, §6).
enum CueScheduling {
    static let coarseLeadMs = 1500.0   // switch from a cheap sleep to the fine loop this far out
    static let catchUpGraceMs = 1500.0 // fire a just-missed cue instead of skipping it
    static let spinWindowMs = 3.0      // final stretch is spun, not slept: sleep overshoots by ms

    /// Is the cue for a fan currently in zoneId? Checked at fire time (zones can change mid-show).
    /// zoneId "*" = playing on this phone alone: every effect, whatever seats it's for.
    static func inScope(_ cue: Cue, zoneId: String) -> Bool { zoneId == "*" || cue.zones.contains("ALL") || cue.zones.contains(zoneId) }

    /// Every cue, sorted by fire time; zone scope is applied at fire time via inScope.
    static func planAll(_ t: Timeline) -> [PlannedCue] {
        guard let start = ISOTime.epochMs(t.startAtUtc) else { return [] }
        return t.cues.map { PlannedCue(cue: $0, targetServerMs: start + Double($0.offsetMs)) }
            .sorted { $0.targetServerMs < $1.targetServerMs }
    }

    static func decide(msUntil: Double) -> Decision {
        if msUntil > coarseLeadMs { return .coarseWait }
        if msUntil < -catchUpGraceMs { return .drop }
        return .fine
    }

    static func startMs(_ t: Timeline) -> Double? { ISOTime.epochMs(t.startAtUtc) }

    /// End of the run in server-time ms: the latest cue's offset + duration.
    static func endMs(_ t: Timeline) -> Double {
        let start = ISOTime.epochMs(t.startAtUtc) ?? 0
        return start + Double(t.cues.map { $0.offsetMs + $0.durationMs }.max() ?? 0)
    }
}

/// Renders one cue type on the main thread. May return a cancel closure so stop() can cut it off.
typealias CueRenderer = @MainActor (Cue) -> (() -> Void)?

/// Two-stage scheduler: Task.sleep while far out (re-evaluated each wake, so a mid-wait clock
/// resync self-corrects), then a short sleep + spin for the final few ms. Every pending cue
/// re-reads serverNow() each iteration, never a cached local target.
final class CueEngine: @unchecked Sendable {
    private static let log = Logger(subsystem: "com.guyshachar.cheerapp", category: "CueEngine")

    private let pending: [PlannedCue]
    private let zoneId: @MainActor () -> String
    private let serverNow: () -> Double
    private let renderers: [String: CueRenderer]
    private var task: Task<Void, Never>?
    @MainActor private var active: [UUID: () -> Void] = [:]

    init(timeline: Timeline, zoneId: @escaping @MainActor () -> String, serverNow: @escaping () -> Double, renderers: [String: CueRenderer]) {
        pending = CueScheduling.planAll(timeline)
        self.zoneId = zoneId
        self.serverNow = serverNow
        self.renderers = renderers
    }

    func start() {
        task = Task.detached(priority: .userInitiated) { [self] in
            for planned in pending {
                await runOne(planned)
                if Task.isCancelled { return }
            }
        }
    }

    @MainActor func stop() {
        task?.cancel()
        task = nil
        active.values.forEach { $0() }
        active.removeAll()
    }

    private func runOne(_ planned: PlannedCue) async {
        while !Task.isCancelled {
            let msUntil = planned.targetServerMs - serverNow()
            switch CueScheduling.decide(msUntil: msUntil) {
            case .coarseWait:
                try? await Task.sleep(nanoseconds: UInt64(max(1, msUntil - CueScheduling.coarseLeadMs) * 1_000_000))
            case .drop:
                return
            case .fine:
                if msUntil > CueScheduling.spinWindowMs {
                    try? await Task.sleep(nanoseconds: UInt64(max(1, msUntil - CueScheduling.spinWindowMs) * 1_000_000))
                } else {
                    while serverNow() < planned.targetServerMs { }
                    if Task.isCancelled { return }
                    await fire(planned.cue)
                    return
                }
            }
        }
    }

    @MainActor private func fire(_ cue: Cue) {
        guard CueScheduling.inScope(cue, zoneId: zoneId()) else { return }
        guard let renderer = renderers[cue.type] else {
            Self.log.warning("no renderer for cue type \(cue.type, privacy: .public) (\(cue.id, privacy: .public))")
            return
        }
        guard let cancel = renderer(cue) else { return }
        let key = UUID()
        active[key] = cancel
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(Int(cue.durationMs) + 50)) { [weak self] in
            self?.active[key] = nil
        }
    }
}
