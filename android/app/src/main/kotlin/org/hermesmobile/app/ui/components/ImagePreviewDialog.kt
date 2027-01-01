package org.hermesmobile.app.ui.components

import android.content.Context
import android.graphics.Bitmap
import android.view.WindowManager
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.hermesmobile.app.R
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.ui.tr

/** Full-screen black lightbox with pinch-to-zoom, pan, double-tap zoom, and Save/Share actions (FR-046). */
@Composable
internal fun ImagePreviewDialog(
    bitmap: Bitmap?,
    error: String?,
    onDismiss: () -> Unit,
    screenPrivacyEnabled: Boolean = true,
    allowExport: Boolean = true,
    sourceKey: ProfileConversationKey? = null,
    exportImage: suspend (Context, PendingExportKind, Bitmap, String, ExportGrantToken) -> Result<String?> =
        MediaShareActions::exportImage,
    rawBytes: ByteArray? = null,
    rawMime: String? = null,
    filename: String = MediaShareActions.IMAGE_EXPORT_NAME,
    exportImageBytes: suspend (Context, PendingExportKind, ByteArray, String, String, ExportGrantToken) -> Result<String?> =
        MediaShareActions::exportImageBytes,
) {
    if (bitmap == null && error == null) return
    val context = LocalContext.current
    var actionStatus by remember(bitmap) { mutableStateOf<String?>(null) }
    var pendingExport by remember(bitmap, sourceKey) { mutableStateOf<PendingExportRequest?>(null) }
    val scope = rememberCoroutineScope()
    var exportJob by remember(bitmap, sourceKey) { mutableStateOf<Job?>(null) }
    val exporting = exportJob != null
    DisposableEffect(bitmap, sourceKey, allowExport) {
        onDispose { exportJob?.cancel() }
    }
    var scale by remember(bitmap) { mutableFloatStateOf(1f) }
    var offset by remember(bitmap) { mutableStateOf(Offset.Zero) }
    val currentAllowExport by androidx.compose.runtime.rememberUpdatedState(allowExport)
    androidx.compose.runtime.LaunchedEffect(allowExport) {
        if (!allowExport) pendingExport = null
    }

    val saveFailedText = tr(R.string.img_save_failed)
    val shareFailedText = tr(R.string.img_share_failed)
    val imgAlt = tr(R.string.img_alt)
    fun requestExport(kind: PendingExportKind) {
        val image = bitmap ?: return
        val key = sourceKey ?: return
        if (exportJob != null || !currentAllowExport) return
        val targetFilename = filename.ifBlank { MediaShareActions.IMAGE_EXPORT_NAME }
        pendingExport = PendingExportRequest(kind, targetFilename) {
            if (!currentAllowExport || exportJob != null) return@PendingExportRequest
            val guard = ExportGrantGate.captureToken(key.profileRef, "${key.profileRef}|${key.sessionId}")
                ?: return@PendingExportRequest
            actionStatus = null
            exportJob = scope.launch {
                try {
                    val result = withContext(Dispatchers.IO) {
                        if (rawBytes != null && rawBytes.isNotEmpty()) {
                            exportImageBytes(context, kind, rawBytes, rawMime ?: "image/png", targetFilename, guard)
                        } else {
                            exportImage(context, kind, image, targetFilename, guard)
                        }
                    }
                    if (currentAllowExport) {
                        actionStatus = result.getOrElse {
                            if (kind == PendingExportKind.SHARE) shareFailedText else saveFailedText
                        }
                    }
                } finally {
                    exportJob = null
                }
            }
        }
    }

    ExportConfirmDialog(pendingExport) { pendingExport = null }
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        val dialogView = LocalView.current
        SideEffect {
            val dialogWindow = (dialogView.parent as? DialogWindowProvider)?.window
            dialogWindow?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }
        Column(
            modifier = Modifier
                .fillMaxSize()
                .background(Color.Black.copy(alpha = 0.96f))
                .statusBarsPadding()
                .navigationBarsPadding(),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                TextButton(onClick = onDismiss) {
                    Text(tr(R.string.img_close), color = Color.White)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (scale > 1.05f) {
                        TextButton(onClick = { scale = 1f; offset = Offset.Zero }) {
                            Text("1×", color = Color.White)
                        }
                    }
                    if (bitmap != null && allowExport) {
                        TextButton(
                            enabled = !exporting,
                            onClick = { requestExport(PendingExportKind.SAVE_IMAGE) },
                            modifier = Modifier.testTag("ImagePreviewSave"),
                        ) { Text(tr(R.string.action_save), color = Color.White) }
                        TextButton(
                            enabled = !exporting,
                            onClick = { requestExport(PendingExportKind.SHARE) },
                            modifier = Modifier.testTag("ImagePreviewShare"),
                        ) { Text(tr(R.string.img_share), color = Color.White) }
                    }
                }
            }
            if (exporting) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth().testTag("ImageExportProgress"))
            }
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .testTag("ImagePreviewZoomContainer")
                    .pointerInput(bitmap) {
                        detectTransformGestures { _, pan, zoom, _ ->
                            val nextScale = (scale * zoom).coerceIn(1f, 5f)
                            scale = nextScale
                            offset = if (nextScale <= 1.01f) Offset.Zero else offset + pan
                        }
                    }
                    .pointerInput(bitmap) {
                        detectTapGestures(
                            onDoubleTap = {
                                if (scale > 1.1f) {
                                    scale = 1f
                                    offset = Offset.Zero
                                } else {
                                    scale = 2.5f
                                }
                            },
                        )
                    },
                contentAlignment = Alignment.Center,
            ) {
                if (bitmap != null) {
                    Image(
                        bitmap = bitmap.asImageBitmap(),
                        contentDescription = imgAlt,
                        contentScale = ContentScale.Fit,
                        modifier = Modifier
                            .fillMaxSize()
                            .graphicsLayer(
                                scaleX = scale,
                                scaleY = scale,
                                translationX = offset.x,
                                translationY = offset.y,
                            ),
                    )
                } else {
                    Text(
                        error.orEmpty(),
                        color = Color.White,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.padding(20.dp),
                    )
                }
            }
            actionStatus?.let { msg ->
                Text(
                    msg,
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                    style = MaterialTheme.typography.bodySmall,
                    color = Color(0xFF60D990),
                )
            }
        }
    }
}
