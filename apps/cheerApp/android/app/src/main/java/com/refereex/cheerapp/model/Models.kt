package com.refereex.cheerapp.model

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonNames
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.double
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonPrimitive

// Mirrors shared/play.schema.json (the wire contract every client and the backend share) and
// backend/app/models.py (schema v2). Timestamps stay ISO-8601 strings on the wire and are
// parsed where used.
//
// Data model: a Client (team/club/theater/stadium) owns Events and a library of Plays. A Play is
// a reusable, undated list of effects (flash, screen_paint, photo, audio, video). An Event
// schedules any number of plays, each run with its own start time - the event's Program - and
// has Users (fans/supporters/public_crowd).

@Serializable
data class Zone(val zoneId: String, val label: String, val qrToken: String? = null)

@Serializable
data class Event(
    val eventId: String,
    val clientId: String? = null,
    val name: String,
    val venue: String,
    val eventType: String? = null,
    val defaultUserType: String? = null,
    val startTimeUtc: String,
    val zones: List<Zone> = emptyList(),
)

@Serializable
data class Asset(val assetId: String, val type: String, val url: String, val sha256: String? = null)

/** One action of a play ("cue" in the engine's vocabulary). */
@Serializable
data class Cue(
    val id: String,
    val offsetMs: Long,
    val durationMs: Long,
    val type: String,
    val params: JsonObject,
    val zones: List<String>,
    /** Optional text shown on the fan's screen while the effect runs. */
    val hint: String? = null,
) {
    val assetId: String? get() = params["assetId"]?.jsonPrimitive?.content
    val hex: String? get() = params["hex"]?.jsonPrimitive?.content
    val frequencyHz: Double get() = params["frequencyHz"]?.jsonPrimitive?.double ?: 4.0
    val volume: Float? get() = params["volume"]?.jsonPrimitive?.doubleOrNull?.toFloat()
}

@Serializable
data class Play(
    val schemaVersion: String = "v2",
    val playId: String,
    val clientId: String,
    val name: String,
    val description: String? = null,
    val assets: List<Asset> = emptyList(),
    // "actions" is the pre-rename name, still read if a server only sends it.
    @OptIn(ExperimentalSerializationApi::class) @JsonNames("actions")
    val effects: List<Cue> = emptyList(),
    val updatedAt: String? = null,
) {
    /**
     * The same play can be scheduled more than once, and different plays may reuse asset ids,
     * so the asset store keys assets by "playId/assetId"; effects are rewritten to match.
     */
    fun namespacedAssets(): List<Asset> = assets.map { it.copy(assetId = assetKey(it.assetId)) }

    fun namespacedEffects(): List<Cue> = effects.map { a ->
        val id = a.assetId ?: return@map a
        a.copy(params = JsonObject(a.params + ("assetId" to JsonPrimitive(assetKey(id)))))
    }

    private fun assetKey(assetId: String) = "$playId/$assetId"
}

/** One scheduled run of a play in an event. */
@Serializable
data class ScheduledPlay(val scheduleId: String, val startAtUtc: String, val play: Play) {
    /** Changes when the play is edited or the run is moved: the engine must be rebuilt. */
    val version: String get() = "${play.updatedAt}|$startAtUtc"

    fun timeline() = Timeline(startAtUtc, play.namespacedEffects())
}

/** Everything the phone runs for an event: every scheduled play, in start order. */
@Serializable
data class Program(val eventId: String, val plays: List<ScheduledPlay> = emptyList())

/** A play anyone may run on their own phone (GET /catalog/plays). */
@Serializable
data class CatalogPlay(val playId: String, val name: String, val durationMs: Long = 0)

/** What one CueEngine runs: a start time and the actions, offsets relative to it. */
data class Timeline(val startAtUtc: String, val cues: List<Cue>)

@Serializable
data class JoinRequest(
    val userId: String,
    val userType: String? = null,
    val allowedEffectTypes: List<String>? = null,
    // The phone, for the admin's device list (model name, never a hardware id).
    val platform: String? = "android",
    val deviceModel: String? = DeviceDescription.model,
    val appVersion: String? = DeviceDescription.appVersion,
)

object DeviceDescription {
    /** e.g. "Google Pixel 10 Pro · Android 16" */
    val model: String = "${android.os.Build.MANUFACTURER.replaceFirstChar { it.uppercase() }} ${android.os.Build.MODEL} · Android ${android.os.Build.VERSION.RELEASE}"
    /** e.g. "3.0 (1)"; set by MainActivity from the installed package. */
    var appVersion: String? = null
}

@Serializable
data class EventUser(val eventId: String, val userId: String, val userType: String)

@Serializable
data class TimeResponse(val t1: Long, val t2: Long)

@Serializable
data class CheckinRequest(val qrToken: String)

@Serializable
data class CheckinResponse(val zoneId: String)

// --- Location (POST /events/{id}/location) ---------------------------------

@Serializable
data class GpsReport(val lat: Double, val lng: Double, val accuracyM: Double)

@Serializable
data class BeaconReport(val uuid: String, val major: Int, val minor: Int? = null, val rssi: Double)

/** Gate/section/row/seat from the fan (typed, or from a seat QR). Resolved to a zone server-side. */
@Serializable
data class SeatReport(val section: String, val row: String, val seat: String, val gate: String? = null)

@Serializable
data class LocationReport(
    val userId: String,
    val qrToken: String? = null,
    val gps: GpsReport? = null,
    val beacons: List<BeaconReport> = emptyList(),
    val seat: SeatReport? = null,
    val clearSeat: Boolean = false,
)

@Serializable
data class LocationResultDto(
    val zoneId: String? = null,
    val source: String,
    val confidence: String,
    val inVenue: Boolean? = null,
    val seatRecognized: Boolean? = null,
)
