package org.hermesmobile.app.data

import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class R16AndroidDataTest {
    @org.junit.Before fun usePolishForAssertions() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.PL
    }
    @org.junit.After fun restoreDefaultLanguage() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.EN_UK
    }

    private val pc = ProfileReadAuthority("fixture", 1)
    private val key = ProfileConversationKey(pc, "prof_work", "s1")
    private fun json(vararg values: Pair<String, Any?>) = JSONObject().apply {
        values.forEach { (key, value) -> put(key, value ?: JSONObject.NULL) }
    }

    private class Queue : ProfileOutboxPersistence {
        var items = emptyList<ProfileQueuedItem>()
        var writes = 0
        var failWrite = -1
        override fun load() = items
        override fun save(items: List<ProfileQueuedItem>) { this.items = items }
        override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
            if (++writes == failWrite) return false
            save(items)
            return true
        }
    }

    private inner class Source : ProfileReadSource {
        val sent = mutableListOf<String>()
        val created = mutableListOf<String>()
        var now = 10_000L
        var unavailable = false
        var nextPage = false
        var transcript = ""
        var updateCount = 0
        var failCreate = false
        var validationFailure = false
        var expires = 12L
        var artifact = "art-one"
        val sentAttachments = mutableListOf<List<String>>()
        var failPreferences = false
        var submitAction: suspend () -> JSONObject = { json("status" to "running") }
        override suspend fun supported() = true
        override suspend fun writesSupported() = true
        override suspend fun catalog() = json("profiles" to JSONArray().put(json("profile_ref" to key.profileRef, "label" to "Work")))
        override suspend fun inventory(ref: String, cursor: String?): JSONObject {
            val more = nextPage && cursor == null
            val id = if (cursor == null) "s1" else "s2"
            return json(
                "sessions" to JSONArray().put(json("session_id" to id, "title" to id, "project_id" to id)),
                "coverage" to "native", "has_more" to more, "complete" to !more,
                "next_cursor" to if (more) "next" else null,
            )
        }
        override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
            if (unavailable) throw IOException("offline")
            return json(
                "schema_version" to 1, "available" to true, "session_id" to session,
                "coverage" to "owner-passive-display-window-v1", "authoritative_display" to true, "atomic" to false,
                "owner" to json("instance_id" to "test", "profile_id" to "work", "authority_epoch" to 1),
                "pagination" to json("limit" to 15, "returned" to 1, "source_returned" to 1, "has_older" to false, "older_cursor" to null),
                "messages" to JSONArray().put(json("row_id" to "m1", "role" to "assistant", "text" to "Test")),
                "window" to json("history_generation" to "rev", "upper_bound" to "upper", "projection_version" to "canonical-display-v1", "visible_head" to "head"),
                "raw_state" to json("known" to true, "is_empty" to false),
                "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
                "stream" to json("replay_epoch" to null, "last_sequence" to null),
            )
        }
        override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
            sent += submissionId
            return submitAction()
        }
        override suspend fun receipt(ref: String, submissionId: String) = json("status" to "terminal", "outcome" to "completed")
        override suspend fun createSession(ref: String, title: String, requestId: String): JSONObject {
            created += requestId
            if (validationFailure) throw HttpFailure(422)
            if (failCreate) throw IOException("response lost")
            return json("session_id" to "s1", "title" to title)
        }
        override suspend fun pushPreferences(): JSONObject {
            if (failPreferences) throw IOException("offline")
            return json("scope" to "pinned", "allowed_profiles" to JSONArray().put("prof_work"))
        }
        override suspend fun updatePushPreferences(enabled: Boolean, scope: String, allowedProfiles: List<String>?, allowedProjects: List<String>?): JSONObject {
            updateCount++
            return json("scope" to scope, "allowed_profiles" to allowedProfiles?.let { JSONArray(it) },
                "allowed_projects" to allowedProjects?.let { JSONArray(it) })
        }
        override suspend fun voiceUpload(ref: String, sessionId: String, voiceId: String, wav: ByteArray, expectedProvider: String?) =
            json("status" to "draft", "text" to transcript)
        override suspend fun uploadImage(ref: String, sessionId: String, bytes: ByteArray, mime: String, filename: String) =
            json("artifact_id" to artifact, "expires_at" to expires)

        override suspend fun submitWithAttachments(
            ref: String, session: String, submissionId: String, text: String, attachments: List<String>,
        ): JSONObject {
            sentAttachments += attachments
            return submit(ref, session, submissionId, text)
        }
    }

    private class DraftStore : ProfileCachePersistence {
        var readable = true
        var durable = emptyMap<String, CachedDraftEntry>()
        var delaySnapshot = false
        val release = CountDownLatch(1)
        override fun load(binding: String, nowMs: Long): CachedProfileSnapshot? = null
        override fun loadDraftsChecked(binding: String, nowMs: Long) = if (readable) durable else null
        override fun saveDrafts(binding: String, drafts: Map<String, CachedDraftEntry>, nowMs: Long) { durable = drafts }
        override fun save(binding: String, snapshot: CachedProfileSnapshot, nowMs: Long) {
            if (delaySnapshot) check(release.await(5, TimeUnit.SECONDS))
        }
        override fun clear() = Unit
        override fun loadReplyMedia(binding: String, profileRef: String, mediaId: String, nowMs: Long): ByteArray? = null
        override fun saveReplyMedia(binding: String, profileRef: String, mediaId: String, bytes: ByteArray, nowMs: Long) = Unit
    }

    private fun TestScope.open(
        source: Source, queue: Queue = Queue(), sealed: Boolean = false, store: DraftStore? = null,
    ): LocalProfileReads {
        val reads = LocalProfileReads(this, { pc }, source, pollIntervalMs = 1, outboxPersistence = queue,
            cachePersistence = store?.let { { it } },
            clock = { source.now }, privateProfilesProvider = { if (sealed) setOf(key.profileRef) else emptySet() })
        reads.enable()
        reads.refresh()
        advanceUntilIdle()
        assertTrue(reads.open(key))
        advanceUntilIdle()
        assertNotNull(reads.state.chat?.window)
        return reads
    }

    @Test fun interruptedPostRestoresReceiptWithoutDuplicatingDraft() = runTest {
        val source = Source().apply { submitAction = { awaitCancellation() } }
        val reads = open(source)
        reads.updateDraft("one command")
        reads.sendCurrent("one")
        runCurrent()
        reads.suspendReads()
        advanceUntilIdle()
        reads.refresh(reopen = true)
        advanceUntilIdle()
        assertEquals("one", reads.state.chat?.pendingSubmissionId)
        assertEquals("unknown", reads.state.chat?.sendStatus)
        reads.sendCurrent("duplicate")
        runCurrent()
        assertEquals(listOf("one"), source.sent)
        assertTrue(reads.state.queued.none { it.submissionId == "duplicate" })
        reads.checkPendingReceipt()
        advanceUntilIdle()
        assertTrue(reads.state.queued.isEmpty())
        assertEquals("", reads.state.chat?.draft)
    }

    @Test fun failedInitialReadIsRetriedAndMergedWithLocalEdits() = runTest {
        val store = DraftStore().apply {
            readable = false
            durable = mapOf("prof_work|s1" to CachedDraftEntry("old", 1), "prof_work|s2" to CachedDraftEntry("other", 1))
        }
        val reads = LocalProfileReads(this, { pc }, Source(), cachePersistence = { store }, clock = { 10L })
        reads.enable()
        reads.refresh()
        advanceUntilIdle()
        assertTrue(reads.open(key))
        advanceUntilIdle()
        reads.updateDraft("edited")
        store.readable = true
        reads.enable()
        reads.flushDraftsNow()
        assertEquals("edited", store.durable["prof_work|s1"]?.text)
        assertEquals("other", store.durable["prof_work|s2"]?.text)
        assertTrue(reads.hasDraft(key.copy(sessionId = "s2")))
    }

    @Test fun queuedSnapshotDoesNotAcknowledgeDraftBeforeIo() = runTest {
        val store = DraftStore().apply { delaySnapshot = true }
        val helper = ProfileViewCacheHelper(this, { 10L }, { store })
        helper.hydrateFromDisk(pc)
        helper.putDraft("prof_work", "s1", "last character")
        try {
            helper.saveSnapshotAsync(pc.binding, emptyList(), emptyMap())
            helper.flushDirtyDraftsBeforeLock(pc.binding)
            assertEquals("last character", store.durable["prof_work|s1"]?.text)
        } finally {
            store.release.countDown()
        }
    }

    @Test fun definiteQueueRefusalsRetryWithOriginalIdOnly() = runTest {
        for ((code, reason) in listOf(429 to "BRIDGE_QUEUE_FULL", 503 to "BRIDGE_QUEUE_TIMEOUT")) {
            val source = Source().apply { submitAction = { throw HttpFailure(code, json("code" to reason, "upstream_attempted" to false), 3) } }
            val reads = open(source)
            reads.updateDraft("message")
            reads.sendCurrent("original")
            runCurrent()
            assertEquals("queued", reads.state.queued.single().status)
            assertNull(reads.state.chat?.pendingSubmissionId)
            source.submitAction = { json("status" to "terminal", "outcome" to "completed") }
            reads.retryChat()
            runCurrent()
            assertEquals(listOf("original"), source.sent)
            source.now += 4_000
            reads.retryChat()
            advanceUntilIdle()
            assertEquals(listOf("original", "original"), source.sent)
            assertTrue(reads.state.queued.isEmpty())
        }
    }

    @Test fun ambiguousQueueResponseStillRequiresReceipt() = runTest {
        val source = Source().apply { submitAction = { throw HttpFailure(429, json("code" to "BRIDGE_QUEUE_FULL")) } }
        val reads = open(source)
        reads.updateDraft("message")
        reads.sendCurrent("original")
        advanceUntilIdle()
        assertEquals("unknown", reads.state.queued.single().status)
        assertEquals("original", reads.state.chat?.pendingSubmissionId)
    }

    @Test fun acceptedMessageRetriesOnlyFailedDiskRemoval() = runTest {
        val queue = Queue().apply { failWrite = 2 }
        val source = Source()
        val reads = open(source, queue)
        reads.updateDraft("one")
        reads.sendCurrent("accepted")
        advanceUntilIdle()
        assertEquals(listOf("accepted"), source.sent)
        assertTrue(reads.state.queued.isEmpty())
        assertTrue(queue.items.isEmpty())
        assertTrue(queue.writes >= 3)
    }

    @Test fun directSendNeverClaimsAutomaticRetry() = runTest {
        val source = Source().apply { submitAction = { throw HttpFailure(503, json("code" to "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE")) } }
        val reads = open(source, sealed = true)
        reads.updateDraft("manual")
        reads.sendCurrent()
        advanceUntilIdle()
        assertTrue(reads.state.queued.isEmpty())
        assertTrue(reads.state.chat?.sendError.orEmpty().contains("ręcznie"))
        assertEquals("manual", reads.state.chat?.draft)
    }

    @Test fun connectionCheckPreservesConfirmedWindowOnFailure() = runTest {
        val source = Source()
        val reads = open(source)
        val window = reads.state.chat?.window
        source.unavailable = true
        reads.retryChat()
        assertSame(window, reads.state.chat?.window)
        advanceUntilIdle()
        assertSame(window, reads.state.chat?.window)
        assertFalse(reads.state.chat!!.liveReady)
    }

    @Test fun pushEditsWaitForSuccessfulGetAndSerialize() = runTest {
        val source = Source().apply { failPreferences = true }
        val reads = open(source)
        reads.refreshPushPreferences()
        reads.updatePushPreferences(scope = "recent_24h")
        advanceUntilIdle()
        reads.updatePushPreferences(scope = "all")
        advanceUntilIdle()
        assertEquals(0, source.updateCount)
        source.failPreferences = false
        reads.refreshPushPreferences()
        advanceUntilIdle()
        reads.updatePushPreferences(scope = "recent_24h")
        reads.updatePushPreferences(enabled = false)
        advanceUntilIdle()
        assertEquals(1, source.updateCount)
        assertEquals(listOf("prof_work"), reads.state.pushPreferences.allowedProfiles)
    }

    @Test fun incompleteProjectSelectionCannotReplaceAll() = runTest {
        val source = Source().apply { nextPage = true }
        val reads = open(source)
        reads.refreshPushPreferences()
        advanceUntilIdle()
        reads.updatePushPreferences(allowedProjects = listOf("s1"))
        advanceUntilIdle()
        assertEquals(0, source.updateCount)
    }

    @Test fun sameConversationPushCreatesFreshNavigationEvent() = runTest {
        val reads = open(Source())
        val before = reads.state
        reads.openPushTarget(null, key.profileRef, key.sessionId)
        assertNotEquals(before, reads.state)
        assertEquals(before.chat?.opening, reads.state.chat?.opening)
        advanceUntilIdle()
    }

    @Test fun oversizedVoiceTurnsRemainIntactForReview() = runTest {
        for (text in listOf("x".repeat(32_001), "ą".repeat(16_385))) {
            val source = Source().apply { transcript = text }
            val reads = open(source)
            reads.transcribeProfileAudio(byteArrayOf(1), autoSend = true)
            advanceUntilIdle()
            assertTrue(source.sent.isEmpty())
            assertEquals("ready", reads.state.chat?.voiceDraft?.status)
            assertEquals(text, reads.state.chat?.voiceDraft?.text)
            assertFalse(reads.state.chat?.draftTruncatedNotice.isNullOrBlank())
            reads.editVoiceDraft("short")
            reads.applyVoiceDraftToComposer()
            assertEquals("short", reads.state.chat?.draft)
            assertNull(reads.state.chat?.voiceDraft)
        }
    }

    @Test fun onlyExplicitBooleanFalseMakesAdmissionRejectionsRetryable() {
        for (attempted in listOf(false, true, "false", 0, null)) {
            val raw = json("code" to "BRIDGE_QUEUE_FULL", "upstream_attempted" to attempted)
            val detail = submissionFailureDetail(429, raw, false)
            assertEquals(attempted == false, HttpFailure(429, detail).isQueueRefusal())
            assertFalse(HttpFailure(503, detail).isQueueRefusal())
        }
        val item = ProfileQueuedItem("q", key.profileRef, key.sessionId, "hello", 100, retryNotBeforeMs = 5_000)
        assertEquals(5_000L, ProfileOutboxJson.decode(ProfileOutboxJson.encode(listOf(item))).single().retryNotBeforeMs)
    }

    @Test fun attachmentExpirySurvivesPersistenceAndRequiresFreshUpload() = runTest {
        val source = Source()
        val store = DraftStore()
        val reads = open(source, store = store)
        val pdf = "%PDF-1.7\n1 0 obj".toByteArray()
        assertTrue(reads.attachFile(pdf, "application/pdf", "a.pdf"))
        advanceUntilIdle()
        assertEquals(12_000L, reads.state.chat?.pendingAttachment?.expiresAtMs)
        reads.updateDraft("keep this message")
        source.submitAction = { throw HttpFailure(503, json("code" to "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE")) }
        reads.sendCurrent("first-id")
        advanceUntilIdle()
        val stored = ProfileOutboxJson.decode(ProfileOutboxJson.encode(reads.state.queued)).single()
        assertEquals(12_000L, stored.attachmentExpiresAtMs)
        source.now = 13_000
        reads.retryChat()
        advanceUntilIdle()
        assertEquals(OutboxErrorCodes.ATTACHMENT_EXPIRED, reads.state.queued.single().errorCode)
        assertEquals(listOf("first-id"), source.sent)
        reads.forceSendQueued(stored.submissionId)
        advanceUntilIdle()
        assertEquals(reads.state.chat?.draft, store.durable["prof_work|s1"]?.text)
        assertEquals(stored.text, reads.state.chat?.draft)
        assertNull(reads.state.chat?.pendingAttachment)
        assertTrue(reads.state.queued.isEmpty())
        source.expires = 20L
        source.artifact = "replacement"
        source.submitAction = { json("status" to "terminal", "outcome" to "completed") }
        assertTrue(reads.attachFile(pdf, "application/pdf", "b.pdf"))
        advanceUntilIdle()
        reads.sendCurrent()
        advanceUntilIdle()
        assertEquals(2, source.sent.size)
        assertNotEquals("first-id", source.sent.last())
        assertEquals(listOf("replacement"), source.sentAttachments.last())
    }

    @Test fun attachmentNotFoundIsDistinctFromConversationNotFound() = runTest {
        for (message in listOf("attachment not found for this profile session", "attachment unavailable", "artifact unavailable")) {
            val detail = submissionFailureDetail(404, message, true)
            assertEquals(OutboxErrorCodes.ATTACHMENT_EXPIRED, detail?.optString("code"))
            assertNull(submissionFailureDetail(404, message, false))
        }
        assertNull(submissionFailureDetail(404, "session not found", true))
        val source = Source().apply {
            submitAction = { throw HttpFailure(404, submissionFailureDetail(404, "attachment unavailable", true)) }
        }
        val store = DraftStore()
        val reads = open(source, store = store)
        reads.updateDraft("body")
        assertTrue(reads.attachFile("%PDF-1.7\n1 0 obj".toByteArray(), "application/pdf", "a.pdf"))
        advanceUntilIdle()
        reads.sendCurrent()
        advanceUntilIdle()
        val failed = reads.state.queued.single()
        assertEquals(OutboxErrorCodes.ATTACHMENT_EXPIRED, failed.errorCode)
        reads.forceSendQueued(failed.submissionId)
        advanceUntilIdle()
        assertEquals(reads.state.chat?.draft, store.durable["prof_work|s1"]?.text)
        assertEquals("body", reads.state.chat?.draft)
        assertEquals(1, source.sent.size)
    }

    @Test fun retryCreateReusesIntentWhileNewCreateGetsNewRequest() = runTest {
        val source = Source().apply { failCreate = true }
        val reads = open(source)
        reads.createSession(key.profileRef, "Title")
        advanceUntilIdle()
        val intent = requireNotNull(reads.state.pendingCreate)
        assertEquals("Title", intent.title)
        assertEquals(key.profileRef, intent.profileRef)
        source.failCreate = false
        reads.retryPendingCreate()
        advanceUntilIdle()
        assertEquals(listOf(intent.requestId, intent.requestId), source.created)
        assertNull(reads.state.pendingCreate)
        reads.createSession(key.profileRef, "Title")
        advanceUntilIdle()
        assertNotEquals(source.created.first(), source.created.last())
        source.validationFailure = true
        reads.createSession(key.profileRef, "Rejected")
        advanceUntilIdle()
        assertNull(reads.state.pendingCreate)
        assertNotNull(reads.state.createError)
    }

    @Test fun projectInventoryIncludesSecondPageBeforeRestriction() = runTest {
        val source = Source().apply { nextPage = true }
        val reads = open(source)
        reads.refreshPushPreferences()
        advanceUntilIdle()
        assertFalse(reads.state.canLimitPushProjects)
        reads.loadAllPushProjects()
        advanceUntilIdle()
        assertTrue(reads.state.canLimitPushProjects)
        val projects = reads.state.rows.map { it.metadata.getString("project_id") }
        assertEquals(listOf("s1", "s2"), projects)
        reads.updatePushPreferences(allowedProjects = projects - "s1")
        advanceUntilIdle()
        assertEquals(listOf("s2"), reads.state.pushPreferences.allowedProjects)
    }

    @Test fun sharingReportsPerElementAcceptanceWithoutDroppingPendingContent() = runTest {
        val source = Source()
        val reads = open(source)
        val attachment = AttachmentPolicy.validate("%PDF-1.7\n1 0 obj".toByteArray(), "application/pdf", "a.pdf").getOrThrow()
        val missing = reads.applyShareIn(key.copy(sessionId = "missing"), "body", attachment)
        assertFalse(missing.text || missing.attachment)
        assertTrue(reads.attachFile(attachment.bytes, attachment.mime, attachment.filename))
        val busy = reads.applyShareIn(key, "one copy", attachment)
        assertTrue(busy.text)
        assertFalse(busy.attachment)
        advanceUntilIdle()
        reads.clearAttachment()
        val retry = reads.applyShareIn(key, null, attachment)
        assertTrue(retry.attachment)
        advanceUntilIdle()
        assertEquals("one copy", reads.state.chat?.draft)
        reads.updateDraft("x".repeat(32_000))
        assertFalse(reads.applyShareIn(key, "overflow", null).text)
        assertEquals(32_000, reads.state.chat?.draft?.length)
    }
}
