package org.hermesmobile.app.ui.screens

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalTextToolbar
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.data.LocalProfile
import org.hermesmobile.app.data.ProfileConversation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileConversationSorter
import org.hermesmobile.app.data.ProfileProjectOption
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.ui.AccentSelection
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.ActiveChatAnimation
import org.hermesmobile.app.ui.ChatTimelineFormatting
import org.hermesmobile.app.ui.ConversationListControls
import org.hermesmobile.app.ui.ConversationRow
import org.hermesmobile.app.ui.LocalAppLanguage
import org.hermesmobile.app.ui.SealedSecureTextInput
import org.hermesmobile.app.ui.components.AutoDismissErrorBanner
import org.hermesmobile.app.ui.components.HeaderDualCycleRefreshIcon
import org.hermesmobile.app.ui.components.HeaderFlatWrenchIcon
import org.hermesmobile.app.ui.components.HeaderPlusIcon
import org.hermesmobile.app.ui.ownConversationGestures
import org.hermesmobile.app.ui.tr

@Composable
internal fun ProfileConversationListHeader(
    light: Boolean,
    canCreate: Boolean,
    loading: Boolean,
    onCreateClick: () -> Unit,
    onRefresh: () -> Unit,
    onSettings: () -> Unit,
) {
    val iconTint = MaterialTheme.colorScheme.onSurface
    val disabledTint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.38f)
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            // Clean cut-out logo, no Halo (UI_DESIGN_SYSTEM §4.3).
            Image(
                painter = painterResource(if (light) R.drawable.ic_hermes_splash_light else R.drawable.ic_hermes_splash_dark),
                contentDescription = "Hermes",
                modifier = Modifier.size(30.dp).testTag("ListHeaderLogo"),
                contentScale = ContentScale.Fit,
            )
            Text(tr(R.string.list_title), style = MaterialTheme.typography.titleLarge)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            val newDesc = tr(R.string.list_new_desc)
            val refreshDesc = tr(R.string.list_refresh_desc)
            val settingsDesc = tr(R.string.settings_title)
            IconButton(
                enabled = canCreate,
                onClick = onCreateClick,
                modifier = Modifier.size(48.dp).testTag("ProfileNewSessionButton").semantics { contentDescription = newDesc },
            ) {
                HeaderPlusIcon(tint = if (canCreate) iconTint else disabledTint)
            }
            IconButton(
                enabled = !loading,
                onClick = onRefresh,
                modifier = Modifier.size(48.dp).testTag("ProfileRefreshButton").semantics { contentDescription = refreshDesc },
            ) {
                HeaderDualCycleRefreshIcon(
                    tint = if (!loading) iconTint else MaterialTheme.colorScheme.primary,
                    spinning = loading,
                )
            }
            IconButton(
                onClick = onSettings,
                modifier = Modifier.size(48.dp).testTag("ProfileSettingsButton").semantics { contentDescription = settingsDesc },
            ) {
                HeaderFlatWrenchIcon(tint = iconTint)
            }
        }
    }
}

/** Collapsible 1-tap section header with a monochrome pin glyph and rotating chevron (UI_DESIGN_SYSTEM §4.3). */
@Composable
private fun ConversationSectionHeader(
    id: String,
    title: String,
    expanded: Boolean,
    showPin: Boolean,
    onToggle: () -> Unit,
) {
    val angle by animateFloatAsState(if (expanded) 0f else -90f, label = "section-chevron-$id")
    val tint = MaterialTheme.colorScheme.onSurfaceVariant
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .clickable(onClick = onToggle)
            .padding(horizontal = 4.dp)
            .testTag("SectionHeader_$id")
            .semantics { contentDescription = title },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (showPin) {
            Canvas(Modifier.size(14.dp).testTag("SectionPinIcon_$id")) {
                val w = size.width
                val h = size.height
                drawCircle(tint, radius = w * 0.24f, center = Offset(w * 0.5f, h * 0.28f), style = Stroke(1.5.dp.toPx()))
                drawLine(tint, Offset(w * 0.5f, h * 0.52f), Offset(w * 0.5f, h * 0.95f), 1.5.dp.toPx(), StrokeCap.Round)
                drawLine(tint, Offset(w * 0.25f, h * 0.52f), Offset(w * 0.75f, h * 0.52f), 1.5.dp.toPx(), StrokeCap.Round)
            }
        }
        Text(
            title,
            modifier = Modifier.weight(1f),
            style = MaterialTheme.typography.labelLarge.copy(fontWeight = FontWeight.Medium),
            color = tint,
        )
        Text(
            "▾",
            modifier = Modifier.graphicsLayer { rotationZ = angle },
            style = MaterialTheme.typography.titleMedium,
            color = tint,
        )
    }
}

