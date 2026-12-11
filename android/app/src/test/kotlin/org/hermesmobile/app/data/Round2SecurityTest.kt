package org.hermesmobile.app.data

import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import android.os.Build
import org.hermesmobile.app.ui.SafeBitmapDecoder
import org.hermesmobile.app.ui.SafeClipboard
import org.hermesmobile.app.ui.SafeShareUri
import org.hermesmobile.app.ui.UiPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class Round2SecurityTest {

    @Test
    fun safeBitmapDecoderRejectsOutOfBoundsDimensions() {
        assertTrue(SafeBitmapDecoder.isWithinBounds(1920, 1080))
        assertTrue(SafeBitmapDecoder.isWithinBounds(8000, 8000))
        assertFalse(SafeBitmapDecoder.isWithinBounds(0, 100))
        assertFalse(SafeBitmapDecoder.isWithinBounds(100, -1))
        assertFalse(SafeBitmapDecoder.isWithinBounds(12001, 100))
        assertFalse(SafeBitmapDecoder.isWithinBounds(100, 12001))
        // Exceeds 64 MP even though each side <= 12000
        assertFalse(SafeBitmapDecoder.isWithinBounds(9000, 9000))
    }

    @Test
    fun safeBitmapDecoderRejectsEmptyAndInvalidMaxDim() {
        assertNull(SafeBitmapDecoder.decodeBounded(ByteArray(0)))
        assertNull(SafeBitmapDecoder.decodeBounded(byteArrayOf(1, 2, 3), maxDim = 0))
        assertNull(SafeBitmapDecoder.decodeBounded(byteArrayOf(1, 2, 3), maxDim = -10))
    }

    @Test
    fun screenPrivacyDefaultsToEnabledAndPersists() {
        val ctx = RuntimeEnvironment.getApplication()
        ctx.getSharedPreferences("ui_preferences", Context.MODE_PRIVATE).edit().clear().commit()
        val prefs = UiPreferences(ctx)
        assertTrue(prefs.screenPrivacyEnabled)
        prefs.screenPrivacyEnabled = false
        assertFalse(UiPreferences(ctx).screenPrivacyEnabled)
        prefs.screenPrivacyEnabled = true
        assertTrue(UiPreferences(ctx).screenPrivacyEnabled)
    }

    @Test
    fun safeClipboardMarksCopiedDataAsSensitiveOnApi33Plus() {
        val ctx = RuntimeEnvironment.getApplication()
        SafeClipboard.copySensitive(ctx, "secret_test", "top-secret-snippet")
        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val clip = cm.primaryClip
        assertNotNull(clip)
        assertEquals("top-secret-snippet", clip!!.getItemAt(0).text.toString())
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val extras = clip.description.extras
            assertNotNull(extras)
            assertTrue(extras!!.getBoolean(ClipDescription.EXTRA_IS_SENSITIVE, false))
        }
    }

    @Test
    fun safeShareUriRejectsFileAndOwnProviderUris() {
        val pkg = "org.hermesmobile.app.preview"
        assertTrue(
            SafeShareUri.isAllowedExternalUri(
                Uri.parse("content://com.android.providers.media.documents/document/image%3A42"),
                pkg,
            )
        )
        assertFalse(SafeShareUri.isAllowedExternalUri(null, pkg))
        assertFalse(
            SafeShareUri.isAllowedExternalUri(
                Uri.parse("file:///data/user/0/$pkg/no_backup/mobile.enc"),
                pkg,
            )
        )
        assertFalse(
            SafeShareUri.isAllowedExternalUri(
                Uri.parse("content://$pkg.files/capture/aparat_1234.jpg"),
                pkg,
            )
        )
        assertFalse(
            SafeShareUri.isAllowedExternalUri(
                Uri.parse("content://$pkg/secret"),
                pkg,
            )
        )
    }
}
