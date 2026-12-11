package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.assertWidthIsAtLeast
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onChildren
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import kotlinx.coroutines.Dispatchers
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.w3c.dom.Element
import org.hermesmobile.app.R
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.ui.components.ActiveChatAccentSelector
import org.hermesmobile.app.ui.components.CollapsibleSettingsCard
import org.hermesmobile.app.ui.components.HermesLaunchOverlay
import org.hermesmobile.app.ui.components.LanguageFlagSelector
import org.hermesmobile.app.ui.components.SplashTiming
import org.hermesmobile.app.ui.screens.ProfileSettingsScreen
import org.hermesmobile.app.ui.screens.toggleAllowed

/** Sprint G (0.2.34): T-117 .. T-121 UI/L0 coverage. T-122 lives in `data.SprintGPrefetchTest`. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class SprintGFlagshipV6Test {
    @get:Rule val compose = createEmptyComposeRule()
    private var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>? = null

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        controller = null
    }

    private fun mount(light: Boolean = false, content: @androidx.compose.runtime.Composable () -> Unit) {
        val c = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = c
        c.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
            MaterialTheme(colorScheme = hermesColorScheme(light), typography = hermesTypography(), shapes = hermesShapes()) {
                Column { content() }
            }
            }
        }
    }

    private class MemoryStore : LocalStore {
        var data = JSONObject()
        override fun load(): JSONObject = JSONObject(data.toString())
        override fun save(data: JSONObject) { this.data = JSONObject(data.toString()) }
        override fun clear() { data = JSONObject() }
    }

    // ---------------------------------------------------------------- T-117 splash v6

    @Test
    fun splashTimingIsAdaptiveBetween1200And1800Ms() {
        assertEquals(1_200L, SplashTiming.MIN_DISPLAY_MS)
        assertEquals(1_800L, SplashTiming.PREFETCH_WAIT_CAP_MS)
        assertFalse("never earlier than 1200 ms", SplashTiming.canFinish(1_000, pinnedPrefetchDone = true))
        assertTrue("pinned prefetch ready at the minimum", SplashTiming.canFinish(1_200, pinnedPrefetchDone = true))
        assertFalse("waits for pinned prefetch", SplashTiming.canFinish(1_500, pinnedPrefetchDone = false))
        assertTrue("hard cap when offline / slow", SplashTiming.canFinish(1_800, pinnedPrefetchDone = false))
        assertTrue(SplashTiming.canFinish(5_000, pinnedPrefetchDone = false))
    }

    @Test
    fun launchOverlayShowsCutoutAndWavesWithoutProgressBarAndLocalizesSlogan() {
        val expected = mapOf(
            AppLanguage.PL to "Jeden umysł. Dwa ekrany.",
            AppLanguage.EN_UK to "One mind. Two screens.",
            AppLanguage.DE to "Ein Geist. Zwei Bildschirme.",
            AppLanguage.ES to "Una mente. Dos pantallas.",
            AppLanguage.FR to "Un esprit. Deux écrans.",
        )
        for ((language, slogan) in expected) {
            tearDown()
            mount {
                ProvideAppLanguage(language) {
                    HermesLaunchOverlay(
                        light = false,
                        accent = ActiveChatAccent.NEON_VIOLET,
                        versionLabel = "v0.2.34",
                        hydrated = false,
                        onFinished = {},
                    )
                }
            }
            compose.onNodeWithTag("LaunchOverlayCutout").assertIsDisplayed()
            compose.onNodeWithTag("LaunchOverlayWaves").assertIsDisplayed()
            compose.onNodeWithText("Hermes Mobile").assertIsDisplayed()
            compose.onNodeWithText(slogan).assertIsDisplayed()
            compose.onNodeWithText("v0.2.34").assertIsDisplayed()
            compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsProperties.ProgressBarRangeInfo)).assertCountEquals(0)
        }
    }

    @Test
    fun launchOverlayFinishesImmediatelyOnPushOrShareInWhenHydrated() {
        var finished = 0
        mount {
            HermesLaunchOverlay(
                light = true, accent = ActiveChatAccent.NEON_GREEN, versionLabel = "v0.2.34",
                hydrated = true, skipImmediately = true, pinnedPrefetchDone = false, onFinished = { finished++ },
            )
        }
        compose.waitForIdle()
        assertEquals(1, finished)
    }

    // ---------------------------------------------------------------- T-118 accents

    @Test
    fun v6PresetNamesAndSevenPlusThreeSlots() {
        assertEquals("Deep Cyber Blue", ActiveChatAccent.NEON_BLUE.labelPl)
        assertEquals("Deep Emerald Matrix", ActiveChatAccent.NEON_GREEN.labelPl)
        assertEquals(7, ActiveChatAccent.entries.size)
        assertEquals(4, ActiveChatAnimation.entries.size)
    }

    @Test
    fun accentGridIs2x5WithSevenPresetsAndThreeCustomSlots() {
        var selection by mutableStateOf<AccentSelection>(AccentSelection.Preset(ActiveChatAccent.NEON_BLUE))
        mount {
            ActiveChatAccentSelector(
                selection = selection,
                customSlots = listOf(null, null, null),
                selectedAnimation = ActiveChatAnimation.COMET,
                light = false,
                onSelectSelection = { selection = it },
                onSaveCustom = { _, _ -> },
                onDeleteCustom = { },
                onSelectAnimation = { },
            )
        }
        compose.onNodeWithTag("AccentGridRow1").onChildren().assertCountEquals(5)
        compose.onNodeWithTag("AccentGridRow2").onChildren().assertCountEquals(5)
        ActiveChatAccent.entries.forEach { compose.onNodeWithTag("AccentDot_${it.id}").assertWidthIsAtLeast(48.dp) }
        (0..2).forEach { compose.onNodeWithTag("AccentDot_custom_$it").assertWidthIsAtLeast(48.dp) }
        compose.onNodeWithTag("AccentDot_neon_violet").performClick()
        compose.runOnIdle { assertEquals(AccentSelection.Preset(ActiveChatAccent.NEON_VIOLET), selection) }
    }

    @Test
    fun customSlotSheetSavesSelectsAndDeletesTheColor() {
        var selection by mutableStateOf<AccentSelection>(AccentSelection.Preset(ActiveChatAccent.NEON_BLUE))
        var slots by mutableStateOf<List<CustomAccentColor?>>(listOf(null, null, null))
        mount {
            ActiveChatAccentSelector(
                selection = selection,
                customSlots = slots,
                selectedAnimation = ActiveChatAnimation.BREATHING,
                light = false,
                onSelectSelection = { selection = it },
                onSaveCustom = { slot, color -> slots = slots.toMutableList().also { it[slot] = color } },
                onDeleteCustom = { slot -> slots = slots.toMutableList().also { it[slot] = null } },
                onSelectAnimation = { },
            )
        }
        compose.onNodeWithTag("AccentDot_custom_1").performClick()
        compose.onNodeWithTag("CustomAccentSheet").assertIsDisplayed()
        compose.onNodeWithTag("CustomHueSlider").assertIsDisplayed()
        compose.onNodeWithTag("CustomDepthSlider").assertIsDisplayed()
        compose.onNodeWithTag("CustomAccentSheetPreview").assertIsDisplayed()
        compose.onAllNodesWithTag("CustomAccentDelete").assertCountEquals(0)
        compose.onNodeWithTag("CustomAccentSave").performClick()
        compose.waitForIdle()
        compose.runOnIdle {
            assertNotNull(slots[1])
            assertTrue(selection is AccentSelection.Custom && (selection as AccentSelection.Custom).slot == 1)
        }
        // Re-tapping the selected custom slot reopens the editor, now with Delete.
        compose.onNodeWithTag("AccentDot_custom_1").performClick()
        compose.onNodeWithTag("CustomAccentDelete").performClick()
        compose.waitForIdle()
        compose.runOnIdle { assertNull(slots[1]) }
    }

    @Test
    fun customColorsClampHueAndDepthAndPersistLocally() {
        assertEquals(359f, CustomAccentColor(500f, 0.9f).safeHue, 0f)
        assertEquals(CustomAccentColor.MAX_DEPTH, CustomAccentColor(500f, 0.9f).safeLightness, 0f)
        assertEquals(0f, CustomAccentColor(-5f, 0.1f).safeHue, 0f)
        assertEquals(CustomAccentColor.MIN_DEPTH, CustomAccentColor(-5f, 0.1f).safeLightness, 0f)

        val prefs = UiPreferences(RuntimeEnvironment.getApplication())
        assertEquals("neon_blue", prefs.selectedAccentId)
        assertTrue(prefs.resolveAccentSelection() is AccentSelection.Preset)
        prefs.setCustomAccent(2, CustomAccentColor(123f, 0.5f))
        prefs.selectedAccentId = "custom_2"
        val resolved = prefs.resolveAccentSelection()
        assertTrue(resolved is AccentSelection.Custom)
        assertEquals(2, (resolved as AccentSelection.Custom).slot)
        assertEquals(123f, resolved.color.hue, 0.001f)
        prefs.setCustomAccent(2, null)
        assertNull(prefs.customAccent(2))
        assertTrue("deleted slot falls back to a preset", prefs.resolveAccentSelection() is AccentSelection.Preset)
        assertEquals(AppLanguage.EN_UK, prefs.appLanguage)
        prefs.appLanguage = AppLanguage.PL
        assertEquals(AppLanguage.PL, prefs.appLanguage)
        assertTrue(prefs.backgroundSyncEnabled)
        assertEquals(BackgroundSyncPolicy.PINNED_PLUS_5, prefs.wifiSyncPolicy)
        assertEquals(BackgroundSyncPolicy.PINNED, prefs.cellularSyncPolicy)
    }

    @Test
    fun decisionAccentKeepsWcagContrastForEverySelectionInBothThemesAndNeverUsesAmber() {
        val amber = Color(0xFFF59E0B)
        val selections = ActiveChatAccent.entries.map { AccentSelection.Preset(it) } +
            listOf(0f, 60f, 120f, 180f, 240f, 300f, 340f).flatMap { hue ->
                listOf(0.35f, 0.5f, 0.62f).mapIndexed { i, depth -> AccentSelection.Custom(i % 3, CustomAccentColor(hue, depth)) }
            }
        for (light in listOf(false, true)) {
            val surface = if (light) Color.White else Color(0xFF121212)
            for (selection in selections) {
                val t = selection.decisionTokens(light)
                assertTrue("CTA ${selection.id} light=$light", contrastRatio(t.ctaBg, t.ctaText) >= 4.5f)
                assertTrue("badge text ${selection.id} light=$light", contrastRatio(t.badgeText, surface) >= 4.5f)
                assertFalse(t.border.copy(alpha = 1f) == amber)
                assertFalse(t.ctaBg.copy(alpha = 1f) == amber)
                assertFalse(t.bannerAccent.copy(alpha = 1f) == amber)
            }
        }
        val crystalLight = AccentSelection.Preset(ActiveChatAccent.CRYSTAL_WHITE).decisionTokens(light = true)
        assertEquals(Color(0xFF334155), crystalLight.border)
        assertEquals(Color(0xFF1E293B), crystalLight.badgeText)
        val obsidianDark = AccentSelection.Preset(ActiveChatAccent.OBSIDIAN_BLACK).decisionTokens(light = false)
        assertEquals(Color(0xFFE2E8F0), obsidianDark.border)
        assertEquals(Color(0xFFF1F5F9), obsidianDark.badgeText)
    }

    // ---------------------------------------------------------------- T-119 list ergonomics

    private val auth = ProfileReadAuthority("fixture", 1)

    private fun conversation(profile: String, sid: String, title: String, pinned: Boolean, lastActive: Long) =
        ProfileConversation(
            ProfileConversationKey(auth, profile, sid),
            JSONObject().put("session_id", sid).put("title", title).put("pinned", pinned).put("last_active", lastActive),
        )

    private fun listState() = ProfileReadState(
        enabled = true,
        catalog = listOf(LocalProfile("p1", "Praca"), LocalProfile("p2", "Dom")),
        inventory = mapOf(
            "p1" to ProfileInventory(
                listOf(
                    conversation("p1", "s1", "Przypięty wątek", true, 1_900_000_000),
                    conversation("p1", "s2", "Zwykły wątek", false, 1_900_000_100),
                ),
                null, false,
            ),
            "p2" to ProfileInventory(listOf(conversation("p2", "s3", "Domowy wątek", false, 1_900_000_050)), null, false),
        ),
    )

    @Test
    fun conversationListHasFullWidthSearchChipRowAndOneTapCollapsibleSections() {
        var search by mutableStateOf("")
        mount {
            Column {
                ConversationListControls(search, { search = it })
            }
        }
        compose.onAllNodesWithTag("SearchClearButton").assertCountEquals(0)
        compose.onNodeWithContentDescription("Szukaj rozmowy").performTextInput("abc")
        compose.onNodeWithTag("SearchClearButton").assertIsDisplayed().assertWidthIsAtLeast(48.dp).performClick()
        compose.runOnIdle { assertEquals("", search) }

        tearDown()
        var state by mutableStateOf(listState())
        mount {
            Column {
                ProfileConversationPages(
                    state = state, light = false, onSettings = {}, onRefresh = {}, onMore = {},
                    onOpen = { true }, onClose = {}, onRetry = {}, onOlder = {},
                )
            }
        }
        compose.onNodeWithTag("ProfileFilterRow").assertIsDisplayed()
        compose.onAllNodesWithTag("ProfileFilterButton").assertCountEquals(0)
        compose.onNodeWithTag("ProfileChip_all").assertIsDisplayed()
        compose.onNodeWithTag("ProfileChip_p1").assertIsDisplayed()
        compose.onNodeWithTag("SectionHeader_pinned").assertIsDisplayed().assertWidthIsAtLeast(48.dp)
        compose.onNodeWithTag("SectionHeader_recent").assertIsDisplayed()
        compose.onNodeWithContentDescription("PRZYPIĘTE (1)").assertIsDisplayed()
        compose.onNodeWithContentDescription("OSTATNIE (2)").assertIsDisplayed()
        compose.onNodeWithTag("SectionPinIcon_pinned", useUnmergedTree = true).assertIsDisplayed()
        compose.onAllNodesWithText("📌", substring = true).assertCountEquals(0)

        compose.onNodeWithText("Przypięty wątek").assertIsDisplayed()
        compose.onNodeWithTag("SectionHeader_pinned").performClick()
        compose.waitForIdle()
        compose.onAllNodesWithText("Przypięty wątek").assertCountEquals(0)
        compose.onNodeWithText("Zwykły wątek").assertIsDisplayed()
        compose.onNodeWithTag("SectionHeader_pinned").performClick()
        compose.waitForIdle()
        compose.onNodeWithText("Przypięty wątek").assertIsDisplayed()

        compose.onNodeWithTag("SectionHeader_recent").performClick()
        compose.waitForIdle()
        compose.onAllNodesWithText("Zwykły wątek").assertCountEquals(0)
        compose.onAllNodesWithText("Domowy wątek").assertCountEquals(0)
        compose.onNodeWithText("Przypięty wątek").assertIsDisplayed()

        // Selecting a profile chip filters the list and updates the section counters.
        compose.onNodeWithTag("SectionHeader_recent").performClick()
        compose.onNodeWithTag("ProfileChip_p2").performClick()
        compose.waitForIdle()
        compose.onAllNodesWithText("Przypięty wątek").assertCountEquals(0)
        compose.onNodeWithText("Domowy wątek").assertIsDisplayed()
        compose.onAllNodesWithTag("SectionHeader_pinned").assertCountEquals(0)
    }

    // ---------------------------------------------------------------- T-120 languages

    @Test
    fun languagesAreOrderedUkPlDeEsFrWithVectorFlagsAndNoTextLabels() {
        assertEquals(listOf("en", "pl", "de", "es", "fr"), AppLanguage.entries.map { it.tag })
        assertEquals("en-GB", AppLanguage.EN_UK.localeTag)
        assertTrue(AppLanguage.entries.none { it.localeTag.equals("en-US", ignoreCase = true) })
        assertEquals(AppLanguage.EN_UK, AppLanguage.fromTag(null))

        var picked: AppLanguage? = null
        mount { LanguageFlagSelector(selectedLanguage = AppLanguage.PL, onSelect = { picked = it }) }
        val lefts = AppLanguage.entries.map { lang ->
            val node = compose.onNodeWithTag("LanguageFlag_${lang.tag}")
            node.assertIsDisplayed().assertWidthIsAtLeast(48.dp)
            node.fetchSemanticsNode().boundsInRoot.left
        }
        assertEquals("flags are strictly left-to-right UK, PL, DE, ES, FR", lefts.sorted(), lefts)
        listOf("PL", "EN", "DE", "ES", "FR").forEach { compose.onAllNodesWithText(it).assertCountEquals(0) }
        compose.onNodeWithContentDescription("English (UK)").assertIsDisplayed()
        compose.onNodeWithTag("LanguageFlag_de").performClick()
        compose.runOnIdle { assertEquals(AppLanguage.DE, picked) }
    }

    @Test
    fun languageSwitchChangesComposeStringsLiveWithoutRecreation() {
        var language by mutableStateOf(AppLanguage.PL)
        mount {
            ProvideAppLanguage(language) {
                Column {
                    Text(tr(R.string.settings_title), Modifier.testTag("T"))
                    Text(trPlural(R.plurals.operations_count, 5), Modifier.testTag("P"))
                }
            }
        }
        val expected = mapOf(
            AppLanguage.PL to "Ustawienia", AppLanguage.EN_UK to "Settings", AppLanguage.DE to "Einstellungen",
            AppLanguage.ES to "Ajustes", AppLanguage.FR to "Paramètres",
        )
        for ((lang, title) in expected) {
            compose.runOnIdle { language = lang }
            compose.waitForIdle()
            compose.onNodeWithTag("T").assertTextEquals(title)
        }
        compose.runOnIdle { language = AppLanguage.PL }
        compose.waitForIdle()
        compose.onNodeWithTag("P").assertTextEquals("Wykonano 5 operacji na komputerze")
    }

    @Test
    fun allFiveLocalesHaveIdenticalKeysPlaceholdersAndPluralQuantities() {
        val resDir = listOf(File("src/main/res"), File("app/src/main/res")).first { it.isDirectory }
        val folders = mapOf("pl" to "values", "en" to "values-en", "de" to "values-de", "es" to "values-es", "fr" to "values-fr")
        val placeholder = Regex("%\\d+\\$[sd]")

        fun parse(file: File) = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file).documentElement
        fun strings(locale: String): Map<String, String> {
            val root = parse(File(resDir, "${folders.getValue(locale)}/strings.xml"))
            val list = root.getElementsByTagName("string")
            return (0 until list.length).associate { i ->
                val e = list.item(i) as Element
                e.getAttribute("name") to e.textContent
            }
        }
        fun plurals(locale: String): Map<String, Map<String, String>> {
            val root = parse(File(resDir, "${folders.getValue(locale)}/plurals.xml"))
            val list = root.getElementsByTagName("plurals")
            return (0 until list.length).associate { i ->
                val e = list.item(i) as Element
                val items = e.getElementsByTagName("item")
                e.getAttribute("name") to (0 until items.length).associate { j ->
                    val item = items.item(j) as Element
                    item.getAttribute("quantity") to item.textContent
                }
            }
        }

        val base = strings("pl")
        val basePlurals = plurals("pl")
        assertTrue(base.size >= 50)
        for (locale in folders.keys - "pl") {
            val s = strings(locale)
            assertEquals("string keys of $locale", base.keys, s.keys)
            for ((key, value) in base) {
                assertEquals("placeholders of $key in $locale", placeholder.findAll(value).map { it.value }.toList(),
                    placeholder.findAll(s.getValue(key)).map { it.value }.toList())
                assertTrue("empty translation $key in $locale", s.getValue(key).isNotBlank())
            }
            val p = plurals(locale)
            assertEquals("plural keys of $locale", basePlurals.keys, p.keys)
            for ((key, items) in p) {
                assertTrue("$key/$locale must define 'other'", "other" in items)
                items.values.forEach { text ->
                    assertEquals("plural placeholders of $key in $locale", listOf("%1\$d"), placeholder.findAll(text).map { it.value }.toList())
                }
            }
        }
        // Slogans exactly as in UI_DESIGN_SYSTEM §7.1, and no US-flag asset anywhere in resources.
        assertEquals("One mind. Two screens.", strings("en").getValue("splash_slogan"))
        assertEquals("Ein Geist. Zwei Bildschirme.", strings("de").getValue("splash_slogan"))
        assertEquals("Una mente. Dos pantallas.", strings("es").getValue("splash_slogan"))
        assertEquals("Un esprit. Deux écrans.", strings("fr").getValue("splash_slogan"))
        val allText = resDir.walkTopDown().filter { it.isFile && it.extension in setOf("xml", "kt") }.joinToString("\n") { it.readText() }
        assertFalse(allText.contains("\uD83C\uDDFA\uD83C\uDDF8"))
        assertTrue(resDir.walkTopDown().none { it.name.contains("flag_us", ignoreCase = true) })
    }

    // ---------------------------------------------------------------- T-121 settings

    @Test
    fun headerSwitchNeverTogglesTheCardAndCollapsedSummaryIsLive() {
        var checked by mutableStateOf(true)
        mount {
            CollapsibleSettingsCard(
                id = "push", title = "Powiadomienia", summary = "Wszystkie",
                initiallyExpanded = true, switchChecked = checked, onSwitchChange = { checked = it },
            ) { Text("Treść karty", Modifier.testTag("PushBody")) }
        }
        compose.onNodeWithTag("PushBody").assertIsDisplayed()
        compose.onAllNodesWithTag("SettingsCardSummary_push").assertCountEquals(0)
        compose.onNodeWithTag("SettingsSwitch_push").performClick()
        compose.waitForIdle()
        compose.runOnIdle { assertFalse(checked) }
        compose.onNodeWithTag("PushBody").assertIsDisplayed() // Switch click did NOT collapse the card.
        compose.onNodeWithTag("SettingsCard_push").performClick()
        compose.waitForIdle()
        compose.onAllNodesWithTag("PushBody").assertCountEquals(0)
        compose.onNodeWithTag("SettingsCardSummary_push", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithTag("SettingsSwitch_push").performClick()
        compose.waitForIdle()
        compose.runOnIdle { assertTrue(checked) }
        compose.onAllNodesWithTag("PushBody").assertCountEquals(0) // and did not expand it either.
    }

    @Test
    fun settingsScreenHasEightOrderedCardsAndHidesDeveloperOptionsUntilExpanded() {
        val repository = MobileRepository(MemoryStore(), Dispatchers.Main.immediate)
        var syncEnabled by mutableStateOf(true)
        mount {
            ProfileSettingsScreen(
                repository = repository, light = false, onBack = {}, onRequestPush = {}, onInstallUpdate = {},
                backgroundSyncEnabled = syncEnabled, onBackgroundSyncEnabledChange = { syncEnabled = it },
            )
        }
        val order = listOf("languages", "appearance", "push", "sync", "voice", "connection", "developer")
        val tops = order.map { id -> compose.onNodeWithTag("SettingsCardRoot_$id").fetchSemanticsNode().positionInRoot.y }
        assertEquals("cards render top to bottom in the documented order", tops.sorted(), tops)
        val dangerTop = compose.onNodeWithTag("DangerZone").fetchSemanticsNode().positionInRoot.y
        assertTrue("danger zone is the last section", dangerTop > tops.last())

        // Languages summary shows the active language; developer tools are hidden by default.
        compose.onNodeWithTag("SettingsCard_languages").assertIsDisplayed()
        compose.onNodeWithTag("LanguageFlag_pl").assertIsDisplayed()
        compose.onAllNodesWithTag("DevTestPushButton").assertCountEquals(0)
        compose.onAllNodesWithTag("CopyCorrelationIdButton").assertCountEquals(0)
        compose.onNodeWithTag("SettingsCard_developer").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("DevTestPushButton").assertExists()
        // Push card has no standalone Test button, and the sync Switch flips the preference without expanding.
        compose.onAllNodesWithTag("SettingsSwitch_sync").assertCountEquals(1)
        compose.onNodeWithTag("SettingsSwitch_sync").performScrollTo().performClick()
        compose.runOnIdle { assertFalse(syncEnabled) }
        compose.onAllNodesWithTag("SyncWifi_pinned").assertCountEquals(0)
        compose.onNodeWithTag("DangerDeleteButton").assertExists()
    }

    @Test
    fun allowedListToggleCollapsesFullSelectionToNoFilterAndKeepsSquareCheckboxSemantics() {
        val all = listOf("a", "b", "c")
        assertEquals(listOf("b", "c"), toggleAllowed(null, all, "a", false))
        assertNull("selecting everything again removes the filter", toggleAllowed(listOf("b", "c"), all, "a", true))
        assertEquals(emptyList<String>(), toggleAllowed(listOf("a"), all, "a", false))
        assertEquals(listOf("a", "b"), toggleAllowed(listOf("a"), all, "b", true))
        assertEquals(listOf("x"), toggleAllowed(null, emptyList(), "x", true))
    }
}
