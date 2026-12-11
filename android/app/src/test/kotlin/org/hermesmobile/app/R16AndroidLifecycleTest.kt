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

    @Test fun aTransientDisconnectSchedulesExactlyThreeReconnectsBeforeStopping() {
        val delays = mutableListOf<Long>()
        while (true) {
            val delay = MobilePush.reconnectDelayMs(-1, delays.size) ?: break
            delays += delay
            assertTrue(delays.size <= MobilePush.MAX_TRANSIENT_RECONNECT_ATTEMPTS)
        }
        assertEquals(listOf(3_000L, 8_000L, 15_000L), delays)
        assertNull(MobilePush.reconnectDelayMs(1013, 0))
        assertEquals(3_000L, MobilePush.reconnectDelayMs(-1, 0))
    }
}
