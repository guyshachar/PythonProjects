package com.refereex.cheerapp.net

import android.net.Uri

import com.refereex.cheerapp.model.SeatReport

data class JoinTarget(
    val eventId: String,
    val qrToken: String?,
    val seat: SeatReport? = null,
    /** fans / supporters / public_crowd from the link; null -> the event's default. */
    val userType: String? = null,
    /** Set = play this catalog play on this phone alone (no event); eventId is then unused. */
    val soloPlayId: String? = null,
)

val USER_TYPES = setOf("fans", "supporters", "public_crowd")

/**
 * Parses what a zone QR code or join link can contain:
 *  - the web join URL the admin screen hands out: https://host/index.html?event=<id>&qr=<token>
 *  - the app link: cheerapp://join?event=<id>&qr=<token>
 *  - a seat link/QR: ...?event=<id>&gate=<g>&section=<s>&row=<r>&seat=<n>
 *  - any of these with &userType=fans|supporters|public_crowd (unknown values are ignored)
 *  - a play link: ...?play=<id> or cheerapp://play?id=<id> -> play it on this phone alone
 * Returns null for anything without an event or play id. Pure string parsing (no android.net.Uri) so
 * it's unit-testable on the JVM; [fromUri] adapts an incoming intent's Uri.
 */
object JoinLink {
    fun parse(raw: String): JoinTarget? {
        val query = raw.substringAfter('?', missingDelimiterValue = "").substringBefore('#')
        if (query.isEmpty()) return null
        val params = query.split('&').mapNotNull {
            val k = it.substringBefore('=')
            val v = it.substringAfter('=', "")
            if (k.isEmpty()) null else decode(k) to decode(v)
        }.toMap()
        // A play link (web ?play=<id>, app cheerapp://play?id=<id>): play it on this phone alone.
        if (params["event"].isNullOrBlank()) {
            val play = params["play"]?.takeIf { it.isNotBlank() }
                ?: params["id"]?.takeIf { it.isNotBlank() && raw.lowercase().startsWith("cheerapp://play") }
            if (play != null) return JoinTarget("solo", null, soloPlayId = play)
        }
        val event = params["event"]?.takeIf { it.isNotBlank() } ?: return null
        // A seat QR / seat link also carries section, row, seat (+ optional gate).
        val section = params["section"]?.takeIf { it.isNotBlank() }
        val row = params["row"]?.takeIf { it.isNotBlank() }
        val seatNo = params["seat"]?.takeIf { it.isNotBlank() }
        val seat = if (section != null && row != null && seatNo != null) {
            SeatReport(section, row, seatNo, params["gate"]?.takeIf { it.isNotBlank() })
        } else null
        return JoinTarget(event, params["qr"]?.takeIf { it.isNotBlank() }, seat, params["userType"]?.takeIf { it in USER_TYPES })
    }

    fun fromUri(uri: Uri?): JoinTarget? = uri?.toString()?.let(::parse)

    private fun decode(s: String) = java.net.URLDecoder.decode(s, "UTF-8")
}
