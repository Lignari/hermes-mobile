package org.hermesmobile.app

import android.Manifest
import android.app.Application
import android.app.NotificationManager
import android.content.Context
import kotlinx.coroutines.Dispatchers
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.WakeCredentials
import org.hermesmobile.app.data.WakeTokenPersistence
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

/** Direct Tailscale notification channel: gating, privacy allowlist and zero third-party SDKs. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, instrumentedPackages = ["org.hermesmobile.app.data"])
class MobilePushPrivacyTest {
    private lateinit var app: MobileApp
    private val ref = "a".repeat(64)
    private var fakeWakeCreds: WakeCredentials? = null

    @Before fun setup() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.EN_UK
        fakeWakeCreds = null
        app = MobileApp()
        ReflectionHelpers.callInstanceMethod<Void>(app, "attach",
            ReflectionHelpers.ClassParameter.from(Context::class.java, RuntimeEnvironment.getApplication()))
        val store = object : LocalStore {
            override fun load() = JSONObject()
            override fun save(data: JSONObject) = Unit
            override fun clear() = Unit
        }
        val wakeStore = object : WakeTokenPersistence {
            override fun load(): WakeCredentials? = fakeWakeCreds
            override fun save(creds: WakeCredentials) { fakeWakeCreds = creds }
            override fun clear() { fakeWakeCreds = null }
        }
        ReflectionHelpers.setField(app, "repository", MobileRepository(store, Dispatchers.Main.immediate, wakeStore = wakeStore))
    }

    private fun wakeToken(present: Boolean = true) {
        fakeWakeCreds = if (present) {
            WakeCredentials("https://hermes.ts.net:8443", "pin-hash", "wk1_test_token_1234567890", "bind-1")
        } else null
    }

    private fun paired(value: Boolean = true) {
        ReflectionHelpers.getField<androidx.compose.runtime.MutableState<Boolean>>(app.repository, "paired\$delegate").value = value
    }

    private fun consent() {
        shadowOf(RuntimeEnvironment.getApplication()).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
    }

    private fun startedService() = shadowOf(RuntimeEnvironment.getApplication()).peekNextStartedService()

    private fun frame(json: String) = MobilePush.parseWakeFrame(json)

    @Test fun unpairedDeviceDoesNotStartStreamAndClearsCursor() {
        val prefs = app.getSharedPreferences("notification_stream", Context.MODE_PRIVATE)
        prefs.edit().putLong("last_seq", 99L).commit()
        consent()
        MobilePush.initialize(app)
        assertNull(startedService())
        assertFalse(prefs.contains("last_seq"))
        assertTrue(app.repository.pushStatus.contains("pair", ignoreCase = true))
    }

    @Test fun pairedConsentedDeviceStartsStream() {
        paired(); consent(); wakeToken(true)
        MobilePush.initialize(app)
        val intent = startedService()
        assertNotNull(intent)
        assertEquals(NotificationStreamService::class.java.name, intent!!.component?.className)
    }

    @Test fun pairedDeviceWithoutWakeTokenDoesNotStartStream() {
        paired(); consent(); wakeToken(false)
        MobilePush.initialize(app)
        assertNull(startedService())
        assertTrue(app.repository.pushStatus.contains("unlock", ignoreCase = true))
    }

    @Test fun lockedBootWakeCredentialsCanStartStreamAndNotifyWithoutMobileEnc() {
        paired(false); consent(); wakeToken(true)
        MobilePush.initialize(app)
        val intent = startedService()
        assertNotNull(intent)
        assertEquals(NotificationStreamService::class.java.name, intent!!.component?.className)
        val manager = app.getSystemService(NotificationManager::class.java)
        MobilePush.notify(app, ref, "approval")
        assertEquals(1, shadowOf(manager).size())
        val posted = shadowOf(manager).allNotifications.single()
        assertEquals("Hermes", posted.extras.getString(android.app.Notification.EXTRA_TITLE))
    }

    @Test fun pairedDeviceWithoutNotificationPermissionDoesNotStartStream() {
        paired()
        MobilePush.initialize(app)
        assertNull(startedService())
        assertTrue(app.repository.pushStatus.contains("permission", ignoreCase = true))
    }

    @Test fun systemNotificationSwitchBlocksStream() {
        paired(); consent()
        shadowOf(app.getSystemService(NotificationManager::class.java)).setNotificationsEnabled(false)
        MobilePush.initialize(app)
        assertNull(startedService())
    }

    @Test @Config(sdk = [32]) fun legacyAndroidRequiresExplicitConsent() {
        assertFalse("Android 12 default notification permission is not consent", MobilePush.notificationsAllowed(app))
        app.getSharedPreferences("ui_preferences", Context.MODE_PRIVATE).edit().putBoolean("legacy_push_consent", true).commit()
        assertTrue(MobilePush.notificationsAllowed(app))
        shadowOf(app.getSystemService(NotificationManager::class.java)).setNotificationsEnabled(false)
        assertFalse(MobilePush.notificationsAllowed(app))
    }

    @Test fun userToggleOffBlocksStream() {
        paired(); consent()
        app.getSharedPreferences("ui_preferences", Context.MODE_PRIVATE).edit()
            .putBoolean("background_notifications_enabled", false).commit()
        MobilePush.initialize(app)
        assertNull(startedService())
        assertTrue(app.repository.pushStatus.contains("disabled", ignoreCase = true))
    }

    @Test fun validWakeFrameIsAccepted() {
        val parsed = frame("""{"wake":"1","request_ref":"$ref","kind":"approval","seq":1780000000123}""")
        assertNotNull(parsed)
        assertEquals(ref, parsed!!.requestRef)
        assertEquals("approval", parsed.kind)
        assertEquals(1780000000123L, parsed.seq)
        assertNotNull(frame("""{"wake":"1","kind":"test"}"""))
        assertNotNull(frame("""{"wake":"1","kind":"activity","seq":1780000000124}"""))
    }

    @Test fun activeSessionsInboxNotificationExcludesSealedAndCancelsWhenEmpty() {
        paired(false); consent(); wakeToken(true)
        val normalRef = "lp-11111111-2222-3333-4444-555555555555"
        val sealedRef = "lp-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        val raw = """
            {"sessions":[
              {"profile_ref":"$normalRef","profile_label":"Work","session_id":"s-1","chat_title":"Deploy API","state":"running","active_tool":"terminal","needs_input":false,"pending_count":0},
              {"profile_ref":"$sealedRef","profile_label":"Vault","session_id":"s-2","chat_title":"Secret","state":"waiting_approval","active_tool":"terminal","needs_input":true,"pending_count":1}
            ]}
        """.trimIndent()
        val parsed = MobilePush.parseSafeActiveSessions(raw, localSealedProfiles = setOf(sealedRef))
        assertEquals(1, parsed.size)
        assertEquals(normalRef, parsed.single().profileRef)

        val manager = app.getSystemService(NotificationManager::class.java)
        MobilePush.updateActiveChatsNotification(app, parsed)
        val activeNotif = shadowOf(manager).getNotification(MobilePush.ACTIVE_CHATS_NOTIFICATION_ID)
        assertNotNull(activeNotif)
        assertTrue(activeNotif!!.extras.getString(android.app.Notification.EXTRA_TEXT).orEmpty().contains("Deploy API"))
        assertNotNull(activeNotif.publicVersion)
        assertEquals("Hermes", activeNotif.publicVersion.extras.getString(android.app.Notification.EXTRA_TITLE))

        MobilePush.updateActiveChatsNotification(app, emptyList())
        assertNull(shadowOf(manager).getNotification(MobilePush.ACTIVE_CHATS_NOTIFICATION_ID))
    }

    @Test fun pingAndGarbageAreIgnored() {
        assertNull(frame("""{"type":"ping"}"""))
        assertNull(frame("not json"))
        assertNull(frame("""{"wake":"0"}"""))
        assertNull(frame("""{}"""))
    }

    @Test fun contentFieldsAndBadValuesAreRejected() {
        for (key in listOf("title", "body", "text", "content", "session_id", "actions", "prompt_id")) {
            assertNull(key, frame("""{"wake":"1","kind":"approval","$key":"x"}"""))
        }
        assertNull(frame("""{"wake":"1","request_ref":"${"A".repeat(64)}"}"""))
        assertNull(frame("""{"wake":"1","request_ref":"abc"}"""))
        assertNull(frame("""{"wake":"1","kind":"SYNTHETIC_PRIVATE_TEXT"}"""))
        assertNull(frame("""{"wake":"1","seq":-1}"""))
    }

    @Test fun notifyRespectsPairingAndPermission() {
        val manager = app.getSystemService(NotificationManager::class.java)
        MobilePush.notify(app, ref, "approval")
        assertEquals(0, shadowOf(manager).size())
        paired()
        MobilePush.notify(app, ref, "approval")
        assertEquals(0, shadowOf(manager).size())
        consent()
        MobilePush.notify(app, ref, "approval")
        assertEquals(1, shadowOf(manager).size())
    }

    @Test fun notifyShowsChatTitleAndStatusPrivatelyAndKeepsLockscreenGeneric() {
        paired(); consent()
        val manager = app.getSystemService(NotificationManager::class.java)
        val pref = "lp-11111111-2222-3333-4444-555555555555"
        MobilePush.notify(
            app = app,
            ref = ref,
            type = "approval",
            chatTitle = "Spring review",
            profileLabel = "Workspace",
            profileRef = pref,
            sessionId = "sess-42",
        )
        val posted = shadowOf(manager).allNotifications.single()
        assertEquals("Workspace • Spring review", posted.extras.getString(android.app.Notification.EXTRA_TITLE))
        assertEquals("Waiting for your decision", posted.extras.getString(android.app.Notification.EXTRA_TEXT))
        assertEquals(1, posted.actions.size)
        assertEquals("Review request", posted.actions.single().title.toString())
        assertTrue(posted.actions.single().isAuthenticationRequired)
        assertNotNull(posted.publicVersion)
        assertEquals("Hermes", posted.publicVersion.extras.getString(android.app.Notification.EXTRA_TITLE))
        val launchIntent = shadowOf(posted.contentIntent).savedIntent
        assertEquals(pref, launchIntent.getStringExtra("profile_ref"))
        assertEquals("sess-42", launchIntent.getStringExtra("session_id"))
        assertNull(launchIntent.getStringExtra("chat_title"))
        assertTrue(MobilePush.isValidInternalIntentNonce(launchIntent.getStringExtra(MobilePush.INTERNAL_INTENT_NONCE_EXTRA)))
    }

    @Test fun wakePreviewAllowsNormalProfileAndHardBlocksSealedProfiles() {
        val normalRef = "lp-11111111-2222-3333-4444-555555555555"
        val sealedRef = "lp-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

        val normal = MobilePush.resolveSafeWakePreview(
            """{"sealed":false,"profile_ref":"$normalRef","session_id":"s-1","profile_label":"Work","chat_title":"Sprint plan"}""",
            localSealedProfiles = setOf(sealedRef),
        )
        assertEquals("Sprint plan", normal.chatTitle)
        assertEquals("Work", normal.profileLabel)
        assertEquals(normalRef, normal.profileRef)
        assertEquals("s-1", normal.sessionId)

        val serverSealed = MobilePush.resolveSafeWakePreview(
            """{"sealed":true,"profile_ref":"$sealedRef","session_id":"s-2","profile_label":"Vault","chat_title":"Top Secret"}""",
            localSealedProfiles = emptySet(),
        )
        assertNull(serverSealed.chatTitle)
        assertEquals("Vault", serverSealed.profileLabel)
        assertNull(serverSealed.profileRef)
        assertNull(serverSealed.sessionId)

        val clientSealed = MobilePush.resolveSafeWakePreview(
            """{"sealed":false,"profile_ref":"$sealedRef","session_id":"s-2","profile_label":"Vault","chat_title":"Top Secret"}""",
            localSealedProfiles = setOf(sealedRef),
        )
        assertNull(clientSealed.chatTitle)
        assertEquals("Vault", clientSealed.profileLabel)
        assertNull(clientSealed.profileRef)
        assertNull(clientSealed.sessionId)
    }

    @Test fun notifyShowsProfileOnlyForSealedAndProfileWithTitleForNormal() {
        paired(false); consent(); wakeToken(true) // App locked (Hardware Vault) — wake-only notifications still show!
        val manager = app.getSystemService(NotificationManager::class.java)
        MobilePush.notify(
            app = app,
            ref = "1".repeat(64),
            type = "approval",
            chatTitle = null,
            profileLabel = "Vault",
        )
        MobilePush.notify(
            app = app,
            ref = "2".repeat(64),
            type = "completed",
            chatTitle = null,
            profileLabel = "Hermes",
        )
        MobilePush.notify(
            app = app,
            ref = "3".repeat(64),
            type = "completed",
            chatTitle = "Spring review",
            profileLabel = "Workspace",
        )
        val posted = shadowOf(manager).allNotifications.associateBy { it.extras.getString(android.app.Notification.EXTRA_TITLE) }
        assertTrue(posted.containsKey("Hermes • Vault"))
        assertTrue(posted.containsKey("Hermes"))
        assertTrue(posted.containsKey("Workspace • Spring review"))
        posted.values.forEach { n ->
            assertNotNull(n.publicVersion)
            assertEquals("Hermes", n.publicVersion.extras.getString(android.app.Notification.EXTRA_TITLE))
        }
    }

    @Test fun streamAutoStopsOnAuthFailureAndStaysResilientOnTransientOrRestart() {
        // Sprint I (FR-055): Auth/revocation failures permanently stop the stream;
        // Hermes restarts (4001/1013) and transient network drops reconnect with bounded backoff.
        assertFalse(MobilePush.shouldStopStreamAfterClose(MobilePush.WS_CLOSE_HERMES_STOPPED, 0))
        assertFalse(MobilePush.shouldStopStreamAfterClose(1013, 0))
        assertTrue(MobilePush.shouldStopStreamAfterClose(4401, 0))
        assertTrue(MobilePush.shouldStopStreamAfterClose(401, 0))
        assertTrue(MobilePush.shouldStopStreamAfterClose(4403, 0))
        assertTrue(MobilePush.shouldStopStreamAfterClose(403, 0))
        assertFalse(MobilePush.shouldStopStreamAfterClose(-1, 1))
        assertFalse(MobilePush.shouldStopStreamAfterClose(1006, 2))
        assertFalse(MobilePush.shouldStopStreamAfterClose(-1, MobilePush.MAX_TRANSIENT_RECONNECT_ATTEMPTS))
        assertFalse(MobilePush.shouldStopStreamAfterClose(1006, MobilePush.MAX_TRANSIENT_RECONNECT_ATTEMPTS + 10))
    }

    @Test fun bootReceiverDoesNotStartPersistentServiceUnderT1Policy() {
        paired(); consent(); wakeToken(true)
        NotificationBootReceiver().onReceive(app, android.content.Intent(android.content.Intent.ACTION_BOOT_COMPLETED))
        assertNull(startedService())
    }

    @Test fun approvalNotificationUsesSinglePolishReviewActionWhenPolishSelected() {
        paired(); consent()
        org.hermesmobile.app.ui.UiPreferences(app).appLanguage = org.hermesmobile.app.ui.AppLanguage.PL
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.PL
        val manager = app.getSystemService(NotificationManager::class.java)
        MobilePush.notify(app = app, ref = ref, type = "approval", chatTitle = "Plan", profileLabel = "Work")
        val posted = shadowOf(manager).allNotifications.single()
        assertEquals("Czeka na Twoją decyzję", posted.extras.getString(android.app.Notification.EXTRA_TEXT))
        assertEquals(1, posted.actions.size)
        assertEquals("Przejrzyj prośbę", posted.actions.single().title.toString())
        assertTrue(posted.actions.single().isAuthenticationRequired)
    }

    @Test fun activeRefreshCoordinatorPreservesStickyClearAndRejectsStaleResponses() {
        val coord = ActiveRefreshCoordinator()
        // Terminal event (completed) arms sticky clear flag
        val seq1 = coord.beginRefresh(clearOnFinalFailure = true)
        assertTrue(coord.isCurrent(seq1))

        // Subsequent 'activity' wake arrives 100 ms later with clearOnFinalFailure=false
        val seq2 = coord.beginRefresh(clearOnFinalFailure = false)
        assertFalse("Older refresh sequence must no longer be current", coord.isCurrent(seq1))
        assertTrue(coord.isCurrent(seq2))

        // Slow stale response from seq1 must NOT clear sticky flag or apply
        assertFalse(coord.markSuccess(seq1))
        assertFalse(coord.consumeClearOnFinalFailure(seq1))

        // If seq2 exhausts retries while HTTP is failing, sticky clear flag MUST still fire!
        assertTrue("Sticky clearOnFinalFailure must survive superseding activity wake", coord.consumeClearOnFinalFailure(seq2))
        assertFalse("Consuming sticky clear flag resets it", coord.consumeClearOnFinalFailure(seq2))

        // A genuine HTTP success on current seq clears the sticky flag cleanly
        val seq3 = coord.beginRefresh(clearOnFinalFailure = true)
        val seq4 = coord.beginRefresh(clearOnFinalFailure = false)
        assertTrue(coord.markSuccess(seq4))
        assertFalse(coord.consumeClearOnFinalFailure(seq4))
        assertFalse(coord.isCurrent(seq3))
    }
}
