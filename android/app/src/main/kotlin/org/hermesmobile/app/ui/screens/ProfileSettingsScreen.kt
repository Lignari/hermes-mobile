package org.hermesmobile.app.ui.screens

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.VerticalDivider
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTag
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import org.hermesmobile.app.R
import org.hermesmobile.app.data.AppUpdatePhase
import org.hermesmobile.app.data.ClientDiagnostics
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.PcHealthStatus
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.VoiceProviderFailure
import org.hermesmobile.app.data.localizedLabel
import org.hermesmobile.app.localizedPushStatus
import org.hermesmobile.app.ui.AccentSelection
import org.hermesmobile.app.ui.ActiveChatAnimation
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppThemeMode
import org.hermesmobile.app.ui.BackgroundSyncPolicy
import org.hermesmobile.app.ui.CustomAccentColor
import org.hermesmobile.app.ui.LocalAppLanguage
import org.hermesmobile.app.ui.SafeClipboard
import org.hermesmobile.app.ui.components.ActiveChatAccentSelector
import org.hermesmobile.app.ui.components.AppUpdateSettingsSection
import org.hermesmobile.app.ui.components.AutoDismissErrorBanner
import org.hermesmobile.app.ui.components.CollapsibleSettingsCard
import org.hermesmobile.app.ui.components.LanguageFlagSelector
import org.hermesmobile.app.ui.rememberAdaptiveLayout
import org.hermesmobile.app.ui.tr

/** Toggle one item of an "allowed" list; a full selection collapses back to `null` (= no filter). */
internal fun toggleAllowed(current: List<String>?, all: List<String>, item: String, checked: Boolean): List<String>? {
    val base = (current ?: all).toMutableList()
    if (checked) {
        if (item !in base) base += item
    } else {
        base.remove(item)
    }
    return if (all.isNotEmpty() && base.toSet() == all.toSet()) null else base
}

@Composable
private fun syncPolicyLabel(policy: BackgroundSyncPolicy): String = when (policy) {
    BackgroundSyncPolicy.OFF -> tr(R.string.sync_off)
    BackgroundSyncPolicy.PINNED -> tr(R.string.sync_pinned)
    BackgroundSyncPolicy.PINNED_PLUS_5 -> tr(R.string.sync_pinned_plus5)
}

@Composable
private fun SyncPolicySelector(
    label: String,
    tagPrefix: String,
    selected: BackgroundSyncPolicy,
    onSelect: (BackgroundSyncPolicy) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, style = MaterialTheme.typography.labelLarge)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            BackgroundSyncPolicy.entries.forEach { policy ->
                FilterChip(
                    selected = policy == selected,
                    onClick = { onSelect(policy) },
                    label = { Text(syncPolicyLabel(policy), maxLines = 1) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("${tagPrefix}_${policy.wire}"),
                )
            }
        }
    }
}

@Composable
private fun CheckboxRow(tag: String, label: String, checked: Boolean, enabled: Boolean = true, onChange: (Boolean) -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChange)
            .testTag(tag),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        // Square Material checkbox (never a radio circle); the row owns the click.
        Checkbox(checked = checked, enabled = enabled, onCheckedChange = null)
        Text(label, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
internal fun PushFilterControls(
    state: ProfileReadState,
    onScope: (String) -> Unit,
    onProfiles: (List<String>?) -> Unit,
    onProjects: (List<String>?) -> Unit,
    onReload: () -> Unit,
    onLoadAllProjects: () -> Unit,
) {
    val push = state.pushPreferences
    val editable = push.loaded && !push.loading
    val allProfileRefs = state.catalog.map { it.ref }
    val allProjects = remember(state.inventory) {
        state.inventory.values.flatMap { inv -> inv.rows.mapNotNull { it.projectName() } }.distinct().sorted()
    }
    if (!push.loaded && !push.loading) {
        TextButton(onClick = onReload, modifier = Modifier.testTag("RetryPushPreferences")) {
            Text(tr(R.string.list_retry))
        }
    }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        listOf(
            "all" to tr(R.string.push_scope_all),
            "pinned" to tr(R.string.push_scope_pinned),
            "recent_24h" to tr(R.string.push_scope_recent),
        ).forEach { (wire, label) ->
            FilterChip(
                selected = push.scope == wire,
                enabled = editable,
                onClick = { onScope(wire) },
                label = { Text(label, maxLines = 1) },
                modifier = Modifier.heightIn(min = 48.dp).testTag("PushScope_$wire"),
            )
        }
    }
    if (allProfileRefs.isNotEmpty()) {
        Text(tr(R.string.push_profiles), style = MaterialTheme.typography.titleSmall)
        state.catalog.forEach { profile ->
            CheckboxRow(
                tag = "PushProfile_${profile.ref}",
                label = profile.label,
                checked = push.allowedProfiles?.contains(profile.ref) ?: true,
                enabled = editable,
            ) { checked ->
                onProfiles(toggleAllowed(push.allowedProfiles, allProfileRefs, profile.ref, checked))
            }
        }
    }
    if (allProjects.isNotEmpty() || !state.canLimitPushProjects) {
        Text(tr(R.string.push_projects), style = MaterialTheme.typography.titleSmall)
        if (!state.canLimitPushProjects) {
            Text(tr(R.string.push_partial_projects), style = MaterialTheme.typography.bodySmall)
            if (state.failedProfiles.isNotEmpty() || state.inventory.values.any { it.cursor != null }) {
                TextButton(
                    onClick = onLoadAllProjects,
                    enabled = !state.loading && editable,
                    modifier = Modifier.testTag("LoadPushProjects"),
                ) { Text(tr(R.string.push_load_projects)) }
            }
        }
        allProjects.forEach { project ->
            CheckboxRow(
                tag = "PushProject_$project",
                label = project,
                checked = push.allowedProjects?.contains(project) ?: true,
                enabled = editable && state.canLimitPushProjects,
            ) { checked ->
                onProjects(toggleAllowed(push.allowedProjects, allProjects, project, checked))
            }
        }
    }
}

