package com.refereex.cheerapp.sync

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import com.refereex.cheerapp.model.TimeResponse
import okhttp3.OkHttpClient
import okhttp3.Request
import java.util.concurrent.TimeUnit
import kotlin.math.ceil
import kotlin.math.max

/**
 * SNTP-style clock offset against the backend's /time endpoint. Keep behaviorally identical to
 * web/src/timeSync.js and ios/Sources/TimeSyncService.swift (docs/SYNC_DESIGN.md §1-2): 8
 * samples, keep the lowest-delay 75%, take the true median offset, confidence = best delay.
 */
data class Sample(val delayMs: Double, val offsetMs: Double)

data class OffsetEstimate(val offsetMs: Double, val confidenceMs: Double)

object OffsetMath {
    const val SAMPLE_COUNT = 8
    /** Later checks use fewer round trips: at stadium scale every /time call counts, and the
     *  clock barely drifts between checks (web and iOS do the same). */
    const val RESYNC_SAMPLE_COUNT = 4
    const val KEEP_FRACTION = 0.75
    const val MAX_ESTIMATE_AGE_MS = 15 * 60_000L

    /** Take a new estimate unless it's much noisier than a recent one we already hold. */
    fun accept(newConfidenceMs: Double, current: OffsetEstimate?, currentAgeMs: Long): Boolean {
        if (current == null || currentAgeMs > MAX_ESTIMATE_AGE_MS) return true
        return newConfidenceMs <= maxOf(current.confidenceMs * 2, current.confidenceMs + 30)
    }

    /** t0/t3 client send/receive, t1/t2 server receive/send - all epoch ms. */
    fun sample(t0: Long, t1: Long, t2: Long, t3: Long) = Sample(
        delayMs = ((t3 - t0) - (t2 - t1)).toDouble(),
        offsetMs = ((t1 - t0) + (t2 - t3)) / 2.0,
    )

    fun estimate(samples: List<Sample>, expected: Int = SAMPLE_COUNT): OffsetEstimate {
        require(samples.size >= ceil(expected / 2.0).toInt()) { "TimeSync: only ${samples.size}/$expected /time samples succeeded" }
        val kept = samples.sortedBy { it.delayMs }.take(max(1, ceil(samples.size * KEEP_FRACTION).toInt()))
        val offsets = kept.map { it.offsetMs }.sorted()
        val mid = offsets.size / 2
        val median = if (offsets.size % 2 == 0) (offsets[mid - 1] + offsets[mid]) / 2 else offsets[mid]
        return OffsetEstimate(offsetMs = median, confidenceMs = kept.first().delayMs)
    }
}

class TimeSync(
    private val timeEndpoint: String,
    private val resyncIntervalMs: Long = 300_000,
) {
    private val http = OkHttpClient.Builder().callTimeout(3, TimeUnit.SECONDS).build()
    private val json = Json { ignoreUnknownKeys = true }
    private var job: Job? = null

    @Volatile var offsetMs: Double? = null
        private set
    @Volatile var confidenceMs: Double? = null
        private set
    @Volatile private var sampledAt = 0L

    val isSynced get() = offsetMs != null

    /** Suspends until the first estimate lands (throws if it can't), then resyncs in [scope]. */
    suspend fun start(scope: CoroutineScope) {
        apply(measure(OffsetMath.SAMPLE_COUNT))
        job = scope.launch {
            while (isActive) {
                delay(resyncIntervalMs)
                // Keep the previous offset on a failed or noisy check - stale-but-valid beats none.
                runCatching { measure(OffsetMath.RESYNC_SAMPLE_COUNT) }.onSuccess { e ->
                    val current = offsetMs?.let { o -> confidenceMs?.let { OffsetEstimate(o, it) } }
                    if (OffsetMath.accept(e.confidenceMs, current, System.currentTimeMillis() - sampledAt)) apply(e)
                }
            }
        }
    }

    fun stop() {
        job?.cancel()
        job = null
    }

    /** Best current estimate of server time, epoch ms. */
    fun serverNow(): Double {
        val offset = offsetMs ?: error("TimeSync: not synced yet")
        return System.currentTimeMillis() + offset
    }

    private fun apply(e: OffsetEstimate) {
        offsetMs = e.offsetMs
        confidenceMs = e.confidenceMs
        sampledAt = System.currentTimeMillis()
    }

    private suspend fun measure(count: Int): OffsetEstimate = withContext(Dispatchers.IO) {
        val samples = mutableListOf<Sample>()
        var attempts = 0
        while (attempts < count * 2 && samples.size < count) {
            attempts++
            runCatching {
                val req = Request.Builder().url(timeEndpoint).header("Cache-Control", "no-store").build()
                val t0 = System.currentTimeMillis()
                val body = http.newCall(req).execute().use { it.body.string() }
                val t3 = System.currentTimeMillis()
                val r = json.decodeFromString(TimeResponse.serializer(), body)
                OffsetMath.sample(t0, r.t1, r.t2, t3)
            }.onSuccess { samples += it }
        }
        OffsetMath.estimate(samples, count)
    }
}
