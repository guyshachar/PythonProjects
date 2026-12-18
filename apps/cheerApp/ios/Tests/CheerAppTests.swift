import XCTest
import SwiftUI
@testable import CheerApp

final class JoinLinkTests: XCTestCase {
    func testWebJoinUrl() {
        let t = JoinLink.parse("https://x.example/index.html?event=heart_demo&qr=tok123")
        XCTAssertEqual(t, JoinTarget(eventId: "heart_demo", qrToken: "tok123"))
    }

    func testAppLinkWithSeatAndUserType() {
        let t = JoinLink.parse("cheerapp://join?event=e1&gate=G2&section=A&row=3&seat=7&userType=supporters")
        XCTAssertEqual(t?.seat, SeatReport(section: "A", row: "3", seat: "7", gate: "G2"))
        XCTAssertEqual(t?.userType, "supporters")
        XCTAssertNil(t?.qrToken)
    }

    func testUnknownUserTypeIgnoredAndMissingEventRejected() {
        XCTAssertNil(JoinLink.parse("cheerapp://join?event=e1&userType=vip")?.userType)
        XCTAssertNil(JoinLink.parse("cheerapp://join?qr=abc"))
        XCTAssertNil(JoinLink.parse("not a link"))
    }

    func testPercentDecoding() {
        XCTAssertEqual(JoinLink.parse("https://h/?event=a%20b&section=North%2FEast&row=1&seat=2")?.seat?.section, "North/East")
    }
}

final class OffsetMathTests: XCTestCase {
    func testSymmetricRoundTrip() {
        let s = OffsetMath.sample(t0: 1000, t1: 1550, t2: 1560, t3: 1110)
        XCTAssertEqual(s.delayMs, 100)
        XCTAssertEqual(s.offsetMs, 500)
    }

    func testMedianOfLowestDelay() throws {
        let samples = (0..<8).map { TimeSample(delayMs: Double($0 * 10), offsetMs: Double(100 + $0)) }
        let e = try OffsetMath.estimate(samples)
        // keep 6 lowest delays (offsets 100...105) -> median 102.5
        XCTAssertEqual(e.offsetMs, 102.5)
        XCTAssertEqual(e.confidenceMs, 0)
    }

    func testTooFewSamplesThrows() {
        XCTAssertThrowsError(try OffsetMath.estimate([TimeSample(delayMs: 1, offsetMs: 1)]))
    }
}

final class CueSchedulingTests: XCTestCase {
    func testDecide() {
        XCTAssertEqual(CueScheduling.decide(msUntil: 5000), .coarseWait)
        XCTAssertEqual(CueScheduling.decide(msUntil: 100), .fine)
        XCTAssertEqual(CueScheduling.decide(msUntil: -1000), .fine)
        XCTAssertEqual(CueScheduling.decide(msUntil: -2000), .drop)
    }

    func testPlanSortsAndEndMs() {
        let cues = [cue("b", 500, 100, ["ALL"]), cue("a", 0, 1000, ["r01-s01"])]
        let tl = Timeline(startAtUtc: "2026-12-17T10:00:00Z", cues: cues)
        let start = ISOTime.epochMs("2026-12-17T10:00:00Z")!
        XCTAssertEqual(CueScheduling.planAll(tl).map(\.cue.id), ["a", "b"])
        XCTAssertEqual(CueScheduling.endMs(tl), start + 1000)
        XCTAssertTrue(CueScheduling.inScope(cues[0], zoneId: "x"))
        XCTAssertFalse(CueScheduling.inScope(cues[1], zoneId: "x"))
    }

    func testIsoWithMicroseconds() {
        XCTAssertEqual(ISOTime.epochMs("2026-12-17T10:00:00.123456+00:00"), ISOTime.epochMs("2026-12-17T10:00:00.123Z"))
    }

    private func cue(_ id: String, _ off: Int64, _ dur: Int64, _ zones: [String]) -> Cue {
        Cue(id: id, offsetMs: off, durationMs: dur, type: "screen_paint", params: ["hex": .string("#ff0000")], zones: zones)
    }
}

