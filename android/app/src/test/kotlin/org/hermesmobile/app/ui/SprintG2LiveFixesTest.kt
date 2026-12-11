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
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import java.io.File
import java.net.SocketTimeoutException
import javax.xml.parsers.DocumentBuilderFactory
import kotlinx.coroutines.Dispatchers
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
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.w3c.dom.Element
import org.hermesmobile.app.data.ClientDiagnostics
import org.hermesmobile.app.data.ErrorCategory
import org.hermesmobile.app.data.HttpFailure
import org.hermesmobile.app.data.LocalProfileReads
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.NetworkErrorFormatter
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadSource
import org.hermesmobile.app.data.localizedLabel
import org.hermesmobile.app.ui.components.AutoDismissErrorBanner
import org.hermesmobile.app.ui.screens.ProfileSettingsScreen

/** Release 0.2.35 L3 fixes: full 5-locale i18n, 2-state theme, Danger Zone PIN auth, live connection check, 4 s error auto-dismiss. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class SprintG2LiveFixesTest {
    @get:Rule val compose = createEmptyComposeRule()
    private var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>? = null

    @After
    fun tearDown() {
        AppLanguageRegistry.current = AppLanguage.PL
        ClientDiagnostics.clear()
        controller?.pause()?.stop()?.destroy()
        controller = null
    }

    private fun mount(language: AppLanguage = AppLanguage.PL, content: @androidx.compose.runtime.Composable () -> Unit) {
        val c = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = c
        c.get().setContent {
            ProvideAppLanguage(language) {
                MaterialTheme(colorScheme = hermesColorScheme(light = false), typography = hermesTypography(), shapes = hermesShapes()) {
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

    @Test
    fun allFiveLocalesHaveExactKeyParityAndNoThemeSystemKey() {
        val resDir = File("src/main/res").takeIf { it.isDirectory }
            ?: File("app/src/main/res").takeIf { it.isDirectory }
            ?: error("Missing res directory")
        val folders = listOf("values", "values-en", "values-de", "values-es", "values-fr")
        val factory = DocumentBuilderFactory.newInstance()
        val keySets = folders.associateWith { folder ->
            val doc = factory.newDocumentBuilder().parse(File(resDir, "$folder/strings.xml"))
            val nodes = doc.getElementsByTagName("string")
            buildSet {
                for (i in 0 until nodes.length) {
                    val el = nodes.item(i) as Element
                    add(el.getAttribute("name"))
                }
            }
        }
        val baseline = keySets.getValue("values")
        assertTrue("Expected > 200 localized strings", baseline.size > 200)
        assertFalse("Unused theme_system should be removed", "theme_system" in baseline)
        for ((folder, keys) in keySets) {
            assertEquals("Key parity mismatch for $folder", baseline, keys)
        }
    }

    @Test
    fun searchComposerChatMenuAndErrorFormatterTranslateIntoNonPolishLocales() {
        val expectedSearch = mapOf(
            AppLanguage.EN_UK to "Search conversations",
            AppLanguage.DE to "Unterhaltung suchen",
            AppLanguage.ES to "Buscar conversación",
            AppLanguage.FR to "Rechercher une conversation",
        )
        val expectedComposer = mapOf(
            AppLanguage.EN_UK to "Write to Hermes…",
            AppLanguage.DE to "Schreibe an Hermes…",
            AppLanguage.ES to "Escribe a Hermes…",
            AppLanguage.FR to "Écrire à Hermes…",
        )
        for (lang in listOf(AppLanguage.EN_UK, AppLanguage.DE, AppLanguage.ES, AppLanguage.FR)) {
            tearDown()
            mount(lang) {
                ConversationListControls("", {})
                ChatComposer(draft = "", onDraftChange = {}, enabled = true, onDismiss = {}, onSend = {})
                CleanChatHeader(
                    title = "Test",
                    confirmedProfile = "Work",
                    freshness = ChatFreshnessPresentation(ChatFreshnessTone.CURRENT, "OK"),
                    onConversations = {},
                    onSettings = {},
                    onCheckConnection = {},
                    onToggleSearch = {},
                )
            }
            compose.onNodeWithText(expectedSearch.getValue(lang)).assertIsDisplayed()
            compose.onNodeWithText(expectedComposer.getValue(lang)).assertIsDisplayed()
            compose.onAllNodesWithText("Szukaj rozmowy").assertCountEquals(0)
            compose.onAllNodesWithText("Napisz do Hermesa…").assertCountEquals(0)

            // Non-Compose diagnostics & error formatter also honor AppLanguageRegistry.current.
            val err409 = NetworkErrorFormatter.format(HttpFailure(409, JSONObject().put("code", "BLOCKED_PROFILE_METHOD")))
            assertTrue("HTTP 409 message should mention 409 ($lang): $err409", "409" in err409)
            assertFalse("HTTP 409 message must not stay Polish in $lang: $err409", "Brama PC" in err409)

            val errOffline = NetworkErrorFormatter.format(SocketTimeoutException("timeout"), phoneOnline = false)
            assertFalse("Offline error must not stay Polish in $lang: $errOffline", "Brak połączenia" in errOffline)
            assertFalse("Category label must not stay Polish in $lang", ErrorCategory.GATEWAY_ERROR.localizedLabel(lang) == ErrorCategory.GATEWAY_ERROR.labelPl)
        }
    }

    @Test
    fun themeModeIsStrictlyTwoStateAndMigratesLegacySystemToDark() {
        assertEquals(listOf(AppThemeMode.DARK, AppThemeMode.LIGHT), AppThemeMode.entries)
        assertEquals(AppThemeMode.DARK, AppThemeMode.fromWire("system"))
        assertEquals(AppThemeMode.DARK, AppThemeMode.fromWire(null))
        assertEquals(AppThemeMode.LIGHT, AppThemeMode.fromWire("light"))

        val store = MemoryStore()
        val repo = MobileRepository(store = store, dispatcher = Dispatchers.Main, asyncLoad = false)
        mount(AppLanguage.EN_UK) {
            ProfileSettingsScreen(
                repository = repo,
                light = false,
                onBack = {},
                onRequestPush = {},
                onInstallUpdate = {},
                themeMode = AppThemeMode.DARK,
                appLanguage = AppLanguage.EN_UK,
            )
        }
        compose.onAllNodesWithTag("ThemeMode_system").assertCountEquals(0)
        compose.onNodeWithTag("ThemeMode_dark").assertIsDisplayed()
        compose.onNodeWithTag("ThemeMode_light").assertIsDisplayed()
        // Developer options translate cleanly in EN_UK.
        compose.onNodeWithTag("SettingsCard_developer").performScrollTo().performClick()
        compose.onNodeWithText("Send a test push").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Wyślij testowy push").assertCountEquals(0)
    }

    @Test
    fun dangerZoneRequiresConfirmationAndDeviceAuthBeforeLoggingOut() {
        val store = MemoryStore().apply {
            data = JSONObject().put("endpoint", "https://pc.ts.net:8443").put("token", "tok-123").put("binding_id", "b1")
        }
        val repo = MobileRepository(store = store, dispatcher = Dispatchers.Main, asyncLoad = false)
        var authCalls = 0
        var allowAuth = false
        mount(AppLanguage.PL) {
            ProfileSettingsScreen(
                repository = repo,
                light = false,
                onBack = {},
                onRequestPush = {},
                onInstallUpdate = {},
                onRequireDangerAuth = { _, _, cancelled, ok, onCancel ->
                    authCalls++
                    if (allowAuth) ok() else onCancel(cancelled)
                },
            )
        }
        // 1. Cancel OS PIN/biometric -> data kept, notice banner displayed.
        compose.onNodeWithTag("DangerDeleteButton").performScrollTo().performClick()
        compose.onNodeWithTag("DangerConfirmOk").performClick()
        compose.waitForIdle()
        assertEquals(1, authCalls)
        compose.onNodeWithTag("DangerAuthBanner").performScrollTo().assertIsDisplayed()

        // 2. Approve OS PIN/biometric -> logout runs.
        allowAuth = true
        compose.onNodeWithTag("DangerDeleteButton").performScrollTo().performClick()
        compose.onNodeWithTag("DangerConfirmOk").performClick()
        compose.waitForIdle()
        assertEquals(2, authCalls)
        assertFalse(repo.paired)
    }

    @Test
    fun checkConnectionMeasuresLatencyAndReportsSuccessAndFailure() {
        val auth = ProfileReadAuthority("pc", 1L)
        var failNext = false
        val fakeSource = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun catalog(): JSONObject {
                if (failNext) throw SocketTimeoutException("timeout")
                return JSONObject().put("profiles", JSONArray().put(JSONObject().put("profile_ref", "p1").put("label", "Praca")))
            }
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject().put("sessions", JSONArray())
            override suspend fun history(ref: String, session: String, cursor: String?) = JSONObject()
        }
        val scope = kotlinx.coroutines.CoroutineScope(Dispatchers.Unconfined)
        val reads = LocalProfileReads(scope = scope, authority = { auth }, source = fakeSource)
        reads.enable()

        reads.checkConnection()
        assertFalse(reads.state.checkingConnection)
        assertEquals(true, reads.state.connectionCheckOk)
        assertTrue((reads.state.connectionCheckLatencyMs ?: 0L) >= 1L)

        failNext = true
        reads.checkConnection()
        assertFalse(reads.state.checkingConnection)
        assertEquals(false, reads.state.connectionCheckOk)
        assertTrue(!reads.state.connectionCheckError.isNullOrBlank())
    }

    @Test
    fun autoDismissErrorBannerHidesAfterFourSecondsAndOnManualClose() {
        var msg by mutableStateOf<String?>("Błąd bramy PC (HTTP 409).")
        compose.mainClock.autoAdvance = false
        mount(AppLanguage.PL) {
            AutoDismissErrorBanner(
                message = msg,
                onDismiss = { msg = null },
                durationMs = 4_000L,
                tag = "TestBanner",
            )
        }
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithTag("TestBanner").assertIsDisplayed()

        // Still visible at 3 s
        compose.mainClock.advanceTimeBy(3_000L)
        compose.onNodeWithTag("TestBanner").assertIsDisplayed()

        // Automatically dismissed past 4 s
        compose.mainClock.advanceTimeBy(1_200L)
        compose.onAllNodesWithTag("TestBanner").assertCountEquals(0)

        // Manual × dismiss works immediately
        compose.runOnIdle {
            msg = "Kolejny błąd"
            androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
        }
        compose.mainClock.advanceTimeByFrame()
        compose.waitForIdle()
        compose.onNodeWithTag("TestBanner").assertIsDisplayed()
        compose.onNodeWithTag("TestBanner_dismiss").performClick()
        compose.mainClock.advanceTimeBy(200L)
        compose.waitForIdle()
        assertEquals(null, msg)
        compose.mainClock.autoAdvance = true
        compose.waitForIdle()
        compose.onAllNodesWithTag("TestBanner").assertCountEquals(0)
    }
}
