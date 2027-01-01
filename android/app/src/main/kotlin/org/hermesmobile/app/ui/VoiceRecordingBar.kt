package org.hermesmobile.app.ui

import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.PI
import kotlin.math.sin
import org.hermesmobile.app.R

internal enum class LiveVoicePhase {
    IDLE,
    LISTENING,
    TRANSCRIBING,
    THINKING,
    SPEAKING,
    PAUSED,
}

internal fun formatRecordingTime(elapsedMs: Long): String {
    val totalSec = (elapsedMs / 1000L).coerceAtLeast(0L)
    val min = totalSec / 60L
    val sec = totalSec % 60L
    return "%d:%02d".format(min, sec)
}

/** Crisp sine/waveform glyph matching the circular Live Voice Chat button. */
@Composable
internal fun LiveVoiceWaveIcon(modifier: Modifier = Modifier, tint: Color = LocalContentColor.current) {
    Canvas(modifier) {
        val w = size.width
        val h = size.height
        val cy = h * 0.5f
        val path = Path().apply {
            moveTo(w * 0.14f, cy)
            lineTo(w * 0.24f, cy)
            cubicTo(
                w * 0.30f, cy,
                w * 0.30f, h * 0.80f,
                w * 0.38f, h * 0.80f,
            )
            cubicTo(
                w * 0.46f, h * 0.80f,
                w * 0.54f, h * 0.20f,
                w * 0.62f, h * 0.20f,
            )
            cubicTo(
                w * 0.70f, h * 0.20f,
                w * 0.70f, cy,
                w * 0.76f, cy,
            )
            lineTo(w * 0.86f, cy)
        }
        drawPath(
            path = path,
            color = tint,
            style = Stroke(width = (w * 0.11f).coerceAtLeast(2f), cap = StrokeCap.Round, join = StrokeJoin.Round),
        )
    }
}

/**
 * 60 FPS silky-smooth Codex-grade scrolling amplitude waveform:
 * - Fast fluid rise when speaking, velvety exponential decay when silent
 * - 60 thin rounded capsule bars with smooth Gaussian/sine edge fade
 * - Sub-frame interpolation driven by withFrameNanos (zero choppy stepping)
 */
@Composable
internal fun VoiceWaveformCanvas(
    liveLevel: Float,
    modifier: Modifier = Modifier,
    barColor: Color = MaterialTheme.colorScheme.onSurfaceVariant,
    activeColor: Color = MaterialTheme.colorScheme.onSurface,
    barCount: Int = 56,
    liveLevelProvider: (() -> Float)? = null,
) {
    val currentLevel by rememberUpdatedState(liveLevel.coerceIn(0f, 1f))
    val currentProvider by rememberUpdatedState(liveLevelProvider)
    val history = remember(barCount) { FloatArray(barCount) { 0f } }
    var frameTick by remember { mutableLongStateOf(0L) }

    LaunchedEffect(barCount) {
        var envelope = 0f
        var lastShiftNanos = 0L
        var phase = 0f
        while (true) {
            withFrameNanos { frameNanos ->
                val target = (currentProvider?.invoke() ?: currentLevel).coerceIn(0f, 1f)
                // Responsive attack (0.36) when voice starts, silky release (0.13) when quiet
                val alpha = if (target > envelope) 0.36f else 0.13f
                envelope += (target - envelope) * alpha
                phase += 0.14f

                if (lastShiftNanos == 0L) lastShiftNanos = frameNanos
                // Scroll smoothly ~28 times/second while interpolating every 60fps frame
                if (frameNanos - lastShiftNanos >= 36_000_000L) {
                    lastShiftNanos = frameNanos
                    System.arraycopy(history, 1, history, 0, history.size - 1)
                    // Organic micro-variation only while speaking so quiet stays calm baseline
                    val ripple = if (envelope > 0.06f) (sin(phase) * 0.08f * envelope) else 0f
                    history[history.lastIndex] = (envelope + ripple).coerceIn(0f, 1f)
                } else {
                    // Live-smooth the newest 3 bars between shifts so leading edge glides at 60 FPS
                    val lastIdx = history.lastIndex
                    history[lastIdx] += (envelope - history[lastIdx]) * 0.45f
                    if (lastIdx >= 1) {
                        history[lastIdx - 1] += ((history[lastIdx] * 0.92f) - history[lastIdx - 1]) * 0.12f
                    }
                }
                frameTick = frameNanos
            }
        }
    }

    Canvas(modifier) {
        // Read frameTick to trigger 60 FPS redraws
        val _tick = frameTick
        if (_tick == -1L) return@Canvas
        val count = history.size
        val slotWidth = size.width / count
        val barWidth = (slotWidth * 0.46f).coerceIn(1.8f, 3.2f)
        val maxHeight = size.height * 0.88f
        val minHeight = 3.2f
        val centerY = size.height / 2f

        for (i in 0 until count) {
            // Smooth spatial smoothing with immediate neighbors (3-tap kernel) for liquid contour
            val prev = if (i > 0) history[i - 1] else history[i]
            val curr = history[i]
            val next = if (i < count - 1) history[i + 1] else history[i]
            val smoothVal = (prev * 0.20f + curr * 0.60f + next * 0.20f).coerceIn(0f, 1f)

            // Soft cosine edge-taper on left & right boundaries (first/last 7 bars)
            val edgeNorm = when {
                i < 7 -> sin((i + 1) / 8.0 * (PI / 2.0)).toFloat()
                i > count - 8 -> sin((count - i) / 8.0 * (PI / 2.0)).toFloat()
                else -> 1f
            }

            // Slight non-linear curve makes normal speaking voice look lush and expressive
            val shaped = kotlin.math.sqrt(smoothVal.toDouble()).toFloat() * edgeNorm
            val barH = (minHeight + shaped * (maxHeight - minHeight)).coerceAtMost(maxHeight)
            val x = i * slotWidth + (slotWidth - barWidth) / 2f
            val y = centerY - barH / 2f

            val baseAlpha = (0.24f + shaped * 0.72f).coerceIn(0.14f, 0.96f) * (0.45f + 0.55f * edgeNorm)
            val color = if (smoothVal > 0.14f) {
                activeColor.copy(alpha = baseAlpha)
            } else {
                barColor.copy(alpha = baseAlpha * 0.85f)
            }

            drawRoundRect(
                color = color,
                topLeft = Offset(x, y),
                size = Size(barWidth, barH),
                cornerRadius = CornerRadius(barWidth / 2f, barWidth / 2f),
            )
        }
    }
}

