package org.hermesmobile.app.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import org.hermesmobile.app.R

@Composable
fun PresentedMessage(presentation: MessagePresentation, light: Boolean, onSpeak: () -> Unit, attachments: @Composable () -> Unit) {
    PresentedMessage(presentation, light, onSpeak, speechActionLabel = tr(R.string.speak_label), attachments = attachments)
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
/** The supplied action may request a WAV; it never selects or constructs a speech engine. */
@Composable
fun PresentedMessage(
    presentation: MessagePresentation,
    light: Boolean,
    onSpeak: () -> Unit,
    speechActionLabel: String,
    speechActionEnabled: Boolean = true,
    speechActionVisible: Boolean = true,
    quoteActionEnabled: Boolean = true,
    onQuote: (() -> Unit)? = null,
    deliveryMark: (@Composable () -> Unit)? = null,
    timestampLabel: String? = null,
    highlighted: Boolean = false,
    allowCopy: Boolean = true,
    allowCache: Boolean = allowCopy,
    attachments: @Composable () -> Unit,
) {
    if (presentation.operation) {
        Text("› ${presentation.text}", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        return
    }
    val user = presentation.role == "user"
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    var messageMenu by remember { mutableStateOf(false) }
    var copiedFeedback by remember { mutableStateOf(false) }
    LaunchedEffect(copiedFeedback) {
        if (copiedFeedback) {
            delay(1_800L)
            copiedFeedback = false
        }
    }
    val highlightMod = if (highlighted) {
        Modifier.border(1.5.dp, MaterialTheme.colorScheme.primary, RoundedCornerShape(14.dp))
    } else Modifier
    val body: @Composable () -> Unit = {
        Column(
            Modifier.then(if (user) Modifier.padding(horizontal = 14.dp, vertical = 12.dp) else Modifier.padding(vertical = 4.dp)),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (!user) Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(horizontalArrangement = Arrangement.spacedBy(7.dp), verticalAlignment = Alignment.CenterVertically) {
                    Image(painterResource(if (light) R.drawable.ic_hermes else R.drawable.ic_hermes_dark), "", Modifier.size(20.dp))
                    Text(
                        "Hermes",
                        style = MaterialTheme.typography.labelLarge,
                        fontSize = 11.sp,
                        fontWeight = FontWeight(550),
                        letterSpacing = 0.sp,
                    )
                }
                if (!timestampLabel.isNullOrBlank()) {
                    Text(
                        timestampLabel,
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (presentation.text.isNotBlank()) ProvideTextStyle(MaterialTheme.typography.bodyMedium) {
                // User bubbles copy on long-press, so text selection must not swallow that gesture.
                MessageMarkdown(
                    presentation.text,
                    selectable = !user && allowCopy,
                    allowCopyCode = allowCopy,
                    allowCache = allowCache,
                )
            }
            if (user) attachments()
            if (presentation.text.isNotBlank() || onQuote != null || (user && !timestampLabel.isNullOrBlank())) {
                Row(
                    Modifier.padding(top = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        if (presentation.text.isNotBlank() && !user && allowCopy) {
                            IconButton(
                                onClick = {
                                    SafeClipboard.copySensitive(context, "message", presentation.text)
                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    copiedFeedback = true
                                },
                                modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp).testTag("CopyMessageButton"),
                                colors = IconButtonDefaults.iconButtonColors(contentColor = MaterialTheme.colorScheme.onSurfaceVariant),
                            ) {
                                ReferenceIcon("copy", tr(R.string.copy_message_desc), Modifier.size(16.dp))
                            }
                            if (copiedFeedback) {
                                Text(
                                    tr(R.string.action_copied),
                                    modifier = Modifier.testTag("CopiedFeedbackLabel"),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.primary,
                                )
                            }
                        }
                        if (!user && presentation.speakable && speechActionVisible) {
                            IconButton(
                                onClick = onSpeak,
                                enabled = speechActionEnabled,
                                modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp).testTag("SpeakMessageButton"),
                                colors = IconButtonDefaults.iconButtonColors(contentColor = MaterialTheme.colorScheme.onSurfaceVariant),
                            ) {
                                ReferenceIcon("volume", speechActionLabel, Modifier.size(16.dp))
                            }
                        }
                        if (onQuote != null) Box {
                            IconButton(
                                onClick = { messageMenu = true },
                                modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                                colors = IconButtonDefaults.iconButtonColors(contentColor = MaterialTheme.colorScheme.onSurfaceVariant),
                            ) {
                                ReferenceIcon("more", tr(R.string.message_options_desc), Modifier.size(16.dp))
                            }
                            DropdownMenu(messageMenu, onDismissRequest = { messageMenu = false }) {
                                DropdownMenuItem(
                                    text = { Text(tr(R.string.reply_quote)) },
                                    enabled = quoteActionEnabled,
                                    onClick = { messageMenu = false; onQuote() },
                                )
                            }
                        }
                    }
                    if (user && !timestampLabel.isNullOrBlank()) {
                        Text(
                            timestampLabel,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    if (user && copiedFeedback) {
                        Text(
                            tr(R.string.action_copied),
                            modifier = Modifier.testTag("CopiedFeedbackLabel"),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                }
            }
            if (!user) attachments()
            if (user) deliveryMark?.invoke()
        }
    }
    if (user) Box(Modifier.fillMaxWidth().padding(vertical = 2.dp), contentAlignment = Alignment.CenterEnd) {
        Surface(
            Modifier.widthIn(max = 310.dp).then(highlightMod)
                .testTag("UserMessageBubble")
                .combinedClickable(
                    onClick = {},
                    onLongClick = {
                        if (allowCopy && presentation.text.isNotBlank()) {
                            SafeClipboard.copySensitive(context, "message", presentation.text)
                            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                            copiedFeedback = true
                        }
                    },
                ),
            shape = RoundedCornerShape(topStart = 18.dp, topEnd = 18.dp, bottomEnd = 4.dp, bottomStart = 18.dp),
            color = MaterialTheme.colorScheme.secondaryContainer,
        ) { body() }
    } else Box(Modifier.fillMaxWidth().padding(vertical = 2.dp).then(highlightMod)) { body() }
}
