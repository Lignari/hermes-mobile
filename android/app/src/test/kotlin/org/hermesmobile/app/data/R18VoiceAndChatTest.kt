package org.hermesmobile.app.data

import java.io.IOException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class R18VoiceAndChatTest {
    private val pc = ProfileReadAuthority("fixture", 1)
    private val key = ProfileConversationKey(pc, "prof_work", "s1")
    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().apply {
        fields.forEach { (key, value) -> put(key, value ?: JSONObject.NULL) }
    }

    private inner class Source : ProfileReadSource {
        var fileUploads = 0
        override suspend fun uploadImage(ref: String, sessionId: String, bytes: ByteArray, mime: String, filename: String): JSONObject {
            if (++fileUploads == 1) throw IOException("upload interrupted")
            return json("artifact_id" to "ok")
        }
        var offline = false
        var upload: suspend () -> JSONObject = { json("status" to "draft", "text" to "spoken") }
        var result: suspend () -> JSONObject = { json("status" to "ready", "text" to "recovered") }
        var submitResult = json("status" to "terminal", "outcome" to "rejected")
        var checkedOutcome = "completed"
        override suspend fun receipt(ref: String, submissionId: String) =
            if (checkedOutcome == "pending") json("status" to "unknown")
            else json("status" to "terminal", "outcome" to checkedOutcome)
        var controls = json("model" to "test", "context_tokens" to 80, "context_percent" to 80)
        var uploadedId: String? = null
        var checkedId: String? = null
        var postCount = 0
        var decisions = mutableListOf<String>()
        var generation = 1L
        val stopped = CompletableDeferred<Unit>()
        override suspend fun supported(): Boolean {
            if (offline) throw IOException("offline")
            return true
        }
        override suspend fun writesSupported() = true
        override suspend fun catalog() = json("profiles" to JSONArray().put(json("profile_ref" to key.profileRef, "label" to "Work")))
        override suspend fun inventory(ref: String, cursor: String?) = json(
            "sessions" to JSONArray().put(json("session_id" to "s1", "title" to "Alpha")),
            "coverage" to "native", "has_more" to false, "complete" to true, "next_cursor" to null,
        )
        override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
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
            postCount++
            return submitResult
        }
        override suspend fun sessionControls(ref: String, sessionId: String, forceRefresh: Boolean) = controls
        override suspend fun requests(ref: String, sessionId: String) = json(
            "requests" to JSONArray().put(json("prompt_id" to "decision", "choices" to JSONArray().put("deny"))),
            "execution_state" to "running", "execution_generation" to generation, "streaming_text" to "progress",
        )
        override suspend fun decide(ref: String, requestId: String, sessionId: String, executionGeneration: Long, choice: String): JSONObject {
            decisions += choice
            return JSONObject()
        }
        override suspend fun interrupt(ref: String, sessionId: String, executionGeneration: Long): JSONObject {
            stopped.await()
            return json("stopped" to true)
        }
        override suspend fun voiceUpload(ref: String, sessionId: String, voiceId: String, wav: ByteArray, expectedProvider: String?): JSONObject {
            uploadedId = voiceId
            return upload()
        }
        override suspend fun voiceGet(ref: String, sessionId: String, voiceId: String): JSONObject {
            checkedId = voiceId
            return result()
        }
        override suspend fun speechRequest(ref: String, sessionId: String, requestId: String, messageId: Any, expectedProvider: String?) =
            json("status" to "queued")
        override suspend fun speechGet(ref: String, sessionId: String, requestId: String) = result()
    }

    private fun TestScope.open(source: Source, sealed: Boolean = false): LocalProfileReads {
        val reads = LocalProfileReads(this, { pc }, source,
            privateProfilesProvider = { if (sealed) setOf(key.profileRef) else emptySet() })
        reads.enable()
        reads.refresh()
        runCurrent()
        assertTrue(reads.open(key))
        runCurrent()
        assertNotNull(reads.state.chat?.window)
        return reads
    }

    @Test fun directVoiceSurvivesFailedProofOrRefusalAndClearsOnSuccess() = runTest {
        for (mode in listOf("offline", "rejected", "completed")) {
            val source = Source().apply {
                upload = {
                    offline = mode == "offline"
                    json("status" to "draft", "text" to "spoken")
                }
                submitResult = json("status" to "terminal", "outcome" to mode)
            }
            val reads = open(source, sealed = true)
            reads.updateDraft("keep")
            reads.transcribeProfileAudio(byteArrayOf(1), autoSend = true)
            runCurrent()
            assertEquals("keep", reads.state.chat?.draft)
            assertEquals(if (mode == "completed") null else "spoken", reads.state.chat?.voiceDraft?.text)
            assertTrue(reads.state.queued.isEmpty())
            reads.lockSessionPreserveNormal()
            assertNull(reads.state.chat)
        }
    }

    @Test fun checkedVoiceReceiptClearsOnlyTheUneditedDeliveredTranscript() = runTest {
        for (outcome in listOf("completed", "rejected", "edited")) {
            val source = Source().apply {
                submitResult = json("status" to "unknown")
                checkedOutcome = if (outcome == "edited") "completed" else outcome
            }
            val reads = open(source, sealed = true)
            reads.transcribeProfileAudio(byteArrayOf(1), autoSend = true)
            runCurrent()
            assertEquals("spoken", reads.state.chat?.voiceDraft?.text)
            if (outcome == "edited") reads.editVoiceDraft("corrected")
            reads.checkPendingReceipt()
            runCurrent()
            val expected = when (outcome) {
                "completed" -> null
                "edited" -> "corrected"
                else -> "spoken"
            }
            assertEquals(expected, reads.state.chat?.voiceDraft?.text)
            assertEquals(1, source.postCount)
        }
    }

    @Test fun backgroundedTranscriptionCanBeCheckedOnlyOnNormalProfile() = runTest {
        for (sealed in listOf(false, true)) {
            val source = Source().apply { upload = { json("status" to "queued") } }
            val reads = open(source, sealed)
            reads.transcribeProfileAudio(byteArrayOf(1))
            runCurrent()
            assertNotNull(source.uploadedId)
            reads.suspendReads()
            reads.lockSessionPreserveNormal()
            if (sealed) {
                assertNull(reads.state.chat)
            } else {
                assertEquals("timeout", reads.state.chat?.voiceDraft?.status)
                reads.checkVoiceDraftStatus()
                runCurrent()
                assertEquals(source.uploadedId, source.checkedId)
                assertEquals("recovered", reads.state.chat?.voiceDraft?.text)
            }
            assertEquals(0, source.postCount)
        }
    }

    @Test fun lostUploadReplyAllowsLookupWithoutAnotherUpload() = runTest {
        val source = Source().apply { upload = { throw IOException("response lost") } }
        val reads = open(source)
        reads.transcribeProfileAudio(byteArrayOf(1), autoSend = true)
        advanceUntilIdle()
        assertEquals("timeout", reads.state.chat?.voiceDraft?.status)
        reads.checkVoiceDraftStatus()
        runCurrent()
        assertEquals(source.uploadedId, source.checkedId)
        assertEquals("recovered", reads.state.chat?.voiceDraft?.text)
        assertEquals(0, source.postCount)
    }

    @Test fun temporaryHttpFailureAfterAcceptanceKeepsBothLookupIds() = runTest {
        val source = Source().apply {
            upload = { json("status" to "queued") }
            result = { throw HttpFailure(503) }
        }
        val reads = open(source)
        reads.transcribeProfileAudio(byteArrayOf(1))
        reads.speakProfileMessage("m1")
        advanceUntilIdle()
        assertEquals("timeout", reads.state.chat?.voiceDraft?.status)
        assertEquals("timeout", reads.state.chat?.speech?.status)
        source.result = { json("status" to "ready", "text" to "ok") }
        reads.checkVoiceDraftStatus()
        runCurrent()
        assertEquals("ok", reads.state.chat?.voiceDraft?.text)
        assertEquals(source.uploadedId, source.checkedId)
    }

    @Test fun expiredTranscriptionAndSpeechStopOfferingRetry() = runTest {
        val source = Source().apply {
            upload = { json("status" to "queued") }
            result = { throw IOException("temporary") }
        }
        val reads = open(source)
        reads.transcribeProfileAudio(byteArrayOf(1))
        reads.speakProfileMessage("m1")
        advanceUntilIdle()
        assertEquals("timeout", reads.state.chat?.voiceDraft?.status)
        assertEquals("timeout", reads.state.chat?.speech?.status)
        source.result = { throw HttpFailure(410) }
        reads.checkVoiceDraftStatus()
        reads.checkSpeechStatus()
        runCurrent()
        assertEquals("failed", reads.state.chat?.voiceDraft?.status)
        assertEquals("failed", reads.state.chat?.speech?.status)
    }

    @Test fun missingMeasurementClearsOldPercentage() = runTest {
        val source = Source()
        val reads = open(source)
        reads.refreshSessionControls()
        runCurrent()
        assertEquals(80, reads.state.chat?.controls?.contextPercent)
        source.controls = json("model" to "test", "context_tokens" to null, "context_percent" to null, "context_available" to false)
        reads.refreshSessionControls()
        runCurrent()
        assertNull(reads.state.chat?.controls?.contextPercent)
        assertEquals(0L, reads.state.chat?.controls?.contextTokens)
    }

    @Test fun onlyOfferedDecisionCanBeSent() = runTest {
        val source = Source()
        val reads = open(source)
        val prompt = reads.state.chat!!.pendingApprovals.single()
        reads.decideApproval(prompt, "once")
        runCurrent()
        assertTrue(source.decisions.isEmpty())
        reads.decideApproval(prompt, "deny")
        runCurrent()
        assertEquals(listOf("deny"), source.decisions)
    }

    @Test fun oldInterruptCannotClearTheNextGeneration() = runTest {
        val source = Source()
        val reads = open(source)
        reads.interruptCurrent()
        runCurrent()
        source.generation = 2
        reads.open(key)
        runCurrent()
        assertEquals(2L, reads.state.chat?.executionGeneration)
        source.stopped.complete(Unit)
        runCurrent()
        assertEquals("running", reads.state.chat?.executionState)
        assertEquals("progress", reads.state.chat?.streamingText)
    }

    @Test fun pushTitleIsUsedOutsideInventoryAndMetadataWinsWhenPresent() = runTest {
        val reads = open(Source())
        assertTrue(reads.openProfileTarget(key.profileRef, "s2", "From notification"))
        runCurrent()
        assertEquals("From notification", reads.state.chat?.title)
        assertTrue(reads.openProfileTarget(key.profileRef, "s1", "Outdated"))
        runCurrent()
        assertEquals("Alpha", reads.state.chat?.title)
    }

    @Test fun failedShareRetainsOnlyTheFileForExplicitRetry() = runTest {
        val source = Source()
        val reads = open(source)
        val attachment = AttachmentPolicy.validate("hello".toByteArray(), "text/plain", "sample.txt").getOrThrow()
        reads.applyShareIn(key, "one copy", attachment)
        runCurrent()
        assertNull(reads.state.chat?.pendingAttachment)
        assertEquals("sample.txt", reads.state.chat?.retryShare?.filename)
        reads.retrySharedAttachment()
        runCurrent()
        assertEquals(2, source.fileUploads)
        assertEquals("ok", reads.state.chat?.pendingAttachment?.artifactId)
        assertNull(reads.state.chat?.retryShare)
        assertEquals("one copy", reads.state.chat?.draft)
    }

    @Test fun rejectionAndUnconfirmedReceiptFollowAllFiveLanguages() = runTest {
        val prior = AppLanguageRegistry.current
        try {
            val messages = AppLanguage.entries.map { lang ->
                AppLanguageRegistry.current = lang
                val source = Source()
                val reads = open(source)
                reads.updateDraft("message")
                reads.sendCurrent()
                runCurrent()
                val rejected = requireNotNull(reads.state.chat?.sendError)
                source.submitResult = json("status" to "unknown")
                source.checkedOutcome = "pending"
                reads.sendCurrent()
                runCurrent()
                reads.checkPendingReceipt()
                runCurrent()
                rejected to requireNotNull(reads.state.chat?.sendError)
            }
            assertEquals(5, messages.map { it.first }.distinct().size)
            assertEquals(5, messages.map { it.second }.distinct().size)
        } finally {
            AppLanguageRegistry.current = prior
        }
    }

    @Test fun attachmentFailuresFollowAllFiveLanguages() {
        val prior = AppLanguageRegistry.current
        try {
            val errors = AppLanguage.entries.map { lang ->
                AppLanguageRegistry.current = lang
                AttachmentPolicy.validate(byteArrayOf(), "text/plain", "a.txt").exceptionOrNull()?.message
            }
            assertTrue(errors.all { !it.isNullOrBlank() })
            assertEquals(5, errors.toSet().size)
        } finally {
            AppLanguageRegistry.current = prior
        }
    }
}
