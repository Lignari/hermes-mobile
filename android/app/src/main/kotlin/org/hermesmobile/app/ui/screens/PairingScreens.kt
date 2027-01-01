package org.hermesmobile.app.ui.screens

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.PairingInvitation
import org.hermesmobile.app.localizedPushStatus
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.LocalAppLanguage
import org.hermesmobile.app.ui.components.LanguageFlagSelector
import org.hermesmobile.app.ui.rememberAdaptiveLayout
import org.hermesmobile.app.ui.tr

@Composable
internal fun PairingIdentityView(repository: MobileRepository) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant,
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(tr(R.string.pair_identity_title), style = MaterialTheme.typography.titleSmall)
            Text(tr(R.string.pair_identity_id, repository.pairingId), style = MaterialTheme.typography.bodySmall)
            if (repository.pairingFingerprint.isNotBlank()) {
                Text(
                    tr(R.string.pair_fingerprint, repository.pairingFingerprint),
                    modifier = Modifier.fillMaxWidth(),
                    style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                )
            }
            Text(
                tr(R.string.pair_pc_where_hint),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
internal fun RecoveryPairingSection(
    repository: MobileRepository,
    onAuthenticateForPairing: (onSuccess: () -> Unit) -> Unit = { it() },
) {
    var code by remember { mutableStateOf("") }
    val keyboard = LocalSoftwareKeyboardController.current
    Column(
        Modifier.fillMaxWidth().padding(vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            if (repository.recoveryPairingAvailable) tr(R.string.pair_recovery_new) else tr(R.string.pair_trust),
            style = MaterialTheme.typography.titleSmall,
        )
        OutlinedTextField(
            code,
            { code = it },
            label = { Text(tr(R.string.pair_new_code)) },
            modifier = Modifier.fillMaxWidth().testTag("recoveryPairingCode"),
            singleLine = true,
            enabled = !repository.busy,
            visualTransformation = PasswordVisualTransformation(),
        )
        Button(
            onClick = {
                val submitted = code
                keyboard?.hide()
                onAuthenticateForPairing {
                    repository.beginRecoveryPairing(submitted)
                    code = ""
                }
            },
            enabled = !repository.busy && code.isNotBlank(),
        ) { Text(tr(R.string.pair_begin_new)) }
        if (repository.pairingState == "pending") PairingIdentityView(repository)
    }
}

@Composable
internal fun PairingSetupScreen(
    repository: MobileRepository,
    invitation: PairingInvitation?,
    onClearInvitation: () -> Unit,
    onAuthenticateForPairing: (onSuccess: () -> Unit) -> Unit = { it() },
    appLanguage: AppLanguage = LocalAppLanguage.current,
    onSelectLanguage: (AppLanguage) -> Unit = {},
) {
    val layout = rememberAdaptiveLayout()
    if (repository.initialReadFailed) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
            Column(
                Modifier
                    .then(if (layout.centerNarrowForms) Modifier.widthIn(max = 560.dp) else Modifier)
                    .fillMaxSize()
                    .padding(24.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                LanguageFlagSelector(selectedLanguage = appLanguage, onSelect = onSelectLanguage)
                Text(tr(R.string.initial_read_failure), color = MaterialTheme.colorScheme.error)
                Button(
                    onClick = repository::retryInitialRead,
                    enabled = !repository.loading && !repository.lockedStorePending,
                    modifier = Modifier.testTag("RetryInitialRead"),
                ) { Text(tr(R.string.list_retry)) }
            }
        }
        return
    }
    var url by remember(invitation) { mutableStateOf(invitation?.endpoint ?: repository.endpoint) }
    var pin by remember(invitation) { mutableStateOf(invitation?.pin ?: "") }
    var pair by remember(invitation) { mutableStateOf(invitation?.code ?: "") }

    @Composable
    fun SubmitPairingButton() {
        Button(
            onClick = {
                val targetUrl = url
                val targetPin = pin
                val targetCode = pair
                onAuthenticateForPairing {
                    if (repository.beginPairing(targetUrl, targetPin, targetCode)) {
                        pair = ""
                        onClearInvitation()
                    }
                }
            },
            enabled = !repository.busy && !repository.loading && !repository.lockedStorePending && pair.isNotBlank(),
            modifier = Modifier.fillMaxWidth().testTag("SubmitPairingButton"),
        ) {
            Text(tr(R.string.pair_submit_btn))
        }
    }

    val formContent: @Composable () -> Unit = {
        Column(
            Modifier.fillMaxWidth().padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Image(
                painter = painterResource(R.drawable.ic_hermes_dark),
                contentDescription = "Hermes Mobile",
                modifier = Modifier.size(44.dp).clip(RoundedCornerShape(12.dp)),
                contentScale = ContentScale.Crop,
            )
            Column {
                Text("Hermes Mobile", style = MaterialTheme.typography.titleLarge)
                Text(tr(R.string.pair_subtitle), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        LanguageFlagSelector(selectedLanguage = appLanguage, onSelect = onSelectLanguage)
        if (invitation != null) {
            Text(tr(R.string.pair_invite_note))
            Surface(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
                color = MaterialTheme.colorScheme.surfaceVariant,
            ) {
                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(
                        url.ifBlank { invitation.endpoint },
                        style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    )
                    val shownPin = pin.ifBlank { invitation.pin }
                    if (shownPin.isNotBlank()) {
                        Text(
                            "TLS Pin: ${shownPin.take(26)}…",
                            style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            SubmitPairingButton()
            TextButton(onClick = { onClearInvitation(); pair = ""; pin = "" }) {
                Text(tr(R.string.pair_discard))
            }
        }
        Text(
            tr(R.string.pair_privacy),
            style = MaterialTheme.typography.bodySmall,
        )
        OutlinedTextField(
            url,
            { url = it },
            label = { Text(tr(R.string.pair_url)) },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
        )
        OutlinedTextField(
            pin,
            { pin = it },
            label = { Text(tr(R.string.pair_pin)) },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
        )
        Text(
            tr(R.string.pair_howto),
            style = MaterialTheme.typography.bodySmall,
        )
        if (repository.pairingId.isNotBlank() || repository.hasPendingDeviceKey) {
            PairingIdentityView(repository)
        }
        if (repository.hasPendingDeviceKey) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Button(
                    onClick = { onAuthenticateForPairing { repository.retryPendingTrust() } },
                    enabled = !repository.busy,
                    modifier = Modifier.weight(1f).testTag("PendingCheckApprovalButton"),
                ) {
                    Text(tr(R.string.pair_check_approval_btn))
                }
                TextButton(
                    onClick = { repository.cancelPendingPairing() },
                    enabled = !repository.busy,
                    modifier = Modifier.testTag("PendingCancelPairingButton"),
                ) {
                    Text(tr(R.string.pair_cancel_pending_btn))
                }
            }
        }
        if (repository.pairingState != "idle") {
            val localizedState = when (repository.pairingState) {
                "starting" -> tr(R.string.pair_state_starting)
                "pending" -> tr(R.string.pair_state_pending)
                "approved" -> tr(R.string.pair_state_approved)
                "rejected" -> tr(R.string.pair_state_rejected)
                "expired" -> tr(R.string.pair_state_expired)
                "interrupted" -> tr(R.string.pair_state_interrupted)
                "error" -> tr(R.string.pair_state_error)
                else -> repository.pairingState
            }
            val localizedStatusText = repository.localizedStatus(LocalAppLanguage.current)
            Text(tr(R.string.pair_state, localizedState, localizedStatusText), style = MaterialTheme.typography.bodySmall)
        }
        OutlinedTextField(
            pair,
            { pair = it },
            label = { Text(tr(R.string.pair_code)) },
            modifier = Modifier.fillMaxWidth(),
            visualTransformation = PasswordVisualTransformation(),
        )
        if (invitation == null) {
            SubmitPairingButton()
        }
        Text(localizedPushStatus(repository.pushStatusState), style = MaterialTheme.typography.bodySmall)
    }
    }
    if (layout.centerNarrowForms) {
        Box(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp),
            contentAlignment = Alignment.TopCenter,
        ) {
            Surface(
                modifier = Modifier
                    .widthIn(max = 560.dp)
                    .fillMaxWidth()
                    .testTag("TabletCenteredPairingCard"),
                shape = RoundedCornerShape(16.dp),
                tonalElevation = 2.dp,
            ) {
                formContent()
            }
        }
    } else {
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
            formContent()
        }
    }
}
