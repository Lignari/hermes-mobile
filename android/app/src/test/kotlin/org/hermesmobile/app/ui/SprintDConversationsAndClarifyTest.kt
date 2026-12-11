package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTouchInput
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfilePendingClarify
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.ui.screens.ProfileChatBody

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class SprintDConversationsAndClarifyTest {
    @get:Rule val compose = createEmptyComposeRule()

    private val auth = ProfileReadAuthority("fixture", 1)
    private val keyAlpha = ProfileConversationKey(auth, "opaque-1", "sess-alpha")
    private val keyBeta = ProfileConversationKey(auth, "opaque-1", "sess-beta")
    private val keyOther = ProfileConversationKey(auth, "opaque-2", "sess-other")

    private fun row(
        key: ProfileConversationKey,
        title: String,
        projectName: String? = null,
        pinned: Boolean = false,
    ): ProfileConversation {
        val meta = JSONObject()
            .put("session_id", key.sessionId)
            .put("title", title)
            .put("pinned", pinned)
        if (projectName != null) meta.put("project_name", projectName)
        return ProfileConversation(key, meta)
    }

    private var state by mutableStateOf(
        ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile("opaque-1", "Praca"), LocalProfile("opaque-2", "Dom")),
            inventory = mapOf(
                "opaque-1" to ProfileInventory(
                    rows = listOf(
                        row(keyAlpha, "Wątek Alfa", projectName = "Hermes"),
                        row(keyBeta, "Wątek Beta", projectName = "Sklep"),
                    ),
                    cursor = null,
                    partial = false,
                ),
                "opaque-2" to ProfileInventory(
                    rows = listOf(row(keyOther, "Wątek Domowy")),
                    cursor = null,
                    partial = false,
                ),
            ),
        ),
    )

    private var lastPin: Pair<ProfileConversationKey, Boolean>? = null
    private var lastRename: Pair<ProfileConversationKey, String>? = null
    private var lastClarify: Pair<String, String>? = null
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>

    @Before
    fun mount() {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            MaterialTheme {
                Column {
                    ProfileConversationPages(
                        state = state,
                        light = true,
                        onSettings = {},
                        onRefresh = {},
                        onMore = {},
                        onOpen = { key ->
                            state = state.copy(chat = ProfileChat(key, "Wątek Alfa", 1L, loading = false))
                            true
                        },
                        onClose = { state = state.copy(chat = null) },
                        onRetry = {},
                        onOlder = {},
                        onRespondClarify = { clarify, answer ->
                            lastClarify = clarify.requestId to answer
                        },
                        onPinConversation = { key, pinned ->
                            lastPin = key to pinned
                        },
                        onRenameConversation = { key, title ->
                            lastRename = key to title
                        },
                    )
                }
            }
        }
    }

    @After
    fun tearDown() {
        if (::controller.isInitialized) controller.pause().stop().destroy()
    }

    @Test
    fun clarifyCardRendersOptionsAndSubmitsAnswer() {
        val clarify = ProfilePendingClarify(
            requestId = "clarify-42",
            sessionId = keyAlpha.sessionId,
            executionGeneration = 7L,
            question = "Którą gałąź wdrożyć?",
            options = listOf("main", "release"),
        )
        state = state.copy(
            chat = ProfileChat(
                key = keyAlpha,
                title = "Wątek Alfa",
                opening = 1L,
                loading = false,
                pendingClarifies = listOf(clarify),
            ),
        )
        compose.onNodeWithTag("profileClarifyCard").assertIsDisplayed()
        compose.onNodeWithText("Którą gałąź wdrożyć?").assertIsDisplayed()
        compose.onNodeWithText("release").performClick()
        compose.onNodeWithTag("profileClarifySubmit").performClick()
        assertEquals("clarify-42" to "release", lastClarify)
    }

    @Test
    fun safeLongPressMenuExposesOnlyPinAndRenameNeverArchiveOrDelete() {
        compose.onNodeWithText("Wątek Alfa").performTouchInput { longClick() }
        compose.onNodeWithTag("SafeConversationActionsDialog").assertIsDisplayed()
        compose.onNodeWithTag("ActionPinConversation").assertIsDisplayed()
        compose.onNodeWithTag("ActionRenameConversation").assertIsDisplayed()
        compose.onAllNodesWithText("Archiwizuj", substring = true).assertCountEquals(0)
        compose.onAllNodesWithText("Usuń", substring = true).assertCountEquals(0)

        compose.onNodeWithTag("ActionPinConversation").performClick()
        assertEquals(keyAlpha to true, lastPin)

        compose.onNodeWithText("Wątek Alfa").performTouchInput { longClick() }
        compose.onNodeWithTag("ActionRenameConversation").performClick()
        compose.onNodeWithTag("RenameConversationInput").performTextClearance()
        compose.onNodeWithTag("RenameConversationInput").performTextInput("Nowa Nazwa")
        compose.onNodeWithTag("RenameConversationSave").performClick()
        assertEquals(keyAlpha to "Nowa Nazwa", lastRename)
    }

    @Test
    fun projectFilterAppearsForSelectedProfileAndFiltersRows() {
        compose.onNodeWithTag("ProfileChip_opaque-1").performClick()
        compose.onNodeWithTag("ProjectFilterRow").assertIsDisplayed()
        compose.onNodeWithText("Wątek Alfa").assertIsDisplayed()
        compose.onNodeWithText("Wątek Beta").assertIsDisplayed()

        compose.onAllNodesWithText("Hermes")[0].performClick()
        compose.onNodeWithText("Wątek Alfa").assertIsDisplayed()
        compose.onAllNodesWithText("Wątek Beta").assertCountEquals(0)
    }

    @Test
    fun clarifyOptionsStackVertically() {
        val key = ProfileConversationKey(auth, "prof_work", "s1")
        val clarify = ProfilePendingClarify(
            requestId = "clr-vert-1",
            sessionId = "s1",
            executionGeneration = 1L,
            question = "Wybierz kierunek:",
            options = listOf("Opcja pierwsza z długim opisem", "Opcja druga poniżej"),
        )
        controller.get().setContent {
            val chat = ProfileChat(
                key = key,
                title = "Test",
                opening = 1L,
                loading = false,
                draft = "",
                pendingClarifies = listOf(clarify),
            )
            MaterialTheme {
                Column {
                    ProfileChatBody(
                        state = ProfileReadState(enabled = true, writesEnabled = true, chat = chat),
                        chat = chat,
                        light = true,
                        onOlder = {},
                        onDraftChange = {},
                        onSend = {},
                        onCheckReceipt = {},
                        onDeleteQueued = {},
                        onForceSendQueued = {},
                        onDecideApproval = { _, _ -> },
                        onRespondClarify = { _, _ -> },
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

        compose.onNodeWithTag("profileClarifyOptions").assertIsDisplayed()
        val b0 = compose.onNodeWithTag("profileClarifyOption_0").fetchSemanticsNode().boundsInRoot
        val b1 = compose.onNodeWithTag("profileClarifyOption_1").fetchSemanticsNode().boundsInRoot
        assertTrue("Expected option 1 below option 0: b0=$b0 b1=$b1", b1.top >= b0.bottom)
    }

    @Test
    fun slashSkillsPickerFiltersAndInsertsSelectedSkill() {
        assertEquals(0 to "", org.hermesmobile.app.ui.screens.extractSlashSkillQuery("/"))
        assertEquals(0 to "vid", org.hermesmobile.app.ui.screens.extractSlashSkillQuery("/vid"))
        assertEquals(8 to "cod", org.hermesmobile.app.ui.screens.extractSlashSkillQuery("sprawdź /cod"))
        assertEquals(null, org.hermesmobile.app.ui.screens.extractSlashSkillQuery("/video done"))
        assertEquals(null, org.hermesmobile.app.ui.screens.extractSlashSkillQuery("https://example.com"))

        val skills = listOf(
            org.hermesmobile.app.data.ProfileSkillItem("/video-gen", "video-gen", "Generowanie wideo", "local", 5),
            org.hermesmobile.app.data.ProfileSkillItem("/code-review", "code-review", "Przegląd kodu", "bundled", 1),
        )
        assertEquals(listOf("video-gen"), org.hermesmobile.app.ui.screens.filterProfileSkills(skills, "vid").map { it.name })

        val key = ProfileConversationKey(auth, "prof_work", "s1")
        var draftState by mutableStateOf("/")
        controller.get().setContent {
            val chat = ProfileChat(
                key = key,
                title = "Test",
                opening = 1L,
                loading = false,
                draft = draftState,
                skills = skills,
                skillsLoaded = true,
            )
            MaterialTheme {
                Column {
                    ProfileChatBody(
                        state = ProfileReadState(enabled = true, writesEnabled = true, chat = chat),
                        chat = chat,
                        light = true,
                        onOlder = {},
                        onDraftChange = { draftState = it },
                        onSend = {},
                        onCheckReceipt = {},
                        onDeleteQueued = {},
                        onForceSendQueued = {},
                        onDecideApproval = { _, _ -> },
                        onRespondClarify = { _, _ -> },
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

        compose.onNodeWithTag("SlashSkillsPicker").assertIsDisplayed()
        compose.onNodeWithTag("SlashSkillItem_video-gen").assertIsDisplayed().performClick()
        compose.waitForIdle()
        assertEquals("/video-gen ", draftState)
        compose.onNodeWithTag("SlashSkillsPicker").assertDoesNotExist()
    }

    @Test
    fun replyImagesAndVideosUseWhatsAppStyleOnDemandDownload() {
        val imgId = "rm_11111111111111111111111111111111"
        val vidId = "rm_22222222222222222222222222222222"
        val png1x1 = byteArrayOf(
            0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
            0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
            0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
            0x08, 0x06, 0x00, 0x00, 0x00, 0x1F, 0x15, 0xC4.toByte(),
            0x89.toByte(), 0x00, 0x00, 0x00, 0x0A, 0x49, 0x44, 0x41,
            0x54, 0x78, 0x9C.toByte(), 0x63, 0x00, 0x01, 0x00, 0x00,
            0x05, 0x00, 0x01, 0x0D, 0x0A, 0x2D, 0xB4.toByte(), 0x00,
            0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44, 0xAE.toByte(),
            0x42, 0x60, 0x82.toByte(),
        )
        val mediaArr = org.json.JSONArray()
            .put(JSONObject().put("media_id", imgId).put("filename", "render.png").put("mime", "image/png").put("size", 2048).put("kind", "image"))
            .put(JSONObject().put("media_id", vidId).put("filename", "clip.mp4").put("mime", "video/mp4").put("size", 1048576).put("kind", "video"))
        val row = JSONObject()
            .put("row_id", 1)
            .put("role", "assistant")
            .put("text", "Gotowe multimedia")
            .put("display_metadata", JSONObject().put("reply_media", mediaArr))
        val window = org.hermesmobile.app.data.MobileViewWindow(
            rows = listOf(row),
            revision = "rev-1",
            hasMore = false,
            cursor = null,
            upperBound = "ub-1",
            execution = JSONObject(),
        )
        val key = ProfileConversationKey(auth, "prof_media", "s-media")
        val chat = ProfileChat(key = key, title = "Media", opening = 1L, loading = false, window = window)

        val fetchedIds = mutableListOf<String>()
        controller.get().setContent {
            MaterialTheme {
                Column {
                    ProfileChatBody(
                        state = ProfileReadState(enabled = true, writesEnabled = true, chat = chat),
                        chat = chat,
                        light = true,
                        onOlder = {},
                        onDraftChange = {},
                        onSend = {},
                        onCheckReceipt = {},
                        onDeleteQueued = {},
                        onForceSendQueued = {},
                        onDecideApproval = { _, _ -> },
                        onRespondClarify = { _, _ -> },
                        onInterrupt = {},
                        onPickImage = {},
                        onClearAttachment = {},
                        onPreviewAttachment = {},
                        onLoadReplyImage = { _, mid ->
                            fetchedIds += mid
                            if (mid == imgId) png1x1 else byteArrayOf(0, 0, 0, 24, 0x66, 0x74, 0x79, 0x70, 0x69, 0x73, 0x6F, 0x6D)
                        },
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
                    )
                }
            }
        }

        compose.waitForIdle()
        // Zero automatic network downloads on mount!
        assertEquals(emptyList<String>(), fetchedIds)
        compose.onNodeWithTag("ReplyImageDownloadCard").assertIsDisplayed()
        compose.onNodeWithTag("ReplyImageDownloadButton").assertIsDisplayed()
        compose.onNodeWithTag("ReplyVideoDownloadButton").assertIsDisplayed()

        // Clicking Download on image triggers exactly 1 fetch
        compose.onNodeWithTag("ReplyImageDownloadButton").performClick()
        compose.waitForIdle()
        assertEquals(listOf(imgId), fetchedIds)

        // Clicking Download on video triggers video fetch
        compose.onNodeWithTag("ReplyVideoDownloadButton").performClick()
        compose.waitForIdle()
        assertEquals(listOf(imgId, vidId), fetchedIds)
    }
}
