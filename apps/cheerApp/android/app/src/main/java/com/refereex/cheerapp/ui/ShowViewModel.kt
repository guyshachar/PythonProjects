package com.refereex.cheerapp.ui

import android.app.Application
import android.content.Context
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.refereex.cheerapp.BuildConfig
import com.refereex.cheerapp.assets.AssetStore
import com.refereex.cheerapp.auth.AccountInfo
import com.refereex.cheerapp.reminders.ShowReminders
import com.refereex.cheerapp.model.ScheduledPlay
import com.refereex.cheerapp.engine.CueRenderer
import com.refereex.cheerapp.auth.AuthStore
import com.refereex.cheerapp.auth.PairingExpiredException
import com.refereex.cheerapp.engine.CueEngine
import com.refereex.cheerapp.engine.CueScheduling
import com.refereex.cheerapp.engine.Renderers
import com.refereex.cheerapp.engine.StageState
import com.refereex.cheerapp.location.LocationReporter
import com.refereex.cheerapp.model.LocationResultDto
import com.refereex.cheerapp.model.Program
import com.refereex.cheerapp.model.Play
import com.refereex.cheerapp.model.SeatReport
import com.refereex.cheerapp.net.ApiClient
import com.refereex.cheerapp.net.JoinTarget
import com.refereex.cheerapp.sync.TimeSync
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.Response
import java.time.Instant
import kotlin.math.ceil
import kotlin.math.roundToInt

enum class SeatFeedback { Saving, Recognized, NotRecognized, Offline }

enum class SignInError { Expired }

/** Action types a fan can switch off, in display order. */
val ACTION_TYPES = listOf("screen_paint", "flash", "photo", "video", "audio")
/** What the Screen off switch stops (sound keeps playing). */
val SCREEN_TYPES = setOf("screen_paint", "flash", "photo", "video")

/** Sign-in dialog progress. errorText is a server message (already readable). */
data class SignInState(
    val busy: Boolean = false,
    val waiting: Boolean = false,
    val codeSent: Boolean = false,
    val error: SignInError? = null,
    val errorText: String? = null,
)

/** Join-flow progress; ShowScreen maps each to a localized status line. */
sealed interface Phase {
    data object Joining : Phase
    data class Syncing(val eventName: String) : Phase
    data class WaitingForShow(val zoneId: String, val confidenceMs: Int?, val published: Boolean) : Phase
    data class Downloading(val zoneId: String, val done: Int, val total: Int) : Phase
    data class Countdown(val zoneId: String, val playName: String, val seconds: Int) : Phase
    data class Live(val zoneId: String, val playName: String) : Phase
    data class Ended(val zoneId: String) : Phase
    data class Failed(val message: String) : Phase
}

/**
 * Runs the same join flow as web/src/main.js: event -> join as a user -> clock sync -> zone
 * check-in -> wait for the program (scheduled plays) -> pre-fetch assets -> one CueEngine per
 * scheduled run. The program is re-fetched every 30s, so plays scheduled, edited or removed
 * after joining are picked up. Lives in a ViewModel so a configuration
 * change (including switching language, which recreates the activity) doesn't interrupt a
 * running show.
 */
