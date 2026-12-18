import Foundation

struct JoinTarget: Equatable {
    let eventId: String
    var qrToken: String?
    var seat: SeatReport?
    /// fans / supporters / public_crowd from the link; nil -> the event's default.
    var userType: String?
    /// Set = play this catalog play on this phone alone (no event); eventId is then unused.
    var soloPlayId: String? = nil
}

let userTypes: Set<String> = ["fans", "supporters", "public_crowd"]

/// Parses what a zone QR code or join link can contain (same rules as the Android JoinLink):
///  - the web join URL: https://host/index.html?event=<id>&qr=<token>
///  - the app link: cheerapp://join?event=<id>&qr=<token>
///  - a seat link/QR: ...?event=<id>&gate=<g>&section=<s>&row=<r>&seat=<n>
///  - any of these with &userType=fans|supporters|public_crowd (unknown values are ignored)
///  - a play link: ...?play=<id> or cheerapp://play?id=<id> -> play it on this phone alone
/// Returns nil for anything without an event or play id.
enum JoinLink {
    static func parse(_ raw: String) -> JoinTarget? {
        guard let q = raw.firstIndex(of: "?") else { return nil }
        var query = String(raw[raw.index(after: q)...])
        if let hash = query.firstIndex(of: "#") { query = String(query[..<hash]) }
        guard !query.isEmpty else { return nil }
        var params: [String: String] = [:]
        for pair in query.split(separator: "&") {
            let parts = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            let k = decode(String(parts[0]))
            guard !k.isEmpty else { continue }
            params[k] = parts.count > 1 ? decode(String(parts[1])) : ""
        }
        func value(_ k: String) -> String? {
            guard let v = params[k]?.trimmingCharacters(in: .whitespaces), !v.isEmpty else { return nil }
            return v
        }
        // A play link (web ?play=<id>, app cheerapp://play?id=<id>): play it on this phone alone.
        if value("event") == nil, let play = value("play") ?? (raw.lowercased().hasPrefix("cheerapp://play") ? value("id") : nil) {
            return JoinTarget(eventId: "solo", soloPlayId: play)
        }
        guard let event = value("event") else { return nil }
        var seat: SeatReport?
        if let section = value("section"), let row = value("row"), let seatNo = value("seat") {
            seat = SeatReport(section: section, row: row, seat: seatNo, gate: value("gate"))
        }
        let userType = value("userType").flatMap { userTypes.contains($0) ? $0 : nil }
        return JoinTarget(eventId: event, qrToken: value("qr"), seat: seat, userType: userType)
    }

    private static func decode(_ s: String) -> String {
        s.replacingOccurrences(of: "+", with: " ").removingPercentEncoding ?? s
    }
}
