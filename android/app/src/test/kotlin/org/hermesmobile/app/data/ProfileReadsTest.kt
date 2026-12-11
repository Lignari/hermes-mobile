package org.hermesmobile.app.data

import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import kotlin.coroutines.Continuation
import kotlin.coroutines.resume
import kotlin.coroutines.suspendCoroutine

class ProfileReadsTest {
    private val same = " literal%2f/+ ż "
    private val ownerA = MobileViewOwner("pc", "A-native", 7)
    private val ownerB = MobileViewOwner("pc", "B-native", 8)

    private fun json(vararg fields: Pair<String, Any?>) = JSONObject().also { obj ->
        fields.forEach { (k, v) -> obj.put(k, v ?: JSONObject.NULL) }
    }

    private fun page(id: String, owner: MobileViewOwner, text: String, cursor: String? = null) = json(
        "schema_version" to 1, "available" to true, "session_id" to id,
        "coverage" to "owner-passive-display-window-v1", "authoritative_display" to true, "atomic" to false,
        "owner" to json("instance_id" to owner.instanceId, "profile_id" to owner.profileId, "authority_epoch" to owner.authorityEpoch),
        "pagination" to json("limit" to 15, "returned" to 1, "source_returned" to 1, "has_older" to (cursor != null), "older_cursor" to cursor),
        "messages" to JSONArray().put(json("row_id" to text, "role" to "assistant", "text" to text)),
        "window" to json("history_generation" to "revision", "upper_bound" to "upper", "projection_version" to "canonical-display-v1"),
        "raw_state" to json("known" to true, "is_empty" to false),
        "execution" to json("state" to "unknown", "execution_generation" to null, "inflight" to null),
        "stream" to json("replay_epoch" to null, "last_sequence" to null),
    )

