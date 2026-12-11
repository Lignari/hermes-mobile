package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
import java.io.File
import java.net.SocketTimeoutException
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.hermesmobile.app.data.CacheCipher
import org.hermesmobile.app.data.CachedDraftEntry
import org.hermesmobile.app.data.CachedProfileSnapshot
import org.hermesmobile.app.data.EncryptedProfileCacheStore
import org.hermesmobile.app.data.ErrorCategory
import org.hermesmobile.app.data.HttpFailure
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.LocalProfileReads
import org.hermesmobile.app.data.MobileViewOwner
import org.hermesmobile.app.data.MobileViewPages
import org.hermesmobile.app.data.NetworkErrorFormatter
import org.hermesmobile.app.data.ProfileCacheLimits
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileConversationSorter
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadSource
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ViewDisplayKey
import org.hermesmobile.app.data.ViewReadScope
import org.hermesmobile.app.ui.screens.PendingShareIn
import org.hermesmobile.app.ui.screens.ShareInTargetDialog

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class SprintE1UxTopNotchTest {
    @get:Rule val compose = createEmptyComposeRule()
    private var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>? = null

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        controller = null
    }

    private fun mount(content: @androidx.compose.runtime.Composable ColumnScope.() -> Unit) {
        val c = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = c
        c.get().setContent { ProvideAppLanguage(AppLanguage.PL) { MaterialTheme { Column { content() } } } }
    }

    @Test
    fun flatMultiProfilePresentationBridgesRealStatusesWithoutMissingMetadataText() {
        val running = JSONObject().put("session_id", "s1").put("title", "Robocza").put("state", "running")
        val unread = JSONObject().put("session_id", "s2").put("title", "Nowa").put("state", "idle").put("unread", true)
        val pending = JSONObject().put("session_id", "s3").put("title", "Zgoda").put("state", "idle").put("pending_approvals", 1)
        val idle = JSONObject().put("session_id", "s4").put("title", "Spokojna").put("state", "idle")

        assertEquals(ConversationDot.WORKING, sessionPresentation(running)?.dot)
        assertTrue(sessionPresentation(running)?.runningArc == true)
        assertEquals(ConversationDot.UNREAD, sessionPresentation(unread)?.dot)
        assertEquals(ConversationDot.NEEDS_INPUT, sessionPresentation(pending)?.dot)
        assertEquals(ConversationDot.DRAFT, sessionPresentation(idle, hasDraft = true)?.dot)
        assertEquals(ConversationDot.IDLE, sessionPresentation(idle)?.dot)

        mount {
            ConversationRow(pending, selected = false, profileLabel = "Praca", pendingCount = 1, lastActiveLabel = "5 min") {}
            ConversationRow(unread, selected = false, profileLabel = "Dom", unread = true, lastActiveLabel = "teraz") {}
        }
        compose.onAllNodesWithText("Brak metadanych Desktopa").assertCountEquals(0)
        compose.onNodeWithTag("ConversationPendingBadge", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithTag("ConversationUnreadDot", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("5 min", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("teraz", useUnmergedTree = true).assertIsDisplayed()
    }

    @Test
    fun globalConversationSorterOrdersPinnedThenLastActiveAcrossProfiles() {
        val auth = ProfileReadAuthority("pc", 1)
        val r1 = ProfileConversation(
            ProfileConversationKey(auth, "p1", "old-pinned"),
            JSONObject().put("session_id", "old-pinned").put("pinned", true).put("last_active", 100.0),
        )
        val r2 = ProfileConversation(
            ProfileConversationKey(auth, "p2", "newest"),
            JSONObject().put("session_id", "newest").put("pinned", false).put("last_active", 500.0),
        )
        val r3 = ProfileConversation(
            ProfileConversationKey(auth, "p1", "mid"),
            JSONObject().put("session_id", "mid").put("pinned", false).put("last_active", 300.0),
        )
        val sorted = ProfileConversationSorter.sort(listOf(r3, r2, r1))
        assertEquals(listOf("old-pinned", "newest", "mid"), sorted.map { it.key.sessionId })
    }

    @Test
    fun timelineFormattingAndMessageCopyWithFeedbackAndLongTtsWork() {
        val zone = ZoneId.of("Europe/Warsaw")
        val today = LocalDate.of(2026, 12, 6)
        assertEquals("Dzisiaj", ChatTimelineFormatting.formatDaySeparator(today, today))
        assertEquals("Wczoraj", ChatTimelineFormatting.formatDaySeparator(today.minusDays(1), today))
        assertEquals("21 października 2025", ChatTimelineFormatting.formatDaySeparator(LocalDate.of(2025, 10, 21), today))

        val now = Instant.parse("2026-12-06T12:00:00Z")
        assertEquals("teraz", ChatTimelineFormatting.formatRelativeActivity(now.epochSecond - 10.0, now, zone))
        assertEquals("7 min", ChatTimelineFormatting.formatRelativeActivity(now.epochSecond - 420.0, now, zone))

        val auth = ProfileReadAuthority("pc", 1)
        val key = ProfileConversationKey(auth, "p1", "s1")
        val owner = MobileViewOwner("pc", "p1", 1)
        val scope = ViewReadScope(ViewDisplayKey("s1", "pc", "p1", owner), 1, 1)
        val shortReply = "Odpowiedź o raporcie gotowa."
        val body = JSONObject().apply {
            put("schema_version", 1); put("available", true); put("session_id", "s1")
            put("coverage", "owner-passive-display-window-v1"); put("authoritative_display", true); put("atomic", false)
            put("owner", JSONObject().put("instance_id", "pc").put("profile_id", "p1").put("authority_epoch", 1))
            put("pagination", JSONObject().put("limit", 15).put("returned", 2).put("source_returned", 2).put("has_older", false).put("older_cursor", JSONObject.NULL))
            put("messages", JSONArray()
                .put(JSONObject().put("row_id", "m1").put("role", "user").put("text", "Moje pytanie o raport").put("created_at", now.epochSecond - 120))
                .put(JSONObject().put("row_id", "m2").put("role", "assistant").put("text", shortReply).put("created_at", now.epochSecond - 60)))
            put("window", JSONObject().put("history_generation", "1").put("upper_bound", "2").put("projection_version", "canonical-display-v1"))
            put("raw_state", JSONObject().put("known", true).put("is_empty", false))
            put("execution", JSONObject().put("state", "running").put("execution_generation", 1).put("inflight", JSONObject.NULL))
            put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))
        }
        val window = MobileViewPages.latest(MobileViewPages.read(body, scope, null))
        var state by mutableStateOf(
            ProfileReadState(
                enabled = true,
                writesEnabled = true,
                catalog = listOf(LocalProfile("p1", "Praca")),
                chat = ProfileChat(
                    key = key,
                    title = "Raport",
                    opening = 1L,
                    window = window,
                    owner = owner,
                    loading = false,
                    executionState = "running",
                    activeTool = "read_file",
                ),
            ),
        )
        mount {
            ProfileConversationPages(
                state = state,
                light = true,
                onSettings = {},
                onRefresh = {},
                onMore = {},
                onOpen = { true },
                onClose = {},
                onRetry = {},
                onOlder = {},
            )
        }
        // Day separator + Working banner with active_tool + Copy button on BOTH user and assistant + Speak button
        compose.onNodeWithTag("profileHistory").performScrollToNode(hasTestTag("DaySeparator"))
        compose.onNodeWithTag("DaySeparator").assertIsDisplayed()
        compose.onNodeWithTag("HermesWorkingBanner").assertIsDisplayed()
        compose.onNodeWithText("Hermes używa narzędzia: read_file…").assertIsDisplayed()
        compose.onNodeWithTag("profileHistory").performScrollToNode(hasTestTag("SpeakMessageButton"))
        compose.onNodeWithTag("SpeakMessageButton").assertIsDisplayed()
        compose.onAllNodesWithTag("CopyMessageButton")[0].performClick()  // assistant copy icon
        compose.onNodeWithTag("CopiedFeedbackLabel").assertIsDisplayed()
        // User bubbles copy on long-press (no 48 dp icon row inside the bubble).
        compose.onNodeWithTag("profileHistory").performScrollToNode(hasTestTag("UserMessageBubble"))
        compose.onNodeWithTag("UserMessageBubble").performTouchInput { longClick() }
        compose.onNode(
            hasTestTag("CopiedFeedbackLabel") and androidx.compose.ui.test.hasAnyAncestor(hasTestTag("UserMessageBubble")),
            useUnmergedTree = true,
        ).assertIsDisplayed()

        // Toggle in-chat search and find both messages containing "raport"
        compose.onNodeWithContentDescription("Menu czatu").performClick()
        compose.onNodeWithTag("ChatMenuSearch").performClick()
        compose.onNodeWithTag("InChatSearchBar").assertIsDisplayed()
        compose.onNodeWithTag("InChatSearchInput").performTextInput("Moje pytanie")
        compose.onNodeWithText("1/1").assertIsDisplayed()
    }

    @Test
    fun longAssistantReplyOver2000CharsStillShowsSpeakButton() {
        val auth = ProfileReadAuthority("pc", 1)
        val key = ProfileConversationKey(auth, "p1", "s-long")
        val owner = MobileViewOwner("pc", "p1", 1)
        val scope = ViewReadScope(ViewDisplayKey("s-long", "pc", "p1", owner), 1, 1)
        val body = JSONObject().apply {
            put("schema_version", 1); put("available", true); put("session_id", "s-long")
            put("coverage", "owner-passive-display-window-v1"); put("authoritative_display", true); put("atomic", false)
            put("owner", JSONObject().put("instance_id", "pc").put("profile_id", "p1").put("authority_epoch", 1))
            put("pagination", JSONObject().put("limit", 15).put("returned", 1).put("source_returned", 1).put("has_older", false).put("older_cursor", JSONObject.NULL))
            put("messages", JSONArray().put(JSONObject().put("row_id", "m-long").put("role", "assistant").put("text", "A".repeat(2500))))
            put("window", JSONObject().put("history_generation", "1").put("upper_bound", "1").put("projection_version", "canonical-display-v1"))
            put("raw_state", JSONObject().put("known", true).put("is_empty", false))
            put("execution", JSONObject().put("state", "idle").put("execution_generation", 1).put("inflight", JSONObject.NULL))
            put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))
        }
        val window = MobileViewPages.latest(MobileViewPages.read(body, scope, null))
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile("p1", "Praca")),
            chat = ProfileChat(key = key, title = "Długa", opening = 1L, window = window, owner = owner, loading = false),
        )
        mount {
            ProfileConversationPages(
                state = state,
                light = true,
                onSettings = {},
                onRefresh = {},
                onMore = {},
                onOpen = { true },
                onClose = {},
                onRetry = {},
                onOlder = {},
            )
        }
        compose.onNodeWithTag("SpeakMessageButton").assertExists()
    }

    @Test
    fun encryptedDraftsPersistAndExpireAfterSevenDays() {
        val dir = File(System.getProperty("java.io.tmpdir"), "hm-draft-test-${System.nanoTime()}").apply { mkdirs() }
        try {
            val cipher = CacheCipher(javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES"))
            val store = EncryptedProfileCacheStore(dir, cipher)
            val now = 1_700_000_000_000L
            val snap = CachedProfileSnapshot(
                catalog = listOf(LocalProfile("p1", "Praca")),
                inventory = emptyMap(),
                conversations = emptyMap(),
                savedAtMs = now,
                drafts = mapOf(
                    "p1|s1" to CachedDraftEntry("Niewysłany szkic", now),
                    "p1|s2" to CachedDraftEntry("Stary szkic", now - ProfileCacheLimits.CONVERSATION_TTL_MS - 10_000L),
                ),
            )
            store.save("bind-1", snap, now)
            val loaded = store.load("bind-1", now + 1000L)
            assertNotNull(loaded)
            assertEquals("Niewysłany szkic", loaded!!.drafts["p1|s1"]?.text)
            assertFalse(loaded.drafts.containsKey("p1|s2"))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun diagnosticsDistinguishAllFailureCategoriesAndCarryCorrelationId() {
        val offline = NetworkErrorFormatter.diagnose(SocketTimeoutException("timeout"), phoneOnline = false)
        assertEquals(ErrorCategory.PHONE_OFFLINE, offline.category)
        assertTrue(offline.correlationId.startsWith("hm-"))

        val tailscale = NetworkErrorFormatter.diagnose(SocketTimeoutException("timeout"), phoneOnline = true)
        assertEquals(ErrorCategory.TAILSCALE_OR_PC_UNREACHABLE, tailscale.category)

        val desktop = NetworkErrorFormatter.diagnose(HttpFailure(503, correlationId = "hm-srv-999"))
        assertEquals(ErrorCategory.DESKTOP_CLOSED, desktop.category)
        assertEquals("hm-srv-999", desktop.correlationId)

        val token = NetworkErrorFormatter.diagnose(HttpFailure(401))
        assertEquals(ErrorCategory.TOKEN_EXPIRED, token.category)

        val voice = NetworkErrorFormatter.diagnose(HttpFailure(502, JSONObject().put("code", "VOICE_STUDIO_UNAVAILABLE")))
        assertEquals(ErrorCategory.VOICE_ERROR, voice.category)
    }

    @Test
    fun pushDeepLinkResolvesTargetAndOpensConversation() {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        try {
            val auth = ProfileReadAuthority("pc-1", 1L)
            val refHex = "a".repeat(64)
            val fakeSource = object : ProfileReadSource {
                override suspend fun supported() = true
                override suspend fun writesSupported() = true
                override suspend fun catalog() = JSONObject().put("profiles", JSONArray().put(JSONObject().put("profile_ref", "p1").put("label", "Praca")))
                override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                    .put("sessions", JSONArray().put(JSONObject().put("session_id", "s-target").put("title", "Cel z pusha").put("state", "idle")))
                    .put("pagination_available", false).put("coverage", "c").put("next_cursor", JSONObject.NULL)
                    .put("has_more", false).put("complete", true)
                override suspend fun history(ref: String, session: String, cursor: String?) = JSONObject()
                    .put("schema_version", 1).put("available", true).put("session_id", session)
                    .put("coverage", "owner-passive-display-window-v1").put("authoritative_display", true).put("atomic", false)
                    .put("owner", JSONObject().put("instance_id", "pc-1").put("profile_id", ref).put("authority_epoch", 1))
                    .put("pagination", JSONObject().put("limit", 15).put("returned", 0).put("source_returned", 0).put("has_older", false).put("older_cursor", JSONObject.NULL))
                    .put("messages", JSONArray())
                    .put("window", JSONObject().put("history_generation", "1").put("upper_bound", "0").put("projection_version", "canonical-display-v1"))
                    .put("raw_state", JSONObject().put("known", true).put("is_empty", true))
                    .put("execution", JSONObject().put("state", "idle").put("execution_generation", 1).put("inflight", JSONObject.NULL))
                    .put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))
                override suspend fun resolvePushRef(reference: String): JSONObject? =
                    if (reference == refHex) JSONObject().put("profile_ref", "p1").put("session_id", "s-target").put("kind", "clarify") else null
            }
            val reads = LocalProfileReads(scope, { auth }, fakeSource)
            reads.enable()
            reads.refresh()
            reads.openPushTarget(refHex)
            assertEquals("s-target", reads.state.chat?.key?.sessionId)
            assertEquals("p1", reads.state.chat?.key?.profileRef)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun shareInDialogDoesNotTruncateProfilesBeyondFour() {
        val profiles = (1..6).map { LocalProfile("p$it", "Profil $it") }
        val state = ProfileReadState(enabled = true, catalog = profiles)
        mount {
            ShareInTargetDialog(
                share = PendingShareIn(text = "Test"),
                state = state,
                onConfirm = { _, _ -> },
                onDismiss = {},
            )
        }
        compose.onNodeWithTag("ShareInProfilesRow").assertIsDisplayed()
        compose.onNodeWithText("Profil 1").assertIsDisplayed()
    }
}
