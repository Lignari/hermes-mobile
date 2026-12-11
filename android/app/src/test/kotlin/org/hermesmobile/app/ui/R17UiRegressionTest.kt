package org.hermesmobile.app.ui

import android.app.Application
import android.graphics.Bitmap
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CompletableDeferred
import org.hermesmobile.app.ui.components.ExportGrantGate
import org.hermesmobile.app.ui.components.ImagePreviewDialog
import org.hermesmobile.app.ui.components.PendingExportKind
import org.hermesmobile.app.data.*
import org.hermesmobile.app.ui.screens.PairingSetupScreen
import org.hermesmobile.app.ui.screens.PendingShareIn
import org.hermesmobile.app.ui.screens.ShareInTargetDialog
import org.hermesmobile.app.ui.screens.voiceProviderErrorText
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
class R17UiRegressionTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: ActivityController<ComponentActivity>
    private val key = ProfileConversationKey(ProfileReadAuthority("fixture", 1), "p1", "s1")
    private val profile = LocalProfile(key.profileRef, "Work")
    private val row = ProfileConversation(key, JSONObject().put("title", "Alpha"))
    private val chat = ProfileChat(key, "Alpha", 1, loading = false)
    private var state by mutableStateOf(ProfileReadState(
        enabled = true, writesEnabled = true, catalog = listOf(profile),
        inventory = mapOf(profile.ref to ProfileInventory(listOf(row), null, false)), chat = chat,
    ))

    @Before fun start() {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
    }

    @After fun close() {
        controller.pause().stop().destroy()
        AppLanguageRegistry.current = AppLanguage.EN_UK
    }

    private fun mount(content: @Composable () -> Unit) {
        controller.get().setContent { ProvideAppLanguage(AppLanguage.PL) { MaterialTheme { content() } } }
    }

    @Composable
    private fun Pages() {
        Column {
            ProfileConversationPages(
                state, light = true, onSettings = {}, onRefresh = {}, onMore = {},
                onOpen = { true }, onClose = {}, onRetry = {}, onOlder = {},
            )
        }
    }

    @Test fun failedStoreReadHidesPairingUntilRetrySucceeds() {
        var reads = 0
        val store = object : LocalStore {
            override fun load(): JSONObject {
                if (++reads == 1) throw java.io.IOException("read failed")
                return JSONObject()
            }
            override fun save(data: JSONObject) = error("Unexpected write")
            override fun clear() = error("Unexpected clear")
        }
        // The store runs on real IO. Do not queue its continuation on Robolectric’s paused main looper.
        val repo = MobileRepository(store, dispatcher = kotlinx.coroutines.Dispatchers.Unconfined)
        mount { PairingSetupScreen(repo, null, { fail("Invitation discarded") }) }
        compose.onNodeWithTag("SubmitPairingButton").assertDoesNotExist()
        assertFalse(repo.beginPairing("", "", "123456"))
        compose.onNodeWithTag("RetryInitialRead").performClick()
        compose.waitUntil(timeoutMillis = 5_000) { !repo.loading }
        compose.onNodeWithTag("SubmitPairingButton").assertExists()
        assertEquals(2, reads)
        assertFalse(repo.initialReadFailed)
    }

    private fun list(rows: List<ProfileConversation>) {
        state = state.copy(chat = null, inventory = mapOf(profile.ref to ProfileInventory(rows, null, false)))
        mount { Pages() }
    }

    @Test fun projectNamesAllAndNoneRemainDistinctFromReservedFilters() {
        list(listOf("all", "none", null).mapIndexed { i, project ->
            ProfileConversation(key.copy(sessionId = "s$i"), JSONObject().put("title", "Chat $i").put("project_name", project))
        })
        compose.onNodeWithTag("ProfileChip_p1").performClick()
        for ((i, name) in listOf("all", "none", "Bez projektu").withIndex()) {
            compose.onNodeWithTag("ProjectFilterRow").performScrollToNode(hasText(name))
            compose.onNodeWithText(name).performClick()
            compose.onNodeWithText("Chat $i").assertIsDisplayed()
            compose.onNodeWithText("Chat ${(i + 1) % 3}").assertDoesNotExist()
        }
    }

    @Test fun expandedConversationSectionOnlyComposesRowsNearViewport() {
        list((0..99).map { i ->
            ProfileConversation(key.copy(sessionId = "s$i"), JSONObject().put("title", "Chat $i").put("last_active", 100 - i))
        })
        compose.onNodeWithText("Chat 0").assertIsDisplayed()
        compose.onNodeWithText("Chat 99").assertDoesNotExist()
        compose.onNodeWithTag("ConversationList").performScrollToNode(hasText("Chat 99"))
        compose.onNodeWithText("Chat 99").assertIsDisplayed()
        compose.onNodeWithText("Chat 0").assertDoesNotExist()
    }

    @Test fun shareInSeparatesTemporaryBusyFromDraftAndFileConflictsAndRetainsBothParts() {
        val attachment = AttachmentPolicy.validate("%PDF-1.7".toByteArray(), "application/pdf", "sample.pdf").getOrThrow()
        val share = PendingShareIn("abc", attachment)
        var received: PendingShareIn? = null
        state = state.copy(chat = chat.copy(sending = true))
        mount { ShareInTargetDialog(share, state, { _, payload -> received = payload }, {}) }
        compose.onNodeWithTag("ShareInRow_s1").performClick()
        val confirm = compose.onNodeWithTag("ShareInConfirmButton")
        confirm.assertIsNotEnabled()
        compose.onNodeWithText("Poczekaj", substring = true).assertExists()
        val tooLong = chat.copy(draft = "x".repeat(31_998))
        compose.runOnIdle { state = state.copy(chat = tooLong) }
        compose.onNodeWithText("Poczekaj", substring = true).assertDoesNotExist()
        compose.onNodeWithText("przekracza limit", substring = true).assertExists()
        confirm.assertIsNotEnabled()
        compose.onNodeWithTag("ShareInEditText").performTextReplacement("a")
        confirm.assertIsEnabled()
        compose.runOnIdle {
            state = state.copy(chat = tooLong.copy(pendingAttachment =
                ProfileAttachmentDraft("artifact", "old.pdf", attachment.mime, attachment.bytes)))
        }
        confirm.assertIsNotEnabled()
        compose.onNodeWithText("już załącznik", substring = true).assertExists()
        compose.onNodeWithText("Poczekaj", substring = true).assertDoesNotExist()
        compose.runOnIdle { state = state.copy(chat = tooLong) }
        confirm.assertIsEnabled().performClick()
        compose.runOnIdle {
            assertEquals("a", received?.text)
            assertSame(attachment, received?.attachment)
        }
    }

    @Test fun openChatNoticeAndVoiceProviderFailureFollowLanguageChanges() {
        val notice = JSONObject().put("row_id", "n1").put("role", "system").put("display_kind", "model_switch")
        state = state.copy(chat = chat.copy(window = MobileViewWindow(listOf(notice), "rev", false, null, "head", JSONObject())))
        var language by mutableStateOf(AppLanguage.PL)
        val failure = VoiceProviderFailure.Write(503)
        mount {
            ProvideAppLanguage(language) {
                Column {
                    androidx.compose.material3.Text(voiceProviderErrorText(failure))
                    Pages()
                }
            }
        }
        for ((lang, model, voice) in listOf(
            Triple(AppLanguage.PL, "Zmieniono model.", "Nie udało się zapisać dostawcy głosu"),
            Triple(AppLanguage.EN_UK, "Model changed.", "Could not save the voice provider"),
            Triple(AppLanguage.DE, "Modell geändert.", "Der Sprachanbieter konnte nicht gespeichert werden"),
            Triple(AppLanguage.ES, "Modelo cambiado.", "No se pudo guardar el proveedor de voz"),
            Triple(AppLanguage.FR, "Modèle modifié.", "Impossible d’enregistrer le fournisseur vocal"),
        )) {
            compose.runOnIdle { language = lang }
            compose.onNodeWithText(model, substring = true).assertExists()
            compose.onNodeWithText("$voice (HTTP 503).").assertExists()
        }
    }

    @Test fun previewSaveUsesConfirmedNameAndDoesNotBlockMainThread() {
        verifyImageExport("ImagePreviewSave", PendingExportKind.SAVE_IMAGE)
    }

    @Test fun previewShareUsesConfirmedNameAndDoesNotBlockMainThread() {
        verifyImageExport("ImagePreviewShare", PendingExportKind.SHARE)
    }

    private fun verifyImageExport(button: String, expectedKind: PendingExportKind) {
        val image = Bitmap.createBitmap(8, 8, Bitmap.Config.ARGB_8888)
        val calls = LinkedBlockingQueue<Triple<PendingExportKind, String, Thread>>()
        val finish = CompletableDeferred<Unit>()
        ExportGrantGate.updatePolicy(sessionUnlocked = true, sealedProfiles = emptySet(), unlockedChatKeyId = null)
        try {
            mount {
                ImagePreviewDialog(
                    bitmap = image, error = null, onDismiss = {}, sourceKey = key,
                    exportImage = { _, kind, _, filename, _ ->
                        calls.add(Triple(kind, filename, Thread.currentThread()))
                        finish.await()
                        Result.success("Finished")
                    },
                )
            }
            compose.onNodeWithTag(button).performClick()
            compose.onNodeWithText("hermes_image.png", substring = true).assertIsDisplayed()
            compose.onNodeWithTag("ExportConfirmProceed").performClick()
            compose.onNodeWithTag("ImageExportProgress").assertExists()
            compose.onNodeWithTag("ImagePreviewShare").assertIsNotEnabled()
            compose.onNodeWithTag("ImagePreviewSave").assertIsNotEnabled()
            val call = requireNotNull(calls.poll(5, TimeUnit.SECONDS))
            assertEquals(expectedKind, call.first)
            assertEquals("hermes_image.png", call.second)
            assertNotSame(android.os.Looper.getMainLooper().thread, call.third)
            assertTrue(calls.isEmpty())
        } finally {
            finish.complete(Unit)
            ExportGrantGate.revokeAll()
        }
    }

    @Test fun chatSearchButtonsExposeActionsToTalkBack() {
        val messages = (1..2).map { i ->
            JSONObject().put("row_id", "r$i").put("role", "assistant").put("text", "hit $i")
        }
        state = state.copy(chat = chat.copy(window = MobileViewWindow(messages, "rev", false, null, "head", JSONObject())))
        mount { Pages() }
        compose.onNodeWithContentDescription("Menu czatu").performClick()
        compose.onNodeWithTag("ChatMenuSearch").performClick()
        compose.onNodeWithTag("InChatSearchInput").performTextInput("hit")
        compose.onNodeWithContentDescription("Następny wynik").performClick()
        compose.onNodeWithTag("InChatSearchCounter").assertTextEquals("2/2")
        compose.onNodeWithContentDescription("Poprzedni wynik").performClick()
        compose.onNodeWithTag("InChatSearchCounter").assertTextEquals("1/2")
        compose.onNodeWithContentDescription("Zamknij wyszukiwanie").performClick()
        compose.onNodeWithTag("InChatSearchInput").assertDoesNotExist()
    }
}
