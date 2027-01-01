package org.hermesmobile.app.ui

import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.InputTransformation
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.KeyboardHide
import androidx.compose.material.icons.filled.OpenInFull
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.FocusTargetModifierNode
import androidx.compose.ui.focus.Focusability
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.node.DelegatingNode
import androidx.compose.ui.node.ModifierNodeElement
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.Clipboard
import androidx.compose.ui.platform.ClipboardManager
import androidx.compose.ui.platform.InspectorInfo
import androidx.compose.ui.platform.InterceptPlatformTextInput
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.LocalTextToolbar
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.NativeClipboard
import androidx.compose.ui.platform.TextToolbar
import androidx.compose.ui.platform.TextToolbarStatus
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.PlatformImeOptions
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import org.hermesmobile.app.R

/** No-op TextToolbar that disables system Copy/Cut/Share context actions in Sealed profiles. */
internal object NoCopyTextToolbar : TextToolbar {
    override val status: TextToolbarStatus = TextToolbarStatus.Hidden
    override fun hide() {}
    override fun showMenu(
        rect: Rect,
        onCopyRequested: (() -> Unit)?,
        onPasteRequested: (() -> Unit)?,
        onCutRequested: (() -> Unit)?,
        onSelectAllRequested: (() -> Unit)?,
    ) {}
}

/** Write-blocking Compose Clipboard wrapper: permits paste while silently dropping Copy/Cut writes (Ctrl+C, Ctrl+X, accessibility). */
private class WriteBlockingClipboard(private val delegate: Clipboard) : Clipboard {
    override val nativeClipboard: NativeClipboard get() = delegate.nativeClipboard
    override suspend fun getClipEntry(): ClipEntry? = delegate.getClipEntry()
    override suspend fun setClipEntry(clipEntry: ClipEntry?) {
        // Blocked in Sealed profiles.
    }
}

@Suppress("DEPRECATION")
private class WriteBlockingClipboardManager(private val delegate: ClipboardManager) : ClipboardManager {
    override fun setText(annotatedString: AnnotatedString) {}
    override fun getText(): AnnotatedString? = delegate.getText()
    override fun hasText(): Boolean = delegate.hasText()
    override fun getClip(): ClipEntry? = delegate.getClip()
    override fun setClip(clipEntry: ClipEntry?) {}
}

/** Wraps Sealed text inputs with NoCopyTextToolbar, write-blocking Clipboard, and IME_FLAG_NO_PERSONALIZED_LEARNING. */
@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun SealedSecureTextInput(
    sealed: Boolean,
    content: @Composable () -> Unit,
) {
    if (!sealed) {
        content()
        return
    }
    val curClipboard = LocalClipboard.current
    @Suppress("DEPRECATION")
    val curClipboardManager = LocalClipboardManager.current
    val blockingClipboard = remember(curClipboard) { WriteBlockingClipboard(curClipboard) }
    @Suppress("DEPRECATION")
    val blockingManager = remember(curClipboardManager) { WriteBlockingClipboardManager(curClipboardManager) }
    @Suppress("DEPRECATION")
    CompositionLocalProvider(
        LocalTextToolbar provides NoCopyTextToolbar,
        LocalClipboard provides blockingClipboard,
        LocalClipboardManager provides blockingManager,
    ) {
        InterceptPlatformTextInput(
            interceptor = { request, nextHandler ->
                nextHandler.startInputMethod { outAttributes ->
                    request.createInputConnection(outAttributes).also {
                        outAttributes.imeOptions =
                            outAttributes.imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
                    }
                }
            },
            content = content,
        )
    }
}

