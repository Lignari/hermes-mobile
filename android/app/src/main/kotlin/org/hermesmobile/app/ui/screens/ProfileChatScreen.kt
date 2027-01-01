package org.hermesmobile.app.ui.screens

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SmallFloatingActionButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.ui.res.painterResource
import org.hermesmobile.app.R
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import org.hermesmobile.app.ui.components.ActiveVideoPreview
import org.hermesmobile.app.ui.components.ExportConfirmDialog
import org.hermesmobile.app.ui.components.MediaShareActions
import org.hermesmobile.app.ui.components.PendingExportKind
import org.hermesmobile.app.ui.components.PendingExportRequest
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.io.File
import java.time.LocalDate
import java.time.ZoneId
import androidx.activity.compose.BackHandler
import kotlinx.coroutines.flow.distinctUntilChanged
import org.hermesmobile.app.ui.rememberTimelineDay
import org.hermesmobile.app.ui.trPlural
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import org.hermesmobile.app.data.AttachmentPolicy
import org.hermesmobile.app.data.ChatOperationStep
import org.hermesmobile.app.data.MAX_PENDING_ATTACHMENTS
import org.hermesmobile.app.data.truncateMessageTextSafe
import org.hermesmobile.app.data.OutboxErrorCodes
import org.hermesmobile.app.data.ProfileChat
import org.hermesmobile.app.data.ProfilePendingApproval
import org.hermesmobile.app.data.ProfilePendingClarify
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.data.ProfileSkillItem
import org.hermesmobile.app.data.ProfileSuggestedModel
import org.hermesmobile.app.data.ViewMessageId
import org.hermesmobile.app.ui.AccentSelection
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.DecisionAccentTokens
import org.hermesmobile.app.ui.ChatComposer
import org.hermesmobile.app.ui.ChatTimelineFormatting
import org.hermesmobile.app.ui.CodexRecordingBar
import org.hermesmobile.app.ui.LiveVoiceChatBar
import org.hermesmobile.app.ui.LiveVoicePhase
import org.hermesmobile.app.ui.LiveVoiceWaveIcon
import org.hermesmobile.app.ui.LocalAppLanguage
import org.hermesmobile.app.ui.MessagePresentation
import org.hermesmobile.app.ui.PresentedMessage
import org.hermesmobile.app.ui.components.AutoDismissErrorBanner
import org.hermesmobile.app.ui.components.ReplyBitmapCache
import org.hermesmobile.app.ui.presentMessage
import org.hermesmobile.app.ui.tr

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
internal fun ColumnScope.ProfileChatBody(
    state: ProfileReadState,
    chat: ProfileChat,
    light: Boolean,
    accentSelection: AccentSelection = AccentSelection.Preset(ActiveChatAccent.NEON_BLUE),
    onOlder: () -> Unit,
    onDraftChange: (String) -> Unit,
    onSend: () -> Unit,
    onEnqueue: () -> Unit = {},
    onCheckReceipt: () -> Unit,
    onDeleteQueued: (String) -> Unit,
    onForceSendQueued: (String) -> Unit,
    onDecideApproval: (ProfilePendingApproval, String) -> Unit,
    onRespondClarify: (ProfilePendingClarify, String) -> Unit = { _, _ -> },
    onInterrupt: () -> Unit,
    onPickImage: () -> Unit,
    onTakePhoto: () -> Unit = {},
    onPickDocument: () -> Unit = {},
    onClearAttachment: () -> Unit,
    onRetryShare: () -> Unit = {},
    onPreviewAttachment: (ByteArray) -> Unit,
    onLoadReplyImage: suspend (String, String) -> ByteArray?,
    onPeekCachedReplyMedia: suspend (String, String) -> ByteArray? = { _, _ -> null },
    onPreviewBitmap: (Bitmap) -> Unit,
    isRecordingVoice: Boolean,
    isManualRecordingPaused: Boolean = false,
    manualRecordingPauseReason: String? = null,
    recordingElapsedMs: Long,
    recordingLevel: Float,
    recordingElapsedMsProvider: (() -> Long)? = null,
    recordingLevelProvider: (() -> Float)? = null,
    onStartRecordVoice: () -> Unit,
    onResumeRecordVoice: () -> Unit = {},
    onCancelRecordVoice: () -> Unit,
    onStopRecordToDraft: () -> Unit,
    onStopRecordAndSend: () -> Unit,
    liveVoicePhase: LiveVoicePhase,
    liveVoiceError: String?,
    onStartLiveVoiceChat: () -> Unit,
    onLiveVoicePrimaryAction: () -> Unit,
    onCloseLiveVoiceChat: () -> Unit,
    localVadEnabled: Boolean = true,
    vadSpeechDetected: Boolean = false,
    vadSilenceProgress: Float = 0f,
    backgroundFgsEnabled: Boolean = false,
    liveVoicePauseReason: String? = null,
    onToggleBackgroundFgs: () -> Unit = {},
    onToggleLiveVoicePause: () -> Unit = {},
    awaitingManualLiveConfirm: Boolean = false,
    onConfirmPendingLiveVoice: () -> Unit = {},
    onDiscardPendingLiveVoice: () -> Unit = {},
    onApplyVoiceDraft: () -> Unit,
    onClearVoiceDraft: () -> Unit,
    onCheckVoiceDraftStatus: () -> Unit = {},
    onSpeakMessage: (Any) -> Unit,
    isPlayingSpeech: Boolean,
    onPlaySpeech: (ByteArray) -> Unit,
    onStopSpeech: () -> Unit,
    onClearSpeech: () -> Unit,
    onCheckSpeechStatus: () -> Unit = {},
    searchOpen: Boolean = false,
    onCloseSearch: () -> Unit = {},
    onDismissSendError: () -> Unit = {},
    onRefreshControls: () -> Unit = {},
    onForceRefreshControls: () -> Unit = onRefreshControls,
    onUpdateControls: (String?, String?, String?, String?) -> Unit = { _, _, _, _ -> },
    onCompactSession: () -> Unit = {},
    onSteer: () -> Unit = {},
    pinnedModels: List<String> = emptyList(),
    hiddenDesktopModels: Set<String> = emptySet(),
    onTogglePinModel: (String, String) -> Unit = { _, _ -> },
    onAddSelectedModel: (String, String) -> Unit = { p, m -> onTogglePinModel(p, m) },
    onRemoveSelectedModel: (String, String) -> Unit = { p, m -> onTogglePinModel(p, m) },
    onSelectAndAddModel: (String, String) -> Unit = { p, m ->
        onAddSelectedModel(p, m)
        onUpdateControls(m, p, null, null)
    },
    onPreviewVideo: (ActiveVideoPreview) -> Unit = {},
    onEnsureSkillsLoaded: () -> Unit = {},
    isPrivateProfile: Boolean = false,
    exportUnlocked: Boolean = false,
    onRequestTogglePrivateExport: () -> Unit = {},
    onCheckQueuedReceipt: (String) -> Unit = {},
    onEditVoiceDraft: (String) -> Unit = {},
    onRemoveAttachment: (String) -> Unit = { onClearAttachment() },
    onLoadReplyMediaDetailed: (suspend (String, String) -> Result<ByteArray>)? = null,
    onFormatReplyMediaError: (Throwable?) -> String = { "" },
    onPreviewImageBytes: ((Bitmap, ByteArray, String, String) -> Unit)? = null,
    filesSheetOpen: Boolean = false,
    onDismissFilesSheet: () -> Unit = {},
    onRefreshSessionFiles: () -> Unit = {},
    useDockedFilesPanel: Boolean = false,
    onToggleLocalVad: () -> Unit = {},
    overlayEnabled: Boolean = false,
    onRequestOverlayPermission: (() -> Unit)? = null,
    onLoadOperationGroup: (groupKey: String, fromRowId: String, toRowId: String, append: Boolean) -> Unit = { _, _, _, _ -> },
) {
    key(chat.key, chat.opening) {
        val appCtx = LocalContext.current.applicationContext
        val allowExport = !isPrivateProfile || exportUnlocked
        val currentAllowExport by androidx.compose.runtime.rememberUpdatedState(allowExport)
        val currentIsPrivateProfile by androidx.compose.runtime.rememberUpdatedState(isPrivateProfile)
        var pendingExport by remember(chat.key) { mutableStateOf<PendingExportRequest?>(null) }
        var exportGen by remember(chat.key) { androidx.compose.runtime.mutableLongStateOf(0L) }
        val activeExportJobs = remember(chat.key) { mutableListOf<kotlinx.coroutines.Job>() }
        LaunchedEffect(allowExport) {
            if (!allowExport) {
                pendingExport = null
                exportGen++
                activeExportJobs.toList().forEach { it.cancel() }
                activeExportJobs.clear()
            }
        }
        ExportConfirmDialog(pendingExport) { pendingExport = null }
        DisposableEffect(chat.key) {
            onDispose {
                MediaShareActions.clearReplyVideoCache(appCtx)
            }
        }
        val language = LocalAppLanguage.current
        val haptic = LocalHapticFeedback.current
        val decision = remember(accentSelection, light) { accentSelection.decisionTokens(light) }
        val uiScope = rememberCoroutineScope()
        var searchQuery by remember(chat.key) { mutableStateOf("") }
        var searchMatchCursor by remember(chat.key, searchQuery) { mutableIntStateOf(0) }
        var selectedSearchRowKey by remember(chat.key, searchQuery) { mutableStateOf<String?>(null) }
        var controlsSheetOpen by remember(chat.key) { mutableStateOf(false) }
        val expandedOperationGroups = remember(chat.key) { androidx.compose.runtime.mutableStateMapOf<String, Boolean>() }
        BackHandler(searchOpen) {
            searchQuery = ""
            onCloseSearch()
        }
        LaunchedEffect(searchOpen) {
            if (!searchOpen && searchQuery.isNotEmpty()) {
                searchQuery = ""
            }
        }
        val rows = chat.window?.rows.orEmpty()
        val lastRowKey = rows.lastOrNull()?.let { row -> ViewMessageId.of(row)?.let { id -> "${id.type}:${id.literal}" } }
        val (today, zone) = rememberTimelineDay()
        val timelineItems = remember(rows, today, zone, language) {
            val out = mutableListOf<Pair<String, Any>>()
            var pendingOps = 0
            var pendingOpsKey = ""
            val pendingToolRows = mutableListOf<JSONObject>()
            var lastDay: LocalDate? = null
            fun flushOps() {
                if (pendingOps > 0) {
                    val steps = buildOperationSteps(pendingToolRows, zone)
                    val firstRowTs = pendingToolRows.firstOrNull()?.let { ChatTimelineFormatting.extractMessageInstant(it, zone) }
                    val lastRowTs = pendingToolRows.lastOrNull()?.let { ChatTimelineFormatting.extractMessageInstant(it, zone) }
                    val rangeLabel = ChatTimelineFormatting.formatTimeRangeHm(firstRowTs?.toEpochMilli(), lastRowTs?.toEpochMilli(), zone)
                    val failedCount = steps.count { it.status == "failed" }
                    out += ("ops:$pendingOpsKey" to OperationGroupTimelineItem(
                        groupKey = pendingOpsKey,
                        count = maxOf(pendingOps, steps.size),
                        failedCount = failedCount,
                        timeRangeLabel = rangeLabel,
                        fromRowId = null,
                        toRowId = null,
                        inlineSteps = steps,
                    ))
                    pendingOps = 0
                    pendingOpsKey = ""
                    pendingToolRows.clear()
                }
            }
            rows.forEachIndexed { idx, row ->
                val rowKey = ViewMessageId.of(row)?.let { id -> "${id.type}:${id.literal}" } ?: "pos:$idx"
                val pres = presentMessage(row, language) ?: return@forEachIndexed
                val instant = ChatTimelineFormatting.extractMessageInstant(row, zone)
                if (row.optString("display_kind") == "operation_group" && pres.role == "tool") {
                    flushOps()
                    val meta = row.optJSONObject("display_metadata")
                    val opCount = (meta?.optInt("operation_count", 0) ?: 0)
                        .takeIf { it > 0 }
                        ?: row.optInt("operation_count", 1).coerceAtLeast(1)
                    val failedCount = (meta?.optInt("failed_count", 0) ?: 0).coerceAtLeast(0)
                    val fromRowId = meta?.optString("from_row_id")?.takeIf { it.isNotBlank() && it != "null" }
                    val toRowId = meta?.optString("to_row_id")?.takeIf { it.isNotBlank() && it != "null" }
                    val rangeLabel = ChatTimelineFormatting.formatTimeRangeHm(
                        meta?.opt("first_timestamp")?.takeIf { it != JSONObject.NULL },
                        meta?.opt("last_timestamp")?.takeIf { it != JSONObject.NULL },
                        zone,
                    ) ?: instant?.let { ChatTimelineFormatting.formatTimeHm(it, zone) }
                    out += ("opgrp:$rowKey" to OperationGroupTimelineItem(
                        groupKey = rowKey,
                        count = opCount,
                        failedCount = failedCount,
                        timeRangeLabel = rangeLabel,
                        fromRowId = fromRowId,
                        toRowId = toRowId,
                        inlineSteps = emptyList(),
                    ))
                } else if (pres.operation && pres.role == "tool") {
                    pendingOpsKey = rowKey
                    pendingOps += row.optInt("operation_count", 1).coerceAtLeast(1)
                    pendingToolRows += row
                } else {
                    flushOps()
                    if (instant != null) {
                        val day = instant.atZone(zone).toLocalDate()
                        if (day != lastDay) {
                            lastDay = day
                            out += ("day:$day:$rowKey" to ChatTimelineFormatting.formatDaySeparator(day, today, language))
                        }
                    }
                    val hm = instant?.let { ChatTimelineFormatting.formatTimeHm(it, zone) }
                    out += (rowKey to Triple(row, pres, hm))
                }
            }
            flushOps()
            out
        }
        val reversedItems = remember(timelineItems) { timelineItems.asReversed() }
        // R15-51: Derive counter, highlight, and navigation from one clamped cursor that tracks message ID across refreshes.
        val searchMatchEntries = remember(reversedItems, searchOpen, searchQuery) {
            if (!searchOpen || searchQuery.isBlank()) emptyList()
            else reversedItems.mapIndexedNotNull { idx, (rowKey, payload) ->
                val msg = (payload as? Triple<*, *, *>)?.second as? MessagePresentation ?: return@mapIndexedNotNull null
                if (msg.text.contains(searchQuery, ignoreCase = true)) idx to rowKey else null
            }
        }
        val resolvedSearchCursor = remember(searchMatchEntries, searchMatchCursor, selectedSearchRowKey) {
            if (searchMatchEntries.isEmpty()) {
                0
            } else {
                val byKey = selectedSearchRowKey?.let { key ->
                    searchMatchEntries.indexOfFirst { it.second == key }
                }?.takeIf { it >= 0 }
                byKey ?: searchMatchCursor.coerceIn(0, searchMatchEntries.lastIndex)
            }
        }
        LaunchedEffect(resolvedSearchCursor, searchMatchEntries) {
            searchMatchCursor = resolvedSearchCursor
            selectedSearchRowKey = searchMatchEntries.getOrNull(resolvedSearchCursor)?.second
        }
        val activeSearchIndex = searchMatchEntries.getOrNull(resolvedSearchCursor)?.first
        val streamingOffset = if (!chat.streamingText.isNullOrBlank()) 1 else 0
        val timeline = rememberLazyListState(initialFirstVisibleItemIndex = 0)
        val showScrollToBottom by remember { derivedStateOf { timeline.firstVisibleItemIndex > 1 } }
        LaunchedEffect(lastRowKey) {
            if (reversedItems.isNotEmpty() && timeline.firstVisibleItemIndex <= 2) {
                timeline.scrollToItem(0)
            }
        }
        LaunchedEffect(activeSearchIndex, streamingOffset) {
            if (activeSearchIndex != null) {
                timeline.animateScrollToItem(activeSearchIndex + streamingOffset)
            }
        }
        LaunchedEffect(timeline, chat.window?.hasMore, chat.loading, chat.olderError, reversedItems.size) {
            if (chat.window?.hasMore != true || chat.loading || chat.olderError != null || reversedItems.isEmpty()) return@LaunchedEffect
            snapshotFlow { timeline.layoutInfo.visibleItemsInfo.lastOrNull()?.index }
                .distinctUntilChanged()
                .collect { lastVisible ->
                    if (lastVisible != null && lastVisible >= (reversedItems.lastIndex - 1).coerceAtLeast(0)) {
                        onOlder()
                    }
                }
        }
        if (isPrivateProfile && exportUnlocked) {
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 4.dp)
                    .testTag("PrivateExportUnlockedBanner"),
                color = MaterialTheme.colorScheme.tertiaryContainer,
                shape = RoundedCornerShape(10.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        tr(R.string.private_export_unlocked_banner),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onTertiaryContainer,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(
                        onClick = onRequestTogglePrivateExport,
                        modifier = Modifier.testTag("PrivateExportRelockBtn"),
                    ) {
                        Text(tr(R.string.private_export_relock_btn))
                    }
                }
            }
        }
        if (searchOpen) {
            val loadedMessageCount = remember(reversedItems) {
                reversedItems.count { (_, payload) ->
                    (payload as? Triple<*, *, *>)?.second is MessagePresentation
                }
            }
            Surface(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).testTag("InChatSearchBar"),
                tonalElevation = 2.dp,
                shape = RoundedCornerShape(12.dp),
            ) {
                Column(Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp)) {
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        org.hermesmobile.app.ui.SealedSecureTextInput(sealed = isPrivateProfile) {
                            OutlinedTextField(
                                value = searchQuery,
                                onValueChange = {
                                    searchQuery = it
                                    searchMatchCursor = 0
                                    selectedSearchRowKey = null
                                },
                                placeholder = { Text(tr(R.string.chat_search_hint)) },
                                singleLine = true,
                                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                                    autoCorrectEnabled = false,
                                    platformImeOptions = androidx.compose.ui.text.input.PlatformImeOptions(privateImeOptions = "nm"),
                                ),
                                modifier = Modifier.weight(1f).testTag("InChatSearchInput"),
                            )
                        }
                        val zeroMatches = tr(R.string.chat_search_zero)
                        val countText = if (searchQuery.isBlank()) "" else if (searchMatchEntries.isEmpty()) zeroMatches else "${resolvedSearchCursor + 1}/${searchMatchEntries.size}"
                        if (countText.isNotEmpty()) {
                            Text(countText, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(horizontal = 4.dp).testTag("InChatSearchCounter"))
                        }
                        if (searchMatchEntries.size > 1) {
                            val nextMatch = tr(R.string.chat_search_next)
                            TextButton(modifier = Modifier.semantics { contentDescription = nextMatch }, onClick = {
                                val next = (resolvedSearchCursor + 1) % searchMatchEntries.size
                                searchMatchCursor = next
                                selectedSearchRowKey = searchMatchEntries[next].second
                            }) { Text("▲") }
                            val previousMatch = tr(R.string.chat_search_previous)
                            TextButton(modifier = Modifier.semantics { contentDescription = previousMatch }, onClick = {
                                val next = (resolvedSearchCursor - 1 + searchMatchEntries.size) % searchMatchEntries.size
                                searchMatchCursor = next
                                selectedSearchRowKey = searchMatchEntries[next].second
                            }) { Text("▼") }
                        }
                        val closeSearch = tr(R.string.chat_search_close)
                        TextButton(
                            modifier = Modifier.semantics { contentDescription = closeSearch },
                            onClick = { searchQuery = ""; onCloseSearch() },
                        ) { Text("×") }
                    }
                    Row(
                        Modifier.fillMaxWidth().padding(top = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            tr(R.string.search_scope_loaded, loadedMessageCount),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("InChatSearchScope"),
                        )
                        if (chat.window?.hasMore == true) {
                            TextButton(
                                enabled = !chat.loading,
                                onClick = onOlder,
                                modifier = Modifier.testTag("InChatSearchLoadOlder"),
                            ) {
                                Text(tr(R.string.search_load_older), style = MaterialTheme.typography.labelSmall)
                            }
                        }
                    }
                }
            }
        }
        if (chat.loading && chat.window == null) LinearProgressIndicator(Modifier.fillMaxWidth())
        @Composable
        fun effortLabelFor(code: String): String = when (code.lowercase()) {
            "" -> tr(R.string.effort_default)
            "none", "off" -> tr(R.string.effort_none)
            "minimal" -> tr(R.string.effort_minimal)
            "low" -> tr(R.string.effort_low)
            "medium" -> tr(R.string.effort_medium)
            "high" -> tr(R.string.effort_high)
            "xhigh" -> tr(R.string.effort_xhigh)
            "max" -> tr(R.string.effort_max)
            "ultra" -> tr(R.string.effort_ultra)
            else -> code
        }
        val controls = chat.controls
        if (state.writesEnabled && controls != null && controls.model.isNotBlank()) {
            val shortModel = controls.model.substringAfterLast('/').take(28)
            val effortLabel = effortLabelFor(controls.reasoningEffort)
            val pct = controls.contextPercent
            val ctxColor = when {
                pct != null && pct >= 85 -> MaterialTheme.colorScheme.error
                pct != null && pct >= 70 -> MaterialTheme.colorScheme.tertiary
                else -> MaterialTheme.colorScheme.onSurfaceVariant
            }
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    tonalElevation = 1.dp,
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                    modifier = Modifier
                        .clickable {
                            controlsSheetOpen = true
                            onRefreshControls()
                        }
                        .testTag("SessionControlsPill"),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Text(
                            "$shortModel · $effortLabel",
                            style = MaterialTheme.typography.labelSmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        if (pct != null) {
                            Text(
                                "· $pct%",
                                style = MaterialTheme.typography.labelSmall,
                                color = ctxColor,
                            )
                        }
                        Text("▾", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                if (controls.saving || controls.compacting) {
                    CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp)
                }
            }
        }
        if (controlsSheetOpen && controls != null) {
            var modelFilter by remember { mutableStateOf("") }
            var selectedProviderSlug by remember { mutableStateOf<String?>(null) }
            var showAllModels by remember { mutableStateOf(false) }
            LaunchedEffect(controls.providers) {
                val slug = selectedProviderSlug
                if (slug != null && controls.providers.none { it.slug == slug }) {
                    selectedProviderSlug = null
                }
            }
            val allModelsCount = remember(controls.providers) { controls.providers.sumOf { it.models.size } }
            val providerNames = remember(controls.providers) { controls.providers.associate { it.slug to it.name } }
            val curatedSelection = remember(
                controls.visibleModels,
                controls.desktopVisibleCustomized,
                controls.visibleModelsSync,
                controls.suggestedModels,
                controls.providers,
                controls.model,
                controls.provider,
                pinnedModels,
                hiddenDesktopModels,
            ) {
                val validPairs = controls.providers.flatMap { p -> p.models.map { m -> "${p.slug}::$m" } }.toSet()
                val curated = mutableListOf<ProfileSuggestedModel>()
                val curatedKeys = mutableSetOf<String>()
                fun addPair(raw: String) {
                    val idx = raw.indexOf("::")
                    if (idx <= 0) return
                    val pSlug = raw.substring(0, idx).trim()
                    val mId = raw.substring(idx + 2).trim()
                    if (pSlug.isEmpty() || mId.isEmpty()) return
                    val key = "$pSlug::$mId"
                    if (validPairs.isEmpty() || key in validPairs) {
                        if (curatedKeys.add(key)) curated.add(ProfileSuggestedModel(mId, pSlug))
                    }
                }
                if (controls.visibleModelsSync) {
                    for (raw in controls.visibleModels) {
                        addPair(raw)
                    }
                } else {
                    for (raw in controls.visibleModels) {
                        if (raw !in hiddenDesktopModels) addPair(raw)
                    }
                    for (raw in pinnedModels) {
                        addPair(raw)
                    }
                }
                val displayed = mutableListOf<ProfileSuggestedModel>()
                val displayedKeys = mutableSetOf<String>()
                if (curated.isNotEmpty()) {
                    for (item in curated) {
                        val key = "${item.provider}::${item.model}"
                        if (displayedKeys.add(key)) displayed.add(item)
                    }
                } else if (!controls.desktopVisibleCustomized) {
                    for (s in controls.suggestedModels) {
                        val key = "${s.provider}::${s.model}"
                        if (displayedKeys.add(key)) displayed.add(s)
                    }
                }
                if (controls.model.isNotBlank()) {
                    val curProv = controls.provider.ifBlank {
                        controls.providers.firstOrNull { controls.model in it.models }?.slug.orEmpty()
                    }
                    val curKey = "$curProv::${controls.model}"
                    if (curKey !in displayedKeys) {
                        displayedKeys.add(curKey)
                        displayed.add(0, ProfileSuggestedModel(controls.model, curProv))
                    }
                }
                Pair(displayed.toList(), curatedKeys.toSet())
            }
            val displayedSelectedModels = curatedSelection.first
            val curatedKeySet = curatedSelection.second
            val filteredSelected = remember(displayedSelectedModels, selectedProviderSlug) {
                if (selectedProviderSlug == null) displayedSelectedModels
                else displayedSelectedModels.filter { it.provider == selectedProviderSlug }
            }
            val filteredSelectedKeys = remember(filteredSelected) {
                filteredSelected.map { "${it.provider}::${it.model}" }.toSet()
            }
            ModalBottomSheet(
                onDismissRequest = { controlsSheetOpen = false },
                modifier = Modifier.testTag("SessionControlsSheet"),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp).testTag("SessionControlsList"),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    item {
                        Text(tr(R.string.controls_sheet_title), style = MaterialTheme.typography.titleMedium)
                    }
                    if (!controls.error.isNullOrBlank()) {
                        item {
                            Text(controls.error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                    if (!controls.notice.isNullOrBlank()) {
                        item {
                            Text(controls.notice, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                    if (!controls.confirmToken.isNullOrBlank()) {
                        item {
                            Surface(
                                shape = RoundedCornerShape(12.dp),
                                color = MaterialTheme.colorScheme.secondaryContainer,
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Column(
                                    Modifier.fillMaxWidth().padding(12.dp),
                                    verticalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    Text(
                                        controls.confirmMessage ?: tr(R.string.controls_confirm_btn),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                                    )
                                    Button(
                                        enabled = !controls.saving,
                                        onClick = {
                                            onUpdateControls(
                                                controls.pendingModel,
                                                controls.pendingProvider,
                                                null,
                                                controls.confirmToken,
                                            )
                                        },
                                        modifier = Modifier.fillMaxWidth(),
                                    ) {
                                        Text(tr(R.string.controls_confirm_btn))
                                    }
                                }
                            }
                        }
                    }
                    item {
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(tr(R.string.controls_effort_title), style = MaterialTheme.typography.labelLarge)
                            val efforts = listOf(
                                "reset" to tr(R.string.effort_default),
                                "none" to tr(R.string.effort_none),
                                "minimal" to tr(R.string.effort_minimal),
                                "low" to tr(R.string.effort_low),
                                "medium" to tr(R.string.effort_medium),
                                "high" to tr(R.string.effort_high),
                                "xhigh" to tr(R.string.effort_xhigh),
                                "max" to tr(R.string.effort_max),
                                "ultra" to tr(R.string.effort_ultra),
                            )
                            FlowRow(
                                modifier = Modifier.fillMaxWidth().testTag("EffortSelectorFlow"),
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                val normalized = controls.reasoningEffort.lowercase().let { if (it == "off") "none" else it }
                                efforts.forEach { (code, label) ->
                                    val selected = if (code == "reset") normalized.isBlank() else normalized == code
                                    FilterChip(
                                        selected = selected,
                                        enabled = !controls.saving,
                                        onClick = { onUpdateControls(null, null, code, null) },
                                        label = { Text(label, style = MaterialTheme.typography.labelSmall, maxLines = 1) },
                                    )
                                }
                            }
                            if (controls.reasoningEffort.isNotBlank() &&
                                controls.reasoningEffortWire.isNotBlank() &&
                                !controls.reasoningEffort.equals(controls.reasoningEffortWire, ignoreCase = true)
                            ) {
                                Text(
                                    tr(R.string.controls_effort_wire_hint, effortLabelFor(controls.reasoningEffortWire)),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                    item {
                        Surface(
                            shape = RoundedCornerShape(12.dp),
                            tonalElevation = 2.dp,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(
                                Modifier.fillMaxWidth().padding(12.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                val pct = controls.contextPercent
                                fun fmtTok(n: Long): String = when {
                                    n < 1_000L -> "$n tok"
                                    n < 10_000L -> String.format(java.util.Locale.US, "%.1fk", n / 1000.0)
                                    else -> "${n / 1000}k"
                                }
                                val estPrefix = if (controls.contextEstimated && controls.contextTokens > 0L) "~" else ""
                                val tokLabel = if (!controls.contextAvailable) "—" else if (controls.contextLength > 0L) {
                                    "$estPrefix${fmtTok(controls.contextTokens)} / ${fmtTok(controls.contextLength)}"
                                } else {
                                    "$estPrefix${fmtTok(controls.contextTokens)}"
                                }
                                Text(
                                    if (pct != null) "${tr(R.string.controls_context_title)}: $pct% ($tokLabel)" else "${tr(R.string.controls_context_title)}: $tokLabel",
                                    style = MaterialTheme.typography.labelLarge,
                                )
                                if (pct != null) {
                                    LinearProgressIndicator(
                                        progress = { (pct / 100f).coerceIn(0f, 1f) },
                                        modifier = Modifier.fillMaxWidth(),
                                    )
                                }
                                OutlinedButton(
                                    enabled = !controls.compacting && chat.executionState != "running",
                                    onClick = { onCompactSession() },
                                    modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp).testTag("CompactSessionButton"),
                                ) {
                                    Text(if (controls.compacting) tr(R.string.controls_compacting) else tr(R.string.controls_compact_btn))
                                }
                            }
                        }
                    }
                    item(key = "model-section-header") {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(tr(R.string.controls_model_title), style = MaterialTheme.typography.labelLarge)
                            TextButton(
                                enabled = !controls.loading && !controls.saving,
                                onClick = { onForceRefreshControls() },
                                modifier = Modifier.testTag("RefreshModelsButton"),
                            ) {
                                if (controls.loading) {
                                    CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp)
                                } else {
                                    Text("↻ ${tr(R.string.controls_refresh_models)}", style = MaterialTheme.typography.labelMedium)
                                }
                            }
                        }
                    }
                    if (controls.providers.isNotEmpty()) {
                        item(key = "provider-filter-row") {
                            LazyRow(
                                modifier = Modifier.fillMaxWidth().testTag("ModelProviderFilterRow"),
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                item(key = "prov-chip-all") {
                                    FilterChip(
                                        selected = selectedProviderSlug == null,
                                        onClick = { selectedProviderSlug = null },
                                        modifier = Modifier.testTag("ProviderFilterChip_all"),
                                        label = {
                                            Text(
                                                "${tr(R.string.controls_provider_all)} ($allModelsCount)",
                                                style = MaterialTheme.typography.labelSmall,
                                                maxLines = 1,
                                            )
                                        },
                                    )
                                }
                                items(controls.providers.distinctBy { it.slug }, key = { "prov-chip:${it.slug}" }) { prov ->
                                    val isSelected = selectedProviderSlug == prov.slug
                                    FilterChip(
                                        selected = isSelected,
                                        onClick = {
                                            selectedProviderSlug = if (isSelected) null else prov.slug
                                        },
                                        modifier = Modifier.testTag("ProviderFilterChip_${prov.slug}"),
                                        label = {
                                            Text(
                                                "${prov.name} (${prov.models.size})",
                                                style = MaterialTheme.typography.labelSmall,
                                                maxLines = 1,
                                            )
                                        },
                                    )
                                }
                            }
                        }
                    }
                    if (filteredSelected.isNotEmpty() && modelFilter.isBlank()) {
                        item(key = "selected-models-header") {
                            Text(
                                tr(R.string.controls_selected_models_title, filteredSelected.size),
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        val uniqueSelected = filteredSelected.distinctBy { "${it.provider}::${it.model}" }
                        items(uniqueSelected.size, key = { "sel:${uniqueSelected[it].provider}:${uniqueSelected[it].model}" }) { qIdx ->
                            val itemModel = uniqueSelected[qIdx]
                            val isCurrent = itemModel.model == controls.model && (controls.provider.isBlank() || itemModel.provider.isBlank() || itemModel.provider == controls.provider)
                            val modelKey = "${itemModel.provider}::${itemModel.model}"
                            val isCurated = modelKey in curatedKeySet
                            Surface(
                                shape = RoundedCornerShape(10.dp),
                                color = if (isCurrent) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .testTag("SelectedModelRow_${itemModel.provider}_${itemModel.model}")
                                    .clickable(enabled = !controls.saving) {
                                        onUpdateControls(itemModel.model, itemModel.provider.ifBlank { null }, null, null)
                                    },
                            ) {
                                Row(
                                    Modifier.fillMaxWidth().padding(start = 12.dp, end = 6.dp, top = 8.dp, bottom = 8.dp),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Column(Modifier.weight(1f)) {
                                        Text(
                                            itemModel.model,
                                            style = MaterialTheme.typography.bodyMedium,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        if (selectedProviderSlug == null) {
                                            val pName = providerNames[itemModel.provider] ?: itemModel.provider
                                            if (pName.isNotBlank()) {
                                                Text(
                                                    pName,
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                    maxLines = 1,
                                                    overflow = TextOverflow.Ellipsis,
                                                )
                                            }
                                        }
                                    }
                                    if (isCurrent) {
                                        Text("✓", color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(horizontal = 4.dp))
                                    }
                                    if (itemModel.provider.isNotBlank()) {
                                        IconButton(
                                            onClick = {
                                                if (isCurated) onRemoveSelectedModel(itemModel.provider, itemModel.model)
                                                else onAddSelectedModel(itemModel.provider, itemModel.model)
                                            },
                                            modifier = Modifier
                                                .size(34.dp)
                                                .testTag("ToggleSelectedModel_${itemModel.provider}_${itemModel.model}"),
                                        ) {
                                            Text(
                                                if (isCurated) "★" else "+",
                                                color = if (isCurated) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                    if (allModelsCount > 3) {
                        item(key = "model-search-input") {
                            OutlinedTextField(
                                value = modelFilter,
                                onValueChange = { modelFilter = it },
                                placeholder = { Text(tr(R.string.controls_model_search)) },
                                singleLine = true,
                                trailingIcon = if (modelFilter.isNotBlank()) {
                                    {
                                        TextButton(onClick = { modelFilter = "" }) { Text("×") }
                                    }
                                } else null,
                                modifier = Modifier.fillMaxWidth().testTag("ModelSearchInput"),
                            )
                        }
                    }
                    val expandedCatalog = modelFilter.isNotBlank() || showAllModels || selectedProviderSlug != null || displayedSelectedModels.isEmpty()
                    if (modelFilter.isBlank() && selectedProviderSlug == null && displayedSelectedModels.isNotEmpty() && allModelsCount > displayedSelectedModels.size) {
                        item(key = "toggle-all-models") {
                            TextButton(
                                onClick = { showAllModels = !showAllModels },
                                modifier = Modifier.fillMaxWidth().testTag("ToggleAllModelsButton"),
                            ) {
                                Text(
                                    if (showAllModels) tr(R.string.controls_hide_all_models)
                                    else tr(R.string.controls_show_all_models, allModelsCount),
                                )
                            }
                        }
                    }
                    if (expandedCatalog) {
                        val matchingProviders = controls.providers
                            .distinctBy { it.slug }
                            .filter { selectedProviderSlug == null || it.slug == selectedProviderSlug }
                            .mapNotNull { prov ->
                                val filtered = prov.models.distinct().filter { m ->
                                    val matchesQuery = modelFilter.isBlank() ||
                                        m.contains(modelFilter, ignoreCase = true) ||
                                        prov.name.contains(modelFilter, ignoreCase = true) ||
                                        prov.slug.contains(modelFilter, ignoreCase = true)
                                    val skipAlreadyShown = modelFilter.isBlank() && "${prov.slug}::$m" in filteredSelectedKeys
                                    matchesQuery && !skipAlreadyShown
                                }
                                if (filtered.isEmpty()) null else prov to filtered
                            }
                        if (matchingProviders.isNotEmpty() && modelFilter.isBlank() && filteredSelected.isNotEmpty()) {
                            item(key = "add-models-header") {
                                Text(
                                    tr(R.string.controls_add_models_title),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(top = 4.dp),
                                )
                            }
                        }
                        if (matchingProviders.isEmpty() && (modelFilter.isNotBlank() || filteredSelected.isEmpty())) {
                            item(key = "no-matching-models") {
                                Text(
                                    tr(R.string.controls_no_matching_models),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(vertical = 4.dp),
                                )
                            }
                        }
                        matchingProviders.forEach { (prov, filtered) ->
                            if (selectedProviderSlug == null || modelFilter.isNotBlank()) {
                                item(key = "prov:${prov.slug}") {
                                    Text(
                                        "${prov.name} (${filtered.size})",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.padding(top = 4.dp),
                                    )
                                }
                            }
                            items(filtered.size, key = { "m:${prov.slug}:${filtered[it]}" }) { mIdx ->
                                val modelId = filtered[mIdx]
                                val isCurrent = modelId == controls.model && (controls.provider.isBlank() || prov.slug == controls.provider)
                                val modelKey = "${prov.slug}::$modelId"
                                val isCurated = modelKey in curatedKeySet
                                Surface(
                                    shape = RoundedCornerShape(10.dp),
                                    color = if (isCurrent) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f),
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .testTag("CatalogModelRow_${prov.slug}_$modelId")
                                        .clickable(enabled = !controls.saving) {
                                            if (!isCurated) onSelectAndAddModel(prov.slug, modelId)
                                            else onUpdateControls(modelId, prov.slug, null, null)
                                        },
                                ) {
                                    Row(
                                        Modifier.fillMaxWidth().padding(start = 12.dp, end = 6.dp, top = 8.dp, bottom = 8.dp),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        Text(
                                            modelId,
                                            style = MaterialTheme.typography.bodyMedium,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            modifier = Modifier.weight(1f),
                                        )
                                        if (isCurrent) {
                                            Text("✓", color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(horizontal = 4.dp))
                                        }
                                        IconButton(
                                            onClick = {
                                                if (isCurated) onRemoveSelectedModel(prov.slug, modelId)
                                                else onAddSelectedModel(prov.slug, modelId)
                                            },
                                            modifier = Modifier
                                                .size(34.dp)
                                                .testTag("CatalogToggleModel_${prov.slug}_$modelId"),
                                        ) {
                                            Text(
                                                if (isCurated) "★" else "+",
                                                color = if (isCurated) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                    item { Spacer(Modifier.height(16.dp)) }
                }
            }
        }
        if (chat.unavailable) {
            Text(
                state.networkError ?: tr(R.string.chat_history_unavailable),
                Modifier.padding(12.dp),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
            )
        }
        Box(Modifier.weight(1f).fillMaxWidth()) {
            if (!chat.loading && !chat.unavailable && reversedItems.isEmpty() && chat.window != null) {
                Column(
                    modifier = Modifier.align(Alignment.Center).padding(horizontal = 28.dp).testTag("EmptyChatState"),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Image(
                        painter = painterResource(if (light) R.drawable.ic_hermes else R.drawable.ic_hermes_dark),
                        contentDescription = "Hermes",
                        modifier = Modifier.size(64.dp).clip(RoundedCornerShape(16.dp)),
                        contentScale = ContentScale.Crop,
                    )
                    Text(chat.title.ifBlank { tr(R.string.chat_empty_title) }, style = MaterialTheme.typography.titleMedium)
                    Text(
                        tr(R.string.chat_empty_hint),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(horizontal = 12.dp).testTag("profileHistory"),
                state = timeline,
                reverseLayout = true,
            ) {
                val streamingText = chat.streamingText
                if (!streamingText.isNullOrBlank()) {
                    item(key = "streaming-assistant-bubble") {
                        Surface(
                            shape = RoundedCornerShape(16.dp),
                            tonalElevation = 1.dp,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.35f)),
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 6.dp)
                                .testTag("StreamingAssistantBubble"),
                        ) {
                            Column(
                                Modifier.fillMaxWidth().padding(12.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    CircularProgressIndicator(Modifier.size(12.dp), strokeWidth = 1.8.dp)
                                    val stageLabel = chat.activeTool?.let { tr(R.string.streaming_tool, it) }
                                        ?: tr(R.string.streaming_reply)
                                    Text(
                                        stageLabel,
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.primary,
                                    )
                                }
                                Text(
                                    "$streamingText ▍",
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                        }
                    }
                }
                items(reversedItems.indices.toList(), key = { reversedItems[it].first }) { idx ->
                    val payload = reversedItems[idx].second
                    @Suppress("UNCHECKED_CAST")
                    when {
                        payload is String -> {
                            Box(
                                Modifier.fillMaxWidth().padding(vertical = 8.dp).testTag("DaySeparator"),
                                contentAlignment = Alignment.Center,
                            ) {
                                Surface(
                                    shape = RoundedCornerShape(10.dp),
                                    color = MaterialTheme.colorScheme.surfaceVariant,
                                ) {
                                    Text(
                                        payload,
                                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 3.dp),
                                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                            }
                        }
                        payload is OperationGroupTimelineItem -> {
                            val remoteState = chat.operationGroups[payload.groupKey]
                            val isLazyRemote = payload.inlineSteps.isEmpty() && payload.fromRowId != null && payload.toRowId != null
                            val effectiveSteps = if (payload.inlineSteps.isNotEmpty()) payload.inlineSteps else remoteState?.steps.orEmpty()
                            val canExpand = payload.inlineSteps.isNotEmpty() || isLazyRemote
                            val stepCount = maxOf(payload.count, effectiveSteps.size, remoteState?.total ?: 0)
                            val expanded = expandedOperationGroups[payload.groupKey] == true
                            val baseSummary = if (stepCount == 1) tr(R.string.ops_one) else "› " + trPlural(R.plurals.operations_count, stepCount)
                            val summaryWithTime = if (!payload.timeRangeLabel.isNullOrBlank()) "$baseSummary · ${payload.timeRangeLabel}" else baseSummary
                            val opCtx = LocalContext.current
                            Column(
                                Modifier.fillMaxWidth().padding(vertical = 3.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .heightIn(min = 48.dp)
                                        .clip(RoundedCornerShape(8.dp))
                                        .clickable(enabled = canExpand) {
                                            val next = !expanded
                                            expandedOperationGroups[payload.groupKey] = next
                                            if (next && isLazyRemote && (remoteState == null || (remoteState.steps.isEmpty() && !remoteState.loading && !remoteState.loadedOnce))) {
                                                onLoadOperationGroup(payload.groupKey, payload.fromRowId, payload.toRowId, false)
                                            }
                                        }
                                        .padding(horizontal = 4.dp, vertical = 6.dp)
                                        .testTag("OperationsCollapsedToggle"),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    Text(
                                        if (canExpand) "$summaryWithTime ${if (expanded) "▴" else "▾"}" else summaryWithTime,
                                        style = MaterialTheme.typography.labelSmall,
                                        color = if (payload.failedCount > 0) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                if (expanded) {
                                    when {
                                        isLazyRemote && remoteState?.loading == true && effectiveSteps.isEmpty() -> {
                                            Row(
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .padding(start = 10.dp, top = 4.dp, bottom = 4.dp)
                                                    .testTag("OperationGroupLoading"),
                                                verticalAlignment = Alignment.CenterVertically,
                                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                            ) {
                                                CircularProgressIndicator(
                                                    modifier = Modifier.size(14.dp),
                                                    strokeWidth = 2.dp,
                                                )
                                                Text(
                                                    tr(R.string.ops_loading),
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                )
                                            }
                                        }
                                        isLazyRemote && remoteState?.error != null && effectiveSteps.isEmpty() -> {
                                            Row(
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .padding(start = 10.dp, top = 2.dp, bottom = 2.dp),
                                                verticalAlignment = Alignment.CenterVertically,
                                                horizontalArrangement = Arrangement.SpaceBetween,
                                            ) {
                                                Text(
                                                    remoteState.error.ifBlank { tr(R.string.ops_load_error) },
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = MaterialTheme.colorScheme.error,
                                                    modifier = Modifier.weight(1f),
                                                )
                                                TextButton(
                                                    onClick = {
                                                        onLoadOperationGroup(payload.groupKey, payload.fromRowId, payload.toRowId, false)
                                                    },
                                                    modifier = Modifier.testTag("RetryOperationGroupButton"),
                                                ) {
                                                    Text(tr(R.string.ops_retry), style = MaterialTheme.typography.labelSmall)
                                                }
                                            }
                                        }
                                        isLazyRemote && remoteState != null && remoteState.loadedOnce && effectiveSteps.isEmpty() && !remoteState.loading && remoteState.error == null -> {
                                            Text(
                                                tr(R.string.ops_empty_archived),
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                modifier = Modifier
                                                    .padding(start = 10.dp, top = 2.dp, bottom = 4.dp)
                                                    .testTag("OperationGroupEmpty"),
                                            )
                                        }
                                        effectiveSteps.isNotEmpty() -> {
                                            OperationsTimelineList(
                                                steps = effectiveSteps,
                                                allowCopy = allowExport,
                                                onCopyResult = { text ->
                                                    org.hermesmobile.app.ui.SafeClipboard.copySensitive(opCtx, "operation_result", text)
                                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                                },
                                            )
                                            if (isLazyRemote && remoteState?.error != null) {
                                                Row(
                                                    modifier = Modifier
                                                        .fillMaxWidth()
                                                        .padding(start = 10.dp, top = 2.dp, bottom = 2.dp),
                                                    verticalAlignment = Alignment.CenterVertically,
                                                    horizontalArrangement = Arrangement.SpaceBetween,
                                                ) {
                                                    Text(
                                                        remoteState.error.ifBlank { tr(R.string.ops_load_error) },
                                                        style = MaterialTheme.typography.labelSmall,
                                                        color = MaterialTheme.colorScheme.error,
                                                        modifier = Modifier.weight(1f),
                                                    )
                                                    TextButton(
                                                        onClick = {
                                                            onLoadOperationGroup(payload.groupKey, payload.fromRowId, payload.toRowId, true)
                                                        },
                                                        modifier = Modifier.testTag("RetryOperationGroupButton"),
                                                    ) {
                                                        Text(tr(R.string.ops_retry), style = MaterialTheme.typography.labelSmall)
                                                    }
                                                }
                                            }
                                            if (isLazyRemote && remoteState != null && remoteState.hasMore) {
                                                TextButton(
                                                    onClick = {
                                                        onLoadOperationGroup(payload.groupKey, payload.fromRowId, payload.toRowId, true)
                                                    },
                                                    enabled = !remoteState.loading,
                                                    modifier = Modifier
                                                        .padding(start = 6.dp)
                                                        .testTag("LoadMoreOperationsButton"),
                                                ) {
                                                    Text(
                                                        if (remoteState.loading) tr(R.string.ops_loading)
                                                        else tr(R.string.ops_load_more, effectiveSteps.size, maxOf(remoteState.total, payload.count)),
                                                        style = MaterialTheme.typography.labelSmall,
                                                    )
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        else -> {
                            val triple = payload as Triple<JSONObject, MessagePresentation, String?>
                            val row = triple.first
                            val message = triple.second
                            val hmLabel = triple.third
                            val rawId = row.opt("id").takeIf { it != null && it != JSONObject.NULL }
                                ?: row.opt("row_id").takeIf { it != null && it != JSONObject.NULL }
                            // Audit fix (0.2.30): Bridge supports > 2000-char chunked WAV TTS up to 32_000 chars.
                            // R14-42: Disable standalone TTS while Live Voice is active.
                            val canSpeak = state.writesEnabled && liveVoicePhase == LiveVoicePhase.IDLE && rawId != null &&
                                message.role == "assistant" && message.text.length in 1..32_000
                            PresentedMessage(
                                message,
                                light,
                                onSpeak = { if (rawId != null) onSpeakMessage(rawId) },
                                speechActionLabel = tr(R.string.speak_label),
                                speechActionVisible = canSpeak,
                                timestampLabel = hmLabel,
                                highlighted = searchOpen && searchQuery.isNotBlank() && idx == activeSearchIndex,
                                allowCopy = allowExport,
                                allowCache = !isPrivateProfile,
                                attachments = {
                                    if (message.replyImages.isNotEmpty()) {
                                        val downloadImageLabel = tr(R.string.media_download_image)
                                        val downloadingLabel = tr(R.string.file_downloading)
                                        val retryLabel = tr(R.string.list_retry)
                                        val tapToDownloadLabel = tr(R.string.media_tap_to_download)
                                        Column(
                                            Modifier.fillMaxWidth().padding(top = 6.dp),
                                            verticalArrangement = Arrangement.spacedBy(8.dp),
                                        ) {
                                            message.replyImages.forEach { img ->
                                                key(img.mediaId) {
                                                    val bmpKey = "${chat.key.profileRef}:${img.mediaId}"
                                                    var bitmap by remember(bmpKey) { mutableStateOf(ReplyBitmapCache.get(bmpKey)) }
                                                    var rawImageBytes by remember(bmpKey) { mutableStateOf<ByteArray?>(null) }
                                                    var downloading by remember(bmpKey) { mutableStateOf(false) }
                                                    var loadErrorText by remember(bmpKey) { mutableStateOf<String?>(null) }
                                                    val sizeLabel = when {
                                                        img.size >= 1024 * 1024 -> String.format("%.1f MB", img.size / (1024.0 * 1024.0))
                                                        img.size >= 1024 -> "${(img.size / 1024).coerceAtLeast(1)} KB"
                                                        img.size > 0 -> "${img.size} B"
                                                        else -> ""
                                                    }
                                                    // Cache-only peek on mount: zero network traffic until user taps Download.
                                                    LaunchedEffect(chat.key.profileRef, img.mediaId) {
                                                        if (bitmap != null && (!isPrivateProfile || rawImageBytes != null)) return@LaunchedEffect
                                                        val cacheGen = ReplyBitmapCache.currentGeneration()
                                                        val cachedBytes = onPeekCachedReplyMedia(chat.key.profileRef, img.mediaId)
                                                        if (cachedBytes != null) {
                                                            if (isPrivateProfile) rawImageBytes = cachedBytes
                                                            if (bitmap == null) {
                                                                val decoded = withContext(Dispatchers.IO) {
                                                                    ReplyBitmapCache.decodeDownsampled(cachedBytes)
                                                                }
                                                                if (decoded != null && ReplyBitmapCache.currentGeneration() == cacheGen) {
                                                                    if (!isPrivateProfile) {
                                                                        ReplyBitmapCache.putIfGeneration(cacheGen, bmpKey, decoded)
                                                                    }
                                                                    bitmap = decoded
                                                                }
                                                            }
                                                        }
                                                    }
                                                    val fallbackImgErr = tr(R.string.image_load_failed, img.filename)
                                                    val startDownload = {
                                                        if (!downloading) {
                                                            downloading = true
                                                            loadErrorText = null
                                                            uiScope.launch {
                                                                try {
                                                                    val cacheGen = ReplyBitmapCache.currentGeneration()
                                                                    val result = withContext(Dispatchers.IO) {
                                                                        if (onLoadReplyMediaDetailed != null) {
                                                                            onLoadReplyMediaDetailed(chat.key.profileRef, img.mediaId)
                                                                        } else {
                                                                            val bytes = onLoadReplyImage(chat.key.profileRef, img.mediaId)
                                                                            if (bytes != null) Result.success(bytes) else Result.failure(java.io.IOException())
                                                                        }
                                                                    }
                                                                    val raw = result.getOrNull()
                                                                    if (raw != null) {
                                                                        if (isPrivateProfile) rawImageBytes = raw
                                                                        val decoded = withContext(Dispatchers.IO) {
                                                                            ReplyBitmapCache.decodeDownsampled(raw)
                                                                        }
                                                                        if (decoded != null && ReplyBitmapCache.currentGeneration() == cacheGen) {
                                                                            if (!isPrivateProfile) {
                                                                                ReplyBitmapCache.putIfGeneration(cacheGen, bmpKey, decoded)
                                                                            }
                                                                            bitmap = decoded
                                                                        } else {
                                                                            loadErrorText = fallbackImgErr
                                                                        }
                                                                    } else {
                                                                        val specific = onFormatReplyMediaError(result.exceptionOrNull())
                                                                        loadErrorText = specific.ifBlank { fallbackImgErr }
                                                                    }
                                                                } finally {
                                                                    downloading = false
                                                                }
                                                            }
                                                        }
                                                    }
                                                    val loaded = bitmap
                                                    if (loaded != null) {
                                                        Surface(
                                                            shape = RoundedCornerShape(12.dp),
                                                            tonalElevation = 1.dp,
                                                            modifier = Modifier
                                                                .fillMaxWidth()
                                                                .clip(RoundedCornerShape(12.dp))
                                                                .clickable {
                                                                    val bytes = rawImageBytes
                                                                    if (bytes != null && onPreviewImageBytes != null) {
                                                                        onPreviewImageBytes(loaded, bytes, img.mime, img.filename)
                                                                    } else if (!isPrivateProfile && onPreviewImageBytes != null) {
                                                                        uiScope.launch {
                                                                            val fetched = withContext(Dispatchers.IO) {
                                                                                onPeekCachedReplyMedia(chat.key.profileRef, img.mediaId)
                                                                                    ?: onLoadReplyImage(chat.key.profileRef, img.mediaId)
                                                                            }
                                                                            if (fetched != null) {
                                                                                onPreviewImageBytes(loaded, fetched, img.mime, img.filename)
                                                                            } else {
                                                                                onPreviewBitmap(loaded)
                                                                            }
                                                                        }
                                                                    } else {
                                                                        onPreviewBitmap(loaded)
                                                                    }
                                                                },
                                                        ) {
                                                            Image(
                                                                bitmap = loaded.asImageBitmap(),
                                                                contentDescription = img.filename,
                                                                modifier = Modifier.fillMaxWidth().heightIn(min = 180.dp, max = 300.dp),
                                                                contentScale = ContentScale.Fit,
                                                            )
                                                        }
                                                    } else {
                                                        Surface(
                                                            shape = RoundedCornerShape(12.dp),
                                                            tonalElevation = 2.dp,
                                                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                                                            modifier = Modifier
                                                                .fillMaxWidth()
                                                                .clip(RoundedCornerShape(12.dp))
                                                                .clickable(enabled = !downloading, onClick = startDownload)
                                                                .testTag("ReplyImageDownloadCard"),
                                                        ) {
                                                            Column(
                                                                Modifier.fillMaxWidth().padding(12.dp),
                                                                verticalArrangement = Arrangement.spacedBy(8.dp),
                                                            ) {
                                                                Text(
                                                                    if (sizeLabel.isNotEmpty()) "${img.filename} · $sizeLabel" else img.filename,
                                                                    style = MaterialTheme.typography.bodySmall,
                                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                    maxLines = 1,
                                                                    overflow = TextOverflow.Ellipsis,
                                                                )
                                                                if (loadErrorText != null) {
                                                                    Text(
                                                                        loadErrorText.orEmpty(),
                                                                        style = MaterialTheme.typography.bodySmall,
                                                                        color = MaterialTheme.colorScheme.error,
                                                                    )
                                                                } else if (!downloading) {
                                                                    Text(
                                                                        tapToDownloadLabel,
                                                                        style = MaterialTheme.typography.labelSmall,
                                                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                    )
                                                                }
                                                                FilledTonalButton(
                                                                    enabled = !downloading,
                                                                    onClick = startDownload,
                                                                    modifier = Modifier
                                                                        .fillMaxWidth()
                                                                        .heightIn(min = 42.dp)
                                                                        .testTag("ReplyImageDownloadButton"),
                                                                ) {
                                                                    if (downloading) {
                                                                        CircularProgressIndicator(
                                                                            modifier = Modifier.size(16.dp),
                                                                            strokeWidth = 2.dp,
                                                                        )
                                                                        Spacer(Modifier.size(8.dp))
                                                                        Text(downloadingLabel)
                                                                    } else {
                                                                        Text(if (loadErrorText != null) retryLabel else downloadImageLabel)
                                                                    }
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    if (message.replyVideos.isNotEmpty()) {
                                        val ctx = LocalContext.current
                                        val videoErrorLabel = tr(R.string.video_error)
                                        val saveLabel = tr(R.string.video_save_gallery)
                                        val shareLabel = tr(R.string.file_share)
                                        val playLabel = tr(R.string.video_play)
                                        val loadingLabel = tr(R.string.file_downloading)
                                        val downloadVideoLabel = tr(R.string.media_download_video)
                                        val tapToDownloadLabel = tr(R.string.media_tap_to_download)
                                        val retryLabel = tr(R.string.list_retry)
                                        Column(
                                            Modifier.fillMaxWidth().padding(top = 6.dp),
                                            verticalArrangement = Arrangement.spacedBy(8.dp),
                                        ) {
                                            message.replyVideos.forEach { vid ->
                                                key(vid.mediaId) {
                                                    var busy by remember(vid.mediaId) { mutableStateOf(false) }
                                                    var downloadFailed by remember(vid.mediaId) { mutableStateOf(false) }
                                                    var cachedFile by remember(vid.mediaId) { mutableStateOf<File?>(null) }
                                                    var ramVideoBytes by remember(vid.mediaId) { mutableStateOf<ByteArray?>(null) }
                                                    var thumbBmp by remember(vid.mediaId) { mutableStateOf<Bitmap?>(null) }
                                                    var durationSec by remember(vid.mediaId) { mutableStateOf<Long?>(null) }
                                                    val sizeLabel = when {
                                                        vid.size >= 1024 * 1024 -> String.format("%.1f MB", vid.size / (1024.0 * 1024.0))
                                                        vid.size >= 1024 -> "${(vid.size / 1024).coerceAtLeast(1)} KB"
                                                        vid.size > 0 -> "${vid.size} B"
                                                        else -> ""
                                                    }
                                                    fun extractMeta(file: File): Pair<Bitmap?, Long?> {
                                                        val mmr = MediaMetadataRetriever()
                                                        var frame: Bitmap? = null
                                                        var durMs: Long? = null
                                                        try {
                                                            mmr.setDataSource(file.absolutePath)
                                                            durMs = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
                                                            frame = if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O_MR1) {
                                                                mmr.getScaledFrameAtTime(0L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 640, 360)
                                                            } else {
                                                                mmr.getFrameAtTime(0L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                                                            }
                                                        } catch (_: Exception) {
                                                        } finally {
                                                            runCatching { mmr.release() }
                                                        }
                                                        return frame to durMs?.let { (it / 1000L).coerceAtLeast(0L) }
                                                    }
                                                    fun extractMetaFromRam(rawBytes: ByteArray): Pair<Bitmap?, Long?> {
                                                        val mmr = MediaMetadataRetriever()
                                                        var frame: Bitmap? = null
                                                        var durMs: Long? = null
                                                        try {
                                                            mmr.setDataSource(org.hermesmobile.app.ui.components.ByteArrayMediaDataSource(rawBytes))
                                                            durMs = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
                                                            frame = if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O_MR1) {
                                                                mmr.getScaledFrameAtTime(0L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 640, 360)
                                                            } else {
                                                                mmr.getFrameAtTime(0L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                                                            }
                                                        } catch (_: Exception) {
                                                        } finally {
                                                            runCatching { mmr.release() }
                                                        }
                                                        return frame to durMs?.let { (it / 1000L).coerceAtLeast(0L) }
                                                    }
                                                    // Local-cache-only check on mount: encrypted store only (zero plaintext video residue).
                                                    LaunchedEffect(chat.key.profileRef, vid.mediaId) {
                                                        if (cachedFile != null || currentIsPrivateProfile) return@LaunchedEffect
                                                        val videoGen = MediaShareActions.currentVideoClearGeneration()
                                                        val cachedBytes = onPeekCachedReplyMedia(chat.key.profileRef, vid.mediaId)
                                                        if (cachedBytes != null && !currentIsPrivateProfile) {
                                                            val prepared = try {
                                                                withContext(Dispatchers.IO) {
                                                                    val file = MediaShareActions.cacheReplyVideo(ctx, vid.mediaId, vid.mime, cachedBytes, expectedGen = videoGen)
                                                                    val meta = extractMeta(file)
                                                                    Triple(file, meta.first, meta.second)
                                                                }
                                                            } catch (c: kotlinx.coroutines.CancellationException) {
                                                                throw c
                                                            } catch (_: Exception) {
                                                                null
                                                            }
                                                            if (prepared != null && !currentIsPrivateProfile && MediaShareActions.currentVideoClearGeneration() == videoGen) {
                                                                cachedFile = prepared.first
                                                                thumbBmp = prepared.second
                                                                durationSec = prepared.third
                                                            }
                                                        }
                                                    }
                                                    fun downloadVideo(autoPlay: Boolean) {
                                                        if (busy) return
                                                        busy = true
                                                        downloadFailed = false
                                                        val videoGen = MediaShareActions.currentVideoClearGeneration()
                                                        uiScope.launch {
                                                            try {
                                                                val raw = withContext(Dispatchers.IO) {
                                                                    onLoadReplyImage(chat.key.profileRef, vid.mediaId)
                                                                }
                                                                if (raw == null) {
                                                                    downloadFailed = true
                                                                    Toast.makeText(ctx, videoErrorLabel, Toast.LENGTH_SHORT).show()
                                                                } else if (currentIsPrivateProfile) {
                                                                    // Sealed mode: NEVER write video to disk — extract thumbnail & play strictly from RAM.
                                                                    val meta = withContext(Dispatchers.IO) { extractMetaFromRam(raw) }
                                                                    ramVideoBytes = raw
                                                                    thumbBmp = meta.first
                                                                    durationSec = meta.second
                                                                    if (autoPlay) {
                                                                        onPreviewVideo(ActiveVideoPreview(ramBytes = raw, mime = vid.mime, filename = vid.filename, sourceKey = chat.key))
                                                                    }
                                                                } else {
                                                                    val prepared = withContext(Dispatchers.IO) {
                                                                        val file = MediaShareActions.cacheReplyVideo(ctx, vid.mediaId, vid.mime, raw, expectedGen = videoGen)
                                                                        val meta = extractMeta(file)
                                                                        Triple(file, meta.first, meta.second)
                                                                    }
                                                                    cachedFile = prepared.first
                                                                    thumbBmp = prepared.second
                                                                    durationSec = prepared.third
                                                                    if (autoPlay) {
                                                                        onPreviewVideo(ActiveVideoPreview(file = prepared.first, mime = vid.mime, filename = vid.filename, sourceKey = chat.key))
                                                                    }
                                                                }
                                                            } catch (c: kotlinx.coroutines.CancellationException) {
                                                                throw c
                                                            } catch (_: Exception) {
                                                                downloadFailed = true
                                                                Toast.makeText(ctx, videoErrorLabel, Toast.LENGTH_SHORT).show()
                                                            } finally {
                                                                busy = false
                                                            }
                                                        }
                                                    }
                                                    val openOrDownload = {
                                                        val ramReady = ramVideoBytes
                                                        val ready = cachedFile
                                                        if (isPrivateProfile && ramReady != null) {
                                                            onPreviewVideo(ActiveVideoPreview(ramBytes = ramReady, mime = vid.mime, filename = vid.filename, sourceKey = chat.key))
                                                        } else if (!isPrivateProfile && ready != null && ready.isFile) {
                                                            onPreviewVideo(ActiveVideoPreview(file = ready, mime = vid.mime, filename = vid.filename, sourceKey = chat.key))
                                                        } else {
                                                            downloadVideo(autoPlay = false)
                                                        }
                                                    }
                                                    val videoReady = if (isPrivateProfile) {
                                                        ramVideoBytes != null
                                                    } else {
                                                        cachedFile != null && cachedFile!!.isFile
                                                    }
                                                    Surface(
                                                        shape = RoundedCornerShape(12.dp),
                                                        tonalElevation = 2.dp,
                                                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                                                        modifier = Modifier.fillMaxWidth().testTag("ReplyVideoCard"),
                                                    ) {
                                                        Column(Modifier.fillMaxWidth()) {
                                                            Box(
                                                                modifier = Modifier
                                                                    .fillMaxWidth()
                                                                    .aspectRatio(16f / 9f)
                                                                    .background(Color.Black.copy(alpha = 0.88f))
                                                                    .clickable(enabled = !busy, onClick = openOrDownload),
                                                                contentAlignment = Alignment.Center,
                                                            ) {
                                                                val frame = thumbBmp
                                                                if (frame != null) {
                                                                    Image(
                                                                        bitmap = frame.asImageBitmap(),
                                                                        contentDescription = vid.filename,
                                                                        modifier = Modifier.fillMaxSize(),
                                                                        contentScale = ContentScale.Crop,
                                                                    )
                                                                }
                                                                if (videoReady) {
                                                                    Surface(
                                                                        shape = CircleShape,
                                                                        color = Color.Black.copy(alpha = 0.62f),
                                                                        modifier = Modifier.size(56.dp),
                                                                    ) {
                                                                        Box(contentAlignment = Alignment.Center) {
                                                                            Icon(
                                                                                Icons.Default.PlayArrow,
                                                                                contentDescription = playLabel,
                                                                                tint = Color.White,
                                                                                modifier = Modifier.size(34.dp),
                                                                            )
                                                                        }
                                                                    }
                                                                } else {
                                                                    Column(
                                                                        horizontalAlignment = Alignment.CenterHorizontally,
                                                                        verticalArrangement = Arrangement.spacedBy(6.dp),
                                                                    ) {
                                                                        Surface(
                                                                            shape = CircleShape,
                                                                            color = Color.Black.copy(alpha = 0.68f),
                                                                            modifier = Modifier.size(56.dp),
                                                                        ) {
                                                                            Box(contentAlignment = Alignment.Center) {
                                                                                if (busy) {
                                                                                    CircularProgressIndicator(
                                                                                        modifier = Modifier.size(24.dp),
                                                                                        strokeWidth = 2.5.dp,
                                                                                        color = Color.White,
                                                                                    )
                                                                                } else {
                                                                                    Text(
                                                                                        "↓",
                                                                                        color = Color.White,
                                                                                        fontSize = 26.sp,
                                                                                        fontWeight = FontWeight.Bold,
                                                                                    )
                                                                                }
                                                                            }
                                                                        }
                                                                        Text(
                                                                            if (busy) loadingLabel else if (sizeLabel.isNotEmpty()) sizeLabel else tapToDownloadLabel,
                                                                            color = Color.White.copy(alpha = 0.9f),
                                                                            style = MaterialTheme.typography.labelSmall,
                                                                        )
                                                                    }
                                                                }
                                                                durationSec?.let { secs ->
                                                                    val mm = secs / 60
                                                                    val ss = secs % 60
                                                                    Surface(
                                                                        shape = RoundedCornerShape(6.dp),
                                                                        color = Color.Black.copy(alpha = 0.7f),
                                                                        modifier = Modifier.align(Alignment.BottomEnd).padding(8.dp),
                                                                    ) {
                                                                        Text(
                                                                            String.format("%d:%02d", mm, ss),
                                                                            color = Color.White,
                                                                            style = MaterialTheme.typography.labelSmall,
                                                                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                                                        )
                                                                    }
                                                                }
                                                            }
                                                            Column(
                                                                Modifier.fillMaxWidth().padding(10.dp),
                                                                verticalArrangement = Arrangement.spacedBy(8.dp),
                                                            ) {
                                                                Text(
                                                                    if (sizeLabel.isNotEmpty()) "${vid.filename} · $sizeLabel" else vid.filename,
                                                                    style = MaterialTheme.typography.bodySmall,
                                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                    maxLines = 1,
                                                                    overflow = TextOverflow.Ellipsis,
                                                                )
                                                                if (!videoReady) {
                                                                    FilledTonalButton(
                                                                        enabled = !busy,
                                                                        onClick = { downloadVideo(autoPlay = false) },
                                                                        modifier = Modifier
                                                                            .fillMaxWidth()
                                                                            .heightIn(min = 42.dp)
                                                                            .testTag("ReplyVideoDownloadButton"),
                                                                    ) {
                                                                        Text(
                                                                            when {
                                                                                busy -> loadingLabel
                                                                                downloadFailed -> retryLabel
                                                                                else -> downloadVideoLabel
                                                                            },
                                                                        )
                                                                    }
                                                                } else if (allowExport) {
                                                                    Row(
                                                                        Modifier.fillMaxWidth(),
                                                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                                                    ) {
                                                                        OutlinedButton(
                                                                            enabled = !busy,
                                                                            onClick = {
                                                                                pendingExport = PendingExportRequest(
                                                                                    kind = PendingExportKind.SAVE_VIDEO,
                                                                                    filename = vid.filename,
                                                                                    onConfirm = {
                                                                                        if (!currentAllowExport) return@PendingExportRequest
                                                                                        val guard = org.hermesmobile.app.ui.components.ExportGrantGate.captureToken(
                                                                                            chat.key.profileRef,
                                                                                            "${chat.key.profileRef}|${chat.key.sessionId}",
                                                                                        ) ?: return@PendingExportRequest
                                                                                        val gen = exportGen
                                                                                        busy = true
                                                                                        val job = uiScope.launch {
                                                                                            try {
                                                                                                val raw = ramVideoBytes ?: withContext(Dispatchers.IO) {
                                                                                                    cachedFile?.takeIf { it.isFile }?.readBytes()
                                                                                                        ?: onLoadReplyImage(chat.key.profileRef, vid.mediaId)
                                                                                                }
                                                                                                if (!currentAllowExport || exportGen != gen) return@launch
                                                                                                if (raw == null) {
                                                                                                    Toast.makeText(ctx, videoErrorLabel, Toast.LENGTH_SHORT).show()
                                                                                                } else {
                                                                                                    val res = withContext(Dispatchers.IO) {
                                                                                                        MediaShareActions.saveVideoToGallery(ctx, raw, vid.mime, vid.filename, exportGuard = guard)
                                                                                                    }
                                                                                                    if (currentAllowExport && exportGen == gen) {
                                                                                                        Toast.makeText(ctx, res.getOrElse { videoErrorLabel }, Toast.LENGTH_LONG).show()
                                                                                                    }
                                                                                                }
                                                                                            } finally {
                                                                                                busy = false
                                                                                            }
                                                                                        }
                                                                                        activeExportJobs.add(job)
                                                                                        job.invokeOnCompletion { activeExportJobs.remove(job) }
                                                                                    },
                                                                                )
                                                                            },
                                                                            modifier = Modifier.weight(1f).heightIn(min = 42.dp),
                                                                        ) {
                                                                            Text(if (busy) loadingLabel else saveLabel)
                                                                        }
                                                                        OutlinedButton(
                                                                            enabled = !busy,
                                                                            onClick = {
                                                                                pendingExport = PendingExportRequest(
                                                                                    kind = PendingExportKind.SHARE,
                                                                                    filename = vid.filename,
                                                                                    onConfirm = {
                                                                                        if (!currentAllowExport) return@PendingExportRequest
                                                                                        val guard = org.hermesmobile.app.ui.components.ExportGrantGate.captureToken(
                                                                                            chat.key.profileRef,
                                                                                            "${chat.key.profileRef}|${chat.key.sessionId}",
                                                                                        ) ?: return@PendingExportRequest
                                                                                        val gen = exportGen
                                                                                        busy = true
                                                                                        val job = uiScope.launch {
                                                                                            try {
                                                                                                val raw = ramVideoBytes ?: withContext(Dispatchers.IO) {
                                                                                                    cachedFile?.takeIf { it.isFile }?.readBytes()
                                                                                                        ?: onLoadReplyImage(chat.key.profileRef, vid.mediaId)
                                                                                                }
                                                                                                if (!currentAllowExport || exportGen != gen) return@launch
                                                                                                if (raw == null) {
                                                                                                    Toast.makeText(ctx, videoErrorLabel, Toast.LENGTH_SHORT).show()
                                                                                                } else {
                                                                                                    val res = withContext(Dispatchers.IO) {
                                                                                                        MediaShareActions.shareBytes(ctx, raw, vid.mime, vid.filename, exportGuard = guard)
                                                                                                    }
                                                                                                    if (currentAllowExport && exportGen == gen && res.isFailure) {
                                                                                                        Toast.makeText(ctx, videoErrorLabel, Toast.LENGTH_SHORT).show()
                                                                                                    }
                                                                                                }
                                                                                            } finally {
                                                                                                busy = false
                                                                                            }
                                                                                        }
                                                                                        activeExportJobs.add(job)
                                                                                        job.invokeOnCompletion { activeExportJobs.remove(job) }
                                                                                    },
                                                                                )
                                                                            },
                                                                            modifier = Modifier.weight(1f).heightIn(min = 42.dp),
                                                                        ) {
                                                                            Text(shareLabel)
                                                                        }
                                                                    }
                                                                } else {
                                                                    FilledTonalButton(
                                                                        enabled = !busy,
                                                                        onClick = openOrDownload,
                                                                        modifier = Modifier.fillMaxWidth().heightIn(min = 42.dp),
                                                                    ) { Text(playLabel) }
                                                                    Row(
                                                                        Modifier.fillMaxWidth(),
                                                                        verticalAlignment = Alignment.CenterVertically,
                                                                        horizontalArrangement = Arrangement.SpaceBetween,
                                                                    ) {
                                                                        Text(
                                                                            tr(R.string.private_export_blocked_hint),
                                                                            style = MaterialTheme.typography.labelSmall,
                                                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                            modifier = Modifier.weight(1f),
                                                                        )
                                                                        TextButton(onClick = onRequestTogglePrivateExport) {
                                                                            Text(tr(R.string.private_export_unlock_action))
                                                                        }
                                                                    }
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    if (message.replyFiles.isNotEmpty()) {
                                        val ctx = LocalContext.current
                                        val openLabel = tr(R.string.file_open)
                                        val noAppLabel = tr(R.string.file_no_app_error)
                                        val downloadLabel = tr(R.string.file_download)
                                        val shareLabel = tr(R.string.file_share)
                                        val downloadingLabel = tr(R.string.file_downloading)
                                        val downloadErrorLabel = tr(R.string.file_download_error)
                                        Column(
                                            Modifier.fillMaxWidth().padding(top = 6.dp),
                                            verticalArrangement = Arrangement.spacedBy(8.dp),
                                        ) {
                                            message.replyFiles.forEach { file ->
                                                key(file.mediaId) {
                                                    var busy by remember(file.mediaId) { mutableStateOf(false) }
                                                    val ext = file.filename.substringAfterLast('.', "").uppercase().take(6).ifBlank { "FILE" }
                                                    val sizeLabel = when {
                                                        file.size >= 1024 * 1024 -> String.format("%.1f MB", file.size / (1024.0 * 1024.0))
                                                        file.size >= 1024 -> "${(file.size / 1024).coerceAtLeast(1)} KB"
                                                        file.size > 0 -> "${file.size} B"
                                                        else -> ""
                                                    }
                                                    fun runFileExport(kind: PendingExportKind) {
                                                        pendingExport = PendingExportRequest(
                                                            kind = kind,
                                                            filename = file.filename,
                                                            onConfirm = {
                                                                if (!currentAllowExport) return@PendingExportRequest
                                                                val guard = org.hermesmobile.app.ui.components.ExportGrantGate.captureToken(
                                                                    chat.key.profileRef,
                                                                    "${chat.key.profileRef}|${chat.key.sessionId}",
                                                                ) ?: return@PendingExportRequest
                                                                val gen = exportGen
                                                                busy = true
                                                                val job = uiScope.launch {
                                                                    try {
                                                                        val fetchRes = withContext(Dispatchers.IO) {
                                                                            if (onLoadReplyMediaDetailed != null) {
                                                                                onLoadReplyMediaDetailed(chat.key.profileRef, file.mediaId)
                                                                            } else {
                                                                                val bytes = onLoadReplyImage(chat.key.profileRef, file.mediaId)
                                                                                if (bytes != null) Result.success(bytes) else Result.failure(java.io.IOException())
                                                                            }
                                                                        }
                                                                        if (!currentAllowExport || exportGen != gen) return@launch
                                                                        val raw = fetchRes.getOrNull()
                                                                        if (raw == null) {
                                                                            val msg = onFormatReplyMediaError(fetchRes.exceptionOrNull()).ifBlank { downloadErrorLabel }
                                                                            Toast.makeText(ctx, msg, Toast.LENGTH_LONG).show()
                                                                        } else {
                                                                            when (kind) {
                                                                                PendingExportKind.OPEN_FILE -> {
                                                                                    val res = withContext(Dispatchers.IO) {
                                                                                        MediaShareActions.openFileWithSystemApp(ctx, raw, file.mime, file.filename, exportGuard = guard)
                                                                                    }
                                                                                    if (currentAllowExport && exportGen == gen && res.isFailure) {
                                                                                        val errMsg = if (res.exceptionOrNull()?.message == "NO_APP_TO_OPEN") noAppLabel else downloadErrorLabel
                                                                                        Toast.makeText(ctx, errMsg, Toast.LENGTH_LONG).show()
                                                                                    }
                                                                                }
                                                                                PendingExportKind.SAVE_FILE -> {
                                                                                    val res = withContext(Dispatchers.IO) {
                                                                                        MediaShareActions.saveBytesToDownloads(ctx, raw, file.mime, file.filename, exportGuard = guard)
                                                                                    }
                                                                                    if (currentAllowExport && exportGen == gen) {
                                                                                        val msg = res.getOrElse { downloadErrorLabel }
                                                                                        Toast.makeText(ctx, msg, Toast.LENGTH_LONG).show()
                                                                                    }
                                                                                }
                                                                                else -> {
                                                                                    val res = withContext(Dispatchers.IO) {
                                                                                        MediaShareActions.shareBytes(ctx, raw, file.mime, file.filename, exportGuard = guard)
                                                                                    }
                                                                                    if (currentAllowExport && exportGen == gen && res.isFailure) {
                                                                                        Toast.makeText(ctx, downloadErrorLabel, Toast.LENGTH_SHORT).show()
                                                                                    }
                                                                                }
                                                                            }
                                                                        }
                                                                    } finally {
                                                                        busy = false
                                                                    }
                                                                }
                                                                activeExportJobs.add(job)
                                                                job.invokeOnCompletion { activeExportJobs.remove(job) }
                                                            },
                                                        )
                                                    }
                                                    Surface(
                                                        shape = RoundedCornerShape(12.dp),
                                                        tonalElevation = 2.dp,
                                                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                                                        modifier = Modifier.fillMaxWidth().testTag("ReplyFileCard"),
                                                    ) {
                                                        Column(
                                                            Modifier.fillMaxWidth().padding(12.dp),
                                                            verticalArrangement = Arrangement.spacedBy(8.dp),
                                                        ) {
                                                            Row(
                                                                Modifier.fillMaxWidth(),
                                                                verticalAlignment = Alignment.CenterVertically,
                                                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                                                            ) {
                                                                Icon(
                                                                    Icons.Default.Description,
                                                                    contentDescription = ext,
                                                                    tint = MaterialTheme.colorScheme.primary,
                                                                    modifier = Modifier.size(28.dp),
                                                                )
                                                                Column(Modifier.weight(1f)) {
                                                                    Text(
                                                                        file.filename,
                                                                        style = MaterialTheme.typography.bodyMedium,
                                                                        maxLines = 2,
                                                                        overflow = TextOverflow.Ellipsis,
                                                                    )
                                                                    Text(
                                                                        if (sizeLabel.isNotEmpty()) "$ext · $sizeLabel" else ext,
                                                                        style = MaterialTheme.typography.labelSmall,
                                                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                    )
                                                                }
                                                                if (busy) {
                                                                    CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                                                                }
                                                            }
                                                            if (allowExport) {
                                                                Row(
                                                                    Modifier.fillMaxWidth(),
                                                                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                                                                ) {
                                                                    FilledTonalButton(
                                                                        enabled = !busy,
                                                                        onClick = { runFileExport(PendingExportKind.OPEN_FILE) },
                                                                        modifier = Modifier.weight(1f).heightIn(min = 44.dp).testTag("ReplyFileOpenButton"),
                                                                    ) {
                                                                        Text(if (busy) downloadingLabel else openLabel, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                                                    }
                                                                    OutlinedButton(
                                                                        enabled = !busy,
                                                                        onClick = { runFileExport(PendingExportKind.SAVE_FILE) },
                                                                        modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                                                                    ) {
                                                                        Text(downloadLabel, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                                                    }
                                                                    OutlinedButton(
                                                                        enabled = !busy,
                                                                        onClick = { runFileExport(PendingExportKind.SHARE) },
                                                                        modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                                                                    ) {
                                                                        Text(shareLabel, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                                                    }
                                                                }
                                                            } else {
                                                                Row(
                                                                    Modifier.fillMaxWidth(),
                                                                    verticalAlignment = Alignment.CenterVertically,
                                                                    horizontalArrangement = Arrangement.SpaceBetween,
                                                                ) {
                                                                    Text(
                                                                        tr(R.string.private_export_blocked_hint),
                                                                        style = MaterialTheme.typography.labelSmall,
                                                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                        modifier = Modifier.weight(1f),
                                                                    )
                                                                    TextButton(onClick = onRequestTogglePrivateExport) {
                                                                        Text(tr(R.string.private_export_unlock_action))
                                                                    }
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                },
                            )
                        }
                    }
                }
                if (chat.window?.hasMore == true) {
                    item(key = "older-loader") {
                        Box(Modifier.fillMaxWidth().padding(vertical = 8.dp), contentAlignment = Alignment.Center) {
                            when {
                                chat.loading -> {
                                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                        CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                                        Text(
                                            tr(R.string.chat_older_loading),
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                }
                                !chat.olderError.isNullOrBlank() -> {
                                    Column(
                                        horizontalAlignment = Alignment.CenterHorizontally,
                                        verticalArrangement = Arrangement.spacedBy(4.dp),
                                    ) {
                                        Text(
                                            chat.olderError,
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.error,
                                            modifier = Modifier.testTag("profileOlderError"),
                                        )
                                        TextButton(onClick = onOlder, modifier = Modifier.testTag("profileOlderButton")) {
                                            Text(tr(R.string.older_load_retry))
                                        }
                                    }
                                }
                                else -> {
                                    TextButton(onClick = onOlder, modifier = Modifier.testTag("profileOlderButton")) {
                                        Text(tr(R.string.chat_older_btn))
                                    }
                                }
                            }
                        }
                    }
                }
            }
            if (showScrollToBottom) {
                val scrollDesc = tr(R.string.chat_scroll_bottom)
                SmallFloatingActionButton(
                    onClick = { uiScope.launch { timeline.animateScrollToItem(0) } },
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(12.dp)
                        .testTag("ScrollToBottomButton")
                        .semantics { contentDescription = scrollDesc },
                ) {
                    Text("↓", fontSize = 18.sp)
                }
            }
        }

        if (chat.pendingApprovals.isNotEmpty()) {
            Column(
                Modifier.fillMaxWidth().heightIn(max = 280.dp).verticalScroll(rememberScrollState()),
            ) {
                chat.pendingApprovals.forEach { approval ->
                    key(approval.requestId) {
                        Surface(
                            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).testTag("profileApprovalCard"),
                            tonalElevation = 2.dp,
                            shape = MaterialTheme.shapes.medium,
                            border = BorderStroke(1.5.dp, decision.border),
                        ) {
                            Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                DecisionBadge(tr(R.string.decision_badge), decision)
                                Text(tr(R.string.approval_title, approval.toolName), style = MaterialTheme.typography.titleSmall)
                                Text(approval.summary, style = MaterialTheme.typography.bodySmall)
                                Row(
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    if ("once" in approval.choices) {
                                        Button(
                                            enabled = !approval.deciding,
                                            colors = ButtonDefaults.buttonColors(containerColor = decision.ctaBg, contentColor = decision.ctaText),
                                            modifier = Modifier.heightIn(min = 48.dp).testTag("profileApprovalOnce"),
                                            onClick = {
                                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                                onDecideApproval(approval, "once")
                                            },
                                        ) {
                                            Text(tr(R.string.approval_once))
                                        }
                                    }
                                    if ("deny" in approval.choices) {
                                        OutlinedButton(
                                            enabled = !approval.deciding,
                                            modifier = Modifier.heightIn(min = 48.dp),
                                            onClick = {
                                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                                onDecideApproval(approval, "deny")
                                            },
                                        ) {
                                            Text(tr(R.string.approval_deny))
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        if (chat.pendingClarifies.isNotEmpty()) {
            Column(
                Modifier.fillMaxWidth().heightIn(max = 360.dp).verticalScroll(rememberScrollState()),
            ) {
                chat.pendingClarifies.forEach { clarify ->
                    key(clarify.requestId) {
                        var answer by remember(clarify.requestId) { mutableStateOf("") }
                        Surface(
                            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).testTag("profileClarifyCard"),
                            tonalElevation = 2.dp,
                            shape = MaterialTheme.shapes.medium,
                            border = BorderStroke(1.5.dp, decision.border),
                        ) {
                            Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                DecisionBadge(tr(R.string.decision_badge), decision)
                                Text(tr(R.string.clarify_title), style = MaterialTheme.typography.titleSmall)
                                Text(clarify.question, style = MaterialTheme.typography.bodySmall)
                                if (clarify.options.isNotEmpty()) {
                                    Column(
                                        Modifier.fillMaxWidth().testTag("profileClarifyOptions"),
                                        verticalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        clarify.options.forEachIndexed { idx, opt ->
                                            val selected = answer == opt
                                            Surface(
                                                shape = RoundedCornerShape(10.dp),
                                                color = if (selected) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
                                                border = BorderStroke(
                                                    width = if (selected) 1.5.dp else 1.dp,
                                                    color = if (selected) decision.border else MaterialTheme.colorScheme.outlineVariant,
                                                ),
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .heightIn(min = 44.dp)
                                                    .clip(RoundedCornerShape(10.dp))
                                                    .clickable(enabled = !clarify.responding) { answer = opt }
                                                    .testTag("profileClarifyOption_$idx"),
                                            ) {
                                                Row(
                                                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
                                                    verticalAlignment = Alignment.CenterVertically,
                                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                                ) {
                                                    Text(
                                                        if (selected) "●" else "○",
                                                        style = MaterialTheme.typography.bodyMedium,
                                                        color = if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                                    )
                                                    Text(
                                                        opt,
                                                        style = MaterialTheme.typography.bodyMedium,
                                                        color = if (selected) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.onSurface,
                                                        modifier = Modifier.weight(1f),
                                                    )
                                                }
                                            }
                                        }
                                    }
                                }
                                org.hermesmobile.app.ui.SealedSecureTextInput(sealed = isPrivateProfile) {
                                    OutlinedTextField(
                                        value = answer,
                                        onValueChange = { answer = it },
                                        enabled = !clarify.responding,
                                        label = { Text(tr(R.string.clarify_answer_label)) },
                                        singleLine = true,
                                        keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                                            autoCorrectEnabled = !isPrivateProfile,
                                            platformImeOptions = if (isPrivateProfile) {
                                                androidx.compose.ui.text.input.PlatformImeOptions(privateImeOptions = "nm")
                                            } else null,
                                        ),
                                        modifier = Modifier.fillMaxWidth().testTag("profileClarifyInput"),
                                    )
                                }
                                Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                                    Button(
                                        enabled = !clarify.responding && answer.trim().isNotBlank(),
                                        colors = ButtonDefaults.buttonColors(containerColor = decision.ctaBg, contentColor = decision.ctaText),
                                        onClick = {
                                            haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                            onRespondClarify(clarify, answer.trim())
                                        },
                                        modifier = Modifier.testTag("profileClarifySubmit"),
                                    ) {
                                        Text(if (clarify.responding) tr(R.string.status_sending) else tr(R.string.clarify_send))
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        chat.speech?.let { sp ->
            if (liveVoicePhase == LiveVoicePhase.IDLE || liveVoicePhase == LiveVoicePhase.PAUSED) {
                Surface(
                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                    tonalElevation = 1.dp,
                    shape = MaterialTheme.shapes.small,
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(Modifier.weight(1f)) {
                            val label = when (sp.status) {
                                "processing" -> if (sp.provider == "local") tr(R.string.tts_processing_local) else tr(R.string.tts_processing_provider, sp.provider)
                                "ready" -> tr(R.string.tts_ready, sp.provider)
                                "timeout" -> sp.error ?: tr(R.string.tts_error)
                                else -> sp.error ?: tr(R.string.tts_error)
                            }
                            Text(label, style = MaterialTheme.typography.bodySmall)
                        }
                        if (sp.status == "timeout") {
                            TextButton(onClick = onCheckSpeechStatus) { Text(tr(R.string.check_status)) }
                        } else if (sp.status == "ready" && sp.audioBytes != null) {
                            if (isPlayingSpeech) {
                                TextButton(onClick = onStopSpeech) { Text(tr(R.string.action_stop)) }
                            } else {
                                // R15-26: Disable TTS playback while manual recording or paused-in-RAM recording is active.
                                TextButton(
                                    onClick = { onPlaySpeech(sp.audioBytes) },
                                    enabled = !isRecordingVoice && !isManualRecordingPaused,
                                    modifier = Modifier.testTag("TtsPlayButton"),
                                ) { Text(tr(R.string.action_play)) }
                            }
                        }
                        TextButton(onClick = onClearSpeech) { Text("×") }
                    }
                }
            }
        }

        chat.voiceDraft?.let { vd ->
            if (liveVoicePhase == LiveVoicePhase.IDLE || liveVoicePhase == LiveVoicePhase.PAUSED) {
                Surface(
                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                    tonalElevation = 1.dp,
                    shape = MaterialTheme.shapes.small,
                ) {
                    Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        val title = when (vd.status) {
                            "processing" -> tr(R.string.stt_processing, vd.provider)
                            "ready" -> tr(R.string.stt_ready, vd.provider)
                            "timeout" -> vd.error ?: tr(R.string.stt_error)
                            else -> vd.error ?: tr(R.string.stt_error)
                        }
                        Text(title, style = MaterialTheme.typography.bodySmall)
                        val tooLong = remember(vd.status, vd.text, chat.draft) {
                            vd.status == "ready" && truncateMessageTextSafe(
                                if (chat.draft.isBlank()) vd.text else "${chat.draft.trimEnd()} ${vd.text}",
                            ).second
                        }
                        var editing by remember(vd.voiceId) { mutableStateOf(tooLong) }
                        LaunchedEffect(tooLong) { if (tooLong) editing = true }
                        if (vd.status == "ready") {
                            if (editing || tooLong) {
                                org.hermesmobile.app.ui.SealedSecureTextInput(sealed = isPrivateProfile) {
                                    OutlinedTextField(
                                        value = vd.text,
                                        onValueChange = onEditVoiceDraft,
                                        label = { Text(tr(R.string.voice_edit_transcript)) },
                                        maxLines = 3,
                                        isError = tooLong,
                                        supportingText = if (tooLong) ({
                                            Text(tr(R.string.voice_draft_too_long))
                                        }) else null,
                                        keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                                            autoCorrectEnabled = !isPrivateProfile,
                                            platformImeOptions = if (isPrivateProfile) {
                                                androidx.compose.ui.text.input.PlatformImeOptions(privateImeOptions = "nm")
                                            } else null,
                                        ),
                                        modifier = Modifier.fillMaxWidth().testTag("EditLongVoiceDraft"),
                                    )
                                }
                            } else {
                                Text(
                                    vd.text,
                                    modifier = Modifier.heightIn(max = 120.dp).verticalScroll(rememberScrollState()),
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                        }
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            if (vd.status == "timeout") {
                                TextButton(onClick = onCheckVoiceDraftStatus) { Text(tr(R.string.check_status)) }
                            }
                            if (vd.status == "ready" && !editing && !tooLong) {
                                IconButton(
                                    onClick = { editing = true },
                                    enabled = !chat.sending,
                                    modifier = Modifier.size(48.dp).testTag("EditVoiceDraft"),
                                ) { Icon(Icons.Default.Edit, contentDescription = tr(R.string.voice_edit_transcript)) }
                            }
                            if (vd.status == "ready" && vd.text.isNotBlank()) {
                                TextButton(enabled = !tooLong && !chat.sending, onClick = onApplyVoiceDraft) { Text(tr(R.string.stt_insert)) }
                            }
                            TextButton(onClick = onClearVoiceDraft) { Text(tr(R.string.action_delete)) }
                        }
                    }
                }
            }
        }

        val queuedItems = state.queuedFor(chat.key.profileRef, chat.key.sessionId)
        val queueSendBusy = chat.sending || chat.pendingSubmissionId != null
        if (queuedItems.isNotEmpty()) {
            val hasUrgentQueue = queuedItems.any { it.status == "conflict_changed" || it.status == "failed" || it.status == "unknown" }
            var queueExpanded by remember(chat.key) { mutableStateOf(hasUrgentQueue || queuedItems.size == 1) }
            LaunchedEffect(hasUrgentQueue) {
                if (hasUrgentQueue) queueExpanded = true
            }
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 3.dp)
                    .clickable { queueExpanded = !queueExpanded }
                    .testTag("ProfileQueueHeader"),
                tonalElevation = 1.dp,
                shape = MaterialTheme.shapes.small,
                border = BorderStroke(
                    1.dp,
                    if (hasUrgentQueue) MaterialTheme.colorScheme.error.copy(alpha = 0.6f)
                    else MaterialTheme.colorScheme.outlineVariant,
                ),
            ) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        tr(R.string.queue_banner_title, queuedItems.size),
                        style = MaterialTheme.typography.labelMedium,
                        color = if (hasUrgentQueue) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        if (queueExpanded) "▴" else "▾",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (queueExpanded) {
                Column(
                    Modifier
                        .fillMaxWidth()
                        .heightIn(max = 180.dp)
                        .verticalScroll(rememberScrollState()),
                ) {
                    queuedItems.forEach { item ->
                        key(item.submissionId) {
                            Surface(
                                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 3.dp).testTag("profileQueuedCard"),
                                tonalElevation = 1.dp,
                                shape = MaterialTheme.shapes.small,
                            ) {
                                Column(Modifier.padding(horizontal = 10.dp, vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    Row(
                                        Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                    ) {
                                        val badge = when (item.status) {
                                            "queued" -> tr(R.string.queue_queued)
                                            "sending" -> tr(R.string.status_sending)
                                            "conflict_changed" -> if (item.errorCode == OutboxErrorCodes.CONFLICT_UNVERIFIED) {
                                                tr(R.string.queue_conflict_unverified)
                                            } else {
                                                tr(R.string.queue_conflict)
                                            }
                                            "unknown" -> tr(R.string.queue_unknown)
                                            else -> tr(R.string.queue_error)
                                        }
                                        Text(
                                            badge,
                                            style = MaterialTheme.typography.labelSmall,
                                            color = if (item.status == "conflict_changed" || item.status == "failed") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                        TextButton(onClick = { onDeleteQueued(item.submissionId) }) { Text(tr(R.string.queue_remove)) }
                                    }
                                    Text(item.text, maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                                    OutboxErrorCodes.format(item.errorCode, item.errorParam, item.error, language)?.let {
                                        Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                                    }
                                    if (item.status == "unknown" && item.submissionId != chat.pendingSubmissionId) {
                                        TextButton(
                                            onClick = { onCheckQueuedReceipt(item.submissionId) },
                                            enabled = !chat.sending && (chat.pendingSubmissionId == null || chat.sendStatus == "unknown"),
                                        ) { Text(tr(R.string.check_status)) }
                                    } else if (item.status == "conflict_changed") {
                                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                                            TextButton(
                                                onClick = { onForceSendQueued(item.submissionId) },
                                                enabled = !queueSendBusy && state.writesEnabled,
                                            ) { Text(tr(R.string.queue_force)) }
                                        }
                                    } else if (item.status == "failed") {
                                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                                            TextButton(
                                                onClick = { onForceSendQueued(item.submissionId) },
                                                enabled = !queueSendBusy && state.writesEnabled,
                                            ) {
                                                val action = if (item.errorCode == OutboxErrorCodes.ATTACHMENT_EXPIRED ||
                                                    item.errorCode == OutboxErrorCodes.TERMINAL_OUTCOME
                                                ) {
                                                    R.string.queue_restore_to_editor
                                                } else R.string.list_retry
                                                Text(tr(action))
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        val activeAttachments = chat.effectiveAttachments
        if (activeAttachments.isNotEmpty()) {
            Column(
                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "${activeAttachments.size}/$MAX_PENDING_ATTACHMENTS",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("AttachmentCountBadge"),
                    )
                    if (activeAttachments.size > 1) {
                        TextButton(
                            onClick = onClearAttachment,
                            modifier = Modifier.heightIn(min = 32.dp),
                        ) {
                            Text(tr(R.string.action_delete), style = MaterialTheme.typography.labelSmall)
                        }
                    }
                }
                LazyRow(
                    modifier = Modifier.fillMaxWidth().testTag("PendingAttachmentsStrip"),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    items(activeAttachments, key = { it.artifactId }) { att ->
                        val thumb by produceState<Bitmap?>(initialValue = null, att.artifactId) {
                            value = if (att.isImage && att.previewBytes.isNotEmpty()) {
                                withContext(Dispatchers.IO) {
                                    org.hermesmobile.app.ui.SafeBitmapDecoder.decodeBounded(att.previewBytes, maxDim = 160)
                                }
                            } else null
                        }
                        Surface(
                            shape = RoundedCornerShape(10.dp),
                            tonalElevation = 2.dp,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                            modifier = Modifier.widthIn(min = 140.dp, max = 230.dp),
                        ) {
                            Row(
                                Modifier.padding(start = 8.dp, end = 2.dp, top = 4.dp, bottom = 4.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                val thumbBmp = thumb
                                if (thumbBmp != null) {
                                    Image(
                                        bitmap = thumbBmp.asImageBitmap(),
                                        contentDescription = att.filename,
                                        contentScale = ContentScale.Crop,
                                        modifier = Modifier
                                            .size(40.dp)
                                            .clip(RoundedCornerShape(8.dp))
                                            .clickable { onPreviewAttachment(att.previewBytes) },
                                    )
                                } else {
                                    Icon(
                                        Icons.Default.Description,
                                        contentDescription = att.filename,
                                        tint = MaterialTheme.colorScheme.primary,
                                        modifier = Modifier.size(24.dp),
                                    )
                                }
                                Column(Modifier.weight(1f)) {
                                    Text(
                                        att.filename,
                                        style = MaterialTheme.typography.bodySmall,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        AttachmentPolicy.formatByteSize(att.sizeBytes),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                IconButton(
                                    onClick = { onRemoveAttachment(att.artifactId) },
                                    modifier = Modifier.size(36.dp).testTag("RemoveAttachment_${att.artifactId}"),
                                ) {
                                    Text("×", style = MaterialTheme.typography.titleSmall)
                                }
                            }
                        }
                    }
                }
            }
        }

        chat.retryShare?.takeUnless { chat.uploadingAttachment }?.let { file ->
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 4.dp)
                    .testTag("RetryShareBanner"),
                tonalElevation = 1.dp,
                shape = MaterialTheme.shapes.small,
                border = BorderStroke(1.dp, MaterialTheme.colorScheme.error.copy(alpha = 0.6f)),
            ) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(file.filename, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                        Text(
                            tr(R.string.share_retry_notice),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.error,
                        )
                    }
                    TextButton(onClick = onRetryShare, enabled = state.writesEnabled && !chat.sending) {
                        Text(tr(R.string.list_retry))
                    }
                    TextButton(onClick = onClearAttachment) { Text(tr(R.string.action_delete)) }
                }
            }
        }

        if (state.writesEnabled || state.catalogUnavailable || chat.unavailable) {
            val isWorking = chat.executionState == "running" || chat.sendStatus in setOf("running", "admitted", "queued")
            val workingBannerText = when {
                !chat.activeTool.isNullOrBlank() -> tr(R.string.working_tool, chat.activeTool)
                !chat.executionStage.isNullOrBlank() -> tr(R.string.working_stage, chat.executionStage)
                isWorking -> tr(R.string.working_pc)
                else -> null
            }
            val statusLabel = when (chat.sendStatus) {
                "sending" -> tr(R.string.status_sending)
                "unknown" -> tr(R.string.send_status_unknown)
                else -> if (chat.uploadingAttachment) tr(R.string.uploading_attachment) else null
            }
            val canStop = state.writesEnabled && isWorking
            if (workingBannerText != null) {
                var liveOpsExpanded by remember(chat.key) { mutableStateOf(false) }
                val liveOpCtx = LocalContext.current
                Surface(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).testTag("HermesWorkingBanner"),
                    tonalElevation = 1.dp,
                    shape = RoundedCornerShape(10.dp),
                    border = BorderStroke(1.dp, decision.bannerAccent.copy(alpha = 0.7f)),
                ) {
                    Column(Modifier.fillMaxWidth()) {
                        Row(
                            Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Row(
                                Modifier.weight(1f),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp, color = decision.bannerAccent)
                                Text(workingBannerText, style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                            if (chat.liveOperations.isNotEmpty()) {
                                TextButton(
                                    onClick = { liveOpsExpanded = !liveOpsExpanded },
                                    modifier = Modifier.testTag("LiveOperationsToggle"),
                                ) {
                                    Text(
                                        "${tr(R.string.ops_live_running, chat.liveOperations.size)} ${if (liveOpsExpanded) "▴" else "▾"}",
                                        style = MaterialTheme.typography.labelSmall,
                                    )
                                }
                            }
                            if (canStop) {
                                TextButton(onClick = onInterrupt) { Text(tr(R.string.action_interrupt)) }
                            }
                        }
                        if (liveOpsExpanded && chat.liveOperations.isNotEmpty()) {
                            Box(
                                Modifier
                                    .fillMaxWidth()
                                    .heightIn(max = 200.dp)
                                    .verticalScroll(rememberScrollState())
                                    .padding(start = 10.dp, end = 10.dp, bottom = 8.dp),
                            ) {
                                OperationsTimelineList(
                                    steps = chat.liveOperations,
                                    allowCopy = allowExport,
                                    onCopyResult = { text ->
                                        org.hermesmobile.app.ui.SafeClipboard.copySensitive(liveOpCtx, "operation_result", text)
                                        haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    },
                                )
                            }
                        }
                    }
                }
            }
            AutoDismissErrorBanner(
                message = chat.sendError,
                onDismiss = onDismissSendError,
                tag = "ChatSendErrorBanner",
            )
            if (statusLabel != null || chat.pendingSubmissionId != null) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        statusLabel?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                    }
                    if (chat.pendingSubmissionId != null && !chat.sending) {
                        TextButton(onClick = onCheckReceipt) { Text(tr(R.string.check_status)) }
                    }
                }
            }
            when {
                liveVoicePhase != LiveVoicePhase.IDLE -> {
                    val vp = state.voiceProviders
                    val providerKnown = vp.loaded
                    val (providerName, isCloud) = when {
                        !vp.loaded -> tr(R.string.voice_checking) to false
                        liveVoicePhase == LiveVoicePhase.LISTENING || liveVoicePhase == LiveVoicePhase.TRANSCRIBING ->
                            if (vp.sttProvider == "elevenlabs") "ElevenLabs" to true else "VoiceStudio PC" to false
                        liveVoicePhase == LiveVoicePhase.SPEAKING ->
                            if (vp.ttsProvider == "elevenlabs") "ElevenLabs" to true else "VoiceStudio PC" to false
                        vp.sttProvider == vp.ttsProvider ->
                            if (vp.sttProvider == "elevenlabs") "ElevenLabs" to true else "VoiceStudio PC" to false
                        else -> "VoiceStudio PC / ElevenLabs" to true
                    }
                    LiveVoiceChatBar(
                        phase = liveVoicePhase,
                        elapsedMs = recordingElapsedMs,
                        liveLevel = recordingLevel,
                        elapsedMsProvider = recordingElapsedMsProvider,
                        liveLevelProvider = recordingLevelProvider,
                        providerLabel = providerName,
                        error = liveVoiceError,
                        onPrimaryAction = onLiveVoicePrimaryAction,
                        onClose = onCloseLiveVoiceChat,
                        isCloudProvider = isCloud,
                        localVadEnabled = localVadEnabled,
                        vadSpeechDetected = vadSpeechDetected,
                        vadSilenceProgress = vadSilenceProgress,
                        backgroundFgsEnabled = backgroundFgsEnabled,
                        pauseReason = liveVoicePauseReason,
                        onToggleBackgroundFgs = onToggleBackgroundFgs,
                        onTogglePause = onToggleLiveVoicePause,
                        providerKnown = providerKnown,
                        awaitingManualConfirm = awaitingManualLiveConfirm,
                        onConfirmPendingManual = onConfirmPendingLiveVoice,
                        onDiscardPendingManual = onDiscardPendingLiveVoice,
                        onToggleLocalVad = onToggleLocalVad,
                        overlayEnabled = overlayEnabled,
                        onRequestOverlayPermission = if (!isPrivateProfile) onRequestOverlayPermission else null,
                    )
                }
                isRecordingVoice || isManualRecordingPaused -> {
                    CodexRecordingBar(
                        elapsedMs = recordingElapsedMs,
                        liveLevel = recordingLevel,
                        elapsedMsProvider = recordingElapsedMsProvider,
                        liveLevelProvider = recordingLevelProvider,
                        onCancel = onCancelRecordVoice,
                        onStopToDraft = onStopRecordToDraft,
                        onStopAndSend = onStopRecordAndSend,
                        isPaused = isManualRecordingPaused && !isRecordingVoice,
                        pauseReason = manualRecordingPauseReason,
                        onResume = onResumeRecordVoice,
                    )
                }
                else -> {
                    val isWorking = chat.executionState == "running"
                    val slashMatch = remember(chat.draft) { extractSlashSkillQuery(chat.draft) }
                    LaunchedEffect(chat.key, slashMatch != null) {
                        if (slashMatch != null && !chat.skillsLoaded && !chat.skillsLoading && chat.skillsError == null) {
                            onEnsureSkillsLoaded()
                        }
                    }
                    if (slashMatch != null) {
                        val (tokenStart, slashQuery) = slashMatch
                        val filteredSkills = remember(chat.skills, slashQuery) {
                            filterProfileSkills(chat.skills, slashQuery)
                        }
                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            tonalElevation = 4.dp,
                            shadowElevation = 2.dp,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 10.dp, vertical = 4.dp)
                                .testTag("SlashSkillsPicker"),
                        ) {
                            Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                                Row(
                                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        tr(R.string.skills_picker_title, filteredSkills.size),
                                        style = MaterialTheme.typography.labelMedium,
                                        color = MaterialTheme.colorScheme.primary,
                                    )
                                    if (chat.skillsLoading) {
                                        CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp)
                                    }
                                }
                                when {
                                    chat.skillsLoading && filteredSkills.isEmpty() -> {
                                        Text(
                                            tr(R.string.skills_loading),
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                                        )
                                    }
                                    // R15-58: Distinguish network/fetch failure from an empty skills catalog and expose Retry.
                                    !chat.skillsError.isNullOrBlank() && filteredSkills.isEmpty() -> {
                                        Row(
                                            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                        ) {
                                            Text(
                                                tr(R.string.skills_load_error, chat.skillsError),
                                                style = MaterialTheme.typography.bodySmall,
                                                color = MaterialTheme.colorScheme.error,
                                                modifier = Modifier.weight(1f).testTag("SlashSkillsError"),
                                            )
                                            TextButton(
                                                onClick = onEnsureSkillsLoaded,
                                                modifier = Modifier.testTag("SlashSkillsRetry"),
                                            ) {
                                                Text(tr(R.string.list_retry))
                                            }
                                        }
                                    }
                                    filteredSkills.isEmpty() -> {
                                        Text(
                                            if (slashQuery.isBlank()) tr(R.string.skills_empty)
                                            else tr(R.string.skills_no_match, slashQuery),
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                                        )
                                    }
                                    else -> {
                                        LazyColumn(
                                            modifier = Modifier.fillMaxWidth().heightIn(max = 220.dp),
                                        ) {
                                            items(filteredSkills.distinctBy { it.command }, key = { it.command }) { skill ->
                                                Column(
                                                    modifier = Modifier
                                                        .fillMaxWidth()
                                                        .testTag("SlashSkillItem_${skill.name}")
                                                        .clickable {
                                                            val nextDraft = chat.draft.substring(0, tokenStart) + skill.command + " "
                                                            onDraftChange(nextDraft)
                                                        }
                                                        .padding(horizontal = 12.dp, vertical = 8.dp),
                                                    verticalArrangement = Arrangement.spacedBy(2.dp),
                                                ) {
                                                    Row(
                                                        Modifier.fillMaxWidth(),
                                                        horizontalArrangement = Arrangement.SpaceBetween,
                                                        verticalAlignment = Alignment.CenterVertically,
                                                    ) {
                                                        Text(
                                                            skill.command,
                                                            style = MaterialTheme.typography.bodyMedium.copy(
                                                                fontFamily = FontFamily.Monospace,
                                                                fontWeight = FontWeight.SemiBold,
                                                            ),
                                                            color = MaterialTheme.colorScheme.onSurface,
                                                            maxLines = 1,
                                                            overflow = TextOverflow.Ellipsis,
                                                            modifier = Modifier.weight(1f),
                                                        )
                                                        if (skill.origin.isNotBlank()) {
                                                            Text(
                                                                skill.origin,
                                                                style = MaterialTheme.typography.labelSmall,
                                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                                modifier = Modifier.padding(start = 8.dp),
                                                            )
                                                        }
                                                    }
                                                    if (skill.description.isNotBlank()) {
                                                        Text(
                                                            skill.description,
                                                            style = MaterialTheme.typography.bodySmall,
                                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                            maxLines = 2,
                                                            overflow = TextOverflow.Ellipsis,
                                                        )
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                    if (!chat.draftTruncatedNotice.isNullOrBlank()) {
                        Text(
                            chat.draftTruncatedNotice,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.tertiary,
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 2.dp).testTag("DraftTruncatedNotice"),
                        )
                    }
                    if (!chat.draftEvictedNotice.isNullOrBlank()) {
                        Text(
                            chat.draftEvictedNotice,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.tertiary,
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 2.dp).testTag("DraftEvictedNotice"),
                        )
                    }
                    if (!chat.steerNotice.isNullOrBlank()) {
                        Text(
                            chat.steerNotice,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 2.dp),
                        )
                    }
                    if (isWorking && activeAttachments.isEmpty() && chat.retryShare == null && chat.draft.isNotBlank()) {
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 12.dp, vertical = 2.dp)
                                .testTag("SteerOrEnqueueBar"),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Text(
                                tr(R.string.composer_steer_desc),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.primary,
                            )
                            TextButton(
                                enabled = !chat.sending && !chat.steering && !chat.uploadingAttachment,
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    onEnqueue()
                                },
                                modifier = Modifier.testTag("ProfileEnqueueButton"),
                            ) {
                                Text(tr(R.string.composer_enqueue_btn), style = MaterialTheme.typography.labelSmall)
                            }
                        }
                    }
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        ChatComposer(
                            draft = chat.draft,
                            onDraftChange = onDraftChange,
                            enabled = !chat.sending && !chat.steering && !chat.uploadingAttachment && chat.retryShare == null && (chat.draft.isNotBlank() || activeAttachments.isNotEmpty()),
                            onDismiss = {},
                            onSend = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                if (isWorking && activeAttachments.isEmpty() && chat.retryShare == null && chat.draft.isNotBlank()) {
                                    onSteer()
                                } else {
                                    onSend()
                                }
                            },
                            modifier = Modifier.weight(1f),
                            onMic = if (state.writesEnabled) ({
                                haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                onStartRecordVoice()
                            }) else null,
                            hasAttachments = activeAttachments.isNotEmpty(),
                            attachmentControl = if (state.writesEnabled) ({
                                var attachSheetOpen by remember { mutableStateOf(false) }
                                IconButton(
                                    onClick = { attachSheetOpen = true },
                                    enabled = !chat.uploadingAttachment && chat.retryShare == null && !chat.sending && activeAttachments.size < MAX_PENDING_ATTACHMENTS,
                                    modifier = Modifier.size(48.dp).testTag("ProfileAttachImage"),
                                ) {
                                    Text("+", fontSize = 22.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                if (attachSheetOpen) {
                                    ModalBottomSheet(onDismissRequest = { attachSheetOpen = false }) {
                                        Column(
                                            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                                            verticalArrangement = Arrangement.spacedBy(4.dp),
                                        ) {
                                            Text(tr(R.string.attach_title), style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(bottom = 8.dp))
                                            if (!isPrivateProfile) {
                                                TextButton(
                                                    onClick = { attachSheetOpen = false; onTakePhoto() },
                                                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                                                ) { Text(tr(R.string.attach_camera), Modifier.fillMaxWidth()) }
                                            }
                                            TextButton(
                                                onClick = { attachSheetOpen = false; onPickImage() },
                                                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                                            ) { Text(tr(R.string.attach_gallery), Modifier.fillMaxWidth()) }
                                            TextButton(
                                                onClick = { attachSheetOpen = false; onPickDocument() },
                                                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                                            ) { Text(tr(R.string.attach_file), Modifier.fillMaxWidth()) }
                                        }
                                    }
                                }
                            }) else null,
                            // R15-27: Block both manual capture and Live Voice while a manual STT draft is pending/ready/timed-out.
                            canStartCapture = state.writesEnabled && !isPlayingSpeech && !chat.sending && chat.voiceDraft?.status !in setOf("processing", "ready", "timeout"),
                            microphoneLabel = tr(R.string.composer_mic_record),
                            editEnabled = !chat.sending,
                            allowCopy = allowExport,
                        )
                        if (state.writesEnabled) {
                            val hasPendingVoiceDraft = chat.voiceDraft?.status in setOf("processing", "ready", "timeout")
                            val liveVoiceDesc = tr(R.string.composer_live_voice_desc)
                            FilledIconButton(
                                onClick = onStartLiveVoiceChat,
                                enabled = !chat.sending && chat.pendingSubmissionId == null && !hasPendingVoiceDraft,
                                modifier = Modifier
                                    .size(48.dp)
                                    .testTag("ProfileLiveVoiceButton")
                                    .semantics { contentDescription = liveVoiceDesc },
                                shape = CircleShape,
                                colors = IconButtonDefaults.filledIconButtonColors(
                                    containerColor = MaterialTheme.colorScheme.onSurface,
                                    contentColor = MaterialTheme.colorScheme.surface,
                                ),
                            ) {
                                LiveVoiceWaveIcon(Modifier.size(22.dp), tint = MaterialTheme.colorScheme.surface)
                            }
                        }
                    }
                }
            }
        } else {
            Text(
                tr(R.string.read_only_notice),
                Modifier.padding(12.dp),
                style = MaterialTheme.typography.bodySmall,
            )
        }
        if (filesSheetOpen && !useDockedFilesPanel) {
            ModalBottomSheet(
                onDismissRequest = onDismissFilesSheet,
                modifier = Modifier.testTag("SessionFilesSheet"),
            ) {
                SessionFilesPanelContent(
                    chat = chat,
                    rows = rows,
                    isPrivateProfile = isPrivateProfile,
                    exportUnlocked = exportUnlocked,
                    onRefreshSessionFiles = onRefreshSessionFiles,
                    onLoadReplyImage = onLoadReplyImage,
                    onLoadReplyMediaDetailed = onLoadReplyMediaDetailed,
                    onFormatReplyMediaError = onFormatReplyMediaError,
                    onRequestTogglePrivateExport = onRequestTogglePrivateExport,
                    isDockedPanel = false,
                    onClose = onDismissFilesSheet,
                )
            }
        }
    }
}

@Composable
internal fun SessionFilesPanelContent(
    chat: ProfileChat,
    rows: List<JSONObject>,
    isPrivateProfile: Boolean,
    exportUnlocked: Boolean,
    onRefreshSessionFiles: () -> Unit,
    onLoadReplyImage: suspend (String, String) -> ByteArray?,
    onLoadReplyMediaDetailed: (suspend (String, String) -> Result<ByteArray>)?,
    onFormatReplyMediaError: (Throwable?) -> String,
    onRequestTogglePrivateExport: () -> Unit,
    isDockedPanel: Boolean = false,
    onClose: () -> Unit = {},
) {
    val allowExport = !isPrivateProfile || exportUnlocked
    val currentAllowExport by androidx.compose.runtime.rememberUpdatedState(allowExport)
    var pendingExport by remember(chat.key) { mutableStateOf<PendingExportRequest?>(null) }
    var exportGen by remember(chat.key) { androidx.compose.runtime.mutableLongStateOf(0L) }
    val activeExportJobs = remember(chat.key) { mutableListOf<kotlinx.coroutines.Job>() }
    val uiScope = rememberCoroutineScope()
    LaunchedEffect(allowExport) {
        if (!allowExport) {
            pendingExport = null
            exportGen++
            activeExportJobs.toList().forEach { it.cancel() }
            activeExportJobs.clear()
        }
    }
    LaunchedEffect(chat.key) {
        onRefreshSessionFiles()
    }
    ExportConfirmDialog(pendingExport) { pendingExport = null }
    val mergedFiles = remember(chat.sessionFiles, rows) {
        val byId = linkedMapOf<String, org.hermesmobile.app.ui.ReplyImageRef>()
        chat.sessionFiles.forEach { ref ->
            if (ref.mediaId.isNotBlank()) byId[ref.mediaId] = ref
        }
        rows.forEach { row ->
            val meta = row.optJSONObject("display_metadata") ?: return@forEach
            val arr = meta.optJSONArray("reply_media") ?: return@forEach
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val mid = obj.optString("media_id").trim()
                if (mid.isNotBlank() && mid !in byId) {
                    val mime = obj.optString("mime").ifBlank { "application/octet-stream" }
                    byId[mid] = org.hermesmobile.app.ui.ReplyImageRef(
                        mediaId = mid,
                        filename = obj.optString("filename").ifBlank { mid },
                        mime = mime,
                        size = obj.optLong("size", 0L).coerceAtLeast(0L),
                        kind = obj.optString("kind").ifBlank { if (mime.startsWith("image/")) "image" else "file" },
                    )
                }
            }
        }
        byId.values.toList()
    }
    val filesCtx = LocalContext.current
    val openLabel = tr(R.string.file_open)
    val saveLabel = tr(R.string.action_save)
    val shareLabel = tr(R.string.file_share)
    val noAppLabel = tr(R.string.file_no_app_error)
    val downloadErrLabel = tr(R.string.file_download_error)
    val closeDesc = tr(R.string.tablet_files_close_desc)
    Column(
        Modifier
            .fillMaxWidth()
            .then(if (isDockedPanel) Modifier.fillMaxHeight() else Modifier)
            .padding(horizontal = 16.dp, vertical = if (isDockedPanel) 12.dp else 8.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(tr(R.string.chat_files_sheet_title), style = MaterialTheme.typography.titleMedium)
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                if (chat.sessionFilesLoading) {
                    CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                }
                if (isDockedPanel) {
                    IconButton(
                        onClick = onClose,
                        modifier = Modifier.size(48.dp).testTag("TabletFilesCloseButton").semantics {
                            contentDescription = closeDesc
                        },
                    ) {
                        Icon(Icons.Default.Close, contentDescription = null)
                    }
                }
            }
        }
        if (mergedFiles.isEmpty() && !chat.sessionFilesLoading) {
            Text(
                tr(R.string.chat_files_empty),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(vertical = 16.dp),
            )
        } else {
            LazyColumn(
                modifier = Modifier
                    .fillMaxWidth()
                    .then(if (isDockedPanel) Modifier.weight(1f) else Modifier.heightIn(max = 420.dp)),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(mergedFiles, key = { it.mediaId }) { item ->
                    val mediaId = item.mediaId
                    val filename = item.filename.ifBlank { mediaId }
                    val mime = item.mime.ifBlank { "application/octet-stream" }
                    val size = item.size
                    val kind = item.kind.ifBlank { if (mime.startsWith("image/")) "image" else "file" }
                    val sizeText = if (size > 0L) AttachmentPolicy.formatByteSize(size) else ""
                    var itemBusy by remember(mediaId) { mutableStateOf(false) }
                    fun triggerPanelAction(exportKind: PendingExportKind) {
                        pendingExport = PendingExportRequest(exportKind, filename) {
                            if (!currentAllowExport) return@PendingExportRequest
                            val guard = org.hermesmobile.app.ui.components.ExportGrantGate.captureToken(
                                chat.key.profileRef,
                                "${chat.key.profileRef}|${chat.key.sessionId}",
                            ) ?: return@PendingExportRequest
                            val gen = exportGen
                            itemBusy = true
                            val job = uiScope.launch {
                                try {
                                    val fetchRes = withContext(Dispatchers.IO) {
                                        if (onLoadReplyMediaDetailed != null) {
                                            onLoadReplyMediaDetailed(chat.key.profileRef, mediaId)
                                        } else {
                                            val b = onLoadReplyImage(chat.key.profileRef, mediaId)
                                            if (b != null) Result.success(b) else Result.failure(java.io.IOException())
                                        }
                                    }
                                    if (!currentAllowExport || exportGen != gen) return@launch
                                    val raw = fetchRes.getOrNull()
                                    if (raw == null) {
                                        val msg = onFormatReplyMediaError(fetchRes.exceptionOrNull()).ifBlank { downloadErrLabel }
                                        Toast.makeText(filesCtx, msg, Toast.LENGTH_LONG).show()
                                    } else {
                                        when (exportKind) {
                                            PendingExportKind.OPEN_FILE -> {
                                                val res = withContext(Dispatchers.IO) {
                                                    MediaShareActions.openFileWithSystemApp(filesCtx, raw, mime, filename, exportGuard = guard)
                                                }
                                                if (currentAllowExport && exportGen == gen && res.isFailure) {
                                                    val err = if (res.exceptionOrNull()?.message == "NO_APP_TO_OPEN") noAppLabel else downloadErrLabel
                                                    Toast.makeText(filesCtx, err, Toast.LENGTH_LONG).show()
                                                }
                                            }
                                            PendingExportKind.SAVE_IMAGE -> {
                                                val res = withContext(Dispatchers.IO) {
                                                    MediaShareActions.saveImageBytesToGallery(filesCtx, raw, mime, filename, exportGuard = guard)
                                                }
                                                if (currentAllowExport && exportGen == gen) {
                                                    Toast.makeText(filesCtx, res.getOrElse { downloadErrLabel }, Toast.LENGTH_LONG).show()
                                                }
                                            }
                                            PendingExportKind.SAVE_FILE -> {
                                                val res = withContext(Dispatchers.IO) {
                                                    MediaShareActions.saveBytesToDownloads(filesCtx, raw, mime, filename, exportGuard = guard)
                                                }
                                                if (currentAllowExport && exportGen == gen) {
                                                    Toast.makeText(filesCtx, res.getOrElse { downloadErrLabel }, Toast.LENGTH_LONG).show()
                                                }
                                            }
                                            else -> {
                                                val res = withContext(Dispatchers.IO) {
                                                    MediaShareActions.shareBytes(filesCtx, raw, mime, filename, exportGuard = guard)
                                                }
                                                if (currentAllowExport && exportGen == gen && res.isFailure) {
                                                    Toast.makeText(filesCtx, downloadErrLabel, Toast.LENGTH_SHORT).show()
                                                }
                                            }
                                        }
                                    }
                                } finally {
                                    itemBusy = false
                                }
                            }
                            activeExportJobs.add(job)
                            job.invokeOnCompletion { activeExportJobs.remove(job) }
                        }
                    }
                    Surface(
                        shape = RoundedCornerShape(10.dp),
                        tonalElevation = 1.dp,
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                        modifier = Modifier.fillMaxWidth().testTag("SessionFileRow_$mediaId"),
                    ) {
                        Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(
                                Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Icon(Icons.Default.Description, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                                Column(Modifier.weight(1f)) {
                                    Text(filename, style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    val metaLine = listOf(filename.substringAfterLast('.', "").uppercase(), sizeText)
                                        .filter { it.isNotBlank() }.joinToString(" · ")
                                    if (metaLine.isNotBlank()) {
                                        Text(metaLine, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    }
                                }
                                if (itemBusy) CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                            }
                            if (allowExport) {
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    FilledTonalButton(
                                        enabled = !itemBusy,
                                        onClick = { triggerPanelAction(PendingExportKind.OPEN_FILE) },
                                        modifier = Modifier.weight(1f).heightIn(min = 40.dp),
                                    ) { Text(openLabel, maxLines = 1, overflow = TextOverflow.Ellipsis) }
                                    OutlinedButton(
                                        enabled = !itemBusy,
                                        onClick = {
                                            triggerPanelAction(
                                                if (kind == "image" || mime.startsWith("image/")) PendingExportKind.SAVE_IMAGE else PendingExportKind.SAVE_FILE,
                                            )
                                        },
                                        modifier = Modifier.weight(1f).heightIn(min = 40.dp),
                                    ) { Text(saveLabel, maxLines = 1, overflow = TextOverflow.Ellipsis) }
                                    OutlinedButton(
                                        enabled = !itemBusy,
                                        onClick = { triggerPanelAction(PendingExportKind.SHARE) },
                                        modifier = Modifier.weight(1f).heightIn(min = 40.dp),
                                    ) { Text(shareLabel, maxLines = 1, overflow = TextOverflow.Ellipsis) }
                                }
                            } else {
                                Row(
                                    Modifier.fillMaxWidth(),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    Text(
                                        tr(R.string.private_export_blocked_hint),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.weight(1f),
                                    )
                                    TextButton(onClick = onRequestTogglePrivateExport) {
                                        Text(tr(R.string.private_export_unlock_action))
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        Spacer(Modifier.height(12.dp))
    }
}

// Secret names that the plain words below miss: SECRET_KEY, ENCRYPTION_KEY, DB_PASS, MYSQL_PWD, "...;Pwd=".
// A bare "pass" or "pwd" stays readable, because it usually means a test count or the working directory.
private const val OP_EXTRA_KEY =
    """secret[_-]?key(?:[_-]?base)?""" +
        """|(?:encryption|encrypt|decryption|signing|master|account|role|hmac|jwt|aes|fernet)[_-]?key""" +
        """|passphrase|(?<=[_;])pwd""" +
        """|(?:db|database|pg|postgres|mysql|mariadb|mongo|redis|smtp|imap|mail|ftp|ssh|admin|root|user|proxy|ldap""" +
        """|auth|login|store|key)[_-]?pass""" +
        """|(?-i:(?<=[A-Z0-9]_)PASS)"""
private val OPERATION_SECRET_KEY_RE = Regex(
    """(?i)(?:api[_-]?key|token|secret|password|passwd|\bauth\b|auth[_-]?key|authorization|bearer|cookie|credential|private[_-]?key|access[_-]?key""" +
        """|^pass$|(?:$OP_EXTRA_KEY)(?![A-Za-z0-9]))""",
)
// Tool results are usually JSON inside JSON, so quotes arrive escaped (\", \\\") and a token can follow a
// literal \n, where \b does not match. Keep these patterns in step with redact_operation_text in the Bridge.
private const val OP_QUOTE = """\\{0,8}["']"""
private const val OP_START = """(?:\b|(?<=\\[nrt]))"""
private const val OP_JWT_START = """(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt]))"""
private const val OP_USER_COLON_GUARD = """(?=(?:$OP_QUOTE)?[^\s"':]{1,128}:)(?!(?:$OP_QUOTE)?\d{1,10}:\d{1,10}\b)"""
private const val OP_MASK = "[REDACTED]"
private val OPERATION_SECRET_INLINE_RE = Regex(
    """(?i)(?:-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)|${OP_START}Bearer\s+[A-Za-z0-9._~+/=-]{8,}|${OP_JWT_START}eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])|${OP_START}(?:sk-proj-|sk-ant-|sk-[A-Za-z0-9_-]{12,}|sk_[0-9a-f]{16,}|gh[pousr]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}|wk1_[A-Za-z0-9._-]{8,}|AIza[0-9A-Za-z_-]{35}|AKIA[0-9A-Z]{16}|tskey-[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,})\b)""",
)
private val OPERATION_SECRET_AUTH_RE = Regex(
    """(?i)(Authorization(?:$OP_QUOTE)?\s*[:=]\s*(?:$OP_QUOTE)?(?:Bearer|Basic|Token)\s+)(?!\[REDACTED\])[^\s"',;}\]\\]+""",
)
// Any scheme (postgres://, redis://, ...). The user may be empty and the password may hold a raw "@".
private val OPERATION_SECRET_URL_CRED_RE = Regex("""(:(?:\\{0,8}/){2}[^/\s:@"'?#;,()\]}>]{0,256}:)[^/\s"'?#;,()\]}>]+(@)""")
private val OPERATION_SECRET_CLI_FLAG_RE = Regex(
    """(?i)(?:--?(?:password|passwd|token|api[-_]?key|secret|auth|$OP_EXTRA_KEY)\s+""" +
        // curl -u / --user name:password, but not git push -u, python -u, docker --user 1000:1000 or pip --user.
        """|-u\s+$OP_USER_COLON_GUARD""" +
        """|--(?:proxy-)?user(?:\s+|=)$OP_USER_COLON_GUARD""" +
        """|\bsshpass\s+(?-i:-p)(?:\s+|(?=\S))""" +
        """|\b(?:mysql|mysqldump|mysqladmin)\b(?:[^\r\n;&|]{0,120}?)\s(?-i:-p)(?!\s))""",
)
private val OPERATION_SECRET_KV_RE = Regex(
    """(?i)\b[A-Za-z0-9_]*(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key|cookie|auth[_-]?key""" +
        """|$OP_EXTRA_KEY|(?<=["'])pass(?=$OP_QUOTE\s*:\s*$OP_QUOTE))\b(?:$OP_QUOTE)?\s*[:=]\s*""",
)

/** Length of an optionally escaped quote (`"`, `\"`, `\\\"`) at [at], or 0 when there is none. */
private fun operationQuoteLength(text: String, at: Int): Int {
    var i = at
    while (i < text.length && i - at < 8 && text[i] == '\\') i++
    return if (i < text.length && (text[i] == '"' || text[i] == '\'')) i - at + 1 else 0
}

/** True when [at] starts an escaped quote (`\"`, `\\\"`) or JSON line/tab escape (`\n`, `\\n`, `\r`, `\t`). */
private fun isOperationUnquotedEscapeStop(text: String, at: Int): Boolean {
    var i = at
    while (i < text.length && i - at < 8 && text[i] == '\\') i++
    if (i == at || i >= text.length) return false
    val ch = text[i]
    return ch == '"' || ch == '\'' || ch == 'n' || ch == 'r' || ch == 't'
}

/** True when [quote] at [end] closes a string at the same JSON escape level (handles trailing `\\`). */
private fun isClosingOperationQuote(
    text: String,
    end: Int,
    quote: String,
    quoteBackslashes: Int,
    step: Int,
): Boolean {
    if (!text.startsWith(quote, end)) return false
    var bs = 0
    var k = end + quoteBackslashes - 1
    while (k >= 0 && text[k] == '\\') {
        bs++
        k--
    }
    return bs >= quoteBackslashes && (bs - quoteBackslashes) % step == 0
}

/**
 * Masks the value after every [prefix] match. A quoted value runs to the matching quote at the same escape
 * level (or to the end of a truncated line). Scanned by hand: a regex group repeated per character can
 * overflow the regex engine's stack on a long single-line tool result.
 */
private fun maskOperationValues(text: String, prefix: Regex, unquotedStops: String): String {
    val out = StringBuilder(text.length)
    var copied = 0
    var match = prefix.find(text)
    while (match != null) {
        val valueAt = match.range.last + 1
        val quoteLength = operationQuoteLength(text, valueAt)
        val start = valueAt + quoteLength
        var end = start
        if (quoteLength > 0) {
            val quote = text.substring(valueAt, start)
            val quoteBs = quoteLength - 1
            val step = 2 * (quoteBs + 1)
            while (end < text.length && text[end] != '\n' && text[end] != '\r' &&
                !isClosingOperationQuote(text, end, quote, quoteBs, step)
            ) end++
        } else if (!text.startsWith(OP_MASK, start, ignoreCase = true)) {
            while (end < text.length && !text[end].isWhitespace() && text[end] !in unquotedStops &&
                (text[end] != '\\' || !isOperationUnquotedEscapeStop(text, end))
            ) end++
        }
        if (end - start >= if (quoteLength > 0) 1 else 3) {
            out.append(text, copied, start).append(OP_MASK)
            copied = end
        }
        match = prefix.find(text, maxOf(end, valueAt))
    }
    return if (copied == 0) text else out.append(text, copied, text.length).toString()
}

internal fun redactOperationText(raw: String, maxChars: Int = 600): String {
    if (raw.isBlank()) return ""
    val bounded = raw.take(maxOf(maxChars * 4, 4096))
    var masked = OPERATION_SECRET_AUTH_RE.replace(bounded) { m -> "${m.groupValues[1]}$OP_MASK" }
    masked = OPERATION_SECRET_INLINE_RE.replace(masked, OP_MASK)
    masked = OPERATION_SECRET_URL_CRED_RE.replace(masked) { m -> "${m.groupValues[1]}$OP_MASK${m.groupValues[2]}" }
    masked = maskOperationValues(masked, OPERATION_SECRET_CLI_FLAG_RE, unquotedStops = "'\"")
    masked = maskOperationValues(masked, OPERATION_SECRET_KV_RE, unquotedStops = "'\",;&}{)]")
    val trimmed = masked.trim()
    return if (trimmed.length > maxChars) trimmed.take(maxChars) + "…" else trimmed
}

private fun looksLikeToolJsonError(rawText: String): Boolean {
    var text = rawText.trim()
    if (text.startsWith("<untrusted_tool_result")) {
        val gt = text.indexOf('>')
        val end = text.lastIndexOf("</untrusted_tool_result>")
        if (gt in 1 until end) {
            val inner = text.substring(gt + 1, end).trim()
            val sep = inner.indexOf("\n\n")
            text = if (sep >= 0) inner.substring(sep + 2).trim() else inner
        }
    }
    if (!text.startsWith("{")) return false
    val parsed = runCatching { JSONObject(text) }.getOrNull() ?: return false
    if (parsed.opt("success") == false || parsed.optBoolean("is_error", false)) return true
    val err = parsed.opt("error")
    if (err is String && err.isNotBlank()) return true
    if (err is JSONObject && err.length() > 0) return true
    for (codeKey in listOf("exit_code", "returncode", "return_code")) {
        val v = parsed.opt(codeKey)
        if (v is Number && v.toInt() != 0) return true
    }
    return false
}

private data class OperationGroupTimelineItem(
    val groupKey: String,
    val count: Int,
    val failedCount: Int,
    val timeRangeLabel: String?,
    val fromRowId: String?,
    val toRowId: String?,
    val inlineSteps: List<ChatOperationStep>,
)

internal fun buildOperationSteps(
    toolRows: List<JSONObject>,
    zone: ZoneId = ZoneId.systemDefault(),
): List<ChatOperationStep> {
    return toolRows.mapIndexedNotNull { idx, row ->
        val meta = row.optJSONObject("display_metadata")
        val name = row.optString("name").ifBlank {
            row.optString("tool_name").ifBlank {
                meta?.optString("tool_name").orEmpty()
            }
        }.trim()
        val displayTitle = name.ifBlank { "tool" }
        val rawContent = listOfNotNull(
            (row.opt("display_content") as? String)?.takeIf { it.isNotBlank() },
            (row.opt("context") as? String)?.takeIf { it.isNotBlank() },
            (row.opt("content") as? String)?.takeIf { it.isNotBlank() },
            (row.opt("text") as? String)?.takeIf { it.isNotBlank() },
            (row.opt("result_preview") as? String)?.takeIf { it.isNotBlank() },
            meta?.optString("result_preview")?.takeIf { it.isNotBlank() },
        ).firstOrNull().orEmpty()
        val explicitStatus = row.optString("status").ifBlank { meta?.optString("status").orEmpty() }.lowercase()
        val status = when {
            row.optBoolean("is_error", false) || meta?.optBoolean("is_error", false) == true -> "failed"
            explicitStatus in setOf("failed", "error") -> "failed"
            explicitStatus == "running" -> "running"
            looksLikeToolJsonError(rawContent) -> "failed"
            else -> "completed"
        }
        val argsRaw = buildString {
            val argsObj = row.optJSONObject("arguments")
                ?: row.optJSONObject("tool_args")
                ?: row.optJSONObject("args")
                ?: meta?.optJSONObject("arguments")
                ?: meta?.optJSONObject("args")
            if (argsObj != null) {
                val keys = argsObj.keys()
                val parts = mutableListOf<String>()
                while (keys.hasNext()) {
                    val k = keys.next()
                    val v = if (OPERATION_SECRET_KEY_RE.containsMatchIn(k)) "[REDACTED]" else argsObj.opt(k)?.toString().orEmpty()
                    if (v.isNotBlank()) parts += "$k=${redactOperationText(v, 90)}"
                }
                append(parts.joinToString(", "))
            } else {
                val str = listOfNotNull(
                    meta?.optString("args_summary")?.takeIf { it.isNotBlank() },
                    row.optString("args_summary").takeIf { it.isNotBlank() },
                    row.optString("arguments").takeIf { it.isNotBlank() },
                    row.optString("tool_args").takeIf { it.isNotBlank() },
                    row.optString("args").takeIf { it.isNotBlank() },
                ).firstOrNull().orEmpty()
                append(redactOperationText(str, 180))
            }
        }.trim()
        val resultPreview = redactOperationText(rawContent, 800)
        val rowId = ViewMessageId.of(row)?.let { "${it.type}:${it.literal}" } ?: "op-$idx"
        val timestampLabel = ChatTimelineFormatting.extractMessageInstant(row, zone)
            ?.let { ChatTimelineFormatting.formatTimeHms(it, zone) }
        ChatOperationStep(
            id = "$rowId:$idx",
            toolName = displayTitle,
            status = status,
            argsSummary = argsRaw.takeIf { it.isNotBlank() },
            resultPreview = resultPreview.takeIf { it.isNotBlank() },
            timestamp = timestampLabel,
        )
    }
}

@Composable
private fun OperationsTimelineList(
    steps: List<ChatOperationStep>,
    allowCopy: Boolean,
    onCopyResult: (String) -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .padding(start = 6.dp)
            .testTag("OperationsTimelineList"),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        steps.forEachIndexed { idx, step ->
            key(step.id) {
                var showResult by remember(step.id) { mutableStateOf(false) }
                val statusLabel = when (step.status) {
                    "running" -> tr(R.string.ops_status_running)
                    "failed" -> tr(R.string.ops_status_failed)
                    else -> tr(R.string.ops_status_completed)
                }
                val statusColor = when (step.status) {
                    "running" -> MaterialTheme.colorScheme.primary
                    "failed" -> MaterialTheme.colorScheme.error
                    else -> MaterialTheme.colorScheme.onSurfaceVariant
                }
                val timeAndDuration = listOfNotNull(
                    step.timestamp?.takeIf { it.isNotBlank() },
                    step.durationLabel?.takeIf { it.isNotBlank() },
                ).joinToString(" · ")
                Surface(
                    shape = RoundedCornerShape(10.dp),
                    tonalElevation = 1.dp,
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.7f)),
                    modifier = Modifier.fillMaxWidth().testTag("OperationStepCard_$idx"),
                ) {
                    Column(
                        Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 8.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "${idx + 1}. ${step.toolName}",
                                style = MaterialTheme.typography.labelMedium.copy(
                                    fontFamily = FontFamily.Monospace,
                                    fontWeight = FontWeight.SemiBold,
                                ),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            if (timeAndDuration.isNotBlank()) {
                                Text(
                                    timeAndDuration,
                                    style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier
                                        .padding(start = 6.dp)
                                        .testTag("OperationStepTimestamp_$idx"),
                                )
                            }
                            Text(
                                statusLabel,
                                style = MaterialTheme.typography.labelSmall,
                                color = statusColor,
                                modifier = Modifier.padding(start = 8.dp),
                            )
                        }
                        val argsText = step.argsSummary?.takeIf { it.isNotBlank() }
                        if (argsText != null) {
                            Text(
                                argsText,
                                style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        val resultText = step.resultPreview?.takeIf { it.isNotBlank() }
                        if (resultText != null) {
                            Row(
                                Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                TextButton(
                                    onClick = { showResult = !showResult },
                                    modifier = Modifier.heightIn(min = 36.dp).testTag("OperationResultToggle_$idx"),
                                ) {
                                    Text(
                                        if (showResult) tr(R.string.ops_hide_result) else tr(R.string.ops_show_result),
                                        style = MaterialTheme.typography.labelSmall,
                                    )
                                }
                                if (showResult && allowCopy) {
                                    TextButton(
                                        onClick = { onCopyResult(resultText) },
                                        modifier = Modifier.heightIn(min = 36.dp).testTag("OperationCopyResult_$idx"),
                                    ) {
                                        Text(tr(R.string.ops_copy_result), style = MaterialTheme.typography.labelSmall)
                                    }
                                }
                            }
                            if (showResult) {
                                Text(
                                    resultText,
                                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                                    color = MaterialTheme.colorScheme.onSurface,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f), RoundedCornerShape(6.dp))
                                        .padding(8.dp)
                                        .testTag("OperationResultBody_$idx"),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}


@Composable
internal fun DecisionBadge(text: String, decision: DecisionAccentTokens, modifier: Modifier = Modifier) {
    Surface(
        modifier = modifier.testTag("DecisionBadge"),
        shape = RoundedCornerShape(8.dp),
        color = decision.badgeBg,
    ) {
        Text(
            text,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
            style = MaterialTheme.typography.labelSmall.copy(fontWeight = androidx.compose.ui.text.font.FontWeight.Medium),
            color = decision.badgeText,
        )
    }
}

/** Extract trailing `/<query>` token when typing a slash skill command at start or after whitespace. */
internal fun extractSlashSkillQuery(draft: String): Pair<Int, String>? {
    if (draft.isEmpty()) return null
    val lastWs = draft.indexOfLast { it.isWhitespace() }
    val tokenStart = lastWs + 1
    if (tokenStart >= draft.length) return null
    val token = draft.substring(tokenStart)
    if (!token.startsWith("/")) return null
    val query = token.substring(1)
    if (query.contains('/')) return null
    return tokenStart to query
}

/** Filter and rank skills: exact/prefix name matches first, then name substring, then description substring. */
internal fun filterProfileSkills(skills: List<ProfileSkillItem>, query: String): List<ProfileSkillItem> {
    val q = query.trim().lowercase()
    if (q.isEmpty()) return skills
    val prefix = mutableListOf<ProfileSkillItem>()
    val nameSub = mutableListOf<ProfileSkillItem>()
    val descSub = mutableListOf<ProfileSkillItem>()
    for (skill in skills) {
        val nameLow = skill.name.lowercase()
        val descLow = skill.description.lowercase()
        when {
            nameLow.startsWith(q) -> prefix += skill
            nameLow.contains(q) -> nameSub += skill
            descLow.contains(q) -> descSub += skill
        }
    }
    return prefix + nameSub + descSub
}