@Composable
internal fun ProfileSettingsScreen(
    repository: MobileRepository,
    light: Boolean,
    onBack: () -> Unit,
    onRequestPush: () -> Unit,
    onInstallUpdate: () -> Unit,
    onManualUpdateCheck: (() -> Unit)? = null,
    onAuthenticateForPairing: ((() -> Unit) -> Unit) = { it() },
    localVadEnabled: Boolean = true,
    onToggleLocalVad: () -> Unit = {},
    backgroundFgsEnabled: Boolean = false,
    onToggleBackgroundFgs: () -> Unit = {},
    themeMode: AppThemeMode = AppThemeMode.DARK,
    onSelectThemeMode: (AppThemeMode) -> Unit = {},
    accentSelection: AccentSelection = AccentSelection.Preset(org.hermesmobile.app.ui.ActiveChatAccent.NEON_BLUE),
    customSlots: List<CustomAccentColor?> = listOf(null, null, null),
    onSelectAccentSelection: (AccentSelection) -> Unit = {},
    onSaveCustomAccent: (Int, CustomAccentColor) -> Unit = { _, _ -> },
    onDeleteCustomAccent: (Int) -> Unit = {},
    activeAnimation: ActiveChatAnimation = ActiveChatAnimation.COMET,
    onSelectAnimation: (ActiveChatAnimation) -> Unit = {},
    appLanguage: AppLanguage = AppLanguage.EN_UK,
    onSelectLanguage: (AppLanguage) -> Unit = {},
    backgroundSyncEnabled: Boolean = true,
    onBackgroundSyncEnabledChange: (Boolean) -> Unit = {},
    wifiSyncPolicy: BackgroundSyncPolicy = BackgroundSyncPolicy.PINNED_PLUS_5,
    onWifiSyncPolicyChange: (BackgroundSyncPolicy) -> Unit = {},
    cellularSyncPolicy: BackgroundSyncPolicy = BackgroundSyncPolicy.PINNED,
    onCellularSyncPolicyChange: (BackgroundSyncPolicy) -> Unit = {},
    screenPrivacyEnabled: Boolean = true,
    onScreenPrivacyEnabledChange: (Boolean) -> Unit = {},
    backgroundNotificationsEnabled: Boolean = true,
    onBackgroundNotificationsEnabledChange: (Boolean) -> Unit = {},
    onOpenBatterySettings: () -> Unit = {},
    onRequireDangerAuth: (title: String, subtitle: String, cancelledMessage: String, onSuccess: () -> Unit, onCancelled: (String) -> Unit) -> Unit = { _, _, _, ok, _ -> ok() },
    privateProfiles: Set<String> = emptySet(),
    onTogglePrivateProfile: (String, Boolean) -> Unit = { _, _ -> },
    onLockNow: () -> Unit = {},
    onLoadAllPushProjects: () -> Unit = {},
) {
    val profileState = repository.profileReads.state
    val context = LocalContext.current
    val colors = MaterialTheme.colorScheme
    val pkgInfo = remember(context) {
        runCatching { context.packageManager.getPackageInfo(context.packageName, 0) }.getOrNull()
    }
    val versionName = pkgInfo?.versionName ?: "?"
    val versionCode = pkgInfo?.longVersionCode ?: 0L
    val versionInfo = if (pkgInfo != null) tr(R.string.about_version, versionName, versionCode) else "Hermes Mobile"
    var confirmForget by remember { mutableStateOf(false) }
    var dangerAuthNotice by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        repository.profileReads.refreshVoiceProviders()
        repository.profileReads.refreshPushPreferences()
        repository.profileReads.refreshPcHealth()
    }
    val statusText = when {
        profileState.networkError != null -> profileState.networkError
        profileState.writesEnabled -> tr(R.string.settings_status_multi)
        profileState.catalogUnavailable -> tr(R.string.settings_status_nopc)
        else -> tr(R.string.settings_status_active)
    }
    val push = profileState.pushPreferences
    val pushScopeLabel = when (push.scope) {
        "pinned" -> tr(R.string.push_scope_pinned)
        "recent_24h" -> tr(R.string.push_scope_recent)
        else -> tr(R.string.push_scope_all)
    }
    val vp = profileState.voiceProviders
    val voicePill = when {
        vp.sttProvider == "elevenlabs" && vp.ttsProvider == "elevenlabs" -> "ElevenLabs"
        vp.sttProvider == "elevenlabs" || vp.ttsProvider == "elevenlabs" -> tr(R.string.voice_mixed)
        else -> tr(R.string.voice_local_pc)
    }
    val themeSummary = if (themeMode == AppThemeMode.LIGHT) tr(R.string.theme_light) else tr(R.string.theme_dark)
    val layout = rememberAdaptiveLayout()
    val privacySummary = if (repository.hardwareKeyProtected) tr(R.string.bank_mode_hw_badge) else tr(R.string.bank_mode_active_badge)

    val languagesBody: @Composable () -> Unit = {
        LanguageFlagSelector(selectedLanguage = appLanguage, onSelect = onSelectLanguage)
    }
    val appearanceBody: @Composable () -> Unit = {
        Text(tr(R.string.theme_title), style = MaterialTheme.typography.titleSmall)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            AppThemeMode.entries.forEach { mode ->
                FilterChip(
                    selected = themeMode == mode,
                    onClick = { onSelectThemeMode(mode) },
                    label = {
                        Text(
                            when (mode) {
                                AppThemeMode.DARK -> tr(R.string.theme_dark)
                                AppThemeMode.LIGHT -> tr(R.string.theme_light)
                            },
                        )
                    },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("ThemeMode_${mode.wire}"),
                )
            }
        }
        Text(tr(R.string.accent_title), style = MaterialTheme.typography.titleSmall)
        ActiveChatAccentSelector(
            selection = accentSelection,
            customSlots = customSlots,
            selectedAnimation = activeAnimation,
            light = light,
            onSelectSelection = onSelectAccentSelection,
            onSaveCustom = onSaveCustomAccent,
            onDeleteCustom = onDeleteCustomAccent,
            onSelectAnimation = onSelectAnimation,
        )
    }
    val pushBody: @Composable () -> Unit = {
        PushFilterControls(
            state = profileState,
            onScope = { repository.profileReads.updatePushPreferences(scope = it) },
            onProfiles = { repository.profileReads.updatePushPreferences(allowedProfiles = it) },
            onProjects = { repository.profileReads.updatePushPreferences(allowedProjects = it) },
            onReload = repository.profileReads::refreshPushPreferences,
            onLoadAllProjects = onLoadAllPushProjects,
        )
        AutoDismissErrorBanner(
            message = push.error,
            onDismiss = repository.profileReads::clearPushError,
            tag = "PushErrorBanner",
        )
        CheckboxRow(
            tag = "BackgroundNotificationsToggle",
            label = tr(R.string.push_bg_channel),
            checked = backgroundNotificationsEnabled,
            onChange = onBackgroundNotificationsEnabledChange,
        )
        Text(
            tr(R.string.push_bg_channel_desc),
            style = MaterialTheme.typography.labelSmall,
            color = colors.onSurfaceVariant,
        )
        if (backgroundNotificationsEnabled) {
            fun readBatteryUnrestricted(): Boolean = runCatching {
                context.getSystemService(android.os.PowerManager::class.java)
                    .isIgnoringBatteryOptimizations(context.packageName)
            }.getOrDefault(true)
            var batteryUnrestricted by remember(context) { mutableStateOf(readBatteryUnrestricted()) }
            val lifecycleOwner = context as? androidx.lifecycle.LifecycleOwner
            androidx.compose.runtime.DisposableEffect(lifecycleOwner, context) {
                val obs = androidx.lifecycle.LifecycleEventObserver { _, event ->
                    if (event == androidx.lifecycle.Lifecycle.Event.ON_RESUME) {
                        batteryUnrestricted = readBatteryUnrestricted()
                    }
                }
                lifecycleOwner?.lifecycle?.addObserver(obs)
                onDispose { lifecycleOwner?.lifecycle?.removeObserver(obs) }
            }
            if (batteryUnrestricted) {
                Text(
                    tr(R.string.push_battery_ok),
                    modifier = Modifier.testTag("BatteryOkText"),
                    style = MaterialTheme.typography.labelSmall,
                    color = if (light) Color(0xFF147A3A) else Color(0xFF60D990),
                )
            } else {
                TextButton(
                    onClick = onOpenBatterySettings,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("BatteryOptimizationButton"),
                ) { Text(tr(R.string.push_battery_btn)) }
            }
        }
        TextButton(onClick = onRequestPush, modifier = Modifier.heightIn(min = 48.dp)) {
            Text("${tr(R.string.push_system_permission)}: ${localizedPushStatus(repository.pushStatusState)}")
        }
    }
    val syncBody: @Composable () -> Unit = {
        SyncPolicySelector(tr(R.string.sync_wifi), "SyncWifi", wifiSyncPolicy, onWifiSyncPolicyChange)
        SyncPolicySelector(tr(R.string.sync_cellular), "SyncCellular", cellularSyncPolicy, onCellularSyncPolicyChange)
    }
    val voiceBody: @Composable () -> Unit = {
        VoiceSettingsContent(repository, localVadEnabled, onToggleLocalVad, backgroundFgsEnabled, onToggleBackgroundFgs)
    }
    val connectionBody: @Composable () -> Unit = {
        Text(repository.endpoint.ifBlank { tr(R.string.settings_no_endpoint) }, style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
        Text(statusText, style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
        TextButton(
            onClick = repository::checkConnection,
            enabled = !profileState.checkingConnection && !repository.busy,
            modifier = Modifier.heightIn(min = 48.dp).testTag("SettingsCheckConnectionButton"),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (profileState.checkingConnection) {
                    CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp)
                    Text(tr(R.string.check_conn_busy))
                } else {
                    Text(tr(R.string.chat_menu_check))
                }
            }
        }
        if (!profileState.checkingConnection && profileState.connectionCheckOk != null) {
            val ok = profileState.connectionCheckOk == true
            val stamp = profileState.connectionCheckTime.orEmpty()
            val msg = if (ok) {
                tr(R.string.check_conn_ok, profileState.connectionCheckLatencyMs ?: 1L, stamp)
            } else {
                tr(R.string.check_conn_fail, profileState.connectionCheckError ?: tr(R.string.settings_status_nopc), stamp)
            }
            Text(
                msg,
                modifier = Modifier.testTag("SettingsConnectionCheckResult"),
                style = MaterialTheme.typography.labelSmall,
                color = if (ok) (if (light) Color(0xFF147A3A) else Color(0xFF60D990)) else colors.error,
            )
        }
        PcHealthCard(
            health = profileState.pcHealth,
            light = light,
            onRefresh = repository.profileReads::refreshPcHealth,
        )
        if (repository.recoveryPairingAvailable || repository.trustMigrationAvailable) {
            RecoveryPairingSection(repository, onAuthenticateForPairing = onAuthenticateForPairing)
        }
        repository.appUpdater?.let { updater ->
            AppUpdateSettingsSection(
                updater = updater,
                paired = repository.paired,
                onInstall = onInstallUpdate,
                onManualCheck = onManualUpdateCheck ?: { updater.checkForUpdate(autoDownload = false, force = true) },
            )
        }
        Column(Modifier.fillMaxWidth().testTag("AboutAppSection"), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(tr(R.string.about_title), style = MaterialTheme.typography.titleSmall)
            Text("Hermes Mobile", style = MaterialTheme.typography.bodySmall)
            Text(versionInfo, style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
            val otaPhase = when (repository.appUpdater?.state?.phase) {
                AppUpdatePhase.IDLE -> tr(R.string.ota_phase_idle)
                AppUpdatePhase.CHECKING -> tr(R.string.ota_phase_checking)
                AppUpdatePhase.UNCONFIGURED -> tr(R.string.ota_phase_unconfigured)
                AppUpdatePhase.UP_TO_DATE -> tr(R.string.ota_phase_up_to_date)
                AppUpdatePhase.AVAILABLE -> tr(R.string.ota_phase_available)
                AppUpdatePhase.DOWNLOADING -> tr(R.string.ota_phase_downloading)
                AppUpdatePhase.READY_TO_INSTALL -> tr(R.string.ota_phase_ready_to_install)
                AppUpdatePhase.PERMISSION_REQUIRED -> tr(R.string.ota_phase_permission_required)
                AppUpdatePhase.ERROR -> tr(R.string.ota_phase_error)
                null -> tr(R.string.about_ota_local)
            }
            Text(tr(R.string.about_ota, otaPhase), style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
        }
    }
    val developerBody: @Composable () -> Unit = {
        DeveloperOptionsContent(repository)
    }
    val privacyBody: @Composable () -> Unit = {
        Text(
            if (repository.hardwareKeyProtected) {
                tr(R.string.bank_mode_hw_active_desc)
            } else {
                tr(R.string.bank_mode_hw_upgrade_desc)
            },
            style = MaterialTheme.typography.bodySmall,
            color = if (repository.hardwareKeyProtected) {
                if (light) Color(0xFF147A3A) else Color(0xFF60D990)
            } else {
                colors.onSurfaceVariant
            },
        )
        Text(
            tr(R.string.bank_mode_protections_summary),
            style = MaterialTheme.typography.labelSmall,
            color = colors.onSurfaceVariant,
        )
        if (repository.bankModeEnabled) {
            OutlinedButton(
                onClick = onLockNow,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("BankLockNowButton"),
            ) {
                Text(tr(R.string.bank_mode_lock_now))
            }
        }
        if (profileState.catalog.isNotEmpty()) {
            HorizontalDivider(color = colors.outlineVariant)
            Text(tr(R.string.private_profiles_title), style = MaterialTheme.typography.titleSmall)
            Text(
                tr(R.string.private_profiles_desc),
                style = MaterialTheme.typography.labelSmall,
                color = colors.onSurfaceVariant,
            )
            profileState.catalog.forEach { profile ->
                CheckboxRow(
                    tag = "PrivateProfile_${profile.ref}",
                    label = profile.label,
                    checked = profile.ref in privateProfiles,
                ) { checked ->
                    onTogglePrivateProfile(profile.ref, checked)
                }
            }
        }
    }
    val dangerBody: @Composable () -> Unit = {
        Column(Modifier.fillMaxWidth().testTag("DangerZone")) {
            Text(
                tr(R.string.settings_danger).uppercase(java.util.Locale.ROOT),
                style = MaterialTheme.typography.labelLarge,
                color = colors.error,
                modifier = Modifier.padding(bottom = 4.dp),
            )
            HorizontalDivider(color = colors.error.copy(alpha = 0.5f))
            AutoDismissErrorBanner(
                message = dangerAuthNotice,
                onDismiss = { dangerAuthNotice = null },
                tag = "DangerAuthBanner",
            )
            TextButton(
                onClick = { confirmForget = true },
                enabled = !repository.busy,
                modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp).testTag("DangerDeleteButton"),
            ) {
                Text(tr(R.string.danger_delete), color = colors.error, modifier = Modifier.fillMaxWidth())
            }
        }
    }

    val stackedSettingsContent: @Composable (Modifier) -> Unit = { columnModifier ->
        Column(columnModifier) {
            Row(
                Modifier.fillMaxWidth().padding(bottom = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                val backLabel = tr(R.string.settings_back)
                IconButton(
                    onClick = onBack,
                    modifier = Modifier.size(48.dp).semantics { testTag = "SettingsBackButton"; contentDescription = backLabel },
                ) {
                    Text("←", style = MaterialTheme.typography.titleLarge, color = colors.onSurface)
                }
                Text(tr(R.string.settings_title), style = MaterialTheme.typography.headlineSmall)
            }
            CollapsibleSettingsCard(id = "languages", title = tr(R.string.lang_section_title), summary = appLanguage.nativeName) {
                languagesBody()
            }
            CollapsibleSettingsCard(id = "appearance", title = tr(R.string.settings_appearance), summary = themeSummary) {
                appearanceBody()
            }
            CollapsibleSettingsCard(
                id = "push",
                title = tr(R.string.settings_push),
                summary = pushScopeLabel + if (push.enabled) "" else " · ${tr(R.string.sync_off)}",
                initiallyExpanded = false,
                switchChecked = push.enabled,
                switchEnabled = push.loaded && !push.loading,
                onSwitchChange = { repository.profileReads.updatePushPreferences(enabled = it) },
            ) {
                pushBody()
            }
            CollapsibleSettingsCard(
                id = "sync",
                title = tr(R.string.settings_sync),
                summary = "Wi-Fi: ${syncPolicyLabel(wifiSyncPolicy)} · 5G: ${syncPolicyLabel(cellularSyncPolicy)}",
                initiallyExpanded = false,
                switchChecked = backgroundSyncEnabled,
                onSwitchChange = onBackgroundSyncEnabledChange,
            ) {
                syncBody()
            }
            CollapsibleSettingsCard(
                id = "voice",
                title = tr(R.string.settings_voice),
                summary = voicePill,
                initiallyExpanded = false,
            ) {
                voiceBody()
            }
            CollapsibleSettingsCard(
                id = "connection",
                title = tr(R.string.settings_connection),
                summary = "● v$versionName",
            ) {
                connectionBody()
            }
            CollapsibleSettingsCard(
                id = "developer",
                title = "</> " + tr(R.string.settings_developer),
                initiallyExpanded = false,
            ) {
                developerBody()
            }
            CollapsibleSettingsCard(
                id = "privacy",
                title = tr(R.string.bank_mode_section_title),
                summary = privacySummary,
                initiallyExpanded = false,
            ) {
                privacyBody()
            }
            Box(Modifier.fillMaxWidth().padding(top = 20.dp)) {
                dangerBody()
            }
        }
    }

    BackHandler { onBack() }
    if (layout.useTwoPaneSettings) {
        var selectedCategory by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("languages") }
        val pushSummary = pushScopeLabel + if (push.enabled) "" else " · ${tr(R.string.sync_off)}"
        val syncSummary = "Wi-Fi: ${syncPolicyLabel(wifiSyncPolicy)} · 5G: ${syncPolicyLabel(cellularSyncPolicy)}"
        val categories = listOf(
            Triple("languages", tr(R.string.lang_section_title), appLanguage.nativeName),
            Triple("appearance", tr(R.string.settings_appearance), themeSummary),
            Triple("push", tr(R.string.settings_push), pushSummary),
            Triple("sync", tr(R.string.settings_sync), syncSummary),
            Triple("voice", tr(R.string.settings_voice), voicePill),
            Triple("connection", tr(R.string.settings_connection), "● v$versionName"),
            Triple("privacy", tr(R.string.bank_mode_section_title), privacySummary),
            Triple("developer", "</> " + tr(R.string.settings_developer), ""),
            Triple("danger", tr(R.string.settings_danger), ""),
        )
        Row(
            Modifier
                .fillMaxSize()
                .background(colors.background)
                .testTag("ProfileSettingsScreen"),
        ) {
            Row(Modifier.fillMaxSize().testTag("TabletSettingsSplitView")) {
                Column(
                    Modifier
                        .width(280.dp)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState())
                        .padding(horizontal = 12.dp, vertical = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(bottom = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        val backLabel = tr(R.string.settings_back)
                        IconButton(
                            onClick = onBack,
                            modifier = Modifier.size(48.dp).semantics { testTag = "SettingsBackButton"; contentDescription = backLabel },
                        ) {
                            Text("←", style = MaterialTheme.typography.titleLarge, color = colors.onSurface)
                        }
                        Text(tr(R.string.settings_title), style = MaterialTheme.typography.headlineSmall)
                    }
                    categories.forEach { (id, title, summary) ->
                        val isSelected = selectedCategory == id
                        val isDanger = id == "danger"
                        val bg = when {
                            isSelected && isDanger -> colors.errorContainer.copy(alpha = 0.35f)
                            isSelected -> colors.primaryContainer.copy(alpha = 0.55f)
                            else -> Color.Transparent
                        }
                        Column(
                            Modifier
                                .fillMaxWidth()
                                .heightIn(min = 56.dp)
                                .clip(RoundedCornerShape(12.dp))
                                .background(bg)
                                .clickable { selectedCategory = id }
                                .padding(horizontal = 12.dp, vertical = 10.dp)
                                .testTag("TabletSettingsNav_$id"),
                            verticalArrangement = Arrangement.Center,
                        ) {
                            Text(
                                title,
                                style = MaterialTheme.typography.titleSmall,
                                color = if (isDanger) colors.error else colors.onSurface,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            if (summary.isNotBlank()) {
                                Text(
                                    summary,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }
                }
                VerticalDivider()
                Box(
                    Modifier
                        .weight(1f)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState()),
                    contentAlignment = Alignment.TopCenter,
                ) {
                    Column(
                        Modifier
                            .widthIn(max = 720.dp)
                            .fillMaxWidth()
                            .padding(24.dp)
                            .testTag("TabletSettingsDetailPane"),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        val activeCat = categories.firstOrNull { it.first == selectedCategory } ?: categories.first()
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                activeCat.second,
                                style = MaterialTheme.typography.headlineSmall,
                                color = if (activeCat.first == "danger") colors.error else colors.onSurface,
                            )
                            when (selectedCategory) {
                                "push" -> Switch(
                                    checked = push.enabled,
                                    enabled = push.loaded && !push.loading,
                                    onCheckedChange = { repository.profileReads.updatePushPreferences(enabled = it) },
                                    modifier = Modifier.testTag("SettingsCardSwitch_push"),
                                )
                                "sync" -> Switch(
                                    checked = backgroundSyncEnabled,
                                    onCheckedChange = onBackgroundSyncEnabledChange,
                                    modifier = Modifier.testTag("SettingsCardSwitch_sync"),
                                )
                            }
                        }
                        Surface(
                            shape = RoundedCornerShape(16.dp),
                            tonalElevation = 1.dp,
                            color = colors.surfaceVariant.copy(alpha = 0.35f),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(
                                Modifier.fillMaxWidth().padding(20.dp),
                                verticalArrangement = Arrangement.spacedBy(12.dp),
                            ) {
                                when (selectedCategory) {
                                    "languages" -> languagesBody()
                                    "appearance" -> appearanceBody()
                                    "push" -> pushBody()
                                    "sync" -> syncBody()
                                    "voice" -> voiceBody()
                                    "connection" -> connectionBody()
                                    "privacy" -> privacyBody()
                                    "developer" -> developerBody()
                                    "danger" -> dangerBody()
                                }
                            }
                        }
                    }
                }
            }
        }
    } else if (layout.centerNarrowForms) {
        Box(
            Modifier
                .fillMaxSize()
                .background(colors.background)
                .verticalScroll(rememberScrollState())
                .testTag("ProfileSettingsScreen"),
            contentAlignment = Alignment.TopCenter,
        ) {
            stackedSettingsContent(
                Modifier
                    .widthIn(max = 680.dp)
                    .fillMaxWidth()
                    .padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 20.dp)
                    .testTag("TabletMediumSettingsContainer"),
            )
        }
    } else {
        stackedSettingsContent(
            Modifier
                .fillMaxSize()
                .background(colors.background)
                .verticalScroll(rememberScrollState())
                .padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 20.dp)
                .testTag("ProfileSettingsScreen"),
        )
    }
    if (confirmForget) {
        val authTitle = tr(R.string.danger_auth_title)
        val authSubtitle = tr(R.string.danger_auth_subtitle)
        val authCancelled = tr(R.string.danger_auth_cancelled)
        AlertDialog(
            onDismissRequest = { confirmForget = false },
            title = { Text(tr(R.string.danger_confirm_title)) },
            text = { Text(tr(R.string.danger_confirm_text)) },
            dismissButton = {
                TextButton(
                    onClick = { confirmForget = false },
                    modifier = Modifier.testTag("DangerConfirmCancel"),
                ) { Text(tr(R.string.danger_keep)) }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmForget = false
                        onRequireDangerAuth(
                            authTitle,
                            authSubtitle,
                            authCancelled,
                            { repository.logout() },
                            { msg -> dangerAuthNotice = msg },
                        )
                    },
                    enabled = !repository.busy,
                    modifier = Modifier.testTag("DangerConfirmOk"),
                ) {
                    Text(tr(R.string.danger_confirm_ok), color = colors.error)
                }
            },
        )
    }
}

