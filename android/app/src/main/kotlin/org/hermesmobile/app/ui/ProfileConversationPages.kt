package org.hermesmobile.app.ui

import android.graphics.Bitmap
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import org.hermesmobile.app.R
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileConversationSorter
import org.hermesmobile.app.data.ProfilePendingApproval
import org.hermesmobile.app.data.ProfilePendingClarify
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.ui.components.ActiveVideoPreview
import org.hermesmobile.app.ui.screens.NewSessionDialog
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.hermesmobile.app.ui.screens.ProfileConversationListBody
import org.hermesmobile.app.ui.screens.ProfileConversationListHeader
import org.hermesmobile.app.ui.screens.SessionFilesPanelContent

/** Thin coordinator connecting bidirectional swipe navigation with the list and chat screens. */
@Composable
internal fun ColumnScope.ProfileConversationPages(
    state: ProfileReadState,
    light: Boolean,
    onSettings: () -> Unit,
    onRefresh: () -> Unit,
    onMore: (String) -> Unit,
    onOpen: (ProfileConversationKey) -> Boolean,
    onClose: () -> Unit,
    onRetry: () -> Unit,
    onOlder: () -> Unit,
    onReturnToLegacy: () -> Unit = {},
    onDraftChange: (String) -> Unit = {},
    onSend: () -> Unit = {},
    onEnqueue: () -> Unit = {},
    onCheckReceipt: () -> Unit = {},
    onDeleteQueued: (String) -> Unit = {},
    onForceSendQueued: (String) -> Unit = {},
    onCreateSession: (String, String) -> Unit = { _, _ -> },
    onDecideApproval: (ProfilePendingApproval, String) -> Unit = { _, _ -> },
    onRespondClarify: (ProfilePendingClarify, String) -> Unit = { _, _ -> },
    onPinConversation: (ProfileConversationKey, Boolean) -> Unit = { _, _ -> },
    onRenameConversation: (ProfileConversationKey, String) -> Unit = { _, _ -> },
    onInterrupt: () -> Unit = {},
    onPickImage: () -> Unit = {},
    onTakePhoto: () -> Unit = {},
    onPickDocument: () -> Unit = {},
    onClearAttachment: () -> Unit = {},
    onRetryShare: () -> Unit = {},
    onPreviewAttachment: (ByteArray) -> Unit = {},
    onLoadReplyImage: suspend (String, String) -> ByteArray? = { _, _ -> null },
    onPeekCachedReplyMedia: suspend (String, String) -> ByteArray? = { _, _ -> null },
    onPreviewBitmap: (Bitmap) -> Unit = {},
    isRecordingVoice: Boolean = false,
    isManualRecordingPaused: Boolean = false,
    manualRecordingPauseReason: String? = null,
    recordingElapsedMs: Long = 0L,
    recordingLevel: Float = 0f,
    recordingElapsedMsProvider: (() -> Long)? = null,
    recordingLevelProvider: (() -> Float)? = null,
    onStartRecordVoice: () -> Unit = {},
    onResumeRecordVoice: () -> Unit = {},
    onCancelRecordVoice: () -> Unit = {},
    onStopRecordToDraft: () -> Unit = {},
    onStopRecordAndSend: () -> Unit = {},
    liveVoicePhase: LiveVoicePhase = LiveVoicePhase.IDLE,
    liveVoiceError: String? = null,
    onStartLiveVoiceChat: () -> Unit = {},
    onLiveVoicePrimaryAction: () -> Unit = {},
    onCloseLiveVoiceChat: () -> Unit = {},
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
    onApplyVoiceDraft: () -> Unit = {},
    onClearVoiceDraft: () -> Unit = {},
    onCheckVoiceDraftStatus: () -> Unit = {},
    onSpeakMessage: (Any) -> Unit = {},
    isPlayingSpeech: Boolean = false,
    onPlaySpeech: (ByteArray) -> Unit = {},
    onStopSpeech: () -> Unit = {},
    onClearSpeech: () -> Unit = {},
    onCheckSpeechStatus: () -> Unit = {},
    onPauseChat: () -> Unit = {},
    hasDraftFor: (ProfileConversationKey) -> Boolean = { false },
    activeAccent: ActiveChatAccent = ActiveChatAccent.NEON_BLUE,
    activeAnimation: ActiveChatAnimation = ActiveChatAnimation.COMET,
    accentSelection: AccentSelection = AccentSelection.Preset(activeAccent),
    updateBanner: (@Composable () -> Unit)? = null,
    onDismissCreateError: () -> Unit = {},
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
    privateProfiles: Set<String> = emptySet(),
    exportUnlockedForChat: Boolean = false,
    onRequestTogglePrivateExport: () -> Unit = {},
    onRetryCreate: () -> Unit = {},
    onCheckQueuedReceipt: (String) -> Unit = {},
    onEditVoiceDraft: (String) -> Unit = {},
    onCreateSessionInProject: ((String, String, String?) -> Unit)? = null,
    onLoadProjects: (String) -> Unit = {},
    onRemoveAttachment: (String) -> Unit = { onClearAttachment() },
    onLoadReplyMediaDetailed: (suspend (String, String) -> Result<ByteArray>)? = null,
    onFormatReplyMediaError: (Throwable?) -> String = { "" },
    onPreviewImageBytes: ((Bitmap, ByteArray, String, String) -> Unit)? = null,
    onRefreshSessionFiles: () -> Unit = {},
    onToggleLocalVad: () -> Unit = {},
    overlayEnabled: Boolean = false,
    onRequestOverlayPermission: (() -> Unit)? = null,
    onLoadOperationGroup: (groupKey: String, fromRowId: String, toRowId: String, append: Boolean) -> Unit = { _, _, _, _ -> },
) {
    var search by remember { mutableStateOf("") }
    var filterRef by remember { mutableStateOf<String?>(null) }
    var choosing by remember { mutableStateOf(false) }
    var chosenForCreate by remember { mutableStateOf<String?>(null) }
    var newTitle by remember { mutableStateOf("") }
    var awaitingCreate by remember { mutableStateOf(false) }
    LaunchedEffect(awaitingCreate, state.creating, state.pendingCreate, state.createError) {
        if (awaitingCreate && !state.creating) {
            awaitingCreate = false
            // An ambiguous result gets its own retry action with the original request ID.
            if (state.createError != null && state.pendingCreate == null) {
                choosing = true
            } else {
                chosenForCreate = null
                newTitle = ""
            }
        }
    }
    val profiles = remember(state.catalog) { state.catalog.associateBy { it.ref } }
    val filter = profiles[filterRef]
    val listSearchSealed = (filterRef != null && filterRef in privateProfiles) ||
        (filterRef == null && privateProfiles.isNotEmpty())
    var wasListSearchSealed by remember { mutableStateOf(listSearchSealed) }
    LaunchedEffect(listSearchSealed) {
        if (wasListSearchSealed && !listSearchSealed) {
            search = ""
        }
        wasListSearchSealed = listSearchSealed
    }
    val chat = state.chat
    var showingList by remember { mutableStateOf(chat == null) }
    var chatSearchOpen by remember(chat?.key) { mutableStateOf(false) }
    var filesSheetOpen by remember(chat?.key) { mutableStateOf(false) }
    val layout = rememberAdaptiveLayout()
    val isSplitView = layout.showSplitView
    var sidebarCollapsed by remember { mutableStateOf(false) }
    val sidebarVisible = !sidebarCollapsed || chat == null
    val sidebarSearchFocus = remember { FocusRequester() }
    var pendingSearchFocus by remember { mutableStateOf(false) }

    LaunchedEffect(pendingSearchFocus, sidebarVisible) {
        if (pendingSearchFocus && sidebarVisible) {
            pendingSearchFocus = false
            runCatching { sidebarSearchFocus.requestFocus() }
        }
    }
    LaunchedEffect(chat?.key, chat?.opening, state.openChatEvent) {
        showingList = chat == null
    }
    LaunchedEffect(state.catalogUnavailable, state.returnToLegacy, state.catalog) {
        if (filterRef !in profiles) filterRef = null
        if (state.returnToLegacy || (chosenForCreate != null && chosenForCreate !in profiles)) {
            choosing = false; chosenForCreate = null; newTitle = ""
        }
    }
    BackHandler(!isSplitView && chat != null && !showingList) {
        onPauseChat()
        showingList = true
    }
    BackHandler(isSplitView && sidebarCollapsed && chat != null) {
        sidebarCollapsed = false
    }

    updateBanner?.invoke()

    val renderChatHeader: @Composable (Boolean) -> Unit = { showBack ->
        if (chat != null) {
            key(chat.key, chat.opening) {
                CleanChatHeader(
                    chat.title,
                    profiles[chat.key.profileRef]?.label,
                    chatFreshness(
                        ChatFreshnessFacts(
                            history = when {
                                chat.window == null -> ChatFreshnessHistory.NONE
                                chat.window.browsingOlder -> ChatFreshnessHistory.OLDER
                                else -> ChatFreshnessHistory.CONFIRMED_HEAD
                            },
                            live = when {
                                chat.unavailable || state.catalogUnavailable -> ChatFreshnessLive.UNAVAILABLE
                                chat.liveReady -> ChatFreshnessLive.READY
                                else -> ChatFreshnessLive.UNKNOWN
                            },
                            boundedAttemptRunning = chat.loading && chat.window == null,
                            block = if (chat.unavailable) ChatFreshnessBlock.HISTORY_UNAVAILABLE else null,
                            lastConfirmedAt = chat.lastConfirmedAt,
                            canCheckConnection = !chat.loading,
                        ),
                        language = LocalAppLanguage.current,
                    ),
                    { onPauseChat(); showingList = true },
                    onSettings,
                    onRetry,
                    onToggleSearch = { chatSearchOpen = !chatSearchOpen },
                    isPrivateProfile = chat.key.profileRef in privateProfiles,
                    exportUnlocked = exportUnlockedForChat,
                    onTogglePrivateExport = onRequestTogglePrivateExport,
                    showBackButton = showBack,
                    onOpenFiles = { filesSheetOpen = true },
                    showSidebarToggle = isSplitView && !showBack,
                    sidebarCollapsed = !sidebarVisible,
                    onToggleSidebar = { sidebarCollapsed = !sidebarCollapsed },
                )
            }
        }
    }

    val renderListBody: @Composable ColumnScope.() -> Unit = {
        ProfileConversationListBody(
            state = state,
            profiles = profiles,
            filter = filter,
            onSelectFilter = { nextRef ->
                val nextSealed = (nextRef != null && nextRef in privateProfiles) ||
                    (nextRef == null && privateProfiles.isNotEmpty())
                if (listSearchSealed && (!nextSealed || nextRef != filterRef)) {
                    search = ""
                }
                filterRef = nextRef
            },
            search = search,
            onSearchChange = { search = it },
            onRefresh = onRefresh,
            onMore = onMore,
            onRowClick = { key ->
                if (key == chat?.key) {
                    showingList = false
                    onOpen(key)
                } else {
                    onOpen(key)
                }
            },
            onPinConversation = onPinConversation,
            onRenameConversation = onRenameConversation,
            hasDraftFor = hasDraftFor,
            activeAccent = activeAccent,
            activeAnimation = activeAnimation,
            accentSelection = accentSelection,
            light = light,
            privateProfiles = privateProfiles,
            onDismissCreateError = onDismissCreateError,
            onRetryCreate = onRetryCreate,
            searchFocusRequester = sidebarSearchFocus,
        )
    }

    val renderChatBody: @Composable ColumnScope.() -> Unit = {
        if (chat != null) {
            ProfileChatBody(
                state = state,
                chat = chat,
                light = light,
                accentSelection = accentSelection,
                onOlder = onOlder,
                onDraftChange = onDraftChange,
                onSend = onSend,
                onEnqueue = onEnqueue,
                onCheckReceipt = onCheckReceipt,
                onDeleteQueued = onDeleteQueued,
                onCheckQueuedReceipt = onCheckQueuedReceipt,
                onForceSendQueued = onForceSendQueued,
                onDecideApproval = onDecideApproval,
                onRespondClarify = onRespondClarify,
                onInterrupt = onInterrupt,
                onPickImage = onPickImage,
                onTakePhoto = onTakePhoto,
                onPickDocument = onPickDocument,
                onClearAttachment = onClearAttachment,
                onRemoveAttachment = onRemoveAttachment,
                onRetryShare = onRetryShare,
                onPreviewAttachment = onPreviewAttachment,
                onLoadReplyImage = onLoadReplyImage,
                onLoadReplyMediaDetailed = onLoadReplyMediaDetailed,
                onFormatReplyMediaError = onFormatReplyMediaError,
                onPeekCachedReplyMedia = onPeekCachedReplyMedia,
                onPreviewBitmap = onPreviewBitmap,
                onPreviewImageBytes = onPreviewImageBytes,
                isRecordingVoice = isRecordingVoice,
                isManualRecordingPaused = isManualRecordingPaused,
                manualRecordingPauseReason = manualRecordingPauseReason,
                recordingElapsedMs = recordingElapsedMs,
                recordingLevel = recordingLevel,
                recordingElapsedMsProvider = recordingElapsedMsProvider,
                recordingLevelProvider = recordingLevelProvider,
                onStartRecordVoice = onStartRecordVoice,
                onResumeRecordVoice = onResumeRecordVoice,
                onCancelRecordVoice = onCancelRecordVoice,
                onStopRecordToDraft = onStopRecordToDraft,
                onStopRecordAndSend = onStopRecordAndSend,
                liveVoicePhase = liveVoicePhase,
                liveVoiceError = liveVoiceError,
                onStartLiveVoiceChat = onStartLiveVoiceChat,
                onLiveVoicePrimaryAction = onLiveVoicePrimaryAction,
                onCloseLiveVoiceChat = onCloseLiveVoiceChat,
                localVadEnabled = localVadEnabled,
                vadSpeechDetected = vadSpeechDetected,
                vadSilenceProgress = vadSilenceProgress,
                backgroundFgsEnabled = backgroundFgsEnabled,
                liveVoicePauseReason = liveVoicePauseReason,
                onToggleBackgroundFgs = onToggleBackgroundFgs,
                onToggleLiveVoicePause = onToggleLiveVoicePause,
                awaitingManualLiveConfirm = awaitingManualLiveConfirm,
                onConfirmPendingLiveVoice = onConfirmPendingLiveVoice,
                onDiscardPendingLiveVoice = onDiscardPendingLiveVoice,
                onApplyVoiceDraft = onApplyVoiceDraft,
                onEditVoiceDraft = onEditVoiceDraft,
                onClearVoiceDraft = onClearVoiceDraft,
                onCheckVoiceDraftStatus = onCheckVoiceDraftStatus,
                onSpeakMessage = onSpeakMessage,
                isPlayingSpeech = isPlayingSpeech,
                onPlaySpeech = onPlaySpeech,
                onStopSpeech = onStopSpeech,
                onClearSpeech = onClearSpeech,
                onCheckSpeechStatus = onCheckSpeechStatus,
                searchOpen = chatSearchOpen,
                onCloseSearch = { chatSearchOpen = false },
                onDismissSendError = onDismissSendError,
                onRefreshControls = onRefreshControls,
                onForceRefreshControls = onForceRefreshControls,
                onUpdateControls = onUpdateControls,
                onCompactSession = onCompactSession,
                onSteer = onSteer,
                pinnedModels = pinnedModels,
                hiddenDesktopModels = hiddenDesktopModels,
                onTogglePinModel = onTogglePinModel,
                onAddSelectedModel = onAddSelectedModel,
                onRemoveSelectedModel = onRemoveSelectedModel,
                onSelectAndAddModel = onSelectAndAddModel,
                onPreviewVideo = onPreviewVideo,
                onEnsureSkillsLoaded = onEnsureSkillsLoaded,
                isPrivateProfile = chat.key.profileRef in privateProfiles,
                exportUnlocked = exportUnlockedForChat,
                onRequestTogglePrivateExport = onRequestTogglePrivateExport,
                filesSheetOpen = filesSheetOpen,
                onDismissFilesSheet = { filesSheetOpen = false },
                onRefreshSessionFiles = onRefreshSessionFiles,
                useDockedFilesPanel = layout.useDockedFilesPanel,
                onToggleLocalVad = onToggleLocalVad,
                overlayEnabled = overlayEnabled,
                onRequestOverlayPermission = onRequestOverlayPermission,
                onLoadOperationGroup = onLoadOperationGroup,
            )
        }
    }

    if (isSplitView) {
        val sortedVisibleRows = remember(state.rows, profiles, filterRef, search) {
            ProfileConversationSorter.sort(
                state.rows.filter { row ->
                    row.key.profileRef in profiles &&
                        (filterRef == null || row.key.profileRef == filterRef) &&
                        (search.isBlank() || row.metadata.optString("title").contains(search, ignoreCase = true))
                },
            )
        }
        val canCreateNew = profiles.isNotEmpty() && !state.loading && !state.creating
        Row(
            Modifier
                .weight(1f)
                .fillMaxWidth()
                .onPreviewKeyEvent { event ->
                    if (event.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
                    val ctrl = event.isCtrlPressed
                    val alt = event.isAltPressed
                    when {
                        ctrl && !alt && event.key == Key.B && chat != null -> {
                            sidebarCollapsed = !sidebarCollapsed
                            true
                        }
                        ctrl && !alt && event.key == Key.N && canCreateNew && !choosing -> {
                            chosenForCreate = filter?.ref
                            newTitle = ""
                            choosing = true
                            true
                        }
                        ctrl && !alt && event.key == Key.F && chat != null -> {
                            chatSearchOpen = !chatSearchOpen
                            true
                        }
                        ctrl && !alt && event.key == Key.K -> {
                            sidebarCollapsed = false
                            pendingSearchFocus = true
                            true
                        }
                        !ctrl && !alt && event.key == Key.Escape -> {
                            when {
                                filesSheetOpen -> { filesSheetOpen = false; true }
                                chatSearchOpen -> { chatSearchOpen = false; true }
                                search.isNotBlank() -> { search = ""; true }
                                else -> false
                            }
                        }
                        alt && !ctrl && (event.key == Key.DirectionUp || event.key == Key.DirectionDown) && sortedVisibleRows.isNotEmpty() -> {
                            val currentIdx = sortedVisibleRows.indexOfFirst { it.key == chat?.key }
                            val nextIdx = if (event.key == Key.DirectionUp) {
                                if (currentIdx <= 0) sortedVisibleRows.lastIndex else currentIdx - 1
                            } else {
                                if (currentIdx < 0 || currentIdx >= sortedVisibleRows.lastIndex) 0 else currentIdx + 1
                            }
                            onOpen(sortedVisibleRows[nextIdx].key)
                            true
                        }
                        else -> false
                    }
                }
                .focusable()
                .testTag("TabletSplitView"),
        ) {
            if (sidebarVisible) {
                Column(
                    Modifier
                        .width(layout.sidebarWidthDp.dp)
                        .fillMaxHeight()
                        .testTag("TabletSidebarPane"),
                ) {
                    ProfileConversationListHeader(
                        light = light,
                        canCreate = canCreateNew,
                        loading = state.loading,
                        onCreateClick = { chosenForCreate = filter?.ref; newTitle = ""; choosing = true },
                        onRefresh = onRefresh,
                        onSettings = onSettings,
                    )
                    renderListBody()
                }
                VerticalDivider()
            }
            Box(
                modifier = Modifier.weight(1f).fillMaxHeight(),
                contentAlignment = Alignment.TopCenter,
            ) {
                if (chat != null) {
                    val maxChatW = if (sidebarVisible) layout.chatMaxWidthDp else layout.chatMaxWidthDp + 140
                    Column(Modifier.fillMaxHeight().widthIn(max = maxChatW.dp).fillMaxWidth()) {
                        renderChatHeader(false)
                        renderChatBody()
                    }
                } else {
                    Box(
                        Modifier.fillMaxSize().padding(32.dp).testTag("TabletEmptyChatPlaceholder"),
                        contentAlignment = Alignment.Center,
                    ) {
                        Surface(
                            modifier = Modifier.widthIn(max = 440.dp).fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            tonalElevation = 1.dp,
                            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                        ) {
                            Column(
                                modifier = Modifier.padding(horizontal = 28.dp, vertical = 32.dp),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                Image(
                                    painter = painterResource(
                                        if (light) R.drawable.ic_hermes_splash_light else R.drawable.ic_hermes_splash_dark,
                                    ),
                                    contentDescription = "Hermes",
                                    modifier = Modifier.size(56.dp),
                                    contentScale = ContentScale.Fit,
                                )
                                Text(
                                    tr(R.string.tablet_empty_chat_title),
                                    style = MaterialTheme.typography.titleMedium,
                                    color = MaterialTheme.colorScheme.onSurface,
                                    textAlign = TextAlign.Center,
                                )
                                Text(
                                    tr(R.string.tablet_empty_chat_hint),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    textAlign = TextAlign.Center,
                                )
                                if (profiles.isNotEmpty()) {
                                    Text(
                                        tr(R.string.tablet_empty_profiles_summary, profiles.size),
                                        style = MaterialTheme.typography.labelMedium,
                                        color = MaterialTheme.colorScheme.primary,
                                        textAlign = TextAlign.Center,
                                    )
                                }
                                Spacer(Modifier.height(4.dp))
                                Button(
                                    enabled = canCreateNew,
                                    onClick = { chosenForCreate = filter?.ref; newTitle = ""; choosing = true },
                                    modifier = Modifier.heightIn(min = 48.dp).testTag("TabletEmptyNewChatButton"),
                                ) {
                                    Text(tr(R.string.tablet_empty_new_chat))
                                }
                                Text(
                                    tr(R.string.tablet_shortcuts_hint),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.8f),
                                    textAlign = TextAlign.Center,
                                    modifier = Modifier.padding(top = 6.dp),
                                )
                            }
                        }
                    }
                }
            }
            if (layout.useDockedFilesPanel && filesSheetOpen && chat != null) {
                VerticalDivider()
                Surface(
                    modifier = Modifier
                        .width(340.dp)
                        .fillMaxHeight()
                        .testTag("TabletSessionFilesPanel"),
                    color = MaterialTheme.colorScheme.surface,
                ) {
                    SessionFilesPanelContent(
                        chat = chat,
                        rows = chat.window?.rows.orEmpty(),
                        isPrivateProfile = chat.key.profileRef in privateProfiles,
                        exportUnlocked = exportUnlockedForChat,
                        onRefreshSessionFiles = onRefreshSessionFiles,
                        onLoadReplyImage = onLoadReplyImage,
                        onLoadReplyMediaDetailed = onLoadReplyMediaDetailed,
                        onFormatReplyMediaError = onFormatReplyMediaError,
                        onRequestTogglePrivateExport = onRequestTogglePrivateExport,
                        isDockedPanel = true,
                        onClose = { filesSheetOpen = false },
                    )
                }
            }
        }
    } else {
        if (showingList || chat == null) {
            ProfileConversationListHeader(
                light = light,
                canCreate = profiles.isNotEmpty() && !state.loading && !state.creating,
                loading = state.loading,
                onCreateClick = { chosenForCreate = filter?.ref; newTitle = ""; choosing = true },
                onRefresh = onRefresh,
                onSettings = onSettings,
            )
        } else {
            renderChatHeader(true)
        }

        ConversationPages(
            showingList || chat == null,
            chat != null,
            { visible ->
                if (visible != showingList) {
                    if (visible) onPauseChat()
                    showingList = visible
                }
            },
            Modifier.weight(1f),
            list = renderListBody,
            chat = renderChatBody,
        )
    }

    if (choosing) {
        NewSessionDialog(
            state = state,
            target = profiles[chosenForCreate],
            newTitle = newTitle,
            onTitleChange = { newTitle = it },
            onChooseProfile = { chosenForCreate = it },
            onCreate = { ref, title ->
                choosing = false
                awaitingCreate = true
                onCreateSession(ref, title)
            },
            onDismiss = { choosing = false; chosenForCreate = null; newTitle = "" },
            privateProfiles = privateProfiles,
            projects = chosenForCreate?.let { state.projectsByProfile[it].orEmpty() }.orEmpty(),
            onLoadProjects = onLoadProjects,
            onCreateInProject = if (onCreateSessionInProject != null) ({ ref, title, projId ->
                choosing = false
                awaitingCreate = true
                onCreateSessionInProject(ref, title, projId)
            }) else null,
        )
    }
}
