package org.hermesmobile.app.ui.components

import android.provider.Settings
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.ui.AccentSelection
import org.hermesmobile.app.ui.ActiveAccentPalette
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.ActiveChatAnimation
import org.hermesmobile.app.ui.CustomAccentColor
import org.hermesmobile.app.ui.tr

/** Backward-compatible preset-only entry point (no custom slots). */
@Composable
internal fun ActiveChatAccentSelector(
    selectedAccent: ActiveChatAccent,
    selectedAnimation: ActiveChatAnimation,
    light: Boolean,
    onSelectAccent: (ActiveChatAccent) -> Unit,
    onSelectAnimation: (ActiveChatAnimation) -> Unit,
    modifier: Modifier = Modifier,
) = ActiveChatAccentSelector(
    selection = AccentSelection.Preset(selectedAccent),
    customSlots = listOf(null, null, null),
    selectedAnimation = selectedAnimation,
    light = light,
    onSelectSelection = { sel -> if (sel is AccentSelection.Preset) onSelectAccent(sel.accent) },
    onSaveCustom = { _, _ -> },
    onDeleteCustom = { },
    onSelectAnimation = onSelectAnimation,
    modifier = modifier,
)

private fun reducedMotionEnabled(context: android.content.Context): Boolean = runCatching {
    Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) <= 0f
}.getOrDefault(false)

/**
 * Symmetric 2 x 5 grid (7 presets + 3 custom `+` slots, each >= 48 dp), 4 animation chips, a custom colour
 * bottom sheet and an instant 60 FPS mini-card preview (FR-050, UI_DESIGN_SYSTEM §3.3). Zero PC traffic.
 */