@Composable
private fun DeveloperOptionsContent(repository: MobileRepository) {
    val colors = MaterialTheme.colorScheme
    val profileState = repository.profileReads.state
    val language = LocalAppLanguage.current
    Text(tr(R.string.dev_test_push), style = MaterialTheme.typography.titleSmall)
    TextButton(
        onClick = repository.profileReads::sendTestPush,
        enabled = !profileState.pushTesting && !repository.busy,
        modifier = Modifier.heightIn(min = 48.dp).testTag("DevTestPushButton"),
    ) {
        Text(if (profileState.pushTesting) tr(R.string.status_sending) else tr(R.string.dev_push_send))
    }
    profileState.pushTestStatus?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant) }
    HorizontalDivider(color = colors.outline)
    Text(tr(R.string.dev_diagnostics), style = MaterialTheme.typography.titleSmall)
    val lastDiag by ClientDiagnostics.lastDiagnostic.collectAsStateWithLifecycle()
    val context = LocalContext.current
    var copiedCid by remember(lastDiag?.correlationId) { mutableStateOf(false) }
    val diag = lastDiag
    if (diag == null) {
        Text(tr(R.string.dev_no_errors), style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
    } else {
        Text(tr(R.string.dev_last_error, diag.category.localizedLabel(language)), style = MaterialTheme.typography.bodySmall)
        Text(diag.message, style = MaterialTheme.typography.bodySmall, color = colors.error)
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
            Text(tr(R.string.dev_correlation, diag.correlationId), style = MaterialTheme.typography.labelSmall, modifier = Modifier.weight(1f))
            TextButton(
                onClick = {
                    SafeClipboard.copySensitive(context, "correlation_id", diag.correlationId)
                    copiedCid = true
                },
                modifier = Modifier.heightIn(min = 48.dp).testTag("CopyCorrelationIdButton"),
            ) {
                Text(if (copiedCid) tr(R.string.dev_copied_id) else tr(R.string.dev_copy_id))
            }
        }
    }
    HorizontalDivider(color = colors.outline)
    Text(tr(R.string.dev_metrics), style = MaterialTheme.typography.titleSmall)
    val samples by ClientDiagnostics.samples.collectAsStateWithLifecycle()
    Text(
        tr(R.string.dev_metrics_note),
        style = MaterialTheme.typography.labelSmall,
        color = colors.onSurfaceVariant,
    )
    if (samples.isEmpty()) Text(tr(R.string.dev_no_samples), style = MaterialTheme.typography.labelSmall)
    samples.groupBy { it.stage }.forEach { (stage, values) ->
        Text(tr(R.string.dev_samples_line, stage.name, values.size, values.last().elapsedMs), style = MaterialTheme.typography.labelSmall)
    }
    var copiedReport by remember(lastDiag?.correlationId, samples.size) { mutableStateOf(false) }
    OutlinedButton(
        onClick = {
            val pkg = runCatching { context.packageManager.getPackageInfo(context.packageName, 0) }.getOrNull()
            val vName = pkg?.versionName?.takeIf { it.isNotBlank() } ?: "unavailable"
            val vCode = pkg?.longVersionCode ?: 0L
            val report = ClientDiagnostics.buildRedactedReport(
                appVersionName = vName,
                appVersionCode = vCode,
                androidRelease = android.os.Build.VERSION.RELEASE ?: "unknown",
                androidSdkInt = android.os.Build.VERSION.SDK_INT,
                paired = repository.paired,
                multiProfileEnabled = profileState.enabled,
                writesEnabled = profileState.writesEnabled,
                sttProvider = profileState.voiceProviders.sttProvider,
                ttsProvider = profileState.voiceProviders.ttsProvider,
                queuedCount = profileState.queued.size,
            )
            SafeClipboard.copySensitive(context, "hermes_diagnostic_report", report)
            copiedReport = true
        },
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("CopyDiagnosticsReportButton"),
    ) {
        Text(if (copiedReport) tr(R.string.dev_copied_report) else tr(R.string.dev_copy_report))
    }
    Text(
        tr(R.string.dev_copy_report_hint),
        style = MaterialTheme.typography.labelSmall,
        color = colors.onSurfaceVariant,
    )
    TextButton(onClick = ClientDiagnostics::clear, modifier = Modifier.heightIn(min = 48.dp)) { Text(tr(R.string.dev_clear_metrics)) }
}

