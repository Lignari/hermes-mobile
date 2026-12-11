package org.hermesmobile.app.ui

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.os.PersistableBundle

/**
 * Decompression-bomb-safe bitmap decoder: rejects images exceeding safe pixel
 * bounds before allocating pixel memory and always downsamples to `maxDim`.
 */
internal object SafeBitmapDecoder {
    const val MAX_IMAGE_DIM = 12_000
    const val MAX_IMAGE_PIXELS = 64_000_000L

    fun isWithinBounds(width: Int, height: Int): Boolean {
        if (width !in 1..MAX_IMAGE_DIM || height !in 1..MAX_IMAGE_DIM) return false
        return width.toLong() * height.toLong() <= MAX_IMAGE_PIXELS
    }

    fun decodeBounded(raw: ByteArray, maxDim: Int = 2048): Bitmap? {
        if (raw.isEmpty() || maxDim <= 0) return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        runCatching { BitmapFactory.decodeByteArray(raw, 0, raw.size, bounds) }
        val w = bounds.outWidth
        val h = bounds.outHeight
        if (!isWithinBounds(w, h)) return null
        var sample = 1
        while ((w / sample) > maxDim || (h / sample) > maxDim) sample *= 2
        val opts = BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        return runCatching { BitmapFactory.decodeByteArray(raw, 0, raw.size, opts) }.getOrNull()
    }
}

/**
 * Privacy-safe clipboard helper: marks copied content with EXTRA_IS_SENSITIVE
 * on Android 13+ (API 33+) so chat messages and code do not leak into cleartext
 * clipboard preview bubbles or keyboard history.
 */
internal object SafeClipboard {
    fun copySensitive(context: Context, label: String, text: String) {
        val manager = context.getSystemService(ClipboardManager::class.java) ?: return
        val clip = ClipData.newPlainText(label, text)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            clip.description.extras = PersistableBundle().apply {
                putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true)
            }
        }
        manager.setPrimaryClip(clip)
    }
}

/**
 * Validates incoming ACTION_SEND Share-In URIs: allows only external `content://`
 * providers and blocks `file://` as well as this app's own FileProvider authority
 * so third-party apps cannot bounce Hermes Mobile's internal files back into chat.
 */
internal object SafeShareUri {
    fun isAllowedExternalUri(uri: Uri?, packageName: String): Boolean {
        if (uri == null) return false
        if (!uri.scheme.equals("content", ignoreCase = true)) return false
        if (uri.userInfo != null || uri.port != -1) return false
        val authority = uri.authority?.trim().orEmpty()
        if (authority.isEmpty() || authority.contains('@')) return false
        val hostPart = authority.substringAfterLast('@')
        if (hostPart.equals(packageName, ignoreCase = true)) return false
        if (hostPart.equals("$packageName.files", ignoreCase = true)) return false
        if (hostPart.startsWith("$packageName.", ignoreCase = true)) return false
        return true
    }
}
