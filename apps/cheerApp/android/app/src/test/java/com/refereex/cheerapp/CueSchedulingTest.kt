package com.refereex.cheerapp

import com.refereex.cheerapp.engine.CueScheduling
import com.refereex.cheerapp.engine.Decision
import com.refereex.cheerapp.model.Cue
import com.refereex.cheerapp.model.Timeline
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.Instant

class CueSchedulingTest {
    private fun cue(id: String, offset: Long, zones: List<String>, duration: Long = 100) =
        Cue(id, offset, duration, "screen_paint", JsonObject(emptyMap()), zones)

    private val show = Timeline(
        startAtUtc = "2026-12-20T18:00:00Z",
        cues = listOf(cue("c3", 3000, listOf("north")), cue("c1", 1000, listOf("ALL")), cue("c2", 2000, listOf("south"), 5000)),
    )

    @Test fun `plan filters to own zone plus ALL and sorts by fire time`() {
        val planned = CueScheduling.plan(show, "north")
        assertEquals(listOf("c1", "c3"), planned.map { it.cue.id })
        val start = Instant.parse("2026-12-20T18:00:00Z").toEpochMilli().toDouble()
        assertEquals(start + 1000, planned[0].targetServerMs, 0.0)
    }

    @Test fun `unscanned viewer gets only whole-venue cues`() {
        assertEquals(listOf("c1"), CueScheduling.plan(show, "ALL").map { it.cue.id })
    }

    @Test fun `decide coarse, fine, catch-up and drop windows`() {
        assertEquals(Decision.COARSE_WAIT, CueScheduling.decide(5000.0))
        assertEquals(Decision.FINE, CueScheduling.decide(1500.0))
        assertEquals(Decision.FINE, CueScheduling.decide(0.0))
        assertEquals(Decision.FINE, CueScheduling.decide(-1500.0)) // just missed: still fire
        assertEquals(Decision.DROP, CueScheduling.decide(-1501.0))
    }

    @Test fun `show end is the latest cue end, not the last cue's start`() {
        val start = Instant.parse("2026-12-20T18:00:00Z").toEpochMilli().toDouble()
        assertEquals(start + 7000, CueScheduling.showEndMs(show), 0.0)
    }

    @Test fun `fire-time scope follows the fan's current zone`() {
        val c3 = show.cues.first { it.id == "c3" } // north only
        assertEquals(true, CueScheduling.inScope(c3, "north"))
        assertEquals(false, CueScheduling.inScope(c3, "south"))
        assertEquals(listOf("c1", "c2", "c3"), CueScheduling.planAll(show).map { it.cue.id })
    }
}
