package org.hermesmobile.app.voice

import kotlin.math.log10
import kotlin.math.sqrt

internal enum class VadDecision {
    WAITING_FOR_SPEECH,
    SPEAKING,
    END_OF_UTTERANCE,
    NO_SPEECH_TIMEOUT,
}

internal data class VadFrameResult(
    val decision: VadDecision,
    val level: Float,
    val db: Double,
    val speechDetected: Boolean,
    val silenceProgress: Float,
)

/**
 * Pure on-device Voice Activity Detector for hands-free Live Voice Chat (PRD §5.1, §10).
 * - Adapts slowly to ambient noise floor while silent.
 * - Requires sustained speech (>= minSpeechMs) to ignore short clicks/taps.
 * - Closes a turn automatically after silenceTimeoutMs (~1.5 s) of trailing silence.
 * - Emits NO_SPEECH_TIMEOUT after maxIdleWaitMs without uploading silence to STT (T-057).
 */
internal class LocalVoiceActivityDetector(
    private val silenceTimeoutMs: Long = 1_500L,
    private val minSpeechMs: Long = 200L,
    private val maxIdleWaitMs: Long = 12_000L,
    private val speechMarginDb: Double = 8.0,
    private val minSpeechDb: Double = -46.0,
    private val maxSpeechThresholdDb: Double = -22.0,
) {
    private var startedAtMs: Long = 0L
    private var noiseFloorDb: Double = -55.0
    private var floorInitialized: Boolean = false
    private var initialVoiceCandidate = false
    private var initialVoiceMs = 0L
    private var speechStartMs: Long = -1L
    private var lastVoiceMs: Long = -1L
    private var lastFrameMs: Long = -1L
    private var voicedDurationMs: Long = 0L
    private var silenceStartMs: Long = -1L
    private var speechConfirmed: Boolean = false

    fun reset(nowMs: Long) {
        startedAtMs = nowMs
        noiseFloorDb = -55.0
        floorInitialized = false
        initialVoiceCandidate = false
        initialVoiceMs = 0L
        speechStartMs = -1L
        lastVoiceMs = -1L
        lastFrameMs = -1L
        voicedDurationMs = 0L
        silenceStartMs = -1L
        speechConfirmed = false
    }

    fun onFrame(pcm: ByteArray, length: Int, nowMs: Long): VadFrameResult {
        val db = computeDbfs(pcm, length)
        if (!floorInitialized) {
            noiseFloorDb = db.coerceIn(-65.0, -33.0)
            floorInitialized = true
            initialVoiceCandidate = db >= minSpeechDb
        }
        val level = ((db + 52.0) / 42.0).toFloat().coerceIn(0f, 1f)
        val threshold = (noiseFloorDb + speechMarginDb).coerceIn(minSpeechDb, maxSpeechThresholdDb)
        val releaseThreshold = threshold - 3.0

        val frameDeltaMs = if (lastFrameMs >= 0L) (nowMs - lastFrameMs).coerceIn(1L, 60L) else 30L
        lastFrameMs = nowMs

        // A sustained first sound is indistinguishable from ambient hum until we hear
        // a quieter floor. Count its duration provisionally without confirming steady noise.
        if (!speechConfirmed && initialVoiceCandidate) {
            when {
                db >= threshold -> initialVoiceCandidate = false
                db >= minSpeechDb -> initialVoiceMs += frameDeltaMs
                else -> {
                    initialVoiceCandidate = false
                    if (initialVoiceMs >= minSpeechMs && noiseFloorDb - db >= speechMarginDb) {
                        noiseFloorDb = db.coerceIn(-65.0, -33.0)
                        speechConfirmed = true
                        silenceStartMs = nowMs
                    }
                }
            }
        }
        if (!speechConfirmed) {
            if (db >= threshold) {
                if (speechStartMs < 0L) {
                    speechStartMs = nowMs
                    voicedDurationMs = frameDeltaMs
                } else {
                    voicedDurationMs += frameDeltaMs
                }
                lastVoiceMs = nowMs
                if (voicedDurationMs >= minSpeechMs) {
                    speechConfirmed = true
                    silenceStartMs = -1L
                    return VadFrameResult(VadDecision.SPEAKING, level, db, speechDetected = true, silenceProgress = 0f)
                }
            } else {
                // Smoothly adapt ambient noise floor when below speech threshold,
                // but freeze upward drift during an active speech-onset candidate.
                if (speechStartMs < 0L) {
                    noiseFloorDb = (noiseFloorDb * 0.92 + db.coerceIn(-65.0, -33.0) * 0.08).coerceIn(-65.0, -33.0)
                }
                if (speechStartMs >= 0L && lastVoiceMs >= 0L && nowMs - lastVoiceMs > 120L) {
                    speechStartMs = -1L
                    voicedDurationMs = 0L
                }
            }
            val decision = if (nowMs - startedAtMs >= maxIdleWaitMs) {
                VadDecision.NO_SPEECH_TIMEOUT
            } else {
                VadDecision.WAITING_FOR_SPEECH
            }
            return VadFrameResult(decision, level, db, speechDetected = false, silenceProgress = 0f)
        }

        // Speech already confirmed — detect trailing silence with hysteresis.
        if (db >= releaseThreshold) {
            lastVoiceMs = nowMs
            silenceStartMs = -1L
            return VadFrameResult(VadDecision.SPEAKING, level, db, speechDetected = true, silenceProgress = 0f)
        }

        if (silenceStartMs < 0L) silenceStartMs = nowMs
        val silenceElapsed = (nowMs - silenceStartMs).coerceAtLeast(0L)
        val progress = (silenceElapsed.toFloat() / silenceTimeoutMs.toFloat()).coerceIn(0f, 1f)
        val decision = if (silenceElapsed >= silenceTimeoutMs) {
            VadDecision.END_OF_UTTERANCE
        } else {
            VadDecision.SPEAKING
        }
        return VadFrameResult(decision, level, db, speechDetected = true, silenceProgress = progress)
    }

    companion object {
        fun computeDbfs(pcm: ByteArray, length: Int): Double {
            val safeLen = minOf(length, pcm.size)
            val samples = safeLen / 2
            if (samples <= 0) return -90.0
            var sumSq = 0.0
            var i = 0
            while (i + 1 < safeLen) {
                val sample = ((pcm[i + 1].toInt() shl 8) or (pcm[i].toInt() and 0xff)).toDouble()
                sumSq += sample * sample
                i += 2
            }
            val rms = sqrt(sumSq / samples) / 32768.0
            return if (rms > 1e-6) 20.0 * log10(rms) else -90.0
        }
    }
}
