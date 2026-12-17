package com.refereex.cheerapp

import com.refereex.cheerapp.sync.OffsetMath
import com.refereex.cheerapp.sync.Sample
import org.junit.Assert.assertEquals
import org.junit.Test

class OffsetMathTest {
    @Test fun `sample computes delay and offset like SNTP`() {
        // Client clock 100ms behind the server, 20ms each way, 2ms server processing.
        val s = OffsetMath.sample(t0 = 1000, t1 = 1120, t2 = 1122, t3 = 1042)
        assertEquals(40.0, s.delayMs, 0.0)
        assertEquals(100.0, s.offsetMs, 0.0)
    }

    @Test fun `keeps lowest-delay 75 percent and takes the true median`() {
        val samples = listOf(
            Sample(10.0, 100.0), Sample(12.0, 102.0), Sample(14.0, 98.0), Sample(16.0, 104.0),
            Sample(18.0, 96.0), Sample(20.0, 106.0),
            Sample(500.0, 900.0), Sample(600.0, -900.0), // high-delay outliers, discarded
        )
        val e = OffsetMath.estimate(samples)
        // kept 6 offsets sorted: 96,98,100,102,104,106 -> median (100+102)/2
        assertEquals(101.0, e.offsetMs, 0.0)
        assertEquals(10.0, e.confidenceMs, 0.0)
    }

    @Test(expected = IllegalArgumentException::class)
    fun `too few samples fails instead of trusting a weak estimate`() {
        OffsetMath.estimate(listOf(Sample(10.0, 1.0), Sample(10.0, 2.0), Sample(10.0, 3.0)))
    }
}
