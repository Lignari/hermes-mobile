package org.hermesmobile.app.data

import java.io.IOException
import kotlin.coroutines.Continuation
import kotlin.coroutines.resume
import kotlin.coroutines.suspendCoroutine
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.hermesmobile.app.ui.BackgroundSyncPolicy
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class R18AndroidDataTest {
    private val pc = ProfileReadAuthority("fixture", 1L)
    private val key = ProfileConversationKey(pc, "work", "s1")
    private val item = ProfileQueuedItem("old", key.profileRef, key.sessionId, "text", 1,
        baseUpperBound = "before", baseLastMessageId = "vhead:before")

    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().apply {
        fields.forEach { (k, v) -> put(k, v ?: JSONObject.NULL) }
    }

    private class Queue(var items: List<ProfileQueuedItem> = emptyList()) : ProfileOutboxPersistence {
        var beforeSave: suspend () -> Unit = {}
        val writes = mutableListOf<List<ProfileQueuedItem>>()
        override fun load() = items
        override fun save(items: List<ProfileQueuedItem>) {
            writes += items
            this.items = items
        }
        override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
            beforeSave()
            save(items)
            return true
        }
    }

    private class Drafts : ProfileCachePersistence {
        var clears = 0
        var entries = mapOf("work|s1" to CachedDraftEntry("draft", 10_000))
        override fun load(binding: String, nowMs: Long): CachedProfileSnapshot? = null
        override fun loadDrafts(binding: String, nowMs: Long) = entries
        override fun saveDrafts(binding: String, drafts: Map<String, CachedDraftEntry>, nowMs: Long) { entries = drafts }
        override fun save(binding: String, snapshot: CachedProfileSnapshot, nowMs: Long) = Unit
        override fun clear() { clears++; entries = emptyMap() }
        override fun loadReplyMedia(binding: String, profileRef: String, mediaId: String, nowMs: Long): ByteArray? = null
        override fun saveReplyMedia(binding: String, profileRef: String, mediaId: String, bytes: ByteArray, nowMs: Long) = Unit
    }

    private inner class Source : ProfileReadSource {
        var available = true
        var online = true
        var writes = true
        var sessions = 1
        var smallProfile = false
        var sealedProfile = false
        var pinned = 0
        var beforeHistory: suspend (String) -> Unit = {}
        var beforeInventory: suspend (String?) -> Unit = {}
        val inventoryCursors = mutableListOf<String?>()
        var activeNextTurn = false
        var terminal = true
        var reject = false
        val histories = mutableListOf<String>()
        val sent = mutableListOf<String>()
        override suspend fun supported(): Boolean {
            if (!online) throw IOException("offline")
            return available
        }
        override suspend fun writesSupported() = writes
        override suspend fun catalog() = json("profiles" to JSONArray().apply {
            put(json("profile_ref" to key.profileRef, "label" to "Work"))
            if (smallProfile) put(json("profile_ref" to "small", "label" to "Small"))
            if (sealedProfile) put(json("profile_ref" to "vault", "label" to "Vault"))
        })
        override suspend fun inventory(ref: String, cursor: String?): JSONObject {
            inventoryCursors += cursor
            beforeInventory(cursor)
            val count = if (ref == "small") 2 else sessions
            val offset = cursor?.toInt() ?: 0
            val end = minOf(count, offset + 100)
            val more = end < count
            return json(
                "sessions" to JSONArray((offset + 1..end).map {
                    json("session_id" to "s$it", "title" to "Chat $it", "last_active" to 2000 - it,
                        "pinned" to (it == pinned), "project_id" to "p$it")
                }),
                "coverage" to "native", "has_more" to more, "complete" to !more,
                "pagination_available" to more, "next_cursor" to if (more) end.toString() else null,
            )
        }
        override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
            histories += session
            beforeHistory(session)
            return json(
                "schema_version" to 1, "available" to true, "session_id" to session,
                "coverage" to "owner-passive-display-window-v1", "authoritative_display" to true, "atomic" to false,
                "owner" to json("instance_id" to "test", "profile_id" to "work", "authority_epoch" to 1),
                "pagination" to json("limit" to 15, "returned" to 1, "source_returned" to 1,
                    "has_older" to false, "older_cursor" to null),
                "messages" to JSONArray().put(json("row_id" to "m1", "role" to "assistant", "text" to "hello")),
                "window" to json("history_generation" to "rev", "upper_bound" to "after",
                    "projection_version" to "canonical-display-v1", "visible_head" to "after"),
                "raw_state" to json("known" to true, "is_empty" to false),
                "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
                "stream" to json("replay_epoch" to null, "last_sequence" to null),
            )
        }
        override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
            sent += submissionId
            if (reject) return json("status" to "terminal", "outcome" to "rejected")
            return json("status" to "started")
        }
        override suspend fun receipt(ref: String, submissionId: String) =
            if (terminal) json("status" to "terminal", "outcome" to "completed", "execution_generation" to 1)
            else json("status" to "running")
        override suspend fun requests(ref: String, sessionId: String) =
            if (activeNextTurn) json("requests" to JSONArray(), "execution_state" to "running",
                "execution_generation" to 2, "active_tool" to "test", "stage" to "next", "streaming_text" to "reply B")
            else json("requests" to JSONArray(), "execution_state" to "idle", "execution_generation" to 1)
    }

    private fun TestScope.start(
        source: Source, queue: Queue = Queue(), drafts: Drafts? = null,
        open: Boolean = true, prefetch: Boolean = false, live: Boolean = false,
        privateProfiles: Set<String> = emptySet(),
    ): LocalProfileReads {
        val reads = LocalProfileReads(this, { pc }, source, pollIntervalMs = 10, outboxPersistence = queue,
            clock = { testScheduler.currentTime + 10_000L }, cachePersistence = drafts?.let { { it } },
            prefetchConfigProvider = { BackgroundPrefetchConfig(enabled = prefetch) }, enableLiveLoop = live,
            privateProfilesProvider = { privateProfiles })
        reads.enable()
        reads.refresh()
        runCurrent()
        if (open) {
            assertTrue(reads.open(key))
            runCurrent()
            assertNotNull(reads.state.chat?.window)
        }
        return reads
    }

    @Test fun missingProfileCapabilityKeepsDraftThroughRetryAndReopen() = runTest {
        val source = Source()
        val drafts = Drafts()
        val reads = start(source, drafts = drafts)
        assertEquals("draft", reads.state.chat?.draft)
        reads.updateDraft("latest edit")
        reads.flushDraftsNow()
        source.available = false
        reads.refresh()
        runCurrent()
        assertTrue(reads.state.catalogUnavailable)
        assertNull(reads.state.chat)
        assertFalse(reads.open(key))
        assertEquals(0, drafts.clears)
        assertEquals("latest edit", drafts.entries["work|s1"]?.text)
        source.available = true
        reads.refresh()
        runCurrent()
        assertTrue(reads.open(key))
        runCurrent()
        assertEquals("latest edit", reads.state.chat?.draft)
    }

    @Test fun missingProfileCapabilityWipesSealedDraftRamWhilePreservingNormalDraft() = runTest {
        val source = Source().apply { sealedProfile = true }
        val drafts = Drafts()
        val vaultKey = ProfileConversationKey(pc, "vault", "s1")
        val reads = start(source, drafts = drafts, privateProfiles = setOf("vault"))
        reads.updateDraft("normal edit")
        reads.flushDraftsNow()
        assertTrue(reads.open(vaultKey))
        runCurrent()
        reads.updateDraft("top secret sealed draft")
        assertEquals("top secret sealed draft", reads.state.chat?.draft)
        source.available = false
        reads.refresh()
        runCurrent()
        assertTrue(reads.state.catalogUnavailable)
        assertNull(reads.state.chat)
        source.available = true
        reads.refresh()
        runCurrent()
        assertTrue(reads.open(vaultKey))
        runCurrent()
        assertEquals("", reads.state.chat?.draft)
        assertTrue(reads.open(key))
        runCurrent()
        assertEquals("normal edit", reads.state.chat?.draft)
    }

    @Test fun rejectedOfflineItemCanBeRestoredWithoutAnotherPost() = runTest {
        val source = Source().apply { writes = false; reject = true }
        val drafts = Drafts().apply { entries = emptyMap() }
        val queue = Queue(listOf(item.copy(baseUpperBound = "after", baseLastMessageId = "vhead:after")))
        val reads = start(source, queue, drafts)
        source.writes = true
        reads.retryChat()
        advanceUntilIdle()
        assertEquals("failed", queue.items.single().status)
        assertEquals("rejected", queue.items.single().errorParam)
        reads.forceSendQueued(item.submissionId)
        advanceUntilIdle()
        assertEquals(item.text, reads.state.chat?.draft)
        assertEquals(item.text, drafts.entries["work|s1"]?.text)
        assertTrue(queue.items.isEmpty())
        assertEquals(listOf(item.submissionId), source.sent)
    }

    @Test fun conflictOrExpiryDuringDeletionCannotRepublishDeletedQueueSnapshot() = runTest {
        for (expired in listOf(false, true)) {
            val source = Source().apply { writes = false }
            val queued = if (!expired) item else item.copy(attachments = listOf("file"), attachmentExpiresAtMs = 1)
            val queue = Queue(listOf(queued))
            val reads = start(source, queue)
            val release = CompletableDeferred<Unit>()
            queue.beforeSave = { release.await() }
            reads.deleteLocalQueued("old")
            runCurrent()
            source.writes = true
            reads.retryChat()
            runCurrent()
            assertTrue(queue.writes.isEmpty())
            release.complete(Unit)
            advanceUntilIdle()
            assertEquals(listOf(emptyList<ProfileQueuedItem>()), queue.writes)
            assertTrue(reads.state.queued.isEmpty())
            assertTrue(queue.items.isEmpty())
            assertTrue(source.sent.isEmpty())
        }
    }

    @Test fun fullQueueNeverEvictsOldItemsOrClearsEditorOnlineOrOffline() = runTest {
        for (offline in listOf(false, true)) {
            val source = Source()
            val original = List(OutboxLimits.MAX_ITEMS) { item.copy(submissionId = "item$it", status = "failed") }
            val queue = Queue(original)
            val reads = start(source, queue)
            if (offline) {
                source.online = false
                reads.refresh()
                runCurrent()
                assertTrue(reads.state.catalogUnavailable)
            }
            reads.updateDraft("keep this")
            reads.sendCurrent("new")
            advanceUntilIdle()
            assertEquals(original, queue.items)
            assertTrue(queue.writes.isEmpty())
            assertTrue(source.sent.isEmpty())
            assertEquals("keep this", reads.state.chat?.draft)
            assertFalse(reads.state.chat!!.sending)
            assertFalse(reads.state.chat!!.sendError.isNullOrBlank())
        }
    }

    @Test fun fullQueueBehindActiveSubmissionPreservesPendingIdAndDraft() = runTest {
        val original = List(OutboxLimits.MAX_ITEMS) {
            item.copy(submissionId = "item$it", status = if (it == 0) "unknown" else "queued")
        }
        val queue = Queue(original)
        val source = Source()
        val reads = start(source, queue)
        assertEquals("item0", reads.state.chat?.pendingSubmissionId)
        for (explicit in listOf(false, true)) {
            reads.updateDraft("keep this")
            if (explicit) reads.enqueueCurrent("new") else reads.sendCurrent("new")
            runCurrent()
            assertEquals(original, queue.items)
            assertEquals("item0", reads.state.chat?.pendingSubmissionId)
            assertEquals("keep this", reads.state.chat?.draft)
            assertTrue(reads.state.chat?.sendError.orEmpty().contains(OutboxLimits.MAX_ITEMS.toString()))
            assertTrue(queue.writes.isEmpty())
            assertTrue(source.sent.isEmpty())
        }
    }

    @Test fun queueBudgetCountsUtf8AndAllowsTheExactBoundary() {
        val full = item.copy(text = "ż".repeat(OutboxLimits.MAX_TEXT_BYTES / 2))
        assertTrue(OutboxLimits.canAdd(emptyList(), full))
        assertFalse(OutboxLimits.canAdd(listOf(full), item.copy(text = "x")))
        assertFalse(OutboxLimits.canAdd(emptyList(), full.copy(text = full.text + "x")))
        assertTrue(OutboxLimits.canAdd(List(OutboxLimits.MAX_ITEMS - 1) { item }, item))
        assertFalse(OutboxLimits.canAdd(List(OutboxLimits.MAX_ITEMS) { item }, item))
    }

    @Test fun terminalReceiptDoesNotClearNextExecutionDuringPollingOrLiveRefresh() = runTest {
        for (live in listOf(false, true)) {
            val source = Source().apply { terminal = !live }
            val reads = start(source, live = live)
            reads.updateDraft("turn A")
            reads.sendCurrent("first")
            runCurrent()
            if (live) {
                advanceTimeBy(3000)
                assertEquals("polling_slow", reads.state.chat?.sendStatus)
                source.terminal = true
            }
            source.activeNextTurn = true
            advanceTimeBy(if (live) 5100L else 30L)
            runCurrent()
            val chat = requireNotNull(reads.state.chat)
            assertNull(chat.pendingSubmissionId)
            assertEquals(2L, chat.executionGeneration)
            assertEquals("running", chat.executionState)
            assertEquals("test", chat.activeTool)
            assertEquals("next", chat.executionStage)
            assertEquals("reply B", chat.streamingText)
            reads.suspendReads()
        }
    }

    @Test fun prefetchUsesTransportWithWifiAndEthernetTakingPrecedence() {
        val policy = BackgroundPrefetchConfig(true, BackgroundSyncPolicy.PINNED, BackgroundSyncPolicy.OFF)
        assertEquals(BackgroundSyncPolicy.PINNED, policy.policyFor(prefetchTransport(wifi = true, cellular = false)))
        assertEquals(BackgroundSyncPolicy.PINNED, policy.policyFor(prefetchTransport(wifi = true, cellular = true)))
        assertEquals(BackgroundSyncPolicy.PINNED, policy.policyFor(prefetchTransport(wifi = false, cellular = false, ethernet = true)))
        assertEquals(BackgroundSyncPolicy.OFF, policy.policyFor(prefetchTransport(wifi = false, cellular = true)))
        assertEquals(BackgroundSyncPolicy.OFF, policy.policyFor(prefetchTransport(wifi = false, cellular = false)))
    }

    @Test fun priorityPrefetchUsesLoadedInventoryWithoutMultiPageCrawlOnRefresh() = runTest {
        val gate = CompletableDeferred<Unit>()
        val source = Source().apply {
            sessions = 300
            pinned = 50
            beforeHistory = { if (it == "s50") gate.await() }
        }
        val reads = start(source, open = false, prefetch = true)
        assertEquals(listOf<String?>(null), source.inventoryCursors)
        assertEquals(listOf("s50"), source.histories)
        assertFalse(reads.state.pinnedPrefetchDone)
        assertEquals(100, reads.state.rows.size)
        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals(listOf<String?>(null), source.inventoryCursors)
        assertEquals(listOf("s50", "s1", "s2", "s3", "s4", "s5"), source.histories)
        assertTrue(reads.state.pinnedPrefetchDone)
    }

    @Test fun pushProjectDiscoveryCapsAtFivePagesPerProfile() = runTest {
        val source = Source().apply { sessions = 500; smallProfile = true }
        val reads = start(source, open = false)
        assertFalse(reads.state.canLimitPushProjects)
        reads.loadAllPushProjects()
        advanceUntilIdle()
        assertTrue(reads.state.canLimitPushProjects)
        assertEquals(500, reads.state.inventory.getValue("work").rows.size)
        assertEquals(2, reads.state.inventory.getValue("small").rows.size)

        val huge = Source().apply { sessions = 600; smallProfile = true }
        val readsHuge = start(huge, open = false)
        readsHuge.loadAllPushProjects()
        advanceUntilIdle()
        assertFalse(readsHuge.state.canLimitPushProjects)
        assertEquals(500, readsHuge.state.inventory.getValue("work").rows.size)
    }
}
