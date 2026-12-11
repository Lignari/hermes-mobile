package org.hermesmobile.app.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.ui.AppLanguage

/**
 * Five clickable vector flags in the strict order UK -> PL -> DE -> ES -> FR (UI_DESIGN_SYSTEM §7.2).
 * No text abbreviations are drawn; every flag has a >= 48 dp touch target and a TalkBack label.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun LanguageFlagSelector(
    selectedLanguage: AppLanguage,
    onSelect: (AppLanguage) -> Unit,
    modifier: Modifier = Modifier,
) {
    // R15-53: FlowRow + 48x48 dp targets distribute evenly on 320 dp+ screens and wrap cleanly on <= 300 dp.
    FlowRow(
        modifier = modifier.fillMaxWidth().testTag("LanguageFlagRow"),
        horizontalArrangement = Arrangement.SpaceEvenly,
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        AppLanguage.entries.forEach { language ->
            val isSelected = language == selectedLanguage
            val ring = MaterialTheme.colorScheme.onSurface
            Box(
                modifier = Modifier
                    .size(width = 48.dp, height = 48.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .clickable(role = Role.RadioButton) { onSelect(language) }
                    .testTag("LanguageFlag_${language.tag}")
                    .semantics {
                        contentDescription = language.nativeName
                        selected = isSelected
                        role = Role.RadioButton
                    },
                contentAlignment = Alignment.Center,
            ) {
                Box(
                    modifier = Modifier
                        .size(width = 44.dp, height = 32.dp)
                        .then(
                            if (isSelected) Modifier.border(2.dp, ring, RoundedCornerShape(8.dp)) else Modifier,
                        )
                        .padding(3.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    FlagCanvas(language)
                }
            }
        }
    }
}

@Composable
private fun FlagCanvas(language: AppLanguage) {
    val outline = MaterialTheme.colorScheme.outline
    Canvas(Modifier.size(width = 36.dp, height = 24.dp)) {
        val corner = CornerRadius(3.dp.toPx())
        val shape = Path().apply { addRoundRect(RoundRect(Rect(Offset.Zero, size), corner)) }
        clipPath(shape) {
            when (language) {
                AppLanguage.EN_UK -> drawUnionJack()
                AppLanguage.PL -> {
                    drawRect(Color.White, size = Size(size.width, size.height / 2f))
                    drawRect(Color(0xFFDC143C), topLeft = Offset(0f, size.height / 2f), size = Size(size.width, size.height / 2f))
                }
                AppLanguage.DE -> {
                    val band = size.height / 3f
                    drawRect(Color(0xFF000000), size = Size(size.width, band))
                    drawRect(Color(0xFFDD0000), topLeft = Offset(0f, band), size = Size(size.width, band))
                    drawRect(Color(0xFFFFCE00), topLeft = Offset(0f, band * 2f), size = Size(size.width, band))
                }
                AppLanguage.ES -> {
                    drawRect(Color(0xFFAA151B), size = size)
                    drawRect(Color(0xFFF1BF00), topLeft = Offset(0f, size.height * 0.25f), size = Size(size.width, size.height * 0.5f))
                }
                AppLanguage.FR -> {
                    val band = size.width / 3f
                    drawRect(Color(0xFF0055A4), size = Size(band, size.height))
                    drawRect(Color.White, topLeft = Offset(band, 0f), size = Size(band, size.height))
                    drawRect(Color(0xFFEF4135), topLeft = Offset(band * 2f, 0f), size = Size(band, size.height))
                }
            }
        }
        drawRoundRect(outline, cornerRadius = corner, style = Stroke(1.dp.toPx()))
    }
}

/** Geometric Union Jack (never stars and stripes): blue field, white saltire, offset red saltire, white+red cross. */
private fun DrawScope.drawUnionJack() {
    val w = size.width
    val h = size.height
    val cx = w / 2f
    val cy = h / 2f
    drawRect(Color(0xFF012169), size = size)
    val whiteDiag = h * 0.22f
    val redDiag = h * 0.09f
    val offset = h * 0.05f
    // White diagonals (full length).
    drawLine(Color.White, Offset(0f, 0f), Offset(w, h), strokeWidth = whiteDiag)
    drawLine(Color.White, Offset(w, 0f), Offset(0f, h), strokeWidth = whiteDiag)
    // Red diagonals, counter-changed per quadrant (offset away from centre line).
    fun quadrant(left: Float, top: Float, right: Float, bottom: Float, from: Offset, to: Offset, shift: Offset) {
        clipRect(left, top, right, bottom) {
            drawLine(Color(0xFFC8102E), from + shift, to + shift, strokeWidth = redDiag)
        }
    }
    quadrant(0f, 0f, cx, cy, Offset(-w, -h), Offset(cx, cy), Offset(-offset, offset))
    quadrant(cx, cy, w, h, Offset(cx, cy), Offset(w * 2f, h * 2f), Offset(offset, -offset))
    quadrant(cx, 0f, w, cy, Offset(w * 2f, -h), Offset(cx, cy), Offset(-offset, -offset))
    quadrant(0f, cy, cx, h, Offset(cx, cy), Offset(-w, h * 2f), Offset(offset, offset))
    // White cross, then red cross.
    val whiteCross = h * 0.36f
    val redCross = h * 0.21f
    drawRect(Color.White, topLeft = Offset(cx - whiteCross / 2f, 0f), size = Size(whiteCross, h))
    drawRect(Color.White, topLeft = Offset(0f, cy - whiteCross / 2f), size = Size(w, whiteCross))
    drawRect(Color(0xFFC8102E), topLeft = Offset(cx - redCross / 2f, 0f), size = Size(redCross, h))
    drawRect(Color(0xFFC8102E), topLeft = Offset(0f, cy - redCross / 2f), size = Size(w, redCross))
}