@OptIn(ExperimentalLayoutApi::class, ExperimentalMaterial3Api::class)
@Composable
internal fun ActiveChatAccentSelector(
    selection: AccentSelection,
    customSlots: List<CustomAccentColor?>,
    selectedAnimation: ActiveChatAnimation,
    light: Boolean,
    onSelectSelection: (AccentSelection) -> Unit,
    onSaveCustom: (Int, CustomAccentColor) -> Unit,
    onDeleteCustom: (Int) -> Unit,
    onSelectAnimation: (ActiveChatAnimation) -> Unit,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val reducedMotion = remember(context) { reducedMotionEnabled(context) }
    var editingSlot by remember { mutableStateOf<Int?>(null) }
    val presets = ActiveChatAccent.entries
    val label = when (selection) {
        is AccentSelection.Preset -> localizedAccentLabel(selection.accent)
        is AccentSelection.Custom -> tr(R.string.custom_color_title) + " ${selection.slot + 1}"
    }

    val animLabel = localizedAnimationLabel(selectedAnimation)
    Column(modifier.fillMaxWidth().testTag("ActiveChatAccentSelector"), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(
            tr(R.string.accent_active_variant, label, animLabel),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(Modifier.fillMaxWidth().testTag("AccentGridRow1"), horizontalArrangement = Arrangement.SpaceEvenly) {
            presets.take(5).forEach { accent ->
                PresetDot(accent, selection is AccentSelection.Preset && selection.accent == accent) {
                    onSelectSelection(AccentSelection.Preset(accent))
                }
            }
        }
        Row(Modifier.fillMaxWidth().testTag("AccentGridRow2"), horizontalArrangement = Arrangement.SpaceEvenly) {
            presets.drop(5).forEach { accent ->
                PresetDot(accent, selection is AccentSelection.Preset && selection.accent == accent) {
                    onSelectSelection(AccentSelection.Preset(accent))
                }
            }
            for (slot in 0..2) {
                val saved = customSlots.getOrNull(slot)
                val isSelected = selection is AccentSelection.Custom && selection.slot == slot
                CustomDot(slot, saved, isSelected) {
                    when {
                        saved == null -> editingSlot = slot
                        isSelected -> editingSlot = slot
                        else -> onSelectSelection(AccentSelection.Custom(slot, saved))
                    }
                }
            }
        }
        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            ActiveChatAnimation.entries.forEach { anim ->
                FilterChip(
                    selected = anim == selectedAnimation,
                    onClick = { onSelectAnimation(anim) },
                    label = { Text(localizedAnimationLabel(anim)) },
                    modifier = Modifier.testTag("AccentAnim_${anim.id}"),
                )
            }
        }
        ActiveChatAccentPreview(
            palette = selection.palette(light),
            animation = selectedAnimation,
            reducedMotion = reducedMotion,
            caption = "$label · $animLabel",
        )
    }

    editingSlot?.let { slot ->
        val saved = customSlots.getOrNull(slot)
        var hue by remember(slot) { mutableFloatStateOf(saved?.safeHue ?: 200f) }
        var depth by remember(slot) { mutableFloatStateOf(saved?.safeLightness ?: 0.5f) }
        val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
        ModalBottomSheet(
            onDismissRequest = { editingSlot = null },
            sheetState = sheetState,
            modifier = Modifier.testTag("CustomAccentSheet"),
        ) {
            Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(tr(R.string.custom_color_title), style = MaterialTheme.typography.titleMedium)
                Text("${tr(R.string.custom_hue)}: ${hue.toInt()}°", style = MaterialTheme.typography.labelLarge)
                Slider(
                    value = hue,
                    onValueChange = { hue = it },
                    valueRange = 0f..359f,
                    modifier = Modifier.testTag("CustomHueSlider"),
                )
                Text("${tr(R.string.custom_depth)}: ${(depth * 100).toInt()}%", style = MaterialTheme.typography.labelLarge)
                Slider(
                    value = depth,
                    onValueChange = { depth = it },
                    valueRange = CustomAccentColor.MIN_DEPTH..CustomAccentColor.MAX_DEPTH,
                    modifier = Modifier.testTag("CustomDepthSlider"),
                )
                val draft = CustomAccentColor(hue, depth)
                ActiveChatAccentPreview(
                    palette = draft.toPalette(light),
                    animation = selectedAnimation,
                    reducedMotion = reducedMotion,
                    caption = tr(R.string.custom_color_title) + " ${slot + 1} · $animLabel",
                    tag = "CustomAccentSheetPreview",
                )
                Row(Modifier.fillMaxWidth().padding(bottom = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            onSaveCustom(slot, draft)
                            onSelectSelection(AccentSelection.Custom(slot, draft))
                            editingSlot = null
                        },
                        modifier = Modifier.weight(1f).heightIn(min = 48.dp).testTag("CustomAccentSave"),
                    ) { Text(tr(R.string.action_save)) }
                    if (saved != null) {
                        OutlinedButton(
                            onClick = {
                                onDeleteCustom(slot)
                                editingSlot = null
                            },
                            modifier = Modifier.weight(1f).heightIn(min = 48.dp).testTag("CustomAccentDelete"),
                        ) { Text(tr(R.string.action_delete)) }
                    }
                }
            }
        }
    }
}

@Composable
private fun DotFrame(tag: String, description: String, isSelected: Boolean, ring: Color, onClick: () -> Unit, content: @Composable () -> Unit) {
    Box(
        modifier = Modifier
            .size(48.dp)
            .clip(CircleShape)
            .clickable(role = Role.RadioButton, onClick = onClick)
            .testTag(tag)
            .semantics {
                contentDescription = description
                selected = isSelected
            },
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier = Modifier
                .size(38.dp)
                .border(if (isSelected) 2.dp else 0.dp, if (isSelected) ring else Color.Transparent, CircleShape)
                .padding(3.dp),
            contentAlignment = Alignment.Center,
        ) { content() }
    }
}

@Composable
private fun localizedAccentLabel(accent: ActiveChatAccent): String = when (accent) {
    ActiveChatAccent.CRYSTAL_WHITE -> tr(R.string.accent_crystal_white)
    ActiveChatAccent.OBSIDIAN_BLACK -> tr(R.string.accent_obsidian_black)
    else -> accent.labelPl
}

