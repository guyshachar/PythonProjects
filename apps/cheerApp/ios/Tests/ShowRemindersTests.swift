import XCTest
@testable import CheerApp

/// Two reminders per upcoming show (3 min and 30 s before); times already passed are skipped.
final class ShowRemindersTests: XCTestCase {
    func testTwoRemindersPerUpcomingShow() {
        let now = Date(timeIntervalSince1970: 2_000_000_000)
        let iso = ISO8601DateFormatter()
        func run(_ id: String, inSeconds s: Double) -> ScheduledPlay {
            ScheduledPlay(scheduleId: id, startAtUtc: iso.string(from: now.addingTimeInterval(s)),
                          play: Play(playId: "p", clientId: "c", name: "Red Heart"))
        }
        let plan = ShowReminders.plan(eventId: "e", plays: [run("past", inSeconds: -60), run("soon", inSeconds: 100),
                                                            run("later", inSeconds: 900)], lang: .en, now: now)
        XCTAssertEqual(plan.map(\.id), ["show-e-soon-30", "show-e-later-180", "show-e-later-30"])
        XCTAssertEqual(plan.map(\.fireIn), [70, 720, 870])
        XCTAssertEqual(plan[1].body, "Red Heart starts in 3 minutes. Open CheerApp and keep the screen on.")
        XCTAssertEqual(plan[2].body, "Red Heart starts in 30 seconds! Open CheerApp now.")
        let he = ShowReminders.plan(eventId: "e", plays: [run("x", inSeconds: 900)], lang: .he, now: now)
        XCTAssertTrue(he[0].body.contains("3 דקות"))
    }

    func testCapsTheNumberOfShows() {
        let now = Date(timeIntervalSince1970: 2_000_000_000)
        let iso = ISO8601DateFormatter()
        let plays = (1...40).map { i in
            ScheduledPlay(scheduleId: "s\(i)", startAtUtc: iso.string(from: now.addingTimeInterval(Double(i) * 600)),
                          play: Play(playId: "p", clientId: "c", name: "Show"))
        }
        XCTAssertEqual(ShowReminders.plan(eventId: "e", plays: plays, lang: .en, now: now).count, ShowReminders.maxShows * 2)
    }
}
