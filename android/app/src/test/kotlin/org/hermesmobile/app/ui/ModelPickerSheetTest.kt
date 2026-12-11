package org.hermesmobile.app.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.hasTestTag
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.MobileViewOwner
import org.hermesmobile.app.data.MobileViewWindow
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileModelProvider
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ProfileSessionControls
import org.hermesmobile.app.data.ProfileSuggestedModel
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ModelPickerSheetTest {
    @get:Rule
    val compose = createEmptyComposeRule()
    private var controller: ActivityController<ComponentActivity>? = null

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        controller = null
    }

    @Test
    fun providerFilterChipsCuratedDesktopModelsAddAndUseAndForceRefresh() {
        val pc = ProfileReadAuthority("bind-mp", 1L)
        val pref = "lp-mp-1"
        val key = ProfileConversationKey(pc, pref, "sess-mp")
        val window = MobileViewWindow(
            rows = listOf(JSONObject().put("id", 1).put("role", "assistant").put("text", "Ready")),
            revision = "1",
            upperBound = "1",
            cursor = null,
            hasMore = false,
            execution = JSONObject().put("state", "idle"),
        )
        val controls = ProfileSessionControls(
            model = "gpt-6.2-astra",
            provider = "openai-codex",
            reasoningEffort = "",
            visibleModels = listOf(
                "openai-codex::gpt-6.2-astra",
                "anthropic::claude-fable-5-2",
            ),
            hiddenProviders = listOf("xai"),
            desktopVisibleCustomized = true,
            suggestedModels = listOf(ProfileSuggestedModel("gpt-6.2-sol", "openai-codex")),
            providers = listOf(
                ProfileModelProvider("openai-codex", "OpenAI Codex", isCurrent = true, models = listOf("gpt-6.2-astra", "gpt-6.2-sol")),
                ProfileModelProvider("anthropic", "Anthropic", isCurrent = false, models = listOf("claude-fable-5-2", "claude-opus-5")),
                ProfileModelProvider("ollama-local", "Ollama", isCurrent = false, models = listOf("qwen3:4b")),
            ),
        )
        val chat = ProfileChat(
            key = key,
            title = "Model Picker Test",
            opening = 1L,
            window = window,
            owner = MobileViewOwner("i", "p", 1L),
            loading = false,
            liveReady = true,
            controls = controls,
        )
        val readState = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile(pref, "Default")),
            inventory = mapOf(pref to ProfileInventory(listOf(ProfileConversation(key, JSONObject().put("session_id", "sess-mp").put("title", "Model Picker Test"))), null, false, 1)),
            chat = chat,
        )

        var pinnedState by mutableStateOf<List<String>>(emptyList())
        var hiddenState by mutableStateOf<Set<String>>(emptySet())
        val selectedUpdates = mutableListOf<Pair<String?, String?>>()
        val addedCalls = mutableListOf<Pair<String, String>>()
        val removedCalls = mutableListOf<Pair<String, String>>()
        var forceRefreshCount = 0

        val actCtrl = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = actCtrl
        AppLanguageRegistry.current = AppLanguage.PL

        actCtrl.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    Column {
                        ProfileChatBody(
                            state = readState,
                            chat = chat,
                            light = false,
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
                            onForceRefreshControls = { forceRefreshCount += 1 },
                            onUpdateControls = { m, p, _, _ -> selectedUpdates += (p to m) },
                            pinnedModels = pinnedState,
                            hiddenDesktopModels = hiddenState,
                            onAddSelectedModel = { p, m ->
                                addedCalls += (p to m)
                                val k = "$p::$m"
                                hiddenState = hiddenState - k
                                if (k !in controls.visibleModels && k !in pinnedState) {
                                    pinnedState = pinnedState + k
                                }
                            },
                            onRemoveSelectedModel = { p, m ->
                                removedCalls += (p to m)
                                val k = "$p::$m"
                                pinnedState = pinnedState.filterNot { it == k }
                                if (k in controls.visibleModels) {
                                    hiddenState = hiddenState + k
                                }
                            },
                        )
                    }
                }
            }
        }
        compose.waitForIdle()

        // 1. Open controls sheet: curated Desktop models shown by default, Ollama hidden until filtered/expanded
        compose.onNodeWithTag("SessionControlsPill").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("SessionControlsSheet").assertIsDisplayed()
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("RefreshModelsButton"))
        compose.onNodeWithTag("RefreshModelsButton").performClick()
        compose.waitForIdle()
        assertEquals(1, forceRefreshCount)

        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("SelectedModelRow_openai-codex_gpt-6.2-astra"))
        compose.onNodeWithTag("SelectedModelRow_openai-codex_gpt-6.2-astra").assertIsDisplayed()
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("SelectedModelRow_anthropic_claude-fable-5-2"))
        compose.onNodeWithTag("SelectedModelRow_anthropic_claude-fable-5-2").assertIsDisplayed()
        assertTrue(compose.onAllNodesWithTag("CatalogModelRow_ollama-local_qwen3:4b").fetchSemanticsNodes().isEmpty())

        // 2. Tap Ollama provider chip -> reveals qwen3:4b immediately for one-tap add & use
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("ModelProviderFilterRow"))
        compose.onNodeWithTag("ModelProviderFilterRow")
            .performScrollToNode(hasTestTag("ProviderFilterChip_ollama-local"))
        compose.onNodeWithTag("ProviderFilterChip_ollama-local").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("CatalogModelRow_ollama-local_qwen3:4b"))
        compose.onNodeWithTag("CatalogModelRow_ollama-local_qwen3:4b").assertIsDisplayed()

        // Tapping catalog model row BOTH adds to selected list AND switches session model
        compose.onNodeWithTag("CatalogModelRow_ollama-local_qwen3:4b").performClick()
        compose.waitForIdle()
        assertEquals(listOf("ollama-local" to "qwen3:4b"), addedCalls)
        assertEquals(listOf("ollama-local" to "qwen3:4b"), selectedUpdates)
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("SelectedModelRow_ollama-local_qwen3:4b"))
        compose.onNodeWithTag("SelectedModelRow_ollama-local_qwen3:4b").assertIsDisplayed()

        // 3. Switch to Anthropic chip -> "+" adds claude-opus-5 to list WITHOUT switching active model
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("ModelProviderFilterRow"))
        compose.onNodeWithTag("ModelProviderFilterRow")
            .performScrollToNode(hasTestTag("ProviderFilterChip_anthropic"))
        compose.onNodeWithTag("ProviderFilterChip_anthropic").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("CatalogToggleModel_anthropic_claude-opus-5"))
        compose.onNodeWithTag("CatalogToggleModel_anthropic_claude-opus-5").performClick()
        compose.waitForIdle()
        assertEquals(listOf("ollama-local" to "qwen3:4b", "anthropic" to "claude-opus-5"), addedCalls)
        assertEquals(1, selectedUpdates.size)

        // 4. Tapping star on Desktop-inherited claude-fable-5-2 removes it via hiddenDesktopModels
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("ToggleSelectedModel_anthropic_claude-fable-5-2"))
        compose.onNodeWithTag("ToggleSelectedModel_anthropic_claude-fable-5-2").performClick()
        compose.waitForIdle()
        assertEquals(listOf("anthropic" to "claude-fable-5-2"), removedCalls)
        assertTrue("anthropic::claude-fable-5-2" in hiddenState)
    }

    @Test
    fun syncedVisibilityUsesCanonicalPcListAndAtomicSelectAndAdd() {
        val pc = ProfileReadAuthority("bind-mp-sync", 1L)
        val pref = "lp-mp-sync"
        val key = ProfileConversationKey(pc, pref, "sess-mp-sync")
        val window = MobileViewWindow(
            rows = listOf(JSONObject().put("id", 1).put("role", "assistant").put("text", "Ready")),
            revision = "1",
            upperBound = "1",
            cursor = null,
            hasMore = false,
            execution = JSONObject().put("state", "idle"),
        )
        val controls = ProfileSessionControls(
            model = "gpt-6.2-astra",
            provider = "openai-codex",
            visibleModels = listOf("openai-codex::gpt-6.2-astra"),
            desktopVisibleCustomized = true,
            visibleModelsSync = true,
            providers = listOf(
                ProfileModelProvider("openai-codex", "OpenAI Codex", isCurrent = true, models = listOf("gpt-6.2-astra", "gpt-6.2-sol")),
                ProfileModelProvider("ollama-local", "Ollama", isCurrent = false, models = listOf("qwen3:4b")),
            ),
        )
        val chat = ProfileChat(
            key = key,
            title = "Synced Model Picker",
            opening = 1L,
            window = window,
            owner = MobileViewOwner("i", "p", 1L),
            loading = false,
            liveReady = true,
            controls = controls,
        )
        val readState = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile(pref, "Default")),
            inventory = mapOf(pref to ProfileInventory(listOf(ProfileConversation(key, JSONObject().put("session_id", "sess-mp-sync").put("title", "Synced Model Picker"))), null, false, 1)),
            chat = chat,
        )

        val atomicCalls = mutableListOf<Pair<String, String>>()
        val actCtrl = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = actCtrl
        AppLanguageRegistry.current = AppLanguage.PL

        actCtrl.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
                MaterialTheme {
                    Column {
                        ProfileChatBody(
                            state = readState,
                            chat = chat,
                            light = false,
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
                            // Stale local pin/hide must be ignored when visibleModelsSync == true
                            pinnedModels = listOf("openai-codex::gpt-6.2-sol"),
                            hiddenDesktopModels = setOf("openai-codex::gpt-6.2-astra"),
                            onSelectAndAddModel = { p, m -> atomicCalls += (p to m) },
                        )
                    }
                }
            }
        }
        compose.waitForIdle()

        compose.onNodeWithTag("SessionControlsPill").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("SelectedModelRow_openai-codex_gpt-6.2-astra"))
        compose.onNodeWithTag("SelectedModelRow_openai-codex_gpt-6.2-astra").assertIsDisplayed()
        assertTrue(compose.onAllNodesWithTag("SelectedModelRow_openai-codex_gpt-6.2-sol").fetchSemanticsNodes().isEmpty())

        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("ModelProviderFilterRow"))
        compose.onNodeWithTag("ModelProviderFilterRow")
            .performScrollToNode(hasTestTag("ProviderFilterChip_ollama-local"))
        compose.onNodeWithTag("ProviderFilterChip_ollama-local").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("SessionControlsList")
            .performScrollToNode(hasTestTag("CatalogModelRow_ollama-local_qwen3:4b"))
        compose.onNodeWithTag("CatalogModelRow_ollama-local_qwen3:4b").performClick()
        compose.waitForIdle()
        assertEquals(listOf("ollama-local" to "qwen3:4b"), atomicCalls)
    }

    @Test
    fun uiPreferencesScopesModelListsRejectsUnsafeCharsAndKeepsNewest64() {
        val actCtrl = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = actCtrl
        val prefs = UiPreferences(actCtrl.get())
        prefs.clearAllModelPrefs()

        prefs.addSelectedModel("openai-codex", "gpt-6.2-astra", scopeKey = "pcA|prof1")
        prefs.addSelectedModel("anthropic", "claude-opus-5", scopeKey = "pcB|prof2")
        assertEquals(listOf("openai-codex::gpt-6.2-astra"), prefs.pinnedModelsFor("pcA|prof1"))
        assertEquals(listOf("anthropic::claude-opus-5"), prefs.pinnedModelsFor("pcB|prof2"))

        // Rejects unsafe newline / "::" in model id
        prefs.addSelectedModel("openai-codex", "bad\nmodel", scopeKey = "pcA|prof1")
        prefs.addSelectedModel("openai-codex", "bad::model", scopeKey = "pcA|prof1")
        assertEquals(listOf("openai-codex::gpt-6.2-astra"), prefs.pinnedModelsFor("pcA|prof1"))

        // Keeps newest 64 items instead of dropping newly added item
        for (i in 1..70) {
            prefs.addSelectedModel("p", "m$i", scopeKey = "capScope")
        }
        val capped = prefs.pinnedModelsFor("capScope")
        assertEquals(64, capped.size)
        assertEquals("p::m70", capped.first())

        prefs.clearAllModelPrefs()
        assertTrue(prefs.pinnedModelsFor("pcA|prof1").isEmpty())
        assertTrue(prefs.pinnedModelsFor("pcB|prof2").isEmpty())
    }
}
