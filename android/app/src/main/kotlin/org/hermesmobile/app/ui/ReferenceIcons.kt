package org.hermesmobile.app.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.LocalContentColor
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Fill
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp

private data class GlyphPart(val data: String, val stroke: Float, val filled: Boolean)

/** The exact SVG paths from the approved local HTML, not Material filled substitutes. */
private val referenceGlyphs: Map<String, List<GlyphPart>> = mapOf(
    "back" to listOf(GlyphPart("m14 5-7 7 7 7M7 12h14", 1.7f, false)),
    "menu" to listOf(GlyphPart("M4 6h16M4 12h16M4 18h16", 1.7f, false)),
    "more" to listOf(GlyphPart("M13,5 A1,1 0 1,0 11,5 A1,1 0 1,0 13,5 Z", 1.7f, false), GlyphPart("M13,12 A1,1 0 1,0 11,12 A1,1 0 1,0 13,12 Z", 1.7f, false), GlyphPart("M13,19 A1,1 0 1,0 11,19 A1,1 0 1,0 13,19 Z", 1.7f, false)),
    "plus" to listOf(GlyphPart("M12 5v14M5 12h14", 1.7f, false)),
    "search" to listOf(GlyphPart("M17,10.5 A6.5,6.5 0 1,0 4,10.5 A6.5,6.5 0 1,0 17,10.5 Z", 1.7f, false), GlyphPart("m16 16 5 5", 1.7f, false)),
    "chevron" to listOf(GlyphPart("m9 5 7 7-7 7", 1.7f, false)),
    "down" to listOf(GlyphPart("m5 9 7 7 7-7", 1.7f, false)),
    "filter" to listOf(GlyphPart("M4 5h16l-6 7v6l-4 2v-8z", 1.7f, false)),
    "folder" to listOf(GlyphPart("M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v10H3z", 1.7f, false)),
    "pin" to listOf(GlyphPart("m8 3 8 0-1 6 3 4v1H6v-1l3-4zM12 14v7", 1.7f, false)),
    "check" to listOf(GlyphPart("m5 12 4 4L19 6", 1.7f, false)),
    "checks" to listOf(GlyphPart("m2 12 4 4L16 6M10 16 20 6", 1.7f, false)),
    "mic" to listOf(GlyphPart("M12,3 H12 Q15,3 15,6 V12 Q15,15 12,15 H12 Q9,15 9,12 V6 Q9,3 12,3 Z", 1.7f, false), GlyphPart("M6 11v1a6 6 0 0 0 12 0v-1M12 18v3M9 21h6", 1.7f, false)),
    "send" to listOf(GlyphPart("m4 4 17 8-17 8 3-8zM7 12h14", 1.7f, false)),
    "pause" to listOf(GlyphPart("M9 5v14M15 5v14", 3.0f, false)),
    "play" to listOf(GlyphPart("m8 5 11 7-11 7z", 1.7f, false)),
    "stop" to listOf(GlyphPart("M8,6 H16 Q18,6 18,8 V16 Q18,18 16,18 H8 Q6,18 6,16 V8 Q6,6 8,6 Z", 1.7f, true)),
    "volume" to listOf(GlyphPart("M4 9h4l5-4v14l-5-4H4zM17 8a6 6 0 0 1 0 8M20 5a10 10 0 0 1 0 14", 1.7f, false)),
    "mute" to listOf(GlyphPart("M4 9h4l5-4v14l-5-4H4zM17 9l5 6M22 9l-5 6", 1.7f, false)),
    "file" to listOf(GlyphPart("M5 3h9l5 5v13H5zM14 3v6h5M8 13h8M8 16h6", 1.7f, false)),
    "download" to listOf(GlyphPart("M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4", 1.7f, false)),
    "copy" to listOf(GlyphPart("M10,8 H18 Q20,8 20,10 V19 Q20,21 18,21 H10 Q8,21 8,19 V10 Q8,8 10,8 Z", 1.7f, false), GlyphPart("M16 8V3H3v13h5", 1.7f, false)),
    "shield" to listOf(GlyphPart("m12 3 8 3v6c0 4-4 7-8 9-4-2-8-5-8-9V6zM8 12l3 3 5-6", 1.7f, false)),
    "lock" to listOf(GlyphPart("M7,10 H17 Q19,10 19,12 V19 Q19,21 17,21 H7 Q5,21 5,19 V12 Q5,10 7,10 Z", 1.7f, false), GlyphPart("M8 10V7a4 4 0 0 1 8 0v3M12 14v3", 1.7f, false)),
    "clock" to listOf(GlyphPart("M21,12 A9,9 0 1,0 3,12 A9,9 0 1,0 21,12 Z", 1.7f, false), GlyphPart("M12 6v6l4 2", 1.7f, false)),
    "offline" to listOf(GlyphPart("M3 3l18 18M2 8a16 16 0 0 1 20 0M5 12a11 11 0 0 1 5-2m5 .5a11 11 0 0 1 4 1.5M8 16a6 6 0 0 1 8 0M11 20h2", 1.7f, false)),
    "wifi" to listOf(GlyphPart("M2 8a16 16 0 0 1 20 0M5 12a11 11 0 0 1 14 0M8 16a6 6 0 0 1 8 0M11 20h2", 1.7f, false)),
    "signal" to listOf(GlyphPart("M4 20v-3M9 20v-7M14 20V9M19 20V4", 2.6f, false)),
    "battery" to listOf(GlyphPart("M4,7 H18 Q20,7 20,9 V15 Q20,17 18,17 H4 Q2,17 2,15 V9 Q2,7 4,7 Z", 1.7f, false), GlyphPart("M22 10v4", 1.7f, false), GlyphPart("M5,9 H15 Q16,9 16,10 V14 Q16,15 15,15 H5 Q4,15 4,14 V10 Q4,9 5,9 Z", 1.7f, true)),
    "chair" to listOf(GlyphPart("M6 12V6a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v6M6 10H3v8h18v-8h-3v5H6zM6 18v3M18 18v3", 1.7f, false)),
    "run" to listOf(GlyphPart("M17.5,4 A2,2 0 1,0 13.5,4 A2,2 0 1,0 17.5,4 Z", 1.7f, true), GlyphPart("m5 9 5-2 4 3 4 2 3-2M10 7l-2 6 5 3-2 6M9 13l-4 5H2M13 10l-1 3 6 4 2 4", 2.0f, false)),
    "car" to listOf(GlyphPart("M3,12L5.5,6.5Q12,4.5 18.5,6.5L21,12L21,18L3,18ZM5,11L19,11M5,14L8,15M19,14L16,15M9,17L10,14L14,14L15,17M5,18L5,20M19,18L19,20", 1.6f, false)),
    "settings" to listOf(GlyphPart("m10 3-.7 3-2 .9L4.5 6 3 9l2.3 2v2L3 15l1.5 3 2.8-.9 2 .9.7 3h4l.7-3 2-.9 2.8.9 1.5-3-2.3-2v-2L21 9l-1.5-3-2.8.9-2-.9L14 3z", 1.7f, false), GlyphPart("M15,12 A3,3 0 1,0 9,12 A3,3 0 1,0 15,12 Z", 1.7f, false)),
    "queue" to listOf(GlyphPart("M4 5h16M4 10h12M4 15h8M4 20h8M18 14v7m-3-3 3 3 3-3", 1.7f, false)),
    "rename" to listOf(GlyphPart("m4 16 12-12 4 4L8 20H4zM13 7l4 4M13 20h8", 1.7f, false)),
    "trash" to listOf(GlyphPart("M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7", 1.7f, false)),
    "archive" to listOf(GlyphPart("M3 3h18v5H3zM5 8v13h14V8M10 12h4", 1.7f, false)),
    "info" to listOf(GlyphPart("M21,12 A9,9 0 1,0 3,12 A9,9 0 1,0 21,12 Z", 1.7f, false), GlyphPart("M12 11v6M12 7h.01", 1.7f, false)),
    "sun" to listOf(GlyphPart("M16,12 A4,4 0 1,0 8,12 A4,4 0 1,0 16,12 Z", 1.7f, false), GlyphPart("M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5", 1.7f, false)),
    "moon" to listOf(GlyphPart("M20 15A9 9 0 0 1 9 4 9 9 0 1 0 20 15z", 1.7f, false)),
)

@Composable
fun ReferenceIcon(name: String, contentDescription: String? = null,
    modifier: Modifier = Modifier.size(22.dp), tint: Color = LocalContentColor.current) {
    val paths = remember(name) {
        (referenceGlyphs[name] ?: referenceGlyphs.getValue("info")).map {
            it to PathParser().parsePathString(it.data).toPath()
        }
    }
    val semantics = if (contentDescription == null) Modifier else Modifier.semantics {
        this.contentDescription = contentDescription
    }
    Canvas(modifier.then(semantics)) {
        withTransform({ scale(size.width / 24f, size.height / 24f, pivot = Offset.Zero) }) {
            paths.forEach { (part, path) ->
                if (part.filled) drawPath(path, tint, style = Fill)
                else drawPath(path, tint, style = Stroke(part.stroke, cap = StrokeCap.Round, join = StrokeJoin.Round))
            }
        }
    }
}
