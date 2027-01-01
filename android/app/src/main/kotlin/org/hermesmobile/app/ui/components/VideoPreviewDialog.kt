package org.hermesmobile.app.ui.components

import android.media.MediaDataSource
import android.media.MediaPlayer
import android.net.Uri
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.WindowManager
import android.widget.MediaController
import android.widget.VideoView
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.hermesmobile.app.R
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.ui.tr

/** In-RAM MediaDataSource for zero-disk Sealed video thumbnails and playback. */
internal class ByteArrayMediaDataSource(private val bytes: ByteArray) : MediaDataSource() {
    override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
        if (position < 0L || position >= bytes.size.toLong()) return -1
        val pos = position.toInt()
        val available = bytes.size - pos
        val toRead = minOf(size, available, buffer.size - offset).coerceAtLeast(0)
        if (toRead == 0) return 0
        System.arraycopy(bytes, pos, buffer, offset, toRead)
        return toRead
    }

    override fun getSize(): Long = bytes.size.toLong()

    override fun close() = Unit
}

internal data class ActiveVideoPreview(
    val file: File? = null,
    val ramBytes: ByteArray? = null,
    val mime: String,
    val filename: String,
    val sourceKey: ProfileConversationKey? = null,
)

/** Full-screen in-app video player dialog supporting both disk-cached normal videos and RAM-only Sealed videos. */
@Composable
internal fun VideoPreviewDialog(
    video: ActiveVideoPreview?,
    onDismiss: () -> Unit,
    screenPrivacyEnabled: Boolean = true,
    allowExport: Boolean = true,
) {
    if (video == null) return
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val previewKey = video.file?.absolutePath ?: "ram:${video.filename}:${video.ramBytes?.size ?: 0}"
    var actionStatus by remember(previewKey) { mutableStateOf<String?>(null) }
    var pendingExport by remember(previewKey) { mutableStateOf<PendingExportRequest?>(null) }
    var playbackError by remember(previewKey) { mutableStateOf<String?>(null) }
    var viewRef by remember(previewKey) { mutableStateOf<VideoView?>(null) }
    var ramPlayerRef by remember(previewKey) { mutableStateOf<MediaPlayer?>(null) }
    var ramPlaying by remember(previewKey) { mutableStateOf(true) }
    val currentAllowExport by androidx.compose.runtime.rememberUpdatedState(allowExport)
    var activeExportJob by remember(previewKey) { mutableStateOf<kotlinx.coroutines.Job?>(null) }
    androidx.compose.runtime.LaunchedEffect(allowExport) {
        if (!allowExport) {
            pendingExport = null
            activeExportJob?.cancel()
            activeExportJob = null
        }
    }

    val saveFailedText = tr(R.string.img_save_failed)
    val shareFailedText = tr(R.string.img_share_failed)
    val videoErrorText = tr(R.string.video_error)

    DisposableEffect(previewKey) {
        onDispose {
            runCatching { viewRef?.stopPlayback() }
            viewRef = null
            val mp = ramPlayerRef
            ramPlayerRef = null
            runCatching { mp?.stop() }
            runCatching { mp?.release() }
            // Hardware Vault: never leave plaintext reply videos on disk after closing the player.
            runCatching {
                val f = video.file
                if (f != null && f.parentFile?.name == "reply-video-cache") {
                    f.delete()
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
                .navigationBarsPadding()
                .testTag("VideoPreviewDialog"),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                TextButton(onClick = onDismiss) {
                    Text(tr(R.string.img_close), color = Color.White)
                }
                if (allowExport) {
                    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        TextButton(
                            onClick = {
                                pendingExport = PendingExportRequest(
                                    kind = PendingExportKind.SAVE_VIDEO,
                                    filename = video.filename,
                                    onConfirm = {
                                        if (!currentAllowExport) return@PendingExportRequest
                                        val guard = video.sourceKey?.let {
                                            ExportGrantGate.captureToken(it.profileRef, "${it.profileRef}|${it.sessionId}")
                                        } ?: return@PendingExportRequest
                                        activeExportJob?.cancel()
                                        activeExportJob = scope.launch {
                                            val res = withContext(Dispatchers.IO) {
                                                runCatching {
                                                    video.ramBytes ?: video.file?.readBytes() ?: error("Brak danych wideo")
                                                }.mapCatching { bytes ->
                                                    if (!currentAllowExport) throw kotlinx.coroutines.CancellationException("Eksport zablokowany")
                                                    MediaShareActions.saveVideoToGallery(context, bytes, video.mime, video.filename, exportGuard = guard).getOrThrow()
                                                }
                                            }
                                            if (currentAllowExport) {
                                                actionStatus = res.getOrElse { it.message ?: saveFailedText }
                                            }
                                        }
                                    },
                                )
                            },
                            modifier = Modifier.testTag("VideoPreviewSave"),
                        ) { Text(tr(R.string.video_save_gallery), color = Color.White) }
                        TextButton(
                            onClick = {
                                pendingExport = PendingExportRequest(
                                    kind = PendingExportKind.SHARE,
                                    filename = video.filename,
                                    onConfirm = {
                                        if (!currentAllowExport) return@PendingExportRequest
                                        val guard = video.sourceKey?.let {
                                            ExportGrantGate.captureToken(it.profileRef, "${it.profileRef}|${it.sessionId}")
                                        } ?: return@PendingExportRequest
                                        activeExportJob?.cancel()
                                        activeExportJob = scope.launch {
                                            val res = withContext(Dispatchers.IO) {
                                                runCatching {
                                                    video.ramBytes ?: video.file?.readBytes() ?: error("Brak danych wideo")
                                                }.mapCatching { bytes ->
                                                    if (!currentAllowExport) throw kotlinx.coroutines.CancellationException("Eksport zablokowany")
                                                    MediaShareActions.shareBytes(context, bytes, video.mime, video.filename, exportGuard = guard).getOrThrow()
                                                }
                                            }
                                            if (currentAllowExport && res.isFailure) {
                                                actionStatus = res.exceptionOrNull()?.message ?: shareFailedText
                                            }
                                        }
                                    },
                                )
                            },
                            modifier = Modifier.testTag("VideoPreviewShare"),
                        ) { Text(tr(R.string.img_share), color = Color.White) }
                    }
                }
            }
            Box(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentAlignment = Alignment.Center,
            ) {
                if (playbackError != null) {
                    Text(
                        playbackError!!,
                        color = Color.White,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.padding(20.dp),
                    )
                } else if (video.ramBytes != null) {
                    val ramBytes = video.ramBytes
                    AndroidView(
                        modifier = Modifier.fillMaxSize().clickable {
                            val mp = ramPlayerRef ?: return@clickable
                            runCatching {
                                if (mp.isPlaying) {
                                    mp.pause()
                                    ramPlaying = false
                                } else {
                                    mp.start()
                                    ramPlaying = true
                                }
                            }
                        },
                        factory = { ctx ->
                            SurfaceView(ctx).apply {
                                holder.addCallback(object : SurfaceHolder.Callback {
                                    override fun surfaceCreated(holder: SurfaceHolder) {
                                        var created: MediaPlayer? = null
                                        runCatching {
                                            val mp = MediaPlayer()
                                            created = mp
                                            mp.setDisplay(holder)
                                            mp.setDataSource(ByteArrayMediaDataSource(ramBytes))
                                            mp.setOnPreparedListener { prepared ->
                                                if (ramPlayerRef === prepared) {
                                                    runCatching {
                                                        prepared.isLooping = false
                                                        prepared.start()
                                                        ramPlaying = true
                                                    }.onFailure {
                                                        playbackError = videoErrorText
                                                    }
                                                } else {
                                                    runCatching { prepared.release() }
                                                }
                                            }
                                            mp.setOnErrorListener { _, _, _ ->
                                                playbackError = videoErrorText
                                                true
                                            }
                                            ramPlayerRef = mp
                                            mp.prepareAsync()
                                        }.onFailure {
                                            runCatching { created?.release() }
                                            ramPlayerRef = null
                                            playbackError = videoErrorText
                                        }
                                    }

                                    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) = Unit

                                    override fun surfaceDestroyed(holder: SurfaceHolder) {
                                        val mp = ramPlayerRef
                                        ramPlayerRef = null
                                        runCatching { mp?.stop() }
                                        runCatching { mp?.release() }
                                    }
                                })
                            }
                        },
                    )
                } else if (video.file != null) {
                    val diskFile = video.file
                    AndroidView(
                        modifier = Modifier.fillMaxSize(),
                        factory = { ctx ->
                            VideoView(ctx).apply {
                                val controller = MediaController(ctx)
                                controller.setAnchorView(this)
                                setMediaController(controller)
                                setOnPreparedListener { mp ->
                                    mp.isLooping = false
                                    start()
                                }
                                setOnErrorListener { _, _, _ ->
                                    playbackError = videoErrorText
                                    true
                                }
                                setVideoURI(Uri.fromFile(diskFile))
                                viewRef = this
                            }
                        },
                    )
                }
            }
            actionStatus?.let { msg ->
                Text(
                    msg,
                    color = Color.White.copy(alpha = 0.88f),
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                )
            }
        }
    }
}
