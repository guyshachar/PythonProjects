import XCTest
@testable import CheerApp

/// Runs the app's real sign-in code (AuthStore) against a local dev API
/// (`CHEERAPP_ENV=dev uvicorn app.main:app --port 5100`, which accepts unsigned webhook bodies).
/// Skipped when no local server is running.
@MainActor
final class SignInIntegrationTests: XCTestCase {
    let api = ApiClient(baseUrl: "http://localhost:5100")

    func testWhatsAppPairingThenSignedInJoin() async throws {
        guard (try? await URLSession.shared.data(from: URL(string: "http://localhost:5100/time")!)) != nil else {
            throw XCTSkip("no local API on :5100")
        }
        let auth = AuthStore()
        await auth.signOut(api)

        let start = try await auth.startPairing(api)
        XCTAssertTrue(start.url.hasPrefix("https://wa.me/"))
        let pollBefore = try await auth.pollPairing(api)
        XCTAssertFalse(pollBefore)

        // What the bot forwards after the fan sends the pre-filled message.
        let text = URLComponents(string: start.url)!.queryItems!.first { $0.name == "text" }!.value!
        let mobile = "9725990\(Int.random(in: 10000...99999))"
        let body: [String: Any] = ["entry": [["changes": [["value": ["messages": [
            ["from": mobile, "type": "text", "text": ["body": text]]]]]]]]]
        var req = URLRequest(url: URL(string: "http://localhost:5100/meta/incomingWebhook")!)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        _ = try await URLSession.shared.data(for: req)

        let pollAfter = try await auth.pollPairing(api)
        XCTAssertTrue(pollAfter)
        XCTAssertEqual(auth.account?.mobileNo, mobile)
        XCTAssertEqual(auth.account?.role, "fan")

        // Persisted in the Keychain: a fresh store on the same device is still signed in.
        XCTAssertEqual(AuthStore().account?.mobileNo, mobile)

        let token = await auth.accessToken(api)
        XCTAssertNotNil(token)
        let user = try await api.joinEvent("heart_demo", userId: "ios_test_\(Int.random(in: 1000...9999))",
                                           userType: nil, accessToken: token)
        XCTAssertEqual(user.eventId, "heart_demo")

        await auth.signOut(api)
        XCTAssertNil(auth.account)
        XCTAssertNil(AuthStore().account)
    }
}
