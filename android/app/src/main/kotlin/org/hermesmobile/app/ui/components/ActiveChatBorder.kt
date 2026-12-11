package org.hermesmobile.app.ui.components

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.pow
import org.hermesmobile.app.ui.ActiveAccentPalette
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.ActiveChatAnimation

private const val SEAMLESS_SEGMENTS = 72

/** Preset overload kept for existing call sites. */
@Composable
internal fun ActiveChatGlowBorder(
    active: Boolean,
    selected: Boolean,
    accent: ActiveChatAccent,
    animation: ActiveChatAnimation,
    light: Boolean,
    reducedMotion: Boolean,
    modifier: Modifier = Modifier,
    cornerRadius: Dp = 12.dp,
) = ActiveChatGlowBorder(
    active = active,
    selected = selected,
    palette = accent.palette(light),
    animation = animation,
    reducedMotion = reducedMotion,
    modifier = modifier,
    cornerRadius = cornerRadius,
)

/**
 * Seamless Cyberpunk Tube Glow border for active working conversations (FR-050, UI_DESIGN_SYSTEM §3.2):
 * 72 micro-segments sampled from a [PathMeasure] with a continuous power curve and colour lerp
 * (bloom -> core -> tip), a soft bloom pass and a luminous round tip. No stepped layers.
 */
@Composable
internal fun ActiveChatGlowBorder(
    active: Boolean,
    selected: Boolean,
    palette: ActiveAccentPalette,
    animation: ActiveChatAnimation,
    reducedMotion: Boolean,
    modifier: Modifier = Modifier,
    cornerRadius: Dp = 12.dp,
) {
    if (!active && !selected) return
    val phase = if (active && !reducedMotion) {
        val transition = rememberInfiniteTransition(label = "active-chat-glow")
        val duration = when (animation) {
            ActiveChatAnimation.COMET -> 2400
            ActiveChatAnimation.DUAL_ORBIT -> 2600
            ActiveChatAnimation.BREATHING -> 3000
            ActiveChatAnimation.EDGE_SWEEP -> 2600
        }
        transition.animateFloat(
            initialValue = 0f,
            targetValue = 1f,
            animationSpec = infiniteRepeatable(tween(duration, easing = LinearEasing)),
            label = "glow-phase",
        ).value
    } else 1f
    val measure = remember { PathMeasure() }
    val segment = remember { Path() }

    Canvas(modifier) {
        val inset = 1.dp.toPx()
        val cr = CornerRadius(cornerRadius.toPx())
        val path = Path().apply {
            addRoundRect(RoundRect(Rect(inset, inset, size.width - inset, size.height - inset), cr))
        }
        if (!active) {
            drawPath(path, Color(0x66898989), style = Stroke(1.2.dp.toPx()))
            return@Canvas
        }
        if (palette.edge != Color.Transparent) {
            drawPath(path, palette.edge.copy(alpha = 0.7f), style = Stroke(2.2.dp.toPx()))
        }
        drawPath(path, palette.base.copy(alpha = palette.baseAlpha), style = Stroke(1.2.dp.toPx()))
        if (reducedMotion) {
            drawPath(path, palette.core, style = Stroke(1.8.dp.toPx()))
            return@Canvas
        }
        when (animation) {
            ActiveChatAnimation.COMET -> {
                measure.setPath(path, false)
                drawSeamlessArc(measure, segment, phase, 0.30f, palette, 2.0.dp.toPx())
            }
            ActiveChatAnimation.DUAL_ORBIT -> {
                measure.setPath(path, false)
                drawSeamlessArc(measure, segment, phase, 0.20f, palette, 2.0.dp.toPx())
                drawSeamlessArc(measure, segment, (phase + 0.5f) % 1f, 0.20f, palette, 2.0.dp.toPx())
            }
            ActiveChatAnimation.BREATHING -> {
                val wave = 0.5f - 0.5f * cos(2.0 * PI * phase).toFloat()
                val intensity = 0.35f + 0.65f * wave
                drawPath(path, palette.bloom.copy(alpha = 0.34f * intensity), style = Stroke((2.6f + 2.4f * intensity).dp.toPx(), join = StrokeJoin.Round))
                drawPath(path, palette.core.copy(alpha = 0.5f + 0.5f * intensity), style = Stroke(1.8.dp.toPx(), join = StrokeJoin.Round))
            }
            ActiveChatAnimation.EDGE_SWEEP -> {
                val t = (phase / 0.8f).coerceIn(0f, 1f)
                val smooth = t * t * (3f - 2f * t)
                val x = -size.width * 0.4f + smooth * (size.width * 1.8f)
                val brush = Brush.linearGradient(
                    colors = listOf(
                        Color.Transparent, palette.bloom.copy(alpha = 0.45f), palette.core,
                        palette.tip, palette.core, palette.bloom.copy(alpha = 0.45f), Color.Transparent,
                    ),
                    start = Offset(x - size.width * 0.35f, 0f),
                    end = Offset(x + size.width * 0.35f, size.height * 0.25f),
                )
                drawPath(path, brush = brush, style = Stroke(3.6.dp.toPx(), join = StrokeJoin.Round))
                drawPath(path, brush = brush, style = Stroke(1.8.dp.toPx(), join = StrokeJoin.Round))
            }
        }
    }
}

