package org.hermesmobile.app.ui

import android.graphics.Bitmap
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfilePendingApproval
import org.hermesmobile.app.data.ProfilePendingClarify
import org.hermesmobile.app.data.ProfileReadState
import org.hermesmobile.app.ui.components.ActiveVideoPreview
import org.hermesmobile.app.ui.screens.NewSessionDialog
import org.hermesmobile.app.ui.screens.ProfileChatBody
import org.hermesmobile.app.ui.screens.ProfileConversationListBody
import org.hermesmobile.app.ui.screens.ProfileConversationListHeader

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
    val profiles = state.catalog.associateBy { it.ref }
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

    LaunchedEffect(chat?.key, chat?.opening, state.openChatEvent) {
        showingList = chat == null
    }
    LaunchedEffect(state.catalogUnavailable, state.returnToLegacy, state.catalog) {
        if (filterRef !in profiles) filterRef = null
        if (state.returnToLegacy || (chosenForCreate != null && chosenForCreate !in profiles)) {
            choosing = false; chosenForCreate = null; newTitle = ""
        }
    }
    BackHandler(chat != null && !showingList) {
        onPauseChat()
        showingList = true
    }

    updateBanner?.invoke()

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
            )
        }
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
        list = {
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
            )
        },
        chat = {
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
                    onRetryShare = onRetryShare,
                    onPreviewAttachment = onPreviewAttachment,
                    onLoadReplyImage = onLoadReplyImage,
                    onPeekCachedReplyMedia = onPeekCachedReplyMedia,
                    onPreviewBitmap = onPreviewBitmap,
                    isRecordingVoice = isRecordingVoice,
                    isManualRecordingPaused = isManualRecordingPaused,
                    manualRecordingPauseReason = manualRecordingPauseReason,
                    recordingElapsedMs = recordingElapsedMs,
                    recordingLevel = recordingLevel,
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
                )
            }
        },
    )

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
        )
    }
}
