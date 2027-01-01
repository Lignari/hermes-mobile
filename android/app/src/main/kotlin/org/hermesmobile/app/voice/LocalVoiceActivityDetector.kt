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
    private val warmupMs: Long = 180L,
    private val calibrationFrames: Int = 3,
) {
    private var startedAtMs: Long = 0L
    private var noiseFloorDb: Double = -55.0
    private var floorInitialized: Boolean = false
    private val warmupSamples = ArrayList<Double>(8)
    private var warmupVoicedMs: Long = 0L
    private var initialVoiceCandidate = false
    private var initialVoiceLevelDb: Double = -55.0
    private var initialVoiceMs = 0L
    private var initialDropMs = 0L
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
        warmupSamples.clear()
        warmupVoicedMs = 0L
        initialVoiceCandidate = false
        initialVoiceLevelDb = -55.0
        initialVoiceMs = 0L
        initialDropMs = 0L
        speechStartMs = -1L
        lastVoiceMs = -1L
        lastFrameMs = -1L
        voicedDurationMs = 0L
        silenceStartMs = -1L
        speechConfirmed = false
    }

    fun onFrame(pcm: ByteArray, length: Int, nowMs: Long): VadFrameResult {
        val db = computeDbfs(pcm, length)
        val frameDeltaMs = if (lastFrameMs >= 0L) (nowMs - lastFrameMs).coerceIn(1L, 60L) else 30L
        lastFrameMs = nowMs
        val level = ((db + 52.0) / 42.0).toFloat().coerceIn(0f, 1f)

        // Discard initial digital-zero AudioRecord startup frames (<= -85 dBFS) during warmup
        // so the noise floor never collapses before real room audio arrives (FR-060).
        if (!floorInitialized && db <= -85.0 && (nowMs - startedAtMs) < warmupMs) {
            return VadFrameResult(VadDecision.WAITING_FOR_SPEECH, 0f, db, speechDetected = false, silenceProgress = 0f)
        }
        var justInitialized = false
        if (!floorInitialized) {
            if (db > -85.0) {
                warmupSamples.add(db)
                if (db >= minSpeechDb) {
                    warmupVoicedMs += frameDeltaMs
                }
            }
            val calibrationTimedOut = (nowMs - startedAtMs) >= warmupMs + 180L
            if (warmupSamples.size < calibrationFrames && !calibrationTimedOut) {
                return VadFrameResult(VadDecision.WAITING_FOR_SPEECH, level, db, speechDetected = false, silenceProgress = 0f)
            }
            floorInitialized = true
            justInitialized = true
            val medianDb = if (warmupSamples.isEmpty()) {
                db
            } else {
                val sorted = warmupSamples.sorted()
                sorted[sorted.size / 2]
            }
            // With a -30 dBFS ceiling the threshold stays 8 dB above the first sound (up to -22 dBFS), so
            // fluctuating -25.5 dBFS noise times out. Immediate speech below that threshold is confirmed by
            // the drop to a quieter room in the initialVoiceCandidate branch, not by its absolute level.
            noiseFloorDb = medianDb.coerceIn(-60.0, MAX_NOISE_FLOOR_DB)
            initialVoiceLevelDb = medianDb
            initialVoiceCandidate = medianDb >= minSpeechDb
            initialVoiceMs = if (initialVoiceCandidate) {
                (warmupVoicedMs - if (db >= minSpeechDb) frameDeltaMs else 0L).coerceAtLeast(0L)
            } else {
                0L
            }
        }
        val threshold = (noiseFloorDb + speechMarginDb).coerceIn(minSpeechDb, maxSpeechThresholdDb)
        val releaseThreshold = threshold - 3.0

        // If calibration finished on immediate loud speech (e.g. -21 dBFS >= -22 dBFS threshold),
        // carry the voiced warmup frames into voicedDurationMs so short opening syllables aren't lost (N2).
        if (justInitialized && db >= threshold && warmupVoicedMs > frameDeltaMs) {
            speechStartMs = startedAtMs
            voicedDurationMs = (warmupVoicedMs - frameDeltaMs).coerceAtLeast(0L)
            lastVoiceMs = nowMs - frameDeltaMs
            initialVoiceCandidate = false
        }

        // A sustained first sound is indistinguishable from ambient hum until we hear
        // a quieter floor (either < minSpeechDb OR >= speechMarginDb quieter than the initial level, N2).
        if (!speechConfirmed && initialVoiceCandidate) {
            when {
                // A sound clearly above the first level proves only that the first level was quieter: it may be
                // ambient noise, so its duration never counts as speech. The normal path below must confirm.
                db >= threshold -> Unit
                db >= minSpeechDb && (initialVoiceLevelDb - db) < (speechMarginDb - 0.25) -> {
                    initialVoiceMs += frameDeltaMs
                    initialDropMs = 0L
                }
                // One quieter frame can be a fluctuation of the noise itself; wait for a second one.
                initialDropMs == 0L -> initialDropMs = frameDeltaMs
                else -> {
                    initialVoiceCandidate = false
                    val dropDb = initialVoiceLevelDb - db
                    if (initialVoiceMs >= minSpeechMs && dropDb >= (speechMarginDb - 0.25)) {
                        noiseFloorDb = db.coerceIn(-60.0, MAX_NOISE_FLOOR_DB)
                        speechConfirmed = true
                        silenceStartMs = nowMs
                    } else if (dropDb >= (speechMarginDb - 0.25)) {
                        // Brief loud startup transient followed by quieter room: snap floor down immediately.
                        noiseFloorDb = db.coerceIn(-60.0, MAX_NOISE_FLOOR_DB)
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
                // Adapt ambient noise floor smoothly while below threshold; ignore digital-zero glitches.
                if (speechStartMs < 0L && db > -85.0) {
                    val clamped = db.coerceIn(-60.0, MAX_NOISE_FLOOR_DB)
                    val alpha = if (clamped > noiseFloorDb) 0.12 else 0.08
                    noiseFloorDb = (noiseFloorDb * (1.0 - alpha) + clamped * alpha).coerceIn(-60.0, MAX_NOISE_FLOOR_DB)
                }
                if (speechStartMs >= 0L) {
                    // Micro-pauses inside speech are tolerated, but each one costs a third of its length,
                    // so a series of short taps never adds up to minSpeechMs.
                    voicedDurationMs -= frameDeltaMs / 3L
                    if (voicedDurationMs <= 0L || nowMs - lastVoiceMs > 180L) {
                        speechStartMs = -1L
                        voicedDurationMs = 0L
                    }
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
        private const val MAX_NOISE_FLOOR_DB = -30.0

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
