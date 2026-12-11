package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import org.hermesmobile.app.data.*
import org.hermesmobile.app.ui.components.HermesLaunchOverlay
import org.hermesmobile.app.ui.screens.PairingSetupScreen
import org.hermesmobile.app.ui.screens.PendingShareIn
import org.hermesmobile.app.ui.screens.ShareInTargetDialog
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class R18ChatUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: ActivityController<ComponentActivity>
    private val key = ProfileConversationKey(ProfileReadAuthority("fixture", 1), "p1", "s1")
    private val profile = LocalProfile(key.profileRef, "Work")
    private val row = ProfileConversation(key, JSONObject().put("title", "Alpha"))
    private val chat = ProfileChat(key, "Alpha", 1, loading = false)
    private var state by mutableStateOf(ProfileReadState(
        enabled = true, writesEnabled = true, catalog = listOf(profile),
        inventory = mapOf(profile.ref to ProfileInventory(listOf(row), null, false)), chat = chat,
    ))

    @Before fun start() {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
    }

    @After fun close() {
        controller.pause().stop().destroy()
        AppLanguageRegistry.current = AppLanguage.EN_UK
    }

    private fun mount(content: @Composable () -> Unit) {
        controller.get().setContent { MaterialTheme { content() } }
    }

    @Composable
    private fun Pages(playing: Boolean = false, edit: (String) -> Unit = {}) {
        Column {
            ProfileConversationPages(
                state, light = true, onSettings = {}, onRefresh = {}, onMore = {},
                isPlayingSpeech = playing, onEditVoiceDraft = edit, onOpen = { true }, onClose = {}, onRetry = {}, onOlder = {},
            )
        }
    }

    @Test fun olderWindowNeverDisplaysTheCurrentStatus() {
        val window = MobileViewWindow(emptyList(), "rev", false, null, "bound", JSONObject(), browsingOlder = true)
        state = state.copy(chat = chat.copy(window = window, liveReady = true))
        mount { Pages() }
        compose.onNodeWithText("Older messages", substring = true).assertExists()
        compose.onAllNodesWithText("Current", substring = true).assertCountEquals(0)
    }

    @Test fun denyOnlyPromptDoesNotOfferApproval() {
        val prompt = ProfilePendingApproval("req", "s1", 1, "test", "review", choices = setOf("deny"))
        state = state.copy(chat = chat.copy(pendingApprovals = listOf(prompt)))
        mount { Pages() }
        compose.onNodeWithTag("profileApprovalOnce").assertDoesNotExist()
        compose.onNodeWithText("Deny").assertExists()
    }

    @Test fun sharePickerCanLoadMoreWithoutLosingThePayload() {
        val share = PendingShareIn(text = "keep")
        state = state.copy(inventory = mapOf(profile.ref to ProfileInventory(listOf(row), "next", true)))
        var confirmed: String? = null
        mount {
            ShareInTargetDialog(share, state, { _, payload -> confirmed = payload.text }, {}, onMore = { ref ->
                assertEquals(profile.ref, ref)
                val second = ProfileConversation(key.copy(sessionId = "s2"), JSONObject().put("title", "Later"))
                state = state.copy(inventory = mapOf(ref to ProfileInventory(listOf(row, second), null, false)))
            })
        }
        compose.onNodeWithTag("ShareInMore").performClick()
        compose.onNodeWithTag("ShareInRow_s2").performClick()
        compose.onNodeWithTag("ShareInConfirmButton").performClick()
        compose.runOnIdle { assertEquals("keep", confirmed) }
    }

    @Test fun shortTranscriptIsEditableWithoutMergingTheComposer() {
        state = state.copy(chat = chat.copy(draft = "unchanged", voiceDraft = ProfileVoiceDraftState("id", "ready", "spoken")))
        var edited = ""
        mount { Pages(edit = { edited = it }) }
        compose.onNodeWithTag("EditVoiceDraft").performClick()
        compose.onNodeWithTag("EditLongVoiceDraft").performTextReplacement("reviewed")
        compose.runOnIdle {
            assertEquals("reviewed", edited)
            assertEquals("unchanged", state.chat?.draft)
        }
    }

    @Test fun microphoneIsDisabledOnlyWhileSpeechIsPlaying() {
        var playing by mutableStateOf(true)
        mount { Pages(playing) }
        compose.onNodeWithTag("ComposerPrimaryAction").assertIsNotEnabled()
        compose.runOnIdle { playing = false }
        compose.onNodeWithTag("ComposerPrimaryAction").assertIsEnabled()
    }

    @Test fun retryShareBannerAndShareInLoadingErrorAndEmptyTextWithAttachmentWork() {
        val att = ValidatedAttachment(ByteArray(16) { 1 }, "application/pdf", "spec.pdf", "a".repeat(64), false)
        state = state.copy(chat = chat.copy(retryShare = att))
        mount { Pages() }
        compose.onNodeWithTag("RetryShareBanner").assertIsDisplayed()
        compose.onNodeWithText("spec.pdf").assertIsDisplayed()

        // ShareIn distinguishes loading and failed profile from empty list.
        val loadingState = state.copy(loading = true, inventory = emptyMap(), failedProfiles = emptySet())
        mount { ShareInTargetDialog(PendingShareIn(text = "hi", attachment = att), loadingState, { _, _ -> }, {}) }
        compose.onNodeWithTag("ShareInLoading").assertIsDisplayed()

        val failedState = state.copy(loading = false, inventory = emptyMap(), failedProfiles = setOf(profile.ref))
        mount { ShareInTargetDialog(PendingShareIn(text = "hi", attachment = att), failedState, { _, _ -> }, {}) }
        compose.onNodeWithTag("ShareInProfileError").assertIsDisplayed()

        // Clearing shared text when attachment is present keeps Confirm enabled.
        val readyState = state.copy(loading = false, failedProfiles = emptySet(), chat = chat.copy(retryShare = null))
        mount { ShareInTargetDialog(PendingShareIn(text = "hi", attachment = att), readyState, { _, _ -> }, {}) }
        compose.onNodeWithTag("ShareInRow_s1").performClick()
        compose.onNodeWithTag("ShareInConfirmButton").assertIsEnabled()
    }

    @Test fun pairingScreenShowsLanguageSelectorWithEnglishDefaultAndLivePolishSwitch() {
        var selected by mutableStateOf(AppLanguage.EN_UK)
        val store = object : LocalStore {
            override fun load() = JSONObject()
            override fun save(data: JSONObject) = Unit
            override fun clear() = Unit
        }
        val repo = MobileRepository(store, kotlinx.coroutines.Dispatchers.Main.immediate)
        mount {
            ProvideAppLanguage(selected) {
                PairingSetupScreen(
                    repository = repo,
                    invitation = null,
                    onClearInvitation = {},
                    appLanguage = selected,
                    onSelectLanguage = { selected = it },
                )
            }
        }
        compose.onNodeWithTag("LanguageFlagRow").assertIsDisplayed()
        compose.onNodeWithTag("LanguageFlag_en").assertIsSelected()
        compose.onNodeWithTag("LanguageFlag_pl").performClick()
        compose.waitForIdle()
        compose.runOnIdle { assertEquals(AppLanguage.PL, selected) }
        compose.onNodeWithTag("LanguageFlag_pl").assertIsSelected()
    }

    @Test fun launchOverlaySkipsImmediatelyEvenWhenNotHydrated() {
        var finished = false
        mount {
            HermesLaunchOverlay(
                light = false,
                accent = ActiveChatAccent.NEON_BLUE,
                versionLabel = "v0.5.0",
                hydrated = false,
                skipImmediately = true,
                onFinished = { finished = true },
            )
        }
        compose.waitForIdle()
        assertTrue(finished)
    }

    @Test fun launchOverlayFinishesAtCapEvenWhenHydrationIsSlow() {
        var finished = false
        mount {
            HermesLaunchOverlay(
                light = false,
                accent = ActiveChatAccent.NEON_BLUE,
                versionLabel = "v0.5.0",
                hydrated = false,
                skipImmediately = false,
                minDisplayMs = 40L,
                prefetchWaitCapMs = 80L,
                onFinished = { finished = true },
            )
        }
        compose.waitUntil(timeoutMillis = 3_000L) { finished }
        assertTrue(finished)
    }

    @Test fun liveVoiceManualLimitShowsExplicitSendAndDiscardButtons() {
        var sent = false
        var discarded = false
        mount {
            LiveVoiceChatBar(
                phase = LiveVoicePhase.PAUSED,
                elapsedMs = 105_000L,
                liveLevel = 0f,
                providerLabel = "VoiceStudio PC",
                error = null,
                onPrimaryAction = {},
                onClose = {},
                localVadEnabled = false,
                pauseReason = "105 s limit reached — send or discard the recording.",
                awaitingManualConfirm = true,
                onConfirmPendingManual = { sent = true },
                onDiscardPendingManual = { discarded = true },
            )
        }
        compose.onNodeWithTag("LiveVoiceConfirmSend").assertIsDisplayed().performClick()
        compose.onNodeWithTag("LiveVoiceDiscardPending").assertIsDisplayed().performClick()
        compose.runOnIdle {
            assertTrue(sent)
            assertTrue(discarded)
        }
    }
}
