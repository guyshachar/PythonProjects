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
    const val KEEP_FRACTION = 0.75
    val MIN_SAMPLES = ceil(SAMPLE_COUNT / 2.0).toInt()

    /** t0/t3 client send/receive, t1/t2 server receive/send - all epoch ms. */
    fun sample(t0: Long, t1: Long, t2: Long, t3: Long) = Sample(
        delayMs = ((t3 - t0) - (t2 - t1)).toDouble(),
        offsetMs = ((t1 - t0) + (t2 - t3)) / 2.0,
    )

    fun estimate(samples: List<Sample>): OffsetEstimate {
        require(samples.size >= MIN_SAMPLES) { "TimeSync: only ${samples.size}/$SAMPLE_COUNT /time samples succeeded" }
        val kept = samples.sortedBy { it.delayMs }.take(max(1, ceil(samples.size * KEEP_FRACTION).toInt()))
        val offsets = kept.map { it.offsetMs }.sorted()
        val mid = offsets.size / 2
        val median = if (offsets.size % 2 == 0) (offsets[mid - 1] + offsets[mid]) / 2 else offsets[mid]
        return OffsetEstimate(offsetMs = median, confidenceMs = kept.first().delayMs)
    }
}

class TimeSync(
    private val timeEndpoint: String,
    private val resyncIntervalMs: Long = 60_000,
) {
    private val http = OkHttpClient.Builder().callTimeout(3, TimeUnit.SECONDS).build()
    private val json = Json { ignoreUnknownKeys = true }
    private var job: Job? = null

    @Volatile var offsetMs: Double? = null
        private set
    @Volatile var confidenceMs: Double? = null
        private set

    val isSynced get() = offsetMs != null

    /** Suspends until the first estimate lands (throws if it can't), then resyncs in [scope]. */
    suspend fun start(scope: CoroutineScope) {
        apply(measure())
        job = scope.launch {
            while (isActive) {
                delay(resyncIntervalMs)
                // Keep the previous offset on a failed resync - stale-but-valid beats none.
                runCatching { measure() }.onSuccess { apply(it) }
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
    }

    private suspend fun measure(): OffsetEstimate = withContext(Dispatchers.IO) {
        val samples = mutableListOf<Sample>()
        var attempts = 0
        while (attempts < OffsetMath.SAMPLE_COUNT * 2 && samples.size < OffsetMath.SAMPLE_COUNT) {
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
        OffsetMath.estimate(samples)
    }
}
