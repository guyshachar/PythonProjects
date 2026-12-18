package com.refereex.cheerapp.location

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Looper
import android.util.Log
import androidx.core.content.ContextCompat
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.refereex.cheerapp.model.BeaconReport
import com.refereex.cheerapp.model.GpsReport
import com.refereex.cheerapp.model.LocationReport
import com.refereex.cheerapp.model.LocationResultDto
import com.refereex.cheerapp.model.SeatReport
import com.refereex.cheerapp.net.ApiClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.security.SecureRandom

/**
 * Collects this phone's location signals - zone QR token, BLE iBeacons, GPS - and reports them
 * to POST /events/{id}/location - checked every [REPORT_INTERVAL_MS], sent only when they
 * changed ([LocationSignature]) or every [HEARTBEAT_MS] so the phone still counts as located.
 * At stadium scale this cuts location traffic by an order of magnitude. The backend fuses them into one
 * zone (backend/app/location.py) and [onZone] receives it; the cue engine reads the latest zone
 * at fire time, so a fan who moves stands gets their new zone's cues.
 *
 * Each signal is optional: no location permission -> no GPS/beacons, QR (if scanned) still
 * works; no signals at all -> zone stays "ALL" (whole-venue cues only).
 *
 * userId is random per join and kept in memory only - anonymous, gone when the session ends
 * (docs/LOCATION_ID.md "Privacy").
 */
class LocationReporter(
    private val context: Context,
    private val api: ApiClient,
    private val eventId: String,
    private val qrToken: String?,
    private val onZone: (LocationResultDto) -> Unit,
) {
    val userId: String = "and_" + ByteArray(12).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }

    private val fused = LocationServices.getFusedLocationProviderClient(context)
    private val beacons = BeaconWindow()
    @Volatile private var gps: GpsReport? = null
    /** Fan-entered seat; re-sent with every report while set (outranks all other signals). */
    @Volatile var seat: SeatReport? = null
        private set
    @Volatile private var clearSeat = false
    private var job: Job? = null
    private var scanning = false
    private var sentSignature: LocationSignature? = null
    private var sentAt = 0L

    private val locationCallback = object : LocationCallback() {
        override fun onLocationResult(result: LocationResult) {
            result.lastLocation?.let { gps = GpsReport(it.latitude, it.longitude, it.accuracy.toDouble()) }
        }
    }

    private val scanCallback = object : ScanCallback() {
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            val data = result.scanRecord?.getManufacturerSpecificData(IBeacon.APPLE_COMPANY_ID) ?: return
            IBeacon.parse(data)?.let { beacons.add(it, result.rssi, System.currentTimeMillis()) }
        }
    }

    fun start(scope: CoroutineScope) {
        startGps()
        startBeaconScan()
        job = scope.launch {
            report(force = true)
            while (isActive) {
                delay(REPORT_INTERVAL_MS)
                report(force = false)
            }
        }
    }

    fun stop() {
        job?.cancel()
        job = null
        fused.removeLocationUpdates(locationCallback)
        stopBeaconScan()
    }

    /** Set or clear (null) the seat and report immediately; returns the server's answer, or null offline. */
    suspend fun setSeat(newSeat: SeatReport?): LocationResultDto? {
        seat = newSeat
        clearSeat = newSeat == null
        return report(force = true)
    }

    private suspend fun report(force: Boolean): LocationResultDto? {
        val now = System.currentTimeMillis()
        val body = LocationReport(
            userId = userId,
            qrToken = qrToken,
            gps = gps,
            beacons = beacons.snapshot(now),
            seat = seat,
            clearSeat = clearSeat,
        )
        val signature = LocationSignature.of(body)
        if (!force && signature == sentSignature && now - sentAt < HEARTBEAT_MS) return null
        return runCatching { api.reportLocation(eventId, body) }
            .onSuccess {
                clearSeat = false
                sentSignature = signature
                sentAt = now
                onZone(it)
            }
            .onFailure { Log.d(TAG, "location report failed: ${it.message}") }
            .getOrNull()
    }

    private fun has(permission: String) =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    @SuppressLint("MissingPermission") // checked just above each call
    private fun startGps() {
        if (!has(Manifest.permission.ACCESS_FINE_LOCATION) && !has(Manifest.permission.ACCESS_COARSE_LOCATION)) return
        val request = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, GPS_INTERVAL_MS)
            .setMinUpdateIntervalMillis(GPS_INTERVAL_MS / 2)
            .build()
        runCatching { fused.requestLocationUpdates(request, locationCallback, Looper.getMainLooper()) }
    }

    @SuppressLint("MissingPermission")
    private fun startBeaconScan() {
        val canScan = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            has(Manifest.permission.BLUETOOTH_SCAN) && has(Manifest.permission.ACCESS_FINE_LOCATION)
        } else {
            has(Manifest.permission.ACCESS_FINE_LOCATION)
        }
        if (!canScan) return
        val scanner = (context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)
            ?.adapter?.takeIf { it.isEnabled }?.bluetoothLeScanner ?: return
        // Filter to the iBeacon frame prefix (0x02 0x15) so the scan callback only sees beacons.
        val filter = ScanFilter.Builder()
            .setManufacturerData(IBeacon.APPLE_COMPANY_ID, byteArrayOf(0x02, 0x15), byteArrayOf(0xFF.toByte(), 0xFF.toByte()))
            .build()
        val settings = ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build()
        runCatching {
            scanner.startScan(listOf(filter), settings, scanCallback)
            scanning = true
        }
    }

    @SuppressLint("MissingPermission")
    private fun stopBeaconScan() {
        if (!scanning) return
        scanning = false
        runCatching {
            (context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)
                ?.adapter?.bluetoothLeScanner?.stopScan(scanCallback)
        }
    }

    private companion object {
        const val TAG = "LocationReporter"
        const val REPORT_INTERVAL_MS = 10_000L
        const val HEARTBEAT_MS = 60_000L
        const val GPS_INTERVAL_MS = 5_000L
    }
}

