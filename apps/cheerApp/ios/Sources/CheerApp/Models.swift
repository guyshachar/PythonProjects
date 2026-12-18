import Foundation

// Mirrors shared/play.schema.json and backend/app/models.py (schema v2), same as the Android
// app's model/Models.kt. A Client owns Events and a library of Plays; a Play is a reusable,
// undated list of effects (flash, screen_paint, photo, audio, video); an Event schedules plays
// (its Program) and has Users (fans / supporters / public_crowd).

/// Arbitrary JSON value - action params are free-form per action type.
enum JSONValue: Codable, Equatable {
    case string(String), number(Double), bool(Bool), object([String: JSONValue]), array([JSONValue]), null

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let b = try? c.decode(Bool.self) { self = .bool(b) }
        else if let n = try? c.decode(Double.self) { self = .number(n) }
        else if let s = try? c.decode(String.self) { self = .string(s) }
        else if let a = try? c.decode([JSONValue].self) { self = .array(a) }
        else { self = .object(try c.decode([String: JSONValue].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let s): try c.encode(s)
        case .number(let n): try c.encode(n)
        case .bool(let b): try c.encode(b)
        case .object(let o): try c.encode(o)
        case .array(let a): try c.encode(a)
        case .null: try c.encodeNil()
        }
    }

    var string: String? { if case .string(let s) = self { return s }; return nil }
    var number: Double? { if case .number(let n) = self { return n }; return nil }
}

struct Zone: Codable, Equatable {
    let zoneId: String
    let label: String
    var qrToken: String?
}

struct Event: Codable {
    let eventId: String
    var clientId: String?
    let name: String
    let venue: String
    var eventType: String?
    var defaultUserType: String?
    let startTimeUtc: String
    var zones: [Zone] = []
    /// iBeacon proximity UUID every beacon at the venue broadcasts. iOS can only range beacons
    /// whose UUID it knows, so beacon positioning needs this set on the event.
    var beaconUuid: String?

    enum CodingKeys: String, CodingKey {
        case eventId, clientId, name, venue, eventType, defaultUserType, startTimeUtc, zones, beaconUuid
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        eventId = try c.decode(String.self, forKey: .eventId)
        clientId = try c.decodeIfPresent(String.self, forKey: .clientId)
        name = try c.decode(String.self, forKey: .name)
        venue = try c.decode(String.self, forKey: .venue)
        eventType = try c.decodeIfPresent(String.self, forKey: .eventType)
        defaultUserType = try c.decodeIfPresent(String.self, forKey: .defaultUserType)
        startTimeUtc = try c.decode(String.self, forKey: .startTimeUtc)
        zones = try c.decodeIfPresent([Zone].self, forKey: .zones) ?? []
        beaconUuid = try c.decodeIfPresent(String.self, forKey: .beaconUuid)
    }
}

struct Asset: Codable, Equatable {
    var assetId: String
    let type: String
    let url: String
    var sha256: String?
}

/// One action of a play ("cue" in the engine's vocabulary).
struct Cue: Codable, Equatable {
    let id: String
    let offsetMs: Int64
    let durationMs: Int64
    let type: String
    var params: [String: JSONValue]
    let zones: [String]
    /// Optional text shown on the fan's screen while the effect runs.
    var hint: String? = nil

    var assetId: String? { params["assetId"]?.string }
    var hex: String? { params["hex"]?.string }
    var frequencyHz: Double { params["frequencyHz"]?.number ?? 4.0 }
    var volume: Float? { params["volume"]?.number.map(Float.init) }
}

struct Play: Codable, Equatable {
    var schemaVersion: String?
    let playId: String
    let clientId: String
    let name: String
    var description: String?
    var assets: [Asset] = []
    var effects: [Cue] = []
    var updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case schemaVersion, playId, clientId, name, description, assets, effects, updatedAt
    }
    private enum LegacyKeys: String, CodingKey { case actions }  // pre-rename name, read if a server only sends it

    init(playId: String, clientId: String, name: String, assets: [Asset] = [], effects: [Cue] = [], updatedAt: String? = nil) {
        self.playId = playId
        self.clientId = clientId
        self.name = name
        self.assets = assets
        self.effects = effects
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        schemaVersion = try c.decodeIfPresent(String.self, forKey: .schemaVersion)
        playId = try c.decode(String.self, forKey: .playId)
        clientId = try c.decode(String.self, forKey: .clientId)
        name = try c.decode(String.self, forKey: .name)
        description = try c.decodeIfPresent(String.self, forKey: .description)
        assets = try c.decodeIfPresent([Asset].self, forKey: .assets) ?? []
        effects = try c.decodeIfPresent([Cue].self, forKey: .effects)
            ?? decoder.container(keyedBy: LegacyKeys.self).decodeIfPresent([Cue].self, forKey: .actions) ?? []
        updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt)
    }

    /// The same play can be scheduled more than once and plays may reuse asset ids, so the
    /// asset store keys assets by "playId/assetId"; effects are rewritten to match.
    func namespacedAssets() -> [Asset] {
        assets.map { var a = $0; a.assetId = assetKey(a.assetId); return a }
    }

    func namespacedEffects() -> [Cue] {
        effects.map { cue in
            guard let id = cue.assetId else { return cue }
            var c = cue
            c.params["assetId"] = .string(assetKey(id))
            return c
        }
    }

    private func assetKey(_ assetId: String) -> String { "\(playId)/\(assetId)" }
}

