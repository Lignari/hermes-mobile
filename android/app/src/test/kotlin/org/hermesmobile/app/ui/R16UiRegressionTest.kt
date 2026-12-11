package org.hermesmobile.app.ui

import android.app.Application
import android.app.LocaleManager
import android.os.LocaleList
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.height
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.data.*
import org.hermesmobile.app.ui.components.CollapsibleSettingsCard
import org.hermesmobile.app.ui.screens.NewSessionDialog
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
class R16UiRegressionTest {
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
        controller.get().setContent { ProvideAppLanguage(AppLanguage.PL) { MaterialTheme { content() } } }
    }

    @Composable
    private fun Pages(
        phase: LiveVoicePhase = LiveVoicePhase.IDLE,
        clarify: (String) -> Unit = {},
        checkVoice: () -> Unit = {},
        checkSpeech: () -> Unit = {},
        insert: () -> Unit = {},
        delete: (String) -> Unit = {},
    ) {
        Column {
            ProfileConversationPages(
                state, light = true, onSettings = {}, onRefresh = {}, onMore = {},
                onOpen = { true }, onClose = {}, onRetry = {}, onOlder = {},
                onRespondClarify = { _, answer -> clarify(answer) }, liveVoicePhase = phase,
                onCheckVoiceDraftStatus = checkVoice, onCheckSpeechStatus = checkSpeech,
                onApplyVoiceDraft = insert, onDeleteQueued = delete,
            )
        }
    }

    @Test fun largeClarificationScrollsToLastOptionAndSubmitOnShortScreen() {
        val question = ProfilePendingClarify("q", "s1", 1L, "Pick one", (1..20).map { "Option $it" })
        state = state.copy(chat = chat.copy(pendingClarifies = listOf(question)))
        var answer = ""
        mount {
            CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, 2f)) {
                Column(Modifier.height(320.dp)) { Pages(clarify = { answer = it }) }
            }
        }
        compose.onNodeWithTag("profileClarifyOption_19").performScrollTo().assertIsDisplayed().performClick()
        compose.onNodeWithTag("profileClarifyInput").performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("profileClarifySubmit").performScrollTo().assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals("Option 20", answer) }
    }

    @Test fun createTitleRejects101CodePointsAndPreservesTypedValue() {
        var title by mutableStateOf("a".repeat(100) + "🙂")
        var accepted = ""
        mount {
            NewSessionDialog(state, profile, title, { title = it }, {}, { _, name -> accepted = name }, {})
        }
        compose.onNodeWithText("Utwórz rozmowę").assertIsNotEnabled()
        compose.onNode(hasSetTextAction()).assertTextContains(title)
        compose.runOnIdle { title = "a".repeat(99) + "🙂" }
        compose.onNodeWithText("Utwórz rozmowę").assertIsEnabled().performClick()
        compose.runOnIdle { assertEquals(title, accepted) }
    }

    @Test fun renameTitleChecks160CodePointsBeforeClosing() {
        state = state.copy(chat = null)
        mount { Pages() }
        compose.onNodeWithText("Alpha").performTouchInput { longClick() }
        compose.onNodeWithTag("ActionRenameConversation").performClick()
        val input = compose.onNodeWithTag("RenameConversationInput")
        input.performTextReplacement("a".repeat(161))
        compose.onNodeWithTag("RenameConversationSave").assertIsNotEnabled()
        input.performTextReplacement("a".repeat(159) + "🙂")
        compose.onNodeWithTag("RenameConversationSave").assertIsEnabled()
    }

    @Test fun systemAppLanguageOverridesPreferenceAndEmptyListUsesSavedLanguage() {
        val context = controller.get().applicationContext
        val manager = context.getSystemService(LocaleManager::class.java)
        val prefs = UiPreferences(context)
        val original = manager.applicationLocales
        try {
            prefs.appLanguage = AppLanguage.FR
            manager.applicationLocales = LocaleList.forLanguageTags("de")
            assertEquals(AppLanguage.DE, UiPreferences(context).appLanguage)
            applySystemAppLanguage(context, AppLanguage.EN_UK)
            assertEquals(AppLanguage.EN_UK, UiPreferences(context).appLanguage)
            manager.applicationLocales = LocaleList.getEmptyLocaleList()
            assertEquals(AppLanguage.FR, UiPreferences(context).appLanguage)
        } finally {
            manager.applicationLocales = original
            prefs.appLanguage = AppLanguage.PL
        }
    }

    @Test fun freshnessPanelAndActionFollowLanguage() {
        mount { ProvideAppLanguage(AppLanguage.EN_UK) { Pages() } }
        compose.onNodeWithContentDescription("Chat freshness: Unconfirmed").performClick()
        compose.onNodeWithText("Check connection").assertIsDisplayed()
        compose.onNodeWithText("Chat freshness has not been confirmed.").assertIsDisplayed()
    }

    @Test fun headerAndSwitchHaveIndependentAccessibleNamesAndActions() {
        var enabled by mutableStateOf(true)
        mount {
            CollapsibleSettingsCard("sync", "Background refresh", initiallyExpanded = false,
                switchChecked = enabled, onSwitchChange = { enabled = it }) {}
        }
        compose.onNodeWithTag("SettingsCard_sync").assertContentDescriptionEquals("Background refresh")
        compose.onNodeWithTag("SettingsSwitch_sync").assertContentDescriptionEquals("Background refresh")
            .assertIsOn().performClick().assertIsOff()
        compose.onNodeWithTag("SettingsCard_sync").assertHasClickAction()
    }

    @Test fun readOnlyNoticeDistinguishesLocalQueueRemovalInEveryLanguage() {
        val context = controller.get()
        val expected = mapOf(
            AppLanguage.PL to "lokalnej kolejki", AppLanguage.EN_UK to "local queue",
            AppLanguage.DE to "lokalen Warteschlange", AppLanguage.ES to "cola local",
            AppLanguage.FR to "file locale",
        )
        expected.forEach { (language, phrase) ->
            assertTrue(language.name, localizedContext(context, language).getString(R.string.read_only_notice).contains(phrase))
        }
        var deleted = ""
        state = state.copy(writesEnabled = false, queued = listOf(ProfileQueuedItem("q", "p1", "s1", "Hi", 1)))
        mount { Pages(delete = { deleted = it }) }
        compose.onNodeWithText("Tylko odczyt", substring = true).assertIsDisplayed()
        compose.onNodeWithText("× Usuń").assertIsEnabled().performClick()
        compose.runOnIdle { assertEquals("q", deleted) }
    }

    @Test fun operationCountInTimelineUsesPolishPluralRules() {
        fun window(n: Int) = MobileViewWindow(
            listOf(JSONObject().put("row_id", "tools").put("role", "tool").put("operation_count", n)),
            "revision", false, null, "1", JSONObject(),
        )
        state = state.copy(chat = chat.copy(window = window(1)))
        mount { Pages() }
        compose.onNodeWithText("Operacja na komputerze", substring = true).assertIsDisplayed()
        for ((count, form) in listOf(2 to "operacje", 5 to "operacji", 12 to "operacji", 22 to "operacje")) {
            compose.runOnIdle { state = state.copy(chat = chat.copy(window = window(count))) }
            compose.onNodeWithText("Wykonano $count $form na komputerze", substring = true).assertIsDisplayed()
        }
    }

    @Test fun shareInCannotDiscardAttachmentWhileDestinationBusy() {
        val file = AttachmentPolicy.validate("%PDF-1.7".toByteArray(), "application/pdf", "sample.pdf").getOrThrow()
        state = state.copy(writesEnabled = false)
        mount { ShareInTargetDialog(PendingShareIn("Caption", file), state, { _, _ -> }, {}) }
        compose.onNodeWithTag("ShareInRow_s1").performClick()
        val confirm = compose.onNodeWithTag("ShareInConfirmButton")
        confirm.assertIsNotEnabled()
        compose.runOnIdle { state = state.copy(writesEnabled = true, chat = chat.copy(uploadingAttachment = true)) }
        confirm.assertIsNotEnabled()
        compose.runOnIdle { state = state.copy(chat = chat.copy(sending = true)) }
        confirm.assertIsNotEnabled()
        compose.runOnIdle { state = state.copy(chat = chat) }
        confirm.assertIsEnabled()
    }

    @Test fun pausedLiveVoiceExposesBothTimeoutChecksAndRecoveredDraft() {
        var checks = 0
        var inserts = 0
        state = state.copy(chat = chat.copy(voiceDraft = ProfileVoiceDraftState("voice", "timeout")))
        mount { Pages(LiveVoicePhase.PAUSED, checkVoice = { checks++ }, checkSpeech = { checks++ }, insert = { inserts++ }) }
        compose.onNodeWithText("Sprawdź status").assertIsDisplayed().performClick()
        compose.runOnIdle { state = state.copy(chat = chat.copy(voiceDraft = ProfileVoiceDraftState("voice", "ready", "Hello"))) }
        compose.onNodeWithText("Wstaw do wiadomości").assertIsDisplayed().performClick()
        compose.runOnIdle { state = state.copy(chat = chat.copy(speech = ProfileSpeechState("speech", "msg", "timeout"))) }
        compose.onNodeWithText("Sprawdź status").assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(2, checks); assertEquals(1, inserts) }
    }
}
