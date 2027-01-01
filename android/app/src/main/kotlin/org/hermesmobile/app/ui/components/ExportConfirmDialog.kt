package org.hermesmobile.app.ui.components

import android.view.WindowManager
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.window.DialogWindowProvider
import org.hermesmobile.app.R
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.ui.tr

internal enum class PendingExportKind {
    SAVE_IMAGE,
    SAVE_VIDEO,
    SAVE_FILE,
    SHARE,
    OPEN_FILE,
}

internal data class PendingExportRequest(
    val kind: PendingExportKind,
    val filename: String,
    val onConfirm: () -> Unit,
)

/**
 * Pure policy for deciding whether a conversation allows exporting media/files/copying text.
 * - Normal profiles: always allowed (every file export still passes through [ExportConfirmDialog]).
 * - 100% Private profiles: hard-blocked by default unless the user explicitly enabled ephemeral
 *   RAM-only unlock for this exact `(profileRef, sessionId)` conversation.
 */
internal object PrivateExportPolicy {
    fun allowExport(
        profileRef: String,
        sessionId: String,
        privateProfiles: Set<String>,
        unlockedKey: ProfileConversationKey?,
    ): Boolean =
        profileRef !in privateProfiles ||
            (unlockedKey != null && unlockedKey.profileRef == profileRef && unlockedKey.sessionId == sessionId)
}

@Composable
internal fun ExportConfirmDialog(
    request: PendingExportRequest?,
    onDismiss: () -> Unit,
) {
    if (request == null) return
    val title = when (request.kind) {
        PendingExportKind.SHARE -> tr(R.string.export_confirm_share_title)
        PendingExportKind.OPEN_FILE -> tr(R.string.file_open)
        PendingExportKind.SAVE_IMAGE,
        PendingExportKind.SAVE_VIDEO,
        PendingExportKind.SAVE_FILE -> tr(R.string.export_confirm_save_title)
    }
    val body = when (request.kind) {
        PendingExportKind.SAVE_IMAGE -> tr(R.string.export_confirm_save_gallery_body, request.filename, "Pictures/Hermes")
        PendingExportKind.SAVE_VIDEO -> tr(R.string.export_confirm_save_gallery_body, request.filename, "Movies/Hermes")
        PendingExportKind.SAVE_FILE -> tr(R.string.export_confirm_save_downloads_body, request.filename)
        PendingExportKind.SHARE, PendingExportKind.OPEN_FILE -> tr(R.string.export_confirm_share_body, request.filename)
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            val dialogView = LocalView.current
            SideEffect {
                (dialogView.parent as? DialogWindowProvider)?.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
            }
            Text(title)
        },
        text = { Text(body) },
        confirmButton = {
            TextButton(
                onClick = {
                    val action = request.onConfirm
                    onDismiss()
                    action()
                },
                modifier = Modifier.testTag("ExportConfirmProceed"),
            ) { Text(tr(R.string.export_confirm_proceed)) }
        },
        dismissButton = {
            TextButton(
                onClick = onDismiss,
                modifier = Modifier.testTag("ExportConfirmCancel"),
            ) { Text(tr(R.string.action_cancel)) }
        },
    )
}

@Composable
internal fun PrivateExportUnlockDialog(
    visible: Boolean,
    onDismiss: () -> Unit,
    onConfirmUnlock: () -> Unit,
) {
    if (!visible) return
    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            val dialogView = LocalView.current
            SideEffect {
                (dialogView.parent as? DialogWindowProvider)?.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
            }
            Text(tr(R.string.private_export_unlock_dialog_title))
        },
        text = { Text(tr(R.string.private_export_unlock_dialog_body)) },
        confirmButton = {
            TextButton(
                onClick = {
                    onDismiss()
                    onConfirmUnlock()
                },
                modifier = Modifier.testTag("PrivateExportUnlockConfirm"),
            ) { Text(tr(R.string.private_export_unlock_confirm)) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(tr(R.string.action_cancel)) }
        },
    )
}
