package org.hermesmobile.app.ui

import android.app.Application
import android.view.KeyEvent as AndroidKeyEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performKeyPress
import org.hermesmobile.app.data.LiveAuthRefreshResult
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.MobileViewOwner
import org.hermesmobile.app.data.MobileViewWindow
import org.hermesmobile.app.data.PcHealthStatus
import org.hermesmobile.app.data.ProfileAttachmentDraft
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileProjectOption
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ViewDisplayKey
import org.hermesmobile.app.data.ViewReadScope
import org.hermesmobile.app.ui.screens.NewSessionDialog
import org.hermesmobile.app.ui.screens.PcHealthCard
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.hermesmobile.app.ui.screens.ProfileConversationListBody
import org.hermesmobile.app.ui.screens.buildOperationSteps
import org.hermesmobile.app.ui.screens.redactOperationText
import kotlinx.coroutines.cancel
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class SprintIRemoteWorkstationTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>

    @After
    fun tearDown() {
        if (::controller.isInitialized) controller.pause().stop().destroy()
    }

    private fun testAuthority() = ProfileReadAuthority(binding = "pc-test-binding", generation = 1L)

    private fun makeWindow(key: ProfileConversationKey, rows: List<JSONObject>): MobileViewWindow {
        return MobileViewWindow(
            rows = rows,
            revision = "1",
            hasMore = false,
            cursor = null,
            upperBound = rows.size.toString(),
            execution = JSONObject(),
            visibleHead = "vh-1",
            browsingOlder = false,
        )
    }

    @Test fun buildOperationStepsPreservesChronologicalOrderDuplicatesAndRedactsSecrets() {
        val r1 = JSONObject()
            .put("row_id", 10)
            .put("role", "tool")
            .put("name", "read_file")
            .put("arguments", JSONObject().put("path", "src/a.py").put("api_key", "sk-secret1234567890"))
            .put("content", "Bearer mySecretToken1234567890 ok")
        val r2 = JSONObject()
            .put("row_id", 11)
            .put("role", "tool")
            .put("name", "read_file")
            .put("arguments", JSONObject().put("path", "src/b.py"))
            .put("content", "done")
        val r3 = JSONObject()
            .put("row_id", 12)
            .put("role", "tool")
            .put("name", "terminal")
            .put("is_error", true)
            .put("content", "exit 1")

        val steps = buildOperationSteps(listOf(r1, r2, r3))
        assertEquals(3, steps.size)
        assertEquals("read_file", steps[0].toolName)
        assertEquals("read_file", steps[1].toolName)
        assertEquals("terminal", steps[2].toolName)
        assertEquals("failed", steps[2].status)
        assertTrue(steps[0].argsSummary.orEmpty().contains("[REDACTED]"))
        assertFalse(steps[0].argsSummary.orEmpty().contains("sk-secret1234567890"))
        assertTrue(steps[0].resultPreview.orEmpty().contains("[REDACTED]"))
        assertFalse(steps[0].resultPreview.orEmpty().contains("mySecretToken1234567890"))
    }

    @Test fun operationsCollapsedByDefaultAndExpandToChronologicalSteps() {
        val pc = testAuthority()
        val key = ProfileConversationKey(pc, "default", "sess-ops")
        val tool1 = JSONObject().put("row_id", 1).put("role", "tool").put("name", "search_files").put("content", "found 2")
        val tool2 = JSONObject().put("row_id", 2).put("role", "tool").put("name", "search_files").put("content", "found 3")
        val reply = JSONObject().put("row_id", 3).put("role", "assistant").put("content", "Gotowe.")
        val chat = ProfileChat(
            key = key,
            title = "Ops Test",
            opening = 1L,
            window = makeWindow(key, listOf(tool1, tool2, reply)),
        )
        val state = ProfileReadState(enabled = true, writesEnabled = true, chat = chat)

        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    Column {
                        ProfileChatBody(
                            state = state,
                            chat = chat,
                            light = true,
                            onOlder = {},
                            onDraftChange = {},
                            onSend = {},
                            onCheckReceipt = {},
                            onDeleteQueued = {},
                            onForceSendQueued = {},
                            onDecideApproval = { _, _ -> },
                            onInterrupt = {},
                            onPickImage = {},
                            onClearAttachment = {},
                            onPreviewAttachment = {},
                            onLoadReplyImage = { _, _ -> null },
                            onPreviewBitmap = {},
                            isRecordingVoice = false,
                            recordingElapsedMs = 0L,
                            recordingLevel = 0f,
                            onStartRecordVoice = {},
                            onCancelRecordVoice = {},
                            onStopRecordToDraft = {},
                            onStopRecordAndSend = {},
                            liveVoicePhase = LiveVoicePhase.IDLE,
                            liveVoiceError = null,
                            onStartLiveVoiceChat = {},
                            onLiveVoicePrimaryAction = {},
                            onCloseLiveVoiceChat = {},
                            onApplyVoiceDraft = {},
                            onClearVoiceDraft = {},
                            onSpeakMessage = {},
                            isPlayingSpeech = false,
                            onPlaySpeech = {},
                            onStopSpeech = {},
                            onClearSpeech = {},
                        )
                    }
                }
            }
        }

        compose.onNodeWithTag("OperationsCollapsedToggle").assertIsDisplayed()
        compose.onNodeWithTag("OperationStepCard_0").assertDoesNotExist()
        compose.onNodeWithTag("OperationsCollapsedToggle").performClick()
        compose.onNodeWithTag("OperationStepCard_0").assertIsDisplayed()
        compose.onNodeWithTag("OperationStepCard_1").assertIsDisplayed()
    }

    @Test fun multiAttachmentsDisplayCountBadgeAndRemoveIndividualItem() {
        val pc = testAuthority()
        val key = ProfileConversationKey(pc, "default", "sess-att")
        val a1 = ProfileAttachmentDraft("art-1", "raport.pdf", "application/pdf", ByteArray(0), isImage = false, sizeBytes = 1024)
        val a2 = ProfileAttachmentDraft("art-2", "budzet.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ByteArray(0), isImage = false, sizeBytes = 2048)
        val chat = ProfileChat(
            key = key,
            title = "Files",
            opening = 1L,
            window = makeWindow(key, emptyList()),
            pendingAttachment = a1,
            pendingAttachments = listOf(a1, a2),
        )
        val state = ProfileReadState(enabled = true, writesEnabled = true, chat = chat)
        val removed = mutableListOf<String>()

        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    Column {
                        ProfileChatBody(
                            state = state,
                            chat = chat,
                            light = true,
                            onOlder = {},
                            onDraftChange = {},
                            onSend = {},
                            onCheckReceipt = {},
                            onDeleteQueued = {},
                            onForceSendQueued = {},
                            onDecideApproval = { _, _ -> },
                            onInterrupt = {},
                            onPickImage = {},
                            onClearAttachment = {},
                            onRemoveAttachment = { removed += it },
                            onPreviewAttachment = {},
                            onLoadReplyImage = { _, _ -> null },
                            onPreviewBitmap = {},
                            isRecordingVoice = false,
                            recordingElapsedMs = 0L,
                            recordingLevel = 0f,
                            onStartRecordVoice = {},
                            onCancelRecordVoice = {},
                            onStopRecordToDraft = {},
                            onStopRecordAndSend = {},
                            liveVoicePhase = LiveVoicePhase.IDLE,
                            liveVoiceError = null,
                            onStartLiveVoiceChat = {},
                            onLiveVoicePrimaryAction = {},
                            onCloseLiveVoiceChat = {},
                            onApplyVoiceDraft = {},
                            onClearVoiceDraft = {},
                            onSpeakMessage = {},
                            isPlayingSpeech = false,
                            onPlaySpeech = {},
                            onStopSpeech = {},
                            onClearSpeech = {},
                        )
                    }
                }
            }
        }

        compose.onNodeWithTag("AttachmentCountBadge").assertIsDisplayed()
        compose.onNodeWithTag("PendingAttachmentsStrip").assertIsDisplayed()
        compose.onNodeWithTag("RemoveAttachment_art-1").performClick()
        compose.runOnIdle { assertEquals(listOf("art-1"), removed) }
    }

    @Test fun activeFilterChipShowsOnlyRunningPendingOrUnreadConversations() {
        val pc = testAuthority()
        val profile = LocalProfile("default", "Domyślny")
        val running = ProfileConversation(
            ProfileConversationKey(pc, "default", "s1"),
            JSONObject().put("session_id", "s1").put("title", "Analiza aktywna").put("state", "running"),
        )
        val idle = ProfileConversation(
            ProfileConversationKey(pc, "default", "s2"),
            JSONObject().put("session_id", "s2").put("title", "Stary watek").put("state", "idle"),
        )
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(profile),
            inventory = mapOf("default" to ProfileInventory(listOf(running, idle), cursor = null, partial = false, pages = 1)),
        )

        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    Column {
                        ProfileConversationListBody(
                            state = state,
                            profiles = mapOf("default" to profile),
                            filter = null,
                            onSelectFilter = {},
                            search = "",
                            onSearchChange = {},
                            onRefresh = {},
                            onMore = {},
                            onRowClick = {},
                        )
                    }
                }
            }
        }

        compose.onNodeWithText("Analiza aktywna").assertIsDisplayed()
        compose.onNodeWithText("Stary watek").assertIsDisplayed()
        compose.onNodeWithTag("ActiveFilterChip").performClick()
        compose.onNodeWithText("Analiza aktywna").assertIsDisplayed()
        compose.onNodeWithText("Stary watek").assertDoesNotExist()
    }

    @Test
    @Config(sdk = [35], qualifiers = "w1000dp-h700dp", application = Application::class)
    fun tabletWideScreenUsesTwoColumnSplitViewWithoutBackButton() {
        val pc = testAuthority()
        val profile = LocalProfile("default", "Domyślny")
        val key = ProfileConversationKey(pc, "default", "s-tab")
        val row = ProfileConversation(key, JSONObject().put("session_id", "s-tab").put("title", "Tablet Chat"))
        val chat = ProfileChat(key = key, title = "Tablet Chat", opening = 1L, window = makeWindow(key, emptyList()))
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(profile),
            inventory = mapOf("default" to ProfileInventory(listOf(row), cursor = null, partial = false, pages = 1)),
            chat = chat,
        )

        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    Column {
                        ProfileConversationPages(
                            state = state,
                            light = true,
                            onSettings = {},
                            onRefresh = {},
                            onMore = {},
                            onOpen = { true },
                            onClose = {},
                            onRetry = {},
                            onOlder = {},
                        )
                    }
                }
            }
        }

        compose.onNodeWithTag("TabletSplitView").assertIsDisplayed()
        compose.onNodeWithTag("ChatBackButton").assertDoesNotExist()
    }

    @Test fun newSessionDialogPassesSelectedProjectId() {
        val profile = LocalProfile("default", "Domyślny")
        val projects = listOf(
            ProfileProjectOption(projectId = "proj-alpha", label = "Hermes Alpha"),
            ProfileProjectOption(projectId = "proj-beta", label = "Research Beta"),
        )
        val state = ProfileReadState(enabled = true, writesEnabled = true, catalog = listOf(profile))
        var created: Triple<String, String, String?>? = null

        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    NewSessionDialog(
                        state = state,
                        target = profile,
                        newTitle = "Plan wyjazdu",
                        onTitleChange = {},
                        onChooseProfile = {},
                        onCreate = { _, _ -> },
                        onDismiss = {},
                        projects = projects,
                        onCreateInProject = { ref, title, projId -> created = Triple(ref, title, projId) },
                    )
                }
            }
        }

        compose.onNodeWithTag("NewSessionProjectChip_proj-alpha").performClick()
        compose.onNodeWithTag("NewSessionConfirmButton").performClick()
        compose.runOnIdle {
            assertEquals(Triple("default", "Plan wyjazdu", "proj-alpha"), created)
        }
    }

    @Test fun pcHealthCardShowsTlsWarningWhenBelow30Days() {
        val health = PcHealthStatus(
            connected = true,
            bridgeUptimeSeconds = 7_500L,
            voiceLocalAvailable = true,
            tlsCertDaysRemaining = 12,
            tlsCertWarning = true,
            latencyMs = 24L,
        )
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    PcHealthCard(health = health, light = true, onRefresh = {})
                }
            }
        }
        compose.onNodeWithTag("PcHealthCard").assertIsDisplayed()
        compose.onNodeWithTag("PcHealthTlsWarning").assertIsDisplayed()
    }

    @Test fun chatComposerCtrlEnterSubmitsAndExpandOpensDialog() {
        var sentCount = 0
        val longDraft = "Linia 1\nLinia 2"
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    ChatComposer(
                        draft = longDraft,
                        onDraftChange = {},
                        enabled = true,
                        onDismiss = {},
                        onSend = { sentCount++ },
                    )
                }
            }
        }
        compose.onNodeWithTag("ExpandComposerButton").assertIsDisplayed().performClick()
        compose.onNodeWithTag("ExpandedComposerDialog").assertIsDisplayed()
        compose.onNodeWithTag("ExpandedComposerInput").performKeyPress(
            KeyEvent(
                AndroidKeyEvent(
                    0L,
                    0L,
                    AndroidKeyEvent.ACTION_DOWN,
                    AndroidKeyEvent.KEYCODE_ENTER,
                    0,
                    AndroidKeyEvent.META_CTRL_ON,
                ),
            ),
        )
        compose.runOnIdle { assertEquals(1, sentCount) }
    }

    @Test fun buildOperationStepsParsesRealBridgeProjectedRowWithContextArgsSummaryAndErrors() {
        // Exact JSON shape emitted by bridge/src/hermes_mobile_bridge/view_projection.py::project_display_row
        val projectedFailRow = JSONObject()
            .put("row_id", "m3")
            .put("role", "tool")
            .put("name", "terminal")
            .put("context", """{"success":false,"exit_code":1,"error":"Bearer secret_abc123456 failed"}""")
            .put(
                "display_metadata",
                JSONObject()
                    .put("is_error", true)
                    .put("status", "failed")
                    .put("args_summary", "command=pytest -q, token=[redacted]"),
            )
        val projectedOkRow = JSONObject()
            .put("row_id", "m4")
            .put("role", "tool")
            .put("name", "read_file")
            .put("context", "file content preview ok")
            .put("args", JSONObject().put("path", "src/main.kt").put("api_key", "sk-secret1234567890"))

        val steps = buildOperationSteps(listOf(projectedFailRow, projectedOkRow))
        assertEquals(2, steps.size)
        assertEquals("failed", steps[0].status)
        assertTrue(steps[0].argsSummary.orEmpty().contains("pytest -q"))
        assertTrue(steps[0].resultPreview.orEmpty().contains("[REDACTED]"))
        assertFalse(steps[0].resultPreview.orEmpty().contains("secret_abc123456"))

        assertEquals("completed", steps[1].status)
        assertTrue(steps[1].argsSummary.orEmpty().contains("src/main.kt"))
        assertFalse(steps[1].argsSummary.orEmpty().contains("sk-secret1234567890"))
        assertEquals("file content preview ok", steps[1].resultPreview)
    }

    @Test fun pcHealthCardShowsDisconnectedHermesAndTlsRestartRequiredBanner() {
        val health = PcHealthStatus(
            connected = false,
            bridgeUptimeSeconds = 3_600L,
            voiceLocalAvailable = true,
            tlsCertDaysRemaining = 9,
            tlsCertWarning = true,
            tlsCertRestartRequired = true,
            latencyMs = 18L,
        )
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    PcHealthCard(health = health, light = true, onRefresh = {})
                }
            }
        }
        compose.onNodeWithTag("PcHealthHermesStatus").assertIsDisplayed()
        compose.onNodeWithText("Hermes Desktop: rozłączony (uruchom Hermesa na PC)").assertIsDisplayed()
        compose.onNodeWithTag("PcHealthTlsRestartRequired").assertIsDisplayed()
        compose.onNodeWithTag("PcHealthTlsWarning").assertIsDisplayed()
    }

    @Test fun liveStreamClientRefreshesTokenOn4401AndHandlesIncrementalDeltasResyncAndTerminalClear() = kotlinx.coroutines.runBlocking {
        val sentFrames = mutableListOf<String>()
        var openCount = 0
        var refreshCount = 0
        var onMsgRef: ((String) -> Unit)? = null
        var onConnRef: (() -> Unit)? = null
        var onClosedRef: ((Int) -> Unit)? = null
        val pc = ProfileReadAuthority("b-live", 1L)

        val fakeWs = object : okhttp3.WebSocket {
            override fun request(): okhttp3.Request = okhttp3.Request.Builder().url("https://localhost/mobile/v1/live").build()
            override fun queueSize(): Long = 0L
            override fun send(text: String): Boolean { sentFrames += text; return true }
            override fun send(bytes: okio.ByteString): Boolean = true
            override fun close(code: Int, reason: String?): Boolean = true
            override fun cancel() {}
        }

        val source = object : org.hermesmobile.app.data.ProfileReadSource {
            override suspend fun supported(): Boolean = true
            override suspend fun writesSupported(): Boolean = true
            override suspend fun catalog(): JSONObject = JSONObject().put(
                "profiles",
                JSONArray().put(JSONObject().put("profile_ref", "default").put("label", "Default")),
            )
            override suspend fun inventory(ref: String, cursor: String?): JSONObject = JSONObject().put(
                "sessions",
                JSONArray().put(JSONObject().put("session_id", "s-live").put("title", "Live").put("state", "running")),
            ).put("coverage", "native").put("has_more", false).put("complete", true).put("next_cursor", JSONObject.NULL)
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject = JSONObject()
                .put("schema_version", 1)
                .put("available", true)
                .put("session_id", session)
                .put("owner", JSONObject().put("instance_id", "i1").put("profile_id", "p1").put("authority_epoch", 1))
                .put("coverage", "owner-passive-display-window-v1")
                .put("authoritative_display", true)
                .put("atomic", false)
                .put("messages", JSONArray().put(JSONObject().put("row_id", 1).put("role", "user").put("text", "Hi")))
                .put("pagination", JSONObject().put("limit", 15).put("returned", 1).put("source_returned", 1).put("has_older", false).put("older_cursor", JSONObject.NULL))
                .put("window", JSONObject().put("upper_bound", "head-1").put("history_generation", "g1").put("projection_version", "canonical-display-v1"))
                .put("raw_state", JSONObject().put("known", true).put("is_empty", false))
                .put("execution", JSONObject().put("state", "running").put("execution_generation", 1).put("inflight", JSONObject.NULL))
                .put("stream", JSONObject().put("replay_epoch", "ep1").put("last_sequence", 1))
            override suspend fun pcHealth(): JSONObject = JSONObject()
                .put("connected", false)
                .put("backend_mode", "stock")
                .put("bridge_uptime_seconds", 120)
                .put("voice_local_available", true)
                .put("tls_cert_days_remaining", 8)
                .put("tls_cert_warning", true)
                .put("tls_cert_restart_required", true)
            override fun openLiveStream(
                onMessage: (String) -> Unit,
                onConnected: () -> Unit,
                onClosed: (Int) -> Unit,
            ): okhttp3.WebSocket {
                openCount++
                onMsgRef = onMessage
                onConnRef = onConnected
                onClosedRef = onClosed
                return fakeWs
            }
            override suspend fun refreshLiveAuth(): LiveAuthRefreshResult {
                refreshCount++
                return when (refreshCount) {
                    1 -> LiveAuthRefreshResult.REFRESHED
                    2 -> LiveAuthRefreshResult.TRANSIENT_ERROR
                    3 -> LiveAuthRefreshResult.REFRESHED
                    else -> LiveAuthRefreshResult.PERMANENT_FAILURE
                }
            }
            private var uploadSeq = 0
            override suspend fun uploadImage(
                ref: String,
                sessionId: String,
                bytes: ByteArray,
                mime: String,
                filename: String,
            ): JSONObject {
                uploadSeq++
                return JSONObject().put("artifact_id", "art-l2-$uploadSeq")
            }
        }

        val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Unconfined)
        try {
            val reads = org.hermesmobile.app.data.LocalProfileReads(
                scope = scope,
                source = source,
                authority = { pc },
                enableLiveLoop = true,
            )
            reads.enable()
            reads.refresh()
            kotlinx.coroutines.delay(80L)
            reads.refreshPcHealth()
            kotlinx.coroutines.delay(80L)
            // M5 + M6: connected=false and tls_cert_restart_required=true must be parsed accurately!
            assertEquals(false, reads.state.pcHealth?.connected)
            assertEquals(true, reads.state.pcHealth?.tlsCertRestartRequired)

            val key = ProfileConversationKey(pc, "default", "s-live")
            reads.open(key)
            kotlinx.coroutines.delay(120L)
            assertEquals(1, openCount)
            onConnRef?.invoke()

            // H4 + N1: incremental UTF-16 offset deltas (including non-BMP emoji) accumulate cleanly
            onMsgRef?.invoke("""{"type":"chat_delta","profile_ref":"default","session_id":"s-live","offset":0,"delta":"Gotowe 🚀"}""")
            onMsgRef?.invoke("""{"type":"chat_delta","profile_ref":"default","session_id":"s-live","offset":9,"delta":" wdrozenie 🎉"}""")
            onMsgRef?.invoke("""{"type":"chat_delta","profile_ref":"default","session_id":"s-live","offset":22,"delta":" koniec ok"}""")
            assertEquals("Gotowe 🚀 wdrozenie 🎉 koniec ok", reads.state.chat?.streamingText)

            // H4: gap (offset 50 > length 32) requests resync
            onMsgRef?.invoke("""{"type":"chat_delta","profile_ref":"default","session_id":"s-live","offset":50,"delta":"tail"}""")
            assertTrue(sentFrames.any { it.contains("\"type\":\"resync\"") })

            // L4: terminal chat_refresh clears streamingText and sets idle immediately
            onMsgRef?.invoke("""{"type":"chat_refresh","profile_ref":"default","session_id":"s-live","execution_state":"idle","reason":"turn_complete"}""")
            assertEquals("idle", reads.state.chat?.executionState)
            assertEquals(null, reads.state.chat?.streamingText)

            // H5: 4401 after 15-min token expiry refreshes Bearer and reconnects
            onClosedRef?.invoke(4401)
            kotlinx.coroutines.delay(650L)
            assertEquals(1, refreshCount)
            assertEquals(2, openCount)

            // N6: transient network error during 4401 refresh must NOT kill /live loop (falls back to backoff and retries)
            onClosedRef?.invoke(4401)
            kotlinx.coroutines.delay(2_250L)
            assertEquals(2, refreshCount)
            assertEquals(3, openCount)

            // Mark reconnected socket healthy before testing HTTP 403 pre-handshake refresh
            onConnRef?.invoke()
            onMsgRef?.invoke("""{"type":"chat_refresh","profile_ref":"default","session_id":"s-live","execution_state":"idle","reason":"sync"}""")

            // N6: HTTP 403 pre-handshake (expired token before WS upgrade) also triggers token refresh and reconnects
            onClosedRef?.invoke(403)
            kotlinx.coroutines.delay(650L)
            assertEquals(3, refreshCount)
            assertEquals(4, openCount)

            // H5: PERMANENT_FAILURE (revoked device) stops permanently
            onClosedRef?.invoke(4401)
            kotlinx.coroutines.delay(650L)
            assertEquals(4, refreshCount)
            assertEquals(4, openCount)

            // L2: selecting 6 files over limit 5 uploads at most 5 and populates visible notice
            val sampleTxt = "ok".toByteArray()
            val sixFiles = (1..6).map { idx -> Triple(sampleTxt, "text/plain", "note_$idx.txt") }
            reads.attachFilesSequential(sixFiles)
            kotlinx.coroutines.delay(80L)
            assertEquals(5, reads.state.chat?.effectiveAttachments?.size)
            assertTrue(
                "Expected excess-attachments notice in sendError, got ${reads.state.chat?.sendError}",
                reads.state.chat?.sendError?.contains("1") == true,
            )
        } finally {
            scope.cancel()
        }
    }

    @Test fun redactOperationTextMasksJsonEnvUrlsCliFlagsJwtAndGithubOAuth() {
        val fakeJwt = "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        val fakeGho = "gho" + "_1234567890abcdef1234567890"
        val samples = listOf(
            """{"api_key":"topSecretVal99"}""" to "topSecretVal99",
            """{"password":"myDbPass77"}""" to "myDbPass77",
            """{"Authorization":"Basic dXNlcjpwYXNzMTIz"}""" to "dXNlcjpwYXNzMTIz",
            "DB_PASSWORD=superSecretEnv123" to "superSecretEnv123",
            "OPENAI_API_KEY=demoKeyVal987654" to "demoKeyVal987654",
            "GITHUB_TOKEN=demoTokenVal987654" to "demoTokenVal987654",
            "https://example.invalid/cb?access_token=urlSecretTok123&ok=1" to "urlSecretTok123",
            "https://alice:secretPass42@example.invalid/repo" to "secretPass42",
            "cli --password hiddenCliPass99 --verbose" to "hiddenCliPass99",
            "curl -u bob:curlPass88 https://example.invalid" to "curlPass88",
            "token=$fakeJwt" to fakeJwt,
            "oauth=$fakeGho" to fakeGho,
        )
        for ((raw, leaked) in samples) {
            val out = redactOperationText(raw)
            assertFalse("Expected secret '$leaked' to be redacted in: $out", out.contains(leaked))
            assertTrue("Expected [REDACTED] marker in: $out", out.contains("[REDACTED]"))
        }
    }

    @Test fun redactOperationTextMasksSecretsInsideNestedJsonToolResults() {
        fun nest(text: String, levels: Int): String {
            var out = text
            repeat(levels) { out = org.json.JSONObject().put("output", out).put("exit_code", 0).toString() }
            return out
        }
        val jwt = "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV"
        val gho = "gho" + "_1234567890abcdef1234567890"
        val ghp = "gh" + "p_1234567890abcdef1234567890"
        val samples = listOf(
            """{"api_key": "topSecretVal99"}""" to "topSecretVal99",
            """{"password": "one SECRET three"}""" to "SECRET three",
            """{"password": "ab\"cdSECRET"}""" to "cdSECRET",
            """{"Authorization": "Basic dXNlcjpwYXNzMTIz"}""" to "dXNlcjpwYXNzMTIz",
            "ok\n$gho" to gho,
            "ok\n$ghp" to ghp,
            "ok\n$jwt" to jwt,
            "ok\nBearer abcdef1234567890" to "abcdef1234567890",
            "ok\nhttps://alice:secretPass42@example.invalid/repo" to "secretPass42",
            "A=1\nDB_PASSWORD=superSecretEnv123\nB=2" to "superSecretEnv123",
            "cli --password \"hidden CliPass99\" --verbose" to "CliPass99",
        )
        for ((raw, secret) in samples) for (levels in 0..3) {
            val out = redactOperationText(nest(raw, levels), maxChars = 4_000)
            assertFalse("Level $levels leaked '$secret': $out", out.contains(secret))
            assertTrue("Level $levels has no marker: $out", out.contains("[REDACTED]"))
        }
        // Masking keeps the envelope parseable, so the exit code and error status stay readable.
        for ((raw, _) in samples) {
            val masked = org.json.JSONObject(redactOperationText(nest(raw, 1), maxChars = 4_000))
            assertEquals(0, masked.getInt("exit_code"))
        }
        val plain = """{"output":"{\"name\": \"demo\", \"count\": 3}\nzwykły tekst","exit_code":0}"""
        assertEquals(plain, redactOperationText(plain))
    }

    @Test fun redactOperationTextMasksRemainingEnvKeysConnectionUrlsAndCurlUser() {
        val samples = listOf(
            "SECRET_KEY=leakVal42" to "leakVal42",
            "SECRET_KEY_BASE=leakVal42" to "leakVal42",
            "DB_PASS=leakVal42" to "leakVal42",
            "MY_SERVICE_PASS=leakVal42" to "leakVal42",
            "dbPass: \"leakVal42\"" to "leakVal42",
            """{"auth": {"user": "bob", "pass": "leakVal42"}}""" to "leakVal42",
            "MYSQL_PWD=leakVal42" to "leakVal42",
            "Server=db;Uid=sa;Pwd=leakVal42;" to "leakVal42",
            "ENCRYPTION_KEY=leakVal42" to "leakVal42",
            """{"signing_key": "leakVal42"}""" to "leakVal42",
            "SUPABASE_SERVICE_ROLE_KEY=leakVal42" to "leakVal42",
            "AccountName=x;AccountKey=leakVal42==" to "leakVal42",
            "SSH_PASSPHRASE=leakVal42" to "leakVal42",
            "postgres://app:leakVal42@db.invalid:5432/main" to "leakVal42",
            "postgresql+asyncpg://app:p@leakVal42@db.invalid/main" to "leakVal42",
            "redis://:leakVal42@cache.invalid:6379/0" to "leakVal42",
            "mongodb+srv://app:leakVal42@db.invalid/x" to "leakVal42",
            "curl --user bob:leakVal42 https://example.invalid" to "leakVal42",
            "curl --user \"bob:leak Val42\" https://example.invalid" to "Val42",
            "curl --proxy-user=bob:leakVal42 https://example.invalid" to "leakVal42",
            "tool --secret-key leakVal42 --verbose" to "leakVal42",
            "tool --db-pass leakVal42 --verbose" to "leakVal42",
        )
        for ((raw, secret) in samples) for (levels in 0..3) {
            var text = "ok\n$raw\nend"
            repeat(levels) { text = JSONObject().put("output", text).put("exit_code", 0).toString() }
            val out = redactOperationText(text, maxChars = 4_000)
            assertFalse("Level $levels leaked '$secret': $out", out.contains(secret))
            assertTrue("Level $levels has no marker: $out", out.contains("[REDACTED]"))
            if (levels > 0) assertEquals(0, JSONObject(out).getInt("exit_code"))
        }
        for (key in listOf("ENCRYPTION_KEY", "DB_PASS", "pass", "passphrase", "MYSQL_PWD")) {
            val row = JSONObject().put("name", "terminal").put("arguments", JSONObject().put(key, "x1"))
            assertEquals("$key=[REDACTED]", buildOperationSteps(listOf(row)).single().argsSummary)
        }
    }

    @Test fun redactOperationTextKeepsOrdinaryText() {
        for (plain in listOf(
            "PWD=/home/demo/project",
            "first_pass: 120 ms, pass: 12, fail: 0",
            """{"pass": 120, "fail": 3, "bypass": "never"}""",
            "public_key=abcdef primary_key=user_id cache_key=page:1",
            "max_tokens=4000 token_count=512",
            "http://localhost:8080/path",
            """{"url":"http://localhost:8080","mail":"demo@example.invalid"}""",
            """{"url":"redis://localhost","port":"6379","mail":"demo@example.invalid"}""",
            "ssh://git@example.invalid:22/repo",
            "docker run --user 1000:1000 image",
            "pip install --user package",
            "compass=north surpass: yes",
        )) assertEquals(plain, redactOperationText(plain))
    }

    @Test(timeout = 20_000L) fun redactOperationTextHandlesHugeSingleLineResults() {
        val filler = "a b".repeat(200_000)
        assertFalse(redactOperationText("password=\"$filler SECRET\"", maxChars = 2_000_000).contains("SECRET"))
        val jwtAdv = ("ey" + "Jaaaaaaaa-").repeat(6_666)
        val t0 = System.nanoTime()
        redactOperationText(jwtAdv)
        val jwtMs = (System.nanoTime() - t0) / 1_000_000L
        assertTrue("Expected linear JWT redaction (< 500 ms), took ${jwtMs}ms", jwtMs < 500L)
        for (text in listOf("\\".repeat(200_000), "\\\"".repeat(100_000), "password=\\\"".repeat(20_000), "password=" + "\\".repeat(200_000), "--user=".repeat(30_000), "://a:".repeat(40_000), "://" + "a".repeat(200_000), "pass_".repeat(40_000))) {
            redactOperationText(text)
        }
    }

    @Test fun redactOperationTextFixesLowFindingsAndMatchesBridge() {
        // LOW-1: lowercase [redacted] from Bridge must never turn into [REDACTED]]
        assertEquals(
            "command=pytest -q, token=[redacted]",
            redactOperationText("command=pytest -q, token=[redacted]"),
        )
        val bridgeRow = JSONObject()
            .put("row_id", "m-low1")
            .put("role", "tool")
            .put("name", "terminal")
            .put("context", "DB_PASS=[redacted]")
            .put("display_metadata", JSONObject().put("args_summary", "command=pytest -q, token=[redacted]"))
        val step = buildOperationSteps(listOf(bridgeRow)).single()
        assertFalse("Unexpected double bracket in argsSummary: ${step.argsSummary}", step.argsSummary.orEmpty().contains("]]"))
        assertFalse("Unexpected double bracket in resultPreview: ${step.resultPreview}", step.resultPreview.orEmpty().contains("]]"))

        // LOW-2: unquoted KEY=val in multiline JSON preserves subsequent lines after \n (levels 0..3)
        for (levels in 0..3) {
            var text = "A=1\nSECRET_KEY=leakVal42\nB=2"
            repeat(levels) { text = JSONObject().put("output", text).put("exit_code", 0).toString() }
            val out = redactOperationText(text, maxChars = 4_000)
            assertFalse("Level $levels leaked secret: $out", out.contains("leakVal42"))
            assertTrue("Level $levels lost trailing line B=2: $out", out.contains("B=2"))
            if (levels > 0) assertEquals(0, JSONObject(out).getInt("exit_code"))
        }

        // LOW-4: trailing literal backslash in JSON secret keeps valid JSON across levels 0..3
        val rawBs = JSONObject().put("password", "abc\\").put("exit_code", 0).toString()
        for (levels in 0..3) {
            var text = rawBs
            repeat(levels) { text = JSONObject().put("output", text).put("exit_code", 0).toString() }
            val out = redactOperationText(text, maxChars = 4_000)
            assertFalse("Level $levels leaked abc: $out", out.contains("abc"))
            assertEquals(0, JSONObject(out).getInt("exit_code"))
        }

        // LOW-3 + CLI -u / mysql -P / mysql -p / sshpass -p
        for (plain in listOf(
            "{'url':'http://localhost:8080','mail':'demo@example.invalid'}",
            "https://api.example.com:8443?contact=alice@example.com",
            "http://localhost:8080,alice@example.com",
            "http://localhost:8080#section@top",
            "[http://localhost:8080](mailto:alice@example.com)",
            "http://localhost:8080;owner=alice@example.com",
            "git push -u origin main",
            "python -u script.py",
            "docker run -u 1000:1000 img",
            "mysql -P3306 db",
            "mysql -u root -p db",
        )) assertEquals(plain, redactOperationText(plain))

        for ((raw, secret) in listOf(
            "curl -u bob:curlPass88 https://example.invalid" to "curlPass88",
            "curl -u \"bob:curl Pass88\" https://example.invalid" to "Pass88",
            "mysql -pleakVal42 db" to "leakVal42",
            "mysql -u root -pleakVal42 db" to "leakVal42",
            "sshpass -p leakVal42 ssh host" to "leakVal42",
            "sshpass -pleakVal42 ssh host" to "leakVal42",
        )) {
            val out = redactOperationText(raw)
            assertFalse("Leaked '$secret' in: $out", out.contains(secret))
            assertTrue("Expected [REDACTED] in: $out", out.contains("[REDACTED]"))
        }

        // LOW-5: key parity for auth & credential without masking author
        val argRow = JSONObject()
            .put("row_id", "m-low5")
            .put("role", "tool")
            .put("name", "terminal")
            .put(
                "arguments",
                JSONObject()
                    .put("auth", "secretAuth1")
                    .put("credential", "secretCred2")
                    .put("author", "Jan"),
            )
        val argSummary = buildOperationSteps(listOf(argRow)).single().argsSummary.orEmpty()
        assertTrue(argSummary.contains("auth=[REDACTED]"))
        assertTrue(argSummary.contains("credential=[REDACTED]"))
        assertTrue(argSummary.contains("author=Jan"))
        assertFalse(argSummary.contains("secretAuth1"))
        assertFalse(argSummary.contains("secretCred2"))
    }

    @Test fun profileHttpBridgeRefreshLiveAuthTreatsTimeoutCancellationAsTransientAndRethrowsPlainCancel() = kotlinx.coroutines.runBlocking {
        var throwTimeout = true
        val bridge = org.hermesmobile.app.data.ProfileHttpBridge(
            endpointProvider = { "https://localhost:8443" },
            pinProvider = { "sha256/test" },
            tokenProvider = { "tok_fresh" },
            pairedProvider = { true },
            hasTrustedDevice = { true },
            trustedDeviceProvider = { error("unused") },
            profileReadAuthority = { null },
            profileReadsEnabled = { true },
            ensureProfileAuth = {
                if (throwTimeout) {
                    kotlinx.coroutines.withTimeout(1L) { kotlinx.coroutines.delay(50L) }
                } else {
                    throw kotlinx.coroutines.CancellationException("scope cancelled")
                }
            },
            gatewayFactory = { _, _, _ -> error("unused") },
        )

        // TimeoutCancellationException from deviceGrant() budget must return TRANSIENT_ERROR, not cancel /live
        assertEquals(LiveAuthRefreshResult.TRANSIENT_ERROR, bridge.refreshLiveAuth())

        // Genuine CancellationException must still propagate
        throwTimeout = false
        var caughtCancel = false
        try {
            bridge.refreshLiveAuth()
        } catch (_: kotlinx.coroutines.CancellationException) {
            caughtCancel = true
        }
        assertTrue("Expected plain CancellationException to propagate", caughtCancel)
    }
}
