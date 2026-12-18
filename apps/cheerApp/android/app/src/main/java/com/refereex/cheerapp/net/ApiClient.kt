package com.refereex.cheerapp.net

import com.refereex.cheerapp.model.CheckinRequest
import com.refereex.cheerapp.model.CheckinResponse
import com.refereex.cheerapp.model.Event
import com.refereex.cheerapp.model.EventUser
import com.refereex.cheerapp.model.JoinRequest
import com.refereex.cheerapp.model.LocationReport
import com.refereex.cheerapp.model.LocationResultDto
import com.refereex.cheerapp.model.Program
import com.refereex.cheerapp.model.CatalogPlay
import com.refereex.cheerapp.model.Play
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.Response
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class ApiException(message: String, val status: Int) : Exception(message)

/** Thin client for the backend's REST contract - same surface as web/src/apiClient.js. */
class ApiClient(baseUrl: String) {
    val baseUrl: String = baseUrl.trimEnd('/')

    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        // Live channel keep-alive: mobile networks drop idle connections.
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private val json = Json { ignoreUnknownKeys = true }
    // Join must send its defaulted device fields (platform/model/version), which plain Json omits.
    private val joinJson = Json { encodeDefaults = true; explicitNulls = false }
    private val jsonType = "application/json".toMediaType()

    suspend fun getEvent(eventId: String): Event = get("/events/${enc(eventId)}")

    /** Plays anyone may run on their own phone. */
    suspend fun catalogPlays(): List<CatalogPlay> = get("/catalog/plays")
    suspend fun catalogPlay(playId: String): Play = get("/catalog/plays/${enc(playId)}")

    suspend fun checkin(eventId: String, qrToken: String): CheckinResponse =
        post("/events/${enc(eventId)}/checkin", json.encodeToString(CheckinRequest.serializer(), CheckinRequest(qrToken)))

    /** Fused location for this device (backend/app/location.py). */
    suspend fun reportLocation(eventId: String, report: LocationReport): LocationResultDto =
        post("/events/${enc(eventId)}/location", json.encodeToString(LocationReport.serializer(), report))

    /** Every play scheduled in the event (possibly none yet), with effects and assets. */
    /** v: the version from a live "program_changed" message - a new cache key, so the edge
     *  can't hand back the copy it cached before the change. */
    suspend fun getProgram(eventId: String, v: Long? = null): Program =
        get("/events/${enc(eventId)}/program" + (v?.let { "?v=$it" } ?: ""))

    /** Register as a participant. userType null -> the event's default user type. */
    /** The fan left: the server forgets this phone so the admin's counts drop right away. */
    suspend fun leaveEvent(eventId: String, userId: String) {
        runCatching { call("DELETE", "/events/${enc(eventId)}/users/${enc(userId)}", null, emptyMap()) }
    }

    suspend fun joinEvent(
        eventId: String, userId: String, userType: String?, accessToken: String? = null,
        allowedEffectTypes: List<String>? = null,
    ): EventUser =
        json.decodeFromString(
            call(
                "POST", "/events/${enc(eventId)}/users",
                joinJson.encodeToString(JoinRequest.serializer(), JoinRequest(userId, userType, allowedEffectTypes)),
                accessToken?.let { mapOf("Authorization" to "Bearer $it") } ?: emptyMap(),
            )
        )

    /** Raw call with extra headers (sign-in endpoints); returns the body text ("" for 204). */
    suspend fun call(method: String, path: String, body: String?, headers: Map<String, String>): String =
        withContext(Dispatchers.IO) {
            val b = Request.Builder().url(baseUrl + path)
            headers.forEach { (k, v) -> b.header(k, v) }
            b.method(method, body?.toRequestBody(jsonType) ?: if (method == "POST") ByteArray(0).toRequestBody(null) else null)
            http.newCall(b.build()).execute().use { bodyOrThrow(it) }
        }

    /**
     * Holds a fan-role connection to the event's live channel so the admin screen can count
     * connected devices. Presence only: the show never depends on it.
     */
    fun openPresence(eventId: String, userId: String?, listener: WebSocketListener): WebSocket {
        // userId tells the admin which joined phone this live connection is.
        val wsUrl = baseUrl.replaceFirst("http", "ws") + "/events/${enc(eventId)}/live?role=fan" +
            (userId?.let { "&userId=${enc(it)}" } ?: "")
        return http.newWebSocket(Request.Builder().url(wsUrl).build(), listener)
    }

    /**
     * Dev convenience: plays created against a local backend carry asset URLs like
     * http://localhost:5100/assets/x.mp4, which mean nothing on a phone or emulator. Point those
     * at the server this app is actually talking to.
     */
    fun resolveAssetUrl(url: String): String {
        val parsed = runCatching { url.toHttpUrl() }.getOrNull() ?: return url
        if (parsed.host != "localhost" && parsed.host != "127.0.0.1") return url
        val base = baseUrl.toHttpUrl()
        return parsed.newBuilder().scheme(base.scheme).host(base.host).port(base.port).build().toString()
    }

    private suspend inline fun <reified T> get(path: String): T =
        execute(Request.Builder().url(baseUrl + path).header("Cache-Control", "no-store").build())

    private suspend inline fun <reified T> post(path: String, body: String): T =
        execute(Request.Builder().url(baseUrl + path).post(body.toRequestBody(jsonType)).build())

    private suspend inline fun <reified T> execute(request: Request): T = withContext(Dispatchers.IO) {
        http.newCall(request).execute().use { res -> json.decodeFromString<T>(bodyOrThrow(res)) }
    }

    private fun bodyOrThrow(res: Response): String {
        val text = res.body.string()
        if (!res.isSuccessful) throw ApiException(errorMessage(text) ?: res.message, res.code)
        return text
    }

    /** FastAPI {"detail": "..."} or {"detail": {"message": "..."}} -> readable text. */
    private fun errorMessage(text: String): String? {
        if (text.isBlank()) return null
        val detail = runCatching { json.parseToJsonElement(text).jsonObject["detail"] }.getOrNull() ?: return text
        return (detail as? JsonPrimitive)?.contentOrNull
            ?: (detail as? JsonObject)?.get("message")?.jsonPrimitive?.contentOrNull
            ?: text
    }

    private fun enc(s: String) = URLEncoder.encode(s, "UTF-8")
}
