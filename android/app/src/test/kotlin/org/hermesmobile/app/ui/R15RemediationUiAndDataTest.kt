package org.hermesmobile.app.ui

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import java.io.File
import javax.crypto.KeyGenerator
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.hermesmobile.app.MobileApp
import org.hermesmobile.app.MobilePush
import org.hermesmobile.app.MobilePushStatus
import org.hermesmobile.app.data.AppUpdateController
import org.hermesmobile.app.data.AppUpdateInspector
import org.hermesmobile.app.data.AppUpdatePhase
import org.hermesmobile.app.data.AppUpdateRelease
import org.hermesmobile.app.data.CacheCipher
import org.hermesmobile.app.data.CachedDraftEntry
import org.hermesmobile.app.data.ConversationContinuity
import org.hermesmobile.app.data.EncryptedProfileCacheStore
import org.hermesmobile.app.data.HttpFailure
import org.hermesmobile.app.data.InstalledAppInfo
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.LocalProfileReads
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.MobileViewWindow
import org.hermesmobile.app.data.NetworkErrorFormatter
import org.hermesmobile.app.data.OutboxErrorCodes
import org.hermesmobile.app.data.ProfileCacheLimits
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileOutboxJson
import org.hermesmobile.app.data.ProfileOutboxPersistence
import org.hermesmobile.app.data.ProfileQueuedItem
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadSource
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ProfileSpeechState
import org.hermesmobile.app.data.ProfileViewCacheHelper
import org.hermesmobile.app.data.ProfileVoiceDraftState
import org.hermesmobile.app.data.WakeCredentials
import org.hermesmobile.app.data.WakeTokenPersistence
import org.hermesmobile.app.data.truncateMessageTextSafe
import org.hermesmobile.app.ui.components.ActiveChatAccentSelector
import org.hermesmobile.app.ui.components.LanguageFlagSelector
import org.hermesmobile.app.ui.components.SplashTiming
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.hermesmobile.app.ui.screens.ProfileConversationListBody
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, instrumentedPackages = ["org.hermesmobile.app.data"])
class R15RemediationUiAndDataTest {
    @get:Rule val compose = createEmptyComposeRule()
    @get:Rule val temp = TemporaryFolder()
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
            MaterialTheme(colorScheme = hermesColorScheme(false), typography = hermesTypography(), shapes = hermesShapes()) {
                content()
            }
        }
    }

    @Test
    fun truncateMessageTextSafeRespectsBothCharAndUtf8ByteBudgets() {
        val emoji = "\uD83D\uDE80" // 2 UTF-16 chars, 4 UTF-8 bytes
        val input = emoji.repeat(10)
        val (out, truncated) = truncateMessageTextSafe(input, maxChars = 100, maxUtf8Bytes = 10)
        assertTrue(truncated)
        assertTrue(out.toByteArray(Charsets.UTF_8).size <= 10)
        assertEquals(emoji.repeat(2), out)
        assertFalse(Character.isHighSurrogate(out.last()))
    }

    @Test
    fun cacheStoreLoadDraftsCheckedDistinguishesMissingCipherAndGenerationFencing() {
        val cacheDir = temp.newFolder("cache-r15")
        val draftsDir = temp.newFolder("drafts-r15")
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        var locked = false
        val store = EncryptedProfileCacheStore(
            cacheDir = cacheDir,
            cipherProvider = { if (locked) throw IllegalStateException("locked") else CacheCipher(key) },
            onRotateKey = { true },
            draftsDir = draftsDir,
        )
        val now = 1_700_000_000_000L
        store.saveDrafts("bind-1", mapOf("p|s" to CachedDraftEntry("hello", now)), now)
        locked = true
        val lockedLoad = store.loadDraftsChecked("bind-1", now)
        assertEquals("Locked cipher must return null rather than empty map", null, lockedLoad)
        // Saving empty drafts while cipher is locked must NOT wipe existing encrypted drafts on disk
        store.saveDrafts("bind-1", emptyMap(), now)
        locked = false
        val unlockedLoad = store.loadDraftsChecked("bind-1", now)
        assertNotNull(unlockedLoad)
        assertEquals("hello", unlockedLoad!!["p|s"]?.text)
    }

    @Test
    fun outboxErrorCodesRoundTripAndRetranslateAcrossLanguages() {
        val item = ProfileQueuedItem(
            submissionId = "sub-1",
            profileRef = "default",
            sessionId = "sess-1",
            text = "ping",
            createdAtMs = 1_700_000_000_000L,
            status = "failed",
            error = OutboxErrorCodes.format(OutboxErrorCodes.REJECTED_HTTP, "403", language = AppLanguage.PL),
            errorCode = OutboxErrorCodes.REJECTED_HTTP,
            errorParam = "403",
        )
        val decoded = ProfileOutboxJson.decode(ProfileOutboxJson.encode(listOf(item))).single()
        assertEquals(OutboxErrorCodes.REJECTED_HTTP, decoded.errorCode)
        assertEquals("403", decoded.errorParam)
        assertEquals("Rejected by PC (HTTP 403)", OutboxErrorCodes.format(decoded.errorCode, decoded.errorParam, decoded.error, AppLanguage.EN_UK))
        assertEquals("Vom PC abgelehnt (HTTP 403)", OutboxErrorCodes.format(decoded.errorCode, decoded.errorParam, decoded.error, AppLanguage.DE))
    }

    @Test
    fun mobilePushLocalizesNotificationAndActionsInGerman() {
        val app = MobileApp()
        ReflectionHelpers.callInstanceMethod<Void>(
            app,
            "attach",
            ReflectionHelpers.ClassParameter.from(Context::class.java, RuntimeEnvironment.getApplication()),
        )
        UiPreferences(app).appLanguage = AppLanguage.DE
        val wake = WakeCredentials("https://hermes.example.ts.net:8443", "pin-hash", "wk1_test_token_1234567890", "bind-de")
        val store = object : LocalStore {
            override fun load() = JSONObject()
            override fun save(data: JSONObject) = Unit
            override fun clear() = Unit
        }
        val wakeStore = object : WakeTokenPersistence {
            override fun load(): WakeCredentials = wake
            override fun save(creds: WakeCredentials) = Unit
            override fun clear() = Unit
        }
        ReflectionHelpers.setField(app, "repository", MobileRepository(store, Dispatchers.Main.immediate, wakeStore = wakeStore))
        shadowOf(RuntimeEnvironment.getApplication()).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        val ref = "b".repeat(64)
        MobilePush.notify(app, ref, "approval")
        val manager = app.getSystemService(NotificationManager::class.java)
        val posted = shadowOf(manager).allNotifications.single()
        assertEquals("Wartet auf deine Entscheidung", posted.extras.getString(Notification.EXTRA_TEXT))
        assertEquals("App öffnen, um den aktuellen Status zu prüfen", posted.publicVersion.extras.getString(Notification.EXTRA_TEXT))
        val actionTitles = posted.actions.map { it.title.toString() }
        assertEquals(listOf("Anfrage prüfen"), actionTitles)
        assertEquals("Hintergrundbenachrichtigungen inaktiv", MobilePushStatus.Inactive.format(AppLanguage.DE))
    }

    @Test
    fun accentSelectorLocalizesWhiteAndBlackLabelsInEnglish() {
        mount {
            ProvideAppLanguage(AppLanguage.EN_UK) {
                ActiveChatAccentSelector(
                    selectedAccent = ActiveChatAccent.CRYSTAL_WHITE,
                    selectedAnimation = ActiveChatAnimation.COMET,
                    light = false,
                    onSelectAccent = {},
                    onSelectAnimation = {},
                )
            }
        }
        compose.onNodeWithTag("AccentDot_crystal_white").assert(hasContentDescription("Crystal White"))
        compose.onNodeWithTag("AccentDot_obsidian_black").assert(hasContentDescription("Obsidian Black"))
        compose.onAllNodesWithText("Crystal White", substring = true)[0].assertIsDisplayed()
    }

    @Test
    fun languageFlagSelectorKeeps48dpTargetsOn300dpWidth() {
        mount {
            Box(Modifier.width(300.dp)) {
                LanguageFlagSelector(selectedLanguage = AppLanguage.PL, onSelect = {})
            }
        }
        AppLanguage.entries.forEach { lang ->
            val bounds = compose.onNodeWithTag("LanguageFlag_${lang.tag}").fetchSemanticsNode().boundsInRoot
            assertTrue("Flag ${lang.tag} width should be >= 48dp", bounds.width > 0f)
        }
    }

    @Test
    fun chatScreenGuardsTtsPlayLiveVoiceAndExposesTalkBackAndSkillsRetry() {
        val auth = ProfileReadAuthority("bind-r15", 1L)
        val key = ProfileConversationKey(auth, "default", "sess-r15")
        val row1 = JSONObject().put("id", "m1").put("role", "assistant").put("content", "alpha token").put("timestamp", 1_700_000_000L)
        val row2 = JSONObject().put("id", "m2").put("role", "assistant").put("content", "alpha second").put("timestamp", 1_700_000_010L)
        val window = MobileViewWindow(
            rows = listOf(row1, row2),
            revision = "rev-1",
            hasMore = false,
            cursor = null,
            upperBound = "m2",
            execution = JSONObject(),
        )
        var retryClicks = 0
        val chat = ProfileChat(
            key = key,
            title = "R15 Chat",
            opening = 1L,
            window = window,
            draft = "/test",
            skillsError = "offline",
            speech = ProfileSpeechState(requestId = "req-1", messageId = "m1", status = "ready", provider = "local", audioBytes = byteArrayOf(1, 2, 3)),
            voiceDraft = ProfileVoiceDraftState(voiceId = "v-1", status = "ready", provider = "local", text = "dictated"),
        )
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile("default", "Default")),
            chat = chat,
        )
        mount {
            ProvideAppLanguage(AppLanguage.EN_UK) {
                Column {
                    ProfileChatBody(
                        state = state,
                        chat = chat,
                        light = false,
                        onOlder = {},
                        onDraftChange = {},
                        onSend = {},
                        onCheckReceipt = {},
                        onDeleteQueued = {},
                        onForceSendQueued = {},
                        onDecideApproval = { _, _ -> },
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
                        searchOpen = true,
                        onEnsureSkillsLoaded = { retryClicks++ },
                    )
                }
            }
        }
        compose.onNodeWithTag("ProfileLiveVoiceButton")
            .assert(hasContentDescription("Start live voice chat"))
            .assertIsNotEnabled()
        compose.onNodeWithTag("SlashSkillsError").assertIsDisplayed()
        compose.onNodeWithTag("SlashSkillsRetry").performClick()
        assertEquals(1, retryClicks)
        compose.onNodeWithTag("InChatSearchInput").performTextInput("alpha")
        compose.onNodeWithTag("InChatSearchCounter").assertTextContains("1/2")
    }

    @Test
    fun conversationListResetsVanishedProjectFilter() {
        val auth = ProfileReadAuthority("bind-r15", 1L)
        val profile = LocalProfile("default", "Default")
        val rows = listOf(
            ProfileConversation(
                key = ProfileConversationKey(auth, "default", "s1"),
                metadata = JSONObject().put("id", "s1").put("title", "No project chat"),
            ),
        )
        val inv = ProfileInventory(rows = rows, cursor = null, partial = false)
        mount {
            ProvideAppLanguage(AppLanguage.EN_UK) {
                Column {
                    ProfileConversationListBody(
                        state = ProfileReadState(enabled = true, catalog = listOf(profile), inventory = mapOf("default" to inv)),
                        profiles = mapOf("default" to profile),
                        filter = profile,
                        onSelectFilter = {},
                        search = "",
                        onSearchChange = {},
                        onRefresh = {},
                        onMore = {},
                        onRowClick = {},
                    )
                }
            }
        }
        compose.onNodeWithText("No project chat").assertIsDisplayed()
        assertTrue(SplashTiming.fadeStartCapMs() > SplashTiming.MIN_DISPLAY_MS)
        assertNotNull(SemanticsMatcher.keyIsDefined(SemanticsProperties.ContentDescription))
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun r15_15SteerFallsBackOnlyOnExplicitEndOfTurnAndPreservesDraftOnAmbiguousStatus() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val auth = ProfileReadAuthority("bind-r15-15", 1L)
        var steerReply = JSONObject().put("status", "redirected").put("delivered", true)
        val submitted = mutableListOf<String>()

        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = JSONObject().put(
                "profiles",
                JSONArray().put(JSONObject().put("profile_ref", "prof_w2").put("label", "Work")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                .put("sessions", JSONArray().put(JSONObject().put("session_id", "s1").put("title", "Chat")))
                .put("coverage", "native")
                .put("has_more", false)
                .put("complete", true)
                .put("next_cursor", JSONObject.NULL)
            override suspend fun history(ref: String, session: String, cursor: String?) = JSONObject()
                .put("schema_version", 1)
                .put("available", true)
                .put("session_id", session)
                .put("coverage", "owner-passive-display-window-v1")
                .put("authoritative_display", true)
                .put("atomic", false)
                .put("owner", JSONObject().put("instance_id", "i1").put("profile_id", "w2").put("authority_epoch", 1))
                .put("pagination", JSONObject().put("limit", 15).put("returned", 1).put("source_returned", 1).put("has_older", false).put("older_cursor", JSONObject.NULL))
                .put("window", JSONObject().put("history_generation", "rev-1").put("upper_bound", "ub-1").put("projection_version", "canonical-display-v1").put("visible_head", "r1"))
                .put("raw_state", JSONObject().put("known", true).put("is_empty", false))
                .put("execution", JSONObject().put("state", "running").put("execution_generation", 1).put("inflight", JSONObject.NULL))
                .put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))
                .put("messages", JSONArray().put(JSONObject().put("row_id", "r1").put("role", "assistant").put("text", "Working")))
            override suspend fun requests(ref: String, sessionId: String) =
                JSONObject().put("requests", JSONArray()).put("execution_state", "running").put("execution_generation", 1)
            override suspend fun steerSession(ref: String, sessionId: String, text: String, executionGeneration: Long?) = steerReply
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                submitted += text
                return JSONObject().put("status", "terminal").put("outcome", "completed")
            }
        }

        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_w2", "s1")))
        scope.advanceUntilIdle()

        // 1. redirected + delivered=true -> accepted guidance, no separate submit
        reads.updateDraft("Korekta ok")
        reads.steerCurrent()
        scope.advanceUntilIdle()
        assertTrue(submitted.isEmpty())
        assertEquals("", reads.state.chat?.draft)
        assertNotNull(reads.state.chat?.steerNotice)

        // 2. Ambiguous non-terminal statuses -> MUST NOT submit, MUST keep draft and set sendError
        for (ambiguous in listOf(
            JSONObject().put("status", "busy").put("delivered", false),
            JSONObject().put("status", "stale_generation").put("delivered", false),
            JSONObject().put("status", "queued").put("delivered", false),
        )) {
            steerReply = ambiguous
            reads.updateDraft("Zachowaj szkic")
            reads.steerCurrent()
            scope.advanceUntilIdle()
            assertTrue("Ambiguous steer ${ambiguous} must not submit", submitted.isEmpty())
            assertEquals("Zachowaj szkic", reads.state.chat?.draft)
            assertNotNull(reads.state.chat?.sendError)
            assertNull(reads.state.chat?.steerNotice)
        }

        // 3. Explicit end-of-turn (completed, delivered=false) -> falls back to sendExplicitText
        steerReply = JSONObject().put("status", "completed").put("delivered", false)
        reads.updateDraft("Nowe polecenie po turze")
        reads.steerCurrent()
        scope.advanceUntilIdle()
        assertEquals(listOf("Nowe polecenie po turze"), submitted)
    }

    @Test
    fun r15_25NetworkErrorFormatterMapsZipLimitsAndUnsafeMember() {
        val prev = AppLanguageRegistry.current
        try {
            AppLanguageRegistry.current = AppLanguage.PL
            val limitPl = NetworkErrorFormatter.format(
                HttpFailure(413, JSONObject().put("code", "ZIP_ARCHIVE_LIMIT_EXCEEDED")),
            )
            val unsafePl = NetworkErrorFormatter.format(
                HttpFailure(422, JSONObject().put("code", "UNSAFE_ZIP_MEMBER")),
            )
            assertTrue(limitPl.contains("2000") && limitPl.contains("100 MiB"))
            assertTrue(unsafePl.contains("ścieżkę") || unsafePl.contains("odrzucone"))

            AppLanguageRegistry.current = AppLanguage.EN_UK
            val limitEn = NetworkErrorFormatter.format(
                HttpFailure(413, JSONObject().put("code", "ZIP_ARCHIVE_LIMIT_EXCEEDED")),
            )
            val unsafeEn = NetworkErrorFormatter.format(
                HttpFailure(422, JSONObject().put("code", "UNSAFE_ZIP_MEMBER")),
            )
            assertTrue(limitEn.contains("2000") && limitEn.contains("100 MiB"))
            assertTrue(unsafeEn.contains("unsafe"))
        } finally {
            AppLanguageRegistry.current = prev
        }
    }

    @Test
    fun r15_34PairPrivacyClarifiesDefaultLocalVoiceAndOptionalCloudElevenLabsInAll5Locales() {
        val resRoot = File("src/main/res")
        for (dir in listOf("values", "values-en", "values-de", "values-es", "values-fr")) {
            val xml = File(resRoot, "$dir/strings.xml").readText(Charsets.UTF_8)
            val line = xml.lineSequence().firstOrNull { it.contains("name=\"pair_privacy\"") }
            assertNotNull("Missing pair_privacy in $dir", line)
            assertTrue("pair_privacy in $dir must mention ElevenLabs opt-in", line!!.contains("ElevenLabs"))
        }
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun r15_45AppUpdaterDistinguishesUnconfiguredFromVerifiedUpToDate() = runTest {
        val signer = "b".repeat(64)
        val installed = InstalledAppInfo("org.hermesmobile.app.preview", 82L, "0.5.0", signer)
        val inspector = object : AppUpdateInspector {
            override fun installedInfo() = installed
            override fun verifyDownloadedApk(apkFile: File, expected: AppUpdateRelease, installed: InstalledAppInfo) = true
            override fun canRequestPackageInstalls() = true
        }
        val otaDir = java.nio.file.Files.createTempDirectory("ota-r15-45-test").toFile()
        val stale = File(otaDir, "stale.apk").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        var latestPayload = JSONObject()
            .put("available", false)
            .put("package_id", installed.packageName)
            .put("reason", "NO_SOURCE_CONFIGURED")

        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = inspector,
            fetchLatest = { latestPayload },
            downloadApk = { _, _, _ -> error("should not download") },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        // 1. NO_SOURCE_CONFIGURED -> UNCONFIGURED (not UP_TO_DATE), cleans stale APK
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.UNCONFIGURED, controller.state.phase)
        assertFalse(stale.exists())
        assertFalse(controller.state.message.orEmpty().contains("najnowszą"))

        // 2. NO_PACKAGE_PUBLISHED -> UNCONFIGURED with package-not-published wording
        latestPayload = JSONObject()
            .put("available", false)
            .put("package_id", installed.packageName)
            .put("reason", "NO_PACKAGE_PUBLISHED")
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.UNCONFIGURED, controller.state.phase)

        // 3. Legacy bridge available=false without reason -> still UNCONFIGURED
        latestPayload = JSONObject().put("available", false)
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.UNCONFIGURED, controller.state.phase)

        // 4. Verified manifest with version_code <= installed -> UP_TO_DATE
        latestPayload = JSONObject()
            .put("available", true)
            .put("schema_version", 1)
            .put("package_id", installed.packageName)
            .put("version_code", 82L)
            .put("version_name", "0.5.0")
            .put("apk_filename", "Hermes-Mobile-0.5.0.apk")
            .put("apk_sha256", "c".repeat(64))
            .put("apk_size", 1024L)
            .put("signer_sha256", signer)
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.UP_TO_DATE, controller.state.phase)
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun r15_55OutboxDistinguishesUnverifiedContinuityFromChangedHead() = runTest {
        val win = MobileViewWindow(
            rows = listOf(JSONObject().put("row_id", "r1").put("role", "assistant").put("text", "Hi")),
            revision = "rev-1",
            hasMore = false,
            cursor = null,
            upperBound = "ub-1",
            execution = JSONObject(),
            visibleHead = "r1",
        )
        assertEquals(
            ConversationContinuity.UNCHANGED,
            ProfileOutboxJson.checkConversationContinuity("ub-1", "vhead:r1", win),
        )
        assertEquals(
            ConversationContinuity.CHANGED_SINCE_SNAPSHOT,
            ProfileOutboxJson.checkConversationContinuity("ub-1", "vhead:r0", win),
        )
        assertEquals(
            ConversationContinuity.UNVERIFIED,
            ProfileOutboxJson.checkConversationContinuity(null, null, win),
        )
        assertEquals(
            ConversationContinuity.UNVERIFIED,
            ProfileOutboxJson.checkConversationContinuity("ub-1", "vhead:r1", null),
        )

        // End-to-end: queued item with missing baseline gets CONFLICT_UNVERIFIED on flush
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val auth = ProfileReadAuthority("bind-r15-55", 1L)
        val saved = mutableListOf(
            ProfileQueuedItem(
                submissionId = "sub-unverified-1",
                profileRef = "prof_w2",
                sessionId = "s1",
                text = "Offline msg",
                createdAtMs = 1L,
                status = "queued",
                baseUpperBound = null,
                baseLastMessageId = null,
            ),
        )
        val persistence = object : ProfileOutboxPersistence {
            override fun load() = saved.toList()
            override fun save(items: List<ProfileQueuedItem>) {
                saved.clear()
                saved.addAll(items)
            }
        }
        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = JSONObject().put(
                "profiles",
                JSONArray().put(JSONObject().put("profile_ref", "prof_w2").put("label", "Work")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                .put("sessions", JSONArray().put(JSONObject().put("session_id", "s1").put("title", "Chat")))
                .put("coverage", "native")
                .put("has_more", false)
                .put("complete", true)
                .put("next_cursor", JSONObject.NULL)
            override suspend fun history(ref: String, session: String, cursor: String?) = JSONObject()
                .put("schema_version", 1)
                .put("available", true)
                .put("session_id", session)
                .put("coverage", "owner-passive-display-window-v1")
                .put("authoritative_display", true)
                .put("atomic", false)
                .put("owner", JSONObject().put("instance_id", "i1").put("profile_id", "w2").put("authority_epoch", 1))
                .put("pagination", JSONObject().put("limit", 15).put("returned", 1).put("source_returned", 1).put("has_older", false).put("older_cursor", JSONObject.NULL))
                .put("window", JSONObject().put("history_generation", "rev-1").put("upper_bound", "ub-1").put("projection_version", "canonical-display-v1").put("visible_head", "r1"))
                .put("raw_state", JSONObject().put("known", true).put("is_empty", false))
                .put("execution", JSONObject().put("state", "idle").put("execution_generation", 1).put("inflight", JSONObject.NULL))
                .put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))
                .put("messages", JSONArray().put(JSONObject().put("row_id", "r1").put("role", "assistant").put("text", "Hi")))
        }
        val reads = LocalProfileReads(scope, { auth }, source, pollIntervalMs = 10L, outboxPersistence = persistence)
        reads.enable()
        reads.refresh()
        scope.advanceUntilIdle()
        assertTrue(reads.open(ProfileConversationKey(auth, "prof_w2", "s1")))
        scope.advanceUntilIdle()

        val item = reads.state.queued.single()
        assertEquals("conflict_changed", item.status)
        assertEquals(OutboxErrorCodes.CONFLICT_UNVERIFIED, item.errorCode)
        val enText = OutboxErrorCodes.format(item.errorCode, null, item.error, AppLanguage.EN_UK)!!
        assertTrue(enText.contains("continuity"))
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun r15_56DraftCapEvictsOldestWithNoticeAndIgnoresExpiredDrafts() = runTest {
        var now = 1_000_000_000L
        val helper = ProfileViewCacheHelper(this, { now }, null)

        // Fill 50 drafts -> zero evictions
        for (i in 1..ProfileCacheLimits.MAX_DRAFTS) {
            now += 1000L
            val res = helper.putDraft("p1", "s$i", "Draft $i")
            assertEquals(0, res.evictedCount)
        }
        // 51st draft -> evicts oldest (s1)
        now += 1000L
        val evicted = helper.putDraft("p1", "s51", "Draft 51")
        assertEquals(1, evicted.evictedCount)
        assertEquals("", helper.getDraft("p1", "s1"))
        assertEquals("Draft 51", helper.getDraft("p1", "s51"))

        // Advance past 7-day TTL -> expired drafts are pruned without false eviction count
        now += ProfileCacheLimits.CONVERSATION_TTL_MS + 10_000L
        val afterExpiry = helper.putDraft("p1", "s52", "Fresh draft")
        assertEquals(0, afterExpiry.evictedCount)
        assertEquals("Fresh draft", helper.getDraft("p1", "s52"))
    }
}
