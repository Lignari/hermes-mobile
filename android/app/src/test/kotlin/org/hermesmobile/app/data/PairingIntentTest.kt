package org.hermesmobile.app.data

import org.junit.Assert.*
import org.junit.Test

class PairingIntentTest {
    // Deliberately public inert fixture, never a generated invitation.
    private val uri = "hermes-mobile://pair?endpoint=https%3A%2F%2Fhermes-pc.example.ts.net&pin=sha256%2F" + "A".repeat(43) + "%3D&pair_token=" + "x".repeat(32)

    @Test fun rejectsUnsafeRoutingAndPayloadsWithoutThrowing() {
        for (action in listOf(null, "android.intent.action.SEND", "android.intent.action.MAIN"))
            assertNull(PairingIntent.prefill(action, uri, false))
        assertNull(PairingIntent.prefill("android.intent.action.VIEW", uri, true))
        for (bad in listOf(null, "", "x".repeat(32), uri.replace("//pair?", "//other?"),
            uri.replace("https%3A", "http%3A"), uri + "&pair_token=bad", uri + "#fragment",
            uri.replace("%3D", "%ZZ"), uri.replace("x".repeat(32), "short"),
            uri + "x".repeat(8192)))
            assertNull(PairingIntent.prefill("android.intent.action.VIEW", bad, false))
    }

    @Test fun viewPrefillsThroughRealParser() {
        val invitation = PairingIntent.prefill("android.intent.action.VIEW", uri, false)
        assertNotNull(invitation)
        assertEquals("https://hermes-pc.example.ts.net", invitation!!.endpoint)
        assertEquals("x".repeat(32), invitation.code)
    }
}
