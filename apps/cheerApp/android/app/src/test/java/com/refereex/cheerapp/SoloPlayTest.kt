package com.refereex.cheerapp

import com.refereex.cheerapp.engine.CueScheduling
import com.refereex.cheerapp.model.Cue
import com.refereex.cheerapp.net.JoinLink
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SoloPlayTest {
    @Test fun `playing alone shows every effect whatever its seats`() {
        val seatOnly = Cue("a", 0, 1000, "screen_paint", JsonObject(emptyMap()), listOf("r01-s01"))
        assertTrue(CueScheduling.inScope(seatOnly, "*"))
        assertFalse(CueScheduling.inScope(seatOnly, "ALL"))
    }

    @Test fun `play links open a solo play`() {
        assertEquals("play_live_demo", JoinLink.parse("cheerapp://play?id=play_live_demo")?.soloPlayId)
        assertEquals("p1", JoinLink.parse("https://api-cheerapp.refereex.com/web/index.html?play=p1")?.soloPlayId)
        assertNull(JoinLink.parse("cheerapp://join?event=e1")?.soloPlayId)
    }
}
