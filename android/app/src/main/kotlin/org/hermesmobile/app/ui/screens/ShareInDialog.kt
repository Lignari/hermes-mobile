package org.hermesmobile.app.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.PlatformImeOptions
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.data.AttachmentPolicy
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ValidatedAttachment
import org.hermesmobile.app.data.truncateMessageTextSafe
import org.hermesmobile.app.ui.SealedSecureTextInput
import org.hermesmobile.app.ui.tr

internal data class PendingShareIn(
    val text: String? = null,
    val attachment: ValidatedAttachment? = null,
    val textTruncated: Boolean = false,
)

internal data class ShareConflicts(val tooLong: Boolean, val occupied: Boolean) {
    val message: Int? get() = when {
        tooLong -> R.string.share_draft_conflict
        occupied -> R.string.share_attachment_conflict
        else -> null
    }
}

// A newly opened target can restore a draft. Re-evaluate both components after partial acceptance.
internal fun PendingShareIn.conflictsWith(chat: ProfileChat?): ShareConflicts {
    val draft = chat?.draft.orEmpty()
    val trimmed = text.orEmpty().trim()
    val merged = if (draft.isBlank()) trimmed else "$draft\n$trimmed"
    return ShareConflicts(
        tooLong = trimmed.isNotEmpty() && truncateMessageTextSafe(merged).second,
        occupied = attachment != null && (chat?.pendingAttachment != null || chat?.retryShare != null),
    )
}

/**
 * Explicit Share-in target picker (FR-017, T-033, T-039):
 * Requires conscious selection of profile and conversation; NEVER auto-sends.
 */
@Composable
internal fun ShareInTargetDialog(
    share: PendingShareIn,
    state: ProfileReadState,
    onConfirm: (ProfileConversationKey, PendingShareIn) -> Unit,
    onDismiss: () -> Unit,
    onMore: (String) -> Unit = {},
) {
    var selectedProfileRef by remember(state.catalog) { mutableStateOf<String?>(state.catalog.firstOrNull()?.ref) }
    var selectedKey by remember { mutableStateOf<ProfileConversationKey?>(null) }
    var editedText by remember(share) { mutableStateOf(share.text) }
    var editing by remember(share) { mutableStateOf(false) }
    val matchingRows = state.rows.filter { row ->
        selectedProfileRef == null || row.key.profileRef == selectedProfileRef
    }

    val selectedChat = state.chat?.takeIf { it.key == selectedKey }
    val pending = share.copy(text = editedText)
    val conflict = remember(pending, selectedChat?.draft, selectedChat?.pendingAttachment, selectedChat?.retryShare) {
        pending.conflictsWith(selectedChat)
    }
    val busy = selectedChat?.sending == true || (share.attachment != null &&
        (!state.writesEnabled || selectedChat?.uploadingAttachment == true))
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.share_title)) },
        text = {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                share.attachment?.let { att ->
                    Text(
                        tr(R.string.share_file, att.filename, AttachmentPolicy.formatByteSize(att.bytes.size.toLong())),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                share.text?.takeIf { it.isNotBlank() }?.let { txt ->
                    if (editing || conflict.tooLong) {
                        SealedSecureTextInput(sealed = true) {
                            OutlinedTextField(
                                value = editedText.orEmpty(),
                                onValueChange = { editing = true; editedText = it },
                                label = { Text(tr(R.string.share_edit_text)) },
                                maxLines = 3,
                                keyboardOptions = KeyboardOptions(
                                    autoCorrectEnabled = false,
                                    platformImeOptions = PlatformImeOptions(privateImeOptions = "nm"),
                                ),
                                modifier = Modifier.fillMaxWidth().testTag("ShareInEditText"),
                            )
                        }
                    } else {
                        Text(
                            tr(R.string.share_text, txt.take(120)),
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    if (share.textTruncated) {
                        Text(
                            tr(R.string.share_text_truncated),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.testTag("ShareInTruncatedNotice"),
                        )
                    }
                }
                Text(tr(R.string.share_pick), style = MaterialTheme.typography.labelSmall)
                if (state.catalog.isNotEmpty()) {
                    LazyRow(
                        Modifier.fillMaxWidth().testTag("ShareInProfilesRow"),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        items(state.catalog, key = { it.ref }) { profile ->
                            FilterChip(
                                selected = selectedProfileRef == profile.ref,
                                onClick = {
                                    selectedProfileRef = profile.ref
                                    selectedKey = null
                                },
                                label = { Text(profile.label, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                            )
                        }
                    }
                }
                if (conflict.tooLong) {
                    Text(tr(R.string.share_draft_conflict), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                }
                if (conflict.occupied) {
                    Text(tr(R.string.share_attachment_conflict), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                }
                if (selectedKey != null && busy && conflict.message == null) {
                    Text(tr(R.string.share_busy_error), style = MaterialTheme.typography.bodySmall)
                }
                val activeProfile = state.catalog.firstOrNull { it.ref == selectedProfileRef }
                val more = activeProfile?.takeIf { state.inventory[it.ref]?.cursor != null }
                if (matchingRows.isEmpty() && more == null) {
                    when {
                        state.loading -> Text(
                            tr(R.string.share_loading),
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.testTag("ShareInLoading"),
                        )
                        selectedProfileRef != null && selectedProfileRef in state.failedProfiles -> Text(
                            tr(R.string.share_profile_error),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.testTag("ShareInProfileError"),
                        )
                        else -> Text(tr(R.string.share_none), style = MaterialTheme.typography.bodySmall)
                    }
                } else {
                    LazyColumn(Modifier.fillMaxWidth().heightIn(max = 220.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        items(matchingRows, key = { "${it.key.profileRef}:${it.key.sessionId}" }) { row ->
                            val isSelected = selectedKey == row.key
                            Surface(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable { selectedKey = row.key }
                                    .testTag("ShareInRow_${row.key.sessionId}"),
                                shape = MaterialTheme.shapes.small,
                                tonalElevation = if (isSelected) 4.dp else 1.dp,
                                color = if (isSelected) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant,
                            ) {
                                Text(
                                    row.metadata.optString("title").ifBlank { tr(R.string.row_untitled) },
                                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                        }
                        if (more != null) {
                            item(key = "share-more") {
                                TextButton(
                                    onClick = { onMore(more.ref) },
                                    enabled = !state.loading,
                                    modifier = Modifier.testTag("ShareInMore"),
                                ) { Text(tr(R.string.list_more, more.label)) }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            Button(
                enabled = !busy && conflict.message == null && (!editing || !editedText.isNullOrBlank() || share.attachment != null) &&
                    matchingRows.any { it.key == selectedKey },
                modifier = Modifier.testTag("ShareInConfirmButton"),
                onClick = { selectedKey?.let { onConfirm(it, pending) } },
            ) {
                Text(tr(R.string.share_confirm))
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(tr(R.string.action_cancel)) }
        },
    )
}
