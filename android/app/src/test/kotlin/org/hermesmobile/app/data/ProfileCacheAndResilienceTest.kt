package org.hermesmobile.app.data

import javax.crypto.KeyGenerator
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

@OptIn(ExperimentalCoroutinesApi::class)
class ProfileCacheAndResilienceTest {
    @get:Rule val temp = TemporaryFolder()

    private val auth = ProfileReadAuthority("pc-binding-cache", 1L)
    private val owner = MobileViewOwner("inst-1", "shop-home", 3)

    private fun testCipher(): CacheCipher {
        val gen = KeyGenerator.getInstance("AES")
        gen.init(256)
        return CacheCipher(gen.generateKey())
    }

    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().also { obj ->
        fields.forEach { (k, v) -> obj.put(k, v ?: JSONObject.NULL) }
    }

    private fun pageJson(sessionId: String, upperBound: String, text: String, cursor: String? = null): JSONObject = json(
        "schema_version" to 1,
        "available" to true,
        "session_id" to sessionId,
        "coverage" to "owner-passive-display-window-v1",
        "authoritative_display" to true,
        "atomic" to false,
        "owner" to json("instance_id" to owner.instanceId, "profile_id" to owner.profileId, "authority_epoch" to owner.authorityEpoch),
        "pagination" to json("limit" to 15, "returned" to 1, "source_returned" to 1, "has_older" to (cursor != null), "older_cursor" to cursor),
        "messages" to JSONArray().put(json("row_id" to "r-$upperBound", "role" to "assistant", "text" to text)),
        "window" to json("history_generation" to "rev-$upperBound", "upper_bound" to upperBound, "projection_version" to "canonical-display-v1"),
        "raw_state" to json("known" to true, "is_empty" to false),
        "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
        "stream" to json("replay_epoch" to null, "last_sequence" to null),
    )

    @Test fun encryptedCachePrunesConversationsOlderThan7DaysAndClearsCleanly() {
        val dir = temp.newFolder("profile-cache")
        val store = EncryptedProfileCacheStore(dir, testCipher())
        val dayMs = 24L * 60L * 60L * 1000L
        val now = 20L * dayMs

        val freshConv = CachedConversationWindow(
            profileRef = "prof_shop",
            sessionId = "moda",
            title = "Moda",
            owner = owner,
            rows = listOf(json("row_id" to "1", "role" to "assistant", "text" to "Świeża")),
            revision = "rev-1",
            upperBound = "ub-1",
            hasMore = true,
            cursor = "cur-1",
            executionJson = "{}",
            lastOpenedAtMs = now - 2L * dayMs,
        )
        val staleConv = freshConv.copy(
            sessionId = "stara",
            title = "Stara",
            lastOpenedAtMs = now - 9L * dayMs,
        )
        val snapshot = CachedProfileSnapshot(
            catalog = listOf(LocalProfile("prof_shop", "Shop")),
            inventory = mapOf("prof_shop" to listOf(json("session_id" to "moda", "title" to "Moda"))),
            conversations = linkedMapOf(freshConv.cacheKey() to freshConv, staleConv.cacheKey() to staleConv),
            savedAtMs = now,
        )

        store.save("pc-binding-cache", snapshot, now)
        val loaded = store.load("pc-binding-cache", now)
        assertNotNull(loaded)
        assertEquals(1, loaded!!.catalog.size)
        assertEquals(setOf("prof_shop|moda"), loaded.conversations.keys)

        // Foreign binding cannot read cache
        assertNull(store.load("other-pc", now))

        // Reply media disk cache round-trip + 7-day expiry
        val png = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 1, 2, 3)
        store.saveReplyMedia("pc-binding-cache", "prof_shop", "rm_1234", png, now)
        assertArrayEquals(png, store.loadReplyMedia("pc-binding-cache", "prof_shop", "rm_1234", now + dayMs))
        assertNull(store.loadReplyMedia("pc-binding-cache", "prof_shop", "rm_1234", now + 9L * dayMs))

        // Clear deletes everything
        store.clear()
        assertNull(store.load("pc-binding-cache", now))
    }

    @Test fun suspendReadsAndTransientUnavailablePreserveVisibleConversationsAndChat() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var online = true
        var historyCalls = 0

        val source = object : ProfileReadSource {
            override suspend fun supported(): Boolean = if (online) true else throw java.io.IOException("network waking")
            override suspend fun writesSupported(): Boolean = online
            override suspend fun catalog(): JSONObject = json("profiles" to JSONArray().put(json("profile_ref" to "prof_shop", "label" to "Shop")))
            override suspend fun inventory(ref: String, cursor: String?): JSONObject = json(
                "sessions" to JSONArray().put(json("session_id" to "moda", "title" to "Shop - Moda")),
                "coverage" to "native", "has_more" to false, "complete" to true, "next_cursor" to null,
            )
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
                historyCalls++
                if (!online) throw java.io.IOException("offline")
                return pageJson(session, "ub-10", "Stylizacja gotowa")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertEquals(1, reads.state.rows.size)

        val key = ProfileConversationKey(auth, "prof_shop", "moda")
        assertTrue(reads.open(key))
        scope.advanceUntilIdle()
        assertNotNull(reads.state.chat?.window)
        assertTrue(reads.state.chat!!.liveReady)
        assertEquals(1, historyCalls)

        // Lock screen -> suspendReads MUST NOT wipe catalog, inventory, or chat.window!
        reads.suspendReads()
        assertEquals(1, reads.state.rows.size)
        assertNotNull(reads.state.chat?.window)
        assertFalse(reads.state.chat!!.liveReady)

        // Unlock while network briefly offline -> unavailable keeps cached chat & list visible!
        online = false
        reads.refresh(reopen = true)
        scope.advanceUntilIdle()
        assertTrue(reads.state.catalogUnavailable)
        assertEquals(1, reads.state.rows.size)
        assertNotNull(reads.state.chat?.window)
        assertFalse(reads.state.chat!!.unavailable)

        // Network returns -> refresh restores green liveReady without wiping
        online = true
        reads.refresh(reopen = true)
        scope.advanceUntilIdle()
        assertFalse(reads.state.catalogUnavailable)
        assertTrue(reads.state.chat!!.liveReady)
        assertNotNull(reads.state.chat?.window)
    }
}
