package org.hermesmobile.app.data

import org.json.JSONArray
import org.json.JSONObject

internal data class ProfileReadAuthority(val binding: String, val generation: Long)
internal data class LocalProfile(val ref: String, val label: String)
internal fun validLocalProfileRef(value: String) = value.length in 1..256 && value.all { it.code in 33..126 && it != ',' }
internal data class ProfileConversationKey(val pc: ProfileReadAuthority, val profileRef: String, val sessionId: String)
internal data class ProfileConversation(val key: ProfileConversationKey, val metadata: JSONObject) {
    fun projectName(): String? =
        (metadata.opt("project_name") as? String)?.takeIf { it.isNotBlank() }
            ?: (metadata.optJSONObject("presentation")?.opt("project_name") as? String)?.takeIf { it.isNotBlank() }

    fun isPinned(): Boolean = metadata.optBoolean("pinned", false)

    fun isRunning(): Boolean = metadata.optString("state").equals("running", ignoreCase = true)

    fun isUnread(): Boolean = metadata.optBoolean("unread", false)

    fun pendingCount(): Int {
        val explicit = metadata.optInt("pending_approvals", 0).coerceAtLeast(0) +
            metadata.optInt("pending_clarifies", 0).coerceAtLeast(0)
        if (explicit > 0) return explicit
        return if (metadata.optBoolean("needs_input", false)) 1 else 0
    }

    fun lastActiveEpoch(): Double {
        fun parseEpoch(raw: Any?): Double? = when (raw) {
            is Number -> raw.toDouble().takeIf { it.isFinite() && it > 0.0 }
            is String -> raw.trim().takeIf { it.isNotEmpty() }?.let { s ->
                s.toDoubleOrNull()?.takeIf { it.isFinite() && it > 0.0 }
                    ?: runCatching { java.time.Instant.parse(s).toEpochMilli() / 1000.0 }.getOrNull()
                    ?: runCatching { java.time.OffsetDateTime.parse(s).toInstant().toEpochMilli() / 1000.0 }.getOrNull()
            }
            else -> null
        }
        return parseEpoch(metadata.opt("last_active")) ?: parseEpoch(metadata.opt("started_at")) ?: 0.0
    }
}

internal object ProfileConversationSorter {
    fun sort(rows: List<ProfileConversation>): List<ProfileConversation> =
        rows.sortedWith(
            compareByDescending<ProfileConversation> { it.isPinned() }
                .thenByDescending { it.lastActiveEpoch() },
        )
}
internal data class ProfileInventory(
    val rows: List<ProfileConversation>,
    val cursor: String?,
    val partial: Boolean,
    val pages: Int = 1,
)

internal data class ProfilePendingApproval(
    val requestId: String,
    val sessionId: String,
    val executionGeneration: Long,
    val toolName: String,
    val summary: String,
    val deciding: Boolean = false,
    val choices: Set<String> = setOf("once", "deny"),
)

internal data class ProfilePendingClarify(
    val requestId: String,
    val sessionId: String,
    val executionGeneration: Long,
    val question: String,
    val options: List<String> = emptyList(),
    val responding: Boolean = false,
)

internal const val MAX_PENDING_ATTACHMENTS = 5

internal data class ChatOperationStep(
    val id: String,
    val toolName: String,
    val argsSummary: String? = null,
    val status: String = "completed", // running | completed | failed
    val resultPreview: String? = null,
    val timestamp: String? = null,
    val durationLabel: String? = null,
)

/** Ephemeral RAM-only on-demand state for a collapsed `operation_group` pill (never cached to disk). */
internal data class OperationGroupState(
    val steps: List<ChatOperationStep> = emptyList(),
    val total: Int = 0,
    val hasMore: Boolean = false,
    val loading: Boolean = false,
    val error: String? = null,
    val loadedOnce: Boolean = false,
    val notFound: Boolean = false,
    val nextOffset: Int = 0,
)

