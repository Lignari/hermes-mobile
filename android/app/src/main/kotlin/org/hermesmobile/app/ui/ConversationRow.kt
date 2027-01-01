package org.hermesmobile.app.ui

import android.provider.Settings
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import org.hermesmobile.app.R
import org.hermesmobile.app.ui.components.ActiveChatGlowBorder

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ConversationRow(
    row: JSONObject,
    selected: Boolean,
    actions: @Composable () -> Unit = {},
    profileLabel: String? = null,
    onLongClick: (() -> Unit)? = null,
    pendingCount: Int = 0,
    unread: Boolean = row.optBoolean("unread", false),
    hasDraft: Boolean = false,
    lastActiveLabel: String? = null,
    activeAccent: ActiveChatAccent = ActiveChatAccent.NEON_BLUE,
    activeAnimation: ActiveChatAnimation = ActiveChatAnimation.COMET,
    light: Boolean = false,
    accentSelection: AccentSelection? = null,
    reducedMotionOverride: Boolean? = null,
    onSelect: () -> Unit,
) {
    val presentation = sessionPresentation(row, hasDraft = hasDraft, livePendingCount = pendingCount)
    val dot = presentation?.dot
    val selection = accentSelection ?: AccentSelection.Preset(activeAccent)
    val accentPalette = selection.palette(light)
    val decision = selection.decisionTokens(light)
    val muted = MaterialTheme.colorScheme.onSurfaceVariant
    val effectivePending = pendingCount > 0 || dot == ConversationDot.NEEDS_INPUT
    val effectiveUnread = (unread || dot == ConversationDot.UNREAD) && !effectivePending
    val color = when (dot) {
        ConversationDot.NEEDS_INPUT -> decision.border
        ConversationDot.WORKING, ConversationDot.STALLED -> accentPalette.core
        ConversationDot.UNREAD -> Color(0xff10b981)
        ConversationDot.IDLE -> presentation.effectiveColor?.takeIf { presentation.effectiveColorAvailable }?.let { runCatching { Color(android.graphics.Color.parseColor(it)) }.getOrNull() } ?: muted.copy(alpha = .45f)
        ConversationDot.DRAFT -> muted.copy(alpha = .65f)
        else -> muted
    }
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    val reducedMotion = reducedMotionOverride ?: remember(context) { runCatching { Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) <= 0f }.getOrDefault(true) }
    val active = presentation?.runningArc == true
    Box(
        Modifier.fillMaxWidth().padding(vertical = 3.dp)
            .background(
                if (active) accentPalette.cardBg
                else if (selected) accentPalette.core.copy(alpha = if (light) 0.11f else 0.16f)
                else Color.Transparent,
                RoundedCornerShape(12.dp),
            )
            .combinedClickable(
                onClick = onSelect,
                onLongClick = onLongClick?.let { cb ->
                    {
                        haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                        cb()
                    }
                },
            ),
    ) {
        if (selected && !active) {
            Box(
                Modifier
                    .align(Alignment.CenterStart)
                    .padding(start = 2.dp)
                    .width(3.dp)
                    .height(32.dp)
                    .background(accentPalette.core, RoundedCornerShape(99.dp))
                    .testTag("SelectedConversationIndicator"),
            )
        }
        ActiveChatGlowBorder(
            active = active,
            selected = selected,
            palette = accentPalette,
            animation = activeAnimation,
            reducedMotion = reducedMotion,
            modifier = Modifier.matchParentSize(),
        )
        Row(
            Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(horizontal = 10.dp, vertical = 11.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            val unreadDesc = tr(R.string.row_unread_desc)
            val dotDesc = dot?.let { localizedDotLabel(it) } ?: tr(R.string.row_idle_desc)
            Canvas(
                Modifier
                    .size(8.dp)
                    .then(if (effectiveUnread) Modifier.testTag("ConversationUnreadDot") else Modifier)
                    .semantics {
                        contentDescription = if (effectiveUnread) unreadDesc else dotDesc
                    },
            ) {
                val hollow = dot in setOf(ConversationDot.STALLED, ConversationDot.BACKGROUND, ConversationDot.DRAFT) || dot == null
                if (hollow) {
                    drawCircle(
                        color,
                        style = Stroke(
                            1.1.dp.toPx(),
                            pathEffect = if (dot == ConversationDot.DRAFT) PathEffect.dashPathEffect(floatArrayOf(2.dp.toPx(), 2.dp.toPx())) else null,
                        ),
                    )
                } else {
                    drawCircle(color)
                }
                if (dot == ConversationDot.BACKGROUND) {
                    drawLine(
                        color,
                        Offset(size.width * .25f, size.height / 2),
                        Offset(size.width * .75f, size.height / 2),
                        strokeWidth = .9.dp.toPx(),
                    )
                }
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        row.optString("title").ifBlank { tr(R.string.row_untitled) },
                        modifier = Modifier.weight(1f),
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.titleMedium.copy(
                            fontWeight = if (effectiveUnread) FontWeight.SemiBold else FontWeight.Medium,
                        ),
                    )
                    if (!lastActiveLabel.isNullOrBlank()) {
                        Text(
                            lastActiveLabel,
                            maxLines = 1,
                            style = MaterialTheme.typography.labelSmall,
                            color = muted,
                        )
                    }
                }
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    if (!profileLabel.isNullOrBlank()) {
                        Surface(
                            shape = RoundedCornerShape(6.dp),
                            color = MaterialTheme.colorScheme.surfaceVariant,
                        ) {
                            Text(
                                "• $profileLabel",
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    val projectLabel = presentation?.projectName?.takeIf { it.isNotBlank() }
                    if (projectLabel != null) {
                        Surface(
                            shape = RoundedCornerShape(6.dp),
                            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.7f),
                        ) {
                            Text(
                                projectLabel,
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.labelSmall,
                                color = muted,
                            )
                        }
                    }
                    if (effectivePending) {
                        Surface(
                            modifier = Modifier.testTag("ConversationPendingBadge"),
                            shape = RoundedCornerShape(8.dp),
                            color = decision.badgeBg,
                        ) {
                            Text(
                                if (pendingCount > 1) trPlural(R.plurals.pending_decisions_count, pendingCount) else tr(R.string.pending_decision),
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                maxLines = 1,
                                style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.Medium),
                                color = decision.badgeText,
                            )
                        }
                    } else if (dot != null && dot != ConversationDot.IDLE) {
                        Text(
                            localizedDotLabel(dot),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.labelSmall,
                            color = muted,
                        )
                    } else if (presentation?.archived == true) {
                        Text(
                            tr(R.string.row_archived),
                            maxLines = 1,
                            style = MaterialTheme.typography.labelSmall,
                            color = muted,
                        )
                    }
                }
            }
            actions()
        }
    }
}

@Composable
private fun localizedDotLabel(dot: ConversationDot): String = when (dot) {
    ConversationDot.NEEDS_INPUT -> tr(R.string.pending_decision)
    ConversationDot.WORKING -> tr(R.string.dot_working)
    ConversationDot.STALLED -> tr(R.string.dot_stalled)
    ConversationDot.BACKGROUND -> tr(R.string.dot_background)
    ConversationDot.UNREAD -> tr(R.string.dot_unread)
    ConversationDot.DRAFT -> tr(R.string.dot_draft)
    ConversationDot.IDLE -> tr(R.string.row_idle_desc)
}
