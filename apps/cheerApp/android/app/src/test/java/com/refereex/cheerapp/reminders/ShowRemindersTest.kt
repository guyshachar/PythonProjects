package com.refereex.cheerapp.reminders

import com.refereex.cheerapp.model.Play
import com.refereex.cheerapp.model.ScheduledPlay
import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.Instant

class ShowRemindersTest {
    private val now = 2_000_000_000_000L
    private fun run(id: String, inSec: Long) =
        ScheduledPlay(id, Instant.ofEpochMilli(now + inSec * 1000).toString(), Play(playId = "p", clientId = "c", name = "Red Heart"))

    @Test
    fun twoRemindersPerUpcomingShow() {
        val plan = ShowReminders.plan("e", listOf(run("past", -60), run("soon", 100), run("later", 900)), now)
        assertEquals(listOf("show-e-soon-30", "show-e-later-180", "show-e-later-30"), plan.map { it.id })
        assertEquals(listOf(now + 70_000, now + 720_000, now + 870_000), plan.map { it.fireAtMs })
    }

    @Test
    fun capsTheNumberOfShows() {
        val plays = (1..40).map { run("s$it", it * 600L) }
        assertEquals(ShowReminders.MAX_SHOWS * 2, ShowReminders.plan("e", plays, now).size)
    }
}
