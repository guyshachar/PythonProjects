package com.refereex.cheerapp

import com.refereex.cheerapp.location.BeaconWindow
import com.refereex.cheerapp.location.IBeacon
import com.refereex.cheerapp.location.IBeaconId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class IBeaconTest {
    private fun frame(major: Int, minor: Int): ByteArray {
        val uuid = "f7826da64fa24e988024bc5b71e0893e".chunked(2).map { it.toInt(16).toByte() }
        return byteArrayOf(0x02, 0x15) + uuid.toByteArray() +
            byteArrayOf((major shr 8).toByte(), major.toByte(), (minor shr 8).toByte(), minor.toByte(), (-59).toByte())
    }

    @Test fun `parses uuid, major and minor from an iBeacon frame`() {
        assertEquals(IBeaconId("f7826da6-4fa2-4e98-8024-bc5b71e0893e", 513, 65535), IBeacon.parse(frame(513, 65535)))
    }

    @Test fun `rejects non-iBeacon payloads`() {
        assertNull(IBeacon.parse(byteArrayOf(0x02, 0x15, 0x00)))
        assertNull(IBeacon.parse(frame(1, 1).also { it[1] = 0x10 }))
    }

    @Test fun `window averages rssi per beacon and drops stale sightings`() {
        val w = BeaconWindow(windowMs = 10_000)
        val a = IBeaconId("u", 1, 0)
        val b = IBeaconId("u", 3, 0)
        w.add(a, -60, 0); w.add(a, -70, 5_000); w.add(b, -80, 9_000)
        assertEquals(listOf(-65.0, -80.0), w.snapshot(10_000).map { it.rssi })
        assertEquals(listOf(-80.0), w.snapshot(16_000).map { it.rssi }) // a's sightings aged out
    }
}