/** One native editor; repository retains draft, route and submission ownership. */
@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun ChatComposer(draft: String, onDraftChange: (String) -> Unit, enabled: Boolean,
    onDismiss: () -> Unit, onSend: () -> Unit, modifier: Modifier = Modifier,
    onMic: (() -> Unit)? = null, micActive: Boolean = false, hasAttachments: Boolean = false,
    attachmentControl: (@Composable () -> Unit)? = null,
    editorState: ComposerEditorState? = null,
    onEditingChange: (Boolean) -> Unit = {},
    canStartCapture: Boolean = enabled,
    microphoneLabel: String? = null,
    onFinishDictation: (() -> Unit)? = null,
    editEnabled: Boolean = true,
    allowCopy: Boolean = true) {
    val resolvedMicLabel = microphoneLabel ?: tr(R.string.composer_mic_draft)
    val composerHint = tr(R.string.chat_composer_hint)
    val hideKeyboardDesc = tr(R.string.composer_hide_keyboard)
    val finishDictationDesc = tr(R.string.composer_finish_dictation)
    val sendDesc = tr(R.string.composer_send_desc)
    val localEditor = remember { ComposerEditorState(draft) }
    val editor = editorState ?: localEditor
    val currentDraftChange by rememberUpdatedState(onDraftChange)
    val currentEditingChange by rememberUpdatedState(onEditingChange)
    // Selection/composition updates never become repository mutations.
    SideEffect { editor.reconcileExternalText(draft) }
    LaunchedEffect(editor) {
        snapshotFlow { editor.text }.collect { editor.reportTextChange(currentDraftChange) }
    }
    val focus = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    val isWide = LocalConfiguration.current.screenWidthDp >= 840
    var focused by remember(editor) { mutableStateOf(false) }
    var expandedEditorOpen by remember(editor) { mutableStateOf(false) }
    var restoreViewport by remember(editor) { mutableStateOf(false) }
    val nativeFocus = remember { ComposerNativeFocus() }
    val rememberNativeSelection = remember(editor, nativeFocus) {
        InputTransformation {
            // In 1.9.0 blur also runs this transformation, but the native focus
            // owner has ALREADY cleared its active target. Unlike onFocusChanged
            // or FocusInteraction, this live query is not a late notification.
            if (nativeFocus.hasFocus) editor.rememberEditingSelection(selection)
        }
    }
    val restingFocus = remember { FocusRequester() }
    val editorFocus = remember { FocusRequester() }
    val readingScroll = remember(editor) { ScrollState(0) }
    DisposableEffect(editor) {
        onDispose {
            // Native detach may already have collapsed its range. Keep the
            // editing memento, not that late reading-mode cursor.
            editor.retainEditingState()
            if (focused) {
                focused = false
                currentEditingChange(false)
            }
            restoreViewport = false
        }
    }
    val dismiss = {
        editor.preserveBeforeBlur()
        keyboard?.hide()
        focus.clearFocus(force = true)
        restingFocus.requestFocus()
        onDismiss()
    }
    // Only the explicit send button submits, never Enter or an IME action.
    val submit = {
        if (enabled) {
            editor.reportTextChange(currentDraftChange)
            dismiss()
            onSend()
        }
    }
    BackHandler(enabled = focused) { dismiss() }
    Surface(modifier, shape = RoundedCornerShape(18.dp),
        color = MaterialTheme.colorScheme.surfaceVariant,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)) {
        Row(Modifier.heightIn(min = 56.dp).padding(4.dp).focusRequester(restingFocus).focusable(),
            verticalAlignment = Alignment.CenterVertically) {
            attachmentControl?.invoke()
            Box(Modifier.weight(1f).ownConversationGestures().then(ComposerFocusGroup(nativeFocus))) {
                SealedSecureTextInput(sealed = !allowCopy) {
                InterceptPlatformTextInput(
                    interceptor = { request, nextHandler ->
                        nextHandler.startInputMethod { outAttributes ->
                            request.createInputConnection(outAttributes).also {
                                outAttributes.imeOptions =
                                    outAttributes.imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
                            }
                        }
                    },
                ) {
                BasicTextField(
                    state = editor.textFieldState,
                    enabled = editEnabled,
                    inputTransformation = rememberNativeSelection,
                    modifier = Modifier.fillMaxWidth().heightIn(max = if (isWide) 220.dp else 156.dp)
                        .padding(horizontal = 3.dp, vertical = 10.dp)
                        .focusRequester(editorFocus)
                        .onPreviewKeyEvent { event ->
                            if (event.type == KeyEventType.KeyDown && event.isCtrlPressed &&
                                (event.key == Key.Enter || event.key == Key.NumPadEnter)
                            ) {
                                if (enabled) submit()
                                true
                            } else {
                                false
                            }
                        }
                        .onFocusChanged {
                            if (focused != it.isFocused) {
                                if (it.isFocused) {
                                    editor.beginEditing()
                                    restoreViewport = true
                                } else {
                                    editor.retainEditingState()
                                    restoreViewport = false
                                }
                                focused = it.isFocused
                                currentEditingChange(focused)
                            }
                        }
                        .onGloballyPositioned {
                            if (focused && restoreViewport) {
                                // Restore after native layout's cursor-follow,
                                // not on a timer or before the expanded layout.
                                editor.restoreEditingViewport()
                                restoreViewport = false
                            }
                        },
                    // MultiLine(1, 1), NOT SingleLine: retain all newlines and the
                    // full native EditableText/SetText semantics while reading.
                    lineLimits = TextFieldLineLimits.MultiLine(
                        minHeightInLines = 1,
                        maxHeightInLines = if (focused) (if (isWide) 7 else 5) else 1,
                    ),
                    scrollState = if (focused) editor.scrollState else readingScroll,
                    textStyle = MaterialTheme.typography.bodyMedium.copy(color = MaterialTheme.colorScheme.onSurface),
                    cursorBrush = SolidColor(MaterialTheme.colorScheme.onSurface),
                    keyboardOptions = KeyboardOptions(
                        imeAction = ImeAction.Default,
                        autoCorrectEnabled = false,
                        platformImeOptions = PlatformImeOptions(privateImeOptions = "nm"),
                    ),
                    onKeyboardAction = { /* Never dismiss or send from the IME. */ },
                    decorator = { input ->
                        Box {
                            if (editor.text.isEmpty()) Text(composerHint,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                            input()
                        }
                    })
                }
                }
                if (!focused && editEnabled) {
                    // The first tap reopens the saved selection/viewport instead
                    // of hit-testing a position in the collapsed band. All further
                    // cursor/selection gestures are handled by the native editor.
                    Box(Modifier.matchParentSize().clickable(
                        interactionSource = remember { MutableInteractionSource() }, indication = null,
                    ) { editorFocus.requestFocus(); keyboard?.show() }.clearAndSetSemantics {})
                }
            }
            // Audit fix (UI_DESIGN_SYSTEM §6): only occupy space for KeyboardHide when the editor is focused.
            val expandEditorDesc = tr(R.string.composer_expand_desc)
            if (editEnabled && (focused || editor.text.length > 80 || editor.text.contains('\n'))) {
                IconButton(
                    onClick = { expandedEditorOpen = true },
                    modifier = Modifier.size(44.dp).testTag("ExpandComposerButton").semantics {
                        contentDescription = expandEditorDesc
                    },
                ) {
                    Icon(Icons.Default.OpenInFull, expandEditorDesc, Modifier.size(18.dp))
                }
            }
            if (focused) {
                IconButton(
                    onClick = { dismiss() },
                    modifier = Modifier.size(48.dp).testTag("KeyboardHide48dp"),
                ) {
                    Icon(Icons.Default.KeyboardHide, hideKeyboardDesc, Modifier.size(20.dp))
                }
            }
            // Finalization is local, independent of send/network busy. The parent's
            // separate voice bar owns live-conversation Stop, including with text.
            if (micActive && onFinishDictation != null) {
                IconButton(onClick = onFinishDictation, modifier = Modifier.size(48.dp)) {
                    ReferenceIcon("stop", finishDictationDesc, Modifier.size(20.dp))
                }
            }
            val microphone = onMic != null && editor.text.isBlank() && !hasAttachments
            val currentMicrophone by rememberUpdatedState(microphone)
            var pressedMicrophone by remember(editor) { mutableStateOf<Boolean?>(null) }
            FilledIconButton(
                onClick = {
                    // A late transcription/recomposition during a press must not
                    // turn an intended microphone tap into a send (or vice versa).
                    if (pressedMicrophone == null || pressedMicrophone == microphone) {
                        if (microphone) {
                            if (canStartCapture && !micActive) { dismiss(); onMic?.invoke() }
                        } else submit()
                    }
                },
                enabled = if (microphone) canStartCapture && !micActive else enabled,
                modifier = Modifier.size(48.dp).testTag("ComposerPrimaryAction").pointerInput(editor) {
                    awaitEachGesture {
                        awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                        pressedMicrophone = currentMicrophone
                        try {
                            do {
                                // Observe only: native button handles the press in
                                // Main before we release this intent in Final.
                                val event = awaitPointerEvent(PointerEventPass.Final)
                            } while (event.changes.any { it.pressed })
                        } finally {
                            pressedMicrophone = null
                        }
                    }
                }, shape = CircleShape,
                colors = IconButtonDefaults.filledIconButtonColors(
                    containerColor = MaterialTheme.colorScheme.onSurface,
                    contentColor = MaterialTheme.colorScheme.surface)) {
                if (microphone) ReferenceIcon("mic", resolvedMicLabel, Modifier.size(20.dp))
                else ReferenceIcon("send", sendDesc, Modifier.size(20.dp))
            }
        }
    }
    if (expandedEditorOpen) {
        Dialog(
            onDismissRequest = { expandedEditorOpen = false },
            properties = DialogProperties(usePlatformDefaultWidth = false),
        ) {
            val dialogView = LocalView.current
            SideEffect {
                (dialogView.parent as? DialogWindowProvider)?.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
            }
            Surface(
                modifier = Modifier
                    .fillMaxSize()
                    .statusBarsPadding()
                    .navigationBarsPadding()
                    .imePadding()
                    .padding(16.dp)
                    .testTag("ExpandedComposerDialog"),
                shape = RoundedCornerShape(18.dp),
                tonalElevation = 4.dp,
            ) {
                Column(
                    Modifier.fillMaxSize().padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(tr(R.string.composer_expanded_title), style = MaterialTheme.typography.titleMedium)
                        Text(
                            "Ctrl+Enter",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Surface(
                        modifier = Modifier.weight(1f).fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                    ) {
                        SealedSecureTextInput(sealed = !allowCopy) {
                            InterceptPlatformTextInput(
                                interceptor = { request, nextHandler ->
                                    nextHandler.startInputMethod { outAttributes ->
                                        request.createInputConnection(outAttributes).also {
                                            outAttributes.imeOptions =
                                                outAttributes.imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
                                        }
                                    }
                                },
                            ) {
                                BasicTextField(
                                    state = editor.textFieldState,
                                    enabled = editEnabled,
                                    textStyle = MaterialTheme.typography.bodyMedium.copy(color = MaterialTheme.colorScheme.onSurface),
                                    cursorBrush = SolidColor(MaterialTheme.colorScheme.onSurface),
                                    keyboardOptions = KeyboardOptions(
                                        imeAction = ImeAction.Default,
                                        autoCorrectEnabled = false,
                                        platformImeOptions = PlatformImeOptions(privateImeOptions = "nm"),
                                    ),
                                    modifier = Modifier
                                        .fillMaxSize()
                                        .padding(12.dp)
                                        .testTag("ExpandedComposerInput")
                                        .onPreviewKeyEvent { event ->
                                            if (event.type == KeyEventType.KeyDown && event.isCtrlPressed &&
                                                (event.key == Key.Enter || event.key == Key.NumPadEnter)
                                            ) {
                                                if (enabled) {
                                                    expandedEditorOpen = false
                                                    submit()
                                                }
                                                true
                                            } else {
                                                false
                                            }
                                        },
                                    decorator = { input ->
                                        Box {
                                            if (editor.text.isEmpty()) {
                                                Text(
                                                    composerHint,
                                                    style = MaterialTheme.typography.bodyMedium,
                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                )
                                            }
                                            input()
                                        }
                                    },
                                )
                            }
                        }
                    }
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.End,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        TextButton(
                            onClick = { expandedEditorOpen = false },
                            modifier = Modifier.heightIn(min = 48.dp).testTag("ExpandedComposerDone"),
                        ) {
                            Text(tr(R.string.composer_expanded_done))
                        }
                        Spacer(Modifier.width(8.dp))
                        Button(
                            enabled = enabled,
                            onClick = {
                                expandedEditorOpen = false
                                submit()
                            },
                            modifier = Modifier.heightIn(min = 48.dp).testTag("ExpandedComposerSend"),
                        ) {
                            Text(sendDesc)
                        }
                    }
                }
            }
        }
    }
}

/** A public, non-focusable group around ONLY the editor, not a second editor target. */
private class ComposerNativeFocus {
    var target: FocusTargetModifierNode? = null
    val hasFocus: Boolean get() = target?.focusState?.hasFocus == true
}

private data class ComposerFocusGroup(val focus: ComposerNativeFocus) :
    ModifierNodeElement<ComposerFocusGroupNode>() {
    override fun create() = ComposerFocusGroupNode(focus)
    override fun update(node: ComposerFocusGroupNode) { node.update(focus) }
    override fun InspectorInfo.inspectableProperties() { name = "composerFocusGroup" }
}

private class ComposerFocusGroupNode(private var focus: ComposerNativeFocus) : DelegatingNode() {
    private val target = delegate(FocusTargetModifierNode(focusability = Focusability.Never))
    override fun onAttach() { focus.target = target }
    override fun onDetach() { if (focus.target === target) focus.target = null }
    fun update(value: ComposerNativeFocus) {
        if (focus === value) return
        if (focus.target === target) focus.target = null
        focus = value
        if (isAttached) focus.target = target
    }
}