    private inner class Fixture(scope: CoroutineScope) : ProfileReadSource {
        var authority: ProfileReadAuthority? = ProfileReadAuthority("paired-fixture", 1)
        var grant: Any = true
        var profiles = listOf("r-A" to "A", "r-B" to "B")
        val failures = mutableSetOf<String>()
        val requests = mutableListOf<Triple<String, String, String?>>()
        var boundedWithoutCursor = false
        var writes = false
        val submits = mutableListOf<Triple<String, String, String>>()
        val receiptChecks = mutableListOf<Pair<String, String>>()
        var submitHandler: suspend (String, String, String, String) -> JSONObject = { ref, session, subId, _ ->
            json("submission_id" to subId, "session_id" to session, "profile_ref" to ref,
                "status" to "queued", "admission_id" to "adm-$subId", "outcome" to null)
        }
        var receiptHandler: suspend (String, String) -> JSONObject = { ref, subId ->
            json("submission_id" to subId, "profile_ref" to ref, "status" to "terminal", "outcome" to "completed")
        }
        var history: suspend (String, String, String?) -> JSONObject = { ref, id, cursor ->
            page(id, if (ref == "r-A") ownerA else ownerB, if (cursor == null) "$ref latest" else "$ref older", "older-token".takeIf { cursor == null })
        }
        val reads = LocalProfileReads(scope, { authority }, this, pollIntervalMs = 1L)
        override suspend fun supported() = grant == true
        override suspend fun writesSupported() = writes
        override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
            submits += Triple(ref, session, "$submissionId:$text")
            return submitHandler(ref, session, submissionId, text)
        }
        override suspend fun receipt(ref: String, submissionId: String): JSONObject {
            receiptChecks += ref to submissionId
            return receiptHandler(ref, submissionId)
        }
        override suspend fun catalog() = json("profiles" to JSONArray(profiles.map { (ref, label) -> json("profile_ref" to ref, "label" to label) }))
        override suspend fun inventory(ref: String, cursor: String?): JSONObject {
            requests += Triple(ref, "inventory", cursor)
            if (ref in failures) throw HttpFailure(503)
            if (boundedWithoutCursor) return JSONObject("""{"sessions":[{"session_id":"literal","title":"Stored","state":"unknown"}],"coverage":"owner-bounded-local-profile-inventory","has_more":true,"complete":false,"next_cursor":null,"pagination_available":false,"atomic":false,"presentation_available":false,"order_available":false,"order":null}""")
            val next = "next/B +%2f".takeIf { ref == "r-B" && cursor == null }
            return json("sessions" to JSONArray().put(json("session_id" to if (cursor == null) same else "second", "title" to "Identical")),
                "coverage" to "native", "has_more" to (next != null), "complete" to (next == null), "next_cursor" to next)
        }
        override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
            requests += Triple(ref, session, cursor)
            return history.invoke(ref, session, cursor)
        }
        var controlsGetHandler: (suspend (String, String, Boolean) -> JSONObject)? = null
        override suspend fun sessionControls(ref: String, sessionId: String, forceRefresh: Boolean): JSONObject =
            controlsGetHandler?.invoke(ref, sessionId, forceRefresh)
                ?: super.sessionControls(ref, sessionId, forceRefresh)
        var controlsUpdateHandler: (suspend (String, String, String?, String?, String?, String?) -> JSONObject)? = null
        var controlsUpdateFullHandler: (suspend (String, String, String?, String?, String?, String?, String?, String?, String?) -> JSONObject)? = null
        override suspend fun updateSessionControls(
            ref: String,
            sessionId: String,
            model: String?,
            provider: String?,
            reasoningEffort: String?,
            confirm: String?,
            visibilityAction: String?,
            visibilityProvider: String?,
            visibilityModel: String?,
        ): JSONObject = controlsUpdateFullHandler?.invoke(
            ref, sessionId, model, provider, reasoningEffort, confirm, visibilityAction, visibilityProvider, visibilityModel,
        ) ?: controlsUpdateHandler?.invoke(ref, sessionId, model, provider, reasoningEffort, confirm)
            ?: super.updateSessionControls(
                ref, sessionId, model, provider, reasoningEffort, confirm, visibilityAction, visibilityProvider, visibilityModel,
            )
        fun start() { reads.enable(); reads.refresh() }
        suspend fun inventoryIdle() = withTimeout(2_000) { while (reads.state.loading) yield() }
        fun key(ref: String) = reads.state.rows.single { it.key.profileRef == ref }.key
        fun texts() = reads.state.chat?.window?.rows?.map { it.getString("text") }
    }

    @Test fun mergesLiteralDuplicateIdsWithPartialProfileAndAddsThirdOnRefresh() = runBlocking {
        val f = Fixture(this)
        f.start(); f.inventoryIdle()
        assertEquals(listOf("A", "B"), f.reads.state.catalog.map { it.label })
        assertEquals(listOf(same, same), f.reads.state.rows.map { it.key.sessionId })
        assertNotEquals(f.key("r-A"), f.key("r-B"))
        assertTrue(f.requests.all { it.second == "inventory" })
        f.reads.more("r-B"); f.inventoryIdle()
        assertTrue(f.requests.contains(Triple("r-B", "inventory", "next/B +%2f")))
        assertFalse(f.requests.any { it.first == "r-A" && it.third != null })
        f.failures += "r-B"
        f.profiles += "r-C" to "Nowy C"
        f.reads.refresh(); f.inventoryIdle()
        assertEquals(setOf("r-B"), f.reads.state.failedProfiles)
        assertEquals(setOf("r-A", "r-C"), f.reads.state.rows.map { it.key.profileRef }.toSet())
        assertTrue(f.reads.state.partial)
        f.reads.open(f.key("r-C")); yield()
        assertEquals(listOf("r-C latest"), f.texts())
    }

    @Test fun boundedOpaqueInventoryWithoutCursorKeepsItsRowsAndShowsPartialCoverage() = runBlocking {
        val f = Fixture(this)
        f.boundedWithoutCursor = true
        f.start(); f.inventoryIdle()
        assertEquals(2, f.reads.state.rows.size)
        assertTrue(f.reads.state.failedProfiles.isEmpty())
        assertTrue(f.reads.state.partial)
        f.reads.more("r-B"); yield()
        assertEquals(2, f.requests.size)
    }

    @Test fun lateFirstAIsRejectedAfterAtoBtoAEvenWhenCoroutineDoesNotCooperate() = runBlocking {
        val f = Fixture(this)
        var late: Continuation<JSONObject>? = null
        var first = true
        f.history = { ref, id, _ ->
            if (ref == "r-A" && first) { first = false; suspendCoroutine { late = it } }
            else page(id, if (ref == "r-A") ownerA else ownerB, "$ref fresh")
        }
        f.start(); f.inventoryIdle()
        val a = f.key("r-A"); val b = f.key("r-B")
        f.reads.open(a); yield(); assertNotNull(late)
        f.reads.open(b); yield(); assertEquals(listOf("r-B fresh"), f.texts())
        f.reads.open(a); yield(); assertEquals(listOf("r-A fresh"), f.texts())
        late!!.resume(page(same, ownerA, "must not publish")); yield()
        assertEquals(listOf("r-A fresh"), f.texts())
    }

    @Test fun postReadGrantLossDiscardsHistoryAndNeverReopensTheLegacyAddress() = runBlocking {
        val f = Fixture(this)
        var late: Continuation<JSONObject>? = null
        f.history = { _, _, _ -> suspendCoroutine { late = it } }
        f.start(); f.inventoryIdle()
        val a = f.key("r-A")
        f.reads.open(a); yield(); assertNotNull(late)
        f.grant = false
        late!!.resume(page(same, ownerA, "no longer authorized")); yield()
        assertTrue(f.reads.state.enabled)
        assertTrue(f.reads.state.returnToLegacy)
        assertNull(f.reads.state.chat)
        assertTrue(f.reads.state.rows.isEmpty())
        f.reads.open(a); yield()
        assertEquals(1, f.requests.count { it.second == same })
    }

    @Test fun sameLiteralIdFromAnotherOwnerCannotPrependToThisWindow() = runBlocking {
        val f = Fixture(this)
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A")); yield()
        assertEquals(listOf("r-A latest"), f.texts())
        f.history = { _, id, _ -> page(id, ownerB, "other owner") }
        f.reads.older(); yield()
        assertNull(f.texts())
        assertTrue(f.reads.state.chat!!.unavailable)
        f.reads.retryChat(); yield()
        assertNull(f.texts())
        assertTrue(f.reads.state.chat!!.unavailable)
    }

    @Test fun oldPcBindingCannotPublishOrReuseAKeyAfterReentry() = runBlocking {
        val f = Fixture(this)
        var late: Continuation<JSONObject>? = null
        f.history = { _, _, _ -> suspendCoroutine { late = it } }
        f.start(); f.inventoryIdle()
        val old = f.key("r-A")
        f.reads.open(old); yield()
        f.authority = ProfileReadAuthority("other-paired-pc", 2)
        f.reads.reset(); f.start(); f.inventoryIdle()
        f.reads.open(old); yield()
        late!!.resume(page(same, ownerA, "other PC")); yield()
        assertNotEquals(old, f.key("r-A"))
        assertNull(f.reads.state.chat)
    }

    @Test fun writesEnabledSubmitsPollsReceiptAndRefreshesHistory() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        var replied = false
        f.history = { ref, id, cursor ->
            page(id, ownerA, if (replied) "$ref after reply" else "$ref latest", "older-token".takeIf { cursor == null })
        }
        f.receiptHandler = { ref, subId ->
            replied = true
            json("submission_id" to subId, "profile_ref" to ref, "status" to "terminal", "outcome" to "completed")
        }
        f.start(); f.inventoryIdle()
        assertTrue(f.reads.state.writesEnabled)
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.window == null) yield() }
        f.reads.updateDraft("hej coder")
        assertEquals("hej coder", f.reads.state.chat!!.draft)
        f.reads.sendCurrent("sub-fixed-1")
        withTimeout(2_000) {
            while (f.reads.state.chat!!.pendingSubmissionId != null || f.reads.state.chat!!.sending || f.texts() != listOf("r-A after reply")) {
                delay(2)
            }
        }
        assertEquals(listOf(Triple("r-A", same, "sub-fixed-1:hej coder")), f.submits)
        assertTrue(f.receiptChecks.contains("r-A" to "sub-fixed-1"))
        assertEquals("", f.reads.state.chat!!.draft)
        assertNull(f.reads.state.chat!!.pendingSubmissionId)
        assertNull(f.reads.state.chat!!.sendError)
    }

    @Test fun unknownSubmitPreservesPendingIdBlocksDuplicateAndRecoversViaReceipt() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        f.submitHandler = { _, _, _, _ -> throw java.io.IOException("timeout") }
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.window == null) yield() }
        f.reads.updateDraft("nie duplikuj")
        f.reads.sendCurrent("sub-unk-1")
        withTimeout(2_000) { while (f.reads.state.chat!!.sending) delay(2) }
        assertEquals("sub-unk-1", f.reads.state.chat!!.pendingSubmissionId)
        assertEquals("unknown", f.reads.state.chat!!.sendStatus)
        assertEquals("nie duplikuj", f.reads.state.chat!!.draft)
        // Duplicate sendCurrent is blocked while pendingSubmissionId is active.
        f.reads.sendCurrent("sub-unk-2")
        delay(10)
        assertEquals(1, f.submits.size)
        // Explicit receipt check resolves terminal without re-submitting.
        f.reads.checkPendingReceipt()
        withTimeout(2_000) { while (f.reads.state.chat!!.pendingSubmissionId != null || f.reads.state.chat!!.sending) delay(2) }
        assertEquals(1, f.submits.size)
        assertEquals(listOf("r-A" to "sub-unk-1"), f.receiptChecks)
        assertEquals("", f.reads.state.chat!!.draft)
        assertNull(f.reads.state.chat!!.sendError)
    }

    @Test fun updateSessionControlsParsesWireEffortAndClampedNotice() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        f.controlsUpdateHandler = { _, _, _, _, eff, _ ->
            if (eff == "ultra") {
                json(
                    "model" to "gpt-6.2-sol",
                    "provider" to "openai-codex",
                    "reasoning_effort" to "ultra",
                    "reasoning_effort_wire" to "xhigh",
                )
            } else {
                json(
                    "model" to "gpt-6.2-sol",
                    "provider" to "openai-codex",
                    "reasoning_effort" to "xhigh",
                    "reasoning_effort_wire" to "xhigh",
                    "effort_clamped" to true,
                    "requested_reasoning_effort" to "max",
                    "applied_reasoning_effort" to "xhigh",
                )
            }
        }
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.window == null) yield() }

        f.reads.updateSessionControls(reasoningEffort = "ultra")
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.saving != false) delay(2) }
        assertEquals("ultra", f.reads.state.chat!!.controls!!.reasoningEffort)
        assertEquals("xhigh", f.reads.state.chat!!.controls!!.reasoningEffortWire)
        assertTrue(f.reads.state.chat!!.controls!!.notice.orEmpty().contains("xhigh"))

        f.reads.updateSessionControls(reasoningEffort = "max")
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.saving != false || f.reads.state.chat?.controls?.reasoningEffort != "xhigh") delay(2) }
        assertEquals("xhigh", f.reads.state.chat!!.controls!!.reasoningEffort)
        assertTrue(f.reads.state.chat!!.controls!!.notice.orEmpty().contains("max"))
        assertTrue(f.reads.state.chat!!.controls!!.notice.orEmpty().contains("xhigh"))
    }

    @Test fun refreshSessionControlsParsesDesktopVisibleModelsAndForwardsForceRefresh() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        val forceFlags = mutableListOf<Boolean>()
        f.controlsGetHandler = { _, _, force ->
            forceFlags += force
            json(
                "model" to "gpt-6.2-astra",
                "provider" to "openai-codex",
                "reasoning_effort" to "",
                "desktop_visible_customized" to true,
                "visible_models" to JSONArray()
                    .put("openai-codex::gpt-6.2-astra")
                    .put("anthropic::claude-fable-5-2"),
                "hidden_providers" to JSONArray().put("nous").put("xai"),
                "providers" to JSONArray()
                    .put(json("slug" to "openai-codex", "name" to "OpenAI Codex", "is_current" to true, "models" to JSONArray().put("gpt-6.2-astra").put("gpt-6.2-sol")))
                    .put(json("slug" to "ollama-local", "name" to "Ollama", "is_current" to false, "models" to JSONArray().put("qwen3:4b"))),
            )
        }
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.window == null) yield() }

        f.reads.refreshSessionControls(forceRefresh = true)
        withTimeout(2_000) {
            while (f.reads.state.chat?.controls?.loading != false || f.reads.state.chat?.controls?.visibleModels?.isEmpty() != false) delay(2)
        }
        val ctrl = f.reads.state.chat!!.controls!!
        assertTrue(ctrl.desktopVisibleCustomized)
        assertEquals(listOf("openai-codex::gpt-6.2-astra", "anthropic::claude-fable-5-2"), ctrl.visibleModels)
        assertEquals(listOf("nous", "xai"), ctrl.hiddenProviders)
        assertTrue(forceFlags.contains(true))
    }

    @Test fun updateModelVisibilityOptimisticSyncRollbackAndAtomicAddAndUse() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        f.controlsGetHandler = { _, _, _ ->
            json(
                "model" to "gpt-6.2-astra",
                "provider" to "openai-codex",
                "desktop_visible_customized" to true,
                "visible_models_sync" to true,
                "visible_models" to JSONArray()
                    .put("openai-codex::gpt-6.2-astra")
                    .put("anthropic::claude-fable-5-2"),
            )
        }
        val calls = mutableListOf<Triple<String?, String?, String?>>()
        var failNext = false
        f.controlsUpdateFullHandler = { _, _, m, p, _, _, visAct, visProv, visMod ->
            calls += Triple(visAct, visProv, visMod)
            if (failNext) {
                failNext = false
                throw HttpFailure(503)
            }
            val nextVis = JSONArray().put("openai-codex::gpt-6.2-astra")
            if (visAct == "add" && !visProv.isNullOrBlank() && !visMod.isNullOrBlank()) {
                nextVis.put("$visProv::$visMod")
            }
            json(
                "model" to (m ?: "gpt-6.2-astra"),
                "provider" to (p ?: "openai-codex"),
                "desktop_visible_customized" to true,
                "visible_models_sync" to true,
                "visible_models" to nextVis,
            )
        }
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.visibleModelsSync != true) delay(2) }

        // 1. Optimistic remove syncs to PC
        f.reads.updateModelVisibility("anthropic", "claude-fable-5-2", visible = false)
        assertEquals(listOf("openai-codex::gpt-6.2-astra"), f.reads.state.chat!!.controls!!.visibleModels)
        withTimeout(2_000) { while (calls.size < 1) delay(2) }
        assertEquals(Triple("remove", "anthropic", "claude-fable-5-2"), calls[0])

        // 2. Failure rolls back optimistic change and surfaces error
        failNext = true
        f.reads.updateModelVisibility("ollama-local", "qwen3:4b", visible = true)
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.error == null) delay(2) }
        assertEquals(listOf("openai-codex::gpt-6.2-astra"), f.reads.state.chat!!.controls!!.visibleModels)

        // 3. Atomic addToVisibleList forwards visibility_action=add with model switch
        f.reads.updateSessionControls(model = "qwen3:4b", provider = "ollama-local", addToVisibleList = true)
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.saving != false || f.reads.state.chat?.controls?.model != "qwen3:4b") delay(2) }
        assertEquals(Triple("add", "ollama-local", "qwen3:4b"), calls.last())
        assertTrue("ollama-local::qwen3:4b" in f.reads.state.chat!!.controls!!.visibleModels)
    }

    @Test fun updateModelVisibilityBurstRollbackRestoresBaseAndCloseChatCancels() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        f.controlsGetHandler = { _, _, _ ->
            json(
                "model" to "gpt-6.2-astra",
                "provider" to "openai-codex",
                "desktop_visible_customized" to false,
                "visible_models_sync" to true,
                "visible_models" to JSONArray(),
            )
        }
        f.controlsUpdateFullHandler = { _, _, _, _, _, _, _, _, _ ->
            delay(20)
            throw HttpFailure(503)
        }
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.visibleModelsSync != true) delay(2) }

        // Two failing ops in a burst must roll back BOTH visibleModels AND desktopVisibleCustomized
        f.reads.updateModelVisibility("openai-codex", "gpt-6.2-astra", visible = true)
        f.reads.updateModelVisibility("anthropic", "claude-fable-5-2", visible = true)
        withTimeout(2_000) {
            while (f.reads.state.chat?.controls?.visibleModels?.isNotEmpty() == true) delay(5)
        }
        val ctrl = f.reads.state.chat!!.controls!!
        assertEquals(emptyList<String>(), ctrl.visibleModels)
        assertEquals(false, ctrl.desktopVisibleCustomized)
        assertTrue(ctrl.error != null)

        // Closing chat cancels pending visibility op cleanly
        f.reads.updateModelVisibility("openai-codex", "gpt-6.2-astra", visible = true)
        f.reads.closeChat()
        assertEquals(null, f.reads.state.chat)
    }

    @Test fun deleteLocalQueuedFailedSavePreservesFifoOrderAndSyncTerminalRespectsHistoryChange() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        var failSaves = false
        var storedItems: List<ProfileQueuedItem> = listOf(
            ProfileQueuedItem("sub-1", "r-A", same, "first", createdAtMs = 1L),
            ProfileQueuedItem("sub-2", "r-A", same, "second", createdAtMs = 2L),
        )
        val persist = object : ProfileOutboxPersistence {
            override fun load(): List<ProfileQueuedItem> = storedItems
            override fun save(items: List<ProfileQueuedItem>) { if (!failSaves) storedItems = items }
            override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
                if (failSaves) return false
                storedItems = items
                return true
            }
        }
        val reads = LocalProfileReads(this, { f.authority }, f, outboxPersistence = persist, pollIntervalMs = 1L)
        reads.enable(); reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        val key = reads.state.rows.single { it.key.profileRef == "r-A" }.key
        reads.open(key)
        withTimeout(2_000) { while (reads.state.chat?.window == null) yield() }

        // Delete 2nd item when saveAwait fails -> must restore at index 1 (FIFO preserved, NOT index 0)
        failSaves = true
        reads.deleteLocalQueued("sub-2")
        withTimeout(2_000) { while (reads.state.chat?.sendError == null) delay(2) }
        assertEquals(listOf("sub-1", "sub-2"), reads.state.queued.map { it.submissionId })

        // Synchronous terminal response with unchanged history must NOT trigger auto-TTS callback
        failSaves = false
        var ttsTriggered = 0
        reads.onAssistantTurnCompleted = { ttsTriggered++ }
        f.submitHandler = { ref, session, subId, _ ->
            json("submission_id" to subId, "session_id" to session, "profile_ref" to ref,
                "status" to "terminal", "outcome" to "completed")
        }
        reads.updateDraft("sync term")
        reads.sendCurrent("sub-sync-term")
        withTimeout(2_000) { while (reads.state.chat?.sending != false || reads.state.chat?.pendingSubmissionId != null) delay(2) }
        assertEquals(0, ttsTriggered)
    }

    @Test fun visibilityMixedBurstPreservesCommittedOp1AndResetIsSafeOnImmediateFailure() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        var getCalls = 0
        f.controlsGetHandler = { _, _, _ ->
            getCalls++
            if (getCalls == 2) {
                // Stale GET started during visibility op finishes later with old list
                delay(60)
            }
            json(
                "model" to "gpt-6.2-astra",
                "provider" to "openai-codex",
                "desktop_visible_customized" to false,
                "visible_models_sync" to true,
                "visible_models" to JSONArray(),
            )
        }
        var opNum = 0
        f.controlsUpdateFullHandler = { _, _, m, p, _, _, visAct, visProv, visMod ->
            opNum++
            when (opNum) {
                1 -> {
                    delay(15)
                    json(
                        "model" to "gpt-6.2-astra",
                        "provider" to "openai-codex",
                        "desktop_visible_customized" to true,
                        "visible_models_sync" to true,
                        "visible_models" to JSONArray().put("$visProv::$visMod"),
                    )
                }
                2 -> {
                    delay(15)
                    throw HttpFailure(503)
                }
                else -> {
                    json(
                        "model" to (m ?: "qwen3:4b"),
                        "provider" to (p ?: "ollama-local"),
                        "desktop_visible_customized" to true,
                        "visible_models_sync" to true,
                        "visible_models" to JSONArray().put("openai-codex::gpt-6.2-astra"),
                        "visibility_sync_error" to true,
                    )
                }
            }
        }
        f.start(); f.inventoryIdle()
        f.reads.open(f.key("r-A"))
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.visibleModelsSync != true) delay(2) }

        // Mixed burst: Op1 succeeds (adds openai-codex::gpt-6.2-astra), Op2 fails -> must roll back to Op1, NOT empty!
        f.reads.updateModelVisibility("openai-codex", "gpt-6.2-astra", visible = true)
        f.reads.refreshSessionControls() // stale GET started mid-burst
        f.reads.updateModelVisibility("anthropic", "claude-fable-5-2", visible = true)
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.error == null) delay(5) }
        delay(80) // wait for stale GET to complete; controlsEpoch must prevent it from overwriting Op1
        val afterBurst = f.reads.state.chat!!.controls!!
        assertEquals(listOf("openai-codex::gpt-6.2-astra"), afterBurst.visibleModels)
        assertEquals(true, afterBurst.desktopVisibleCustomized)

        // Partial success on combined updateSessionControls(addToVisibleList=true): keeps model & shows notice
        f.reads.updateSessionControls(model = "qwen3:4b", provider = "ollama-local", addToVisibleList = true)
        withTimeout(2_000) { while (f.reads.state.chat?.controls?.saving != false || f.reads.state.chat?.controls?.model != "qwen3:4b") delay(5) }
        val afterPartial = f.reads.state.chat!!.controls!!
        assertEquals("qwen3:4b", afterPartial.model)
        assertTrue(!afterPartial.notice.isNullOrBlank())

        // Reset during active visibility op must never throw ConcurrentModificationException or UninitializedPropertyAccessException
        f.reads.updateModelVisibility("ollama-local", "qwen3:4b", visible = true)
        f.reads.reset()
        assertEquals(null, f.reads.state.chat)
    }

    @Test fun privateProfileNeverPersistsToDiskAndLockAndClearRamWipesMemory() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        val savedSnapshots = mutableListOf<CachedProfileSnapshot>()
        val savedMediaRefs = mutableListOf<String>()
        val purgedRefs = mutableListOf<String>()
        val fakeCache = object : ProfileCachePersistence {
            override fun load(binding: String, nowMs: Long): CachedProfileSnapshot? = savedSnapshots.lastOrNull()
            override fun save(binding: String, snapshot: CachedProfileSnapshot, nowMs: Long) { savedSnapshots += snapshot }
            override fun clear() { savedSnapshots.clear(); savedMediaRefs.clear() }
            override fun loadReplyMedia(binding: String, profileRef: String, mediaId: String, nowMs: Long): ByteArray? = null
            override fun saveReplyMedia(binding: String, profileRef: String, mediaId: String, bytes: ByteArray, nowMs: Long) {
                savedMediaRefs += profileRef
            }
            override fun purgeProfile(binding: String, profileRef: String, nowMs: Long): Boolean {
                purgedRefs += profileRef
                return true
            }
        }
        val privSet = mutableSetOf("r-A")
        val reads = LocalProfileReads(
            scope = this,
            authority = { f.authority },
            source = f,
            pollIntervalMs = 1L,
            cachePersistence = { fakeCache },
            cacheAuthority = { f.authority },
            privateProfilesProvider = { privSet.toSet() },
        )
        reads.enable()
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        val privKey = reads.state.rows.single { it.key.profileRef == "r-A" }.key
        reads.open(privKey)
        withTimeout(2_000) { while (reads.state.chat?.window == null) yield() }
        reads.updateDraft("top secret draft")
        delay(400)

        // 1. Snapshot saved to disk MUST NOT include private profile r-A's inventory, conversations, or drafts
        assertTrue(savedSnapshots.isNotEmpty())
        val lastSnap = savedSnapshots.last()
        assertFalse("r-A" in lastSnap.inventory)
        assertTrue(lastSnap.conversations.values.none { it.profileRef == "r-A" })
        assertTrue(lastSnap.drafts.keys.none { it.startsWith("r-A|") })

        // 2. purgePrivateProfile invokes diskStore.purgeProfile
        reads.purgePrivateProfile("r-A")
        delay(50)
        assertTrue("r-A" in purgedRefs)

        // 3. lockAndClearRam wipes open chat & inventory from RAM without clearing disk store
        reads.lockAndClearRam()
        assertEquals(null, reads.state.chat)
        assertTrue(reads.state.inventory.isEmpty())
        assertTrue(savedSnapshots.isNotEmpty())
    }

    @Test fun privateExportPolicyScopesUnlockToSingleConversation() {
        val pc = ProfileReadAuthority("bind-1", 1L)
        val privProfiles = setOf("r-priv")
        val unlockedChatA = ProfileConversationKey(pc, "r-priv", "sess-a")

        // Normal profile allows export (still gated by confirmation dialog in UI)
        assertTrue(
            org.hermesmobile.app.ui.components.PrivateExportPolicy.allowExport(
                profileRef = "r-normal",
                sessionId = "sess-1",
                privateProfiles = privProfiles,
                unlockedKey = null,
            )
        )
        // 100% Private profile blocks export by default
        assertFalse(
            org.hermesmobile.app.ui.components.PrivateExportPolicy.allowExport(
                profileRef = "r-priv",
                sessionId = "sess-a",
                privateProfiles = privProfiles,
                unlockedKey = null,
            )
        )
        // Unlocking chat A allows export ONLY for chat A, NOT chat B
        assertTrue(
            org.hermesmobile.app.ui.components.PrivateExportPolicy.allowExport(
                profileRef = "r-priv",
                sessionId = "sess-a",
                privateProfiles = privProfiles,
                unlockedKey = unlockedChatA,
            )
        )
        assertFalse(
            org.hermesmobile.app.ui.components.PrivateExportPolicy.allowExport(
                profileRef = "r-priv",
                sessionId = "sess-b",
                privateProfiles = privProfiles,
                unlockedKey = unlockedChatA,
            )
        )
    }

    @Test fun closeChatAndLockInvokeVideoCacheCleanup() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        var videoClears = 0
        val reads = LocalProfileReads(
            scope = this,
            authority = { f.authority },
            source = f,
            pollIntervalMs = 1L,
            onClearVideoCache = { videoClears++ },
        )
        reads.enable()
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        val key = reads.state.rows.first().key
        reads.open(key)
        withTimeout(2_000) { while (reads.state.chat?.window == null) yield() }
        reads.closeChat()
        assertEquals(1, videoClears)
        reads.lockAndClearRam()
        assertEquals(2, videoClears)
    }

    @Test fun lockSessionPreserveNormalWipesOnlySealedAndFullAppCloseWipesNormalToo() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        val privSet = setOf("r-A")
        val reads = LocalProfileReads(
            scope = this,
            authority = { f.authority },
            source = f,
            pollIntervalMs = 1L,
            privateProfilesProvider = { privSet },
        )
        reads.enable()
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }

        val privKey = reads.state.rows.single { it.key.profileRef == "r-A" }.key
        val normKey = reads.state.rows.single { it.key.profileRef == "r-B" }.key

        // 1. Open normal chat r-B and write a draft; lock phone -> normal chat/inventory/draft STAY, Sealed r-A WIPED
        reads.open(normKey)
        withTimeout(2_000) { while (reads.state.chat?.window == null) yield() }
        reads.updateDraft("normal draft kept across lock")
        assertTrue("r-A" in reads.state.inventory)
        assertTrue("r-B" in reads.state.inventory)

        reads.lockSessionPreserveNormal(privSet)
        assertEquals(normKey, reads.state.chat?.key)
        assertFalse(reads.state.chat!!.liveReady)
        assertTrue("r-B" in reads.state.inventory)
        assertFalse("r-A" in reads.state.inventory)
        assertTrue(reads.hasDraft(normKey))

        // 2. Refresh & open Sealed chat r-A with a draft; lock phone -> Sealed chat CLOSED & WIPED, normal r-B STAYS
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        reads.open(privKey)
        withTimeout(2_000) { while (reads.state.chat?.window == null) yield() }
        reads.updateDraft("sealed draft wiped on lock")
        assertTrue(reads.hasDraft(privKey))

        reads.lockSessionPreserveNormal(privSet)
        assertEquals(null, reads.state.chat)
        assertFalse(reads.hasDraft(privKey))
        assertFalse("r-A" in reads.state.inventory)
        assertTrue("r-B" in reads.state.inventory)
        assertTrue(reads.hasDraft(normKey))

        // 3. Full app close (lockAndClearRam) -> normal profile r-B is wiped too
        reads.lockAndClearRam()
        assertEquals(null, reads.state.chat)
        assertTrue(reads.state.inventory.isEmpty())
        assertFalse(reads.hasDraft(normKey))

        // 4. Cold-start disk cleanup helper wipes encrypted cache files & reply media dir
        val tmpDir = java.nio.file.Files.createTempDirectory("hermes-cache-clear-test").toFile()
        try {
            val snap = java.io.File(tmpDir, "profile-cache-v1.enc").apply { writeText("enc") }
            val tmp = java.io.File(tmpDir, "profile-cache-v1.enc.tmp").apply { writeText("tmp") }
            val mediaDir = java.io.File(tmpDir, "reply-media-v1").apply { mkdirs() }
            val mediaFile = java.io.File(mediaDir, "m1.enc").apply { writeText("img") }
            EncryptedProfileCacheStore.clearFilesOnDisk(tmpDir)
            assertFalse(snap.exists())
            assertFalse(tmp.exists())
            assertFalse(mediaFile.exists())
            assertFalse(mediaDir.exists())
        } finally {
            tmpDir.deleteRecursively()
        }
    }

    @Test fun sealedProfileSendsDirectlyWithoutOutboxAndPurgeClosesOpenChat() = runBlocking {
        val f = Fixture(this)
        f.writes = true
        var outboxSaves = 0
        val persist = object : ProfileOutboxPersistence {
            override fun load(): List<ProfileQueuedItem> = emptyList()
            override fun save(items: List<ProfileQueuedItem>) { outboxSaves++ }
            override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
                outboxSaves++
                return true
            }
        }
        val privSet = setOf("r-A")
        val reads = LocalProfileReads(
            scope = this,
            authority = { f.authority },
            source = f,
            outboxPersistence = persist,
            pollIntervalMs = 1L,
            privateProfilesProvider = { privSet },
        )
        reads.enable()
        reads.refresh()
        withTimeout(2_000) { while (reads.state.loading) yield() }
        val privKey = reads.state.rows.single { it.key.profileRef == "r-A" }.key
        reads.open(privKey)
        withTimeout(2_000) { while (reads.state.chat?.window == null) yield() }

        // Sending in a Sealed profile MUST submit directly in RAM without touching disk outbox
        reads.updateDraft("top secret message")
        reads.sendCurrent()
        withTimeout(2_000) { while (f.submits.isEmpty()) delay(2) }
        assertEquals(1, f.submits.size)
        assertTrue(f.submits.single().third.endsWith(":top secret message"))
        assertEquals(0, outboxSaves)

        // Purging the Sealed profile MUST close the open chat and strip its inventory
        reads.purgePrivateProfile("r-A")
        assertEquals(null, reads.state.chat)
        assertFalse("r-A" in reads.state.inventory)
    }
}