class ShowViewModel(app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("cheerapp", Context.MODE_PRIVATE)

    var serverUrl by mutableStateOf(prefs.getString("serverUrl", null) ?: BuildConfig.API_BASE_URL)
        private set
    var target by mutableStateOf<JoinTarget?>(null)
        private set
    var phase by mutableStateOf<Phase>(Phase.Joining)
        private set
    /** Shown once after returning from the background mid-show (cues may have been missed). */
    var backgroundedWarning by mutableStateOf(false)
        private set
    var qrNotRecognized by mutableStateOf(false)
        private set
    /** Current zone (fused QR/beacon/GPS); read by the CueEngine at fire time. */
    var zoneId by mutableStateOf("ALL")
        private set
    var location by mutableStateOf<LocationResultDto?>(null)
        private set
    /** Fan-entered seat (gate/section/row/seat) for this session. */
    var seat by mutableStateOf<SeatReport?>(null)
        private set
    /** Outcome of the last seat save: true recognized, false not in the seating map, null offline/none. */
    var seatFeedback by mutableStateOf<SeatFeedback?>(null)
        private set

    val stage = StageState()

    // --- What the fan lets their phone do ---------------------------------------------
    // The event type already limits what plays may use (server policy); this is the fan's own
    // choice on top. Switched-off cue types are skipped here, and the choice is reported on join.
    var allowedActionTypes by mutableStateOf(
        prefs.getStringSet("allowedActionTypes", null)?.intersect(ACTION_TYPES.toSet()) ?: ACTION_TYPES.toSet()
    )
        private set
    private var joinedUserId: String? = null

    // "Run now" plays pushed over the live channel (the program endpoint is edge-cached, so a
    // refresh could see them up to ~40 s late); merged into every program until they're over.
    private val pushedRuns = mutableListOf<ScheduledPlay>()
    private var pushedVersion by mutableStateOf(0)
    private var onPushed: (() -> Unit)? = null
    private val liveJson = kotlinx.serialization.json.Json { ignoreUnknownKeys = true }

    private fun merged(p: Program): Program {
        val known = p.plays.map { it.scheduleId }.toSet()
        val cutoff = System.currentTimeMillis() - 5 * 60_000
        val extra = pushedRuns.filter { it.scheduleId !in known && Instant.parse(it.startAtUtc).toEpochMilli() > cutoff }
        if (extra.isEmpty()) return p
        return p.copy(plays = (p.plays + extra).sortedBy { Instant.parse(it.startAtUtc).toEpochMilli() })
    }

    @kotlinx.serialization.Serializable
    private data class LiveMessage(
        val type: String, val leadSeconds: Int = 10, val scheduledPlay: ScheduledPlay? = null, val v: Long? = null,
    )

    /** Bumped by each live "program_changed"; programV is its version, used as a cache key. */
    @Volatile private var programChangedCount = 0
    @Volatile private var programV: Long? = null

    /** A message on the live channel: "run_now" adds the play at once and notifies the fan. */
    private fun handleLive(text: String) {
        val msg = runCatching { liveJson.decodeFromString(LiveMessage.serializer(), text) }.getOrNull() ?: return
        if (msg.type == "program_changed") {
            programV = msg.v
            programChangedCount++
            return
        }
        val sp = msg.scheduledPlay ?: return
        val t = target ?: return
        if (msg.type != "run_now" || pushedRuns.any { it.scheduleId == sp.scheduleId }) return
        pushedRuns += sp
        pushedVersion++
        val app = getApplication<Application>()
        ShowReminders.post(app, "runnow-${sp.scheduleId}", sp.play.name,
            app.getString(com.refereex.cheerapp.R.string.run_now_notice, sp.play.name, msg.leadSeconds),
            "cheerapp://join?event=${java.net.URLEncoder.encode(t.eventId, "UTF-8")}")
        onPushed?.invoke()
    }

    // --- Quick switches on the show screen, independent of the per-type choices -------------
    // Mute: every sound (audio and video soundtracks) silent at once, mid-play too. Screen off:
    // no colours, flashes, photos or videos - running ones stop at once; sound still plays.
    var muted by mutableStateOf(prefs.getBoolean("muted", false))
        private set
    var screenOff by mutableStateOf(prefs.getBoolean("screenOff", false))
        private set
    private val running = mutableMapOf<Long, Pair<String, () -> Unit>>()
    private var runningSeq = 0L

    fun toggleMute() {
        muted = !muted
        prefs.edit().putBoolean("muted", muted).apply()
        renderers?.setMuted(muted)
    }

    fun toggleScreenOff() {
        screenOff = !screenOff
        prefs.edit().putBoolean("screenOff", screenOff).apply()
        if (!screenOff) return
        running.entries.filter { it.value.first in SCREEN_TYPES }.forEach { (id, r) ->
            running.remove(id)
            r.second()
        }
    }

    /** Remember a running effect so Screen off can stop it; returns its wrapped cancel. */
    private fun track(type: String, durationMs: Long, cancel: () -> Unit): () -> Unit {
        val id = ++runningSeq
        running[id] = type to cancel
        viewModelScope.launch { delay(durationMs + 2000); running.remove(id) }
        return { running.remove(id); cancel() }
    }

    fun setActionAllowed(type: String, allowed: Boolean) {
        allowedActionTypes = if (allowed) allowedActionTypes + type else allowedActionTypes - type
        prefs.edit().putStringSet("allowedActionTypes", allowedActionTypes).apply()
        val t = target ?: return
        val userId = joinedUserId ?: return
        viewModelScope.launch {
            val api = ApiClient(serverUrl)
            runCatching { api.joinEvent(t.eventId, userId, null, auth.accessToken(api), allowedList()) }
        }
    }

    /** Reminders 3 min and 30 s before each upcoming show; tapping one reopens this event. */
    private fun scheduleReminders(t: JoinTarget, program: Program) {
        val enc = { v: String -> java.net.URLEncoder.encode(v, "UTF-8") }
        val link = "cheerapp://join?event=${enc(t.eventId)}" + (t.qrToken?.let { "&qr=${enc(it)}" } ?: "")
        ShowReminders.schedule(getApplication(), t.eventId, link, program.plays)
    }

    private fun allowedList() = ACTION_TYPES.filter { it in allowedActionTypes }

    // --- Optional fan sign-in (auth/AuthStore.kt) ---------------------------------------
    private val auth = AuthStore(app)
    var account by mutableStateOf<AccountInfo?>(auth.account)
        private set
    var signIn by mutableStateOf(SignInState())
        private set
    private var pairingJob: Job? = null

    /** WhatsApp pairing: returns the wa.me link to open; polls until the message arrives. */
    fun startWhatsAppSignIn(open: (String) -> Unit) {
        signIn = SignInState(busy = true)
        viewModelScope.launch {
            try {
                val start = auth.startPairing(ApiClient(serverUrl))
                signIn = SignInState(waiting = true)
                open(start.url)
                pairingJob?.cancel()
                pairingJob = viewModelScope.launch {
                    val deadline = System.currentTimeMillis() + start.expiresIn * 1000
                    while (isActive && signIn.waiting && System.currentTimeMillis() < deadline) {
                        delay(2000)
                        pollPairingOnce()
                    }
                    if (signIn.waiting) signIn = SignInState(error = SignInError.Expired)
                }
            } catch (e: Exception) {
                signIn = SignInState(errorText = e.message)
            }
        }
    }

    /** Also called when returning from WhatsApp, so sign-in completes without waiting. */
    fun pollPairingNow() {
        if (signIn.waiting) viewModelScope.launch { pollPairingOnce() }
    }

    private suspend fun pollPairingOnce() {
        try {
            if (auth.pollPairing(ApiClient(serverUrl))) {
                account = auth.account
                signIn = SignInState()
            }
        } catch (e: PairingExpiredException) {
            signIn = SignInState(error = SignInError.Expired)
        } catch (e: Exception) {
            // transient (offline): keep waiting
        }
    }

    fun requestCode(mobile: String) {
        pairingJob?.cancel()
        signIn = SignInState(busy = true)
        viewModelScope.launch {
            signIn = try {
                auth.requestCode(ApiClient(serverUrl), mobile)
                SignInState(codeSent = true)
            } catch (e: Exception) {
                SignInState(errorText = e.message)
            }
        }
    }

    fun verifyCode(mobile: String, code: String) {
        signIn = signIn.copy(busy = true, errorText = null, error = null)
        viewModelScope.launch {
            try {
                auth.verifyCode(ApiClient(serverUrl), mobile, code.trim())
                account = auth.account
                signIn = SignInState()
            } catch (e: Exception) {
                signIn = SignInState(codeSent = true, errorText = e.message)
            }
        }
    }

    fun cancelSignIn() {
        pairingJob?.cancel()
        signIn = SignInState()
    }

    fun signOut() {
        viewModelScope.launch {
            auth.signOut(ApiClient(serverUrl))
            account = null
        }
    }

    private var job: Job? = null
    private var timeSync: TimeSync? = null
    /** scheduleId -> (version, engine) for every scheduled run of the program. */
    private val engines = mutableMapOf<String, Pair<String, CueEngine>>()
    private var assets: AssetStore? = null
    private var renderers: Renderers? = null
    private var presence: WebSocket? = null
    private var reporter: LocationReporter? = null
    private var wasBackgrounded = false

    fun updateServerUrl(url: String) {
        serverUrl = url.trim()
        prefs.edit().putString("serverUrl", serverUrl).apply()
    }

    fun join(t: JoinTarget) {
        leave()
        target = t
        seat = t.seat
        phase = Phase.Joining
        job = viewModelScope.launch {
            try {
                run(t)
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                phase = Phase.Failed(e.message ?: e.javaClass.simpleName)
            }
        }
    }

    fun retry() = target?.let(::join)

    fun leave() {
        val left = target?.eventId to joinedUserId
        if (left.first != null && left.second != null) {
            // Not viewModelScope: leaving can be the ViewModel being cleared.
            val api = ApiClient(serverUrl)
            kotlinx.coroutines.GlobalScope.launch { api.leaveEvent(left.first!!, left.second!!) }
        }
        joinedUserId = null
        soloAgain = null
        pushedRuns.clear()
        onPushed = null
        target?.let { ShowReminders.cancel(getApplication(), it.eventId) }
        job?.cancel()
        job = null
        engines.values.forEach { it.second.stop() }
        engines.clear()
        timeSync?.stop()
        timeSync = null
        presence?.close(1000, null)
        presence = null
        reporter?.stop()
        reporter = null
        zoneId = "ALL"
        location = null
        seat = null
        seatFeedback = null
        renderers?.release()
        renderers = null
        assets?.release()
        assets = null
        stage.clear()
        target = null
        backgroundedWarning = false
        qrNotRecognized = false
        wasBackgrounded = false
    }

    fun saveSeat(newSeat: SeatReport?) {
        seat = newSeat
        val r = reporter ?: run {
            seatFeedback = null // reporter not started yet: the seat goes with its first report
            return
        }
        seatFeedback = SeatFeedback.Saving
        viewModelScope.launch {
            val result = r.setSeat(newSeat)
            seatFeedback = when {
                result == null -> SeatFeedback.Offline
                newSeat == null -> null
                result.seatRecognized == false -> SeatFeedback.NotRecognized
                else -> SeatFeedback.Recognized
            }
        }
    }

    /** Called after the location/Bluetooth permission prompt: restart sensors with what was granted. */
    fun onLocationPermissionsResult() {
        reporter?.let {
            it.stop()
            it.start(viewModelScope)
        }
    }

    fun onBackgrounded() {
        if (engines.isNotEmpty()) wasBackgrounded = true
    }

    fun onForegrounded() {
        if (wasBackgrounded) {
            wasBackgrounded = false
            backgroundedWarning = true
            viewModelScope.launch {
                delay(8000)
                backgroundedWarning = false
            }
        }
    }

    private suspend fun run(t: JoinTarget) {
        t.soloPlayId?.let { return runSolo(it) }
        val api = ApiClient(serverUrl)
        val event = api.getEvent(t.eventId)
        phase = Phase.Syncing(event.name)

        val sync = TimeSync("${api.baseUrl}/time").also { timeSync = it }
        sync.start(viewModelScope)

        zoneId = "ALL"
        t.qrToken?.let { token ->
            // An unrecognized token falls back to the whole venue rather than blocking the join
            // (docs/ARCHITECTURE.md §3) - the fan still gets whole-venue cues.
            runCatching { api.checkin(t.eventId, token) }
                .onSuccess { zoneId = it.zoneId }
                .onFailure { qrNotRecognized = true }
        }

        // Continuous location: QR + beacons + GPS fused server-side. A null zone (no usable
        // signal) leaves the QR check-in result, or ALL, in place.
        reporter = LocationReporter(getApplication(), api, t.eventId, t.qrToken) { result ->
            location = result
            result.zoneId?.let { zoneId = it }
        }.also { rep ->
            // Register as a participant with the link's user type (or the event default).
            // Best-effort: location reports would create the user anyway.
            joinedUserId = rep.userId
            presence = api.openPresence(t.eventId, rep.userId, PresenceListener(api, t.eventId))
            viewModelScope.launch {
                val token = auth.accessToken(api)
                account = auth.account
                runCatching { api.joinEvent(t.eventId, rep.userId, t.userType, token, allowedList()) }
            }
            seat?.let { s -> rep.setSeat(s) }
            rep.start(viewModelScope)
        }

        var program = merged(api.getProgram(t.eventId))
        scheduleReminders(t, program)
        while (program.plays.isEmpty()) {
            phase = Phase.WaitingForShow(zoneId, sync.confidenceMs?.roundToInt(), published = false)
            // Check once a minute, but a pushed "run now" or "program_changed" ends the wait at once.
            val seen = pushedVersion
            val changed = programChangedCount
            repeat(240) { if (pushedVersion == seen && programChangedCount == changed) delay(PROGRAM_POLL_MS / 240) }
            program = merged(if (pushedVersion != seen) program else api.getProgram(t.eventId, programV))
        }

        val store = AssetStore(getApplication(), api.http, api::resolveAssetUrl).also { assets = it }
        val loadedPlays = mutableMapOf<String, String?>() // playId -> updatedAt whose assets are loaded
        suspend fun prepare(p: Program, onProgress: (Int, Int) -> Unit = { _, _ -> }) {
            val changed = p.plays.map { it.play }.distinctBy { it.playId }.filter { loadedPlays[it.playId] != it.updatedAt }
            store.preload(changed.flatMap { it.namespacedAssets() }, onProgress)
            changed.forEach { loadedPlays[it.playId] = it.updatedAt }
        }
        prepare(program) { done, total -> phase = Phase.Downloading(zoneId, done, total) }

        val r = Renderers(getApplication(), stage, store) { muted }.also { renderers = it }
        fun sync(p: Program) {
            val wanted = p.plays.associateBy { it.scheduleId }
            engines.entries.removeAll { (id, run) ->
                val stale = wanted[id]?.version != run.first
                if (stale) run.second.stop()
                stale
            }
            for (sp in p.plays) {
                if (sp.scheduleId in engines) continue
                val gated = gatedRenderers(r)
                val engine = CueEngine(sp.timeline(), { zoneId }, sync::serverNow, gated)
                engines[sp.scheduleId] = sp.version to engine
                engine.start(viewModelScope)
            }
        }
        sync(program)
        onPushed = {
            viewModelScope.launch {
                if (target != t) return@launch
                val next = merged(program)
                runCatching { prepare(next) }
                sync(next)
                program = next
            }
        }

        // Pick up plays scheduled/edited/removed after joining. A failed refresh keeps running
        // what we have.
        viewModelScope.launch {
            while (isActive && target == t) {
                // Wake on a live "program_changed", else every 5-6 min (random, so phones don't
                // refresh in lockstep).
                val changed = programChangedCount
                val backupMs = PROGRAM_REFRESH_MS + kotlin.random.Random.nextLong(0, 60_000)
                var waited = 0L
                while (waited < backupMs && programChangedCount == changed && target == t) {
                    delay(500)
                    waited += 500
                }
                if (target != t) break
                if (programChangedCount != changed) delay(kotlin.random.Random.nextLong(0, PROGRAM_CHANGED_SPREAD_MS))
                runCatching {
                    val next = merged(api.getProgram(t.eventId, programV))
                    prepare(next)
                    sync(next)
                    if (next != program) scheduleReminders(t, next)
                    program = next
                    Log.i(TAG, "program refreshed: ${next.plays.size} runs, ${engines.size} engines")
                }.onFailure { Log.w(TAG, "program refresh failed", it) }
            }
        }

        while (viewModelScope.isActive) {
            phase = programPhase(program, sync.serverNow())
            delay(250)
        }
    }

    /** The renderers, minus what the fan switched off, with Screen off, running-effect tracking and hints. */
    private fun gatedRenderers(r: Renderers): Map<String, CueRenderer> {
        return r.all().mapValues { (_, render) ->
            CueRenderer { cue ->
                if (cue.type !in allowedActionTypes && cue.type in ACTION_TYPES) return@CueRenderer null
                if (screenOff && cue.type in SCREEN_TYPES) return@CueRenderer null
                val cancel = render.fire(cue)?.let { track(cue.type, cue.durationMs, it) }
                val hint = cue.hint?.takeIf { it.isNotBlank() } ?: return@CueRenderer cancel
                // The effect's hint shows over the stage while it runs.
                val token = stage.showHint(hint, maxOf(1500L, cue.durationMs))
                val stop: () -> Unit = { stage.clearHint(token); cancel?.invoke() }
                stop
            }
        }
    }

    // --- Play on my phone: a catalog play on this phone alone, no event ------------------
    val isSolo: Boolean get() = target?.soloPlayId != null
    private var soloAgain: (() -> Unit)? = null
    fun playAgain() { soloAgain?.invoke() }
    fun playSolo(playId: String) = join(JoinTarget("solo", null, soloPlayId = playId))

    private suspend fun runSolo(playId: String) {
        val api = ApiClient(serverUrl)
        val play = api.catalogPlay(playId)
        phase = Phase.Syncing(play.name)
        val sync = TimeSync("${api.baseUrl}/time").also { timeSync = it }
        sync.start(viewModelScope)
        zoneId = "*"
        val store = AssetStore(getApplication(), api.http, api::resolveAssetUrl).also { assets = it }
        store.preload(play.namespacedAssets()) { done, total -> phase = Phase.Downloading("*", done, total) }
        val r = Renderers(getApplication(), stage, store) { muted }.also { renderers = it }
        var runNo = 0
        var program = Program("solo")
        val start = {
            engines.values.forEach { it.second.stop() }
            engines.clear()
            stage.clear()
            runNo += 1
            val startAt = java.time.Instant.ofEpochMilli((sync.serverNow() + SOLO_LEAD_MS).toLong()).toString()
            val sp = ScheduledPlay("solo-$runNo", startAt, play)
            program = Program("solo", listOf(sp))
            val engine = CueEngine(sp.timeline(), { "*" }, sync::serverNow, gatedRenderers(r))
            engines[sp.scheduleId] = sp.version to engine
            engine.start(viewModelScope)
        }
        soloAgain = start
        start()
        while (viewModelScope.isActive) {
            phase = programPhase(program, sync.serverNow())
            delay(250)
        }
    }

    /** Live while any run is playing; otherwise counting down to the next run; else ended. */
    private fun programPhase(program: Program, now: Double): Phase {
        var next: Pair<Double, String>? = null
        for (sp in program.plays) {
            val tl = sp.timeline()
            val start = Instant.parse(tl.startAtUtc).toEpochMilli().toDouble()
            if (now >= start && now <= CueScheduling.showEndMs(tl)) return Phase.Live(zoneId, sp.play.name)
            if (start > now && (next == null || start < next.first)) next = start to sp.play.name
        }
        return next?.let { (start, name) -> Phase.Countdown(zoneId, name, ceil((start - now) / 1000).toInt()) }
            ?: Phase.Ended(zoneId)
    }

    /** Reconnects quietly every 5s; presence is for the admin's device count only. */
    private inner class PresenceListener(private val api: ApiClient, private val eventId: String) : WebSocketListener() {
        override fun onMessage(webSocket: WebSocket, text: String) {
            viewModelScope.launch { if (presence === webSocket) handleLive(text) }
        }
        // The server closing (e.g. a redeploy) arrives as onClosing; answer it and reconnect, or
        // onClosed never comes and the phone silently stops getting "run now" pushes.
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(1000, null)
            reconnect(webSocket)
        }
        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = reconnect(webSocket)
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = reconnect(webSocket)

        private fun reconnect(old: WebSocket) {
            viewModelScope.launch {
                delay(5000)
                // presence === old also stops a second reconnect (onClosing then onClosed).
                if (presence === old && target?.eventId == eventId) presence = api.openPresence(eventId, joinedUserId, this@PresenceListener)
            }
        }
    }

    override fun onCleared() = leave()

    private companion object {
        const val SOLO_LEAD_MS = 3000.0
        const val TAG = "ShowViewModel"
        /** While nothing is scheduled yet; a live "program_changed" or "run_now" ends the wait sooner. */
        const val PROGRAM_POLL_MS = 60_000L
        /** Changes arrive over the live channel; this slow re-download is the backup for a phone
         *  whose live connection was down at the time. */
        const val PROGRAM_REFRESH_MS = 300_000L
        /** A crowd re-downloads a changed program spread over 3 s, not all at once. */
        const val PROGRAM_CHANGED_SPREAD_MS = 3_000L
    }
}
