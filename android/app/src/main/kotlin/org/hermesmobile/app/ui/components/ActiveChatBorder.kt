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
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.math.PI
import kotlin.math.cos
import org.hermesmobile.app.ui.ActiveAccentPalette
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.ActiveChatAnimation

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
 * GPU-accelerated rotated SweepGradient stroked along a cached rounded-rect Path (2 draw calls/frame).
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
    val borderPath = remember { Path() }
    var lastW = remember { -1f }
    var lastH = remember { -1f }
    var lastCr = remember { -1f }

    Canvas(modifier) {
        val inset = 1.dp.toPx()
        val crPx = cornerRadius.toPx()
        if (lastW != size.width || lastH != size.height || lastCr != crPx) {
            borderPath.rewind()
            borderPath.addRoundRect(
                RoundRect(Rect(inset, inset, size.width - inset, size.height - inset), CornerRadius(crPx)),
            )
            lastW = size.width
            lastH = size.height
            lastCr = crPx
        }
        if (!active) {
            drawPath(borderPath, Color(0x66898989), style = Stroke(1.2.dp.toPx()))
            return@Canvas
        }
        if (palette.edge != Color.Transparent) {
            drawPath(borderPath, palette.edge.copy(alpha = 0.7f), style = Stroke(2.2.dp.toPx()))
        }
        drawPath(borderPath, palette.base.copy(alpha = palette.baseAlpha), style = Stroke(1.2.dp.toPx()))
        if (reducedMotion) {
            drawPath(borderPath, palette.core, style = Stroke(1.8.dp.toPx()))
            return@Canvas
        }
        when (animation) {
            ActiveChatAnimation.COMET -> {
                drawSweepGlow(
                    path = borderPath,
                    angleDeg = phase * 360f,
                    bloomStops = arrayOf(
                        0.00f to Color.Transparent,
                        0.68f to Color.Transparent,
                        0.82f to palette.bloom.copy(alpha = 0.24f),
                        0.93f to palette.core.copy(alpha = 0.42f),
                        0.985f to palette.tip.copy(alpha = 0.50f),
                        1.00f to Color.Transparent,
                    ),
                    coreStops = arrayOf(
                        0.00f to Color.Transparent,
                        0.70f to Color.Transparent,
                        0.84f to palette.bloom.copy(alpha = 0.65f),
                        0.94f to palette.core,
                        0.985f to palette.tip,
                        1.00f to Color.Transparent,
                    ),
                    strokeWidth = 2.0.dp.toPx(),
                )
            }
            ActiveChatAnimation.DUAL_ORBIT -> {
                drawSweepGlow(
                    path = borderPath,
                    angleDeg = phase * 360f,
                    bloomStops = arrayOf(
                        0.00f to Color.Transparent,
                        0.28f to Color.Transparent,
                        0.38f to palette.bloom.copy(alpha = 0.24f),
                        0.46f to palette.core.copy(alpha = 0.42f),
                        0.49f to palette.tip.copy(alpha = 0.50f),
                        0.51f to Color.Transparent,
                        0.78f to Color.Transparent,
                        0.88f to palette.bloom.copy(alpha = 0.24f),
                        0.96f to palette.core.copy(alpha = 0.42f),
                        0.99f to palette.tip.copy(alpha = 0.50f),
                        1.00f to Color.Transparent,
                    ),
                    coreStops = arrayOf(
                        0.00f to Color.Transparent,
                        0.30f to Color.Transparent,
                        0.40f to palette.bloom.copy(alpha = 0.65f),
                        0.47f to palette.core,
                        0.49f to palette.tip,
                        0.51f to Color.Transparent,
                        0.80f to Color.Transparent,
                        0.90f to palette.bloom.copy(alpha = 0.65f),
                        0.97f to palette.core,
                        0.99f to palette.tip,
                        1.00f to Color.Transparent,
                    ),
                    strokeWidth = 2.0.dp.toPx(),
                )
            }
            ActiveChatAnimation.BREATHING -> {
                val wave = 0.5f - 0.5f * cos(2.0 * PI * phase).toFloat()
                val intensity = 0.35f + 0.65f * wave
                drawPath(borderPath, palette.bloom.copy(alpha = 0.34f * intensity), style = Stroke((2.6f + 2.4f * intensity).dp.toPx(), join = StrokeJoin.Round))
                drawPath(borderPath, palette.core.copy(alpha = 0.5f + 0.5f * intensity), style = Stroke(1.8.dp.toPx(), join = StrokeJoin.Round))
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
                drawPath(borderPath, brush = brush, style = Stroke(3.6.dp.toPx(), join = StrokeJoin.Round))
                drawPath(borderPath, brush = brush, style = Stroke(1.8.dp.toPx(), join = StrokeJoin.Round))
            }
        }
    }
}

private fun DrawScope.drawSweepGlow(
    path: Path,
    angleDeg: Float,
    bloomStops: Array<Pair<Float, Color>>,
    coreStops: Array<Pair<Float, Color>>,
    strokeWidth: Float,
) {
    val shift = ((angleDeg % 360f) + 360f) % 360f / 360f
    val shiftedBloom = shiftSweepStops(bloomStops, shift)
    val shiftedCore = shiftSweepStops(coreStops, shift)
    drawPath(
        path = path,
        brush = Brush.sweepGradient(colorStops = shiftedBloom, center = center),
        style = Stroke(width = strokeWidth * 2.2f, join = StrokeJoin.Round),
    )
    drawPath(
        path = path,
        brush = Brush.sweepGradient(colorStops = shiftedCore, center = center),
        style = Stroke(width = strokeWidth, join = StrokeJoin.Round),
    )
}

private fun shiftSweepStops(stops: Array<Pair<Float, Color>>, shift: Float): Array<Pair<Float, Color>> {
    if (shift <= 0.0001f || shift >= 0.9999f) return stops
    val shifted = ArrayList<Pair<Float, Color>>(stops.size + 2)
    for ((pos, color) in stops) {
        val p = (pos + shift) % 1f
        shifted.add(p to color)
    }
    shifted.sortBy { it.first }
    val first = shifted.first()
    val last = shifted.last()
    if (first.first > 0f) {
        shifted.add(0, 0f to last.second)
    }
    if (last.first < 1f) {
        shifted.add(1f to shifted.first().second)
    }
    return shifted.toTypedArray()
}
