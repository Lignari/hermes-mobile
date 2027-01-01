package org.hermesmobile.app

import java.io.IOException
import kotlinx.coroutines.CancellationException
import org.junit.Assert.*
import org.junit.Test

class R16AndroidLifecycleTest {
    @Test fun readAndMetadataErrorsAreDistinctFromOverflow() {
        fun checkFailure(message: String, name: () -> String = { "a.pdf" }, read: () -> ByteArray?) {
            val result = readSharedAttachment("too large", "read failed", { "application/pdf" }, name, read)
            assertEquals(message, result.exceptionOrNull()?.message)
        }
        checkFailure("too large") { readBoundedAttachment(ByteArray(5).inputStream(), 4) }
        assertArrayEquals(ByteArray(4), readBoundedAttachment(ByteArray(4).inputStream(), 4))
        checkFailure("read failed") { readBoundedAttachment(null, 4) }
        checkFailure("read failed") { throw IOException() }
        checkFailure("read failed", { throw SecurityException() }) { fail("read after metadata failure"); null }
        val mimeError = readSharedAttachment("too large", "read failed", { throw SecurityException() }, { "a.pdf" }) { null }
        assertEquals("read failed", mimeError.exceptionOrNull()?.message)
        try {
            readSharedAttachment("large", "error", { "text/plain" }, { "a.txt" }) { throw CancellationException() }
            fail("coroutine cancellation must propagate")
        } catch (_: CancellationException) {
            // Expected.
        }
    }

    @Test fun resilientBackoffRetriesTransientAndHermesRestartWhileStoppingOnAuthFailure() {
        val delays = (0..6).map { MobilePush.reconnectDelayMs(-1, it) }
        assertEquals(listOf(3_000L, 8_000L, 15_000L, 30_000L, 60_000L, 60_000L, 60_000L), delays)
        // Brief Hermes restarts (4408 / 1013) retry with backoff instead of dying permanently (FR-055).
        assertEquals(3_000L, MobilePush.reconnectDelayMs(1013, 0))
        assertEquals(3_000L, MobilePush.reconnectDelayMs(MobilePush.WS_CLOSE_HERMES_STOPPED, 0))
        // Auth revocation / channel denial still terminate immediately.
        assertNull(MobilePush.reconnectDelayMs(4401, 0))
        assertNull(MobilePush.reconnectDelayMs(401, 0))
        assertNull(MobilePush.reconnectDelayMs(4403, 0))
        assertNull(MobilePush.reconnectDelayMs(403, 0))
        assertNull(MobilePush.reconnectDelayMs(4410, 0))
    }

    @Test fun configurationChangeDoesNotLockSessionUnlessScreenOff() {
        // Rotating tablet or attaching keyboard must NOT lock session when screen is on (M8).
        assertFalse(
            shouldLockOnStop(
                isChangingConfigurations = true,
                screenOffOrLocked = false,
                paired = true,
                pickerActive = false,
                liveVoiceBgActive = false,
            ),
        )
        // Real backgrounding still locks paired session when Live Voice FGS / picker not active.
        assertTrue(
            shouldLockOnStop(
                isChangingConfigurations = false,
                screenOffOrLocked = false,
                paired = true,
                pickerActive = false,
                liveVoiceBgActive = false,
            ),
        )
        // Screen off ALWAYS locks, even during a configuration change.
        assertTrue(
            shouldLockOnStop(
                isChangingConfigurations = true,
                screenOffOrLocked = true,
                paired = true,
                pickerActive = true,
                liveVoiceBgActive = true,
            ),
        )
    }

    @Test fun detectImageMimePreservesJpegAndWebpInsteadOfForcingPng() {
        val jpegBytes = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xE0.toByte())
        val pngBytes = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)
        val webpBytes = "RIFF1234WEBP".toByteArray(Charsets.US_ASCII)
        assertEquals("image/jpeg", detectImageMime(jpegBytes))
        assertEquals("hermes_image.jpg", defaultImageFilename("image/jpeg"))
        assertEquals("image/webp", detectImageMime(webpBytes))
        assertEquals("hermes_image.webp", defaultImageFilename("image/webp"))
        assertEquals("image/png", detectImageMime(pngBytes))
    }
}