internal data class ProfileProjectOption(
    val projectId: String,
    val label: String,
    val sessionCount: Int = 0,
)

internal data class PcHealthStatus(
    val connected: Boolean,
    val backendMode: String = "stock",
    val bridgeUptimeSeconds: Long = 0L,
    val voiceLocalAvailable: Boolean = false,
    val tlsCertExpiresAt: String? = null,
    val tlsCertDaysRemaining: Int? = null,
    val tlsCertWarning: Boolean = false,
    val tlsCertRestartRequired: Boolean = false,
    val latencyMs: Long? = null,
    val checkedAtMs: Long = 0L,
    val loading: Boolean = false,
    val error: String? = null,
)

internal data class ProfileAttachmentDraft(
    val artifactId: String,
    val filename: String,
    val mime: String,
    val previewBytes: ByteArray,
    val isImage: Boolean = mime.startsWith("image/"),
    val sizeBytes: Long = previewBytes.size.toLong(),
    val expiresAtMs: Long? = null,
)

internal sealed interface VoiceProviderFailure {
    object Read : VoiceProviderFailure
    data class Write(val httpStatus: Int? = null) : VoiceProviderFailure
}

internal data class ProfileVoiceProvidersState(
    val sttProvider: String = "local",
    val ttsProvider: String = "local",
    val localAvailable: Boolean = true,
    val elevenlabsConfigured: Boolean = false,
    val cloudNotice: String = "Tryb chmurowy ElevenLabs: nagranie/tekst są wysyłane do zewnętrznego API ElevenLabs (obowiązuje retencja dostawcy). Klucz API pozostaje wyłącznie na PC.",
    val loaded: Boolean = false,
    val loading: Boolean = false,
    val error: VoiceProviderFailure? = null,
)

internal data class ProfileVoiceDraftState(
    val voiceId: String,
    val status: String, // processing | ready | failed
    val text: String = "",
    val provider: String = "local",
    val error: String? = null,
    val lookupAvailable: Boolean = false,
    val directSubmissionId: String? = null,
    val fromLiveVoice: Boolean = false,
)

internal data class ProfileSpeechState(
    val requestId: String,
    val messageId: Any,
    val status: String, // processing | ready | failed
    val provider: String = "local",
    val audioBytes: ByteArray? = null,
    val error: String? = null,
)

internal data class ProfileModelProvider(
    val slug: String,
    val name: String,
    val isCurrent: Boolean = false,
    val models: List<String> = emptyList(),
)

internal data class ProfileSuggestedModel(
    val model: String,
    val provider: String,
)

internal data class ProfileSessionControls(
    val model: String = "",
    val provider: String = "",
    val reasoningEffort: String = "",
    val reasoningEffortWire: String = "",
    val contextTokens: Long = 0L,
    val contextLength: Long = 0L,
    val contextPercent: Int? = null,
    val contextEstimated: Boolean = false,
    val totalTokens: Long = 0L,
    val compressionCount: Int = 0,
    val suggestedModels: List<ProfileSuggestedModel> = emptyList(),
    val providers: List<ProfileModelProvider> = emptyList(),
    val visibleModels: List<String> = emptyList(),
    val hiddenProviders: List<String> = emptyList(),
    val desktopVisibleCustomized: Boolean = false,
    val visibleModelsSync: Boolean = false,
    val loading: Boolean = false,
    val saving: Boolean = false,
    val compacting: Boolean = false,
    val error: String? = null,
    val notice: String? = null,
    val confirmToken: String? = null,
    val confirmMessage: String? = null,
    val pendingModel: String? = null,
    val pendingProvider: String? = null,
    val contextAvailable: Boolean = true,
)

internal data class ProfileSkillItem(
    val command: String,
    val name: String,
    val description: String = "",
    val origin: String = "",
    val usage: Int = 0,
)