/**
 * Modern Codex-grade live voice recording pill:
 * Left: Cancel (×) + pulsing red dot + tabular mm:ss timer
 * Center: 60 FPS silky-smooth scrolling amplitude waveform
 * Right: Stop-to-draft (■) + Stop-and-send (↑)
 */
@Composable
internal fun CodexRecordingBar(
    elapsedMs: Long,
    liveLevel: Float,
    onCancel: () -> Unit,
    onStopToDraft: () -> Unit,
    onStopAndSend: () -> Unit,
    modifier: Modifier = Modifier,
    isPaused: Boolean = false,
    pauseReason: String? = null,
    onResume: (() -> Unit)? = null,
    elapsedMsProvider: (() -> Long)? = null,
    liveLevelProvider: (() -> Float)? = null,
) {
    val pulse by rememberInfiniteTransition(label = "recPulse").animateFloat(
        initialValue = 0.30f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(700), RepeatMode.Reverse),
        label = "recAlpha",
    )
    val colors = MaterialTheme.colorScheme
    val cancelDesc = tr(R.string.recording_cancel_desc)
    val resumeDesc = tr(R.string.recording_resume_desc)
    val stopDraftDesc = tr(R.string.recording_stop_draft_desc)
    val stopSendDesc = tr(R.string.recording_stop_send_desc)
    Surface(
        modifier = modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp).testTag("CodexRecordingBar"),
        shape = RoundedCornerShape(30.dp),
        color = colors.surfaceVariant,
        border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.75f)),
        tonalElevation = 2.dp,
    ) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 58.dp).padding(horizontal = 7.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // Cancel (×)
            OutlinedIconButton(
                onClick = onCancel,
                modifier = Modifier.size(40.dp).testTag("RecordingCancel").semantics {
                    contentDescription = cancelDesc
                },
                shape = CircleShape,
                border = BorderStroke(1.dp, colors.outline.copy(alpha = 0.55f)),
            ) {
                Text("×", fontSize = 20.sp, color = colors.onSurface)
            }
            // Pulsing red dot (or static muted dot when paused) + tabular mm:ss timer
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                Box(
                    Modifier
                        .size(8.dp)
                        .background(
                            if (isPaused) colors.outline else Color(0xFFEF5350).copy(alpha = pulse),
                            CircleShape,
                        ),
                )
                Text(
                    formatRecordingTime(elapsedMsProvider?.invoke() ?: elapsedMs),
                    style = MaterialTheme.typography.labelMedium.copy(fontFamily = FontFamily.Monospace),
                    color = colors.onSurface,
                )
            }
            if (isPaused) {
                Column(
                    modifier = Modifier.weight(1f).testTag("RecordingPausedLabel"),
                    verticalArrangement = Arrangement.spacedBy(1.dp),
                ) {
                    Text(
                        tr(R.string.recording_paused),
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.onSurface,
                        maxLines = 1,
                    )
                    if (!pauseReason.isNullOrBlank()) {
                        Text(
                            pauseReason,
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                            maxLines = 1,
                        )
                    }
                }
                if (onResume != null) {
                    OutlinedIconButton(
                        onClick = onResume,
                        modifier = Modifier.size(40.dp).testTag("RecordingResume").semantics {
                            contentDescription = resumeDesc
                        },
                        shape = CircleShape,
                        border = BorderStroke(1.dp, colors.primary.copy(alpha = 0.7f)),
                    ) {
                        Text("▶", fontSize = 14.sp, color = colors.primary)
                    }
                }
            } else {
                // 60 FPS smooth Codex waveform
                VoiceWaveformCanvas(
                    liveLevel = liveLevel,
                    liveLevelProvider = liveLevelProvider,
                    modifier = Modifier.weight(1f).height(36.dp),
                )
            }
            // Stop -> transcribe to editable draft (■)
            OutlinedIconButton(
                onClick = onStopToDraft,
                modifier = Modifier.size(40.dp).testTag("RecordingStopDraft").semantics {
                    contentDescription = stopDraftDesc
                },
                shape = CircleShape,
                border = BorderStroke(1.dp, colors.outline.copy(alpha = 0.55f)),
            ) {
                Box(Modifier.size(11.dp).background(colors.onSurface, RoundedCornerShape(2.5.dp)))
            }
            // Stop & Send (↑)
            FilledIconButton(
                onClick = onStopAndSend,
                modifier = Modifier.size(40.dp).testTag("RecordingStopSend").semantics {
                    contentDescription = stopSendDesc
                },
                shape = CircleShape,
                colors = IconButtonDefaults.filledIconButtonColors(
                    containerColor = colors.onSurface,
                    contentColor = colors.surface,
                ),
            ) {
                Text("↑", fontSize = 18.sp)
            }
        }
    }
}

