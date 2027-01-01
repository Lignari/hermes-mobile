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

    @Test fun startupDigitalZerosThenRoomNoiseNeverFalseTriggers() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 4_000L)
        vad.reset(0L)
        val zeros = ByteArray(960) // -90 dBFS AudioRecord startup frames
        val roomNoise = pcmFrame(amplitude = 300) // ~ -43.8 dBFS ambient room
        var t = 30L
        while (t <= 150L) {
            val res = vad.onFrame(zeros, zeros.size, t)
            assertFalse(res.speechDetected)
            assertEquals(VadDecision.WAITING_FOR_SPEECH, res.decision)
            t += 30L
        }
        var last = vad.onFrame(roomNoise, roomNoise.size, t)
        t += 30L
        while (t <= 4_050L) {
            last = vad.onFrame(roomNoise, roomNoise.size, t)
            assertFalse("Steady room noise after startup zeros must never trigger speech", last.speechDetected)
            assertFalse(last.decision == VadDecision.END_OF_UTTERANCE)
            t += 30L
        }
        assertEquals(VadDecision.NO_SPEECH_TIMEOUT, last.decision)
    }

    @Test fun startupDigitalZerosThenRoomNoiseThenSpeechClosesAfter1500ms() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L)
        vad.reset(0L)
        val zeros = ByteArray(960)
        val roomNoise = pcmFrame(amplitude = 300)
        val speech = pcmFrame(amplitude = 6_000)
        var t = 30L
        while (t <= 150L) {
            vad.onFrame(zeros, zeros.size, t)
            t += 30L
        }
        while (t <= 750L) {
            assertFalse(vad.onFrame(roomNoise, roomNoise.size, t).speechDetected)
            t += 30L
        }
        var confirmed = false
        while (t <= 1_350L) {
            if (vad.onFrame(speech, speech.size, t).speechDetected) confirmed = true
            t += 30L
        }
        assertTrue("Speech above room noise must be detected", confirmed)
        var closed = false
        while (t <= 3_200L) {
            if (vad.onFrame(roomNoise, roomNoise.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                closed = true
                break
            }
            t += 30L
        }
        assertTrue("VAD must close turn after 1.5s of room noise", closed)
    }

    @Test fun loudSteadyOfficeNoiseAdaptsAndDetectsClearSpeech() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L)
        vad.reset(0L)
        val office = pcmFrame(amplitude = 900) // ~ -34 dBFS loud office AC/fan
        val speech = pcmFrame(amplitude = 14_000) // ~ -10 dBFS close speech
        var t = 30L
        while (t <= 1_500L) {
            val res = vad.onFrame(office, office.size, t)
            assertFalse(res.speechDetected)
            t += 30L
        }
        var confirmed = false
        while (t <= 2_100L) {
            if (vad.onFrame(speech, speech.size, t).speechDetected) confirmed = true
            t += 30L
        }
        assertTrue("Clear speech over loud office noise must confirm", confirmed)
        var closed = false
        while (t <= 4_000L) {
            if (vad.onFrame(office, office.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                closed = true
                break
            }
            t += 30L
        }
        assertTrue("Returning to loud office noise must still trigger END_OF_UTTERANCE", closed)
    }

    // --- Independent Review H2 Regression Scenarios ---

    private fun pcmFrameForDbfs(targetDbfs: Double, samples: Int = 480): ByteArray {
        val rmsNorm = Math.pow(10.0, targetDbfs / 20.0)
        val peak = (rmsNorm * Math.sqrt(2.0) * 32768.0).toInt().coerceIn(0, 32767)
        return pcmFrame(amplitude = peak, samples = samples)
    }

    @Test fun startupClickMinus20ThenAmbientMinus44TimesOutAt12s() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
        vad.reset(0L)
        val click = pcmFrameForDbfs(-20.0)
        val ambient = pcmFrameForDbfs(-44.0)
        var t = 30L
        // 60 ms startup pop/click at -20 dBFS
        while (t <= 60L) {
            assertFalse(vad.onFrame(click, click.size, t).speechDetected)
            t += 30L
        }
        // Followed by steady -44 dBFS ambient room noise up to 12 s
        var last = vad.onFrame(ambient, ambient.size, t)
        t += 30L
        while (t <= 12_000L) {
            last = vad.onFrame(ambient, ambient.size, t)
            assertFalse("Startup click + -44 dBFS noise must never confirm speech", last.speechDetected)
            assertFalse(last.decision == VadDecision.END_OF_UTTERANCE)
            t += 30L
        }
        assertEquals(VadDecision.NO_SPEECH_TIMEOUT, last.decision)
    }

    @Test fun startupClickMinus20ThenAmbientThenSpeechClosesCleanly() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
        vad.reset(0L)
        val click = pcmFrameForDbfs(-20.0)
        val ambient = pcmFrameForDbfs(-44.0)
        val speech = pcmFrameForDbfs(-24.0)
        var t = 30L
        while (t <= 60L) {
            vad.onFrame(click, click.size, t)
            t += 30L
        }
        // 1 s of -44 dBFS room noise
        while (t <= 1_080L) {
            assertFalse(vad.onFrame(ambient, ambient.size, t).speechDetected)
            t += 30L
        }
        // 2 s of normal speech
        var confirmed = false
        while (t <= 3_000L) {
            if (vad.onFrame(speech, speech.size, t).speechDetected) confirmed = true
            t += 30L
        }
        assertTrue("Speech after startup click must be confirmed", confirmed)
        // Return to -44 dBFS ambient -> must close in ~1.5 s (around 4.5 s total)
        var closedAt = -1L
        while (t <= 5_000L) {
            if (vad.onFrame(ambient, ambient.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                closedAt = t
                break
            }
            t += 30L
        }
        assertTrue("Turn must close around 4.5 s, got $closedAt", closedAt in 4_400L..4_700L)
    }

    @Test fun steadyLoudNoiseMinus25Point5TimesOutAt12s() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
        vad.reset(0L)
        val loudNoise = pcmFrameForDbfs(-25.5)
        var last = vad.onFrame(loudNoise, loudNoise.size, 30L)
        var t = 60L
        while (t <= 12_000L) {
            last = vad.onFrame(loudNoise, loudNoise.size, t)
            assertFalse("Steady -25.5 dBFS noise must never confirm speech", last.speechDetected)
            assertFalse(last.decision == VadDecision.END_OF_UTTERANCE)
            t += 30L
        }
        assertEquals(VadDecision.NO_SPEECH_TIMEOUT, last.decision)
    }

    @Test fun immediateMultiSecondSpeechThenSilenceClosesAround4s() {
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
        vad.reset(0L)
        val speechLoud = pcmFrameForDbfs(-30.0)
        val speechSoft = pcmFrameForDbfs(-42.0)
        val silence = pcmFrameForDbfs(-58.0)
        var t = 30L
        // 2.5 s of immediate speech varying between -30 and -42 dBFS
        while (t <= 2_520L) {
            val frame = if ((t / 150L) % 2L == 0L) speechLoud else speechSoft
            vad.onFrame(frame, frame.size, t)
            t += 30L
        }
        // Followed by quiet tail -> must close around 4.0 s (NOT lose utterance until 12 s timeout!)
        var closedAt = -1L
        while (t <= 4_500L) {
            val res = vad.onFrame(silence, silence.size, t)
            if (res.decision == VadDecision.END_OF_UTTERANCE) {
                closedAt = t
                break
            }
            t += 30L
        }
        assertTrue("Immediate 2.5 s speech must close around 4.0 s, got $closedAt", closedAt in 3_950L..4_200L)
    }

    // --- Re-audit N2 Regression Scenarios ---

    @Test fun immediateSpeechMinus30AndMinus36ReturningToMinus44RoomNoiseClosesCleanly() {
        for (speechDb in listOf(-30.0, -36.0)) {
            val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
            vad.reset(0L)
            val speech = pcmFrameForDbfs(speechDb)
            val room = pcmFrameForDbfs(-44.0)
            var t = 30L
            while (t <= 2_520L) {
                vad.onFrame(speech, speech.size, t)
                t += 30L
            }
            var closedAt = -1L
            while (t <= 4_500L) {
                if (vad.onFrame(room, room.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                    closedAt = t
                    break
                }
                t += 30L
            }
            assertTrue("Immediate $speechDb dBFS speech returning to -44 dBFS must close around 4.0 s, got $closedAt", closedAt in 3_950L..4_200L)
        }
    }

    @Test fun immediateSpeechMinus24AndMinus28WithShortPausesOverRoomNoiseClosesCleanly() {
        val cases = listOf(
            Pair(-24.0, -55.0),
            Pair(-24.0, -44.0),
            Pair(-28.0, -55.0),
            Pair(-28.0, -44.0),
        )
        for ((speechDb, roomDb) in cases) {
            val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
            vad.reset(0L)
            val speech = pcmFrameForDbfs(speechDb)
            val room = pcmFrameForDbfs(roomDb)
            var t = 30L
            // Synthetic speech with brief inter-word pauses starting on frame 0:
            // 180 ms word + 150 ms pause + 300 ms word + 150 ms pause + 360 ms word = 1140 ms
            val pattern = listOf(180L to true, 150L to false, 300L to true, 150L to false, 360L to true)
            for ((dur, isVoiced) in pattern) {
                val end = t + dur
                val frame = if (isVoiced) speech else room
                while (t < end) {
                    vad.onFrame(frame, frame.size, t)
                    t += 30L
                }
            }
            var closedAt = -1L
            val tailEnd = t + 2_000L
            while (t <= tailEnd) {
                if (vad.onFrame(room, room.size, t).decision == VadDecision.END_OF_UTTERANCE) {
                    closedAt = t
                    break
                }
                t += 30L
            }
            assertTrue(
                "Immediate $speechDb dBFS speech with pauses over $roomDb dBFS room must close cleanly, got $closedAt",
                closedAt in 2_400L..3_000L,
            )
        }
    }

    // --- Re-audit e17f20c MEDIUM-1: ambient noise must never pre-pay speech time ---

    /** Runs [levelAt] with per-frame level jitter and returns the first terminal decision (speech seen or timeout). */
    private fun confirmsSpeech(seed: Int, sigmaDb: Double, levelAt: (Long) -> Double): Boolean {
        val rnd = java.util.Random(seed.toLong())
        val vad = LocalVoiceActivityDetector(silenceTimeoutMs = 1_500L, minSpeechMs = 200L, maxIdleWaitMs = 12_000L)
        vad.reset(0L)
        var t = 30L
        while (t <= 12_000L) {
            val frame = pcmFrameForDbfs(levelAt(t) + rnd.nextGaussian() * sigmaDb)
            if (vad.onFrame(frame, frame.size, t).speechDetected) return true
            t += 30L
        }
        return false
    }

    @Test fun singleTapInAmbientNoiseNeverConfirmsSpeech() {
        for (ambient in listOf(-36.0, -40.0, -44.0, -50.0)) {
            for (seed in 1..25) {
                val tapAt = 600L + seed * 330L
                assertFalse(
                    "One 30 ms tap over $ambient dBFS noise (seed $seed) must not confirm speech",
                    confirmsSpeech(seed, sigmaDb = 0.7) { t -> if (t in tapAt until tapAt + 30L) ambient + 18.0 else ambient },
                )
            }
        }
    }

    @Test fun fluctuatingLoudNoiseNeverConfirmsSpeech() {
        for (noise in listOf(-25.5, -28.0, -32.0, -40.0)) {
            for (seed in 1..25) {
                assertFalse(
                    "Noise $noise dBFS with 1 dB jitter (seed $seed) must not confirm speech",
                    confirmsSpeech(seed, sigmaDb = 1.0) { noise },
                )
            }
        }
    }

    @Test fun repeatedTapsNeverConfirmSpeech() {
        for (periodMs in listOf(150L, 180L, 210L, 240L)) {
            assertFalse(
                "30 ms taps every $periodMs ms must not confirm speech",
                confirmsSpeech(seed = 1, sigmaDb = 0.5) { t -> if (t > 900L && t % periodMs == 0L) -20.0 else -55.0 },
            )
        }
    }

    @Test fun speechAfterTapInAmbientNoiseIsStillDetected() {
        for (ambient in listOf(-40.0, -44.0)) {
            for (seed in 1..25) {
                assertTrue(
                    "Speech after a tap over $ambient dBFS noise (seed $seed) must be detected",
                    confirmsSpeech(seed, sigmaDb = 0.7) { t ->
                        when {
                            t in 900L until 930L -> -20.0
                            t in 2_000L until 3_500L -> -24.0
                            else -> ambient
                        }
                    },
                )
            }
        }
    }
}
