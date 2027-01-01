package org.hermesmobile.app.ui

import android.app.Application
import android.content.res.Configuration
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performKeyInput
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.requestFocus
import androidx.compose.ui.test.withKeyDown
import androidx.compose.ui.test.pressKey
import kotlinx.coroutines.Dispatchers
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.ui.screens.PairingSetupScreen
import org.hermesmobile.app.ui.screens.ProfileSettingsScreen
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
@Config(sdk = [35], application = Application::class)
class TabletAdaptiveUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: ActivityController<ComponentActivity>
    private val key = ProfileConversationKey(ProfileReadAuthority("fixture", 1), "p1", "s1")
    private val profile = LocalProfile(key.profileRef, "Work")
    private val row = ProfileConversation(key, JSONObject().put("title", "Alpha"))
    private val chat = ProfileChat(key, "Alpha", 1, loading = false)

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

    private fun fakeRepo(): MobileRepository {
        val store = object : LocalStore {
            override fun load() = JSONObject()
            override fun save(data: JSONObject) = Unit
            override fun clear() = Unit
        }
        return MobileRepository(store, Dispatchers.Main.immediate)
    }

    private fun mountWithSize(widthDp: Int, heightDp: Int, content: @Composable () -> Unit) {
        controller.get().setContent {
            val baseCfg = LocalConfiguration.current
            val customCfg = Configuration(baseCfg).apply {
                screenWidthDp = widthDp
                screenHeightDp = heightDp
            }
            CompositionLocalProvider(LocalConfiguration provides customCfg) {
                ProvideAppLanguage(AppLanguage.EN_UK) {
                    MaterialTheme(
                        colorScheme = hermesColorScheme(light = false),
                        typography = hermesTypography(),
                        shapes = hermesShapes(),
                    ) {
                        content()
                    }
                }
            }
        }
    }

    @Test
    fun computeAdaptiveLayoutClassifiesAllFourWindowTiers() {
        val compact = computeAdaptiveLayout(411, 891)
        assertEquals(WindowWidthTier.COMPACT, compact.tier)
        assertFalse(compact.showSplitView)
        assertFalse(compact.useTwoPaneSettings)
        assertFalse(compact.useDockedFilesPanel)
        assertFalse(compact.centerNarrowForms)

        val mediumNarrow = computeAdaptiveLayout(640, 900)
        assertEquals(WindowWidthTier.MEDIUM, mediumNarrow.tier)
        assertFalse(mediumNarrow.showSplitView)
        assertTrue(mediumNarrow.centerNarrowForms)
        assertFalse(mediumNarrow.useTwoPaneSettings)

        val mediumPortraitTablet = computeAdaptiveLayout(800, 1280)
        assertEquals(WindowWidthTier.MEDIUM, mediumPortraitTablet.tier)
        assertTrue(mediumPortraitTablet.showSplitView)
        assertEquals(288, mediumPortraitTablet.sidebarWidthDp)
        assertFalse(mediumPortraitTablet.useDockedFilesPanel)
        assertFalse(mediumPortraitTablet.useTwoPaneSettings)

        val expanded = computeAdaptiveLayout(1024, 768)
        assertEquals(WindowWidthTier.EXPANDED, expanded.tier)
        assertTrue(expanded.showSplitView)
        assertEquals(340, expanded.sidebarWidthDp)
        assertTrue(expanded.useTwoPaneSettings)
        assertFalse(expanded.useDockedFilesPanel)

        val wideDesktop = computeAdaptiveLayout(1280, 800)
        assertEquals(WindowWidthTier.WIDE_DESKTOP, wideDesktop.tier)
        assertTrue(wideDesktop.showSplitView)
        assertEquals(360, wideDesktop.sidebarWidthDp)
        assertTrue(wideDesktop.useTwoPaneSettings)
        assertTrue(wideDesktop.useDockedFilesPanel)
    }

    @Test
    fun phoneCompactWidthKeepsSinglePaneAndBackButton() {
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(profile),
            inventory = mapOf(profile.ref to ProfileInventory(listOf(row), null, false)),
            chat = chat,
        )
        mountWithSize(411, 891) {
            Column {
                ProfileConversationPages(
                    state = state,
                    light = false,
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
        compose.onNodeWithTag("TabletSplitView").assertDoesNotExist()
        compose.onNodeWithTag("ChatBackButton").assertIsDisplayed()
        compose.onNodeWithTag("TabletSidebarToggleButton").assertDoesNotExist()
    }

    @Test
    @Config(qualifiers = "w800dp-h1280dp")
    fun portraitTabletShowsEmptyStateAndCollapsibleSidebarWithSelectionIndicator() {
        val emptyState = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(profile),
            inventory = mapOf(profile.ref to ProfileInventory(listOf(row), null, false)),
            chat = null,
        )
        mountWithSize(800, 1280) {
            Column {
                ProfileConversationPages(
                    state = emptyState,
                    light = false,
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
        compose.onNodeWithTag("TabletSplitView").assertIsDisplayed()
        compose.onNodeWithTag("TabletSidebarPane").assertIsDisplayed()
        compose.onNodeWithTag("TabletEmptyChatPlaceholder").assertIsDisplayed()
        compose.onNodeWithTag("TabletEmptyNewChatButton").assertIsDisplayed()

        // Now mount with an open chat: verify selected row bar & Focus Mode sidebar toggle
        val openState = emptyState.copy(chat = chat)
        mountWithSize(800, 1280) {
            Column {
                ProfileConversationPages(
                    state = openState,
                    light = false,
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
        compose.onNodeWithTag("SelectedConversationIndicator", useUnmergedTree = true).assertExists()
        compose.onNodeWithTag("TabletSidebarToggleButton").assertIsDisplayed().performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSidebarPane").assertDoesNotExist()
        compose.onNodeWithTag("TabletSidebarToggleButton").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSidebarPane").assertIsDisplayed()
    }

    @Test
    @Config(qualifiers = "w1280dp-h800dp")
    fun wideDesktopTabletOpensDockedSessionFilesSidePanelInsteadOfSheet() {
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(profile),
            inventory = mapOf(profile.ref to ProfileInventory(listOf(row), null, false)),
            chat = chat,
        )
        mountWithSize(1280, 800) {
            Column {
                ProfileConversationPages(
                    state = state,
                    light = false,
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
        compose.onNodeWithContentDescription("Chat menu").performClick()
        compose.waitForIdle()
        compose.onNodeWithText("Files in this conversation").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSessionFilesPanel").assertIsDisplayed()
        compose.onNodeWithTag("SessionFilesSheet").assertDoesNotExist()
        compose.onNodeWithTag("TabletFilesCloseButton").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSessionFilesPanel").assertDoesNotExist()
    }

    @Test
    @Config(qualifiers = "w1024dp-h768dp")
    fun tabletSettingsRendersTwoPaneMasterDetailAndSwitchesCategories() {
        val repo = fakeRepo()
        mountWithSize(1024, 768) {
            ProfileSettingsScreen(
                repository = repo,
                light = false,
                onBack = {},
                onRequestPush = {},
                onInstallUpdate = {},
            )
        }
        compose.onNodeWithTag("TabletSettingsSplitView").assertIsDisplayed()
        compose.onNodeWithTag("TabletSettingsNav_languages").assertIsDisplayed()
        compose.onNodeWithTag("TabletSettingsNav_appearance").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("ThemeMode_dark").assertIsDisplayed()
        compose.onNodeWithTag("ThemeMode_light").assertIsDisplayed()
        compose.onNodeWithTag("TabletSettingsNav_danger").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("DangerDeleteButton").assertIsDisplayed()
    }

    @Test
    @Config(qualifiers = "w1024dp-h768dp")
    fun tabletPairingRendersCenteredCard() {
        val repo = fakeRepo()
        mountWithSize(1024, 768) {
            PairingSetupScreen(
                repository = repo,
                invitation = null,
                onClearInvitation = {},
            )
        }
        compose.onNodeWithTag("TabletCenteredPairingCard").assertIsDisplayed()
        compose.onNodeWithTag("SubmitPairingButton").assertExists()
    }

    @OptIn(ExperimentalTestApi::class)
    @Test
    @Config(qualifiers = "w1024dp-h768dp")
    fun ctrlBShortcutTogglesSidebarInTabletSplitView() {
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(profile),
            inventory = mapOf(profile.ref to ProfileInventory(listOf(row), null, false)),
            chat = chat,
        )
        mountWithSize(1024, 768) {
            Column {
                ProfileConversationPages(
                    state = state,
                    light = false,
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
        compose.onNodeWithTag("TabletSidebarPane").assertIsDisplayed()
        compose.onNodeWithTag("TabletSplitView").requestFocus()
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSplitView").performKeyInput {
            withKeyDown(Key.CtrlLeft) {
                pressKey(Key.B)
            }
        }
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSidebarPane").assertDoesNotExist()
        compose.onNodeWithTag("TabletSplitView").performKeyInput {
            withKeyDown(Key.CtrlLeft) {
                pressKey(Key.B)
            }
        }
        compose.waitForIdle()
        compose.onNodeWithTag("TabletSidebarPane").assertIsDisplayed()
    }
}
