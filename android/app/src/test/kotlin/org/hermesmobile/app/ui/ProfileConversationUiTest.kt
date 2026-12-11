package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.hermesmobile.app.data.*

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class ProfileConversationUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private val a = ProfileConversationKey(ProfileReadAuthority("fixture", 1), "opaque-1", "same")
    private val b = a.copy(profileRef = "opaque-2")
    private fun row(k: ProfileConversationKey) = ProfileConversation(k, JSONObject().put("session_id", "same").put("title", "Ten sam tytuł"))
    private var state by mutableStateOf(ProfileReadState(enabled = true,
        catalog = listOf(LocalProfile(a.profileRef, "Alfa"), LocalProfile(b.profileRef, "Beta")),
        inventory = mapOf(a.profileRef to ProfileInventory(listOf(row(a)), null, false), b.profileRef to ProfileInventory(listOf(row(b)), null, false))))
    private var opened: ProfileConversationKey? = null
    private var sentCount = 0
    private var checkedCount = 0
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>

    @Before fun mount() {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            ProvideAppLanguage(AppLanguage.PL) {
            MaterialTheme { Column {
                ProfileConversationPages(state, light = true, onSettings = {}, onRefresh = {}, onMore = {},
                    onOpen = { key -> opened = key; state = state.copy(chat = ProfileChat(key, "Ten sam tytuł", 1, loading = false)); true },
                    onClose = { state = state.copy(chat = null) }, onRetry = {}, onOlder = {}, onReturnToLegacy = {},
                    onDraftChange = { next -> state = state.copy(chat = state.chat?.copy(draft = next)) },
                    onSend = { sentCount++ },
                    onCheckReceipt = { checkedCount++ })
            } }
            }
        }
    }
    @After fun close() { if (::controller.isInitialized) controller.pause().stop().destroy() }

    @Test fun labelsDisambiguateRowsAndFilterChoosesTheOpaqueAddress() {
        compose.onAllNodesWithText("Ten sam tytuł").assertCountEquals(2)
        compose.onNodeWithTag("ProfileChip_${b.profileRef}").performClick()
        compose.onAllNodesWithText("Ten sam tytuł").assertCountEquals(1)
        compose.onNodeWithText("Ten sam tytuł").performClick()
        compose.runOnIdle { assertEquals(b, opened) }
        compose.onNodeWithText("Beta ·", substring = true, useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("Tylko odczyt", substring = true).assertIsDisplayed()
    }

    @Test fun newFromAllRequiresSelectionAndOffersNoWrite() {
        compose.onNodeWithContentDescription("Hermes").assertIsDisplayed()
        compose.onNodeWithContentDescription("Odśwież profile i rozmowy").assertIsDisplayed()
        compose.onNodeWithContentDescription("Ustawienia").assertIsDisplayed()
        compose.onNodeWithContentDescription("Nowa rozmowa").performClick()
        compose.onNodeWithText("Wybierz profil dla nowej rozmowy").assertIsDisplayed()
        compose.onNodeWithText("Tworzenie rozmów w profilach nie jest jeszcze dostępne.").assertDoesNotExist()
        compose.onNode(androidx.compose.ui.test.hasText("Beta") and
            androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog())).performClick()
        compose.onNodeWithText("Tworzenie rozmów w profilach nie jest jeszcze dostępne.").assertIsDisplayed()
        compose.runOnIdle { assertNull(opened) }
    }

    @Test fun returningToListPreservesOpenChatForSwipeBack() {
        compose.onAllNodesWithText("Ten sam tytuł")[0].performClick()
        compose.onNodeWithText("Alfa ·", substring = true, useUnmergedTree = true).assertIsDisplayed()
        // Back to list via chat menu keeps state.chat alive so user can swipe left right back into it.
        compose.onNodeWithContentDescription("Menu czatu").performClick()
        compose.onNodeWithText("Rozmowy").performClick()
        compose.onNodeWithContentDescription("Hermes").assertIsDisplayed()
        compose.runOnIdle { assertNotNull("Chat should remain alive for swipe-left return", state.chat) }
        // Tapping the same row returns immediately to the chat.
        compose.onAllNodesWithText("Ten sam tytuł")[0].performClick()
        compose.onNodeWithText("Alfa ·", substring = true, useUnmergedTree = true).assertIsDisplayed()
    }

    @Test fun writesEnabledRendersComposerSendAndReceiptCheck() {
        val owner = MobileViewOwner("pc", "beta-native", 2)
        val scope = ViewReadScope(ViewDisplayKey("same", "fixture", b.profileRef, owner), 1, 1)
        val body = JSONObject("""{"schema_version":1,"available":true,"session_id":"same","coverage":"owner-passive-display-window-v1","authoritative_display":true,"atomic":false,"owner":{"instance_id":"pc","profile_id":"beta-native","authority_epoch":2},"pagination":{"limit":15,"returned":1,"source_returned":1,"has_older":false,"older_cursor":null},"messages":[{"row_id":"m1","role":"assistant","text":"Cześć"}],"window":{"history_generation":"1","upper_bound":"1","projection_version":"canonical-display-v1"},"raw_state":{"known":true,"is_empty":false},"execution":{"state":"unknown","execution_generation":null,"inflight":null},"stream":{"replay_epoch":null,"last_sequence":null}}""")
        val window = MobileViewPages.latest(MobileViewPages.read(body, scope, null))
        compose.runOnIdle {
            state = state.copy(
                writesEnabled = true,
                chat = ProfileChat(b, "Ten sam tytuł", 1, window = window, owner = owner, loading = false, draft = "hej"),
            )
        }
        compose.onNodeWithText("Tylko odczyt", substring = true).assertDoesNotExist()
        compose.onNodeWithTag("ComposerPrimaryAction").assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(1, sentCount) }
        compose.runOnIdle {
            state = state.copy(chat = state.chat!!.copy(pendingSubmissionId = "sub-1", sendStatus = "unknown"))
        }
        compose.onNodeWithText("Sprawdź status").assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(1, checkedCount) }
    }

    @Test fun partialInventoryDoesNotShowMisleadingBannerAndProfileChipRowIsShown() {
        compose.runOnIdle {
            state = state.copy(
                inventory = mapOf(
                    a.profileRef to ProfileInventory(listOf(row(a)), "cursor-next", true),
                    b.profileRef to ProfileInventory(listOf(row(b)), null, false),
                ),
            )
        }
        compose.onNodeWithText("Lista częściowa", substring = true).assertDoesNotExist()
        compose.onNodeWithTag("ProfileFilterRow").assertIsDisplayed()
        compose.onNodeWithTag("ProfileFilterButton").assertDoesNotExist()
        compose.onNodeWithText("Wszystkie").assertIsDisplayed()
    }
}
