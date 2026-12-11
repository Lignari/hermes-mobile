package org.hermesmobile.app.data

import okhttp3.Request
import org.junit.Assert.*
import org.junit.Test

class ProfileRequestTest {
    private val gateway = Gateway("https://fixture.invalid", "synthetic-access", "sha256/" + "A".repeat(43) + "=")

    private fun viewRequest(ref: String, session: String, cursor: String?): Request {
        // Baseline has no profile-aware factory. Compare its actual request builder
        // to the same addressed read required after the additive change.
        val path = "/sessions/${Gateway.segment(session)}/view?limit=15" +
            (cursor?.let { "&cursor=${Gateway.segment(it)}" } ?: "")
        val method = Gateway::class.java.methods.singleOrNull { it.name.startsWith("profileViewRequest") }
        return if (method == null) gateway.ordinaryRequest(path).get().build()
        else method.invoke(gateway, ref, session, cursor) as Request
    }

    @Test fun addressedReadUsesExactHeaderAndLiteralSessionAndLeavesLegacyUnchanged() {
        val id = "  same/%2F?+ż  "
        val ref = "route-B~9"
        val cursor = "literal%2F +/="
        val request = viewRequest(ref, id, cursor)
        assertEquals(ref, request.header("X-Hermes-Profile-Ref"))
        assertEquals(listOf("mobile", "v1", "sessions", id, "view"), request.url.pathSegments)
        assertEquals(cursor, request.url.queryParameter("cursor"))
        assertEquals("15", request.url.queryParameter("limit"))
        assertEquals("Bearer synthetic-access", request.header("Authorization"))
        assertEquals("2", request.header("X-Hermes-Mobile-Protocol"))
        assertEquals("GET", request.method)
        assertNull(gateway.ordinaryRequest("/sessions").build().header("X-Hermes-Profile-Ref"))
    }

    @Test fun ambiguousSegmentsAndNonLiteralHeaderAreRefused() {
        for ((ref, id) in listOf("r-A" to "..", "r-A" to ".", " r-A" to "id", "r-A\nX" to "id")) {
            val failure = runCatching { viewRequest(ref, id, null) }.exceptionOrNull()
            assertTrue(failure is java.lang.reflect.InvocationTargetException && failure.cause is IllegalArgumentException)
        }
    }

    @Test fun profileSubmitAndReceiptRejectInvalidIdentifiers() {
        assertTrue(runCatching { gateway.profileSubmit(" r-A", "sess", "sub-1", "hi") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gateway.profileSubmit("r-A", "..", "sub-1", "hi") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gateway.profileSubmit("r-A", "sess", "..", "hi") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gateway.profileSubmit("r-A", "sess", "sub-1", "   ") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gateway.profileReceipt("r-A", "..", ViewReadBudget()) }.exceptionOrNull() is IllegalArgumentException)
    }
}
