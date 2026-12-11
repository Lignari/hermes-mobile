package org.hermesmobile.app.data

import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.hermesmobile.app.ui.BackgroundSyncPolicy

/** Sprint G T-122 (priority background prefetch) and the push-preferences client of T-121. */
class SprintGPrefetchTest {
    private val auth = ProfileReadAuthority("fixture", 1)
    private val owner = MobileViewOwner("pc", "p1", 1)

    private fun row(sid: String, pinned: Boolean, lastActive: Long) = ProfileConversation(
        ProfileConversationKey(auth, "p1", sid),
        JSONObject().put("session_id", sid).put("title", "T $sid").put("pinned", pinned).put("last_active", lastActive),
    )

    private fun page(sid: String): JSONObject = JSONObject()
        .put("schema_version", 1).put("available", true).put("session_id", sid)
        .put("coverage", "owner-passive-display-window-v1").put("authoritative_display", true).put("atomic", false)
        .put("owner", JSONObject().put("instance_id", owner.instanceId).put("profile_id", owner.profileId).put("authority_epoch", owner.authorityEpoch))
        .put("pagination", JSONObject().put("limit", 15).put("returned", 1).put("source_returned", 1).put("has_older", false).put("older_cursor", JSONObject.NULL))
        .put("messages", JSONArray().put(JSONObject().put("row_id", "m-$sid").put("role", "assistant").put("text", "Treść $sid")))
        .put("window", JSONObject().put("history_generation", "1").put("upper_bound", "1").put("projection_version", "canonical-display-v1"))
        .put("raw_state", JSONObject().put("known", true).put("is_empty", false))
        .put("execution", JSONObject().put("state", "idle").put("execution_generation", 1).put("inflight", JSONObject.NULL))
        .put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))

    // ------------------------------------------------------------------ planner (pure)

    @Test
    fun plannerReturnsAllPinnedNewestFirstThenAtMostFiveRecentAndHonoursPolicies() {
        val pinned = (1..8).map { row("pin$it", true, 1_800_000_000L + it) }
        val recent = (1..9).map { row("rec$it", false, 1_800_000_100L + it) }
        val rows = (recent + pinned).shuffled(java.util.Random(7))
        val config = BackgroundPrefetchConfig(true, BackgroundSyncPolicy.PINNED_PLUS_5, BackgroundSyncPolicy.PINNED)

        val wifi = BackgroundPrefetchPlanner.plan(rows, config, transport = PrefetchTransport.WIFI).map { it.key.sessionId }
        assertEquals((8 downTo 1).map { "pin$it" } + (9 downTo 5).map { "rec$it" }, wifi)
        assertEquals("hard maximum of 5 recent", 8 + BackgroundPrefetchPlanner.MAX_RECENT_PREFETCH, wifi.size)

        val cellular = BackgroundPrefetchPlanner.plan(rows, config, transport = PrefetchTransport.CELLULAR).map { it.key.sessionId }
        assertEquals("mobile data defaults to pinned only", (8 downTo 1).map { "pin$it" }, cellular)

        assertTrue(BackgroundPrefetchPlanner.plan(rows, config.copy(wifiPolicy = BackgroundSyncPolicy.OFF), PrefetchTransport.WIFI).isEmpty())
        assertTrue(BackgroundPrefetchPlanner.plan(rows, config.copy(enabled = false), PrefetchTransport.WIFI).isEmpty())
        assertEquals(8, BackgroundPrefetchPlanner.plan(rows, config.copy(cellularPolicy = BackgroundSyncPolicy.PINNED), PrefetchTransport.CELLULAR).size)
        assertEquals(13, BackgroundPrefetchPlanner.plan(rows, config.copy(cellularPolicy = BackgroundSyncPolicy.PINNED_PLUS_5), PrefetchTransport.CELLULAR).size)
    }

    @Test
    fun smartSkipOnlyWhenCachedAfterLastActivity() {
        assertTrue(BackgroundPrefetchPlanner.isUpToDate(cachedAtMs = 2_000_000_000_000L, lastActiveEpochSeconds = 1_900_000_000.0))
        assertFalse(BackgroundPrefetchPlanner.isUpToDate(cachedAtMs = 1_000_000_000_000L, lastActiveEpochSeconds = 1_900_000_000.0))
        assertFalse("never cached", BackgroundPrefetchPlanner.isUpToDate(null, 1_900_000_000.0))
        assertFalse("unknown activity is not skipped", BackgroundPrefetchPlanner.isUpToDate(2_000_000_000_000L, 0.0))
    }

    // ------------------------------------------------------------------ execution

    private inner class Fixture(
        scope: CoroutineScope,
        config: BackgroundPrefetchConfig,
        wifi: Boolean = true,
        private val blockRecent: Boolean = false,
    ) : ProfileReadSource {
        val historyCalls = mutableListOf<String>()
        val cancelled = AtomicInteger()
        var replyMediaCalls = 0
        private val inFlight = AtomicInteger()
        var maxInFlight = 0
        var lastActiveBase = 1_800_000_000L
        val reads = LocalProfileReads(
            scope, { auth }, this, pollIntervalMs = 1L,
            clock = { 2_000_000_000_000L },
            prefetchConfigProvider = { config },
            networkTransport = { if (wifi) PrefetchTransport.WIFI else PrefetchTransport.CELLULAR },
        )
        override suspend fun supported() = true
        override suspend fun catalog() = JSONObject().put("profiles", JSONArray().put(JSONObject().put("profile_ref", "p1").put("label", "Praca")))
        override suspend fun inventory(ref: String, cursor: String?): JSONObject {
            val sessions = JSONArray()
            (1..3).forEach { sessions.put(JSONObject().put("session_id", "pin$it").put("title", "Pin $it").put("state", "idle").put("pinned", true).put("last_active", lastActiveBase + it)) }
            (1..7).forEach { sessions.put(JSONObject().put("session_id", "rec$it").put("title", "Rec $it").put("state", "idle").put("pinned", false).put("last_active", lastActiveBase + 100 + it)) }
            return JSONObject().put("sessions", sessions).put("coverage", "native").put("has_more", false).put("complete", true).put("next_cursor", JSONObject.NULL)
        }
        override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
            val now = inFlight.incrementAndGet()
            maxInFlight = maxOf(maxInFlight, now)
            historyCalls += session
            try {
                if (blockRecent && session.startsWith("rec")) delay(60_000)
                else delay(5)
            } catch (c: CancellationException) {
                cancelled.incrementAndGet()
                throw c
            } finally {
                inFlight.decrementAndGet()
            }
            return page(session)
        }
        override suspend fun replyMedia(ref: String, mediaId: String): ByteArray {
            replyMediaCalls++
            throw AssertionError("prefetch must never download media")
        }
        suspend fun refreshAndSettle() {
            reads.refresh()
            withTimeout(5_000) { while (reads.state.loading) yield() }
        }
    }

    @Test
    fun prefetchFetchesPinnedFirstThenFiveRecentWithMaxTwoParallelAndNoMedia() = runBlocking {
        val f = Fixture(this, BackgroundPrefetchConfig(true, BackgroundSyncPolicy.PINNED_PLUS_5, BackgroundSyncPolicy.PINNED))
        f.reads.enable()
        assertFalse(f.reads.state.pinnedPrefetchDone)
        f.refreshAndSettle()
        withTimeout(5_000) { while (f.historyCalls.size < 8) { yield(); delay(2) } }
        withTimeout(5_000) { while (!f.reads.state.pinnedPrefetchDone) { yield(); delay(2) } }
        delay(100)
        assertEquals("3 pinned + hard max 5 recent, never all 10", 8, f.historyCalls.toSet().size)
        assertEquals(setOf("pin1", "pin2", "pin3"), f.historyCalls.take(3).toSet())
        assertEquals(setOf("rec7", "rec6", "rec5", "rec4", "rec3"), f.historyCalls.drop(3).toSet())
        assertTrue("at most 2 parallel requests, saw ${f.maxInFlight}", f.maxInFlight <= 2)
        assertEquals(0, f.replyMediaCalls)
        assertTrue(f.reads.state.pinnedPrefetchDone)
        // The prefetched text windows are cached, so a second pass is a 0 KB smart-skip.
        val before = f.historyCalls.size
        f.refreshAndSettle()
        delay(150)
        assertEquals("unchanged conversations are skipped", before, f.historyCalls.size)
    }

    @Test
    fun prefetchIsSilentWhenDisabledAndOnMobileDataFetchesPinnedOnly() = runBlocking {
        val disabled = Fixture(this, BackgroundPrefetchConfig(enabled = false))
        disabled.reads.enable(); disabled.refreshAndSettle(); delay(100)
        assertTrue(disabled.historyCalls.isEmpty())
        assertTrue("splash is never held when prefetch is off", disabled.reads.state.pinnedPrefetchDone)

        val cellular = Fixture(this, BackgroundPrefetchConfig(true, BackgroundSyncPolicy.PINNED_PLUS_5, BackgroundSyncPolicy.PINNED), wifi = false)
        cellular.reads.enable(); cellular.refreshAndSettle(); delay(200)
        assertEquals(setOf("pin1", "pin2", "pin3"), cellular.historyCalls.toSet())
        assertTrue(cellular.reads.state.pinnedPrefetchDone)
    }

    @Test
    fun openingAConversationCancelsRemainingPrefetchImmediately() = runBlocking {
        val f = Fixture(this, BackgroundPrefetchConfig(true, BackgroundSyncPolicy.PINNED_PLUS_5, BackgroundSyncPolicy.PINNED), blockRecent = true)
        f.reads.enable(); f.refreshAndSettle()
        withTimeout(5_000) { while (!f.reads.state.pinnedPrefetchDone || f.historyCalls.count { it.startsWith("rec") } < 2) { yield(); delay(2) } }
        assertEquals("only 2 recent requests may be in flight", 2, f.historyCalls.count { it.startsWith("rec") })
        val key = f.reads.state.rows.first { it.key.sessionId == "pin1" }.key
        assertTrue(f.reads.open(key))
        withTimeout(5_000) { while (f.cancelled.get() < 2) { yield(); delay(2) } }
        delay(100)
        assertEquals("no further recent request starts after open()", 2, f.historyCalls.count { it.startsWith("rec") })
        assertEquals(0, f.replyMediaCalls)
    }

    // ------------------------------------------------------------------ T-121 client

    private inner class PushSource : ProfileReadSource {
        var failUpdates = false
        val updates = mutableListOf<List<Any?>>()
        override suspend fun supported() = true
        override suspend fun catalog() = JSONObject().put("profiles", JSONArray())
        override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
        override suspend fun history(ref: String, session: String, cursor: String?) = JSONObject()
        override suspend fun pushPreferences(): JSONObject = JSONObject()
            .put("enabled", true).put("scope", "recent_24h")
            .put("allowed_profiles", JSONArray().put("p1")).put("allowed_projects", JSONObject.NULL)
        override suspend fun updatePushPreferences(enabled: Boolean, scope: String, allowedProfiles: List<String>?, allowedProjects: List<String>?): JSONObject {
            if (failUpdates) throw HttpFailure(503)
            updates += listOf(enabled, scope, allowedProfiles, allowedProjects)
            return JSONObject().put("enabled", enabled).put("scope", scope)
                .put("allowed_profiles", allowedProfiles?.let { JSONArray(it) } ?: JSONObject.NULL)
                .put("allowed_projects", allowedProjects?.let { JSONArray(it) } ?: JSONObject.NULL)
        }
    }

    @Test
    fun pushPreferencesAreReadWrittenAndRolledBackOnFailure() = runBlocking {
        val source = PushSource()
        val reads = LocalProfileReads(this, { auth }, source, pollIntervalMs = 1L)
        reads.enable()
        reads.refreshPushPreferences()
        withTimeout(2_000) { while (!reads.state.pushPreferences.loaded) yield() }
        assertEquals("recent_24h", reads.state.pushPreferences.scope)
        assertEquals(listOf("p1"), reads.state.pushPreferences.allowedProfiles)
        assertNull(reads.state.pushPreferences.allowedProjects)

        reads.updatePushPreferences(scope = "pinned", allowedProjects = listOf("Hermes"))
        assertEquals("optimistic local update", "pinned", reads.state.pushPreferences.scope)
        withTimeout(2_000) { while (reads.state.pushPreferences.loading) yield() }
        assertEquals(listOf(true, "pinned", listOf("p1"), listOf("Hermes")), source.updates.single())
        assertEquals(listOf("Hermes"), reads.state.pushPreferences.allowedProjects)

        source.failUpdates = true
        reads.updatePushPreferences(enabled = false)
        withTimeout(2_000) { while (reads.state.pushPreferences.loading) yield() }
        assertTrue("rolled back after a failed save", reads.state.pushPreferences.enabled)
        assertTrue(reads.state.pushPreferences.error!!.isNotBlank())
    }
}