@Composable
internal fun voiceProviderErrorText(failure: VoiceProviderFailure): String = when (failure) {
    VoiceProviderFailure.Read -> tr(R.string.voice_provider_read_error)
    is VoiceProviderFailure.Write -> when (val status = failure.httpStatus) {
        409 -> tr(R.string.voice_provider_missing_key)
        null -> tr(R.string.voice_provider_write_error)
        else -> tr(R.string.voice_provider_http_error, status)
    }
}

@Composable
private fun VoiceSettingsContent(
    repository: MobileRepository,
    localVadEnabled: Boolean,
    onToggleLocalVad: () -> Unit,
    backgroundFgsEnabled: Boolean,
    onToggleBackgroundFgs: () -> Unit,
) {
    val vp = repository.profileReads.state.voiceProviders
    var pendingCloudSwitch by remember { mutableStateOf<String?>(null) }
    pendingCloudSwitch?.let { target ->
        AlertDialog(
            onDismissRequest = { pendingCloudSwitch = null },
            title = { Text(tr(R.string.voice_cloud_confirm_title)) },
            text = { Text(tr(R.string.voice_cloud_confirm_body)) },
            confirmButton = {
                TextButton(
                    onClick = {
                        pendingCloudSwitch = null
                        if (target == "stt") {
                            repository.profileReads.updateVoiceProviders(sttProvider = "elevenlabs")
                        } else {
                            repository.profileReads.updateVoiceProviders(ttsProvider = "elevenlabs")
                        }
                    },
                ) { Text(tr(R.string.voice_cloud_confirm_ok)) }
            },
            dismissButton = {
                TextButton(onClick = { pendingCloudSwitch = null }) { Text(tr(R.string.voice_cloud_confirm_cancel)) }
            },
        )
    }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            tr(R.string.voice_desc),
            style = MaterialTheme.typography.bodySmall,
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("STT:", Modifier.align(Alignment.CenterVertically), style = MaterialTheme.typography.labelMedium)
            FilterChip(
                selected = vp.sttProvider == "local",
                onClick = { repository.profileReads.updateVoiceProviders(sttProvider = "local") },
                enabled = !vp.loading,
                label = { Text("VoiceStudio PC") },
                modifier = Modifier.heightIn(min = 48.dp),
            )
            FilterChip(
                selected = vp.sttProvider == "elevenlabs",
                onClick = {
                    if (vp.sttProvider != "elevenlabs") pendingCloudSwitch = "stt"
                },
                enabled = !vp.loading && vp.elevenlabsConfigured,
                label = { Text("ElevenLabs") },
                modifier = Modifier.heightIn(min = 48.dp),
            )
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("TTS:", Modifier.align(Alignment.CenterVertically), style = MaterialTheme.typography.labelMedium)
            FilterChip(
                selected = vp.ttsProvider == "local",
                onClick = { repository.profileReads.updateVoiceProviders(ttsProvider = "local") },
                enabled = !vp.loading,
                label = { Text("VoiceStudio PC") },
                modifier = Modifier.heightIn(min = 48.dp),
            )
            FilterChip(
                selected = vp.ttsProvider == "elevenlabs",
                onClick = {
                    if (vp.ttsProvider != "elevenlabs") pendingCloudSwitch = "tts"
                },
                enabled = !vp.loading && vp.elevenlabsConfigured,
                label = { Text("ElevenLabs") },
                modifier = Modifier.heightIn(min = 48.dp),
            )
        }
        if (vp.loaded && !vp.localAvailable) {
            Text(
                tr(R.string.voice_local_unconfigured),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.error,
            )
        }
        if (!vp.elevenlabsConfigured) {
            Text(
                tr(R.string.voice_eleven_off),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            Text(tr(R.string.voice_cloud_confirm_body), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        AutoDismissErrorBanner(
            message = vp.error?.let { voiceProviderErrorText(it) },
            onDismiss = repository.profileReads::clearVoiceError,
            tag = "VoiceErrorBanner",
        )
        Text(tr(R.string.voice_live_title), style = MaterialTheme.typography.labelMedium)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FilterChip(
                selected = localVadEnabled,
                onClick = onToggleLocalVad,
                label = { Text(tr(R.string.voice_vad_chip)) },
                modifier = Modifier.heightIn(min = 48.dp),
            )
            FilterChip(
                selected = backgroundFgsEnabled,
                onClick = onToggleBackgroundFgs,
                label = { Text(tr(R.string.voice_fgs_chip)) },
                modifier = Modifier.heightIn(min = 48.dp),
            )
        }
        Text(
            tr(R.string.voice_vad_footer),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        TextButton(
            enabled = !vp.loading,
            onClick = repository.profileReads::refreshVoiceProviders,
            modifier = Modifier.heightIn(min = 48.dp),
        ) {
            Text(tr(R.string.voice_refresh_engines))
        }
    }
}

internal fun formatPcUptime(uptimeSeconds: Long): String {
    val totalMin = (uptimeSeconds / 60L).coerceAtLeast(0L)
    val days = totalMin / (60L * 24L)
    val hours = (totalMin % (60L * 24L)) / 60L
    val mins = totalMin % 60L
    return when {
        days > 0L -> "${days}d ${hours}h"
        hours > 0L -> "${hours}h ${mins}m"
        else -> "${mins}m"
    }
}

@Composable
internal fun PcHealthCard(
    health: PcHealthStatus?,
    light: Boolean,
    onRefresh: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    androidx.compose.material3.Surface(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp)
            .testTag("PcHealthCard"),
        shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
        tonalElevation = 1.dp,
        border = androidx.compose.foundation.BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(tr(R.string.pc_health_title), style = MaterialTheme.typography.titleSmall)
                TextButton(
                    enabled = health?.loading != true,
                    onClick = onRefresh,
                    modifier = Modifier.heightIn(min = 40.dp).testTag("PcHealthRefreshButton"),
                ) {
                    if (health?.loading == true) {
                        CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp)
                    } else {
                        Text(tr(R.string.pc_health_refresh), style = MaterialTheme.typography.labelMedium)
                    }
                }
            }
            when {
                health == null -> {
                    Text(
                        tr(R.string.pc_health_tls_unknown),
                        style = MaterialTheme.typography.bodySmall,
                        color = colors.onSurfaceVariant,
                    )
                }
                !health.error.isNullOrBlank() -> {
                    Text(
                        health.error,
                        style = MaterialTheme.typography.bodySmall,
                        color = colors.error,
                    )
                }
                else -> {
                    val okColor = if (light) Color(0xFF147A3A) else Color(0xFF60D990)
                    Text(
                        if (health.connected) tr(R.string.pc_health_hermes_connected)
                        else tr(R.string.pc_health_hermes_disconnected),
                        modifier = Modifier.testTag("PcHealthHermesStatus"),
                        style = MaterialTheme.typography.bodySmall,
                        color = if (health.connected) okColor else colors.error,
                    )
                    val uptimeStr = formatPcUptime(health.bridgeUptimeSeconds)
                    val summaryParts = buildList {
                        add(tr(R.string.pc_health_uptime, uptimeStr))
                        health.latencyMs?.let { add(tr(R.string.pc_health_latency, it)) }
                    }
                    Text(
                        summaryParts.joinToString(" · "),
                        style = MaterialTheme.typography.bodySmall,
                        color = colors.onSurface,
                    )
                    Text(
                        if (health.voiceLocalAvailable) tr(R.string.pc_health_voice_ready)
                        else tr(R.string.pc_health_voice_off),
                        style = MaterialTheme.typography.labelSmall,
                        color = if (health.voiceLocalAvailable) okColor else colors.onSurfaceVariant,
                    )
                    if (health.tlsCertRestartRequired) {
                        androidx.compose.material3.Surface(
                            modifier = Modifier.fillMaxWidth().testTag("PcHealthTlsRestartRequired"),
                            shape = androidx.compose.foundation.shape.RoundedCornerShape(8.dp),
                            color = colors.errorContainer,
                        ) {
                            Text(
                                tr(R.string.pc_health_tls_restart_required),
                                modifier = Modifier.padding(8.dp),
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onErrorContainer,
                            )
                        }
                    }
                    val days = health.tlsCertDaysRemaining
                    if (days != null) {
                        val isWarning = health.tlsCertWarning || days < 30
                        if (isWarning) {
                            androidx.compose.material3.Surface(
                                modifier = Modifier.fillMaxWidth().testTag("PcHealthTlsWarning"),
                                shape = androidx.compose.foundation.shape.RoundedCornerShape(8.dp),
                                color = colors.errorContainer,
                            ) {
                                Text(
                                    tr(R.string.pc_health_tls_warning, days),
                                    modifier = Modifier.padding(8.dp),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.onErrorContainer,
                                )
                            }
                        } else {
                            Text(
                                tr(R.string.pc_health_tls_days, days),
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onSurfaceVariant,
                                modifier = Modifier.testTag("PcHealthTlsOk"),
                            )
                        }
                    } else {
                        Text(
                            tr(R.string.pc_health_tls_unknown),
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}
