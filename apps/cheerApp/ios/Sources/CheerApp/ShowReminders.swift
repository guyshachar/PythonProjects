import Foundation
import UserNotifications

/// Reminders before each show of the event the fan joined: 3 minutes and 30 seconds before
/// every scheduled play. Scheduled on the phone from the program (re-done whenever it's
/// refreshed), so they fire even if the app is closed; tapping one opens the app and rejoins
/// the event. Leaving the event cancels them.
@MainActor
final class ShowReminders: NSObject, UNUserNotificationCenterDelegate {
    static let shared = ShowReminders()
    nonisolated static let leads: [(seconds: Double, key: String)] = [(180, "reminder_3min"), (30, "reminder_30s")]
    /// iOS keeps at most 64 pending notifications per app; stay well under.
    nonisolated static let maxShows = 12

    /// Called with the join link when a reminder is tapped.
    var onOpen: ((String) -> Void)?
    private let center = UNUserNotificationCenter.current()

    func install() { center.delegate = self }

    func requestPermission() {
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    struct Planned: Equatable {
        let id: String
        let fireIn: TimeInterval
        let title: String
        let body: String
    }

    /// The reminders for these plays: two per upcoming show, skipping times already passed.
    nonisolated static func plan(eventId: String, plays: [ScheduledPlay], lang: Lang, now: Date) -> [Planned] {
        var out: [Planned] = []
        var shows = 0
        for sp in plays {
            guard shows < maxShows, let ms = ISOTime.epochMs(sp.startAtUtc) else { continue }
            let start = Date(timeIntervalSince1970: ms / 1000)
            guard start.timeIntervalSince(now) > 0 else { continue }
            var any = false
            for lead in leads {
                let fireIn = start.addingTimeInterval(-lead.seconds).timeIntervalSince(now)
                guard fireIn > 0 else { continue }
                any = true
                out.append(Planned(id: "show-\(eventId)-\(sp.scheduleId)-\(Int(lead.seconds))", fireIn: fireIn,
                                   title: sp.play.name, body: lang.t(lead.key, sp.play.name)))
            }
            if any { shows += 1 }
        }
        return out
    }

    /// Replace this event's reminders with ones for the program's upcoming plays.
    func schedule(eventId: String, joinLink: String, plays: [ScheduledPlay], lang: Lang, now: Date = Date()) {
        let prefix = "show-\(eventId)-"
        let planned = Self.plan(eventId: eventId, plays: plays, lang: lang, now: now)
        center.getPendingNotificationRequests { [center] pending in
            center.removePendingNotificationRequests(withIdentifiers: pending.map(\.identifier).filter { $0.hasPrefix(prefix) })
            for p in planned {
                let content = UNMutableNotificationContent()
                content.title = p.title
                content.body = p.body
                content.sound = .default
                content.userInfo = ["joinLink": joinLink]
                content.interruptionLevel = .timeSensitive
                center.add(UNNotificationRequest(identifier: p.id, content: content,
                                                 trigger: UNTimeIntervalNotificationTrigger(timeInterval: p.fireIn, repeats: false)))
            }
        }
    }

    /// Right away (a "run now" pushed by the admin): shown when the app is in the background.
    func notifyNow(id: String, title: String, body: String, joinLink: String) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        content.userInfo = ["joinLink": joinLink]
        content.interruptionLevel = .timeSensitive
        center.add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
    }

    func cancel(eventId: String) {
        let prefix = "show-\(eventId)-"
        center.getPendingNotificationRequests { [center] pending in
            center.removePendingNotificationRequests(withIdentifiers: pending.map(\.identifier).filter { $0.hasPrefix(prefix) })
        }
    }

    // Tapped: open the app (iOS does) and rejoin the event.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler done: @escaping () -> Void) {
        let link = response.notification.request.content.userInfo["joinLink"] as? String
        Task { @MainActor in
            if let link { self.onOpen?(link) }
            done()
        }
    }

    // In the app already: the show screen says the same thing, so don't pop a banner.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([])
    }
}