private fun mix(a: Color, b: Color, t: Float) = Color(
    a.red + (b.red - a.red) * t,
    a.green + (b.green - a.green) * t,
    a.blue + (b.blue - a.blue) * t,
    a.alpha + (b.alpha - a.alpha) * t,
)

private fun DrawScope.drawPieces(measure: PathMeasure, segment: Path, from: Float, to: Float, color: Color, width: Float) {
    val length = measure.length
    fun piece(a: Float, b: Float) {
        segment.rewind()
        measure.getSegment(a, b, segment, true)
        drawPath(segment, color, style = Stroke(width = width, cap = StrokeCap.Butt, join = StrokeJoin.Round))
    }
    if (to <= length) piece(from, to)
    else {
        piece(from, length)
        piece(0f, to - length)
    }
}

/** One continuous comet: tail (u = 0) fades smoothly to the hot tip (u = 1) with a round glowing head. */
private fun DrawScope.drawSeamlessArc(
    measure: PathMeasure,
    segment: Path,
    startFraction: Float,
    arcFraction: Float,
    palette: ActiveAccentPalette,
    strokeWidth: Float,
) {
    val length = measure.length
    if (length <= 0f) return
    val startDistance = (startFraction % 1f) * length
    val arcLength = length * arcFraction
    val overlap = 0.6f
    for (i in 0 until SEAMLESS_SEGMENTS) {
        val u = (i + 0.5f) / SEAMLESS_SEGMENTS
        val power = u.pow(2.2f)
        val color = if (u < 0.5f) mix(palette.bloom, palette.core, u * 2f) else mix(palette.core, palette.tip, (u - 0.5f) * 2f)
        val d0 = (startDistance + arcLength * i / SEAMLESS_SEGMENTS) % length
        val span = arcLength / SEAMLESS_SEGMENTS + overlap
        // Soft wide bloom first, then the crisp core of the same segment.
        drawPieces(measure, segment, d0, d0 + span, color.copy(alpha = 0.34f * power), strokeWidth * 2.3f)
        drawPieces(measure, segment, d0, d0 + span, color.copy(alpha = 0.25f + 0.75f * power), strokeWidth)
    }
    val head = measure.getPosition((startDistance + arcLength) % length)
    drawCircle(palette.bloom.copy(alpha = 0.35f), radius = strokeWidth * 1.9f, center = head)
    drawCircle(palette.tip, radius = strokeWidth * 0.95f, center = head)
}