internal data class ProfileChat(
    val key: ProfileConversationKey,
    val title: String,
    val opening: Long,
    val window: MobileViewWindow? = null,
    val owner: MobileViewOwner? = null,
    val unavailable: Boolean = false,
    val loading: Boolean = true,
    val olderError: String? = null,
    val draft: String = "",
    val draftTruncatedNotice: String? = null,
    val draftEvictedNotice: String? = null,
    val sending: Boolean = false,
    val pendingSubmissionId: String? = null,
    val sendStatus: String? = null,
    val sendError: String? = null,
    val executionState: String = "idle",
    val executionGeneration: Long = 0L,
    val activeTool: String? = null,
    val executionStage: String? = null,
    val streamingText: String? = null,
    val liveOperations: List<ChatOperationStep> = emptyList(),
    val operationGroups: Map<String, OperationGroupState> = emptyMap(),
    val controls: ProfileSessionControls? = null,
    val skills: List<ProfileSkillItem> = emptyList(),
    val skillsLoaded: Boolean = false,
    val skillsLoading: Boolean = false,
    val skillsError: String? = null,
    val steering: Boolean = false,
    val steerNotice: String? = null,
    val pendingApprovals: List<ProfilePendingApproval> = emptyList(),
    val pendingClarifies: List<ProfilePendingClarify> = emptyList(),
    val pendingAttachment: ProfileAttachmentDraft? = null,
    val pendingAttachments: List<ProfileAttachmentDraft> = emptyList(),
    val uploadingAttachment: Boolean = false,
    val retryShare: ValidatedAttachment? = null,
    val sessionFiles: List<org.hermesmobile.app.ui.ReplyImageRef> = emptyList(),
    val sessionFilesLoading: Boolean = false,
    val voiceDraft: ProfileVoiceDraftState? = null,
    val speech: ProfileSpeechState? = null,
    val liveReady: Boolean = false,
    val lastConfirmedAt: java.time.ZonedDateTime? = null,
) {
    /** Unified list of up to 5 staged attachments (backward-compatible with single pendingAttachment). */
    val effectiveAttachments: List<ProfileAttachmentDraft>
        get() = when {
            pendingAttachments.isNotEmpty() -> pendingAttachments
            pendingAttachment != null -> listOf(pendingAttachment)
            else -> emptyList()
        }
}

/** Per-device server-side push filter (FR-053), mirrored from `GET/PUT /mobile/v1/push/preferences`. */
internal data class ProfilePushPreferences(
    val enabled: Boolean = true,
    val scope: String = "all",
    val allowedProfiles: List<String>? = null,
    val allowedProjects: List<String>? = null,
    val loaded: Boolean = false,
    val loading: Boolean = false,
    val error: String? = null,
)

internal data class PendingProfileCreate(
    val profileRef: String,
    val title: String,
    val requestId: String,
    val projectId: String? = null,
)

internal data class ProfileReadState(
    val enabled: Boolean = false,
    val returnToLegacy: Boolean = false,
    val writesEnabled: Boolean = false,
    val catalog: List<LocalProfile> = emptyList(),
    val inventory: Map<String, ProfileInventory> = emptyMap(),
    val failedProfiles: Set<String> = emptySet(),
    val catalogUnavailable: Boolean = false,
    val networkError: String? = null,
    val loading: Boolean = false,
    val creating: Boolean = false,
    val createError: String? = null,
    val chat: ProfileChat? = null,
    val queued: List<ProfileQueuedItem> = emptyList(),
    val voiceProviders: ProfileVoiceProvidersState = ProfileVoiceProvidersState(),
    val pushTesting: Boolean = false,
    val pushTestStatus: String? = null,
    val pushPreferences: ProfilePushPreferences = ProfilePushPreferences(),
    val pinnedPrefetchDone: Boolean = false,
    val checkingConnection: Boolean = false,
    val connectionCheckOk: Boolean? = null,
    val connectionCheckLatencyMs: Long? = null,
    val connectionCheckError: String? = null,
    val connectionCheckTime: String? = null,
    val pcHealth: PcHealthStatus? = null,
    val pcHealthLoading: Boolean = false,
    val projectsByProfile: Map<String, List<ProfileProjectOption>> = emptyMap(),
    val projectsLoading: Boolean = false,
    val liveStreamConnected: Boolean = false,
    val pendingCreate: PendingProfileCreate? = null,
    val openChatEvent: Long = 0L,
    val inventoryConfirmed: Boolean = false,
) {
    val canLimitPushProjects: Boolean get() = inventoryConfirmed && !loading && !partial &&
        catalog.isNotEmpty() && catalog.all { inventory[it.ref]?.partial == false }
    val rows: List<ProfileConversation> get() = inventory.values.flatMap { it.rows }
    val partial: Boolean get() = catalogUnavailable || failedProfiles.isNotEmpty() || inventory.values.any { it.partial }
    fun queuedFor(ref: String, sessionId: String): List<ProfileQueuedItem> =
        queued.filter { it.profileRef == ref && it.sessionId == sessionId }
}

