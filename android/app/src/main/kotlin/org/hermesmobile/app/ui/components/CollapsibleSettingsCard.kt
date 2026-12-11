package org.hermesmobile.app.ui.components

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.ui.tr

/**
 * Settings card collapsible with one tap (UI_DESIGN_SYSTEM §8). The clickable title area and the optional header
 * [Switch] are siblings, so toggling the Switch never expands or collapses the card.
 */
@Composable
internal fun CollapsibleSettingsCard(
    id: String,
    title: String,
    summary: String? = null,
    initiallyExpanded: Boolean = true,
    switchChecked: Boolean? = null,
    switchEnabled: Boolean = true,
    onSwitchChange: ((Boolean) -> Unit)? = null,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    var expanded by rememberSaveable(id) { mutableStateOf(initiallyExpanded) }
    val angle by animateFloatAsState(if (expanded) 0f else -90f, label = "settings-chevron-$id")
    val muted = MaterialTheme.colorScheme.onSurfaceVariant
    val stateText = if (expanded) tr(R.string.card_expanded) else tr(R.string.card_collapsed)
    Column(modifier.fillMaxWidth().testTag("SettingsCardRoot_$id")) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 56.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                Modifier
                    .weight(1f)
                    .heightIn(min = 56.dp)
                    .clickable(role = Role.Button) { expanded = !expanded }
                    .testTag("SettingsCard_$id")
                    .semantics(mergeDescendants = true) {
                        contentDescription = listOfNotNull(title, summary).joinToString(" · ")
                        stateDescription = stateText
                    },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f).padding(vertical = 8.dp)) {
                    Text(
                        title.uppercase(java.util.Locale.ROOT),
                        style = MaterialTheme.typography.labelLarge.copy(fontWeight = FontWeight.Medium),
                        color = muted,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (!summary.isNullOrBlank() && !expanded) {
                        Text(
                            summary,
                            modifier = Modifier.testTag("SettingsCardSummary_$id"),
                            style = MaterialTheme.typography.bodySmall,
                            color = muted,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Text(
                    "▾",
                    modifier = Modifier.graphicsLayer { rotationZ = angle },
                    style = MaterialTheme.typography.titleMedium,
                    color = muted,
                )
            }
            if (switchChecked != null && onSwitchChange != null) {
                Switch(
                    checked = switchChecked,
                    enabled = switchEnabled,
                    onCheckedChange = onSwitchChange,
                    modifier = Modifier.padding(start = 8.dp).testTag("SettingsSwitch_$id")
                        .semantics { contentDescription = title },
                )
            }
        }
        AnimatedVisibility(expanded) {
            Column(Modifier.fillMaxWidth().padding(bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                content()
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outline)
    }
}
