package org.hermesmobile.app.data

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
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
import org.robolectric.annotation.Config
import org.hermesmobile.app.ui.screens.PendingShareIn
import org.hermesmobile.app.ui.screens.ShareInTargetDialog

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class AttachmentAndShareInTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>

    @After
    fun tearDown() {
        if (::controller.isInitialized) controller.pause().stop().destroy()
    }

    @Test fun attachmentPolicyValidatesAllSupportedCleanTypesAndRejectsSpoofing() {
        val png = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0x00)
        val okPng = AttachmentPolicy.validate(png, "image/png", "zrzut.png")
        assertTrue(okPng.isSuccess)
        assertTrue(okPng.getOrThrow().isImage)
        assertEquals(64, okPng.getOrThrow().sha256.length)

        val pdf = "%PDF-1.7\n1 0 obj".toByteArray(Charsets.UTF_8)
        val okPdf = AttachmentPolicy.validate(pdf, "application/pdf", "../../raport.pdf")
        assertTrue(okPdf.isSuccess)
        assertFalse(okPdf.getOrThrow().isImage)
        assertEquals("raport.pdf", okPdf.getOrThrow().filename)

        val docx = byteArrayOf('P'.code.toByte(), 'K'.code.toByte(), 0x03, 0x04, 0x14, 0x00)
        val okDocx = AttachmentPolicy.validate(docx, AttachmentPolicy.DOCX_MIME, "umowa.docx")
        assertTrue(okDocx.isSuccess)
        assertEquals("umowa.docx", okDocx.getOrThrow().filename)

        val txt = "Notatka po polsku ąćęłńóśźż".toByteArray(Charsets.UTF_8)
        assertTrue(AttachmentPolicy.validate(txt, "text/plain", "notatka.txt").isSuccess)

        // Spoofed MIME / NUL in text / oversized PDF rejected
        assertTrue(AttachmentPolicy.validate(pdf, "image/png", "fake.png").isFailure)
        assertTrue(AttachmentPolicy.validate("not-zip".toByteArray(), AttachmentPolicy.DOCX_MIME, "fake.docx").isFailure)
        assertTrue(AttachmentPolicy.validate(byteArrayOf('a'.code.toByte(), 0, 'b'.code.toByte()), "text/plain", "nul.txt").isFailure)
        val hugePdf = ByteArray(AttachmentPolicy.MAX_PDF_BYTES + 1) { 'x'.code.toByte() }.also {
            "%PDF-".toByteArray().copyInto(it)
        }
        assertTrue(AttachmentPolicy.validate(hugePdf, "application/pdf", "big.pdf").isFailure)
    }

    @Test fun shareInTargetDialogRequiresExplicitConversationSelectionBeforeConfirm() {
        val pc = ProfileReadAuthority("binding-1", 1L)
        val keyA = ProfileConversationKey(pc, "prof_shop", "sess-moda")
        val keyB = ProfileConversationKey(pc, "prof_diet", "sess-plan")
        val state = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile("prof_shop", "Shop"), LocalProfile("prof_diet", "AppB")),
            inventory = mapOf(
                "prof_shop" to ProfileInventory(listOf(ProfileConversation(keyA, JSONObject().put("title", "Shop Moda"))), null, false),
                "prof_diet" to ProfileInventory(listOf(ProfileConversation(keyB, JSONObject().put("title", "Plan żywieniowy"))), null, false),
            ),
        )
        val att = AttachmentPolicy.validate("%PDF-1.7".toByteArray(), "application/pdf", "faktura.pdf").getOrThrow()
        var confirmedKey: ProfileConversationKey? = null

        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            org.hermesmobile.app.ui.ProvideAppLanguage(org.hermesmobile.app.ui.AppLanguage.PL) {
            MaterialTheme {
                ShareInTargetDialog(
                    share = PendingShareIn(text = "Sprawdź fakturę", attachment = att),
                    state = state,
                    onConfirm = { key, _ -> confirmedKey = key },
                    onDismiss = {},
                )
            }
            }
        }

        compose.onNodeWithText("Udostępnij do Hermesa").assertIsDisplayed()
        compose.onNodeWithTag("ShareInConfirmButton").assertIsNotEnabled()
        compose.onNodeWithTag("ShareInRow_sess-moda").performClick()
        compose.onNodeWithTag("ShareInConfirmButton").assertIsEnabled().performClick()
        compose.runOnIdle { assertEquals(keyA, confirmedKey) }
    }
}
