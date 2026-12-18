import Foundation

struct ApiError: LocalizedError {
    let message: String
    let status: Int
    var errorDescription: String? { message }
}

/// Thin client for the backend's REST contract - same surface as web/src/apiClient.js and the
/// Android ApiClient.
final class ApiClient: @unchecked Sendable {
    let baseUrl: String
    let session: URLSession

    init(baseUrl: String) {
        var b = baseUrl.trimmingCharacters(in: .whitespacesAndNewlines)
        while b.hasSuffix("/") { b.removeLast() }
        self.baseUrl = b
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 15
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: cfg)
    }

    func getEvent(_ eventId: String) async throws -> Event { try await get("/events/\(enc(eventId))") }

    /// Plays anyone may run on their own phone.
    func catalogPlays() async throws -> [CatalogPlay] { try await get("/catalog/plays") }
    func catalogPlay(_ playId: String) async throws -> Play { try await get("/catalog/plays/\(enc(playId))") }

    func checkin(_ eventId: String, qrToken: String) async throws -> CheckinResponse {
        try await post("/events/\(enc(eventId))/checkin", CheckinRequest(qrToken: qrToken))
    }

    /// Fused location for this device (backend/app/location.py).
    func reportLocation(_ eventId: String, _ report: LocationReport) async throws -> LocationResult {
        try await post("/events/\(enc(eventId))/location", report)
    }

    /// Every play scheduled in the event (possibly none yet), with effects and assets.
    /// v: the version from a live "program_changed" message - a new cache key, so the edge
    /// can't hand back the copy it cached before the change.
    func getProgram(_ eventId: String, v: Int64? = nil) async throws -> Program {
        try await get("/events/\(enc(eventId))/program" + (v.map { "?v=\($0)" } ?? ""))
    }

    /// Register as a participant. userType nil -> the event's default user type. A signed-in
    /// fan passes their access token so the participation is linked to their account.
    func joinEvent(_ eventId: String, userId: String, userType: String?, accessToken: String? = nil,
                   allowedEffectTypes: [String]? = nil) async throws -> EventUser {
        try await send("POST", "/events/\(enc(eventId))/users",
                       body: JoinRequest(userId: userId, userType: userType, allowedEffectTypes: allowedEffectTypes),
                       headers: accessToken.map { ["Authorization": "Bearer \($0)"] } ?? [:])
    }

    /// The fan left: the server forgets this phone so the admin's counts drop right away.
    /// Best effort - a phone that never says goodbye ages out of the counts anyway.
    func leaveEvent(_ eventId: String, userId: String) async {
        guard let url = URL(string: "\(baseUrl)/events/\(enc(eventId))/users/\(enc(userId))") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        req.timeoutInterval = 5
        _ = try? await session.data(for: req)
    }

    /// Generic call with extra headers (sign-in endpoints). A JSON `null` body decodes as nil
    /// for an Optional T; 204 decodes as nil too.
    func send<B: Encodable, T: Decodable>(_ method: String, _ path: String, body: B?, headers: [String: String]) async throws -> T {
        guard let url = URL(string: baseUrl + path) else { throw ApiError(message: "Bad server URL: \(baseUrl)", status: 0) }
        var req = URLRequest(url: url)
        req.httpMethod = method
        headers.forEach { req.setValue($1, forHTTPHeaderField: $0) }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONEncoder().encode(body)
        }
        return try await execute(req)
    }

    var timeURL: URL? { URL(string: baseUrl + "/time") }

    /// Fan-role connection to the event's live channel so the admin screen can count connected
    /// devices. Presence only: the show never depends on it.
    /// userId tells the admin which joined phone this live connection is.
    func presenceURL(_ eventId: String, userId: String?) -> URL? {
        let ws = baseUrl.hasPrefix("https") ? "wss" + baseUrl.dropFirst(5) : "ws" + baseUrl.dropFirst(4)
        return URL(string: "\(ws)/events/\(enc(eventId))/live?role=fan" + (userId.map { "&userId=\(enc($0))" } ?? ""))
    }

    /// Dev convenience: plays created against a local backend carry asset URLs like
    /// http://localhost:5100/assets/x.mp4, meaningless on a phone. Point those at this server.
    func resolveAssetUrl(_ url: String) -> URL? {
        guard var parts = URLComponents(string: url) else { return URL(string: url) }
        guard parts.host == "localhost" || parts.host == "127.0.0.1", let base = URLComponents(string: baseUrl) else {
            return parts.url
        }
        parts.scheme = base.scheme
        parts.host = base.host
        parts.port = base.port
        return parts.url
    }

    private func get<T: Decodable>(_ path: String) async throws -> T {
        guard let url = URL(string: baseUrl + path) else { throw ApiError(message: "Bad server URL: \(baseUrl)", status: 0) }
        var req = URLRequest(url: url)
        req.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        return try await execute(req)
    }

    private func post<B: Encodable, T: Decodable>(_ path: String, _ body: B) async throws -> T {
        guard let url = URL(string: baseUrl + path) else { throw ApiError(message: "Bad server URL: \(baseUrl)", status: 0) }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONEncoder().encode(body)
        return try await execute(req)
    }

    private func execute<T: Decodable>(_ req: URLRequest) async throws -> T {
        let (data, res) = try await session.data(for: req)
        let status = (res as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            throw ApiError(message: Self.errorMessage(data) ?? "HTTP \(status)", status: status)
        }
        if status == 204 || data.isEmpty, let none = (Optional<EmptyResponse>.none as Any) as? T { return none }
        return try JSONDecoder().decode(T.self, from: data)
    }

    /// FastAPI {"detail": "..."} or {"detail": {"message": "..."}} -> readable text.
    private static func errorMessage(_ data: Data) -> String? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            let text = String(data: data, encoding: .utf8) ?? ""
            return text.isEmpty ? nil : text
        }
        if let d = obj["detail"] as? String { return d }
        if let d = obj["detail"] as? [String: Any], let m = d["message"] as? String { return m }
        return String(data: data, encoding: .utf8)
    }

    private func enc(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-._~"))) ?? s
    }
}
