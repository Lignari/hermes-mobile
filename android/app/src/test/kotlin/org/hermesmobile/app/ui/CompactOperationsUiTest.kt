package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import java.time.Instant
import java.time.ZoneOffset
import org.hermesmobile.app.data.ChatOperationStep
import org.hermesmobile.app.data.MobileViewOwner
import org.hermesmobile.app.data.MobileViewWindow
import org.hermesmobile.app.data.OperationGroupState
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ViewDisplayKey
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.hermesmobile.app.ui.screens.buildOperationSteps
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h891dp")
class CompactOperationsUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: ActivityController<ComponentActivity>
    private val key = ProfileConversationKey(ProfileReadAuthority("fixture", 1), "p1", "s1")
    private val owner = MobileViewOwner("inst-1", "prof-1", 1L)
    private val displayKey = ViewDisplayKey("s1", "fixture", "p1", owner)

    @Before
    fun start() {
        AppLanguageRegistry.current = AppLanguage.EN_UK
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
    }

    @After
    fun close() {
        controller.pause().stop().destroy()
        AppLanguageRegistry.current = AppLanguage.EN_UK
    }

    private fun windowWith(rows: List<JSONObject>) = MobileViewWindow(
        rows = rows,
        revision = "abc",
        hasMore = false,
        cursor = null,
        upperBound = "head-abc",
        execution = JSONObject().put("state", "idle"),
        browsingOlder = false,
    )

    private fun mountChat(
        chatState: androidx.compose.runtime.State<ProfileChat>,
        onLoadOperationGroup: (String, String, String, Boolean) -> Unit = { _, _, _, _ -> },
    ) {
        controller.get().setContent {
            val chat = chatState.value
            ProvideAppLanguage(AppLanguage.EN_UK) {
                MaterialTheme(
                    colorScheme = hermesColorScheme(light = false),
                    typography = hermesTypography(),
                    shapes = hermesShapes(),
                ) {
                    Column {
                        ProfileChatBody(
                            state = ProfileReadState(enabled = true, writesEnabled = true, chat = chat),
                            chat = chat,
                            light = false,
                            onOlder = {},
                            onDraftChange = {},
                            onSend = {},
                            onEnqueue = {},
                            onCheckReceipt = {},
                            onDeleteQueued = {},
                            onForceSendQueued = {},
                            onDecideApproval = { _, _ -> },
                            onRespondClarify = { _, _ -> },
                            onInterrupt = {},
                            onPickImage = {},
                            onTakePhoto = {},
                            onPickDocument = {},
                            onClearAttachment = {},
                            onRetryShare = {},
                            onPreviewAttachment = {},
                            onLoadReplyImage = { _, _ -> null },
                            onPeekCachedReplyMedia = { _, _ -> null },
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
                            onLoadOperationGroup = onLoadOperationGroup,
                        )
                    }
                }
            }
        }
    }

    @Test
    fun timelineFormattingProducesHmsRangesAndDurations() {
        val zone = ZoneOffset.UTC
        val t1 = Instant.parse("2026-12-31T14:40:05Z")
        val t2 = Instant.parse("2026-12-31T14:43:22Z")

        assertEquals("14:40:05", ChatTimelineFormatting.formatTimeHms(t1, zone))
        assertEquals("14:40–14:43", ChatTimelineFormatting.formatTimeRangeHm(t1.epochSecond, t2.epochSecond, zone))
        assertEquals("14:40", ChatTimelineFormatting.formatTimeRangeHm(t1.epochSecond, t1.plusSeconds(20).epochSecond, zone))

        assertEquals("450ms", ChatTimelineFormatting.formatDurationShort(1000.0, 1000.45, zone))
        assertEquals("1.4s", ChatTimelineFormatting.formatDurationShort(1000.0, 1001.4, zone))
        assertEquals("2m 5s", ChatTimelineFormatting.formatDurationShort(1000.0, 1125.0, zone))
        assertNull(ChatTimelineFormatting.formatDurationShort(1005.0, 1000.0, zone))
    }

    @Test
    fun historicalToolStepsExtractAndRenderTimestamp() {
        val zone = ZoneOffset.UTC
        val ts = Instant.parse("2026-12-31T14:41:09Z").epochSecond
        val toolRow = JSONObject()
            .put("row_id", 10)
            .put("role", "tool")
            .put("name", "terminal")
            .put("context", "ok")
            .put("timestamp", ts)

        val steps = buildOperationSteps(listOf(toolRow), zone)
        assertEquals(1, steps.size)
        assertEquals("14:41:09", steps[0].timestamp)

        val chatState = mutableStateOf(
            ProfileChat(
                key = key,
                title = "Alpha",
                opening = 1L,
                loading = false,
                window = windowWith(listOf(toolRow)),
            ),
        )
        mountChat(chatState)
        compose.waitForIdle()
        compose.onNodeWithTag("OperationsCollapsedToggle").assertIsDisplayed().performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("OperationStepTimestamp_0").assertIsDisplayed()
    }

    @Test
    fun compactOperationGroupLoadsOnlyOnTapAndSupportsPagination() {
        val groupRow = JSONObject()
            .put("row_id", "opgrp-10-99")
            .put("role", "tool")
            .put("name", "terminal")
            .put("context", "")
            .put("display_kind", "operation_group")
            .put(
                "display_metadata",
                JSONObject()
                    .put("operation_group", true)
                    .put("operation_count", 45)
                    .put("failed_count", 0)
                    .put("from_row_id", "10")
                    .put("to_row_id", "99")
                    .put("first_timestamp", Instant.parse("2026-12-31T14:40:00Z").epochSecond)
                    .put("last_timestamp", Instant.parse("2026-12-31T14:43:00Z").epochSecond),
            )
        val replyRow = JSONObject()
            .put("row_id", 100)
            .put("role", "assistant")
            .put("text", "All done.")
            .put("timestamp", Instant.parse("2026-12-31T14:43:05Z").epochSecond)

        val calls = mutableListOf<List<Any>>()
        val chatState = mutableStateOf(
            ProfileChat(
                key = key,
                title = "Heavy",
                opening = 1L,
                loading = false,
                window = windowWith(listOf(groupRow, replyRow)),
            ),
        )
        mountChat(chatState) { groupKey, fromId, toId, append ->
            calls += listOf(groupKey, fromId, toId, append)
        }
        compose.waitForIdle()

        // Option 1A: zero network requests before the user taps the collapsed operations pill!
        assertTrue(calls.isEmpty())
        compose.onNodeWithTag("OperationsCollapsedToggle").assertIsDisplayed().performClick()
        compose.waitForIdle()

        assertEquals(1, calls.size)
        assertEquals(listOf("string:opgrp-10-99", "10", "99", false), calls[0])

        // Simulate loaded first page (30 of 45) with timestamp & hasMore = true
        chatState.value = chatState.value.copy(
            operationGroups = mapOf(
                "string:opgrp-10-99" to OperationGroupState(
                    steps = listOf(
                        ChatOperationStep(
                            id = "10",
                            toolName = "terminal",
                            status = "completed",
                            argsSummary = "command=pytest",
                            resultPreview = "passed",
                            timestamp = "14:40:12",
                        ),
                    ),
                    total = 45,
                    hasMore = true,
                    loading = false,
                ),
            ),
        )
        compose.waitForIdle()

        compose.onNodeWithTag("OperationStepTimestamp_0").assertIsDisplayed().assertTextContains("14:40:12")
        compose.onNodeWithTag("LoadMoreOperationsButton").assertIsDisplayed().performClick()
        compose.waitForIdle()

        assertEquals(2, calls.size)
        assertEquals(listOf("string:opgrp-10-99", "10", "99", true), calls[1])
    }

    @Test
    fun liveOperationsRenderTimestampAndDuration() {
        val chatState = mutableStateOf(
            ProfileChat(
                key = key,
                title = "Live",
                opening = 1L,
                loading = false,
                executionState = "running",
                activeTool = "terminal",
                liveOperations = listOf(
                    ChatOperationStep(
                        id = "live-1",
                        toolName = "terminal",
                        status = "completed",
                        timestamp = "14:42:05",
                        durationLabel = "1.4s",
                    ),
                ),
            ),
        )
        mountChat(chatState)
        compose.waitForIdle()

        compose.onNodeWithTag("LiveOperationsToggle").assertIsDisplayed().performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("OperationStepTimestamp_0")
            .assertIsDisplayed()
            .assertTextContains("14:42:05 · 1.4s")
    }
}
