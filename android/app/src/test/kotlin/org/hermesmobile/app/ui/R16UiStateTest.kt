package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.hermesmobile.app.data.*
import org.hermesmobile.app.ui.screens.PushFilterControls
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
class R16UiStateTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: ActivityController<ComponentActivity>
    private val key = ProfileConversationKey(ProfileReadAuthority("fixture", 1), "p1", "s1")
    private val chat = ProfileChat(key, "Alpha", 1, loading = false)
    private fun row(name: String) = ProfileConversation(
        key.copy(sessionId = name), JSONObject().put("title", name).put("project_name", name),
    )
    private var state by mutableStateOf(ProfileReadState(
        enabled = true, writesEnabled = true, catalog = listOf(LocalProfile("p1", "Work")),
        inventory = mapOf("p1" to ProfileInventory(listOf(row("A"), row("B")), "more", true)),
        inventoryConfirmed = true, chat = chat,
    ))

    @Before fun start() {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
    }

    @After fun close() {
        controller.pause().stop().destroy()
    }

    private fun mount(content: @Composable () -> Unit) {
        controller.get().setContent { ProvideAppLanguage(AppLanguage.PL) { MaterialTheme { Column { content() } } } }
    }

    private fun pages(
        check: (String) -> Unit = {},
        restore: (String) -> Unit = {},
        retry: () -> Unit = {},
        create: (String, String) -> Unit = { _, _ -> },
        edit: (String) -> Unit = {},
    ) {
        mount {
            Column {
                ProfileConversationPages(
                    state, light = true, onSettings = {}, onRefresh = {}, onMore = {},
                    onOpen = { true }, onClose = {}, onRetry = {}, onOlder = {},
                    onCheckQueuedReceipt = check, onForceSendQueued = restore,
                    onRetryCreate = retry, onCreateSession = create, onEditVoiceDraft = edit,
                )
            }
        }
    }

    @Test fun reselectingCurrentChatViaPushReturnsFromListWithoutChangingOpening() {
        pages()
        compose.onNodeWithTag("ChatBackButton").performClick()
        compose.onNodeWithTag("ProfileChip_p1").assertIsDisplayed()
        compose.runOnIdle { state = state.copy(chat = chat.copy(draft = "still open")) }
        compose.onNodeWithTag("ProfileChip_p1").assertIsDisplayed()
        compose.runOnIdle { state = state.copy(openChatEvent = state.openChatEvent + 1) }
        compose.onNodeWithTag("ChatBackButton").assertIsDisplayed()
        compose.runOnIdle { assertEquals(chat.opening, state.chat?.opening) }
    }

    @Test fun pendingCreateRetryIsSeparateFromStartingAnotherConversation() {
        state = state.copy(chat = null, pendingCreate = PendingProfileCreate("p1", "Alpha", "req-1"))
        var retries = 0
        var creations = 0
        pages(retry = { retries++ }, create = { _, _ -> creations++ })
        compose.onNodeWithTag("RetryPendingCreate").assertTextContains("Alpha", substring = true).performClick()
        compose.runOnIdle { assertEquals(1, retries); assertEquals(0, creations) }
        compose.runOnIdle { state = state.copy(creating = true) }
        compose.onNodeWithTag("RetryPendingCreate").assertDoesNotExist()
    }

    @Test fun definiteCreateErrorRestoresTitleForCorrection() {
        state = state.copy(chat = null)
        pages(create = { _, _ -> state = state.copy(createError = "Try another title") })
        compose.onNodeWithTag("ProfileChip_p1").performClick()
        compose.onNodeWithContentDescription("Nowa rozmowa").performClick()
        val input = compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog()))
        input.performTextInput("Unsent title")
        compose.onNodeWithText("Utwórz rozmowę").performClick()
        input.assertTextContains("Unsent title")
    }

    @Test fun unknownQueueItemChecksReceiptAndExpiredFileOffersEditorInsteadOfRetry() {
        val item = ProfileQueuedItem("request", "p1", "s1", "message", 1, status = "unknown")
        var checked = ""
        var restored = ""
        state = state.copy(queued = listOf(item))
        pages(check = { checked = it }, restore = { restored = it })
        compose.onNodeWithText("Sprawdź status").performClick()
        compose.runOnIdle {
            assertEquals("request", checked)
            state = state.copy(queued = listOf(item.copy(
                status = "failed", errorCode = OutboxErrorCodes.ATTACHMENT_EXPIRED,
            )))
        }
        compose.onNodeWithText("Spróbuj ponownie").assertDoesNotExist()
        compose.onNodeWithText("Przywróć do edytora").performClick()
        compose.runOnIdle { assertEquals("request", restored) }
    }

    @Test fun anotherUnknownReceiptCanBeCheckedWithoutResendingEitherMessage() {
        val first = ProfileQueuedItem("first", "p1", "s1", "one", 1, status = "unknown")
        val second = first.copy(submissionId = "second", text = "two")
        state = state.copy(
            queued = listOf(first, second),
            chat = chat.copy(pendingSubmissionId = "first", sendStatus = "unknown"),
        )
        var checked = ""
        pages(check = { checked = it })
        val buttons = compose.onAllNodesWithText("Sprawdź status")
        buttons.assertCountEquals(2)
        compose.onNode(hasText("Sprawdź status") and hasAnyAncestor(hasTestTag("profileQueuedCard")))
            .performScrollTo().assertIsDisplayed().assertIsEnabled().performClick()
        compose.runOnIdle { assertEquals("second", checked) }
    }

    @Test fun oversizedTranscriptStaysEditableUntilItFitsTheComposer() {
        val voice = ProfileVoiceDraftState("voice", "ready", "Ł".repeat(16_385))
        state = state.copy(chat = chat.copy(voiceDraft = voice))
        pages(edit = { text -> state = state.copy(chat = chat.copy(voiceDraft = voice.copy(text = text))) })
        compose.onNodeWithText("Wstaw do wiadomości").assertIsNotEnabled()
        compose.onNodeWithTag("EditLongVoiceDraft").performTextReplacement("Reviewed")
        compose.onNodeWithTag("EditLongVoiceDraft").assertTextContains("Reviewed")
        compose.onNodeWithText("Wstaw do wiadomości").assertIsEnabled()
    }

    @Test fun pushWaitsForInitialReadAndFullProjectInventory() {
        var reloads = 0
        var loads = 0
        var projects: List<String>? = null
        mount {
            PushFilterControls(
                state, onScope = {}, onProfiles = {}, onProjects = { projects = it },
                onReload = { reloads++ }, onLoadAllProjects = { loads++ },
            )
        }
        compose.onNodeWithTag("PushScope_all").assertIsNotEnabled()
        compose.onNodeWithTag("PushProfile_p1").assertIsNotEnabled()
        compose.onNodeWithTag("RetryPushPreferences").performClick()
        compose.runOnIdle {
            assertEquals(1, reloads)
            state = state.copy(pushPreferences = ProfilePushPreferences(loaded = true))
        }
        compose.onNodeWithTag("PushScope_all").assertIsEnabled()
        compose.onNodeWithTag("PushProject_A").assertIsNotEnabled()
        compose.onNodeWithTag("LoadPushProjects").performClick()
        compose.runOnIdle {
            assertEquals(1, loads)
            state = state.copy(inventory = mapOf("p1" to ProfileInventory(listOf(row("A"), row("B"), row("C")), null, false)))
        }
        compose.onNodeWithTag("PushProject_A").assertIsEnabled().performClick()
        compose.runOnIdle {
            assertEquals(listOf("B", "C"), projects)
            state = state.copy(pushPreferences = state.pushPreferences.copy(loading = true))
        }
        compose.onNodeWithTag("PushProject_B").assertIsNotEnabled()
        compose.onNodeWithTag("PushScope_all").assertIsNotEnabled()
    }

    @Test fun timelineRecomputesAtMidnightAndAfterResumeInAnotherZone() {
        val warsaw = ZoneId.of("Europe/Warsaw")
        var clock = Clock.fixed(Instant.parse("2026-03-28T22:59:59Z"), warsaw)
        val before = TimelineDay.read(clock)
        assertEquals(1_000L, before.millisUntilTomorrow(clock))
        assertEquals(LocalDate.of(2026, 3, 28), before.date)
        mount { Text(rememberTimelineDay { clock }.date.toString()) }
        compose.onNodeWithText("2026-03-28").assertIsDisplayed()
        clock = Clock.fixed(Instant.parse("2026-03-28T23:00:00Z"), warsaw)
        compose.mainClock.advanceTimeBy(1_100)
        compose.onNodeWithText("2026-03-29").assertIsDisplayed()
        val after = TimelineDay.read(clock)
        assertEquals(23L * 3_600_000, after.millisUntilTomorrow(clock))
        assertEquals("Wczoraj", ChatTimelineFormatting.formatDaySeparator(before.date, after.date))
        clock = clock.withZone(ZoneId.of("America/New_York"))
        compose.runOnIdle { controller.pause().resume() }
        compose.onNodeWithText("2026-03-28").assertIsDisplayed()
    }

    @Test fun allFiveLocalesTranslateFreshnessAndOperationErrorsWithArguments() {
        val facts = ChatFreshnessFacts(
            block = ChatFreshnessBlock.HISTORY_UNAVAILABLE,
            lastConfirmedAt = Instant.parse("2026-09-10T13:30:00Z").atZone(ZoneId.of("UTC")),
            canCheckConnection = true,
        )
        val localized = AppLanguage.entries.map { chatFreshness(facts, it) }
        assertEquals(5, localized.map { it.explanation }.distinct().size)
        assertEquals(5, localized.map { it.actionLabel }.distinct().size)
        assertEquals(5, localized.map { it.statusLabel }.distinct().size)
        assertEquals(5, localized.map { it.lastConfirmedLabel }.distinct().size)
        localized.forEach { assertTrue(it.lastConfirmedLabel.orEmpty().contains("13:30")) }
        for (kind in ProfileOperationError.entries) {
            val errors = AppLanguage.entries.map { profileOperationError(kind, 503, "pending", "VoiceStudio", it) }
            assertEquals(kind.name, 5, errors.distinct().size)
            errors.forEach { assertTrue(it.contains(if (kind == ProfileOperationError.CREATE) "503" else "pending")) }
        }
    }
}
