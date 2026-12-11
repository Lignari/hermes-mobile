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
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertWidthIsAtLeast
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.hermesmobile.app.rich.BlockKind
import org.hermesmobile.app.rich.InlineKind
import org.hermesmobile.app.rich.parseInline
import org.hermesmobile.app.rich.parseRichText
import org.hermesmobile.app.ui.components.ActiveChatAccentSelector
import org.hermesmobile.app.ui.components.HermesLaunchOverlay

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class SprintE2FlagshipUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>? = null

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        controller = null
    }

    private fun mount(content: @androidx.compose.runtime.Composable () -> Unit) {
        val c = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = c
        c.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
            MaterialTheme(
                colorScheme = hermesColorScheme(light = false),
                typography = hermesTypography(),
                shapes = hermesShapes(),
            ) {
                Column { content() }
            }
            }
        }
    }

    @Test
    fun launchOverlayRendersBrandAndSkipsImmediatelyOnPushOrShareIn() {
        var finished = 0
        mount {
            HermesLaunchOverlay(
                light = false,
                accent = ActiveChatAccent.NEON_BLUE,
                versionLabel = "v0.2.32",
                hydrated = false,
                skipImmediately = false,
                onFinished = { finished++ },
            )
        }
        compose.onNodeWithTag("HermesLaunchOverlay").assertIsDisplayed()
        compose.onNodeWithTag("LaunchOverlayTitle").assertIsDisplayed()
        compose.onNodeWithText("Hermes Mobile").assertIsDisplayed()
        compose.onNodeWithText("Jeden umysł. Dwa ekrany.").assertIsDisplayed()
        compose.onNodeWithTag("LaunchOverlayVersion").assertIsDisplayed()
        compose.onNodeWithText("v0.2.32").assertIsDisplayed()
        assertEquals(0, finished)

        // Skip path (push deep-link / Share-in) finishes immediately once hydrated
        tearDown()
        mount {
            HermesLaunchOverlay(
                light = true,
                accent = ActiveChatAccent.NEON_GREEN,
                versionLabel = "v0.2.32",
                hydrated = true,
                skipImmediately = true,
                onFinished = { finished++ },
            )
        }
        compose.waitForIdle()
        assertEquals(1, finished)
    }

    @Test
    fun uiPreferencesPersistThreeStateThemeAndAllSevenAccentsAndFourAnimations() {
        val prefs = UiPreferences(RuntimeEnvironment.getApplication())
        assertEquals(AppThemeMode.DARK, prefs.themeMode)
        assertEquals(ActiveChatAccent.NEON_BLUE, prefs.activeChatAccent)
        assertEquals(ActiveChatAnimation.COMET, prefs.activeChatAnimation)

        AppThemeMode.entries.forEach { mode ->
            prefs.themeMode = mode
            assertEquals(mode, prefs.themeMode)
        }
        ActiveChatAccent.entries.forEach { accent ->
            prefs.activeChatAccent = accent
            assertEquals(accent, prefs.activeChatAccent)
        }
        ActiveChatAnimation.entries.forEach { anim ->
            prefs.activeChatAnimation = anim
            assertEquals(anim, prefs.activeChatAnimation)
        }
        assertEquals(7, ActiveChatAccent.entries.size)
        assertEquals(4, ActiveChatAnimation.entries.size)
    }

    @Test
    fun accentSelectorRendersSeven48dpDotsAndUpdatesLivePreviewImmediately() {
        var currentAccent by mutableStateOf(ActiveChatAccent.NEON_BLUE)
        var currentAnim by mutableStateOf(ActiveChatAnimation.COMET)
        mount {
            ActiveChatAccentSelector(
                selectedAccent = currentAccent,
                selectedAnimation = currentAnim,
                light = false,
                onSelectAccent = { currentAccent = it },
                onSelectAnimation = { currentAnim = it },
            )
        }
        ActiveChatAccent.entries.forEach { accent ->
            compose.onNodeWithTag("AccentDot_${accent.id}")
                .assertIsDisplayed()
                .assertWidthIsAtLeast(48.dp)
                .assertHeightIsAtLeast(48.dp)
        }
        compose.onNodeWithTag("ActiveChatAccentPreview").assertIsDisplayed()
        compose.onNodeWithTag("AccentDot_neon_violet").performClick()
        compose.onNodeWithTag("AccentAnim_dual_orbit").performClick()
        compose.waitForIdle()
        assertEquals(ActiveChatAccent.NEON_VIOLET, currentAccent)
        assertEquals(ActiveChatAnimation.DUAL_ORBIT, currentAnim)
        compose.onNodeWithText("Ultraviolet · Podwójny Impuls").assertIsDisplayed()
    }

    @Test
    fun typographyScaleMeetsDesignSystemAndMarkdownRendersWithoutFlicker() {
        val typo = hermesTypography()
        assertTrue(typo.bodyMedium.fontSize >= 15.sp)
        assertTrue(typo.titleMedium.fontSize >= 15.sp)
        assertTrue(typo.labelSmall.fontSize >= 11.sp)

        val md = "# Nagłówek\n\n~~stare~~ `kod()`\n\n---\n\n```kotlin\nval x = 1\n```"
        val doc = parseRichText(md)
        assertTrue(doc.blocks.any { it.kind == BlockKind.Heading && it.level == 1 })
        assertTrue(doc.blocks.any { it.kind == BlockKind.HorizontalRule })
        assertTrue(doc.blocks.any { it.kind == BlockKind.Code && it.language == "kotlin" })
        val inline = parseInline("~~stare~~ `kod()`")
        assertTrue(inline.any { it.kind == InlineKind.Strikethrough && it.text == "stare" })
        assertTrue(inline.any { it.kind == InlineKind.Code && it.text == "kod()" })

        mount { MessageMarkdown(md) }
        compose.onAllNodesWithText("Przygotowywanie wiadomości…").assertCountEquals(0)
        compose.onNodeWithText("KOTLIN").assertIsDisplayed()
        compose.onNodeWithText("Nagłówek").assertIsDisplayed()
    }

    @Test
    fun cleanChatHeaderAndSettingsExposeOneTapBackAndComposerHidesUnfocusedKeyboardHide() {
        var chatBack = 0
        var settingsBack = 0
        mount {
            CleanChatHeader(
                title = "Rozmowa",
                confirmedProfile = "Praca",
                freshness = ChatFreshnessPresentation(ChatFreshnessTone.CURRENT, "Aktualna"),
                onConversations = { chatBack++ },
                onSettings = {},
                onCheckConnection = {},
            )
            ChatComposer(
                draft = "",
                onDraftChange = {},
                enabled = false,
                onDismiss = {},
                onSend = {},
            )
        }
        compose.onNodeWithTag("ChatBackButton").assertIsDisplayed().assertWidthIsAtLeast(48.dp).performClick()
        assertEquals(1, chatBack)
        compose.onNodeWithTag("KeyboardHide48dp").assertDoesNotExist()
        compose.onNodeWithTag("ComposerPrimaryAction").assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)

        tearDown()
        mount {
            SettingsScreen(
                light = false,
                endpoint = "https://pc.invalid",
                status = "OK",
                pushStatus = "OK",
                busy = false,
                onBack = { settingsBack++ },
                onTheme = {},
                onRefresh = {},
                onPush = {},
                onForget = {},
            )
        }
        compose.onNodeWithTag("SettingsBackButton").assertIsDisplayed().assertWidthIsAtLeast(48.dp).performClick()
        assertEquals(1, settingsBack)
    }
}
