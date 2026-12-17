package com.refereex.cheerapp.auth

import android.content.Context
import com.refereex.cheerapp.net.ApiClient
import com.refereex.cheerapp.net.ApiException
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.util.UUID

/**
 * Optional fan sign-in - the same flow as the other RefereeX apps (backend/app/auth.py): WhatsApp
 * pairing (a pre-filled message to the shared bot) or a 6-digit code sent on WhatsApp. Joining an
 * event never requires it; when signed in, the join is linked to the account.
 *
 * Tokens live in app-private storage ("cheerapp_auth"), excluded from cloud backup and device
 * transfer (res/xml/backup_rules.xml, data_extraction_rules.xml).
 */
@Serializable
data class AccountInfo(val accountId: String, val mobileNo: String, val name: String? = null, val role: String)

@Serializable
data class TokenResponse(
    val accessToken: String,
    val refreshToken: String,
    val accessExpiresIn: Long,
    val account: AccountInfo,
)

@Serializable
data class PairingStart(val url: String, val expiresIn: Long)

@Serializable
private data class StoredSession(
    val sessionIdentifier: String,
    val accessToken: String,
    val refreshToken: String,
    val accessExpiresAtMs: Long,
    val account: AccountInfo,
)

class PairingExpiredException : Exception("expired")

class AuthStore(context: Context) {
    private val prefs = context.getSharedPreferences("cheerapp_auth", Context.MODE_PRIVATE)
    private val json = Json { ignoreUnknownKeys = true }

    val clientIdentifier: String = prefs.getString("clientIdentifier", null)
        ?: UUID.randomUUID().toString().also { prefs.edit().putString("clientIdentifier", it).apply() }

    private var session: StoredSession? =
        prefs.getString("session", null)?.let { runCatching { json.decodeFromString<StoredSession>(it) }.getOrNull() }
    private var pendingSession: String? = null

    /** Observed by the UI through the ViewModel (copied into Compose state there). */
    val account: AccountInfo? get() = session?.account

    private fun headers(sessionId: String) =
        mapOf("X-Client-Identifier" to clientIdentifier, "X-Session-Identifier" to sessionId)

    private fun newLogin() = UUID.randomUUID().toString().also { pendingSession = it }

    suspend fun startPairing(api: ApiClient): PairingStart =
        json.decodeFromString(api.call("POST", "/auth/pairing/start", null, headers(newLogin())))

    /** true once the WhatsApp message reached the server (then signed in). */
    suspend fun pollPairing(api: ApiClient): Boolean {
        val sid = pendingSession ?: return false
        val text = try {
            api.call("POST", "/auth/pairing/poll", """{"platform":"android"}""", headers(sid))
        } catch (e: ApiException) {
            if (e.status == 404 || e.status == 410) throw PairingExpiredException()
            throw e
        }
        if (text.isBlank() || text.trim() == "null") return false
        store(json.decodeFromString(text), sid)
        return true
    }

    suspend fun requestCode(api: ApiClient, mobile: String) {
        api.call("POST", "/auth/otp/request", json.encodeToString(mapOf("mobileNo" to mobile)), headers(newLogin()))
    }

    suspend fun verifyCode(api: ApiClient, mobile: String, code: String) {
        val sid = pendingSession ?: throw PairingExpiredException()
        val body = json.encodeToString(mapOf("mobileNo" to mobile, "code" to code, "platform" to "android"))
        store(json.decodeFromString(api.call("POST", "/auth/otp/verify", body, headers(sid))), sid)
    }

    /** A valid access token (refreshed when close to expiry), or null when signed out/offline. */
    suspend fun accessToken(api: ApiClient): String? {
        val s = session ?: return null
        if (s.accessExpiresAtMs - System.currentTimeMillis() > 300_000) return s.accessToken
        return try {
            val r = json.decodeFromString<TokenResponse>(
                api.call("POST", "/auth/refresh", json.encodeToString(mapOf("refreshToken" to s.refreshToken)), emptyMap())
            )
            store(r, s.sessionIdentifier)
            r.accessToken
        } catch (e: ApiException) {
            if (e.status == 401) clear()
            null
        } catch (e: Exception) {
            null // offline: join anonymously this time
        }
    }

    suspend fun signOut(api: ApiClient) {
        session?.let { s ->
            runCatching { api.call("POST", "/auth/logout", null, mapOf("Authorization" to "Bearer ${s.accessToken}")) }
        }
        clear()
    }

    private fun store(r: TokenResponse, sid: String) {
        pendingSession = null
        val s = StoredSession(sid, r.accessToken, r.refreshToken, System.currentTimeMillis() + r.accessExpiresIn * 1000, r.account)
        session = s
        prefs.edit().putString("session", json.encodeToString(StoredSession.serializer(), s)).apply()
    }

    private fun clear() {
        session = null
        prefs.edit().remove("session").apply()
    }
}
