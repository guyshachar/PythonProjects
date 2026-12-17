package com.refereex.cheerapp

import com.refereex.cheerapp.model.SeatReport
import com.refereex.cheerapp.net.JoinLink
import com.refereex.cheerapp.net.JoinTarget
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class JoinLinkTest {
    @Test fun `parses the web join link the admin screen hands out`() {
        assertEquals(
            JoinTarget("event_86c350edfc4e", "7H8Ysa-v_Kd"),
            JoinLink.parse("http://localhost:8080/index.html?event=event_86c350edfc4e&qr=7H8Ysa-v_Kd"),
        )
    }

    @Test fun `parses the app link and tolerates a missing qr`() {
        assertEquals(JoinTarget("e1", null), JoinLink.parse("cheerapp://join?event=e1"))
        assertEquals(JoinTarget("e1", null), JoinLink.parse("cheerapp://join?event=e1&qr="))
    }

    @Test fun `decodes percent-encoding and ignores fragments`() {
        assertEquals(JoinTarget("a b", "x/y"), JoinLink.parse("https://h/?qr=x%2Fy&event=a%20b#top"))
    }

    @Test fun `rejects anything without an event`() {
        assertNull(JoinLink.parse("https://example.com/"))
        assertNull(JoinLink.parse("hello"))
        assertNull(JoinLink.parse("https://h/?qr=abc"))
    }

    @Test fun `parses a seat link with optional gate`() {
        assertEquals(
            JoinTarget("heart_demo", null, SeatReport("A", "3", "7", "G2")),
            JoinLink.parse("cheerapp://join?event=heart_demo&gate=G2&section=A&row=3&seat=7"),
        )
        assertEquals(null, JoinLink.parse("cheerapp://join?event=e&section=A&row=3")?.seat) // incomplete seat ignored
    }

    @Test fun `parses a known user type and ignores unknown ones`() {
        assertEquals("supporters", JoinLink.parse("https://h/index.html?event=e&userType=supporters")?.userType)
        assertNull(JoinLink.parse("https://h/index.html?event=e&userType=vip")?.userType)
        assertNull(JoinLink.parse("https://h/index.html?event=e")?.userType)
    }
}