/** Hands-free Live Voice Chat bar (local VAD -> PC STT -> Hermes -> PC TTS auto-play loop + optional FGS). */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
internal fun LiveVoiceChatBar(
    phase: LiveVoicePhase,
    elapsedMs: Long,
    liveLevel: Float,
    providerLabel: String,
    error: String?,
    onPrimaryAction: () -> Unit,
    onClose: () -> Unit,
    modifier: Modifier = Modifier,
    isCloudProvider: Boolean = false,
    localVadEnabled: Boolean = true,
    vadSpeechDetected: Boolean = false,
    vadSilenceProgress: Float = 0f,
    backgroundFgsEnabled: Boolean = false,
    pauseReason: String? = null,
    onToggleBackgroundFgs: () -> Unit = {},
    onTogglePause: () -> Unit = {},
    providerKnown: Boolean = true,
    awaitingManualConfirm: Boolean = false,
    onConfirmPendingManual: () -> Unit = {},
    onDiscardPendingManual: () -> Unit = {},
    onToggleLocalVad: () -> Unit = {},
    overlayEnabled: Boolean = false,
    onRequestOverlayPermission: (() -> Unit)? = null,
    elapsedMsProvider: (() -> Long)? = null,
    liveLevelProvider: (() -> Float)? = null,
) {
    val colors = MaterialTheme.colorScheme
    val providerTag = when {
        !providerKnown -> providerLabel
        isCloudProvider -> tr(R.string.live_provider_cloud, providerLabel)
        else -> tr(R.string.live_provider_local, providerLabel)
    }
    val phaseLabel = when (phase) {
        LiveVoicePhase.LISTENING -> tr(R.string.live_listening, formatRecordingTime(elapsedMsProvider?.invoke() ?: elapsedMs))
        LiveVoicePhase.TRANSCRIBING -> tr(R.string.live_transcribing, providerTag)
        LiveVoicePhase.THINKING -> tr(R.string.live_thinking)
        LiveVoicePhase.SPEAKING -> tr(R.string.live_speaking, providerTag)
        LiveVoicePhase.PAUSED -> tr(R.string.live_paused)
        LiveVoicePhase.IDLE -> tr(R.string.live_ready)
    }
    val actionLabel = when (phase) {
        LiveVoicePhase.LISTENING -> tr(R.string.live_send_now)
        LiveVoicePhase.SPEAKING -> tr(R.string.live_interrupt)
        LiveVoicePhase.PAUSED -> tr(R.string.live_resume)
        LiveVoicePhase.IDLE -> tr(R.string.live_speak)
        else -> null
    }
    val vadLabel = tr(R.string.live_vad_label)
    Surface(
        modifier = modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp).testTag("LiveVoiceChatBar"),
        shape = RoundedCornerShape(24.dp),
        color = colors.surfaceVariant,
        border = BorderStroke(1.dp, if (phase == LiveVoicePhase.PAUSED) colors.outline else colors.primary.copy(alpha = 0.55f)),
        tonalElevation = 3.dp,
    ) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.weight(1f)) {
                    Surface(Modifier.size(28.dp), shape = CircleShape, color = colors.onSurface) {
                        Box(contentAlignment = Alignment.Center) {
                            LiveVoiceWaveIcon(Modifier.size(18.dp), tint = colors.surface)
                        }
                    }
                    Column {
                        Text(phaseLabel, style = MaterialTheme.typography.labelMedium, color = colors.onSurface)
                        Text(
                            buildString {
                                append(providerTag)
                                if (localVadEnabled) append(" • $vadLabel")
                            },
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                    }
                }
                TextButton(onClick = onClose) { Text(tr(R.string.live_end)) }
            }
            if (phase == LiveVoicePhase.LISTENING) {
                VoiceWaveformCanvas(
                    liveLevel = liveLevel,
                    liveLevelProvider = liveLevelProvider,
                    modifier = Modifier.fillMaxWidth().height(36.dp),
                )
                if (localVadEnabled) {
                    if (vadSilenceProgress > 0f) {
                        LinearProgressIndicator(
                            progress = { vadSilenceProgress.coerceIn(0f, 1f) },
                            modifier = Modifier.fillMaxWidth().testTag("LiveVoiceVadProgress"),
                        )
                    } else {
                        Text(
                            if (vadSpeechDetected) tr(R.string.live_vad_detected) else tr(R.string.live_vad_idle),
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                    }
                }
            } else if (phase == LiveVoicePhase.TRANSCRIBING || phase == LiveVoicePhase.THINKING) {
                LinearProgressIndicator(Modifier.fillMaxWidth())
            }
            (pauseReason ?: error)?.let { msg ->
                Text(
                    msg,
                    modifier = Modifier.testTag("LiveVoicePauseReason"),
                    style = MaterialTheme.typography.bodySmall,
                    color = if (error != null) colors.error else colors.onSurfaceVariant,
                )
            }
            androidx.compose.foundation.layout.FlowRow(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                FilterChip(
                    selected = backgroundFgsEnabled,
                    onClick = onToggleBackgroundFgs,
                    modifier = Modifier.testTag("LiveVoiceFgsToggle"),
                    label = { Text(if (backgroundFgsEnabled) tr(R.string.live_fgs_on) else tr(R.string.live_fgs), fontSize = 11.sp) },
                )
                FilterChip(
                    selected = localVadEnabled,
                    onClick = onToggleLocalVad,
                    modifier = Modifier.testTag("LiveVoiceVadToggle"),
                    label = { Text(if (localVadEnabled) tr(R.string.live_vad_auto) else tr(R.string.live_vad_manual), fontSize = 11.sp) },
                )
                if (onRequestOverlayPermission != null) {
                    FilterChip(
                        selected = overlayEnabled,
                        onClick = onRequestOverlayPermission,
                        modifier = Modifier.testTag("LiveVoiceOverlayChip"),
                        label = { Text(if (overlayEnabled) tr(R.string.live_overlay_chip_on) else tr(R.string.live_overlay_chip), fontSize = 11.sp) },
                    )
                }
            }
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.End,
            ) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (phase == LiveVoicePhase.PAUSED && awaitingManualConfirm) {
                        OutlinedButton(
                            onClick = onDiscardPendingManual,
                            modifier = Modifier.testTag("LiveVoiceDiscardPending"),
                        ) {
                            Text(tr(R.string.action_delete))
                        }
                        Button(
                            onClick = onConfirmPendingManual,
                            modifier = Modifier.testTag("LiveVoiceConfirmSend"),
                        ) {
                            Text(tr(R.string.live_send_now))
                        }
                    } else {
                        if (phase != LiveVoicePhase.PAUSED && phase != LiveVoicePhase.IDLE) {
                            OutlinedButton(
                                onClick = onTogglePause,
                                modifier = Modifier.testTag("LiveVoicePauseResume"),
                            ) {
                                Text(tr(R.string.live_pause))
                            }
                        }
                        if (actionLabel != null) {
                            Button(
                                onClick = if (phase == LiveVoicePhase.PAUSED) onTogglePause else onPrimaryAction,
                                modifier = if (phase == LiveVoicePhase.PAUSED) Modifier.testTag("LiveVoicePauseResume") else Modifier,
                            ) {
                                Text(actionLabel)
                            }
                        }
                    }
                }
            }
        }
    }
}
