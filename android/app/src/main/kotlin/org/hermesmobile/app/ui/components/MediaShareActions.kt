package org.hermesmobile.app.ui.components

import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.os.Environment
import android.provider.MediaStore
import androidx.core.content.FileProvider
import java.io.File
import java.util.concurrent.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.hermesmobile.app.R
import org.hermesmobile.app.data.AttachmentPolicy
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.localizedContext

internal data class ExportGrantToken(
    val profileRef: String,
    val chatKeyId: String,
    val generation: Long,
)

/**
 * Process-wide synchronized gate serializing Sealed export authorization invalidation/relock
 * against the final MediaStore IS_PENDING=0 publish or Share chooser URI handoff.
 */
internal object ExportGrantGate {
    private val lock = Any()
    private var generation: Long = 0L
    private var sessionUnlocked: Boolean = false
    private var sealedProfiles: Set<String> = emptySet()
    private var unlockedChatKeyId: String? = null

    fun updatePolicy(sessionUnlocked: Boolean, sealedProfiles: Set<String>, unlockedChatKeyId: String?) {
        synchronized(lock) {
            val changed = this.sessionUnlocked != sessionUnlocked ||
                this.sealedProfiles != sealedProfiles ||
                this.unlockedChatKeyId != unlockedChatKeyId
            this.sessionUnlocked = sessionUnlocked
            this.sealedProfiles = sealedProfiles
            this.unlockedChatKeyId = unlockedChatKeyId
            if (changed) {
                generation++
            }
        }
    }

    fun revokeAll() {
        synchronized(lock) {
            sessionUnlocked = false
            unlockedChatKeyId = null
            generation++
        }
    }

    fun revokeIfChatNot(activeChatKeyId: String?) {
        synchronized(lock) {
            if (unlockedChatKeyId != null && unlockedChatKeyId != activeChatKeyId) {
                unlockedChatKeyId = null
                generation++
            }
        }
    }

    fun captureToken(profileRef: String, chatKeyId: String): ExportGrantToken? = synchronized(lock) {
        if (!sessionUnlocked) return@synchronized null
        if (profileRef in sealedProfiles && unlockedChatKeyId != chatKeyId) return@synchronized null
        ExportGrantToken(profileRef, chatKeyId, generation)
    }

    fun <T> commitAuthorized(token: ExportGrantToken, block: () -> T): T = synchronized(lock) {
        if (!sessionUnlocked || generation != token.generation) {
            throw CancellationException("Eksport został zablokowany")
        }
        if (token.profileRef in sealedProfiles && unlockedChatKeyId != token.chatKeyId) {
            throw CancellationException("Eksport został zablokowany")
        }
        block()
    }
}

/**
 * Safe Save & Share helpers for received images (MEDIA:) and result files (FR-018, T-034).
 * Uses MediaStore (no broad storage permission on Android 12+) and FileProvider for sharing.
 */
internal object MediaShareActions {
    const val IMAGE_EXPORT_NAME = "hermes_image.png"

    // Called on IO by ImagePreviewDialog. The Android chooser is dispatched to Main below.
    suspend fun exportImage(
        context: Context,
        kind: PendingExportKind,
        bitmap: Bitmap,
        filename: String,
        guard: ExportGrantToken,
    ): Result<String?> = when (kind) {
        PendingExportKind.SAVE_IMAGE -> saveImageToGallery(context, bitmap, filename, guard)
        PendingExportKind.SHARE -> shareBitmap(context, bitmap, filename, guard).map { null }
        else -> error("Unsupported image export")
    }

    suspend fun exportImageBytes(
        context: Context,
        kind: PendingExportKind,
        bytes: ByteArray,
        mime: String,
        filename: String,
        guard: ExportGrantToken,
    ): Result<String?> = when (kind) {
        PendingExportKind.SAVE_IMAGE -> saveImageBytesToGallery(context, bytes, mime, filename, guard)
        PendingExportKind.SHARE -> {
            val res = shareBytesOnMain(context, bytes, mime, filename, guard)
            res.map { null }
        }
        else -> error("Unsupported image export")
    }

