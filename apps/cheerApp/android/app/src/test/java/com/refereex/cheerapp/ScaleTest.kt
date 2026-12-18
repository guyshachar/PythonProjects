package com.refereex.cheerapp

import com.refereex.cheerapp.location.LocationSignature
import com.refereex.cheerapp.model.BeaconReport
import com.refereex.cheerapp.model.GpsReport
import com.refereex.cheerapp.model.LocationReport
import com.refereex.cheerapp.model.SeatReport
import com.refereex.cheerapp.sync.OffsetEstimate
import com.refereex.cheerapp.sync.OffsetMath
import com.refereex.cheerapp.sync.Sample
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ScaleTest {
    @Test fun `clock check ignores a much noisier estimate`() {
        val held = OffsetEstimate(10.0, 40.0)
        assertTrue(OffsetMath.accept(70.0, held, 60_000))
        assertFalse(OffsetMath.accept(200.0, held, 60_000))
        assertTrue(OffsetMath.accept(200.0, held, 20 * 60_000L)) // too old: take it
        assertTrue(OffsetMath.accept(500.0, null, 0))
        assertEquals(5.0, OffsetMath.estimate(List(2) { Sample(30.0, 5.0) }, expected = 4).offsetMs, 0.0)
    }

    @Test fun `location signature ignores jitter but not moves`() {
        fun report(gps: GpsReport, beacons: List<BeaconReport>, seat: SeatReport? = null) =
            LocationSignature.of(LocationReport(userId = "u", gps = gps, beacons = beacons, seat = seat))
        val b1 = BeaconReport("u", 3, null, -60.0)
        val b2 = BeaconReport("u", 4, null, -70.0)
        val base = report(GpsReport(32.10001, 34.80001, 12.0), listOf(b1, b2))
        assertEquals(base, report(GpsReport(32.10003, 34.80002, 14.0), listOf(b1.copy(rssi = -58.0), b2)))
        assertNotEquals(base, report(GpsReport(32.1009, 34.8001, 12.0), listOf(b1, b2)))
        assertNotEquals(base, report(GpsReport(32.10001, 34.80001, 12.0), listOf(b2, b1)))
        assertNotEquals(base, report(GpsReport(32.10001, 34.80001, 12.0), listOf(b1, b2), SeatReport("A", "1", "2")))
    }
}
