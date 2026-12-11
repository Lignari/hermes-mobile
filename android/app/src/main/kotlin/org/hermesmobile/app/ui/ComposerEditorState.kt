package org.hermesmobile.app.ui

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.TextRange

/**
 * UI-only editor state. Hoist one instance per (sessionId, bindingEpoch), outside
 * the pager. The repository remains the owner of the draft String; this object
 * retains native selection/composition and the editing viewport, not routing.
 */
@Stable
class ComposerEditorState(initialText: String = "") {
    val textFieldState = TextFieldState(initialText = initialText)
    val scrollState = ScrollState(0)
    // Foundation collapses on blur before onFocusChanged. Native input records
    // its selection synchronously, gated by the live native focus group.
    private var editingSelection by mutableStateOf(textFieldState.selection)
    // Not snapshot state: InputTransformation records input without publishing
    // observable state or editing TextFieldState from inside its transaction.
    private var latestEditingSelection = editingSelection
    private var editing by mutableStateOf(false)
    private var editingScroll = 0
    val selection: TextRange get() = if (editing) textFieldState.selection else editingSelection
    val text: String get() = textFieldState.text.toString()

    /** Detached read-only context for an explicitly retained previous ordinary draft. */
    fun retainedContext(): org.json.JSONObject = org.json.JSONObject().put("text", text)
        .put("selection_start", selection.start).put("selection_end", selection.end)
        .put("scroll", if (editing) scrollState.value else editingScroll)

    private var lastExternalText = initialText
    private var lastReportedText = initialText

    /** Selection alone never becomes an updateDraft call. Reversed ranges are retained. */
    fun setSelection(range: TextRange) {
        val target = TextRange(range.start.coerceIn(0, text.length), range.end.coerceIn(0, text.length))
        editingSelection = target
        latestEditingSelection = target
        textFieldState.edit {
            selection = target
        }
    }

    /** Called synchronously for native input ONLY while the focus group has focus. */
    internal fun rememberEditingSelection(range: TextRange) {
        if (editing) latestEditingSelection = range
    }

    /** Explicit Hide/Back captures synchronously, BEFORE hide/clearFocus. */
    internal fun preserveBeforeBlur() {
        if (editing) latestEditingSelection = textFieldState.selection
        retainEditingState()
    }

    /** Also used on native blur/disposal, where the native selection is too late. */
    internal fun retainEditingState() {
        if (editing) {
            editingSelection = latestEditingSelection
            editingScroll = scrollState.value
        }
        editing = false
    }

    internal fun beginEditing() {
        setSelection(editingSelection)
        editing = true
    }

    /** Run after the expanded native field has laid out and followed its cursor. */
    internal fun restoreEditingViewport() {
        scrollState.dispatchRawDelta((editingScroll - scrollState.value).toFloat())
    }

    /**
     * Apply a parent-validated, repository-accepted draft and its intended cursor
     * together. Clamp against the NEW text, not the previous editor length. This
     * is UI reconciliation only and must never echo into updateDraft.
     */
    private fun clampSurrogateSafe(text: String, offset: Int): Int {
        val c = offset.coerceIn(0, text.length)
        return if (c > 0 && c < text.length && Character.isHighSurrogate(text[c - 1]) && Character.isLowSurrogate(text[c])) c - 1 else c
    }

    fun replaceText(text: String, selection: TextRange) {
        lastExternalText = text
        lastReportedText = text
        val target = TextRange(clampSurrogateSafe(text, selection.start), clampSurrogateSafe(text, selection.end))
        val textChanged = this.text != text
        editingSelection = target
        latestEditingSelection = target
        if (!textChanged && textFieldState.selection == target) return
        textFieldState.edit {
            if (textChanged) replace(0, length, text)
            this.selection = target
        }
    }

    /**
     * Reconcile a repository update without recreating the native editor. An echo
     * of our own edit must not reset selection, IME composition or scroll. For a
     * real replacement, map both selection endpoints through its changed span.
     */
    fun reconcileExternalText(value: String) {
        val old = text
        if (value == lastExternalText && value == old) return
        lastExternalText = value
        lastReportedText = value
        if (old == value) return
        val oldSelection = selection
        var prefix = 0
        while (prefix < old.length && prefix < value.length && old[prefix] == value[prefix]) prefix++
        var suffix = 0
        while (suffix < old.length - prefix && suffix < value.length - prefix &&
            old[old.lastIndex - suffix] == value[value.lastIndex - suffix]) suffix++
        val oldEnd = old.length - suffix
        val newEnd = value.length - suffix
        fun mapped(offset: Int): Int = clampSurrogateSafe(
            value,
            when {
                offset <= prefix -> offset
                offset >= oldEnd -> offset + value.length - old.length
                else -> (prefix + (offset - prefix).coerceAtMost(newEnd - prefix))
            },
        )
        val mappedSelection = TextRange(mapped(oldSelection.start), mapped(oldSelection.end))
        editingSelection = mappedSelection
        latestEditingSelection = mappedSelection
        textFieldState.edit {
            replace(0, length, value)
            selection = mappedSelection
        }
    }

    internal fun reportTextChange(onDraftChange: (String) -> Unit) {
        val current = text
        if (current != lastReportedText) {
            lastReportedText = current
            onDraftChange(current)
        }
    }
}
