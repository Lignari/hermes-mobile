package org.hermesmobile.app.ui.components

import android.graphics.Bitmap
import android.util.LruCache
import org.hermesmobile.app.ui.SafeBitmapDecoder
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.unit.dp
import kotlin.math.cos
import kotlin.math.sin

/** Synchronously readable byte-budgeted LRU Bitmap cache preventing placeholder->image scroll jumps and OOM. */
internal object ReplyBitmapCache {
    internal val maxBudgetBytes: Int = (Runtime.getRuntime().maxMemory() / 10L)
        .coerceIn(8L * 1024L * 1024L, 32L * 1024L * 1024L)
        .toInt()
    private val cache = object : LruCache<String, Bitmap>(maxBudgetBytes) {
        override fun sizeOf(key: String, value: Bitmap): Int =
            runCatching { value.allocationByteCount }.getOrDefault(value.byteCount).coerceAtLeast(1)
    }
    private val generation = java.util.concurrent.atomic.AtomicLong(0L)

    fun currentGeneration(): Long = generation.get()

    fun sizeBytes(): Int = synchronized(cache) { cache.size() }

    fun get(key: String): Bitmap? = synchronized(cache) { cache.get(key) }

    fun putIfGeneration(gen: Long, key: String, bitmap: Bitmap) {
        synchronized(cache) {
            if (generation.get() == gen) {
                cache.put(key, bitmap)
            }
        }
    }

    fun clear() {
        synchronized(cache) {
            generation.incrementAndGet()
            cache.evictAll()
        }
    }

    fun decodeDownsampled(raw: ByteArray, maxDim: Int = 1280): Bitmap? =
        SafeBitmapDecoder.decodeBounded(raw, maxDim)
}

@Composable
internal fun HeaderPlusIcon(tint: Color, modifier: Modifier = Modifier) {
    Canvas(modifier.size(21.dp)) {
        val stroke = 2.2.dp.toPx()
        val pad = size.minDimension * 0.16f
        val midX = size.width / 2f
        val midY = size.height / 2f
        drawLine(tint, Offset(midX, pad), Offset(midX, size.height - pad), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(tint, Offset(pad, midY), Offset(size.width - pad, midY), strokeWidth = stroke, cap = StrokeCap.Round)
    }
}

@Composable
internal fun HeaderDualCycleRefreshIcon(tint: Color, spinning: Boolean, modifier: Modifier = Modifier) {
    val angle = if (spinning) {
        val transition = rememberInfiniteTransition(label = "refreshSpin")
        transition.animateFloat(
            initialValue = 0f,
            targetValue = 360f,
            animationSpec = infiniteRepeatable(tween(900, easing = LinearEasing), RepeatMode.Restart),
            label = "refreshAngle",
        ).value
    } else 0f
    Canvas(modifier.size(21.dp).rotate(angle)) {
        val stroke = 2.0.dp.toPx()
        val inset = stroke * 1.5f
        val arcSize = Size(size.width - inset * 2f, size.height - inset * 2f)
        val topLeft = Offset(inset, inset)
        drawArc(tint, startAngle = 200f, sweepAngle = 140f, useCenter = false, topLeft = topLeft, size = arcSize,
            style = Stroke(width = stroke, cap = StrokeCap.Round))
        drawArc(tint, startAngle = 20f, sweepAngle = 140f, useCenter = false, topLeft = topLeft, size = arcSize,
            style = Stroke(width = stroke, cap = StrokeCap.Round))

        val r = arcSize.width / 2f
        val cx = size.width / 2f
        val cy = size.height / 2f
        val arrowLen = 4.2.dp.toPx()

        val radTop = Math.toRadians(340.0)
        val tx = cx + (r * cos(radTop)).toFloat()
        val ty = cy + (r * sin(radTop)).toFloat()
        drawLine(tint, Offset(tx, ty), Offset(tx - arrowLen * 0.95f, ty - arrowLen * 0.25f), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(tint, Offset(tx, ty), Offset(tx + arrowLen * 0.25f, ty - arrowLen * 0.95f), strokeWidth = stroke, cap = StrokeCap.Round)

        val radBot = Math.toRadians(160.0)
        val bx = cx + (r * cos(radBot)).toFloat()
        val by = cy + (r * sin(radBot)).toFloat()
        drawLine(tint, Offset(bx, by), Offset(bx + arrowLen * 0.95f, by + arrowLen * 0.25f), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(tint, Offset(bx, by), Offset(bx - arrowLen * 0.25f, by + arrowLen * 0.95f), strokeWidth = stroke, cap = StrokeCap.Round)
    }
}

@Composable
internal fun HeaderFlatWrenchIcon(tint: Color, modifier: Modifier = Modifier) {
    Canvas(modifier.size(21.dp)) {
        val stroke = 2.0.dp.toPx()
        rotate(degrees = -45f, pivot = Offset(size.width / 2f, size.height / 2f)) {
            val cx = size.width / 2f
            val jawTop = size.height * 0.08f
            val jawCenterY = size.height * 0.27f
            val jawR = size.width * 0.20f
            val handleTop = jawCenterY + jawR * 0.85f
            val handleBottom = size.height * 0.90f
            drawLine(
                color = tint,
                start = Offset(cx, handleTop),
                end = Offset(cx, handleBottom),
                strokeWidth = stroke * 1.45f,
                cap = StrokeCap.Round,
            )
            val jawPath = Path().apply {
                moveTo(cx - jawR * 0.65f, jawTop)
                lineTo(cx - jawR * 1.05f, jawCenterY * 0.72f)
                lineTo(cx - jawR * 0.95f, jawCenterY + jawR * 0.65f)
                lineTo(cx, jawCenterY + jawR * 0.95f)
                lineTo(cx + jawR * 0.95f, jawCenterY + jawR * 0.65f)
                lineTo(cx + jawR * 1.05f, jawCenterY * 0.72f)
                lineTo(cx + jawR * 0.65f, jawTop)
                lineTo(cx + jawR * 0.38f, jawCenterY * 0.85f)
                lineTo(cx - jawR * 0.38f, jawCenterY * 0.85f)
                close()
            }
            drawPath(jawPath, color = tint, style = Stroke(width = stroke * 0.9f, join = StrokeJoin.Round))
        }
    }
}
