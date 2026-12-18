package com.refereex.cheerapp.engine

import android.os.Handler
import android.os.Looper
import android.util.Log
import com.refereex.cheerapp.model.Cue
import com.refereex.cheerapp.model.Timeline
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.yield
import java.time.Instant

data class PlannedCue(val cue: Cue, val targetServerMs: Double)

enum class Decision { COARSE_WAIT, FINE, DROP }

/**
 * Pure scheduling rules, shared in spirit with web/src/cueEngine.js and ios CueEngine.swift
 * (docs/SYNC_DESIGN.md §3, §6). Kept free of Android types so it's JVM-unit-testable.
 */
object CueScheduling {
    const val COARSE_LEAD_MS = 1500.0 // switch from a cheap sleep to the fine loop this far out
    const val CATCH_UP_GRACE_MS = 1500.0 // fire a just-missed cue instead of skipping it
    const val SPIN_WINDOW_MS = 3.0 // final stretch is spun, not slept: delay() overshoots by ms

    fun plan(show: Timeline, zoneId: String): List<PlannedCue> {
        val startAtMs = Instant.parse(show.startAtUtc).toEpochMilli().toDouble()
        return show.cues
            .filter { zoneId == "*" || "ALL" in it.zones || zoneId in it.zones }
            .map { PlannedCue(it, startAtMs + it.offsetMs) }
            .sortedBy { it.targetServerMs }
    }

    /** Is [cue] for a fan currently in [zoneId]? Checked at fire time (zones can change mid-show). */
    /** zoneId "*" = playing on this phone alone: every effect, whatever seats it's for. */
    fun inScope(cue: Cue, zoneId: String) = zoneId == "*" || "ALL" in cue.zones || zoneId in cue.zones

    /** Every cue, sorted by fire time; zone scope is applied at fire time via [inScope]. */
    fun planAll(show: Timeline): List<PlannedCue> {
        val startAtMs = Instant.parse(show.startAtUtc).toEpochMilli().toDouble()
        return show.cues.map { PlannedCue(it, startAtMs + it.offsetMs) }.sortedBy { it.targetServerMs }
    }

    fun decide(msUntil: Double): Decision = when {
        msUntil > COARSE_LEAD_MS -> Decision.COARSE_WAIT
        msUntil < -CATCH_UP_GRACE_MS -> Decision.DROP
        else -> Decision.FINE
    }

    /** End of the show in server-time ms: the latest cue's offset + duration. */
    fun showEndMs(show: Timeline): Double {
        val startAtMs = Instant.parse(show.startAtUtc).toEpochMilli().toDouble()
        return startAtMs + (show.cues.maxOfOrNull { it.offsetMs + it.durationMs } ?: 0L)
    }
}

/** Something that renders one cue type. May return a cancel fn so stop() can cut it off. */
fun interface CueRenderer {
    fun fire(cue: Cue): (() -> Unit)?
}

/**
 * Two-stage scheduler: coroutine delay() while far out (re-evaluated each wake, so a mid-wait
 * clock resync self-corrects), then a short sleep + spin for the final few ms. Every pending
 * cue re-reads [serverNow] each iteration, never a cached target-in-local-time.
 *
 * Renderers run on the main thread (posted to the front of its queue) - ExoPlayer and the
 * Compose stage state are main-thread objects; the torch would work from anywhere.
 */
class CueEngine(
    show: Timeline,
    /** Current zone, read at fire time - LocationReporter can move a fan between zones mid-show. */
    private val zoneId: () -> String,
    private val serverNow: () -> Double,
    private val renderers: Map<String, CueRenderer>,
) {
    private val pending = CueScheduling.planAll(show)
    private val main = Handler(Looper.getMainLooper())
    private val active = mutableSetOf<() -> Unit>()
    private var job: Job? = null

    fun start(scope: CoroutineScope) {
        job = scope.launch(Dispatchers.Default) {
            for (planned in pending) {
                runOne(planned)
                if (!isActive) return@launch
            }
        }
    }

    fun stop() {
        job?.cancel()
        job = null
        main.post {
            active.forEach { it() }
            active.clear()
        }
    }

    private suspend fun runOne(planned: PlannedCue) {
        while (true) {
            val msUntil = planned.targetServerMs - serverNow()
            when (CueScheduling.decide(msUntil)) {
                Decision.COARSE_WAIT -> delay((msUntil - CueScheduling.COARSE_LEAD_MS).toLong().coerceAtLeast(1))
                Decision.DROP -> return
                Decision.FINE -> {
                    if (msUntil > CueScheduling.SPIN_WINDOW_MS) {
                        delay((msUntil - CueScheduling.SPIN_WINDOW_MS).toLong().coerceAtLeast(1))
                    } else {
                        while (serverNow() < planned.targetServerMs) yield()
                        fire(planned.cue)
                        return
                    }
                }
            }
        }
    }

    private fun fire(cue: Cue) {
        if (!CueScheduling.inScope(cue, zoneId())) return
        val renderer = renderers[cue.type]
        if (renderer == null) {
            Log.w(TAG, "no renderer for cue type ${cue.type} (${cue.id})")
            return
        }
        main.postAtFrontOfQueue {
            val cancel = runCatching { renderer.fire(cue) }
                .onFailure { Log.w(TAG, "cue ${cue.id} failed", it) }
                .getOrNull() ?: return@postAtFrontOfQueue
            active += cancel
            main.postDelayed({ active -= cancel }, cue.durationMs + 50)
        }
    }

    private companion object { const val TAG = "CueEngine" }
}
