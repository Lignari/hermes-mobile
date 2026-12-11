package org.hermesmobile.app.data

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HistoryContinuityTest {
    private val owner = MobileViewOwner("pc-1", "prof-native", 3)

    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().also { obj ->
        fields.forEach { (k, v) -> obj.put(k, v ?: JSONObject.NULL) }
    }

    private fun makePage(
        sessionId: String,
        rows: List<JSONObject>,
        cursor: String?,
        revision: String = "rev-1",
        upperBound: String = "ub-1",
    ): JSONObject = json(
        "schema_version" to 1,
        "available" to true,
        "session_id" to sessionId,
        "coverage" to "owner-passive-display-window-v1",
        "authoritative_display" to true,
        "atomic" to false,
        "owner" to json(
            "instance_id" to owner.instanceId,
            "profile_id" to owner.profileId,
            "authority_epoch" to owner.authorityEpoch,
        ),
        "pagination" to json(
            "limit" to 15,
            "returned" to rows.size,
            "source_returned" to rows.size,
            "has_older" to (cursor != null),
            "older_cursor" to cursor,
        ),
        "messages" to JSONArray(rows),
        "window" to json(
            "history_generation" to revision,
            "upper_bound" to upperBound,
            "projection_version" to "canonical-display-v1",
        ),
        "raw_state" to json("known" to true, "is_empty" to rows.isEmpty()),
        "execution" to json("state" to "idle", "execution_generation" to null, "inflight" to null),
        "stream" to json("replay_epoch" to null, "last_sequence" to null),
    )

    @Test
    fun cachedConversationWindowClearsCursorWhenTruncatedAboveLimit() {
        val total = ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION + 12
        val rows = (1..total).map { i -> json("row_id" to i, "role" to "user", "text" to "m$i") }
        val win = MobileViewWindow(
            rows = rows,
            revision = "rev-1",
            hasMore = false,
            cursor = "stale-cursor-1",
            upperBound = "ub-1",
            execution = JSONObject(),
        )
        val cached = CachedConversationWindow.from("r-A", "s-1", "Chat", owner, win, 1000L)
        assertEquals(ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION, cached.rows.size)
        assertTrue(cached.hasMore)
        assertNull(cached.cursor)
    }

    @Test
    fun olderRecoversFromHttp409StaleCursorWithoutWipingChat() = runBlocking {
        val auth = ProfileReadAuthority("paired-409", 1)
        var headVersion = 1
        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = json(
                "profiles" to JSONArray().put(json("profile_ref" to "r-A", "label" to "A")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = json(
                "sessions" to JSONArray().put(json("session_id" to "s-1", "title" to "Chat")),
                "coverage" to "native",
                "has_more" to false,
                "complete" to true,
                "next_cursor" to null,
            )
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
                if (cursor == "c-v1") {
                    // Simulate new message arriving on PC while user scrolled up
                    headVersion = 2
                    throw HttpFailure(409)
                }
                if (headVersion == 1 && cursor == null) {
                    val rows = (16..30).map { i -> json("row_id" to i, "role" to "assistant", "text" to "msg-$i") }
                    return makePage(session, rows, cursor = "c-v1", revision = "rev-1", upperBound = "ub-30")
                }
                if (headVersion == 2 && cursor == null) {
                    val rows = (17..31).map { i -> json("row_id" to i, "role" to "assistant", "text" to "msg-$i") }
                    return makePage(session, rows, cursor = "c-v2", revision = "rev-2", upperBound = "ub-31")
                }
                if (headVersion == 2 && cursor == "c-v2") {
                    val rows = (2..16).map { i -> json("row_id" to i, "role" to "assistant", "text" to "msg-$i") }
                    return makePage(session, rows, cursor = null, revision = "rev-2", upperBound = "ub-31")
                }
                error("Unexpected cursor=$cursor headVersion=$headVersion")
            }
        }
        val reads = LocalProfileReads(CoroutineScope(coroutineContext), { auth }, source, pollIntervalMs = 1L, enableLiveLoop = false)
        reads.enable()
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        val key = reads.state.rows.single().key
        assertTrue(reads.open(key))
        withTimeout(2_000) { while (reads.state.chat?.loading != false) yield() }
        assertEquals(15, reads.state.chat?.window?.rows?.size)

        // Trigger older() -> gets 409 on c-v1 -> must recover head v2 + backfill c-v2 cleanly!
        reads.older()
        withTimeout(2_000) { while (reads.state.chat?.loading != false) yield() }
        val win = reads.state.chat?.window
        assertNotNull(win)
        assertEquals(30, win!!.rows.size)
        assertEquals("msg-2", win.rows.first().getString("text"))
        assertEquals("msg-31", win.rows.last().getString("text"))
    }

    @Test
    fun refreshFallbackOnContinuityGapBackfillsOlderPagesInsteadOfWipingHistory() = runBlocking {
        val auth = ProfileReadAuthority("paired-gap", 1)
        var phase = 1
        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = json(
                "profiles" to JSONArray().put(json("profile_ref" to "r-A", "label" to "A")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = json(
                "sessions" to JSONArray().put(json("session_id" to "s-1", "title" to "Chat")),
                "coverage" to "native",
                "has_more" to false,
                "complete" to true,
                "next_cursor" to null,
            )
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
                if (phase == 1 && cursor == null) {
                    val rows = (1..15).map { i -> json("row_id" to i, "role" to "assistant", "text" to "old-$i") }
                    return makePage(session, rows, cursor = null, revision = "rev-1", upperBound = "ub-15")
                }
                // Phase 2: 14 tool calls + 1 video reply arrived (>15 gap from old-15, so continuity is unproven)
                if (cursor == null) {
                    val rows = (31..44).map { i -> json("row_id" to i, "role" to "tool", "name" to "terminal", "context" to "ok") } +
                        listOf(json("row_id" to 45, "role" to "assistant", "text" to "new-video-reply"))
                    return makePage(session, rows, cursor = "c-older-1", revision = "rev-2", upperBound = "ub-45")
                }
                if (cursor == "c-older-1") {
                    val rows = (16..30).map { i -> json("row_id" to i, "role" to "assistant", "text" to "mid-$i") }
                    return makePage(session, rows, cursor = null, revision = "rev-2", upperBound = "ub-45")
                }
                error("Unexpected cursor=$cursor")
            }
        }
        val reads = LocalProfileReads(CoroutineScope(coroutineContext), { auth }, source, pollIntervalMs = 1L, enableLiveLoop = false)
        reads.enable()
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        val key = reads.state.rows.single().key
        assertTrue(reads.open(key))
        withTimeout(2_000) { while (reads.state.chat?.loading != false) yield() }
        assertEquals(15, reads.state.chat?.window?.rows?.size)

        // Re-open after >15 tool+reply rows arrived on PC: smart backfill must recover earlier messages!
        phase = 2
        reads.retryChat()
        withTimeout(2_000) { while (reads.state.chat?.loading != false) yield() }
        val win = reads.state.chat?.window
        assertNotNull(win)
        assertEquals(30, win!!.rows.size)
        assertEquals("mid-16", win.rows.first().getString("text"))
        assertEquals("new-video-reply", win.rows.last().getString("text"))
    }
}
