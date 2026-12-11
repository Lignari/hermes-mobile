package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.activity.compose.setContent
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.SoftwareKeyboardController
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.focus.FocusManager
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.ImeAction
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class ChatComposerTest {
    @get:Rule val compose = createEmptyComposeRule()

    private var hides = 0
    private var dismissals = 0
    private var sends = 0
    private var micCalls = 0
    private var finishes = 0
    private var draftChanges = 0
    private val editingChanges = mutableListOf<Boolean>()
    private var composerVisible by mutableStateOf(true)
    private var draft by mutableStateOf("zachowany szkic")
    private lateinit var editor: ComposerEditorState
    private lateinit var focusManager: FocusManager
    private lateinit var activity: ComponentActivity
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>

    @OptIn(ExperimentalComposeUiApi::class)
    private fun mount(enabled: Boolean = true, withMicrophone: Boolean = false,
        canStartCapture: Boolean = enabled, micActive: Boolean = false,
        withFinishDictation: Boolean = false, useHoistedEditor: Boolean = true) {
        editor = ComposerEditorState(draft)
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        activity = controller.get()
        val keyboard = object : SoftwareKeyboardController {
            override fun show() {}
            override fun hide() { hides++ }
        }
        activity.setContent { ProvideAppLanguage(AppLanguage.PL) { MaterialTheme {
            focusManager = LocalFocusManager.current
            CompositionLocalProvider(LocalSoftwareKeyboardController provides keyboard) {
                if (composerVisible) ChatComposer(draft, { draftChanges++; draft = it }, enabled, { dismissals++ }, {
                    assertTrue("IME hide before dispatch", hides > 0)
                    assertTrue("Panels dismissed before dispatch", dismissals > 0)
                    sends++
                }, onMic = if (withMicrophone) ({ micCalls++ }) else null,
                    micActive = micActive, editorState = if (useHoistedEditor) editor else null,
                    onEditingChange = { editingChanges += it }, canStartCapture = canStartCapture,
                    onFinishDictation = if (withFinishDictation) ({ finishes++ }) else null)
            }
        } } }
        compose.onNode(hasSetTextAction()).performClick().assertIsFocused()
    }

    @After fun close() {
        if (::controller.isInitialized) controller.pause().stop().destroy()
    }

    private fun assertDismissed(expectedSends: Int, expectedDraft: String = "zachowany szkic") {
        compose.onNode(hasSetTextAction()).assertIsNotFocused().assertTextEquals(expectedDraft)
        compose.runOnIdle {
            assertEquals(expectedSends, sends)
            assertEquals(1, dismissals)
            assertEquals(1, hides)
            assertEquals(expectedDraft, draft)
        }
    }

    @Test fun sendReleasesFocusBeforeDispatch() {
        mount()
        compose.onNodeWithContentDescription("Wyślij").performClick()
        assertDismissed(1)
    }

    @Test fun imeActionPreservesMultilineDraftWithoutDismissOrSubmit() {
        val original = "Pierwsza linia\nDruga linia"
        draft = original
        mount()
        performAdvertisedImeAction()
        compose.onNode(hasSetTextAction()).assertIsFocused().assertTextEquals(original)
        compose.runOnIdle {
            assertEquals("IME must not dispatch a draft; only the send button does", 0, sends)
            assertEquals(0, dismissals)
            assertEquals(0, hides)
            assertEquals(original, draft)
        }
    }

    // A multiline editor may advertise Default/None (no action button). Do not make
    // that correct contract fail merely because performImeAction requires an action.
    // Exercise any advertised action, including the historical Send, when present.
    private fun performAdvertisedImeAction() {
        val field = compose.onNode(hasSetTextAction())
        val action = field.fetchSemanticsNode().config.getOrNull(SemanticsProperties.ImeAction)
        if (action != null && action != ImeAction.Default && action != ImeAction.None) {
            field.performImeAction()
        }
    }

    @OptIn(ExperimentalTestApi::class)
    @Test fun enterAddsNewlineToMultilineDraftWithoutSending() {
        val original = "Pierwsza linia\nDruga linia"
        draft = original
        mount()
        val field = compose.onNode(hasSetTextAction())
        field.performTextInputSelection(TextRange(original.length))
        field.performKeyInput { pressKey(Key.Enter) }
        field.assertIsFocused().assertTextEquals("$original\n")
        compose.runOnIdle {
            assertEquals("$original\n", draft)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
            assertEquals(0, hides)
        }
    }

    @Test fun emptyComposerMicrophoneIsExplicitlyDictationWithoutSending() {
        draft = ""
        mount(withMicrophone = true)
        compose.onNodeWithContentDescription("Dyktuj szkic — bez wysyłania")
            .assertIsDisplayed().assertIsEnabled().performClick()
        compose.onNodeWithContentDescription("Rozpocznij rozmowę głosową").assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(1, micCalls)
            assertEquals(0, sends)
            assertEquals("", draft)
        }
    }

    @Test fun explicitHideAndReopenPreserveMultilineDraftWithoutSending() {
        val original = "Pierwsza linia\nDruga linia\nTrzecia linia\nCzwarta linia"
        draft = original
        mount()
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        assertDismissed(0, original)
        compose.onNode(hasSetTextAction()).performClick().assertIsFocused().assertTextEquals(original)
        compose.runOnIdle {
            assertEquals(original, draft)
            assertEquals(0, sends)
            assertEquals(0, micCalls)
        }
    }

    @Test fun explicitHidePreservesDraftWithoutSending() {
        mount()
        compose.onNode(hasSetTextAction()).performTextReplacement("zmiana")
        compose.runOnIdle { assertEquals("zmiana", draft); draft = "zachowany szkic" }
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        assertDismissed(0)
    }

    @Test fun backPreservesDraftAndDismissesPanels() {
        mount()
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        assertDismissed(0)
    }

    @Test fun disabledSubmissionCannotBeBypassedByIme() {
        mount(enabled = false)
        compose.onNodeWithContentDescription("Wyślij").assertIsNotEnabled()
        performAdvertisedImeAction()
        compose.onNode(hasSetTextAction()).assertIsFocused().assertTextEquals("zachowany szkic")
        compose.runOnIdle {
            assertEquals(0, sends)
            assertEquals(0, dismissals)
            assertEquals(0, hides)
            assertEquals("zachowany szkic", draft)
        }
    }

    @Test fun selectionOnlyChangesNeverCallUpdateDraft() {
        mount()
        // Compose 1.9 TextActions passes selection.min/max to SetSelection.
        // Install a reversed range through the public editor API instead.
        compose.runOnIdle { editor.setSelection(TextRange(8, 2)) }
        assertNativeSelection(TextRange(8, 2))
        compose.runOnIdle {
            assertEquals(TextRange(8, 2), editor.selection)
            assertEquals("zachowany szkic", editor.text)
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
        }
    }

    @Test fun externalAppendPreservesCursorAndDoesNotEchoUpdateDraftOrSend() {
        mount()
        compose.onNode(hasSetTextAction()).performTextInputSelection(TextRange(3))
        compose.runOnIdle { draft = "zachowany szkic\nDopisane przez podgląd" }
        compose.onNode(hasSetTextAction()).assertTextEquals("zachowany szkic\nDopisane przez podgląd")
        compose.runOnIdle {
            assertEquals(TextRange(3), editor.selection)
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
        }
    }

    @Test fun repositoryEchoAfterTypingDoesNotResetSelection() {
        mount()
        val field = compose.onNode(hasSetTextAction())
        field.performTextInputSelection(TextRange(2))
        field.performTextInput("ABC")
        compose.runOnIdle {
            assertEquals("zaABCchowany szkic", draft)
            assertEquals(TextRange(5), editor.selection)
            assertEquals(1, draftChanges)
            assertEquals(0, sends)
        }
    }

    @Test fun hideAndFirstReopenRestoreReversedSelectionWithoutSending() {
        draft = "Pierwsza linia\nDruga linia\nTrzecia linia\nCzwarta linia"
        mount()
        val original = draft
        compose.runOnIdle { editor.setSelection(TextRange(11, 3)) }
        assertNativeSelection(TextRange(11, 3))
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        assertDismissed(0, original)
        compose.runOnIdle { assertEquals(TextRange(11, 3), editor.selection) }
        compose.onNode(hasSetTextAction()).performClick().assertIsFocused()
        assertNativeSelection(TextRange(11, 3))
        compose.runOnIdle {
            assertEquals(TextRange(11, 3), editor.selection)
            assertEquals(0, draftChanges)
            assertEquals(listOf(true, false, true), editingChanges)
        }
    }

    @Test fun readingModeIsOneVisibleBandButRetainsFullSetTextSemantics() {
        draft = "Pierwsza\nDruga\nTrzecia\nCzwarta"
        mount()
        val field = compose.onNode(hasSetTextAction())
        val editingHeight = field.fetchSemanticsNode().boundsInRoot.height
        compose.onNodeWithTag("KeyboardHide48dp").assertExists()
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        field.assertTextEquals(draft).assertIsNotFocused()
        assertTrue("Reading must reclaim vertical space", field.fetchSemanticsNode().boundsInRoot.height < editingHeight)
        // UI_DESIGN_SYSTEM §6: KeyboardHide is omitted when the editor is unfocused so no empty 48dp gap remains.
        compose.onNodeWithTag("KeyboardHide48dp").assertDoesNotExist()
        field.performTextReplacement("Pełny\nnowy szkic")
        field.assertTextEquals("Pełny\nnowy szkic")
        compose.runOnIdle { assertEquals("Pełny\nnowy szkic", draft); assertEquals(0, sends) }
    }

    @Test fun hoistedEditorSurvivesPagerDisposalWithoutRefocusingOrSending() {
        mount()
        compose.runOnIdle { editor.setSelection(TextRange(9, 2)) }
        assertNativeSelection(TextRange(9, 2))
        compose.runOnIdle { composerVisible = false }
        compose.onNode(hasSetTextAction()).assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(TextRange(9, 2), editor.selection)
            composerVisible = true
        }
        compose.onNode(hasSetTextAction()).assertIsNotFocused().assertTextEquals(draft)
        compose.onNode(hasSetTextAction()).performClick().assertIsFocused()
        assertNativeSelection(TextRange(9, 2))
        compose.runOnIdle {
            assertEquals(TextRange(9, 2), editor.selection)
            assertEquals(0, sends)
            assertEquals(0, draftChanges)
        }
    }

    private fun assertNativeSelection(expected: TextRange) {
        compose.onNode(hasSetTextAction()).assert(
            SemanticsMatcher.expectValue(SemanticsProperties.TextSelectionRange, expected))
    }

    @Test fun semanticsSelectionHelperNormalizesDirectionButNeverUpdatesDraft() {
        mount()
        compose.onNode(hasSetTextAction()).performTextInputSelection(TextRange(8, 2))
        assertNativeSelection(TextRange(2, 8))
        compose.runOnIdle {
            assertEquals(TextRange(2, 8), editor.selection)
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
        }
    }

    @Test fun nativeSelectionSurvivesForcedBlurWithoutAnExplicitDismiss() {
        mount()
        compose.onNode(hasSetTextAction()).performTextInputSelection(TextRange(2, 9))
        assertNativeSelection(TextRange(2, 9))
        compose.runOnIdle { focusManager.clearFocus(force = true) }
        compose.onNode(hasSetTextAction()).assertIsNotFocused()
        compose.runOnIdle { assertEquals(TextRange(2, 9), editor.selection) }
        compose.onNode(hasSetTextAction()).performClick().assertIsFocused()
        assertNativeSelection(TextRange(2, 9))
        compose.runOnIdle {
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
        }
    }

    @Test fun nativeCollapsedCursorSupersedesSelectionBeforeForcedBlur() {
        mount()
        val field = compose.onNode(hasSetTextAction())
        field.performTextInputSelection(TextRange(2, 9))
        assertNativeSelection(TextRange(2, 9))
        // A real native move to the SAME endpoint as Foundation's blur collapse
        // must replace the memento, not be mistaken for technical deselection.
        field.performTextInputSelection(TextRange(9))
        assertNativeSelection(TextRange(9))
        compose.runOnIdle { focusManager.clearFocus(force = true) }
        field.assertIsNotFocused()
        compose.runOnIdle { assertEquals(TextRange(9), editor.selection) }
        field.performClick().assertIsFocused()
        assertNativeSelection(TextRange(9))
        compose.runOnIdle {
            assertEquals("zachowany szkic", draft)
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
        }
    }

    @Test fun nativeCursorMoveIsRememberedEvenWhenForcedBlurIsInTheSameCallback() {
        mount()
        val field = compose.onNode(hasSetTextAction())
        field.performTextInputSelection(TextRange(2, 9))
        assertNativeSelection(TextRange(2, 9))
        field.performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.SetSelection) { select ->
            assertTrue(select(4, 4, true))
            assertEquals(TextRange(4), editor.textFieldState.selection)
            // No idle/frame between the real native change and forced blur.
            focusManager.clearFocus(force = true)
        }
        field.assertIsNotFocused()
        compose.runOnIdle { assertEquals(TextRange(4), editor.selection) }
        field.performClick().assertIsFocused()
        assertNativeSelection(TextRange(4))
        compose.runOnIdle {
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
        }
    }

    @Test fun nativeSelectionSurvivesNonForcedFocusClear() {
        mount()
        val field = compose.onNode(hasSetTextAction())
        field.performTextInputSelection(TextRange(2, 9))
        assertNativeSelection(TextRange(2, 9))
        compose.runOnIdle { focusManager.clearFocus() }
        field.assertIsNotFocused()
        compose.runOnIdle { assertEquals(TextRange(2, 9), editor.selection) }
        field.performClick().assertIsFocused()
        assertNativeSelection(TextRange(2, 9))
        compose.runOnIdle {
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
        }
    }

    @Test fun backRestoresReversedSelectionWithoutDraftMutationOrSend() {
        mount()
        compose.runOnIdle { editor.setSelection(TextRange(9, 2)) }
        assertNativeSelection(TextRange(9, 2))
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        assertDismissed(0)
        compose.runOnIdle { assertEquals(TextRange(9, 2), editor.selection) }
        compose.onNode(hasSetTextAction()).performClick().assertIsFocused()
        assertNativeSelection(TextRange(9, 2))
        compose.runOnIdle { assertEquals(0, draftChanges); assertEquals(0, sends) }
    }

    @Test fun reversedSelectionAndScrolledViewportSurviveHideAndPagerDisposal() {
        draft = (1..40).joinToString("\n") { "Wiersz szkicu $it" }
        mount()
        val field = compose.onNode(hasSetTextAction())
        compose.runOnIdle { editor.setSelection(TextRange(11, 3)) }
        assertNativeSelection(TextRange(11, 3))
        field.performTouchInput { swipeUp() }
        val scrolled = compose.runOnIdle { editor.scrollState.value }
        assertTrue("A real editing viewport must be saved", scrolled > 0)
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        field.assertIsNotFocused().assertTextEquals(draft)
        field.performClick().assertIsFocused()
        assertNativeSelection(TextRange(11, 3))
        compose.runOnIdle {
            assertEquals(scrolled, editor.scrollState.value)
            composerVisible = false
        }
        field.assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(TextRange(11, 3), editor.selection)
            assertEquals(scrolled, editor.scrollState.value)
            composerVisible = true
        }
        field.assertIsNotFocused().assertTextEquals(draft)
        field.performClick().assertIsFocused()
        assertNativeSelection(TextRange(11, 3))
        compose.runOnIdle {
            assertEquals(scrolled, editor.scrollState.value)
            assertEquals(0, draftChanges)
            assertEquals(0, sends)
        }
    }

    @Test fun busySendDoesNotDisableEditingOrIndependentCaptureStart() {
        draft = ""
        mount(enabled = false, withMicrophone = true, canStartCapture = true)
        compose.onNodeWithContentDescription("Dyktuj szkic — bez wysyłania").assertIsEnabled()
        compose.onNode(hasSetTextAction()).performTextInput("Nadal piszę\nDrugą linię")
        compose.onNode(hasSetTextAction()).assertTextEquals("Nadal piszę\nDrugą linię")
        compose.onNodeWithContentDescription("Wyślij").assertIsNotEnabled()
        compose.runOnIdle { assertEquals("Nadal piszę\nDrugą linię", draft); assertEquals(0, sends) }
    }

    @Test fun captureStartDoesNotInheritDisabledSendGate() {
        draft = ""
        mount(enabled = false, withMicrophone = true, canStartCapture = true)
        compose.onNodeWithContentDescription("Dyktuj szkic — bez wysyłania").assertIsEnabled().performClick()
        compose.runOnIdle { assertEquals(1, micCalls); assertEquals(0, sends) }
    }

    @Test fun captureGateCanDisableMicrophoneWhileSendIsAvailable() {
        draft = ""
        mount(enabled = true, withMicrophone = true, canStartCapture = false)
        compose.onNodeWithContentDescription("Dyktuj szkic — bez wysyłania").assertIsNotEnabled()
        compose.onNode(hasSetTextAction()).performTextInput("tekst")
        compose.onNodeWithContentDescription("Wyślij").assertIsEnabled()
        compose.runOnIdle { assertEquals(0, micCalls); assertEquals(0, sends) }
    }

    @Test fun lateDraftDuringMicrophonePressCannotTurnTheSameTapIntoSend() {
        draft = ""
        mount(withMicrophone = true)
        compose.onNodeWithTag("ComposerPrimaryAction").performTouchInput { down(center) }
        compose.runOnIdle { draft = "Opóźniony szkic z dyktowania" }
        compose.onNodeWithContentDescription("Wyślij").assertIsDisplayed()
        compose.onNodeWithTag("ComposerPrimaryAction").performTouchInput { up() }
        compose.runOnIdle {
            assertEquals(0, sends)
            assertEquals(0, micCalls)
            assertEquals(0, dismissals)
            assertEquals("Opóźniony szkic z dyktowania", draft)
        }
    }

    @Test fun finishDictationWithTextIsIndependentOfBusySendAndNeverRestartsCapture() {
        mount(enabled = false, withMicrophone = true, canStartCapture = false,
            micActive = true, withFinishDictation = true)
        compose.onNodeWithContentDescription("Wyślij").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Zakończ dyktowanie do podglądu").assertIsEnabled().performClick()
        compose.onNode(hasSetTextAction()).assertIsFocused().assertTextEquals(draft)
        compose.runOnIdle {
            assertEquals(1, finishes)
            assertEquals(0, micCalls)
            assertEquals(0, sends)
            assertEquals(0, dismissals)
            assertEquals(0, hides)
        }
    }

    @Test fun legacyCallWithoutHoistedStateRetainsHideAndSetTextContract() {
        mount(useHoistedEditor = false)
        compose.onNode(hasSetTextAction()).performTextReplacement("Starsze wywołanie\nDruga linia")
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        assertDismissed(0, "Starsze wywołanie\nDruga linia")
    }

    @Test fun longDraftScrollsByFingerAndCollapseDoesNotMutateSavedEditingViewport() {
        draft = (1..40).joinToString("\n") { "Wiersz szkicu $it" }
        mount()
        val field = compose.onNode(hasSetTextAction())
        compose.runOnIdle { editor.setSelection(TextRange(0)) }
        field.performTouchInput { swipeDown() }
        val before = compose.runOnIdle { editor.scrollState.value }
        field.performTouchInput { swipeUp() }
        val scrolled = compose.runOnIdle { editor.scrollState.value }
        assertTrue("A vertical finger drag must scroll the native draft", scrolled > before)
        compose.onNodeWithContentDescription("Schowaj pisanie — zachowaj szkic").performClick()
        field.assertTextEquals(draft).assertIsNotFocused()
        compose.runOnIdle {
            assertEquals("Reading uses a separate viewport", scrolled, editor.scrollState.value)
            assertEquals(0, sends)
            assertEquals(0, draftChanges)
        }
        field.performClick().assertIsFocused()
        compose.runOnIdle {
            assertEquals(TextRange(0), editor.selection)
            assertEquals("Reopening restores the editing viewport", scrolled, editor.scrollState.value)
            assertEquals(0, sends)
        }
    }
}
