package org.hermesmobile.app.voice

import kotlin.math.PI
import kotlin.math.sin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LocalVoiceActivityDetectorTest {
    private fun pcmFrame(amplitude: Int, samples: Int = 480): ByteArray {
        val out = ByteArray(samples * 2)
        for (i in 0 until samples) {
            val s = (sin(2.0 * PI * 440.0 * i / 16000.0) * amplitude).toInt().coerceIn(-32768, 32767)
            out[i * 2] = (s and 0xff).toByte()
            out[i * 2 + 1] = ((s shr 8) and 0xff).toByte()
        }
        return out
    }

    @Test fun pureSilenceTimesOutWithoutTriggeringEndOfUtterance() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 320L, maxIdleWaitMs = 12_000L)
        vad.reset(0L)
        val quiet = pcmFrame(amplitude = 10)
        var last = vad.onFrame(quiet, quiet.size, 30L)
        var t = 60L
        while (t <= 12_000L) {
            last = vad.onFrame(quiet, quiet.size, t)
            assertFalse("Silence must never trigger END_OF_UTTERANCE", last.decision == VadDecision.END_OF_UTTERANCE)
            assertFalse(last.speechDetected)
            t += 30L
        }
        assertEquals(VadDecision.NO_SPEECH_TIMEOUT, last.decision)
    }

    @Test fun briefTransientClickDoesNotConfirmSpeech() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 320L)
        vad.reset(0L)
        val click = pcmFrame(amplitude = 12_000)
        val quiet = pcmFrame(amplitude = 10)
        // 120 ms loud click (< 320 ms minSpeechMs)
        for (t in 30L..120L step 30L) {
            val res = vad.onFrame(click, click.size, t)
            assertFalse(res.speechDetected)
        }
        // Followed by 2000 ms silence -> never closes a turn
        for (t in 150L..2_150L step 30L) {
            val res = vad.onFrame(quiet, quiet.size, t)
            assertEquals(VadDecision.WAITING_FOR_SPEECH, res.decision)
        }
    }

    @Test fun speechFollowedBy1500msSilenceClosesTurnAutomatically() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 320L)
        vad.reset(0L)
        val voice = pcmFrame(amplitude = 9_000)
        val quiet = pcmFrame(amplitude = 15)

        // 600 ms of speech
        var t = 30L
        var confirmed = false
        while (t <= 600L) {
            val res = vad.onFrame(voice, voice.size, t)
            if (res.speechDetected) confirmed = true
            assertFalse(res.decision == VadDecision.END_OF_UTTERANCE)
            t += 30L
        }
        assertTrue("Sustained speech must be confirmed", confirmed)

        // Trailing silence -> rising silenceProgress, then END_OF_UTTERANCE at ~1500 ms
        var closedAt = -1L
        var sawMidProgress = false
        while (t <= 2_500L) {
            val res = vad.onFrame(quiet, quiet.size, t)
            if (res.silenceProgress in 0.2f..0.8f) sawMidProgress = true
            if (res.decision == VadDecision.END_OF_UTTERANCE) {
                closedAt = t
                break
            }
            t += 30L
        }
        assertTrue("Expected intermediate silence progress", sawMidProgress)
        assertTrue("Expected END_OF_UTTERANCE around 1.5s after speech ended, got $closedAt", closedAt in 2_100L..2_200L)
    }

    @Test fun adaptsToAmbientNoiseFloorAndStillDetectsVoice() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 320L)
        vad.reset(0L)
        val ambient = pcmFrame(amplitude = 500) // ~ -36 dBFS ambient hum
        val voice = pcmFrame(amplitude = 10_000) // ~ -13 dBFS clear speech

        // 900 ms ambient baseline
        var t = 30L
        while (t <= 900L) {
            val res = vad.onFrame(ambient, ambient.size, t)
            assertEquals(VadDecision.WAITING_FOR_SPEECH, res.decision)
            t += 30L
        }
        // 500 ms speech above ambient
        while (t <= 1_400L) {
            vad.onFrame(voice, voice.size, t)
            t += 30L
        }
        // Return to ambient -> closes utterance after ~1.5 s
        var closed = false
        while (t <= 3_200L) {
            if (vad.onFrame(ambient, ambient.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                closed = true
                break
            }
            t += 30L
        }
        assertTrue("VAD must close turn when returning to ambient noise floor", closed)
    }

    @Test fun softArmsLengthSpeechInQuietRoomIsDetectedAndClosesCleanly() {
        val vad = LocalVoiceActivityDetector()
        vad.reset(0L)
        val quiet = pcmFrame(amplitude = 15) // ~ -69.8 dBFS quiet room
        val softVoice = pcmFrame(amplitude = 350) // ~ -42.4 dBFS soft arm's-length speech

        var t = 30L
        while (t <= 300L) {
            val res = vad.onFrame(quiet, quiet.size, t)
            assertEquals(VadDecision.WAITING_FOR_SPEECH, res.decision)
            assertFalse(res.speechDetected)
            t += 30L
        }
        var confirmed = false
        while (t <= 800L) {
            val res = vad.onFrame(softVoice, softVoice.size, t)
            if (res.speechDetected) confirmed = true
            t += 30L
        }
        assertTrue("Soft arm's-length speech in quiet room must be detected", confirmed)

        var closed = false
        while (t <= 2_600L) {
            if (vad.onFrame(quiet, quiet.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                closed = true
                break
            }
            t += 30L
        }
        assertTrue("VAD must close turn after trailing silence", closed)
    }

    @Test fun twoClicksSeparatedBySilenceDoNotConfirmSpeech() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 320L)
        vad.reset(0L)
        val click = pcmFrame(amplitude = 12_000)
        val quiet = pcmFrame(amplitude = 10)
        // First 60 ms click
        var t = 30L
        while (t <= 60L) {
            assertFalse(vad.onFrame(click, click.size, t).speechDetected)
            t += 30L
        }
        // 300 ms silence gap (> 120 ms reset window)
        while (t <= 360L) {
            assertFalse(vad.onFrame(quiet, quiet.size, t).speechDetected)
            t += 30L
        }
        // Second 60 ms click -> must NOT confirm speech despite 360 ms wall-clock span
        while (t <= 420L) {
            val res = vad.onFrame(click, click.size, t)
            assertFalse("Two isolated clicks must not trigger speechDetected", res.speechDetected)
            assertEquals(VadDecision.WAITING_FOR_SPEECH, res.decision)
            t += 30L
        }
        // Trailing silence must never emit END_OF_UTTERANCE
        while (t <= 2_200L) {
            val res = vad.onFrame(quiet, quiet.size, t)
            assertFalse(res.decision == VadDecision.END_OF_UTTERANCE)
            t += 30L
        }
    }

    @Test fun softSpeechStartingAtFirstFrameClosesAfterQuietTail() {
        val vad = LocalVoiceActivityDetector()
        vad.reset(0L)
        val soft = pcmFrame(350)
        val quiet = pcmFrame(15)
        for (t in 30L..600L step 30L) vad.onFrame(soft, soft.size, t)
        assertTrue((630L..2400L step 30L).any {
            vad.onFrame(quiet, quiet.size, it).decision == VadDecision.END_OF_UTTERANCE
        })
    }

    @Test fun constantAmbientFromFirstFrameStillTimesOut() {
        val vad = LocalVoiceActivityDetector(maxIdleWaitMs = 3_000L)
        vad.reset(0L)
        val hum = pcmFrame(350)
        for (t in 30L..2970L step 30L) {
            assertEquals(VadDecision.WAITING_FOR_SPEECH, vad.onFrame(hum, hum.size, t).decision)
        }
        assertEquals(VadDecision.NO_SPEECH_TIMEOUT, vad.onFrame(hum, hum.size, 3000L).decision)
    }
}