final class ProgramTests: XCTestCase {
    let json = """
    {"eventId":"heart_demo","plays":[{"scheduleId":"sch_1","startAtUtc":"2026-12-17T10:00:00Z",
     "play":{"schemaVersion":"v2","playId":"play_red_heart","clientId":"c1","name":"Red Heart","updatedAt":"2026-12-17T09:00:00.5Z",
       "assets":[{"assetId":"pic","type":"image","url":"http://localhost:5100/assets/p.png"}],
       "actions":[{"id":"a1","offsetMs":0,"durationMs":1000,"type":"photo","params":{"assetId":"pic"},"zones":["ALL"]},
                  {"id":"a2","offsetMs":1000,"durationMs":500,"type":"flash","params":{"frequencyHz":8},"zones":["r01-s01"]}]}}]}
    """

    func testDecodeAndNamespace() throws {
        let p = try JSONDecoder().decode(Program.self, from: Data(json.utf8))
        XCTAssertEqual(p.plays.count, 1)
        let sp = p.plays[0]
        XCTAssertEqual(sp.play.namespacedAssets().first?.assetId, "play_red_heart/pic")
        XCTAssertEqual(sp.timeline().cues.first?.assetId, "play_red_heart/pic")
        XCTAssertEqual(sp.timeline().cues[1].frequencyHz, 8)
        XCTAssertEqual(sp.version, "2026-12-17T09:00:00.5Z|2026-12-17T10:00:00Z")
    }

    func testAssetUrlRewrittenToServer() {
        let api = ApiClient(baseUrl: "http://192.168.1.5:5100/")
        XCTAssertEqual(api.resolveAssetUrl("http://localhost:5100/assets/p.png")?.absoluteString, "http://192.168.1.5:5100/assets/p.png")
        XCTAssertEqual(api.resolveAssetUrl("https://cdn.example/x.mp4")?.absoluteString, "https://cdn.example/x.mp4")
        XCTAssertEqual(api.presenceURL("e 1", userId: nil)?.absoluteString, "ws://192.168.1.5:5100/events/e%201/live?role=fan")
        XCTAssertEqual(api.presenceURL("e 1", userId: "ios_ab12")?.absoluteString,
                       "ws://192.168.1.5:5100/events/e%201/live?role=fan&userId=ios_ab12")
    }

    func testPlayReadsEffectsWithHintsAndOldActionsName() throws {
        let effect = ##"{"id":"w","offsetMs":0,"durationMs":3000,"type":"screen_paint","params":{"hex":"#00FF00"},"zones":["ALL"],"hint":"Raise your phone!"}"##
        let new = try JSONDecoder().decode(Play.self, from: Data(("{\"playId\":\"p\",\"clientId\":\"c\",\"name\":\"N\",\"effects\":[" + effect + "]}").utf8))
        XCTAssertEqual(new.effects.first?.hint, "Raise your phone!")
        let old = try JSONDecoder().decode(Play.self, from: Data(("{\"playId\":\"p\",\"clientId\":\"c\",\"name\":\"N\",\"actions\":[" + effect + "]}").utf8))
        XCTAssertEqual(old.effects.count, 1)
        let roundTrip = try JSONDecoder().decode(Play.self, from: JSONEncoder().encode(new))
        XCTAssertEqual(roundTrip, new)
    }

    func testHexColor() {
        XCTAssertNotNil(Color(hex: "#FF0000"))
        XCTAssertNotNil(Color(hex: "00ff0080"))
        XCTAssertNil(Color(hex: "red"))
    }

    func testClockCheckIgnoresMuchNoisierEstimate() {
        let held = OffsetEstimate(offsetMs: 10, confidenceMs: 40)
        XCTAssertTrue(OffsetMath.accept(newConfidenceMs: 70, current: held, currentAgeMs: 60_000))
        XCTAssertFalse(OffsetMath.accept(newConfidenceMs: 200, current: held, currentAgeMs: 60_000))
        XCTAssertTrue(OffsetMath.accept(newConfidenceMs: 200, current: held, currentAgeMs: 20 * 60_000))  // too old: take it
        XCTAssertTrue(OffsetMath.accept(newConfidenceMs: 500, current: nil, currentAgeMs: 0))
        XCTAssertNoThrow(try OffsetMath.estimate((0..<2).map { _ in TimeSample(delayMs: 30, offsetMs: 5) }, expected: 4))
    }