internal enum class LiveAuthRefreshResult {
    REFRESHED,
    TRANSIENT_ERROR,
    PERMANENT_FAILURE,
}

internal interface ProfileReadSource {
    suspend fun supported(): Boolean
    suspend fun writesSupported(): Boolean = false
    suspend fun catalog(): JSONObject
    suspend fun inventory(ref: String, cursor: String?): JSONObject
    suspend fun history(ref: String, session: String, cursor: String?): JSONObject
    suspend fun sessionOperations(
        ref: String,
        sessionId: String,
        fromRowId: String,
        toRowId: String,
        offset: Int = 0,
        limit: Int = 30,
    ): JSONObject = JSONObject().put("operations", JSONArray()).put("total", 0).put("has_more", false)
    suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject =
        throw UnsupportedOperationException("Profile writes unsupported")
    suspend fun submitWithAttachments(
        ref: String,
        session: String,
        submissionId: String,
        text: String,
        attachments: List<String>,
    ): JSONObject = submit(ref, session, submissionId, text)
    suspend fun submitGuarded(
        ref: String,
        session: String,
        submissionId: String,
        text: String,
        attachments: List<String>,
        expectedVisibleHead: String?,
        onWireStart: (() -> Unit)? = null,
    ): JSONObject {
        onWireStart?.invoke()
        return if (attachments.isNotEmpty()) {
            submitWithAttachments(ref, session, submissionId, text, attachments)
        } else {
            submit(ref, session, submissionId, text)
        }
    }
    suspend fun receipt(ref: String, submissionId: String): JSONObject =
        throw UnsupportedOperationException("Profile writes unsupported")
    suspend fun createSession(ref: String, title: String, requestId: String): JSONObject =
        throw UnsupportedOperationException("Profile create unsupported")
    suspend fun createSessionInProject(ref: String, title: String, requestId: String, projectId: String?): JSONObject =
        createSession(ref, title, requestId)
    suspend fun projects(ref: String): JSONObject =
        JSONObject().put("projects", JSONArray())
    suspend fun sessionFiles(ref: String, sessionId: String): JSONObject =
        JSONObject().put("files", JSONArray())
    suspend fun deleteArtifact(ref: String, artifactId: String) {}
    suspend fun pcHealth(): JSONObject = JSONObject()
    fun openLiveStream(
        onMessage: (String) -> Unit,
        onConnected: () -> Unit,
        onClosed: (Int) -> Unit,
    ): okhttp3.WebSocket? = null
    suspend fun refreshLiveAuth(): LiveAuthRefreshResult = LiveAuthRefreshResult.PERMANENT_FAILURE
    suspend fun requests(ref: String, sessionId: String): JSONObject =
        JSONObject().put("requests", JSONArray()).put("execution_state", "idle").put("execution_generation", 0)
    suspend fun sessionControls(ref: String, sessionId: String, forceRefresh: Boolean = false): JSONObject =
        JSONObject().put("model", "").put("provider", "").put("reasoning_effort", "").put("providers", JSONArray())
    suspend fun skills(ref: String, sessionId: String? = null): JSONObject =
        JSONObject().put("skills", JSONArray())
    suspend fun updateSessionControls(
        ref: String,
        sessionId: String,
        model: String? = null,
        provider: String? = null,
        reasoningEffort: String? = null,
        confirm: String? = null,
        visibilityAction: String? = null,
        visibilityProvider: String? = null,
        visibilityModel: String? = null,
    ): JSONObject = throw UnsupportedOperationException("Session controls unsupported")
    suspend fun steerSession(
        ref: String,
        sessionId: String,
        text: String,
        executionGeneration: Long? = null,
    ): JSONObject = throw UnsupportedOperationException("Session steer unsupported")
    suspend fun compactSession(ref: String, sessionId: String): JSONObject =
        throw UnsupportedOperationException("Session compact unsupported")
    suspend fun decide(ref: String, requestId: String, sessionId: String, executionGeneration: Long, choice: String): JSONObject =
        throw UnsupportedOperationException("Profile approvals unsupported")
    suspend fun clarify(ref: String, requestId: String, sessionId: String, executionGeneration: Long, answer: String): JSONObject =
        throw UnsupportedOperationException("Profile clarify unsupported")
    suspend fun mutateSession(ref: String, sessionId: String, operation: String, title: String? = null, pinned: Boolean? = null): JSONObject =
        throw UnsupportedOperationException("Profile session mutation unsupported")
    suspend fun interrupt(ref: String, sessionId: String, executionGeneration: Long): JSONObject =
        throw UnsupportedOperationException("Profile interrupt unsupported")
    suspend fun uploadImage(ref: String, sessionId: String, bytes: ByteArray, mime: String, filename: String): JSONObject =
        throw UnsupportedOperationException("Profile uploads unsupported")
    suspend fun voiceProviders(): JSONObject =
        JSONObject().put("stt_provider", "local").put("tts_provider", "local").put("local_available", true).put("elevenlabs_configured", false)
    suspend fun setVoiceProviders(sttProvider: String?, ttsProvider: String?): JSONObject =
        throw UnsupportedOperationException("Voice provider selection unsupported")
    suspend fun voiceUpload(
        ref: String,
        sessionId: String,
        voiceId: String,
        wav: ByteArray,
        expectedProvider: String? = null,
    ): JSONObject = throw UnsupportedOperationException("Profile voice unsupported")
    suspend fun voiceGet(ref: String, sessionId: String, voiceId: String): JSONObject =
        throw UnsupportedOperationException("Profile voice unsupported")
    suspend fun speechRequest(
        ref: String,
        sessionId: String,
        requestId: String,
        messageId: Any,
        expectedProvider: String? = null,
    ): JSONObject = throw UnsupportedOperationException("Profile speech unsupported")
    suspend fun speechGet(ref: String, sessionId: String, requestId: String): JSONObject =
        throw UnsupportedOperationException("Profile speech unsupported")
    suspend fun speechAudio(ref: String, sessionId: String, requestId: String): ByteArray =
        throw UnsupportedOperationException("Profile speech unsupported")
    suspend fun replyMedia(ref: String, mediaId: String): ByteArray =
        throw UnsupportedOperationException("Reply media unsupported")
    suspend fun sendTestPush(): JSONObject =
        throw UnsupportedOperationException("Push test unsupported")
    suspend fun resolvePushRef(reference: String): JSONObject? = null
    suspend fun pushPreferences(): JSONObject =
        JSONObject().put("enabled", true).put("scope", "all")
    suspend fun updatePushPreferences(
        enabled: Boolean,
        scope: String,
        allowedProfiles: List<String>?,
        allowedProjects: List<String>?,
    ): JSONObject = throw UnsupportedOperationException("Push preferences unsupported")
}