private const val CREATE_TITLE_LIMIT = 100
private const val RENAME_TITLE_LIMIT = 160

// Bridge counts Unicode code points, whereas String.length counts UTF-16 code units.
internal fun titleFits(value: String, limit: Int): Boolean {
    val title = value.trim()
    return title.codePointCount(0, title.length) <= limit && title.none { it.code < 32 || it.code == 127 }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ColumnScope.ProfileConversationListBody(
    state: ProfileReadState,
    profiles: Map<String, LocalProfile>,
    filter: LocalProfile?,
    onSelectFilter: (String?) -> Unit,
    search: String,
    onSearchChange: (String) -> Unit,
    onRefresh: () -> Unit,
    onMore: (String) -> Unit,
    onRowClick: (ProfileConversationKey) -> Unit,
    onPinConversation: (ProfileConversationKey, Boolean) -> Unit = { _, _ -> },
    onRenameConversation: (ProfileConversationKey, String) -> Unit = { _, _ -> },
    hasDraftFor: (ProfileConversationKey) -> Boolean = { false },
    activeAccent: ActiveChatAccent = ActiveChatAccent.NEON_BLUE,
    activeAnimation: ActiveChatAnimation = ActiveChatAnimation.COMET,
    light: Boolean = false,
    accentSelection: AccentSelection = AccentSelection.Preset(activeAccent),
    onDismissCreateError: () -> Unit = {},
    onRetryCreate: () -> Unit = {},
    privateProfiles: Set<String> = emptySet(),
    searchFocusRequester: FocusRequester? = null,
) {
    val language = LocalAppLanguage.current
    var selectedProject by remember { mutableStateOf<String?>(null) }
    var activeOnly by remember { mutableStateOf(false) }
    var actionTarget by remember { mutableStateOf<ProfileConversation?>(null) }
    var renaming by remember { mutableStateOf(false) }
    var renameText by remember { mutableStateOf("") }
    var submittedRename by remember { mutableStateOf<Pair<ProfileConversationKey, String>?>(null) }
    LaunchedEffect(state.inventory, submittedRename) {
        val (key, title) = submittedRename ?: return@LaunchedEffect
        val current = state.rows.firstOrNull { it.key == key }
        if (current == null || current.metadata.optString("title") == title) submittedRename = null
    }
    var pinnedExpanded by remember { mutableStateOf(true) }
    var recentExpanded by remember { mutableStateOf(true) }
    LaunchedEffect(filter?.ref) { selectedProject = null }
    ConversationListControls(
        search = search,
        onSearch = onSearchChange,
        sealed = (filter?.ref in privateProfiles) || (filter == null && privateProfiles.isNotEmpty()),
        searchFocusRequester = searchFocusRequester,
    )
    fun isActiveOrNeedsAttention(row: ProfileConversation): Boolean {
        val openActive = row.key == state.chat?.key && (
            state.chat.executionState == "running" ||
                state.chat.pendingApprovals.isNotEmpty() ||
                state.chat.pendingClarifies.isNotEmpty()
            )
        return row.isRunning() || row.pendingCount() > 0 || row.isUnread() || openActive
    }
    val activeFilterCount = remember(state.rows, state.chat, profiles, filter?.ref) {
        state.rows.count { row ->
            row.key.profileRef in profiles &&
                (filter == null || filter.ref == row.key.profileRef) &&
                isActiveOrNeedsAttention(row)
        }
    }
    if (state.catalog.isNotEmpty()) {
        LazyRow(
            modifier = Modifier
                .fillMaxWidth()
                .ownConversationGestures()
                .padding(horizontal = 13.dp, vertical = 2.dp)
                .testTag("ProfileFilterRow"),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            item(key = "filter-active") {
                val activeLabel = if (activeFilterCount > 0) {
                    "${tr(R.string.list_filter_active)} ($activeFilterCount)"
                } else {
                    tr(R.string.list_filter_active)
                }
                FilterChip(
                    selected = activeOnly,
                    onClick = { activeOnly = !activeOnly },
                    label = { Text(activeLabel, maxLines = 1) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("ActiveFilterChip"),
                )
            }
            item(key = "profile-all") {
                FilterChip(
                    selected = filter == null,
                    onClick = { onSelectFilter(null) },
                    label = { Text(tr(R.string.list_all_profiles), maxLines = 1) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("ProfileChip_all"),
                )
            }
            items(state.catalog, key = { "profile-${it.ref}" }) { profile ->
                FilterChip(
                    selected = filter?.ref == profile.ref,
                    onClick = { onSelectFilter(profile.ref) },
                    label = { Text(profile.label, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("ProfileChip_${profile.ref}"),
                )
            }
        }
    }
    if (state.loading || state.creating) LinearProgressIndicator(Modifier.fillMaxWidth())
    state.pendingCreate?.takeUnless { state.creating }?.let { pending ->
        val label = profiles[pending.profileRef]?.label ?: return@let
        val title = pending.title.ifBlank { tr(R.string.row_untitled) }
        TextButton(
            onClick = onRetryCreate,
            enabled = state.writesEnabled,
            modifier = Modifier.fillMaxWidth().testTag("RetryPendingCreate"),
        ) {
            Text(tr(R.string.newconv_retry, label, title), maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
    }
    AutoDismissErrorBanner(
        message = state.createError,
        onDismiss = onDismissCreateError,
        tag = "ListCreateErrorBanner",
    )
    if (state.returnToLegacy) {
        Text(
            state.networkError ?: tr(R.string.list_no_multi),
            Modifier.padding(12.dp),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
        TextButton(onClick = onRefresh, modifier = Modifier.padding(horizontal = 4.dp)) {
            Text(tr(R.string.list_retry))
        }
    } else if (state.catalogUnavailable && state.rows.isEmpty()) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                state.networkError ?: tr(R.string.list_pc_unreachable),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
            )
            TextButton(onClick = onRefresh, enabled = !state.loading) {
                Text(tr(R.string.list_retry))
            }
        }
    } else {
        val listedProfiles = state.catalog.filter { filter == null || it.ref == filter.ref }
        val profileRows = state.rows.filter { row ->
            row.key.profileRef in profiles && (filter == null || filter.ref == row.key.profileRef)
        }
        val projectNames = remember(profileRows, filter?.ref) {
            if (filter == null) emptyList()
            else profileRows.mapNotNull { it.projectName() }.distinct().sorted()
        }
        val hasUnassignedProject = remember(profileRows, filter?.ref) {
            filter != null && profileRows.any { it.projectName() == null }
        }
        // R15-50: Clear vanished project filter when a completed refresh removes the selected project.
        val selectedProjectValid = when (selectedProject) {
            null -> true
            "" -> hasUnassignedProject && projectNames.isNotEmpty()
            else -> selectedProject in projectNames
        }
        val effectiveSelectedProject = if (selectedProjectValid) selectedProject else null
        LaunchedEffect(filter?.ref, projectNames, hasUnassignedProject, state.loading) {
            if (!state.loading && !selectedProjectValid) {
                selectedProject = null
            }
        }
        if (projectNames.isNotEmpty()) {
            LazyRow(
                modifier = Modifier
                    .fillMaxWidth()
                    .ownConversationGestures()
                    .padding(horizontal = 13.dp, vertical = 2.dp)
                    .testTag("ProjectFilterRow"),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                item(key = "proj-all") {
                    FilterChip(
                        selected = effectiveSelectedProject == null,
                        onClick = { selectedProject = null },
                        label = { Text(tr(R.string.list_all_projects), maxLines = 1) },
                    )
                }
                items(projectNames, key = { "proj-name:$it" }) { proj ->
                    FilterChip(
                        selected = effectiveSelectedProject == proj,
                        onClick = { selectedProject = if (effectiveSelectedProject == proj) null else proj },
                        label = { Text(proj, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    )
                }
                if (hasUnassignedProject) {
                    item(key = "proj-none") {
                        FilterChip(
                            selected = effectiveSelectedProject == "",
                            onClick = { selectedProject = if (effectiveSelectedProject == "") null else "" },
                            label = { Text(tr(R.string.list_no_project), maxLines = 1) },
                        )
                    }
                }
            }
        }
        val listContext = androidx.compose.ui.platform.LocalContext.current
        val reducedMotion = remember(listContext) {
            runCatching {
                android.provider.Settings.Global.getFloat(
                    listContext.contentResolver,
                    android.provider.Settings.Global.ANIMATOR_DURATION_SCALE,
                    1f,
                ) <= 0f
            }.getOrDefault(true)
        }
        val matching = remember(profileRows, effectiveSelectedProject, activeOnly, search) {
            ProfileConversationSorter.sort(
                profileRows.filter { row ->
                    val projectMatch = when (effectiveSelectedProject) {
                        null -> true
                        "" -> row.projectName() == null
                        else -> row.projectName() == effectiveSelectedProject
                    }
                    val activeMatch = !activeOnly || isActiveOrNeedsAttention(row)
                    projectMatch && activeMatch && (search.isBlank() || row.metadata.optString("title").contains(search, ignoreCase = true))
                },
            )
        }
        val pinnedRows = remember(matching) { matching.filter { it.isPinned() } }
        val recentRows = remember(matching) { matching.filterNot { it.isPinned() } }
        if (state.catalogUnavailable) {
            Text(
                state.networkError ?: tr(R.string.list_offline_cached),
                Modifier.padding(horizontal = 14.dp, vertical = 4.dp),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.error,
            )
        }

        @Composable
        fun RowFor(row: ProfileConversation) {
            val openChatPending = if (row.key == state.chat?.key) {
                (state.chat.pendingApprovals.size + state.chat.pendingClarifies.size)
            } else 0
            val totalPending = maxOf(row.pendingCount(), openChatPending)
            ConversationRow(
                row = row.metadata,
                selected = row.key == state.chat?.key,
                profileLabel = profiles[row.key.profileRef]?.label,
                onLongClick = if (state.writesEnabled) ({
                    actionTarget = row
                    renaming = false
                    renameText = row.metadata.optString("title")
                }) else null,
                pendingCount = totalPending,
                unread = row.isUnread(),
                hasDraft = hasDraftFor(row.key),
                lastActiveLabel = ChatTimelineFormatting.formatRelativeActivity(row.lastActiveEpoch(), language = language),
                activeAccent = activeAccent,
                activeAnimation = activeAnimation,
                light = light,
                accentSelection = accentSelection,
                reducedMotionOverride = reducedMotion,
            ) {
                onRowClick(row.key)
            }
        }

        PullToRefreshBox(
            isRefreshing = state.loading,
            onRefresh = onRefresh,
            modifier = Modifier.weight(1f).fillMaxWidth(),
        ) {
            LazyColumn(Modifier.fillMaxWidth().padding(horizontal = 13.dp).testTag("ConversationList")) {
                if (pinnedRows.isNotEmpty()) {
                    item(key = "section-pinned") {
                        ConversationSectionHeader("pinned", tr(R.string.list_section_pinned, pinnedRows.size), pinnedExpanded, true) {
                            pinnedExpanded = !pinnedExpanded
                        }
                    }
                    if (pinnedExpanded) {
                        items(pinnedRows, key = { it.stableListKey() }) { row -> RowFor(row) }
                    }
                }
                if (recentRows.isNotEmpty()) {
                    item(key = "section-recent") {
                        ConversationSectionHeader("recent", tr(R.string.list_section_recent, recentRows.size), recentExpanded, false) {
                            recentExpanded = !recentExpanded
                        }
                    }
                    if (recentExpanded) {
                        items(recentRows, key = { it.stableListKey() }) { row -> RowFor(row) }
                    }
                }
                if (state.loading && matching.isEmpty()) {
                    items(4, key = { "skeleton-$it" }) {
                        Box(
                            Modifier
                                .fillMaxWidth()
                                .padding(vertical = 5.dp)
                                .heightIn(min = 64.dp)
                                .clip(RoundedCornerShape(12.dp))
                                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f))
                                .testTag("ListLoadingSkeleton"),
                        )
                    }
                }
                listedProfiles.forEach { profile ->
                    val inv = state.inventory[profile.ref]
                    if (profile.ref in state.failedProfiles) {
                        item(key = "failed-${profile.ref}") {
                            Text(tr(R.string.list_load_failed, profile.label), Modifier.padding(vertical = 6.dp))
                        }
                    }
                    if (inv?.cursor != null) {
                        item(key = "more-${profile.ref}") {
                            TextButton(enabled = !state.loading, onClick = { onMore(profile.ref) }) {
                                Text(tr(R.string.list_more, profile.label))
                            }
                        }
                    } else if (inv != null && inv.partial) {
                        val loadedForProfile = profileRows.count { it.key.profileRef == profile.ref }
                        item(key = "cap-${profile.ref}") {
                            Text(
                                tr(R.string.list_profile_cap_notice, profile.label, loadedForProfile),
                                Modifier.padding(vertical = 4.dp).testTag("ProfileCapNotice_${profile.ref}"),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                val activeScopePartial = listedProfiles.any { profile ->
                    profile.ref in state.failedProfiles || state.inventory[profile.ref]?.partial == true
                }
                if (!state.loading && !activeScopePartial && matching.isEmpty()) {
                    item {
                        Column(
                            Modifier.fillMaxWidth().padding(vertical = 28.dp, horizontal = 16.dp).testTag("ListEmptyState"),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Text(
                                if (search.isBlank() && selectedProject == null && !activeOnly) tr(R.string.list_empty) else tr(R.string.list_no_results),
                                style = MaterialTheme.typography.titleMedium,
                            )
                            Text(
                                if (search.isBlank() && selectedProject == null && !activeOnly) tr(R.string.list_empty_hint) else tr(R.string.list_no_results_hint),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }
        actionTarget?.let { target ->
            val currentlyPinned = target.isPinned()
            ModalBottomSheet(
                onDismissRequest = { actionTarget = null; renaming = false },
                sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
                modifier = Modifier.testTag("SafeConversationActionsDialog"),
            ) {
                Column(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp).padding(bottom = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        target.metadata.optString("title").ifBlank { tr(R.string.row_untitled) },
                        style = MaterialTheme.typography.titleMedium,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (!renaming) {
                        OutlinedButton(
                            onClick = {
                                onPinConversation(target.key, !currentlyPinned)
                                actionTarget = null
                            },
                            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("ActionPinConversation"),
                        ) {
                            Text(if (currentlyPinned) tr(R.string.list_unpin) else tr(R.string.list_pin))
                        }
                        OutlinedButton(
                            onClick = {
                                renameText = submittedRename?.takeIf { it.first == target.key }?.second
                                    ?: target.metadata.optString("title")
                                renaming = true
                            },
                            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("ActionRenameConversation"),
                        ) {
                            Text(tr(R.string.list_rename))
                        }
                    } else {
                        val isSealedTarget = target.key.profileRef in privateProfiles
                        val validTitle = titleFits(renameText, RENAME_TITLE_LIMIT)
                        SealedSecureTextInput(sealed = isSealedTarget) {
                            OutlinedTextField(
                                value = renameText,
                                onValueChange = { renameText = it },
                                label = { Text(tr(R.string.list_rename_label)) },
                                isError = !validTitle,
                                supportingText = if (!validTitle) ({
                                    Text(tr(R.string.conversation_title_limit, RENAME_TITLE_LIMIT))
                                }) else null,
                                singleLine = true,
                                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                                    autoCorrectEnabled = false,
                                    platformImeOptions = androidx.compose.ui.text.input.PlatformImeOptions(privateImeOptions = "nm"),
                                ),
                                modifier = Modifier.fillMaxWidth().testTag("RenameConversationInput"),
                            )
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            TextButton(
                                onClick = { actionTarget = null; renaming = false; submittedRename = null },
                                modifier = Modifier.heightIn(min = 48.dp),
                            ) { Text(tr(R.string.action_cancel)) }
                            Button(
                                enabled = validTitle && renameText.trim().isNotBlank(),
                                onClick = {
                                    submittedRename = target.key to renameText.trim()
                                    onRenameConversation(target.key, renameText.trim())
                                    actionTarget = null
                                    renaming = false
                                },
                                modifier = Modifier.heightIn(min = 48.dp).testTag("RenameConversationSave"),
                            ) { Text(tr(R.string.action_save)) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun NewSessionDialog(
    state: ProfileReadState,
    target: LocalProfile?,
    newTitle: String,
    onTitleChange: (String) -> Unit,
    onChooseProfile: (String) -> Unit,
    onCreate: (String, String) -> Unit,
    onDismiss: () -> Unit,
    privateProfiles: Set<String> = emptySet(),
    projects: List<ProfileProjectOption> = emptyList(),
    onLoadProjects: (String) -> Unit = {},
    onCreateInProject: ((String, String, String?) -> Unit)? = null,
) {
    val validTitle = titleFits(newTitle, CREATE_TITLE_LIMIT)
    var selectedProjectId by remember(target?.ref) { mutableStateOf<String?>(null) }
    LaunchedEffect(target?.ref) {
        if (target != null && state.writesEnabled) {
            onLoadProjects(target.ref)
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (target == null) tr(R.string.newconv_pick_profile) else tr(R.string.newconv_title, target.label)) },
        text = {
            if (target != null) {
                if (!state.writesEnabled) {
                    Text(tr(R.string.newconv_unavailable))
                } else {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            tr(R.string.newconv_desc, target.label),
                            style = MaterialTheme.typography.bodySmall,
                        )
                        SealedSecureTextInput(sealed = target.ref in privateProfiles) {
                            OutlinedTextField(
                                value = newTitle,
                                onValueChange = onTitleChange,
                                label = { Text(tr(R.string.newconv_title_hint)) },
                                isError = !validTitle,
                                supportingText = if (!validTitle) ({
                                    Text(tr(R.string.conversation_title_limit, CREATE_TITLE_LIMIT))
                                }) else null,
                                singleLine = true,
                                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                                    autoCorrectEnabled = false,
                                    platformImeOptions = androidx.compose.ui.text.input.PlatformImeOptions(privateImeOptions = "nm"),
                                ),
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        if (projects.isNotEmpty()) {
                            Text(
                                tr(R.string.newconv_project_label),
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            LazyRow(
                                modifier = Modifier.fillMaxWidth().testTag("NewSessionProjectsRow"),
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                item(key = "newconv-proj-none") {
                                    FilterChip(
                                        selected = selectedProjectId == null,
                                        onClick = { selectedProjectId = null },
                                        label = { Text(tr(R.string.newconv_project_none), maxLines = 1) },
                                        modifier = Modifier.testTag("NewSessionProjectChip_none"),
                                    )
                                }
                                items(projects, key = { "newconv-proj-${it.projectId}" }) { proj ->
                                    FilterChip(
                                        selected = selectedProjectId == proj.projectId,
                                        onClick = { selectedProjectId = if (selectedProjectId == proj.projectId) null else proj.projectId },
                                        label = { Text(proj.label, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                                        modifier = Modifier.testTag("NewSessionProjectChip_${proj.projectId}"),
                                    )
                                }
                            }
                        }
                    }
                }
            } else {
                Column(Modifier.heightIn(max = 320.dp).verticalScroll(rememberScrollState())) {
                    state.catalog.forEach { profile ->
                        TextButton(onClick = { onChooseProfile(profile.ref) }) { Text(profile.label) }
                    }
                }
            }
        },
        dismissButton = if (target != null && state.writesEnabled) ({
            TextButton(onClick = onDismiss) { Text(tr(R.string.action_cancel)) }
        }) else null,
        confirmButton = {
            if (target != null && state.writesEnabled) {
                Button(
                    enabled = validTitle && !state.creating,
                    onClick = {
                        if (onCreateInProject != null) {
                            onCreateInProject(target.ref, newTitle, selectedProjectId)
                        } else {
                            onCreate(target.ref, newTitle)
                        }
                    },
                    modifier = Modifier.testTag("NewSessionConfirmButton"),
                ) { Text(tr(R.string.newconv_create)) }
            } else {
                TextButton(onClick = onDismiss) { Text(tr(R.string.action_close)) }
            }
        },
    )
}

private fun ProfileConversation.stableListKey(): String =
    "conversation:${key.profileRef.length}:${key.profileRef}:${key.sessionId}"