@Composable
private fun PresetDot(accent: ActiveChatAccent, isSelected: Boolean, onClick: () -> Unit) {
    DotFrame("AccentDot_${accent.id}", localizedAccentLabel(accent), isSelected, accent.swatchRing, onClick) {
        val ringColor = when (accent) {
            ActiveChatAccent.CRYSTAL_WHITE -> Color(0xFF94A3B8)
            ActiveChatAccent.OBSIDIAN_BLACK -> Color(0xFF64748B)
            else -> Color.White.copy(alpha = 0.25f)
        }
        Box(
            modifier = Modifier
                .size(30.dp)
                .clip(CircleShape)
                .background(accent.swatch, CircleShape)
                .border(1.5.dp, ringColor, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            if (isSelected) {
                val inner = if (accent == ActiveChatAccent.CRYSTAL_WHITE || accent == ActiveChatAccent.NEON_YELLOW) Color(0xFF0F172A) else Color.White
                Box(Modifier.size(8.dp).background(inner, CircleShape))
            }
        }
    }
}

@Composable
private fun CustomDot(slot: Int, saved: CustomAccentColor?, isSelected: Boolean, onClick: () -> Unit) {
    val description = tr(R.string.custom_color_title) + " ${slot + 1}"
    val swatch = saved?.toPalette(false)?.bloom
    DotFrame("AccentDot_custom_$slot", description, isSelected, swatch ?: MaterialTheme.colorScheme.onSurface, onClick) {
        if (swatch != null) {
            Box(
                modifier = Modifier.size(30.dp).clip(CircleShape).background(swatch, CircleShape)
                    .border(1.5.dp, Color.White.copy(alpha = 0.25f), CircleShape),
                contentAlignment = Alignment.Center,
            ) {
                if (isSelected) Box(Modifier.size(8.dp).background(Color.White, CircleShape))
            }
        } else {
            val line = MaterialTheme.colorScheme.onSurfaceVariant
            Canvas(Modifier.size(30.dp)) {
                val r = size.minDimension / 2f
                drawCircle(line, radius = r - 1.dp.toPx(), style = Stroke(1.5.dp.toPx()))
                val arm = r * 0.45f
                drawLine(line, Offset(center.x - arm, center.y), Offset(center.x + arm, center.y), 1.8.dp.toPx(), StrokeCap.Round)
                drawLine(line, Offset(center.x, center.y - arm), Offset(center.x, center.y + arm), 1.8.dp.toPx(), StrokeCap.Round)
            }
        }
    }
}

@Composable
internal fun ActiveChatAccentPreview(
    palette: ActiveAccentPalette,
    animation: ActiveChatAnimation,
    reducedMotion: Boolean,
    caption: String,
    modifier: Modifier = Modifier,
    tag: String = "ActiveChatAccentPreview",
) {
    Box(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(palette.cardBg, RoundedCornerShape(12.dp))
            .testTag(tag),
    ) {
        ActiveChatGlowBorder(
            active = true,
            selected = false,
            palette = palette,
            animation = animation,
            reducedMotion = reducedMotion,
            modifier = Modifier.matchParentSize(),
        )
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Canvas(Modifier.size(8.dp)) { drawCircle(palette.core) }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    tr(R.string.preview_live_title),
                    style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.Medium),
                    color = MaterialTheme.colorScheme.onSurface,
                )
                Text(
                    caption,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Text(
                tr(R.string.preview_now),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun localizedAnimationLabel(anim: ActiveChatAnimation): String = when (anim) {
    ActiveChatAnimation.COMET -> tr(R.string.anim_comet)
    ActiveChatAnimation.DUAL_ORBIT -> tr(R.string.anim_dual_orbit)
    ActiveChatAnimation.BREATHING -> tr(R.string.anim_breathing)
    ActiveChatAnimation.EDGE_SWEEP -> tr(R.string.anim_scanner)
}
