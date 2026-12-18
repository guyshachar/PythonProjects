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
    /// While nothing is scheduled yet; a live "program_changed" or "run_now" ends the wait sooner.
    private static let programPollNs: UInt64 = 60_000_000_000
    /// Program changes arrive over the live channel ("program_changed"); this slow re-download
    /// is only the backup for a phone whose live connection was down at the time.
    private static let programRefreshNs: UInt64 = 300_000_000_000
    /// A crowd re-downloads a changed program spread over 3 s, not all at once.
    private static let programChangedSpreadNs: UInt64 = 3_000_000_000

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
    /// The fan's own limits on what this phone does (ActionPermissions.swift).
    let permissions = ActionPermissions()
    private var joinedUserId: String?
    /// "Run now" plays pushed over the live channel (the program endpoint is edge-cached, so a
    /// refresh could see them up to ~40 s late); merged into every program until they're over.
    private var pushedRuns: [ScheduledPlay] = []
    private var pushedVersion = 0
    /// Bumped by each live "program_changed"; programV is its version, used as a cache key.
    private var programChangedCount = 0
    private var programV: Int64?
    private var onPushed: (() -> Void)?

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

    private func scheduleReminders(_ t: JoinTarget, _ program: Program) {
        var link = "cheerapp://join?event=\(t.eventId.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? t.eventId)"
        if let q = t.qrToken { link += "&qr=\(q.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? q)" }
        let lang = Lang(rawValue: UserDefaults.standard.string(forKey: "lang") ?? "") ?? .deviceDefault
        ShowReminders.shared.schedule(eventId: t.eventId, joinLink: link, plays: program.plays, lang: lang)
    }

    /// Skip cues of a type the fan switched off.
    /// Show each effect's hint (if any) over the stage while it runs.
    private static func hinted(_ renderers: [String: CueRenderer], on stage: StageState) -> [String: CueRenderer] {
        renderers.mapValues { render in { cue in
            let cancel = render(cue)
            guard let hint = cue.hint, !hint.isEmpty else { return cancel }
            let token = stage.showHint(hint, forMs: max(1500, cue.durationMs))
            return { stage.clearHint(token); cancel?() }
        } }
    }

    private static func gated(_ renderers: [String: CueRenderer], by perms: ActionPermissions) -> [String: CueRenderer] {
        renderers.mapValues { render in { [weak perms] cue in
            guard let perms else { return render(cue) }
            guard perms.shouldRun(cue.type), let cancel = render(cue) else { return nil }
            return perms.track(cue.type, durationMs: Int(cue.durationMs), cancel)
        } }
    }

    /// The fan changed what their phone may do: tell the server (rejoin is idempotent).
    func permissionsChanged() {
        guard let t = target, let userId = joinedUserId else { return }
        let api = self.api, auth = self.auth, allowed = permissions.list
        Task {
            let token = await auth.accessToken(api)
            _ = try? await api.joinEvent(t.eventId, userId: userId, userType: nil, accessToken: token, allowedEffectTypes: allowed)
        }
    }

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

    /// Playing a catalog play on this phone alone (no event).
    var isSolo: Bool { target?.soloPlayId != nil }
    private var soloAgain: (() -> Void)?
    func playAgain() { soloAgain?() }

    func playSolo(_ playId: String) { join(JoinTarget(eventId: "solo", soloPlayId: playId)) }

    private func runSolo(playId: String) async throws {
        let api = ApiClient(baseUrl: serverUrl)
        let play = try await api.catalogPlay(playId)
        phase = .syncing(eventName: play.name)
        guard let timeURL = api.timeURL else { throw ApiError(message: "Bad server URL", status: 0) }
        let sync = TimeSync(url: timeURL)
        timeSync = sync
        try await sync.start()
        zoneId = "*"
        let store = AssetStore(session: api.session, resolveUrl: api.resolveAssetUrl)
        assets = store
        try await store.preload(play.namespacedAssets()) { [weak self] done, total in
            self?.phase = .downloading(zoneId: "*", done: done, total: total)
        }
        let r = Renderers(stage: stage, assets: store)
        permissions.onMuteChange = { [weak store] on in store?.setMuted(on) }
        renderers = r
        var runNo = 0
        var program = Program(eventId: "solo", plays: [])
        let start = { [weak self] in
            guard let self else { return }
            self.engines.values.forEach { $0.engine.stop() }
            self.engines.removeAll()
            self.stage.clear()
            runNo += 1
            let sp = ScheduledPlay(scheduleId: "solo-\(runNo)", startAtUtc: ISOTime.string(epochMs: sync.serverNow() + 3000), play: play)
            program = Program(eventId: "solo", plays: [sp])
            let engine = CueEngine(timeline: sp.timeline(), zoneId: { "*" }, serverNow: sync.serverNow,
                                   renderers: Self.gated(Self.hinted(r.all(), on: self.stage), by: self.permissions))
            self.engines[sp.scheduleId] = (sp.version, engine)
            engine.start()
        }
        soloAgain = start
        start()
        while !Task.isCancelled {
            phase = programPhase(program, now: sync.serverNow())
            try await Task.sleep(nanoseconds: 250_000_000)
        }
    }

    func leave() {
        if let t = target, let userId = joinedUserId {
            let api = self.api
            Task.detached { await api.leaveEvent(t.eventId, userId: userId) }
        }
        joinedUserId = nil
        soloAgain = nil
        pushedRuns.removeAll()
        onPushed = nil
        if let t = target { ShowReminders.shared.cancel(eventId: t.eventId) }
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
        if let playId = t.soloPlayId { return try await runSolo(playId: playId) }
        let api = ApiClient(baseUrl: serverUrl)
        let event = try await api.getEvent(t.eventId)
        phase = .syncing(eventName: event.name)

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
        let allowed = permissions.list
        joinedUserId = rep.userId
        openPresence(api, t.eventId)
        Task {
            let token = await auth.accessToken(api)
            _ = try? await api.joinEvent(t.eventId, userId: rep.userId, userType: t.userType, accessToken: token,
                                         allowedEffectTypes: allowed)
        }
        if let s = seat { _ = await rep.setSeat(s) }
        rep.start()

        ShowReminders.shared.requestPermission()
        var program = merged(try await api.getProgram(t.eventId))
        scheduleReminders(t, program)
        while program.plays.isEmpty {
            phase = .waiting(zoneId: zoneId, confidenceMs: Int((sync.confidenceMs ?? 0).rounded()))
            // Check once a minute, but a pushed "run now" or "program_changed" ends the wait at once.
            let seen = pushedVersion, changed = programChangedCount
            for _ in 0..<240 where pushedVersion == seen && programChangedCount == changed {
                try await Task.sleep(nanoseconds: Self.programPollNs / 240)
            }
            program = merged(pushedVersion != seen ? program : try await api.getProgram(t.eventId, v: programV))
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
        permissions.onMuteChange = { [weak store] on in store?.setMuted(on) }
        renderers = r
        func syncEngines(_ p: Program) {
            let wanted = Dictionary(p.plays.map { ($0.scheduleId, $0) }, uniquingKeysWith: { a, _ in a })
            for (id, run) in engines where wanted[id]?.version != run.version {
                run.engine.stop()
                engines[id] = nil
            }
            for sp in p.plays where engines[sp.scheduleId] == nil {
                let engine = CueEngine(timeline: sp.timeline(), zoneId: { [weak self] in self?.zoneId ?? "ALL" },
                                       serverNow: sync.serverNow, renderers: Self.gated(Self.hinted(r.all(), on: stage), by: permissions))
                engines[sp.scheduleId] = (sp.version, engine)
                engine.start()
            }
        }
        syncEngines(program)
        onPushed = { [weak self] in
            Task { @MainActor in
                guard let self, self.target == t else { return }
                let next = self.merged(program)
                try? await prepare(next)
                syncEngines(next)
                program = next
            }
        }

        // Pick up plays scheduled/edited/removed after joining. A failed refresh keeps running
        // what we have.
        refreshTask = Task { [weak self] in
            while !Task.isCancelled {
                // Wake on a live "program_changed", else every 5-6 min (random, so phones don't
                // refresh in lockstep).
                let changed = self?.programChangedCount ?? 0
                let backupNs = Self.programRefreshNs + UInt64.random(in: 0...60_000_000_000)
                var waitedNs: UInt64 = 0
                while waitedNs < backupNs, !Task.isCancelled, (self?.programChangedCount ?? changed) == changed {
                    try? await Task.sleep(nanoseconds: 500_000_000)
                    waitedNs += 500_000_000
                }
                guard !Task.isCancelled, let self, self.target == t else { return }
                if self.programChangedCount != changed {
                    try? await Task.sleep(nanoseconds: UInt64.random(in: 0...Self.programChangedSpreadNs))
                }
                do {
                    let next = self.merged(try await api.getProgram(t.eventId, v: self.programV))
                    try await prepare(next)
                    guard !Task.isCancelled else { return }
                    syncEngines(next)
                    if next != program { scheduleReminders(t, next) }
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

    private func merged(_ p: Program) -> Program {
        let known = Set(p.plays.map(\.scheduleId))
        let cutoff = Date().timeIntervalSince1970 * 1000 - 5 * 60_000
        let extra = pushedRuns.filter { !known.contains($0.scheduleId) && (ISOTime.epochMs($0.startAtUtc) ?? 0) > cutoff }
        guard !extra.isEmpty else { return p }
        let plays = (p.plays + extra).sorted { (ISOTime.epochMs($0.startAtUtc) ?? 0) < (ISOTime.epochMs($1.startAtUtc) ?? 0) }
        return Program(eventId: p.eventId, plays: plays)
    }

    private struct LiveMessage: Decodable {
        let type: String
        var v: Int64?
        var leadSeconds: Int?
        var scheduledPlay: ScheduledPlay?
    }

    /// A message on the live channel: "run_now" adds the play at once and notifies the fan.
    private func handleLive(_ text: String) {
        guard let data = text.data(using: .utf8), let msg = try? JSONDecoder().decode(LiveMessage.self, from: data) else { return }
        if msg.type == "program_changed" {
            programV = msg.v
            programChangedCount += 1
            return
        }
        guard msg.type == "run_now", let sp = msg.scheduledPlay, let t = target else { return }
        guard !pushedRuns.contains(where: { $0.scheduleId == sp.scheduleId }) else { return }
        pushedRuns.append(sp)
        pushedVersion += 1
        let lang = Lang(rawValue: UserDefaults.standard.string(forKey: "lang") ?? "") ?? .deviceDefault
        ShowReminders.shared.notifyNow(id: "runnow-\(sp.scheduleId)", title: sp.play.name,
                                       body: lang.t("run_now_notice", sp.play.name, msg.leadSeconds ?? 10),
                                       joinLink: "cheerapp://join?event=\(t.eventId)")
        onPushed?()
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
        guard let url = api.presenceURL(eventId, userId: joinedUserId) else { return }
        let ws = api.session.webSocketTask(with: url)
        presence = ws
        ws.resume()
        func listen() {
            ws.receive { [weak self] result in
                Task { @MainActor in
                    guard let self, self.presence === ws else { return }
                    switch result {
                    case .success(let message):
                        if case .string(let text) = message { self.handleLive(text) }
                        listen()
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
