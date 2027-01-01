package org.hermesmobile.app.data

import java.io.File
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * Authenticated HTTP bridge for multi-profile operations and private OTA updates.
 * Automatically rotates expired Bearer access tokens on HTTP 401 for trusted devices.
 */
internal class ProfileHttpBridge(
    private val endpointProvider: () -> String,
    private val pinProvider: () -> String,
    private val tokenProvider: () -> String,
    private val pairedProvider: () -> Boolean,
    private val hasTrustedDevice: () -> Boolean,
    private val trustedDeviceProvider: () -> TrustedDevice,
    private val profileReadAuthority: () -> ProfileReadAuthority?,
    private val profileReadsEnabled: () -> Boolean,
    private val ensureProfileAuth: suspend (rejectedToken: String?) -> Unit,
    private val gatewayFactory: (String, String, String) -> Gateway,
) : ProfileReadSource {

    @Volatile
    private var writesCapable = false

    @Volatile
    private var lastLiveStreamToken: String? = null

    override suspend fun supported(): Boolean {
        val device = if (hasTrustedDevice()) trustedDeviceProvider() else null
        ensureProfileAuth(null)
        val result = profileHttp { api, budget -> api.profileControl("/capabilities", budget) }
        device?.verifyCapabilities(result)
        check(MobileProtocol.supported(result))
        val readsOk = result.opt("local_profiles_v1") == true
        writesCapable = readsOk && result.opt("local_profiles_write_v1") == true
        return readsOk
    }

    override suspend fun writesSupported(): Boolean = writesCapable

    override suspend fun catalog(): JSONObject =
        profileHttp { api, budget -> api.profileControl("/profiles", budget) }

    override suspend fun inventory(ref: String, cursor: String?): JSONObject =
        profileHttp { api, budget -> api.profileInventory(ref, cursor, budget) }

    override suspend fun history(ref: String, session: String, cursor: String?): JSONObject =
        profileHttp { api, budget -> api.profileHistory(ref, session, cursor, budget) }

    override suspend fun sessionOperations(
        ref: String,
        sessionId: String,
        fromRowId: String,
        toRowId: String,
        offset: Int,
        limit: Int,
    ): JSONObject = profileHttp { api, budget ->
        api.profileSessionOperations(ref, sessionId, fromRowId, toRowId, offset, limit, budget)
    }

    override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject =
        submitWithAttachments(ref, session, submissionId, text, emptyList())

    override suspend fun submitWithAttachments(
        ref: String,
        session: String,
        submissionId: String,
        text: String,
        attachments: List<String>,
    ): JSONObject = submitGuarded(ref, session, submissionId, text, attachments, expectedVisibleHead = null)

    override suspend fun submitGuarded(
        ref: String,
        session: String,
        submissionId: String,
        text: String,
        attachments: List<String>,
        expectedVisibleHead: String?,
        onWireStart: (() -> Unit)?,
    ): JSONObject = profileSubmitHttpCancellable { api, onCall ->
        api.profileSubmit(
            ref,
            session,
            submissionId,
            text,
            attachments,
            expectedVisibleHead,
            onCallCreated = onCall,
            onWireStart = onWireStart,
        )
    }

    override suspend fun receipt(ref: String, submissionId: String): JSONObject =
        profileHttp { api, budget -> api.profileReceipt(ref, submissionId, budget) }

    override suspend fun createSession(ref: String, title: String, requestId: String): JSONObject =
        profileSubmitHttp { api -> api.profileCreateSession(ref, title, requestId, projectId = null) }

    override suspend fun createSessionInProject(
        ref: String,
        title: String,
        requestId: String,
        projectId: String?,
    ): JSONObject = profileSubmitHttp { api -> api.profileCreateSession(ref, title, requestId, projectId = projectId) }

    override suspend fun projects(ref: String): JSONObject =
        profileHttp { api, budget -> api.profileProjects(ref, budget) }

    override suspend fun sessionFiles(ref: String, sessionId: String): JSONObject =
        profileHttp { api, budget -> api.profileSessionFiles(ref, sessionId, budget) }

    override suspend fun deleteArtifact(ref: String, artifactId: String) {
        profileSubmitHttp { api ->
            api.profileDeleteArtifact(ref, artifactId)
            JSONObject()
        }
    }

    override suspend fun pcHealth(): JSONObject =
        profileHttp { api, budget -> api.pcHealth(budget) }

    override fun openLiveStream(
        onMessage: (String) -> Unit,
        onConnected: () -> Unit,
        onClosed: (Int) -> Unit,
    ): okhttp3.WebSocket? {
        if (!pairedProvider() || !profileReadsEnabled()) return null
        val url = endpointProvider()
        val access = tokenProvider()
        val cert = pinProvider()
        if (url.isBlank() || access.isBlank() || cert.isBlank() || access.startsWith("wk1_")) return null
        lastLiveStreamToken = access
        return runCatching {
            gatewayFactory(url, access, cert).openLiveStream(onMessage, onConnected, onClosed)
        }.getOrNull()
    }

    override suspend fun refreshLiveAuth(): LiveAuthRefreshResult {
        if (!pairedProvider() || !profileReadsEnabled() || !hasTrustedDevice()) {
            return LiveAuthRefreshResult.PERMANENT_FAILURE
        }
        val rejected = lastLiveStreamToken
        return try {
            ensureProfileAuth(rejected)
            val fresh = tokenProvider()
            if (pairedProvider() && profileReadsEnabled() && fresh.isNotBlank() && !fresh.startsWith("wk1_")) {
                LiveAuthRefreshResult.REFRESHED
            } else {
                LiveAuthRefreshResult.PERMANENT_FAILURE
            }
        } catch (_: kotlinx.coroutines.TimeoutCancellationException) {
            // Budget timeout during deviceGrant() on slow roaming/5G must retry via backoff, not kill /live.
            LiveAuthRefreshResult.TRANSIENT_ERROR
        } catch (c: kotlinx.coroutines.CancellationException) {
            throw c
        } catch (http: HttpFailure) {
            if (http.code == 401 || http.code == 403) {
                LiveAuthRefreshResult.PERMANENT_FAILURE
            } else {
                LiveAuthRefreshResult.TRANSIENT_ERROR
            }
        } catch (_: DeviceKeyUnavailable) {
            LiveAuthRefreshResult.PERMANENT_FAILURE
        } catch (_: IllegalStateException) {
            LiveAuthRefreshResult.PERMANENT_FAILURE
        } catch (_: SecurityException) {
            LiveAuthRefreshResult.PERMANENT_FAILURE
        } catch (_: Exception) {
            // Network drops / timeouts during 4401 refresh must fall back to backoff, not kill /live (N6).
            LiveAuthRefreshResult.TRANSIENT_ERROR
        }
    }

    override suspend fun requests(ref: String, sessionId: String): JSONObject =
        profileHttp { api, budget -> api.profileRequests(ref, sessionId, budget) }

    override suspend fun sessionControls(ref: String, sessionId: String, forceRefresh: Boolean): JSONObject =
        profileHttp { api, budget -> api.profileSessionControls(ref, sessionId, budget, forceRefresh) }

    override suspend fun skills(ref: String, sessionId: String?): JSONObject =
        profileHttp { api, budget -> api.profileSkills(ref, sessionId, budget) }

    override suspend fun updateSessionControls(
        ref: String,
        sessionId: String,
        model: String?,
        provider: String?,
        reasoningEffort: String?,
        confirm: String?,
        visibilityAction: String?,
        visibilityProvider: String?,
        visibilityModel: String?,
    ): JSONObject = profileSubmitHttp { api ->
        api.profileUpdateSessionControls(
            ref,
            sessionId,
            model,
            provider,
            reasoningEffort,
            confirm,
            visibilityAction,
            visibilityProvider,
            visibilityModel,
        )
    }

    override suspend fun steerSession(
        ref: String,
        sessionId: String,
        text: String,
        executionGeneration: Long?,
    ): JSONObject = profileSubmitHttp { api ->
        api.profileSteerSession(ref, sessionId, text, executionGeneration)
    }

    override suspend fun compactSession(ref: String, sessionId: String): JSONObject =
        profileSubmitHttp { api -> api.profileCompactSession(ref, sessionId) }

    override suspend fun decide(
        ref: String,
        requestId: String,
        sessionId: String,
        executionGeneration: Long,
        choice: String,
    ): JSONObject = profileSubmitHttp { api -> api.profileDecide(ref, requestId, sessionId, executionGeneration, choice) }

    override suspend fun clarify(
        ref: String,
        requestId: String,
        sessionId: String,
        executionGeneration: Long,
        answer: String,
    ): JSONObject = profileSubmitHttp { api -> api.profileClarify(ref, requestId, sessionId, executionGeneration, answer) }

    override suspend fun mutateSession(
        ref: String,
        sessionId: String,
        operation: String,
        title: String?,
        pinned: Boolean?,
    ): JSONObject = profileSubmitHttp { api -> api.profileMutateSession(ref, sessionId, operation, title, pinned) }

    override suspend fun interrupt(ref: String, sessionId: String, executionGeneration: Long): JSONObject =
        profileSubmitHttp { api -> api.profileInterrupt(ref, sessionId, executionGeneration) }

    override suspend fun uploadImage(
        ref: String,
        sessionId: String,
        bytes: ByteArray,
        mime: String,
        filename: String,
    ): JSONObject = profileSubmitHttpCancellable { api, onCall ->
        api.profileUpload(ref, sessionId, bytes, mime, filename, onCall)
    }

    override suspend fun voiceProviders(): JSONObject =
        profileHttp { api, budget -> api.getVoiceProviders(budget) }

    override suspend fun setVoiceProviders(sttProvider: String?, ttsProvider: String?): JSONObject =
        profileSubmitHttp { api -> api.setVoiceProviders(sttProvider, ttsProvider) }

    override suspend fun voiceUpload(
        ref: String,
        sessionId: String,
        voiceId: String,
        wav: ByteArray,
        expectedProvider: String?,
    ): JSONObject = profileSubmitHttpCancellable { api, onCall ->
        api.profileVoiceUpload(ref, sessionId, voiceId, wav, expectedProvider, onCall)
    }

    override suspend fun voiceGet(ref: String, sessionId: String, voiceId: String): JSONObject =
        profileHttp { api, budget -> api.profileVoiceGet(ref, sessionId, voiceId, budget) }

    override suspend fun speechRequest(
        ref: String,
        sessionId: String,
        requestId: String,
        messageId: Any,
        expectedProvider: String?,
    ): JSONObject = profileSubmitHttpCancellable { api, onCall ->
        api.profileSpeechRequest(ref, sessionId, requestId, messageId, expectedProvider, onCall)
    }

    override suspend fun speechGet(ref: String, sessionId: String, requestId: String): JSONObject =
        profileHttp { api, budget -> api.profileSpeechGet(ref, sessionId, requestId, budget) }

    override suspend fun speechAudio(ref: String, sessionId: String, requestId: String): ByteArray =
        profileBinaryHttp { api, onCall -> api.profileSpeechAudio(ref, sessionId, requestId, onCall) }

    override suspend fun replyMedia(ref: String, mediaId: String): ByteArray =
        profileBinaryHttp { api, onCall -> api.profileReplyMedia(ref, mediaId, onCall) }

    override suspend fun sendTestPush(): JSONObject =
        profileSubmitHttp { api -> api.sendTestPush() }

    override suspend fun resolvePushRef(reference: String): JSONObject? = try {
        profileSubmitHttp { api -> api.profilePushTarget(reference) }
    } catch (e: HttpFailure) {
        if (e.code == 404 || e.code == 410) null else throw e
    }

    override suspend fun pushPreferences(): JSONObject =
        profileHttp { api, budget -> api.getPushPreferences(budget) }

    override suspend fun updatePushPreferences(
        enabled: Boolean,
        scope: String,
        allowedProfiles: List<String>?,
        allowedProjects: List<String>?,
    ): JSONObject = profileSubmitHttp { api ->
        api.updatePushPreferences(
            JSONObject()
                .put("enabled", enabled)
                .put("scope", scope)
                .put("allowed_profiles", allowedProfiles?.let { org.json.JSONArray(it) } ?: JSONObject.NULL)
                .put("allowed_projects", allowedProjects?.let { org.json.JSONArray(it) } ?: JSONObject.NULL),
        )
    }

    suspend fun fetchAppUpdateLatest(): JSONObject {
        ensureProfileAuth(null)
        val owner = profileReadAuthority()
        val url = endpointProvider()
        val cert = pinProvider()
        suspend fun runOnce(access: String): JSONObject {
            check(
                pairedProvider() &&
                    url.isNotBlank() &&
                    access.isNotBlank() &&
                    owner != null &&
                    owner == profileReadAuthority() &&
                    url == endpointProvider() &&
                    cert == pinProvider()
            ) { "Brak aktywnego połączenia z Bridge" }
            return withContext(Dispatchers.IO) {
                check(owner == profileReadAuthority() && url == endpointProvider() && cert == pinProvider()) {
                    "Zmiana instalacji Bridge podczas sprawdzania aktualizacji"
                }
                gatewayFactory(url, access, cert).appUpdateLatest()
            }
        }
        val attempted = tokenProvider()
        return try {
            runOnce(attempted)
        } catch (failure: HttpFailure) {
            if (failure.code == 401 && hasTrustedDevice()) {
                check(owner != null && owner == profileReadAuthority() && url == endpointProvider() && cert == pinProvider()) {
                    "Zmiana instalacji Bridge podczas ponowienia OTA"
                }
                ensureProfileAuth(attempted)
                runOnce(tokenProvider())
            } else throw failure
        }
    }

    suspend fun downloadAppUpdateApk(
        release: AppUpdateRelease,
        destFile: File,
        onProgress: (Long, Long) -> Unit,
    ) {
        ensureProfileAuth(null)
        val owner = profileReadAuthority()
        val url = endpointProvider()
        val cert = pinProvider()
        suspend fun runOnce(access: String) {
            check(
                pairedProvider() &&
                    url.isNotBlank() &&
                    access.isNotBlank() &&
                    owner != null &&
                    owner == profileReadAuthority() &&
                    url == endpointProvider() &&
                    cert == pinProvider()
            ) { "Brak aktywnego połączenia z Bridge" }
            kotlinx.coroutines.suspendCancellableCoroutine<Unit> { cont ->
                val activeCall = java.util.concurrent.atomic.AtomicReference<okhttp3.Call?>(null)
                cont.invokeOnCancellation { activeCall.get()?.cancel() }
                kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
                    try {
                        check(owner == profileReadAuthority() && url == endpointProvider() && cert == pinProvider()) {
                            "Zmiana instalacji Bridge podczas pobierania OTA"
                        }
                        gatewayFactory(url, access, cert).downloadAppUpdateApk(
                            expectedSha256 = release.apkSha256,
                            expectedSize = release.apkSize,
                            destFile = destFile,
                            onCallCreated = { call ->
                                activeCall.set(call)
                                if (!cont.isActive) call.cancel()
                            },
                            onProgress = onProgress,
                        )
                        if (cont.isActive) cont.resumeWith(Result.success(Unit))
                    } catch (t: Throwable) {
                        if (cont.isActive) cont.resumeWith(Result.failure(t))
                    }
                }
            }
        }
        val attempted = tokenProvider()
        try {
            runOnce(attempted)
        } catch (failure: HttpFailure) {
            if (failure.code == 401 && hasTrustedDevice()) {
                check(owner != null && owner == profileReadAuthority() && url == endpointProvider() && cert == pinProvider()) {
                    "Zmiana instalacji Bridge podczas ponowienia OTA"
                }
                ensureProfileAuth(attempted)
                runOnce(tokenProvider())
            } else throw failure
        }
    }

    private suspend fun profileBinaryHttp(block: (Gateway, (okhttp3.Call) -> Unit) -> ByteArray): ByteArray {
        val owner = checkNotNull(profileReadAuthority())
        ensureProfileAuth(null)
        check(owner == profileReadAuthority())
        val url = endpointProvider()
        val cert = pinProvider()
        suspend fun runOnce(access: String): ByteArray {
            check(access.isNotBlank() && profileReadsEnabled())
            fun current() = owner == profileReadAuthority() && profileReadsEnabled()
            val result = kotlinx.coroutines.suspendCancellableCoroutine<ByteArray> { cont ->
                val activeCall = java.util.concurrent.atomic.AtomicReference<okhttp3.Call?>(null)
                cont.invokeOnCancellation { activeCall.get()?.cancel() }
                kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
                    try {
                        check(current())
                        val res = block(gatewayFactory(url, access, cert)) { call ->
                            activeCall.set(call)
                            if (!cont.isActive) call.cancel()
                        }
                        if (cont.isActive) cont.resumeWith(Result.success(res))
                    } catch (t: Throwable) {
                        if (cont.isActive) cont.resumeWith(Result.failure(t))
                    }
                }
            }
            check(current())
            return result
        }
        val attempted = tokenProvider()
        return try {
            runOnce(attempted)
        } catch (failure: HttpFailure) {
            if (failure.code == 401 && hasTrustedDevice()) {
                ensureProfileAuth(attempted)
                runOnce(tokenProvider())
            } else throw failure
        }
    }

    private suspend fun profileSubmitHttpCancellable(
        block: (Gateway, (okhttp3.Call) -> Unit) -> JSONObject,
    ): JSONObject {
        val owner = checkNotNull(profileReadAuthority())
        ensureProfileAuth(null)
        check(owner == profileReadAuthority())
        val url = endpointProvider()
        val cert = pinProvider()
        suspend fun runOnce(access: String): JSONObject {
            check(access.isNotBlank() && profileReadsEnabled())
            fun current() = owner == profileReadAuthority() && profileReadsEnabled()
            val result = kotlinx.coroutines.suspendCancellableCoroutine<JSONObject> { cont ->
                val activeCall = java.util.concurrent.atomic.AtomicReference<okhttp3.Call?>(null)
                cont.invokeOnCancellation { activeCall.get()?.cancel() }
                kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
                    try {
                        check(current())
                        val res = block(gatewayFactory(url, access, cert)) { call ->
                            activeCall.set(call)
                            if (!cont.isActive) call.cancel()
                        }
                        if (cont.isActive) cont.resumeWith(Result.success(res))
                    } catch (t: Throwable) {
                        if (cont.isActive) cont.resumeWith(Result.failure(t))
                    }
                }
            }
            check(current())
            return result
        }
        val attempted = tokenProvider()
        return try {
            runOnce(attempted)
        } catch (failure: HttpFailure) {
            if (failure.code == 401 && hasTrustedDevice()) {
                ensureProfileAuth(attempted)
                runOnce(tokenProvider())
            } else throw failure
        }
    }

    private suspend fun profileSubmitHttp(block: (Gateway) -> JSONObject): JSONObject {
        val owner = checkNotNull(profileReadAuthority())
        ensureProfileAuth(null)
        check(owner == profileReadAuthority())
        val url = endpointProvider()
        val cert = pinProvider()
        suspend fun runOnce(access: String): JSONObject {
            check(access.isNotBlank() && profileReadsEnabled())
            fun current() = owner == profileReadAuthority() && profileReadsEnabled()
            val result = withContext(Dispatchers.IO) {
                check(current())
                block(gatewayFactory(url, access, cert))
            }
            check(current())
            return result
        }
        val attempted = tokenProvider()
        return try {
            runOnce(attempted)
        } catch (failure: HttpFailure) {
            if (failure.code == 401 && hasTrustedDevice()) {
                ensureProfileAuth(attempted)
                runOnce(tokenProvider())
            } else throw failure
        }
    }

    private suspend fun profileHttp(block: (Gateway, ViewReadBudget) -> JSONObject): JSONObject {
        val owner = checkNotNull(profileReadAuthority())
        ensureProfileAuth(null)
        check(owner == profileReadAuthority())
        val url = endpointProvider()
        val cert = pinProvider()
        suspend fun runOnce(access: String): JSONObject = coroutineScope {
            check(access.isNotBlank() && profileReadsEnabled())
            fun current() = owner == profileReadAuthority() && profileReadsEnabled()
            val budget = ViewReadBudget()
            val cancellation = launch(Dispatchers.Default, start = CoroutineStart.UNDISPATCHED) {
                try {
                    awaitCancellation()
                } finally {
                    budget.cancel()
                }
            }
            try {
                val result = withContext(Dispatchers.IO) {
                    check(current())
                    block(gatewayFactory(url, access, cert), budget)
                }
                check(current())
                result
            } finally {
                cancellation.cancel()
            }
        }
        val attempted = tokenProvider()
        return try {
            runOnce(attempted)
        } catch (failure: HttpFailure) {
            if (failure.code == 401 && hasTrustedDevice()) {
                ensureProfileAuth(attempted)
                runOnce(tokenProvider())
            } else throw failure
        }
    }
}
