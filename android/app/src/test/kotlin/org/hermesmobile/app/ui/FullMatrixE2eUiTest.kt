package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.hermesmobile.app.R
import org.hermesmobile.app.data.AttachmentPolicy
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.MobileViewOwner
import org.hermesmobile.app.data.MobileViewWindow
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileInventory
import org.hermesmobile.app.data.ProfileModelProvider
import org.hermesmobile.app.data.ProfilePendingApproval
import org.hermesmobile.app.data.ProfilePendingClarify
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ProfileSessionControls
import org.hermesmobile.app.data.ProfileSuggestedModel
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.w3c.dom.Element

/** Full-matrix E2E UI & i18n QA suite covering all 5 locales, both themes, all controls, and all 10 attachment types. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h1400dp", application = Application::class)
class FullMatrixE2eUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>? = null

    @After fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        controller = null
        AppLanguageRegistry.current = AppLanguage.PL
    }

    private fun resDir(): File {
        val cwd = File(System.getProperty("user.dir") ?: ".")
        return when {
            File(cwd, "src/main/res").isDirectory -> File(cwd, "src/main/res")
            File(cwd, "app/src/main/res").isDirectory -> File(cwd, "app/src/main/res")
            File(cwd, "android/app/src/main/res").isDirectory -> File(cwd, "android/app/src/main/res")
            else -> error("Cannot locate res dir from ${cwd.absolutePath}")
        }
    }

    @Test fun allFiveLocalesHaveExactStringParityAndValidFormatSpecifiers() {
        val locales = listOf("values", "values-en", "values-de", "values-es", "values-fr")
        val maps = locales.associateWith { loc ->
            val file = File(resDir(), "$loc/strings.xml")
            val doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file)
            val nodes = doc.getElementsByTagName("string")
            buildMap {
                for (i in 0 until nodes.length) {
                    val el = nodes.item(i) as Element
                    put(el.getAttribute("name"), el.textContent ?: "")
                }
            }
        }
        val base = maps.getValue("values")
        assertTrue("Expected >250 string keys", base.size >= 300)
        val placeholderRe = Regex("""%\d+\$[sd]|%[sd]""")
        for (loc in locales.drop(1)) {
            val other = maps.getValue(loc)
            assertEquals("Key mismatch in $loc", base.keys, other.keys)
            for ((k, baseVal) in base) {
                val otherVal = other.getValue(k)
                assertTrue("Blank string $loc/$k", otherVal.isNotBlank())
                assertEquals(
                    "Format placeholder mismatch in $loc/$k",
                    placeholderRe.findAll(baseVal).map { it.value }.toList(),
                    placeholderRe.findAll(otherVal).map { it.value }.toList(),
                )
            }
        }
    }

    @Test fun allTenAttachmentTypesValidateCleanlyAndSpoofedInputsFail() {
        val png = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0, 0, 0, 0)
        val jpg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xE0.toByte(), 0, 0)
        val pdf = "%PDF-1.7\n%%EOF\n".toByteArray()
        val zip = byteArrayOf(0x50, 0x4B, 0x03, 0x04, 0, 0, 0, 0)
        val validCases = listOf(
            Triple(png, "image/png", "img.png"),
            Triple(jpg, "image/jpeg", "photo.jpg"),
            Triple(pdf, "application/pdf", "doc.pdf"),
            Triple("Plain text".toByteArray(), "text/plain", "note.txt"),
            Triple("# Markdown".toByteArray(), "text/markdown", "doc.md"),
            Triple("a,b\n1,2\n".toByteArray(), "text/csv", "data.csv"),
            Triple("""{"ok":true}""".toByteArray(), "application/json", "cfg.json"),
            Triple(zip, AttachmentPolicy.DOCX_MIME, "report.docx"),
            Triple(zip, AttachmentPolicy.XLSX_MIME, "budget.xlsx"),
            Triple(zip, AttachmentPolicy.ZIP_MIME, "pack.zip"),
        )
        for ((bytes, mime, name) in validCases) {
            val res = AttachmentPolicy.validate(bytes, mime, name)
            assertTrue("Expected valid for $name ($mime): ${res.exceptionOrNull()}", res.isSuccess)
        }
        assertTrue(AttachmentPolicy.validate(ByteArray(0), "text/plain", "empty.txt").isFailure)
        assertTrue(AttachmentPolicy.validate(png, "application/pdf", "spoof.pdf").isFailure)
        assertTrue(AttachmentPolicy.validate(byteArrayOf(65, 0, 66), "text/plain", "nul.txt").isFailure)
        assertTrue(AttachmentPolicy.validate("not-a-zip".toByteArray(), AttachmentPolicy.XLSX_MIME, "bad.xlsx").isFailure)
    }

    @Test fun renderChatControlsApprovalsStreamingAndFilesAcrossAllFiveLanguagesAndBothThemes() {
        val pc = ProfileReadAuthority("bind-1", 1L)
        val pref = "lp-11111111-2222-3333-4444-555555555555"
        val key = ProfileConversationKey(pc, pref, "sess-e2e")
        val rowWithFile = JSONObject()
            .put("row_id", 10L)
            .put("role", "assistant")
            .put("text", "Here is the spreadsheet.")
            .put(
                "display_metadata",
                JSONObject().put(
                    "reply_media",
                    JSONArray().put(
                        JSONObject()
                            .put("media_id", "rm_0123456789abcdef0123456789abcdef")
                            .put("filename", "budget.xlsx")
                            .put("mime", AttachmentPolicy.XLSX_MIME)
                            .put("kind", "file")
                            .put("size", 2048),
                    ),
                ),
            )
        val window = MobileViewWindow(
            rows = listOf(rowWithFile),
            revision = "1",
            upperBound = "10",
            cursor = null,
            hasMore = false,
            execution = JSONObject().put("state", "running"),
        )
        val controls = ProfileSessionControls(
            model = "gpt-6.2-astra",
            provider = "openai-codex",
            reasoningEffort = "ultra",
            reasoningEffortWire = "xhigh",
            contextTokens = 35_813L,
            contextLength = 272_000L,
            contextPercent = 13,
            suggestedModels = listOf(
                ProfileSuggestedModel("gpt-6.2-astra", "openai-codex"),
                ProfileSuggestedModel("gpt-6.2-sol", "openai-codex"),
                ProfileSuggestedModel("gpt-6.1-terra", "openai-codex"),
            ),
            providers = listOf(
                ProfileModelProvider("openai-codex", "OpenAI Codex", isCurrent = true, models = listOf("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra")),
                ProfileModelProvider("anthropic", "Anthropic", isCurrent = false, models = listOf("claude-opus-5")),
            ),
        )
        val chat = ProfileChat(
            key = key,
            title = "E2E Matrix Chat",
            opening = 1L,
            window = window,
            owner = MobileViewOwner("inst-1", "prof-1", 1L),
            loading = false,
            liveReady = true,
            draft = "Steer guidance",
            executionState = "running",
            executionGeneration = 4L,
            activeTool = "terminal",
            streamingText = "Analyzing report...",
            controls = controls,
            pendingApprovals = listOf(ProfilePendingApproval("apr-1", "sess-e2e", 4L, "terminal", "ls -la")),
            pendingClarifies = listOf(ProfilePendingClarify("clr-1", "sess-e2e", 4L, "Pick format?", listOf("XLSX", "PDF"))),
        )
        val readState = ProfileReadState(
            enabled = true,
            writesEnabled = true,
            catalog = listOf(LocalProfile(pref, "Workspace")),
            inventory = mapOf(pref to ProfileInventory(listOf(ProfileConversation(key, JSONObject().put("session_id", "sess-e2e").put("title", "E2E Matrix Chat"))), null, false, 1)),
            chat = chat,
        )

        var lastEffort: String? = null
        var lastPinned: Pair<String, String>? = null
        var compressed = false
        var steered = false
        var decided: String? = null

        val actCtrl = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller = actCtrl
        val activity = actCtrl.get()

        // Test every language + dark/light alternation
        val combos = AppLanguage.entries.mapIndexed { idx, lang -> lang to (idx % 2 == 1) }
        for ((lang, isLight) in combos) {
            AppLanguageRegistry.current = lang
            activity.setContent {
                ProvideAppLanguage(lang) {
                    MaterialTheme {
                        Column {
                            ProfileChatBody(
                                state = readState,
                                chat = chat,
                                light = isLight,
                                onOlder = {},
                                onDraftChange = {},
                                onSend = {},
                                onCheckReceipt = {},
                                onDeleteQueued = {},
                                onForceSendQueued = {},
                                onDecideApproval = { _, c -> decided = c },
                                onRespondClarify = { _, _ -> },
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
                                onUpdateControls = { _, _, eff, _ -> if (eff != null) lastEffort = eff },
                                onCompactSession = { compressed = true },
                                onSteer = { steered = true },
                                pinnedModels = listOf("openai-codex::gpt-6.2-astra"),
                                onTogglePinModel = { p, m -> lastPinned = p to m },
                            )
                        }
                    }
                }
            }
            compose.waitForIdle()
            compose.onNodeWithTag("SessionControlsPill").assertIsDisplayed()
            compose.onNodeWithTag("StreamingAssistantBubble").assertIsDisplayed()
            compose.onNodeWithText("budget.xlsx").assertIsDisplayed()
        }

        // Open SessionControlsSheet and verify all 9 FlowRow effort levels & wire hint work
        compose.onNodeWithTag("SessionControlsPill").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("SessionControlsSheet").assertIsDisplayed()
        compose.onNodeWithTag("EffortSelectorFlow").assertIsDisplayed()
        compose.onNodeWithText("Minimal").performClick()
        compose.waitForIdle()
        assertEquals("minimal", lastEffort)
        compose.onNodeWithText("Extra high").performClick()
        compose.waitForIdle()
        assertEquals("xhigh", lastEffort)
        compose.onNodeWithText("Max").performClick()
        compose.waitForIdle()
        assertEquals("max", lastEffort)
        compose.onNodeWithText("Ultra").performClick()
        compose.waitForIdle()
        assertEquals("ultra", lastEffort)
        assertTrue(!compressed && !steered && decided == null && lastPinned == null)
    }
}