    func testLocationSignatureIgnoresJitterButNotMoves() {
        let a = GpsReport(lat: 32.10001, lng: 34.80001, accuracyM: 12)
        let jitter = GpsReport(lat: 32.10003, lng: 34.80002, accuracyM: 14)
        let moved = GpsReport(lat: 32.1009, lng: 34.8001, accuracyM: 12)
        let b1 = BeaconReport(uuid: "u", major: 3, minor: nil, rssi: -60), b2 = BeaconReport(uuid: "u", major: 4, minor: nil, rssi: -70)
        let base = LocationSignature(qrToken: nil, seat: nil, clearSeat: false, gps: a, beacons: [b1, b2])
        XCTAssertEqual(base, LocationSignature(qrToken: nil, seat: nil, clearSeat: false, gps: jitter,
                                               beacons: [BeaconReport(uuid: "u", major: 3, minor: nil, rssi: -58), b2]))
        XCTAssertNotEqual(base, LocationSignature(qrToken: nil, seat: nil, clearSeat: false, gps: moved, beacons: [b1, b2]))
        XCTAssertNotEqual(base, LocationSignature(qrToken: nil, seat: nil, clearSeat: false, gps: a, beacons: [b2, b1]))
        XCTAssertNotEqual(base, LocationSignature(qrToken: nil, seat: SeatReport(section: "A", row: "1", seat: "2"), clearSeat: false, gps: a, beacons: [b1, b2]))
    }
}

@MainActor
final class QuickSwitchTests: XCTestCase {
    override func tearDown() async throws {
        let p = ActionPermissions()
        p.setMuted(false)
        p.setScreenOff(false)
    }

    func testScreenOffStopsRunningScreenEffectsButNotSound() {
        let p = ActionPermissions()
        p.setScreenOff(false)
        var paintStopped = false, audioStopped = false
        _ = p.track("screen_paint", durationMs: 5000) { paintStopped = true }
        _ = p.track("audio", durationMs: 5000) { audioStopped = true }
        p.setScreenOff(true)
        XCTAssertTrue(paintStopped)
        XCTAssertFalse(audioStopped)
        XCTAssertFalse(p.shouldRun("flash"))
        XCTAssertTrue(p.shouldRun("audio"))
        p.setScreenOff(false)
        XCTAssertTrue(p.shouldRun("flash"))
    }

    func testMuteIsRememberedAndReported() {
        let p = ActionPermissions()
        var reported: Bool?
        p.onMuteChange = { reported = $0 }
        p.setMuted(true)
        XCTAssertEqual(reported, true)
        XCTAssertTrue(ActionPermissions().muted) // a new screen reads the saved choice
    }
}

final class SoloPlayTests: XCTestCase {
    func testPlayingAloneShowsEveryEffectWhateverItsSeats() {
        let seatOnly = Cue(id: "a", offsetMs: 0, durationMs: 1000, type: "screen_paint", params: [:], zones: ["r01-s01"])
        XCTAssertTrue(CueScheduling.inScope(seatOnly, zoneId: "*"))
        XCTAssertFalse(CueScheduling.inScope(seatOnly, zoneId: "ALL"))
    }

    func testPlayLinksOpenASoloPlay() {
        XCTAssertEqual(JoinLink.parse("cheerapp://play?id=play_live_demo")?.soloPlayId, "play_live_demo")
        XCTAssertEqual(JoinLink.parse("https://api-cheerapp.refereex.com/web/index.html?play=p1")?.soloPlayId, "p1")
        XCTAssertNil(JoinLink.parse("cheerapp://join?event=e1")?.soloPlayId)
    }
}
