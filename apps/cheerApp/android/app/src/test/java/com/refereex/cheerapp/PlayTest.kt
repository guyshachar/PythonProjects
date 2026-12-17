package com.refereex.cheerapp

import com.refereex.cheerapp.model.Play
import com.refereex.cheerapp.model.Program
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

class PlayTest {
    private val json = Json { ignoreUnknownKeys = true }

    // Same shape as GET /events/{id}/program.
    private val wire = """
        {"eventId":"e","plays":[
          {"scheduleId":"s1","startAtUtc":"2026-12-20T18:00:00Z","play":{
            "schemaVersion":"v2","playId":"p1","clientId":"c","name":"Wave","updatedAt":"2026-12-17T09:00:00Z",
            "assets":[{"assetId":"logo","type":"image","url":"http://localhost:5100/assets/logo.png"}],
            "actions":[
              {"id":"a1","offsetMs":0,"durationMs":1000,"type":"photo","params":{"assetId":"logo"},"zones":["ALL"]},
              {"id":"a2","offsetMs":1000,"durationMs":500,"type":"screen_paint","params":{"hex":"#FF0000"},"zones":["north"]}
            ]}},
          {"scheduleId":"s2","startAtUtc":"2026-12-20T19:00:00Z","play":{
            "playId":"p1","clientId":"c","name":"Wave","updatedAt":"2026-12-17T09:00:00Z","assets":[],"actions":[]}}
        ]}
    """.trimIndent()

    @Test fun `decodes a program with the same play scheduled twice`() {
        val program = json.decodeFromString(Program.serializer(), wire)
        assertEquals(listOf("s1", "s2"), program.plays.map { it.scheduleId })
        assertEquals("2026-12-20T19:00:00Z", program.plays[1].timeline().startAtUtc)
    }

    @Test fun `asset ids are namespaced per play, in assets and effects alike`() {
        val sp = json.decodeFromString(Program.serializer(), wire).plays[0]
        assertEquals(listOf("p1/logo"), sp.play.namespacedAssets().map { it.assetId })
        val cues = sp.timeline().cues
        assertEquals("p1/logo", cues[0].assetId)
        assertEquals("#FF0000", cues[1].hex) // non-asset effects untouched
    }

    @Test fun `effects carry their hint, and the old actions name still reads`() {
        val play = json.decodeFromString(Play.serializer(), """
            {"playId":"p","clientId":"c","name":"N","effects":[{"id":"w","offsetMs":0,"durationMs":3000,
             "type":"screen_paint","params":{"hex":"#00FF00"},"zones":["ALL"],"hint":"Raise your phone!"}]}
        """.trimIndent())
        assertEquals("Raise your phone!", play.effects.single().hint)
        val old = json.decodeFromString(Program.serializer(), wire).plays[0].play
        assertEquals(2, old.effects.size)
        assertEquals(null, old.effects[0].hint)
    }

    @Test fun `editing the play or moving the run changes its version`() {
        val sp = json.decodeFromString(Program.serializer(), wire).plays[0]
        assertNotEquals(sp.version, sp.copy(startAtUtc = "2026-12-20T18:05:00Z").version)
        assertNotEquals(sp.version, sp.copy(play = sp.play.copy(updatedAt = "2026-12-17T10:00:00Z")).version)
    }
}