    suspend fun saveImageBytesToGallery(
        context: Context,
        bytes: ByteArray,
        mime: String,
        filename: String,
        exportGuard: ExportGrantToken,
    ): Result<String> = runCatching {
        val safeMime = if (mime.startsWith("image/")) mime else "image/png"
        val safeName = AttachmentPolicy.sanitizeFilename(filename, safeMime)
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, safeName)
            put(MediaStore.Images.Media.MIME_TYPE, safeMime)
            put(MediaStore.Images.Media.RELATIVE_PATH, "${Environment.DIRECTORY_PICTURES}/Hermes")
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
            ?: error("Nie udało się utworzyć wpisu w Galerii.")
        try {
            resolver.openOutputStream(uri)?.use { out ->
                out.write(bytes)
            } ?: error("Nie można zapisać strumienia obrazu.")
            values.clear()
            values.put(MediaStore.Images.Media.IS_PENDING, 0)
            currentCoroutineContext().ensureActive()
            val updated = ExportGrantGate.commitAuthorized(exportGuard) {
                resolver.update(uri, values, null, null)
            }
            check(updated == 1) { "Nie udało się opublikować obrazu w Galerii." }
            localizedContext(context, AppLanguageRegistry.current).getString(R.string.media_saved_gallery, safeName)
        } catch (t: Throwable) {
            runCatching { resolver.delete(uri, null, null) }
            throw t
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }

