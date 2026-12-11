package org.hermesmobile.app.ui.components

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.data.AppUpdateController
import org.hermesmobile.app.data.AppUpdatePhase
import org.hermesmobile.app.data.AppUpdateRetry
import org.hermesmobile.app.data.AppUpdateState
import org.hermesmobile.app.ui.tr

@Composable
internal fun AppUpdateBanner(
    state: AppUpdateState,
    onDownload: () -> Unit,
    onInstall: () -> Unit,
    onDismiss: () -> Unit,
) {
    val rel = state.release
    val pct = (state.progressFraction * 100f).toInt().coerceIn(0, 100)
    Surface(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
        shape = MaterialTheme.shapes.medium,
        color = MaterialTheme.colorScheme.surfaceVariant,
        tonalElevation = 2.dp,
    ) {
        Column(
            Modifier.fillMaxWidth().padding(start = 12.dp, end = 6.dp, top = 6.dp, bottom = 6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    when (state.phase) {
                        AppUpdatePhase.AVAILABLE -> tr(R.string.update_available_banner, rel?.versionName.orEmpty())
                        AppUpdatePhase.DOWNLOADING -> tr(R.string.update_downloading, rel?.versionName.orEmpty(), pct)
                        AppUpdatePhase.READY_TO_INSTALL -> tr(R.string.update_ready, rel?.versionName.orEmpty())
                        AppUpdatePhase.PERMISSION_REQUIRED -> tr(R.string.update_permission, rel?.versionName.orEmpty())
                        AppUpdatePhase.ERROR -> state.error ?: tr(R.string.update_retry)
                        else -> ""
                    },
                    modifier = Modifier.weight(1f),
                    style = MaterialTheme.typography.labelMedium,
                    color = if (state.phase == AppUpdatePhase.ERROR) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                )
                when (state.phase) {
                    AppUpdatePhase.AVAILABLE -> {
                        TextButton(onClick = onDownload) {
                            Text(tr(R.string.update_btn_install))
                        }
                    }
                    AppUpdatePhase.READY_TO_INSTALL, AppUpdatePhase.PERMISSION_REQUIRED -> {
                        TextButton(onClick = onInstall) {
                            Text(if (state.phase == AppUpdatePhase.READY_TO_INSTALL) tr(R.string.update_btn_install) else tr(R.string.update_btn_allow))
                        }
                    }
                    AppUpdatePhase.ERROR -> {
                        TextButton(onClick = onDownload) {
                            Text(tr(R.string.update_retry))
                        }
                    }
                    else -> Unit
                }
                IconButton(
                    onClick = onDismiss,
                    modifier = Modifier.size(32.dp),
                ) {
                    Icon(
                        imageVector = Icons.Filled.Close,
                        contentDescription = tr(R.string.update_dismiss_desc),
                        modifier = Modifier.size(18.dp),
                    )
                }
            }
            if (state.remoteCheckFailed) {
                Text(tr(R.string.update_remote_warning), style = MaterialTheme.typography.labelSmall)
            }
            if (state.phase == AppUpdatePhase.DOWNLOADING) {
                LinearProgressIndicator(progress = { state.progressFraction }, modifier = Modifier.fillMaxWidth())
            }
        }
    }
}

@Composable
internal fun AppUpdateSettingsSection(
    updater: AppUpdateController,
    paired: Boolean,
    onInstall: () -> Unit,
    onManualCheck: () -> Unit = { updater.checkForUpdate(autoDownload = false, force = true) },
) {
    val st = updater.state
    val rel = st.release
    val busyUpdate = st.phase == AppUpdatePhase.CHECKING || st.phase == AppUpdatePhase.DOWNLOADING
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            tr(R.string.update_installed, st.installedVersionName, st.installedVersionCode),
            style = MaterialTheme.typography.bodySmall,
        )
        st.message?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        if (st.remoteCheckFailed) {
            Text(tr(R.string.update_remote_warning), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error)
        }
        if (rel != null && rel.releaseNotes.isNotBlank()) {
            Text(rel.releaseNotes, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (st.phase == AppUpdatePhase.DOWNLOADING) {
            val pct = (st.progressFraction * 100f).toInt().coerceIn(0, 100)
            LinearProgressIndicator(progress = { st.progressFraction }, modifier = Modifier.fillMaxWidth())
            Text(tr(R.string.update_downloaded, pct, st.downloadedBytes / 1024, st.totalBytes / 1024), style = MaterialTheme.typography.labelSmall)
        }
        st.error?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error) }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(enabled = !busyUpdate && paired, onClick = onManualCheck) {
                Text(if (st.phase == AppUpdatePhase.CHECKING) tr(R.string.check_conn_busy) else tr(R.string.update_check))
            }
            when (st.phase) {
                AppUpdatePhase.AVAILABLE -> TextButton(onClick = { updater.downloadAvailable() }) {
                    Text(tr(R.string.update_download, rel?.versionName.orEmpty()))
                }
                AppUpdatePhase.READY_TO_INSTALL -> Button(onClick = onInstall) {
                    Text(tr(R.string.update_install, rel?.versionName.orEmpty()))
                }
                AppUpdatePhase.PERMISSION_REQUIRED -> Button(onClick = onInstall) {
                    Text(tr(R.string.update_allow_install))
                }
                AppUpdatePhase.ERROR -> {
                    TextButton(
                        enabled = paired || st.retryOperation == AppUpdateRetry.INSTALL,
                        onClick = { updater.retryFailedOperation(onInstall, onManualCheck) },
                    ) {
                        Text(tr(R.string.list_retry))
                    }
                }
                else -> Unit
            }
        }
        if (st.phase == AppUpdatePhase.ERROR && st.retryOperation == AppUpdateRetry.CHECK &&
            rel != null && st.readyApkPath != null
        ) {
            Button(onClick = onInstall) { Text(tr(R.string.update_install, rel.versionName)) }
        }
    }
}