data class IBeaconId(val uuid: String, val major: Int, val minor: Int)

/** iBeacon frame parsing - pure, JVM-testable. */
object IBeacon {
    const val APPLE_COMPANY_ID = 0x004C

    /** [data] = manufacturer-specific payload after the company id: 0x02 0x15 uuid(16) major(2) minor(2) txPower(1). */
    fun parse(data: ByteArray): IBeaconId? {
        if (data.size < 23 || data[0] != 0x02.toByte() || data[1] != 0x15.toByte()) return null
        val hex = (2 until 18).joinToString("") { "%02x".format(data[it]) }
        val uuid = "${hex.substring(0, 8)}-${hex.substring(8, 12)}-${hex.substring(12, 16)}-${hex.substring(16, 20)}-${hex.substring(20)}"
        val major = ((data[18].toInt() and 0xFF) shl 8) or (data[19].toInt() and 0xFF)
        val minor = ((data[20].toInt() and 0xFF) shl 8) or (data[21].toInt() and 0xFF)
        return IBeaconId(uuid, major, minor)
    }
}

/**
 * Sliding window of beacon sightings: each report sends one mean RSSI per beacon seen in the
 * last [windowMs], smoothing per-advertisement RSSI noise before the server's zone choice.
 */
class BeaconWindow(private val windowMs: Long = 10_000) {
    private val sightings = mutableListOf<Triple<IBeaconId, Int, Long>>()

    @Synchronized fun add(id: IBeaconId, rssi: Int, atMs: Long) {
        sightings += Triple(id, rssi, atMs)
    }

    @Synchronized fun snapshot(nowMs: Long): List<BeaconReport> {
        sightings.removeAll { nowMs - it.third > windowMs }
        return sightings.groupBy { it.first }.map { (id, list) ->
            BeaconReport(id.uuid, id.major, id.minor, list.map { it.second }.average())
        }.sortedByDescending { it.rssi }.take(32)
    }
}

/**
 * What a location report says, reduced to what can change the zone: GPS rounded to ~10 m and
 * accuracy by power of two, and which beacons are heard (strongest first), not their exact
 * signal strength. Equal signatures -> no need to report again yet. Same rule as iOS and web.
 */
data class LocationSignature(
    val qrToken: String?,
    val seat: SeatReport?,
    val clearSeat: Boolean,
    val gps: List<Long>?,
    val strongestBeacon: String?,
    val beaconSet: List<String>,
) {
    companion object {
        fun of(r: LocationReport): LocationSignature {
            val ids = r.beacons.map { "${it.major}/${it.minor ?: -1}" }
            return LocationSignature(
                qrToken = r.qrToken,
                seat = r.seat,
                clearSeat = r.clearSeat,
                gps = r.gps?.let { listOf(Math.round(it.lat * 10_000), Math.round(it.lng * 10_000),
                    Math.round(kotlin.math.log2(maxOf(1.0, it.accuracyM)))) },
                strongestBeacon = ids.firstOrNull(),
                beaconSet = ids.sorted(),
            )
        }
    }
}