    private suspend fun shareBytesOnMain(
        context: Context,
        bytes: ByteArray,
        mime: String,
        filename: String,
        exportGuard: ExportGrantToken,
    ): Result<Unit> = runCatching {
        val dir = File(File(context.cacheDir, "shared"), java.util.UUID.randomUUID().toString())
        val safeName = AttachmentPolicy.sanitizeFilename(filename, mime)
        val target = File(dir, safeName)
        var handedOff = false
        try {
            check(dir.mkdirs())
            target.writeBytes(bytes)
            val chooser = shareChooser(context, target, mime)
            withContext(Dispatchers.Main.immediate) {
                ExportGrantGate.commitAuthorized(exportGuard) {
                    context.startActivity(chooser)
                    handedOff = true
                }
            }
        } finally {
            if (!handedOff) runCatching { dir.deleteRecursively() }
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }

    suspend fun openFileWithSystemApp(
        context: Context,
        bytes: ByteArray,
        mime: String,
        filename: String,
        exportGuard: ExportGrantToken? = null,
    ): Result<Unit> = runCatching {
        val dir = File(File(context.cacheDir, "shared"), java.util.UUID.randomUUID().toString()).apply { mkdirs() }
        val safeName = AttachmentPolicy.sanitizeFilename(filename, mime)
        val target = File(dir, safeName)
        var handedOff = false
        try {
            target.writeBytes(bytes)
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", target)
            val viewIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, mime.ifBlank { "application/octet-stream" })
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                if (context !is android.app.Activity) {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
            }
            withContext(Dispatchers.Main.immediate) {
                val handoff = {
                    context.startActivity(viewIntent)
                    handedOff = true
                }
                if (exportGuard != null) {
                    ExportGrantGate.commitAuthorized(exportGuard, handoff)
                } else {
                    handoff()
                }
            }
        } catch (anf: android.content.ActivityNotFoundException) {
            throw java.io.IOException("NO_APP_TO_OPEN", anf)
        } finally {
            if (!handedOff) runCatching { dir.deleteRecursively() }
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }

    private suspend fun saveImageToGallery(
        context: Context,
        bitmap: Bitmap,
        filename: String,
        exportGuard: ExportGrantToken,
    ): Result<String> = runCatching {
        val safeName = AttachmentPolicy.sanitizeFilename(filename, "image/png")
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, safeName)
            put(MediaStore.Images.Media.MIME_TYPE, "image/png")
            put(MediaStore.Images.Media.RELATIVE_PATH, "${Environment.DIRECTORY_PICTURES}/Hermes")
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
            ?: error("Nie udało się utworzyć wpisu w Galerii.")
        try {
            resolver.openOutputStream(uri)?.use { out ->
                check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)) { "Błąd kodowania obrazu PNG." }
            } ?: error("Nie można zapisać strumienia obrazu.")
            values.clear()
            values.put(MediaStore.Images.Media.IS_PENDING, 0)
            currentCoroutineContext().ensureActive()
            val updated = ExportGrantGate.commitAuthorized(exportGuard) {
                resolver.update(uri, values, null, null)
            }
            check(updated == 1) { "Nie udało się opublikować obrazu w Galerii." }
            localizedContext(context, AppLanguageRegistry.current).getString(R.string.media_saved_gallery, safeName)
        } catch (t: Throwable) {
            runCatching { resolver.delete(uri, null, null) }
            throw t
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }

    fun saveBytesToDownloads(
        context: Context,
        bytes: ByteArray,
        mime: String,
        filename: String,
        exportGuard: ExportGrantToken? = null,
    ): Result<String> = runCatching {
        val safeName = AttachmentPolicy.sanitizeFilename(filename, mime)
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, safeName)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/Hermes")
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: error("Nie udało się utworzyć pliku w Pobranych.")
        try {
            resolver.openOutputStream(uri)?.use { it.write(bytes) } ?: error("Nie można zapisać pliku.")
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            val updated = if (exportGuard != null) {
                ExportGrantGate.commitAuthorized(exportGuard) {
                    resolver.update(uri, values, null, null)
                }
            } else {
                resolver.update(uri, values, null, null)
            }
            check(updated == 1) { "Nie udało się opublikować pliku w Pobranych." }
            localizedContext(context, AppLanguageRegistry.current).getString(R.string.media_saved_downloads, safeName)
        } catch (t: Throwable) {
            runCatching { resolver.delete(uri, null, null) }
            throw t
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }

    fun shareBytes(
        context: Context,
        bytes: ByteArray,
        mime: String,
        filename: String,
        exportGuard: ExportGrantToken? = null,
    ): Result<Unit> = runCatching {
        val dir = File(File(context.cacheDir, "shared"), java.util.UUID.randomUUID().toString()).apply { mkdirs() }
        val safeName = AttachmentPolicy.sanitizeFilename(filename, mime)
        val target = File(dir, safeName)
        try {
            target.writeBytes(bytes)
            val chooser = shareChooser(context, target, mime)
            val handoff = {
                val launch = { context.startActivity(chooser) }
                if (exportGuard != null) {
                    ExportGrantGate.commitAuthorized(exportGuard, launch)
                } else {
                    launch()
                }
            }
            val mainLooper = android.os.Looper.getMainLooper()
            if (mainLooper == null || android.os.Looper.myLooper() == mainLooper) {
                handoff()
            } else {
                val latch = java.util.concurrent.CountDownLatch(1)
                var mainErr: Throwable? = null
                android.os.Handler(mainLooper).post {
                    try {
                        handoff()
                    } catch (t: Throwable) {
                        mainErr = t
                    } finally {
                        latch.countDown()
                    }
                }
                latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
                mainErr?.let { throw it }
            }
        } catch (t: Throwable) {
            if (t is CancellationException || exportGuard != null) {
                runCatching { dir.deleteRecursively() }
            }
            throw t
        }
    }

    fun saveVideoToGallery(
        context: Context,
        bytes: ByteArray,
        mime: String,
        filename: String,
        exportGuard: ExportGrantToken? = null,
    ): Result<String> = runCatching {
        val safeMime = if (mime.startsWith("video/")) mime else "video/mp4"
        val safeName = AttachmentPolicy.sanitizeFilename(filename, safeMime)
        val values = ContentValues().apply {
            put(MediaStore.Video.Media.DISPLAY_NAME, safeName)
            put(MediaStore.Video.Media.MIME_TYPE, safeMime)
            put(MediaStore.Video.Media.RELATIVE_PATH, "${Environment.DIRECTORY_MOVIES}/Hermes")
            put(MediaStore.Video.Media.IS_PENDING, 1)
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, values)
            ?: error("Nie udało się utworzyć wpisu w Galerii wideo.")
        try {
            resolver.openOutputStream(uri)?.use { it.write(bytes) } ?: error("Nie można zapisać strumienia wideo.")
            values.clear()
            values.put(MediaStore.Video.Media.IS_PENDING, 0)
            val updated = if (exportGuard != null) {
                ExportGrantGate.commitAuthorized(exportGuard) {
                    resolver.update(uri, values, null, null)
                }
            } else {
                resolver.update(uri, values, null, null)
            }
            check(updated == 1) { "Nie udało się opublikować wideo w Galerii." }
            localizedContext(context, AppLanguageRegistry.current).getString(R.string.media_saved_video, safeName)
        } catch (t: Throwable) {
            runCatching { resolver.delete(uri, null, null) }
            throw t
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }

    fun findCachedReplyVideo(context: Context, mediaId: String, mime: String): File? {
        if (!mediaId.matches(Regex("rm_[0-9a-f]{32}"))) return null
        val ext = when (mime.lowercase()) {
            "video/webm" -> "webm"
            "video/quicktime" -> "mov"
            else -> "mp4"
        }
        val target = File(File(context.cacheDir, "reply-video-cache"), "$mediaId.$ext")
        return target.takeIf { it.isFile && it.length() > 0L }
    }

    private val videoCacheLock = Any()
    private val videoClearGen = java.util.concurrent.atomic.AtomicLong(0L)

    fun currentVideoClearGeneration(): Long = videoClearGen.get()

    fun cacheReplyVideo(
        context: Context,
        mediaId: String,
        mime: String,
        bytes: ByteArray,
        expectedGen: Long,
    ): File {
        require(mediaId.matches(Regex("rm_[0-9a-f]{32}"))) { "Invalid mediaId" }
        val gen = expectedGen
        val ext = when (mime.lowercase()) {
            "video/webm" -> "webm"
            "video/quicktime" -> "mov"
            else -> "mp4"
        }
        return synchronized(videoCacheLock) {
            val dir = File(context.cacheDir, "reply-video-cache")
            val target = File(dir, "$mediaId.$ext")
            if (videoClearGen.get() != gen) return@synchronized target
            dir.mkdirs()
            if (target.isFile && target.length() == bytes.size.toLong()) return@synchronized target
            val tmp = File(dir, "$mediaId.$ext.tmp")
            tmp.writeBytes(bytes)
            if (videoClearGen.get() != gen) {
                runCatching { tmp.delete() }
                return@synchronized target
            }
            if (!tmp.renameTo(target)) {
                target.writeBytes(bytes)
                tmp.delete()
            }
            if (videoClearGen.get() != gen) {
                runCatching { target.delete() }
                return@synchronized target
            }
            // Keep cache bounded to most recent 16 videos.
            val existing = dir.listFiles { f -> f.isFile && !f.name.endsWith(".tmp") }?.sortedByDescending { it.lastModified() }.orEmpty()
            existing.drop(16).forEach { runCatching { it.delete() } }
            target
        }
    }

    private val videoClearExecutor = java.util.concurrent.Executors.newSingleThreadExecutor { r ->
        Thread(r, "hermes-video-cache-clean").apply { isDaemon = true }
    }

    fun clearReplyVideoCache(context: Context) {
        val dir = File(context.cacheDir, "reply-video-cache")
        videoClearGen.incrementAndGet()
        val mainLooper = android.os.Looper.getMainLooper()
        if (mainLooper != null && android.os.Looper.myLooper() == mainLooper) {
            videoClearExecutor.execute {
                synchronized(videoCacheLock) {
                    runCatching { dir.deleteRecursively() }
                }
            }
        } else {
            synchronized(videoCacheLock) {
                runCatching { dir.deleteRecursively() }
            }
        }
    }

    fun clearSharedCache(context: Context) {
        runCatching { File(context.cacheDir, "shared").deleteRecursively() }
    }

    private fun shareChooser(context: Context, target: File, mime: String): Intent {
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", target)
        val send = Intent(Intent.ACTION_SEND).apply {
            type = mime
            putExtra(Intent.EXTRA_STREAM, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        return Intent.createChooser(send, null)
    }

    private suspend fun shareBitmap(
        context: Context,
        bitmap: Bitmap,
        filename: String,
        exportGuard: ExportGrantToken,
    ): Result<Unit> = runCatching {
        val dir = File(File(context.cacheDir, "shared"), java.util.UUID.randomUUID().toString())
        val target = File(dir, AttachmentPolicy.sanitizeFilename(filename, "image/png"))
        var handedOff = false
        try {
            check(dir.mkdirs())
            target.outputStream().buffered().use { out ->
                check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)) { "Błąd przygotowania obrazu." }
            }
            val chooser = shareChooser(context, target, "image/png")
            withContext(Dispatchers.Main.immediate) {
                ExportGrantGate.commitAuthorized(exportGuard) {
                    context.startActivity(chooser)
                    handedOff = true
                }
            }
        } finally {
            if (!handedOff) runCatching { dir.deleteRecursively() }
        }
    }.onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }
}
