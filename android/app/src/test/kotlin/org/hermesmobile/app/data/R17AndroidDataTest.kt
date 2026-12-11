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
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class R17AndroidDataTest {
    private val pc = ProfileReadAuthority("fixture", 1)
    private val key = ProfileConversationKey(pc, "prof_work", "s1")
    private val queued = ProfileQueuedItem("one", key.profileRef, key.sessionId, "preserve me", 1,
        baseUpperBound = "upper-30", baseLastMessageId = "vhead:head-30")

    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().apply {
        fields.forEach { (k, v) -> put(k, v ?: JSONObject.NULL) }
    }

    private class Queue(var items: List<ProfileQueuedItem> = emptyList()) : ProfileOutboxPersistence {
        var beforeWrite: suspend (List<ProfileQueuedItem>) -> Unit = {}
        override fun load() = items
        override fun save(items: List<ProfileQueuedItem>) { this.items = items }
        override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
            beforeWrite(items)
            save(items)
            return true
        }
    }

    private class DraftStore : ProfileCachePersistence {
        var reject = false
        var readable = true
        var drafts = emptyMap<String, CachedDraftEntry>()
        override fun load(binding: String, nowMs: Long): CachedProfileSnapshot? = null
        override fun loadDraftsChecked(binding: String, nowMs: Long) = if (readable) drafts else null
        override fun saveDrafts(binding: String, drafts: Map<String, CachedDraftEntry>, nowMs: Long) {
            if (!reject) this.drafts = drafts
        }
        override fun save(binding: String, snapshot: CachedProfileSnapshot, nowMs: Long) = Unit
        override fun clear() = Unit
        override fun loadReplyMedia(binding: String, profileRef: String, mediaId: String, nowMs: Long): ByteArray? = null
        override fun saveReplyMedia(binding: String, profileRef: String, mediaId: String, bytes: ByteArray, nowMs: Long) = Unit
    }

    private inner class Source : ProfileReadSource {
        val sent = mutableListOf<String>()
        val cursors = mutableListOf<String?>()
        var post: suspend () -> JSONObject = { json("status" to "terminal", "outcome" to "completed") }
        var resolve: suspend () -> JSONObject? = { null }
        var beforeHead: suspend () -> Unit = {}
        var receiptResult: JSONObject = json("status" to "terminal", "outcome" to "completed")
        var profiles = 1
        var sessions = 1
        var newest = 30
        var sparse = false
        var unavailable = false
        var body = "hello"
        var writes = true
        override suspend fun supported() = true
        override suspend fun writesSupported() = writes
        override suspend fun catalog() = json("profiles" to JSONArray((1..profiles).map {
            json("profile_ref" to if (it == 1) key.profileRef else "ref$it", "label" to "Profile $it")
        }))

        override suspend fun inventory(ref: String, cursor: String?): JSONObject {
            val offset = cursor?.toInt() ?: 0
            val end = minOf(offset + 100, sessions)
            val more = end < sessions
            return json(
                "sessions" to JSONArray((offset + 1..end).map { json("session_id" to "s$it", "title" to "Chat $it") }),
                "coverage" to "native", "has_more" to more, "complete" to !more,
                "pagination_available" to more, "next_cursor" to if (more) end.toString() else null,
            )
        }

        override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
            cursors += cursor
            if (cursor == null) beforeHead()
            if (unavailable) throw IOException("offline")
            if (cursor != null && cursor.substringBefore("-").toInt() != newest) throw HttpFailure(409)
            val end = cursor?.substringAfter("-")?.toInt() ?: newest
            val start = maxOf(1, end - 14)
            val rows = (start..end).map {
                if (sparse && it > newest - 15) json("row_id" to it, "role" to "tool", "name" to "step", "context" to "status")
                else json("row_id" to it, "role" to "assistant", "text" to body)
            }
            return json(
                "schema_version" to 1, "available" to true, "session_id" to session,
                "coverage" to "owner-passive-display-window-v1", "authoritative_display" to true, "atomic" to false,
                "owner" to json("instance_id" to "test", "profile_id" to "work", "authority_epoch" to 1),
                "pagination" to json("limit" to 15, "returned" to rows.size, "source_returned" to rows.size,
                    "has_older" to (start > 1), "older_cursor" to if (start > 1) "$newest-" + (start - 1) else null),
                "messages" to JSONArray(rows),
                "window" to json("history_generation" to "rev", "upper_bound" to "upper-$newest",
                    "projection_version" to "canonical-display-v1", "visible_head" to "head-$newest"),
                "raw_state" to json("known" to true, "is_empty" to false),
                "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
                "stream" to json("replay_epoch" to null, "last_sequence" to null),
            )
        }

        override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
            sent += submissionId
            return post()
        }
        override suspend fun resolvePushRef(reference: String) = resolve()
        override suspend fun receipt(ref: String, submissionId: String) = receiptResult
    }

    private fun TestScope.start(
        source: Source, queue: Queue = Queue(), store: DraftStore? = null,
        prefetch: Boolean = false, open: Boolean = true, live: Boolean = false,
    ): LocalProfileReads {
        val reads = LocalProfileReads(this, { pc }, source, outboxPersistence = queue,
            clock = { testScheduler.currentTime + 10_000L }, cachePersistence = store?.let { { it } },
            prefetchConfigProvider = { BackgroundPrefetchConfig(enabled = prefetch) }, enableLiveLoop = live)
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

    @Test fun deletionDuringRefreshCannotResurrectQueuedCommand() = runTest {
        val source = Source().apply { writes = false }
        val queue = Queue(listOf(queued))
        val reads = start(source, queue)
        val release = CompletableDeferred<Unit>()
        queue.beforeWrite = { if (it.isEmpty()) release.await() }
        reads.deleteLocalQueued("one")
        runCurrent()
        source.writes = true
        reads.retryChat()
        runCurrent()
        release.complete(Unit)
        advanceUntilIdle()
        assertTrue(source.sent.isEmpty())
        assertTrue(queue.items.isEmpty())
        assertFalse(reads.state.chat!!.sending)
    }

    @Test fun backgroundRejectionAndInterruptionPreserveOriginalForManualRecovery() = runTest {
        for (outcome in listOf("rejected", "interrupted", "failed", "cancelled")) {
            val source = Source().apply { post = { json("status" to "terminal", "outcome" to outcome) } }
            val queue = Queue(listOf(queued))
            val reads = start(source, queue, open = false)
            reads.refresh()
            advanceUntilIdle()
            assertEquals(listOf("one"), source.sent)
            val failed = queue.items.single()
            assertEquals("failed", failed.status)
            assertEquals(queued.text, failed.text)
            assertFalse(failed.error.isNullOrBlank())
        }
    }

    @Test fun rejectionAfterNavigationDoesNotLoseOriginal() = runTest {
        lateinit var late: Continuation<JSONObject>
        val source = Source().apply { post = { suspendCoroutine { late = it } } }
        val queue = Queue()
        val reads = start(source, queue)
        reads.updateDraft("keep this")
        reads.sendCurrent("one")
        runCurrent()
        reads.openProfileTarget(key.profileRef, "s2")
        runCurrent()
        late.resume(json("status" to "terminal", "outcome" to "rejected"))
        advanceUntilIdle()
        assertEquals("s2", reads.state.chat?.key?.sessionId)
        assertEquals("keep this", queue.items.single().text)
        assertEquals("failed", queue.items.single().status)
    }

    @Test fun restoreWaitsForReadableDraftsAndDoesNotReplaceAnExistingDiskDraft() = runTest {
        for (recoverOnClick in listOf(true, false)) {
            val store = DraftStore().apply {
                readable = false
                drafts = mapOf("prof_work|s1" to CachedDraftEntry("earlier draft", 1))
            }
            val original = queued.copy(status = "failed", attachments = listOf("art"), attachmentExpiresAtMs = 1)
            val queue = Queue(listOf(original))
            val reads = start(Source(), queue, store)
            assertEquals("", reads.state.chat?.draft)
            reads.forceSendQueued("one")
            advanceUntilIdle()
            assertEquals("", reads.state.chat?.draft)
            assertEquals(listOf(original), queue.items)
            store.readable = true
            if (!recoverOnClick) reads.enable()
            reads.forceSendQueued("one")
            advanceUntilIdle()
            reads.flushDraftsNow()
            assertEquals("earlier draft", reads.state.chat?.draft)
            assertEquals("earlier draft", store.drafts["prof_work|s1"]?.text)
            assertEquals(listOf(original), queue.items)
        }
    }

    @Test fun directRejectionKeepsTheOriginalComposerAcrossImmediateAndCheckedReceipts() = runTest {
        for (checkReceipt in listOf(false, true)) {
            val rejected = json("status" to "terminal", "outcome" to "rejected")
            val source = Source().apply {
                post = { if (checkReceipt) json("status" to "unknown") else rejected }
                receiptResult = rejected
            }
            val reads = start(source)
            reads.updateDraft("keep me")
            reads.sendCurrent("one")
            runCurrent()
            if (checkReceipt) reads.checkPendingReceipt()
            advanceUntilIdle()
            assertEquals("keep me", reads.state.chat?.draft)
            assertTrue(reads.state.queued.isEmpty())
            assertTrue(reads.state.chat?.sendError.orEmpty().contains("rejected"))
            assertEquals(listOf("one"), source.sent)
        }
    }

    @Test fun expiredAttachmentIsRemovedOnlyAfterMatchingDraftIsDurable() = runTest {
        val store = DraftStore().apply { reject = true }
        val original = queued.copy(status = "failed", attachments = listOf("art"), attachmentExpiresAtMs = 1)
        val queue = Queue(listOf(original))
        val reads = start(Source(), queue, store)
        reads.forceSendQueued("one")
        advanceUntilIdle()
        assertEquals(listOf(original), queue.items)
        store.reject = false
        queue.beforeWrite = { if (it.isEmpty()) assertEquals(queued.text, store.drafts["prof_work|s1"]?.text) }
        reads.forceSendQueued("one")
        advanceUntilIdle()
        assertTrue(queue.items.isEmpty())
        assertEquals(queued.text, store.drafts["prof_work|s1"]?.text)
    }

    @Test fun restoreNeverDeletesWithoutADraftStoreOrAfterANewerEdit() = runTest {
        val original = queued.copy(status = "failed", attachments = listOf("art"), attachmentExpiresAtMs = 1)
        val missingStore = Queue(listOf(original))
        val reads = start(Source(), missingStore)
        reads.forceSendQueued("one")
        advanceUntilIdle()
        assertEquals(listOf(original), missingStore.items)
        val edited = Queue(listOf(original))
        val store = DraftStore()
        val another = start(Source(), edited, store)
        another.forceSendQueued("one")
        another.updateDraft("new message")
        advanceUntilIdle()
        assertEquals(listOf(original), edited.items)
        assertEquals("new message", another.state.chat?.draft)
    }

    @Test fun terminalRetryRestoresDraftInsteadOfReplayingTheRejectedSubmissionId() = runTest {
        val source = Source().apply { post = { json("status" to "terminal", "outcome" to "rejected") } }
        val queue = Queue(listOf(queued))
        val store = DraftStore()
        val reads = start(source, queue, store, open = false)
        assertTrue(reads.open(key))
        runCurrent()
        reads.forceSendQueued("one")
        advanceUntilIdle()
        assertEquals(listOf("one"), source.sent)
        assertEquals(queued.text, store.drafts["prof_work|s1"]?.text)
        assertTrue(queue.items.isEmpty())
    }

    @Test fun stockFinalInventoryPageMayHavePaginationUnavailable() = runTest {
        for (n in listOf(100, 101, 200)) {
            val reads = start(Source().apply { sessions = n }, open = false)
            if (n > 100) reads.more(key.profileRef)
            advanceUntilIdle()
            assertEquals(n, reads.state.rows.size)
            assertTrue(reads.state.failedProfiles.isEmpty())
            reads.loadAllPushProjects()
            advanceUntilIdle()
            assertEquals(n, reads.state.rows.size)
        }
    }

    @Test fun catalogLimitMatchesBridgeIncludingDefaultProfile() = runTest {
        for (n in listOf(64, 65, 513, 514)) {
            val reads = start(Source().apply { profiles = n }, open = false)
            assertEquals(n > 513, reads.state.catalogUnavailable)
            if (n <= 513) assertEquals(n, reads.state.catalog.size)
        }
    }

    @Test fun bothWindowLimitsPreserveThePreviousWindowAndAllowExplicitMove() = runTest {
        val rows = (1..10_000).map { json("row_id" to it) }
        val full = MobileViewWindow(rows, "r", true, "next", "u", JSONObject())
        val older = MobileViewPage(listOf(json("row_id" to 0)), "r", false, null, "u", JSONObject())
        assertThrows(ViewWindowLimit::class.java) { MobileViewPages.prepend(full, older) }
        assertSame(rows, full.rows)
        assertEquals(0, MobileViewPages.moveOlder(full, older).rows.single().getInt("row_id"))

        val reads = start(Source().apply { newest = 45; body = "x".repeat(200_000) })
        reads.older()
        runCurrent()
        val before = requireNotNull(reads.state.chat?.window)
        assertEquals(30, before.rows.size)
        reads.older()
        runCurrent()
        assertSame(before, reads.state.chat?.window)
        assertFalse(reads.state.chat?.olderError.isNullOrBlank())
        assertFalse(reads.state.chat!!.unavailable)
        reads.older()
        runCurrent()
        val moved = requireNotNull(reads.state.chat?.window)
        assertEquals(1, moved.rows.first().getInt("row_id"))
        assertFalse(moved.hasMore)
        reads.retryChat()
        runCurrent()
        assertEquals(45, reads.state.chat!!.window!!.rows.last().getInt("row_id"))
    }

    @Test fun inFlightLiveRefreshCannotUndoAnExplicitMoveToOlderMessages() = runTest {
        val source = Source().apply { newest = 45; body = "x".repeat(200_000) }
        val reads = start(source, live = true)
        val release = CompletableDeferred<Unit>()
        try {
            reads.older()
            runCurrent()
            var refreshStarted = false
            source.beforeHead = { refreshStarted = true; release.await() }
            advanceTimeBy(8_000)
            runCurrent()
            assertTrue(refreshStarted)
            reads.older()
            runCurrent()
            assertFalse(reads.state.chat?.olderError.isNullOrBlank())
            reads.older()
            runCurrent()
            val moved = requireNotNull(reads.state.chat?.window)
            assertTrue(moved.browsingOlder)
            release.complete(Unit)
            runCurrent()
            assertSame(moved, reads.state.chat?.window)
        } finally {
            release.complete(Unit)
            reads.suspendReads()
        }
    }

    @Test fun bridgeCorrelationIdSurvivesProfileFailureAndDiagnosticExport() {
        val response = Response.Builder()
            .request(Request.Builder().url("https://bridge.example.ts.net/profiles").build())
            .protocol(Protocol.HTTP_1_1).code(503).message("busy")
            .header("X-Correlation-Id", "hm-bridge-123").header("Retry-After", "3").build()
        val failure = response.asHttpFailure(json("code" to "BRIDGE_QUEUE_TIMEOUT"))
        assertEquals(3L, failure.retryAfterSeconds)
        assertEquals("BRIDGE_QUEUE_TIMEOUT", failure.detail?.getString("code"))
        assertEquals("hm-bridge-123", NetworkErrorFormatter.diagnose(failure).correlationId)
        val report = ClientDiagnostics.buildRedactedReport("fixture", 1L, "14", 34, true, true, true, "local", "local", 0)
        assertTrue(report.contains("hm-bridge-123"))
        assertTrue(NetworkErrorFormatter.diagnose(IOException()).correlationId.startsWith("hm-local-"))
    }

    @Test fun staleCursorNeverDropsPreviousScrollAnchorAfterTwelvePages() = runTest {
        val source = Source().apply { newest = 240 }
        val reads = start(source)
        repeat(12) { reads.older(); runCurrent() }
        val previous = requireNotNull(reads.state.chat?.window)
        assertEquals(195, previous.rows.size)
        source.newest++
        reads.older()
        runCurrent()
        assertSame(previous, reads.state.chat?.window)
        assertFalse(reads.state.chat?.olderError.isNullOrBlank())
        reads.older()
        runCurrent()
        val recovered = requireNotNull(reads.state.chat?.window)
        assertTrue(recovered.rows.size >= 210)
        assertEquals(241, recovered.rows.last().getInt("row_id"))
        assertTrue(recovered.rows.any { it.getInt("row_id") == 46 })
    }

    @Test fun sparsePrefetchStillBackfillsFifteenVisibleMessagesWhenOpened() = runTest {
        val source = Source().apply { sparse = true }
        val reads = start(source, prefetch = true)
        assertEquals(15, reads.state.chat!!.window!!.rows.count { it.getString("role") == "assistant" })
        assertEquals(listOf(null, null, "30-15"), source.cursors)
    }

    @Test fun olderOnTruncatedOfflineCacheRestoresPaginationAfterReconnect() = runTest {
        val source = Source().apply { newest = 180 }
        val reads = start(source)
        repeat(6) { reads.older(); runCurrent() }
        reads.closeChat()
        source.unavailable = true
        assertTrue(reads.open(key))
        runCurrent()
        val cached = requireNotNull(reads.state.chat?.window)
        assertTrue(cached.hasMore)
        assertNull(cached.cursor)
        source.unavailable = false
        reads.older()
        runCurrent()
        assertNotNull(reads.state.chat?.window?.cursor)
        assertTrue(reads.state.chat!!.window!!.rows.size >= cached.rows.size)
    }

    @Test fun laterDirectPushWinsAgainstOldNonCancellableResolver() = runTest {
        lateinit var late: Continuation<JSONObject?>
        val source = Source().apply { resolve = { suspendCoroutine { late = it } } }
        val reads = start(source, open = false)
        reads.openPushTarget("a".repeat(64))
        runCurrent()
        reads.openPushTarget(null, key.profileRef, "s2")
        runCurrent()
        late.resume(json("profile_ref" to key.profileRef, "session_id" to "s1"))
        advanceUntilIdle()
        assertEquals("s2", reads.state.chat?.key?.sessionId)
    }

    @Test fun liveVoiceSelectsOnlyExactNumericReceiptRowEvenIfAnotherReplyArrived() = runTest {
        for (witness in listOf(31, "31", null, 99)) {
            val source = Source()
            val reads = start(source)
            var spoken: Any? = null
            var failed = false
            reads.onAssistantTurnCompleted = { spoken = it }
            reads.onAssistantTurnFailed = { failed = true }
            source.post = {
                source.newest = 32
                json("status" to "terminal", "outcome" to "completed",
                    "persisted_turn" to json("final_assistant_row_id" to witness))
            }
            assertTrue(reads.sendVoiceTurn("hello", "turn", isLiveVoiceTurn = true))
            advanceUntilIdle()
            assertEquals(if (witness == 31) 31 else null, spoken)
            assertEquals(witness != 31, failed)
        }
    }

    @Test fun closedThreadRetriesOnlyAfterDeadlineWithFreshContinuityRead() = runTest {
        val source = Source()
        source.post = {
            if (source.sent.size == 1) throw HttpFailure(429,
                json("code" to "BRIDGE_QUEUE_FULL", "upstream_attempted" to false), 3)
            json("status" to "terminal", "outcome" to "completed")
        }
        val queue = Queue(listOf(queued))
        start(source, queue, open = false)
        advanceTimeBy(2_999)
        runCurrent()
        assertEquals(listOf("one"), source.sent)
        advanceTimeBy(1)
        runCurrent()
        assertEquals(listOf("one", "one"), source.sent)
        assertEquals(2, source.cursors.size)
        assertTrue(queue.items.isEmpty())
    }

    @Test fun deadlineThatPassesDuringAnotherPostStillWakesAndRetries() = runTest {
        val source = Source()
        val release = CompletableDeferred<Unit>()
        source.post = {
            if (source.sent.size == 1) release.await()
            json("status" to "terminal", "outcome" to "completed")
        }
        val queue = Queue(listOf(queued, queued.copy(submissionId = "two", sessionId = "s2", retryNotBeforeMs = 11_000)))
        start(source, queue, open = false)
        advanceTimeBy(2_000)
        release.complete(Unit)
        advanceUntilIdle()
        assertEquals(listOf("one", "two"), source.sent)
        assertTrue(queue.items.isEmpty())
    }

    @Test fun retryWakeRechecksHeadAndIsCancelledWhenSuspended() = runTest {
        for (suspended in listOf(false, true)) {
            val source = Source().apply {
                post = { throw HttpFailure(503, json("code" to "BRIDGE_QUEUE_TIMEOUT", "upstream_attempted" to false), 2) }
            }
            val queue = Queue(listOf(queued))
            val reads = start(source, queue, open = false)
            if (suspended) reads.suspendReads() else source.newest++
            advanceTimeBy(2_001)
            runCurrent()
            assertEquals(listOf("one"), source.sent)
            assertEquals(if (suspended) "queued" else "conflict_changed", queue.items.single().status)
        }
    }
}
