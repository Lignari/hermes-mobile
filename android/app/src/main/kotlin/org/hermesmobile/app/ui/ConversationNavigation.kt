package org.hermesmobile.app.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ChatBubbleOutline
import androidx.compose.material.icons.filled.List
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.dp

@Composable
fun ConversationNavigation(listVisible: Boolean, voiceVisible: Boolean, voiceActive: Boolean,
    onList: () -> Unit, onChat: () -> Unit, onVoice: () -> Unit) {
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    Row(Modifier.fillMaxWidth().height(58.dp)) {
        @Composable fun Item(label: String, icon: ImageVector, chosen: Boolean, action: () -> Unit) {
            TextButton(onClick = action, modifier = Modifier.weight(1f).fillMaxHeight().semantics { selected = chosen; role = Role.Tab },
                colors = ButtonDefaults.textButtonColors(contentColor = if (chosen) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = .65f)),
                contentPadding = PaddingValues(4.dp)) {
                Column(horizontalAlignment = androidx.compose.ui.Alignment.CenterHorizontally) {
                    Icon(icon, null, Modifier.size(22.dp))
                    Text(label, style = MaterialTheme.typography.labelSmall)
                }
            }
        }
        Item("Rozmowy", Icons.Default.List, listVisible, onList)
        Item("Czat", Icons.Default.ChatBubbleOutline, !listVisible && !voiceVisible, onChat)
        Item(if (voiceActive) "Głos •" else "Głos", Icons.Default.Mic, !listVisible && voiceVisible, onVoice)
    }
}