/// One scheduled run of a play in an event.
struct ScheduledPlay: Codable, Equatable {
    let scheduleId: String
    let startAtUtc: String
    let play: Play

    /// Changes when the play is edited or the run is moved: the engine must be rebuilt.
    var version: String { "\(play.updatedAt ?? "null")|\(startAtUtc)" }

    func timeline() -> Timeline { Timeline(startAtUtc: startAtUtc, cues: play.namespacedEffects()) }
}

/// Everything the phone runs for an event: every scheduled play, in start order.
struct Program: Codable, Equatable {
    let eventId: String
    var plays: [ScheduledPlay] = []

    enum CodingKeys: String, CodingKey { case eventId, plays }

    init(eventId: String, plays: [ScheduledPlay]) {
        self.eventId = eventId
        self.plays = plays
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        eventId = try c.decode(String.self, forKey: .eventId)
        plays = try c.decodeIfPresent([ScheduledPlay].self, forKey: .plays) ?? []
    }
}

/// What one CueEngine runs: a start time and the actions, offsets relative to it.
struct Timeline: Equatable {
    let startAtUtc: String
    let cues: [Cue]
}

struct JoinRequest: Codable {
    let userId: String
    var userType: String?
    var allowedEffectTypes: [String]? = nil
    // The phone, for the admin's device list (model identifier, never a hardware id).
    var platform: String? = "ios"
    var deviceModel: String? = DeviceDescription.model
    var appVersion: String? = DeviceDescription.appVersion
}

enum DeviceDescription {
    /// e.g. "iPhone16,2 · iOS 26.2"
    static let model: String = {
        var info = utsname()
        uname(&info)
        let machine = withUnsafeBytes(of: &info.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
        return "\(machine) · iOS \(ProcessInfo.processInfo.operatingSystemVersion.majorVersion).\(ProcessInfo.processInfo.operatingSystemVersion.minorVersion)"
    }()
    /// e.g. "3.0 (2026121706)"
    static let appVersion: String = {
        let info = Bundle.main.infoDictionary
        return "\(info?["CFBundleShortVersionString"] as? String ?? "?") (\(info?["CFBundleVersion"] as? String ?? "?"))"
    }()
}
struct EventUser: Codable { let eventId: String; let userId: String; let userType: String }
struct TimeResponse: Codable { let t1: Int64; let t2: Int64 }
struct CheckinRequest: Codable { let qrToken: String }
struct CheckinResponse: Codable { let zoneId: String }

// MARK: - Location (POST /events/{id}/location)

struct GpsReport: Codable { let lat: Double; let lng: Double; let accuracyM: Double }
struct BeaconReport: Codable, Equatable { let uuid: String; let major: Int; var minor: Int?; let rssi: Double }

/// Gate/section/row/seat from the fan (typed, or from a seat QR). Resolved to a zone server-side.
struct SeatReport: Codable, Equatable {
    let section: String
    let row: String
    let seat: String
    var gate: String?
}

struct LocationReport: Codable {
    let userId: String
    var qrToken: String?
    var gps: GpsReport?
    var beacons: [BeaconReport] = []
    var seat: SeatReport?
    var clearSeat: Bool = false
}

struct LocationResult: Codable, Equatable {
    var zoneId: String?
    let source: String
    let confidence: String
    var inVenue: Bool?
    var seatRecognized: Bool?
}

/// A play anyone may run on their own phone (GET /catalog/plays).
struct CatalogPlay: Codable, Equatable, Identifiable {
    let playId: String
    let name: String
    var durationMs: Int = 0
    var id: String { playId }
}

enum ISOTime {
    /// "2026-12-18T10:00:03.250Z" for epoch ms.
    static func string(epochMs: Double) -> String { withFraction.string(from: Date(timeIntervalSince1970: epochMs / 1000)) }

    private static let withFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    private static let plain = ISO8601DateFormatter()

    /// Epoch ms for a backend timestamp ("2026-12-17T09:05:00Z", optionally with fractions).
    static func epochMs(_ s: String) -> Double? {
        // ISO8601DateFormatter takes at most millisecond fractions; trim microseconds.
        var str = s
        if let dot = str.firstIndex(of: "."), let end = str[dot...].firstIndex(where: { !$0.isNumber && $0 != "." }) {
            let frac = str[str.index(after: dot)..<end]
            if frac.count > 3 { str.replaceSubrange(str.index(after: dot)..<end, with: frac.prefix(3)) }
        }
        let d = withFraction.date(from: str) ?? plain.date(from: str)
        return d.map { $0.timeIntervalSince1970 * 1000 }
    }
}
