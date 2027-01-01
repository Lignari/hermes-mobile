package org.hermesmobile.app.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.MenuOpen
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.MotionDurationScale
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.PopupProperties
import org.hermesmobile.app.R

private enum class HeaderOverlay { MENU, FRESHNESS }

/**
 * Presentation only. One-line header (UI_DESIGN_SYSTEM §6): `←`, title with an integrated clickable
 * `● <profil> · <stan>` subtitle (>= 48 dp, opens the freshness panel) and a single `⋮` menu.
 * The caller owns navigation and connection checks.
 */
@Composable
fun CleanChatHeader(
    title: String,
    confirmedProfile: String?,
    freshness: ChatFreshnessPresentation,
    onConversations: () -> Unit,
    onSettings: () -> Unit,
    onCheckConnection: () -> Unit,
    modifier: Modifier = Modifier,
    onToggleSearch: (() -> Unit)? = null,
    isPrivateProfile: Boolean = false,
    exportUnlocked: Boolean = false,
    onTogglePrivateExport: (() -> Unit)? = null,
    showBackButton: Boolean = true,
    onOpenFiles: (() -> Unit)? = null,
    showSidebarToggle: Boolean = false,
    sidebarCollapsed: Boolean = false,
    onToggleSidebar: (() -> Unit)? = null,
) {
    var overlay by remember { mutableStateOf<HeaderOverlay?>(null) }
    fun close(expected: HeaderOverlay): Boolean {
        if (overlay != expected) return false
        overlay = null
        return true
    }
    val colors = MaterialTheme.colorScheme
    val profileText = if (confirmedProfile.isNullOrBlank()) tr(R.string.chat_profile_unconfirmed) else confirmedProfile
    val freshnessText = freshness.statusLabel ?: freshness.tone.localizedStatusLabel()
    val subtitleState = freshness.statusLabel?.takeIf { freshness.tone == ChatFreshnessTone.CACHED }
        ?: freshness.tone.localizedSubtitleLabel()
    val backDesc = tr(R.string.chat_back_desc)
    val menuDesc = tr(R.string.chat_menu_desc)
    val freshnessDesc = tr(R.string.chat_freshness_desc, freshnessText)
    Row(
        modifier.fillMaxWidth().background(colors.surface).padding(horizontal = 4.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (showBackButton) {
            IconButton(
                onClick = onConversations,
                modifier = Modifier.size(48.dp).testTag("ChatBackButton").semantics { contentDescription = backDesc },
            ) {
                Text("←", style = MaterialTheme.typography.titleLarge, color = colors.onSurface)
            }
        } else if (showSidebarToggle && onToggleSidebar != null) {
            val toggleDesc = tr(
                if (sidebarCollapsed) R.string.tablet_sidebar_show_desc
                else R.string.tablet_sidebar_hide_desc,
            )
            IconButton(
                onClick = onToggleSidebar,
                modifier = Modifier.size(48.dp).testTag("TabletSidebarToggleButton").semantics { contentDescription = toggleDesc },
            ) {
                Icon(
                    imageVector = if (sidebarCollapsed) Icons.Default.Menu else Icons.AutoMirrored.Filled.MenuOpen,
                    contentDescription = null,
                    tint = colors.onSurface,
                )
            }
        } else {
            Box(Modifier.size(width = 12.dp, height = 48.dp))
        }
        Column(
            Modifier
                .weight(1f)
                .heightIn(min = 48.dp)
                .clip(RoundedCornerShape(8.dp))
                .clickable(role = Role.Button) { overlay = HeaderOverlay.FRESHNESS }
                .semantics(mergeDescendants = true) { contentDescription = freshnessDesc },
            verticalArrangement = Arrangement.Center,
        ) {
            Text(
                title,
                Modifier.semantics { heading() },
                style = MaterialTheme.typography.titleMedium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                FreshnessDot(freshness.tone, colors.surface)
                Text(
                    "$profileText · $subtitleState",
                    modifier = Modifier.testTag("cleanChatSubtitle"),
                    style = MaterialTheme.typography.bodySmall,
                    color = colors.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        Box {
            IconButton(
                onClick = { overlay = HeaderOverlay.MENU },
                modifier = Modifier.size(48.dp).semantics { contentDescription = menuDesc },
            ) { ReferenceIcon("more", tint = colors.onSurfaceVariant) }
            DropdownMenu(
                expanded = overlay == HeaderOverlay.MENU,
                onDismissRequest = { close(HeaderOverlay.MENU) },
                properties = PopupProperties(focusable = true, dismissOnBackPress = true),
            ) {
                if (isPrivateProfile && onTogglePrivateExport != null) {
                    DropdownMenuItem(
                        text = {
                            Text(
                                tr(
                                    if (exportUnlocked) R.string.private_export_lock_menu
                                    else R.string.private_export_unlock_menu
                                )
                            )
                        },
                        onClick = { if (close(HeaderOverlay.MENU)) onTogglePrivateExport() },
                        modifier = Modifier.heightIn(min = 48.dp).testTag("ChatMenuTogglePrivateExport"),
                    )
                }
                if (onOpenFiles != null) {
                    DropdownMenuItem(
                        text = { Text(tr(R.string.chat_menu_files)) },
                        onClick = { if (close(HeaderOverlay.MENU)) onOpenFiles() },
                        modifier = Modifier.heightIn(min = 48.dp).testTag("ChatMenuFiles"),
                    )
                }
                if (onToggleSearch != null) {
                    DropdownMenuItem(
                        text = { Text(tr(R.string.chat_menu_search)) },
                        onClick = { if (close(HeaderOverlay.MENU)) onToggleSearch() },
                        modifier = Modifier.heightIn(min = 48.dp).testTag("ChatMenuSearch"),
                    )
                }
                DropdownMenuItem(
                    text = { Text(tr(R.string.chat_menu_check)) },
                    onClick = { if (close(HeaderOverlay.MENU)) onCheckConnection() },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("ChatMenuCheck"),
                )
                DropdownMenuItem(
                    text = { Text(tr(R.string.chat_menu_conversations)) },
                    onClick = { if (close(HeaderOverlay.MENU)) onConversations() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                DropdownMenuItem(
                    text = { Text(tr(R.string.chat_menu_settings)) },
                    onClick = { if (close(HeaderOverlay.MENU)) onSettings() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
            }
        }
    }
    if (overlay == HeaderOverlay.FRESHNESS) {
        FreshnessPanel(
            freshness,
            onDismiss = { close(HeaderOverlay.FRESHNESS) },
            onCheck = { if (close(HeaderOverlay.FRESHNESS)) onCheckConnection() },
        )
    }
}

@Composable
private fun FreshnessDot(tone: ChatFreshnessTone, surface: Color) {
    val dot = Modifier.size(10.dp)
    val appearance = if (tone == ChatFreshnessTone.CONNECTING) {
        val pulse = remember { Animatable(1f) }
        LaunchedEffect(Unit) {
            if ((coroutineContext[MotionDurationScale]?.scaleFactor ?: 1f) > 0f) {
                // Two cycles per entry into CONNECTING. The dot stays opaque and the hit target never moves.
                repeat(2) {
                    pulse.animateTo(1.28f, tween(320))
                    pulse.animateTo(1f, tween(320))
                }
            }
        }
        dot.graphicsLayer {
            scaleX = pulse.value
            scaleY = pulse.value
        }
    } else dot
    Box(appearance.background(dotColor(tone, surface), CircleShape).testTag("cleanChatFreshnessDot"))
}

@Composable
private fun FreshnessPanel(
    freshness: ChatFreshnessPresentation,
    onDismiss: () -> Unit,
    onCheck: () -> Unit,
) {
    val actionLabel = freshness.actionLabel?.takeIf { it.isNotBlank() }
    val closeLabel = tr(R.string.action_close)
    val panelTitle = tr(R.string.chat_freshness_title)
    AlertDialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(dismissOnBackPress = true, dismissOnClickOutside = true),
        title = { Text(panelTitle, Modifier.semantics { heading() }) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(freshness.explanation)
                // The producer supplies a complete display label, not a bare timestamp.
                freshness.lastConfirmedLabel?.takeIf { it.isNotBlank() }?.let { Text(it) }
            }
        },
        confirmButton = {
            TextButton(
                onClick = if (actionLabel == null) onDismiss else onCheck,
                modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
            ) { Text(actionLabel ?: closeLabel) }
        },
        dismissButton = if (actionLabel == null) null else ({
            TextButton(onClick = onDismiss, modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp)) {
                Text(closeLabel)
            }
        }),
    )
}

@Composable
private fun ChatFreshnessTone.localizedStatusLabel(): String = when (this) {
    ChatFreshnessTone.CACHED -> tr(R.string.fresh_status_cached)
    ChatFreshnessTone.CONNECTING -> tr(R.string.fresh_status_connecting)
    ChatFreshnessTone.CURRENT -> tr(R.string.fresh_status_current)
    ChatFreshnessTone.LIMITED -> tr(R.string.fresh_status_limited)
    ChatFreshnessTone.BLOCKED -> tr(R.string.fresh_status_blocked)
}

/** Short state word for the one-line subtitle `● <profil> · Aktualny`. */
@Composable
private fun ChatFreshnessTone.localizedSubtitleLabel(): String = when (this) {
    ChatFreshnessTone.CACHED -> tr(R.string.fresh_sub_cached)
    ChatFreshnessTone.CONNECTING -> tr(R.string.fresh_sub_connecting)
    ChatFreshnessTone.CURRENT -> tr(R.string.fresh_sub_current)
    ChatFreshnessTone.LIMITED -> tr(R.string.fresh_sub_limited)
    ChatFreshnessTone.BLOCKED -> tr(R.string.fresh_sub_blocked)
}

// Choose a contrasting swatch for the header surface, not a state from transport flags.
private fun dotColor(tone: ChatFreshnessTone, surface: Color): Color {
    val light = surface.luminance() > 0.5f
    return when (tone) {
        ChatFreshnessTone.CACHED, ChatFreshnessTone.CONNECTING -> if (light) Color(0xff626262) else Color(0xffb1b1b1)
        ChatFreshnessTone.CURRENT -> if (light) Color(0xff147a3a) else Color(0xff60d990)
        ChatFreshnessTone.LIMITED -> if (light) Color(0xff836000) else Color(0xffffd54f)
        ChatFreshnessTone.BLOCKED -> if (light) Color(0xffb61d2f) else Color(0xffff646f)
    }
}
