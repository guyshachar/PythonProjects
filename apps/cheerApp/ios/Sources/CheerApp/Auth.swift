import Foundation
import Security

/// Optional fan sign-in - the same flow as the other RefereeX apps (backend/app/auth.py):
/// WhatsApp pairing (a pre-filled message to the shared bot) or a 6-digit code sent on WhatsApp.
/// Joining an event never requires it; when signed in, the join is linked to the account.
struct AccountInfo: Codable, Equatable {
    let accountId: String
    let mobileNo: String
    var name: String?
    let role: String
}

struct TokenResponse: Codable {
    let accessToken: String
    let refreshToken: String
    let accessExpiresIn: Int
    let account: AccountInfo
}

struct PairingStartResponse: Codable { let url: String; let expiresIn: Int }

/// Tokens in the Keychain (this device only); the client identifier persists per install.
enum TokenVault {
    private static let service = "com.guyshachar.cheerapp.auth"

    static func save(_ data: Data, _ key: String) {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: service, kSecAttrAccount as String: key]
        SecItemDelete(q as CFDictionary)
        var add = q
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(add as CFDictionary, nil)
    }

    static func load(_ key: String) -> Data? {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: key, kSecReturnData as String: true,
                                kSecMatchLimit as String: kSecMatchLimitOne]
        var out: AnyObject?
        return SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess ? out as? Data : nil
    }

    static func delete(_ key: String) {
        SecItemDelete([kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                       kSecAttrAccount as String: key] as CFDictionary)
    }
}

private struct StoredSession: Codable {
    let sessionIdentifier: String
    var accessToken: String
    var refreshToken: String
    var accessExpiresAt: Date
    var account: AccountInfo
}

enum SignInError: LocalizedError {
    case expired
    var errorDescription: String? { "expired" }
}

@MainActor
final class AuthStore: ObservableObject {
    @Published private(set) var account: AccountInfo?

    let clientIdentifier: String
    private var session: StoredSession?
    private var pendingSessionIdentifier: String?

    init() {
        if let id = UserDefaults.standard.string(forKey: "clientIdentifier") {
            clientIdentifier = id
        } else {
            clientIdentifier = UUID().uuidString.lowercased()
            UserDefaults.standard.set(clientIdentifier, forKey: "clientIdentifier")
        }
        if let data = TokenVault.load("session"), let s = try? JSONDecoder().decode(StoredSession.self, from: data) {
            session = s
            account = s.account
        }
    }

    var isSignedIn: Bool { account != nil }

    private func headers(_ sessionId: String) -> [String: String] {
        ["X-Client-Identifier": clientIdentifier, "X-Session-Identifier": sessionId]
    }

    private func newLogin() -> String {
        let id = UUID().uuidString.lowercased()
        pendingSessionIdentifier = id
        return id
    }

    /// WhatsApp pairing: returns the wa.me link to open.
    func startPairing(_ api: ApiClient) async throws -> PairingStartResponse {
        try await api.send("POST", "/auth/pairing/start", body: Optional<String>.none, headers: headers(newLogin()))
    }

    /// true once the WhatsApp message reached the server (then signed in).
    func pollPairing(_ api: ApiClient) async throws -> Bool {
        guard let sid = pendingSessionIdentifier else { return false }
        do {
            let r: TokenResponse? = try await api.send("POST", "/auth/pairing/poll", body: ["platform": "ios"], headers: headers(sid))
            guard let r else { return false }
            store(r, sid)
            return true
        } catch let e as ApiError where e.status == 404 || e.status == 410 {
            throw SignInError.expired
        }
    }

    func requestCode(_ api: ApiClient, mobile: String) async throws {
        let _: [String: Bool] = try await api.send("POST", "/auth/otp/request", body: ["mobileNo": mobile], headers: headers(newLogin()))
    }

    func verifyCode(_ api: ApiClient, mobile: String, code: String) async throws {
        guard let sid = pendingSessionIdentifier else { throw SignInError.expired }
        let r: TokenResponse = try await api.send("POST", "/auth/otp/verify",
                                                  body: ["mobileNo": mobile, "code": code, "platform": "ios"], headers: headers(sid))
        store(r, sid)
    }

    /// A valid access token, refreshed if it's about to expire; nil when signed out (or the
    /// session was revoked - then this device is signed out).
    func accessToken(_ api: ApiClient) async -> String? {
        guard var s = session else { return nil }
        if s.accessExpiresAt.timeIntervalSinceNow > 300 { return s.accessToken }
        do {
            let r: TokenResponse = try await api.send("POST", "/auth/refresh", body: ["refreshToken": s.refreshToken], headers: [:])
            s.accessToken = r.accessToken
            s.refreshToken = r.refreshToken
            s.accessExpiresAt = Date().addingTimeInterval(TimeInterval(r.accessExpiresIn))
            s.account = r.account
            persist(s)
            return s.accessToken
        } catch let e as ApiError where e.status == 401 {
            clear()
            return nil
        } catch {
            return nil // offline: join anonymously this time
        }
    }

    func signOut(_ api: ApiClient) async {
        if let token = session?.accessToken {
            let _: EmptyResponse? = try? await api.send("POST", "/auth/logout", body: Optional<String>.none,
                                                        headers: ["Authorization": "Bearer \(token)"])
        }
        clear()
    }

    private func store(_ r: TokenResponse, _ sid: String) {
        pendingSessionIdentifier = nil
        persist(StoredSession(sessionIdentifier: sid, accessToken: r.accessToken, refreshToken: r.refreshToken,
                              accessExpiresAt: Date().addingTimeInterval(TimeInterval(r.accessExpiresIn)), account: r.account))
    }

    private func persist(_ s: StoredSession) {
        session = s
        account = s.account
        if let data = try? JSONEncoder().encode(s) { TokenVault.save(data, "session") }
    }

    private func clear() {
        session = nil
        account = nil
        TokenVault.delete("session")
    }
}

struct EmptyResponse: Codable {}
