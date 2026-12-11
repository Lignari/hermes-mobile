package org.hermesmobile.app.data
import org.json.*
import org.junit.Assert.*
import org.junit.Test

class PairingScopePolicyTest {
    private val pin = "sha256/" + java.util.Base64.getEncoder().encodeToString(ByteArray(32))
    private fun saved(): JSONObject = JSONObject().put("endpoint", "https://old.example.ts.net").put("pin", pin)
    private fun reject(saved: JSONObject, endpoint: String = "https://new.example.ts.net", targetPin: String = pin,
                       live: Boolean = false) {
        val before = saved.toString()
        try { PairingScopePolicy.candidate(saved, endpoint, targetPin, "new-access", "new-refresh", live)
            fail("Changed or unproven binding accepted local data")
        } catch (e: PairingScopeDenied) {
            assertFalse(e.message!!.contains("https://"))
            assertFalse(e.message!!.contains(pin))
        }
        assertEquals(before, saved.toString())
    }
    @Test fun sameEndpointAndExplicitPinPreserveDataButRotateCredentials() {
        val old = saved().put("selected", "original-session").put("snapshot:original-session", JSONObject().put("text", "private"))
            .put("outbox", JSONArray().put(JSONObject().put("session_id", "original-session")))
            .put("token", "old-access").put("refresh_token", "old-refresh")
        val next = PairingScopePolicy.candidate(old, "https://old.example.ts.net", pin, "new-access", "new-refresh", true)
        assertEquals("original-session", next.getString("selected"))
        assertEquals(old.getJSONArray("outbox").toString(), next.getJSONArray("outbox").toString())
        assertEquals(old.getJSONObject("snapshot:original-session").toString(), next.getJSONObject("snapshot:original-session").toString())
        assertEquals("new-access", next.getString("token"))
        assertEquals("new-refresh", next.getString("refresh_token"))
        assertEquals("old-access", old.getString("token"))
    }
    @Test fun sameHostWithDifferentPinRefuses() {
        reject(saved().put("outbox", JSONArray().put(JSONObject())), "https://old.example.ts.net",
            "sha256/" + java.util.Base64.getEncoder().encodeToString(ByteArray(32) { 1 }))
    }
    @Test fun unprovenOldBindingRefusesData() {
        for (key in listOf("endpoint", "pin")) reject(saved().put("selected", "original-session").also { it.remove(key) }, "https://old.example.ts.net")
        reject(saved().put("pin", "sha256/invalid").put("sessions", JSONArray().put(JSONObject())), "https://old.example.ts.net")
    }
    @Test fun cacheWithoutOutboxStillRefuses() {
        for ((key, value) in listOf("sessions" to JSONArray().put(JSONObject()), "snapshot:s1" to JSONObject(),
            "selected" to "s1", "attachments" to JSONArray().put(JSONObject()), "outbox" to "malformed")) {
            reject(saved().put(key, value))
        }
    }
    @Test fun emptyDataCanPairWithoutInheritingOldContextOrCredentials() {
        val old = saved().put("selected", "").put("sessions", JSONArray()).put("outbox", JSONArray())
            .put("token", "old-access").put("refresh_token", "old-refresh").put("light_mode", true)
        val next = PairingScopePolicy.candidate(old, "https://new.example.ts.net", pin, "new-access", "new-refresh")
        for (key in listOf("selected", "sessions", "outbox", "attachments")) assertFalse(next.has(key))
        assertEquals("https://new.example.ts.net", next.getString("endpoint"))
        assertEquals("new-access", next.getString("token"))
        assertEquals("new-refresh", next.getString("refresh_token"))
        assertTrue(next.getBoolean("light_mode"))
    }
    @Test fun rechecksLatestSavedDataAtCommit() {
        val old = saved()
        PairingScopePolicy.checkAllowed(old, "https://new.example.ts.net", pin)
        old.put("outbox", JSONArray().put(JSONObject().put("text", "queued while waiting for confirmation")))
        reject(old)
    }
    @Test fun approvedProtocolCannotCommitRecipientChangeAfterNewLocalData() {
        val old = saved()
        PairingScopePolicy.checkAllowed(old, "https://new.example.ts.net", pin)
        old.put("outbox", JSONArray().put(JSONObject().put("session_id", "original-session").put("text", "private")))
        val before = old.toString()
        val id = "00000000-0000-4000-8000-000000000001"
        val approved = JSONObject().put("pairing_id", id).put("status", "approved")
            .put("access_token", "new-access").put("refresh_token", "new-refresh")
            .put("token_type", "Bearer").put("expires_in", 300)
        var encryptedWrites = 0
        var paired = false
        try {
            PairingProtocol().accept(id, approved) { bundle ->
                PairingScopePolicy.candidate(old, "https://new.example.ts.net", pin,
                    bundle.getString("access_token"), bundle.getString("refresh_token"))
                encryptedWrites++
                paired = true
            }
            fail("Commit unexpectedly completed")
        } catch (_: PairingScopeDenied) { }
        assertEquals(0, encryptedWrites)
        assertFalse(paired)
        assertEquals(before, old.toString())
    }
    @Test fun rechecksLatestLiveAttachmentsAtCommit() {
        val old = saved()
        PairingScopePolicy.checkAllowed(old, "https://new.example.ts.net", pin)
        reject(old, live = true)
    }
    @Test fun missingBindingWithoutDataIsSafeFreshPairing() {
        val next = PairingScopePolicy.candidate(JSONObject(), "https://new.example.ts.net", pin, "access", "refresh")
        assertEquals("https://new.example.ts.net", next.getString("endpoint"))
        assertFalse(next.has("selected"))
    }
    @Test fun trailingRootSlashIsSameExplicitBinding() {
        val next = PairingScopePolicy.candidate(saved().put("endpoint", "https://old.example.ts.net/").put("selected", "s1"),
            "https://old.example.ts.net", pin, "a", "r")
        assertEquals("s1", next.getString("selected"))
    }
    @Test fun rejectsDifferentRecipientWithoutMovingFreshAuthorizedOutbox() {
        val saved = JSONObject().put("endpoint", "https://old.example.ts.net").put("pin", pin)
            .put("selected", "old-session").put("outbox", JSONArray().put(JSONObject()
                .put("session_id", "old-session").put("text", "private payload")
                .put("status", "queued").put("created_at", System.currentTimeMillis())
                .put("deferred_authorized", true)))
        val before = saved.toString()
        try {
            val mixed = PairingScopePolicy.candidate(saved, "https://new.example.ts.net", pin, "new-access", "new-refresh")
            fail("Old authorized payload was inherited by " + mixed.getString("endpoint") + ": " + mixed.getJSONArray("outbox"))
        } catch (_: IllegalStateException) { }
        assertEquals(before, saved.toString())
    }
}
