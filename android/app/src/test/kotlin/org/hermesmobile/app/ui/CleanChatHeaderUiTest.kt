package org.hermesmobile.app.ui

import android.app.Application
import android.os.SystemClock
import android.view.KeyEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.Modifier
import androidx.compose.ui.MotionDurationScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertWidthIsAtLeast
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.android.controller.ActivityController
import org.robolectric.android.internal.LocalUiController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.ZoneId
import java.time.ZonedDateTime

/** Exercises the actual Compose component with synthetic labels and callback counters only. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, manifest = Config.NONE, qualifiers = "w360dp-h640dp-xhdpi")
class CleanChatHeaderUiTest {
    // Compose's test recomposer uses the effect context instead of the device animator setting.
    private var requestedDurationScale = 1f
    private val motionDuration = object : MotionDurationScale {
        override val scaleFactor: Float get() = requestedDurationScale
    }

    @OptIn(ExperimentalTestApi::class)
    @get:Rule val compose = createEmptyComposeRule(effectContext = motionDuration)
    private lateinit var controller: ActivityController<ComponentActivity>
    private val events = mutableListOf<String>()
    private var currentPresentation by mutableStateOf(ChatFreshnessPresentation(ChatFreshnessTone.CACHED, "Nie potwierdzono aktualności."))

    @After fun close() {
        if (::controller.isInitialized) controller.pause().stop().destroy()
    }

    @Test fun openingFreshnessOnlyDisclosesDataUntilExplicitCheck() {
        mount(ChatFreshnessPresentation(
            tone = ChatFreshnessTone.LIMITED,
            explanation = "Możesz czytać. Aktualizacje na żywo są chwilowo niedostępne.",
            lastConfirmedLabel = "Ostatnie potwierdzenie: Dzisiaj o 12:04",
            actionLabel = "Sprawdź połączenie",
        ))

        compose.onNodeWithText("Sprawdź połączenie").assertDoesNotExist()
        compose.onNodeWithContentDescription("Aktualność czatu: Ograniczona")
            .assertHasClickAction().performClick()
        compose.onNodeWithText("Aktualność czatu").assertIsDisplayed()
        compose.onNodeWithText("Możesz czytać. Aktualizacje na żywo są chwilowo niedostępne.")
            .assertIsDisplayed()
        compose.onNodeWithText("Ostatnie potwierdzenie: Dzisiaj o 12:04").assertIsDisplayed()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }

        compose.onNodeWithText("Sprawdź połączenie").performClick()
        compose.onNodeWithText("Aktualność czatu").assertDoesNotExist()
        compose.runOnIdle { assertEquals(listOf("check"), events) }
    }

    @Test fun navigationMenuOffersOnlyConversationsAndSettingsAndDispatchesTheChosenDestination() {
        mount(ChatFreshnessPresentation(ChatFreshnessTone.CURRENT, "Czat jest aktualny."))
        val menu = compose.onNodeWithContentDescription("Menu czatu").assertHasClickAction()
        val conversations = compose.onNodeWithText("Rozmowy")
        val settings = compose.onNodeWithText("Ustawienia")
        val inPopup = hasAnyAncestor(SemanticsMatcher.keyIsDefined(SemanticsProperties.IsPopup))

        conversations.assertDoesNotExist()
        settings.assertDoesNotExist()
        menu.performClick()
        compose.onAllNodes(hasClickAction() and inPopup).assertCountEquals(3)  // Sprawdź połączenie, Rozmowy, Ustawienia
        conversations.assertIsDisplayed().assertHasClickAction()
        settings.assertIsDisplayed().assertHasClickAction()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }

        conversations.performClick()
        settings.assertDoesNotExist()
        compose.runOnIdle { assertEquals(listOf("conversations"), events) }
        menu.performClick()
        settings.performClick()
        conversations.assertDoesNotExist()
        compose.runOnIdle { assertEquals(listOf("conversations", "settings"), events) }
    }

    @Test fun systemBackDismissesMenuBeforeNavigatingAwayFromChat() {
        mount(ChatFreshnessPresentation(ChatFreshnessTone.CURRENT, "Czat jest aktualny."))
        compose.onNodeWithContentDescription("Menu czatu").performClick()
        compose.onNodeWithText("Rozmowy").assertIsDisplayed()

        pressBack()
        compose.onNodeWithText("Rozmowy").assertDoesNotExist()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }

        pressBack()
        compose.runOnIdle { assertEquals(listOf("back"), events) }
    }

    private fun pressBack() {
        // Deliver a Back key to the focused window, which can be a Popup rather than the Activity.
        compose.runOnIdle {
            val input = LocalUiController()
            val now = SystemClock.uptimeMillis()
            input.injectKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_BACK, 0))
            input.injectKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, KeyEvent.KEYCODE_BACK, 0))
        }
    }

    @Suppress("DEPRECATION")
    @Test fun systemBackDismissesFreshnessWithoutCheckingOrNavigating() {
        mount(ChatFreshnessPresentation(ChatFreshnessTone.BLOCKED, "Nie ma dostępu.", actionLabel = "Sprawdź połączenie"))
        compose.onNodeWithContentDescription("Aktualność czatu: Brak dostępu").performClick()
        compose.onNodeWithText("Sprawdź połączenie").assertIsDisplayed()

        // The panel is an actual dialog window, not Activity's BackHandler.
        compose.runOnIdle { requireNotNull(org.robolectric.shadows.ShadowDialog.getLatestDialog()).onBackPressed() }
        compose.onNodeWithText("Sprawdź połączenie").assertDoesNotExist()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }

        compose.runOnIdle { controller.get().onBackPressedDispatcher.onBackPressed() }
        compose.runOnIdle { assertEquals(listOf("back"), events) }
    }

    @Test fun openPanelReflectsCurrentPresentationAndOmitsUnconfirmedTimeAndUnavailableAction() {
        mount(ChatFreshnessPresentation(ChatFreshnessTone.LIMITED, "Możesz czytać.",
            "Ostatnie potwierdzenie: 12:04", "Sprawdź połączenie"))
        compose.onNodeWithContentDescription("Aktualność czatu: Ograniczona").performClick()
        compose.onNodeWithText("Ostatnie potwierdzenie: 12:04").assertIsDisplayed()
        compose.runOnIdle {
            currentPresentation = ChatFreshnessPresentation(ChatFreshnessTone.CACHED, "Nie potwierdzono aktualności.")
        }
        compose.onNodeWithText("Sprawdź połączenie").assertDoesNotExist()
        compose.onNodeWithText("Ostatnie potwierdzenie:", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Nie potwierdzono aktualności.").assertIsDisplayed()
        compose.onNodeWithText("Zamknij").performClick()
        compose.onNodeWithContentDescription("Aktualność czatu: Niepotwierdzona").assertIsDisplayed()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }
    }

    @Test fun panelRendersTheRealProducerConfirmationLabelExactlyOnce() {
        val presentation = chatFreshness(ChatFreshnessFacts(
            history = ChatFreshnessHistory.CONFIRMED_HEAD,
            live = ChatFreshnessLive.UNAVAILABLE,
            lastConfirmedAt = ZonedDateTime.of(2026, 11, 25, 12, 4, 0, 0, ZoneId.of("Europe/Warsaw")),
        ))
        mount(presentation)
        compose.onNodeWithContentDescription("Aktualność czatu: Ograniczona").performClick()
        compose.onNodeWithText("Ostatnie potwierdzenie: 25.11.2026, 12:04").assertIsDisplayed()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }
    }

    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun largeFontKeepsTitleProfileAndActionsReachable() {
        val title = "Próba większej czcionki w nagłówku"
        mount(ChatFreshnessPresentation(ChatFreshnessTone.BLOCKED,
            "Nie udało się uzyskać aktualnych wiadomości. Możesz nadal czytać wcześniej zapisane wiadomości.",
            "Ostatnie potwierdzenie: Dzisiaj o 12:04", "Sprawdź połączenie"),
            title = title, profile = null, fontScale = 2f, light = true)
        // UI_DESIGN_SYSTEM §6: the header is exactly one line (title + one-line subtitle); the full state stays
        // reachable through the >= 48 dp clickable subtitle block and the freshness panel.
        val layout = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(title, useUnmergedTree = true).assertIsDisplayed()
            .performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layout) }
        assertEquals("Large title stays on a single line", 1, layout.single().lineCount)
        compose.onNodeWithTag("cleanChatSubtitle", useUnmergedTree = true).assertIsDisplayed()
        val menu = compose.onNodeWithContentDescription("Menu czatu")
        val status = compose.onNodeWithContentDescription("Aktualność czatu: Brak dostępu")
        val isButton = SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button)
        for (control in listOf(menu, status)) {
            control.assertIsDisplayed().assertHasClickAction().assert(isButton)
                .assertHeightIsAtLeast(48.dp).assertWidthIsAtLeast(48.dp)
        }
        menu.performClick()
        compose.onNodeWithText("Rozmowy").assertIsDisplayed()
            .assertHeightIsAtLeast(48.dp).assertWidthIsAtLeast(48.dp).performClick()
        status.performClick()
        compose.onNodeWithText("Ostatnie potwierdzenie: Dzisiaj o 12:04").performScrollTo().assertIsDisplayed()
        for (label in listOf("Sprawdź połączenie", "Zamknij")) {
            compose.onNodeWithText(label).assertIsDisplayed().assertHeightIsAtLeast(48.dp).assertWidthIsAtLeast(48.dp)
        }
        compose.runOnIdle { assertEquals(listOf("conversations"), events) }
    }

    @Test fun connectingOffersVisibleLabelWithoutSystemAnimations() {
        mount(currentPresentation, durationScale = 0f)
        compose.onNodeWithText("profil-próbny · Niepotwierdzony", useUnmergedTree = true).assertIsDisplayed()
        val normalWidth = dotWidth()
        startConnectingWithManualClock()
        assertEquals(normalWidth, dotWidth(), 0.5f)
        compose.onNodeWithText("profil-próbny · Łączenie", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithContentDescription("Aktualność czatu: Łączenie")
            .assertIsDisplayed().assertHasClickAction()
        compose.runOnIdle { assertEquals(emptyList<String>(), events) }
    }

    @Test fun connectingPulseEndsAndKeepsItsTouchAreaFixed() {
        mount(currentPresentation)
        val normalWidth = dotWidth()
        startConnectingWithManualClock()
        compose.onNodeWithText("profil-próbny · Łączenie", useUnmergedTree = true).assertIsDisplayed()
        assertTrue("Connecting dot should briefly grow with animations enabled", dotWidth() > normalWidth)
        compose.onNodeWithContentDescription("Aktualność czatu: Łączenie")
            .assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)

        compose.mainClock.advanceTimeBy(1_600L)
        assertEquals(normalWidth, dotWidth(), 0.5f)
        compose.mainClock.advanceTimeBy(160L)
        assertEquals(normalWidth, dotWidth(), 0.5f)
    }

    private fun startConnectingWithManualClock() {
        compose.mainClock.autoAdvance = false
        compose.runOnIdle {
            currentPresentation = ChatFreshnessPresentation(ChatFreshnessTone.CONNECTING, "Trwa próba połączenia.")
            Snapshot.sendApplyNotifications()
        }
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeBy(224L)
        compose.waitForIdle()
    }

    private fun dotWidth(): Float = compose.onNodeWithTag("cleanChatFreshnessDot", useUnmergedTree = true)
        .fetchSemanticsNode().boundsInRoot.width

    private fun mount(
        freshness: ChatFreshnessPresentation,
        title: String = "Rozmowa testowa",
        profile: String? = "profil-próbny",
        fontScale: Float = 1f,
        light: Boolean = false,
        durationScale: Float = 1f,
    ) {
        currentPresentation = freshness
        requestedDurationScale = durationScale
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
            BackHandler { events += "back" }
            MaterialTheme(colorScheme = hermesColorScheme(light), typography = hermesTypography()) {
                CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, fontScale)) {
                    Surface(Modifier.fillMaxSize()) {
                        Column(Modifier.fillMaxSize()) {
                            CleanChatHeader(
                                title = title,
                                confirmedProfile = profile,
                                freshness = currentPresentation,
                                onConversations = { events += "conversations" },
                                onSettings = { events += "settings" },
                                onCheckConnection = { events += "check" },
                            )
                        }
                    }
                }
            }
            }
        }
        compose.waitForIdle()
    }
}
