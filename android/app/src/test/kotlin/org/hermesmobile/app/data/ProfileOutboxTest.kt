package org.hermesmobile.app.data

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ProfileOutboxTest {
    @org.junit.Before fun usePolishForAssertions() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.PL
    }
    @org.junit.After fun restoreDefaultLanguage() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.EN_UK
    }

    private val auth = ProfileReadAuthority("pc-binding-1", 1L)

    private class MemoryPersistence : ProfileOutboxPersistence {
        var stored: List<ProfileQueuedItem> = emptyList()
        var saves = 0
        override fun load(): List<ProfileQueuedItem> = stored
        override fun save(items: List<ProfileQueuedItem>) {
            saves++
            stored = items
        }
    }

    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().also { obj ->
        fields.forEach { (k, v) -> obj.put(k, v ?: JSONObject.NULL) }
    }

    private fun pageJson(sessionId: String, upperBound: String, vararg msgs: Pair<String, String>): JSONObject {
        val arr = JSONArray()
        for ((rowId, text) in msgs) {
            arr.put(json("row_id" to rowId, "role" to "assistant", "text" to text))
        }
        return json(
            "schema_version" to 1,
            "available" to true,
            "session_id" to sessionId,
            "coverage" to "owner-passive-display-window-v1",
            "authoritative_display" to true,
            "atomic" to false,
            "owner" to json("instance_id" to "inst-1", "profile_id" to "work-home", "authority_epoch" to 7),
            "pagination" to json("limit" to 15, "returned" to msgs.size, "source_returned" to msgs.size, "has_older" to false, "older_cursor" to null),
            "messages" to arr,
            "window" to json("history_generation" to "revision", "upper_bound" to upperBound, "projection_version" to "canonical-display-v1"),
            "raw_state" to json("known" to true, "is_empty" to false),
            "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
            "stream" to json("replay_epoch" to null, "last_sequence" to null),
        )
    }

    private fun inventoryJson(sessionId: String): JSONObject = json(
        "sessions" to JSONArray().put(json("session_id" to sessionId, "title" to "Robocza")),
        "coverage" to "native",
        "has_more" to false,
        "complete" to true,
        "next_cursor" to null,
    )

    private fun catalogJson(ref: String): JSONObject =
        json("profiles" to JSONArray().put(json("profile_ref" to ref, "label" to "Work")))

    @Test
    fun offlineQueuePersistsDeletesLocallyAndAutoFlushesWhenHistoryUnchanged() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val persistence = MemoryPersistence()
        var online = true
        var upperBound = "ub-10"
        val submitted = mutableListOf<Pair<String, String>>()

        val source = object : ProfileReadSource {
            override suspend fun supported(): Boolean = if (online) true else throw java.io.IOException("offline")
            override suspend fun writesSupported(): Boolean = online
            override suspend fun catalog(): JSONObject = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?): JSONObject = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject =
                pageJson(session, upperBound, "r1" to "Hej")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                if (!online) throw java.io.IOException("offline")
                submitted += submissionId to text
                return json("status" to "terminal", "outcome" to "completed")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        // Passive reads MUST NOT save to persistence.
        assertEquals(0, persistence.saves)

        val key = ProfileConversationKey(auth, "prof_work", "s1")
        assertTrue(reads.open(key))
        scope.advanceUntilIdle()
        assertEquals(0, persistence.saves)

        // Go offline -> send enqueues locally without failing
        online = false
        reads.updateDraft("Wiadomość offline 1")
        reads.sendCurrent("sub-offline-1")
        scope.advanceUntilIdle()
        assertEquals(1, reads.state.queued.size)
        assertEquals("queued", reads.state.queued.first().status)
        assertEquals(1, persistence.stored.size)

        // Enqueue second item and delete it locally via x
        reads.updateDraft("Do usunięcia")
        reads.sendCurrent("sub-delete-me")
        scope.advanceUntilIdle()
        assertEquals(2, reads.state.queued.size)
        reads.deleteLocalQueued("sub-delete-me")
        scope.advanceUntilIdle()
        assertEquals(1, reads.state.queued.size)
        assertEquals("sub-offline-1", reads.state.queued.first().submissionId)

        // Come back online with UNCHANGED history (upperBound == "ub-10") -> auto-flush sends automatically!
        online = true
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-offline-1" to "Wiadomość offline 1"), submitted)
        assertTrue(reads.state.queued.isEmpty())
    }

    @Test
    fun autoFlushStopsWithConflictChangedWhenHistoryMovedForwardAndAllowsForceSend() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val persistence = MemoryPersistence()
        var online = true
        var upperBound = "ub-10"
        var latestRowId = "r1"
        val submitted = mutableListOf<String>()

        val source = object : ProfileReadSource {
            override suspend fun supported(): Boolean = if (online) true else throw java.io.IOException("offline")
            override suspend fun writesSupported(): Boolean = online
            override suspend fun catalog(): JSONObject = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?): JSONObject = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject =
                pageJson(session, upperBound, latestRowId to "Wiadomość $latestRowId")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                if (!online) throw java.io.IOException("offline")
                submitted += submissionId
                return json("status" to "terminal", "outcome" to "completed")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // Offline enqueue at upperBound="ub-10"
        online = false
        reads.updateDraft("Czy nadal aktualne?")
        reads.sendCurrent("sub-conflict-1")
        scope.advanceUntilIdle()
        assertEquals("queued", reads.state.queued.single().status)

        // History changed on PC (upperBound="ub-15", new message r2) -> reconnect MUST NOT auto-send
        online = true
        upperBound = "ub-15"
        latestRowId = "r2"
        reads.retryChat()
        scope.advanceUntilIdle()
        assertTrue(submitted.isEmpty())
        assertEquals("conflict_changed", reads.state.queued.single().status)

        // Explicit user action "Wyślij mimo zmiany" sends it
        reads.forceSendQueued("sub-conflict-1")
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-conflict-1"), submitted)
        assertTrue(reads.state.queued.isEmpty())
    }

    @Test
    fun jsonRoundTripConvertsInFlightSendingToUnknown() {
        val raw = ProfileOutboxJson.encode(listOf(
            ProfileQueuedItem("s-1", "prof_a", "sess-1", "Cześć", 123L, "sending", "ub-5", "str:r5"),
        ))
        val decoded = ProfileOutboxJson.decode(raw)
        assertEquals(1, decoded.size)
        assertEquals("unknown", decoded.first().status)
        assertTrue(ProfileOutboxJson.hasConversationChanged("ub-5", "str:r5", null))
        assertTrue(
            ProfileOutboxJson.hasConversationChanged(
                null,
                null,
                MobileViewWindow(
                    rows = emptyList(),
                    revision = "rev-1",
                    hasMore = false,
                    cursor = null,
                    upperBound = "ub-5",
                    execution = JSONObject(),
                ),
            ),
        )
    }

    @Test
    fun smartPagingSkipsToolOnlyPageAndLoadsOlderAssistantMessage() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val cursorsSeen = mutableListOf<String?>()

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_shop")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s-moda")
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
                cursorsSeen += cursor
                val arr = JSONArray()
                return if (cursor == null) {
                    // Simulate Shop - Moda: 15 consecutive tool rows on newest page
                    for (i in 1..15) {
                        arr.put(json("row_id" to "tool-$i", "role" to "tool", "name" to "terminal", "context" to "ok"))
                    }
                    json(
                        "schema_version" to 1, "available" to true, "session_id" to session,
                        "coverage" to "owner-passive-display-window-v1", "authoritative_display" to true, "atomic" to false,
                        "owner" to json("instance_id" to "inst-1", "profile_id" to "shop", "authority_epoch" to 7),
                        "pagination" to json("limit" to 15, "returned" to 15, "source_returned" to 15, "has_older" to true, "older_cursor" to "cur-2"),
                        "messages" to arr,
                        "window" to json("history_generation" to "rev-1", "upper_bound" to "ub-1", "projection_version" to "canonical-display-v1"),
                        "raw_state" to json("known" to true, "is_empty" to false),
                        "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
                        "stream" to json("replay_epoch" to null, "last_sequence" to null),
                    )
                } else {
                    arr.put(json("row_id" to "msg-older", "role" to "assistant", "text" to "Starsza inspiracja na Martynie"))
                    json(
                        "schema_version" to 1, "available" to true, "session_id" to session,
                        "coverage" to "owner-passive-display-window-v1", "authoritative_display" to true, "atomic" to false,
                        "owner" to json("instance_id" to "inst-1", "profile_id" to "shop", "authority_epoch" to 7),
                        "pagination" to json("limit" to 15, "returned" to 1, "source_returned" to 1, "has_older" to false, "older_cursor" to null),
                        "messages" to arr,
                        "window" to json("history_generation" to "rev-1", "upper_bound" to "ub-1", "projection_version" to "canonical-display-v1"),
                        "raw_state" to json("known" to true, "is_empty" to false),
                        "execution" to json("state" to "idle", "execution_generation" to 1, "inflight" to null),
                        "stream" to json("replay_epoch" to null, "last_sequence" to null),
                    )
                }
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_shop", "s-moda")))
        scope.advanceUntilIdle()

        assertEquals(listOf(null, "cur-2"), cursorsSeen)
        val texts = reads.state.chat?.window?.rows.orEmpty().mapNotNull { it.optString("text").takeIf { t -> t.isNotBlank() } }
        assertTrue(texts.contains("Starsza inspiracja na Martynie"))
        assertTrue(reads.state.chat?.liveReady == true)
    }

    @Test
    fun terminalRejectionDoesNotImmediatelyAutoFlushNextQueuedItemAcrossPaths() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val persistence = MemoryPersistence()
        var online = true
        val submitted = mutableListOf<String>()
        var syncReject = true

        val source = object : ProfileReadSource {
            override suspend fun supported(): Boolean = if (online) true else throw java.io.IOException("offline")
            override suspend fun writesSupported(): Boolean = online
            override suspend fun catalog(): JSONObject = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?): JSONObject = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject =
                pageJson(session, "ub-10", "r1" to "Hej")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                if (!online) throw java.io.IOException("offline")
                submitted += submissionId
                return if (syncReject) {
                    json("status" to "terminal", "outcome" to "rejected")
                } else {
                    json("status" to "unknown")
                }
            }
            override suspend fun receipt(ref: String, submissionId: String): JSONObject =
                json("status" to "terminal", "outcome" to "rejected")
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // Enqueue 2 items offline, then reconnect -> item 1 rejected synchronously, item 2 MUST stay queued
        online = false
        reads.updateDraft("Pierwsza")
        reads.sendCurrent("sub-rej-1")
        scope.advanceUntilIdle()
        reads.updateDraft("Druga")
        reads.sendCurrent("sub-rej-2")
        scope.advanceUntilIdle()
        assertEquals(2, reads.state.queued.size)

        online = true
        syncReject = true
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-rej-1"), submitted)
        assertFalse(reads.state.chat?.sendError.isNullOrBlank())
        assertFalse(reads.state.chat?.sendError?.contains("(rejected)") == true)
        assertEquals(listOf("sub-rej-1", "sub-rej-2"), reads.state.queued.map { it.submissionId })
        assertEquals("failed", persistence.stored.first().status)
        assertEquals("Pierwsza", persistence.stored.first().text)
        assertEquals(OutboxErrorCodes.TERMINAL_OUTCOME, persistence.stored.first().errorCode)
        assertEquals("rejected", persistence.stored.first().errorParam)
        assertEquals("queued", persistence.stored.last().status)
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-rej-1"), submitted)
        reads.deleteLocalQueued("sub-rej-1")
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-rej-2"), reads.state.queued.map { it.submissionId })

        // Same rule for checkPendingReceipt path: item 2 becomes unknown, item 3 queued -> checkPendingReceipt -> rejected
        online = false
        reads.updateDraft("Trzecia")
        reads.sendCurrent("sub-rej-3")
        scope.advanceUntilIdle()

        online = true
        syncReject = false
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-rej-1", "sub-rej-2"), submitted)
        assertEquals("unknown", reads.state.chat?.sendStatus)

        reads.updateDraft("Nowszy szkic")
        reads.checkPendingReceipt()
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-rej-1", "sub-rej-2"), submitted)
        assertFalse(reads.state.chat?.sendError.isNullOrBlank())
        assertFalse(reads.state.chat?.sendError?.contains("(rejected)") == true)
        assertEquals(listOf("sub-rej-2", "sub-rej-3"), reads.state.queued.map { it.submissionId })
        assertEquals("Nowszy szkic", reads.state.chat?.draft)
        assertEquals("failed", persistence.stored.first().status)
        assertEquals("Druga", persistence.stored.first().text)
        assertEquals("rejected", persistence.stored.first().errorParam)
        assertEquals("queued", persistence.stored.last().status)
        reads.deleteLocalQueued("sub-rej-2")
        scope.advanceUntilIdle()
        assertEquals(listOf("sub-rej-3"), reads.state.queued.map { it.submissionId })
    }

    @Test
    fun ind01WriteRefusalAnd409KeepQueuedItemAsFailedWithoutDeleting() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val persistence = MemoryPersistence()
        var online = true
        var writesAllowed = true
        var throw409 = false
        var latestRowId = "r1"

        val source = object : ProfileReadSource {
            override suspend fun supported() = if (online) true else throw java.io.IOException("offline")
            override suspend fun writesSupported() = writesAllowed
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) =
                pageJson(session, "ub-$latestRowId", latestRowId to "Wiadomość $latestRowId")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                if (throw409) {
                    throw HttpFailure(409, JSONObject().put("code", "BLOCKED_PROFILE_METHOD"))
                }
                return json("status" to "terminal", "outcome" to "completed")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // Enqueue offline, then reconnect with a newer message so auto-flush marks it conflict_changed
        online = false
        reads.updateDraft("Nie usuwaj mnie")
        reads.sendCurrent("sub-keep-1")
        scope.advanceUntilIdle()
        assertEquals("queued", reads.state.queued.single().status)

        online = true
        latestRowId = "r2"
        writesAllowed = true
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals("conflict_changed", reads.state.queued.single().status)

        // Force-send when PC disables writes -> MUST mark failed and keep item, never delete!
        writesAllowed = false
        reads.forceSendQueued("sub-keep-1")
        scope.advanceUntilIdle()
        assertEquals(1, reads.state.queued.size)
        assertEquals("failed", reads.state.queued.single().status)
        assertEquals("Nie usuwaj mnie", reads.state.queued.single().text)
        assertEquals("sub-keep-1", reads.state.queued.single().submissionId)

        // Retry when writesSupported() == true, but PC returns HTTP 409 BLOCKED_PROFILE_METHOD -> still failed, never deleted!
        writesAllowed = true
        throw409 = true
        reads.forceSendQueued("sub-keep-1")
        scope.advanceUntilIdle()
        assertEquals(1, reads.state.queued.size)
        assertEquals("failed", reads.state.queued.single().status)
        assertEquals("Nie usuwaj mnie", reads.state.queued.single().text)
    }

    @Test
    fun ind02And17FailedSaveAwaitKeepsDraftAndLateOfflineClearsSavedDraft() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var allowSave = false
        val persistence = object : ProfileOutboxPersistence {
            var stored: List<ProfileQueuedItem> = emptyList()
            override fun load(): List<ProfileQueuedItem> = stored
            override fun save(items: List<ProfileQueuedItem>) { stored = items }
            override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
                if (!allowSave) return false
                stored = items
                return true
            }
        }
        var online = true
        val source = object : ProfileReadSource {
            override suspend fun supported() = if (online) true else throw java.io.IOException("offline")
            override suspend fun writesSupported() = online
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) = pageJson(session, "ub-1", "r1" to "Hej")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String) =
                json("status" to "terminal", "outcome" to "completed")
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // Late-detected offline with failing saveAwait -> draft MUST stay intact and outbox MUST remain empty
        online = false
        reads.updateDraft("Ważny szkic")
        reads.sendCurrent("sub-fail-disk")
        scope.advanceUntilIdle()
        assertEquals("Ważny szkic", reads.state.chat?.draft)
        assertTrue(reads.state.queued.isEmpty())
        assertTrue(reads.state.chat?.sendError?.contains("dysku") == true)

        // Allow saveAwait -> late-detected offline succeeds, clears draft in UI and in cacheHelper (IND-17)
        allowSave = true
        reads.sendCurrent("sub-ok-disk")
        scope.advanceUntilIdle()
        assertEquals("", reads.state.chat?.draft)
        assertEquals(1, reads.state.queued.size)
        // Reopen conversation after closing -> stale draft must NOT reappear
        reads.closeChat()
        online = true
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()
        assertEquals("", reads.state.chat?.draft)
    }

    @Test
    fun ind03ForceSendQueuedBlocksConcurrentSecondConflictClick() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val persistence = MemoryPersistence()
        val submitted = mutableListOf<String>()
        var releaseFirst = false

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) = pageJson(session, "ub-2", "r2" to "Nowa")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                submitted += submissionId
                while (!releaseFirst) kotlinx.coroutines.delay(10L)
                return json("status" to "terminal", "outcome" to "completed")
            }
        }

        persistence.stored = listOf(
            ProfileQueuedItem("sub-c1", "prof_work", "s1", "Pierwszy konflikt", 1L, "conflict_changed", "ub-1", "string:r1"),
            ProfileQueuedItem("sub-c2", "prof_work", "s1", "Drugi konflikt", 2L, "conflict_changed", "ub-1", "string:r1"),
        )
        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        reads.forceSendQueued("sub-c1")
        // Second click while first is in flight MUST be ignored
        reads.forceSendQueued("sub-c2")
        releaseFirst = true
        scope.advanceUntilIdle()

        assertEquals(listOf("sub-c1"), submitted)
        assertEquals(listOf("sub-c2"), reads.state.queued.map { it.submissionId })
        assertEquals("conflict_changed", reads.state.queued.single().status)
    }

    @Test
    fun ind04LockUnlockResumesPollingWithoutResubmit() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var submitCount = 0
        var receiptTerminal = false

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) =
                pageJson(session, if (receiptTerminal) "ub-2" else "ub-1", if (receiptTerminal) "r2" to "Gotowe" else "r1" to "Start")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                submitCount++
                return json("status" to "running")
            }
            override suspend fun receipt(ref: String, submissionId: String): JSONObject =
                if (receiptTerminal) json("status" to "terminal", "outcome" to "completed") else json("status" to "running")
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        reads.updateDraft("Długie zadanie")
        reads.sendCurrent("sub-poll-1")
        testScheduler.advanceTimeBy(15L)
        assertEquals("sub-poll-1", reads.state.chat?.pendingSubmissionId)

        // Lock normal profile (cancels pollJob, keeps pendingSubmissionId), then unlock and reopen
        reads.lockSessionPreserveNormal(emptySet())
        assertEquals("sub-poll-1", reads.state.chat?.pendingSubmissionId)
        receiptTerminal = true
        reads.refresh(reopen = true)
        scope.advanceUntilIdle()

        assertEquals(1, submitCount)
        assertEquals(null, reads.state.chat?.pendingSubmissionId)
        assertEquals("idle", reads.state.chat?.executionState)
    }

    @Test
    fun ind05InventoryReadReopenDoesNotOverwriteNewerDraft() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var delayInventory = false

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?): JSONObject {
                if (delayInventory) kotlinx.coroutines.delay(50L)
                return inventoryJson("s1")
            }
            override suspend fun history(ref: String, session: String, cursor: String?) = pageJson(session, "ub-1", "r1" to "Hej")
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        delayInventory = true
        reads.refresh(reopen = true)
        testScheduler.advanceTimeBy(10L)
        reads.updateDraft("Nowy tekst podczas refresh")
        scope.advanceUntilIdle()

        assertEquals("Nowy tekst podczas refresh", reads.state.chat?.draft)
    }

    @Test
    fun ind06SteerPreservesNewerDraftOnAcceptedAndFallback() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var steerStatus = "queued"
        val submitted = mutableListOf<String>()

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) = pageJson(session, "ub-1", "r1" to "Hej")
            override suspend fun requests(ref: String, sessionId: String) =
                json("requests" to JSONArray(), "execution_state" to "running", "execution_generation" to 1)
            override suspend fun steerSession(ref: String, sessionId: String, text: String, executionGeneration: Long?): JSONObject {
                kotlinx.coroutines.delay(50L)
                return json("status" to steerStatus, "delivered" to (steerStatus == "queued"))
            }
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                submitted += text
                return json("status" to "terminal", "outcome" to "completed")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // Branch 1: accepted steer while user edits draft to "Nowszy szkic"
        reads.updateDraft("Korekta 1")
        reads.steerCurrent()
        testScheduler.advanceTimeBy(10L)
        reads.updateDraft("Nowszy szkic")
        scope.advanceUntilIdle()
        assertEquals("Nowszy szkic", reads.state.chat?.draft)

        // Branch 2: turn already finished (fallback) while user edits draft to "Jeszcze nowszy"
        steerStatus = "idle"
        reads.updateDraft("Korekta 2")
        reads.steerCurrent()
        testScheduler.advanceTimeBy(10L)
        reads.updateDraft("Jeszcze nowszy")
        scope.advanceUntilIdle()
        assertEquals(listOf("Korekta 2"), submitted)
        assertEquals("Jeszcze nowszy", reads.state.chat?.draft)
    }

    @Test
    fun ind07And08VoiceAutoSendPreservesTranscriptWhenBusyAndSignalsLiveVoiceOn422() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var failSubmit422 = false
        var blockSubmit = false
        val liveErrors = mutableListOf<String>()

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) = pageJson(session, "ub-1", "r1" to "Hej")
            override suspend fun voiceProviders() = json("stt_provider" to "local", "tts_provider" to "local", "local_available" to true)
            override suspend fun voiceUpload(ref: String, sessionId: String, voiceId: String, wav: ByteArray, expectedProvider: String?) =
                json("status" to "ready", "text" to "Rozpoznany głos", "provider" to "local")
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                if (blockSubmit) kotlinx.coroutines.delay(200L)
                if (failSubmit422) throw HttpFailure(422, JSONObject().put("code", "INVALID"))
                return json("status" to "terminal", "outcome" to "completed")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.onAssistantTurnFailed = { liveErrors += it }
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // IND-07: parallel text send keeps chat.sending == true -> STT autoSend MUST keep transcript in voiceDraft
        blockSubmit = true
        reads.updateDraft("Tekst równoległy")
        reads.sendCurrent("sub-text-1")
        reads.transcribeProfileAudio(ByteArray(64), autoSend = true)
        testScheduler.advanceTimeBy(10L)
        assertEquals("ready", reads.state.chat?.voiceDraft?.status)
        assertEquals("Rozpoznany głos", reads.state.chat?.voiceDraft?.text)
        blockSubmit = false
        scope.advanceUntilIdle()

        // IND-08: Live Voice STT + HTTP 422 rejection MUST notify onAssistantTurnFailed
        failSubmit422 = true
        reads.transcribeProfileAudio(ByteArray(64), autoSend = true, isLiveVoice = true)
        scope.advanceUntilIdle()
        assertTrue(liveErrors.any { it.contains("422") })
    }

    @Test
    fun ind10HiddenRecordChangingUpperBoundDoesNotTriggerFalseConflict() {
        val row = JSONObject().put("row_id", "r1").put("role", "assistant").put("text", "Odpowiedź")
        val baseWin = MobileViewWindow(
            rows = listOf(row),
            revision = "rev-1",
            hasMore = false,
            cursor = null,
            upperBound = "head-aaa",
            execution = JSONObject(),
            visibleHead = "vis-111",
        )
        val baseKey = ProfileOutboxJson.lastMessageKey(baseWin)
        assertEquals("vhead:vis-111", baseKey)

        // Hidden system record shifted raw upperBound to head-bbb, but visibleHead stayed vis-111 -> NO conflict!
        val afterHidden = baseWin.copy(upperBound = "head-bbb", revision = "rev-2", visibleHead = "vis-111")
        assertFalse(ProfileOutboxJson.hasConversationChanged("head-aaa", baseKey, afterHidden))

        // New visible user/assistant message changed visibleHead -> conflict!
        val afterVisible = baseWin.copy(upperBound = "head-ccc", visibleHead = "vis-222")
        assertTrue(ProfileOutboxJson.hasConversationChanged("head-aaa", baseKey, afterVisible))

        // Unknown visible baseline fails closed
        val unknownWin = baseWin.copy(rows = listOf(JSONObject().put("row_id", "t1").put("role", "tool").put("name", "bash").put("context", "ok")), hasMore = true, visibleHead = null)
        assertTrue(ProfileOutboxJson.hasConversationChanged("head-aaa", baseKey, unknownWin))
    }

    @Test
    fun ind19Tts409VoiceProviderMismatchRefreshesProviders() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        var providerFetches = 0

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?) = pageJson(session, "ub-1", "r1" to "Hej")
            override suspend fun voiceProviders(): JSONObject {
                providerFetches++
                return json("stt_provider" to "local", "tts_provider" to if (providerFetches == 1) "local" else "elevenlabs", "local_available" to true)
            }
            override suspend fun speechRequest(ref: String, sessionId: String, requestId: String, messageId: Any, expectedProvider: String?): JSONObject {
                throw HttpFailure(409, JSONObject().put("code", "VOICE_PROVIDER_MISMATCH"))
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        reads.speakProfileMessage("r1")
        scope.advanceUntilIdle()
        assertEquals("elevenlabs", reads.state.voiceProviders.ttsProvider)
        assertTrue(reads.state.chat?.speech?.error?.contains("zsynchronizowano") == true)
    }

    @Test
    fun r14_04_05_06_07_08_13_21_wave1StateMachineRegressions() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val persistence = MemoryPersistence()
        var ownerEpoch = 7L
        var submitDelayMs = 0L
        var submitCode = 200
        var submitDetailCode: String? = null
        var submitOutcome = "completed"
        val voiceCompleted = mutableListOf<Any>()
        val voiceFailed = mutableListOf<String>()

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = catalogJson("prof_work")
            override suspend fun inventory(ref: String, cursor: String?) = inventoryJson("s1")
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
                val p = pageJson(session, "ub-$ownerEpoch", "r1" to "Hej")
                p.getJSONObject("owner").put("authority_epoch", ownerEpoch)
                p.getJSONObject("window").put("visible_head", "vis-$ownerEpoch")
                return p
            }
            override suspend fun submit(
                ref: String,
                session: String,
                submissionId: String,
                text: String,
            ): JSONObject {
                if (submitDelayMs > 0L) kotlinx.coroutines.delay(submitDelayMs)
                if (submitCode != 200) {
                    throw HttpFailure(submitCode, JSONObject().put("code", submitDetailCode ?: "ERR"))
                }
                return json("status" to "terminal", "outcome" to submitOutcome)
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.onAssistantTurnCompleted = { voiceCompleted += it }
        reads.onAssistantTurnFailed = { voiceFailed += it }
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_work", "s1")))
        scope.advanceUntilIdle()

        // R14-04: refresh(reopen=true) during in-flight POST keeps same opening and clears sending=false
        submitDelayMs = 50L
        reads.updateDraft("W trakcie refresh")
        reads.sendCurrent("sub-r14-04")
        testScheduler.advanceTimeBy(10L)
        assertTrue(reads.state.chat?.sending == true)
        reads.refresh(reopen = true)
        scope.advanceUntilIdle()
        assertFalse(reads.state.chat?.sending == true)
        assertTrue(reads.state.queued.isEmpty())
        submitDelayMs = 0L

        // R14-08: Hermes owner authority_epoch change recovers cleanly instead of permanently blocking
        ownerEpoch = 8L
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals(8L, reads.state.chat?.owner?.authorityEpoch)
        assertFalse(reads.state.chat?.unavailable == true)

        // R14-06: HTTP 503 LOCAL_PROFILES_TRANSPORT_UNAVAILABLE reverts to queued (not unknown)
        submitCode = 503
        submitDetailCode = "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE"
        reads.updateDraft("Transport down przed RPC")
        reads.sendCurrent("sub-r14-06")
        scope.advanceUntilIdle()
        assertEquals("queued", reads.state.queued.single().status)
        assertEquals(null, reads.state.chat?.pendingSubmissionId)

        // R14-05: HTTP 409 HISTORY_CHANGED_CONFLICT marks conflict_changed
        submitCode = 409
        submitDetailCode = "HISTORY_CHANGED_CONFLICT"
        reads.retryChat()
        scope.advanceUntilIdle()
        assertEquals("conflict_changed", reads.state.queued.single().status)
        reads.deleteLocalQueued("sub-r14-06")
        scope.advanceUntilIdle()

        // R14-21 & R14-13: interrupted terminal outcome surfaces explicit error & never triggers Live Voice for non-voice turn
        submitCode = 200
        submitOutcome = "interrupted"
        reads.updateDraft("Przerwane zadanie")
        reads.sendCurrent("sub-r14-21")
        scope.advanceUntilIdle()
        assertTrue(reads.state.chat?.sendError?.contains("przerwane") == true)
        assertTrue(voiceCompleted.isEmpty())
        assertTrue(voiceFailed.isEmpty())
    }
}
