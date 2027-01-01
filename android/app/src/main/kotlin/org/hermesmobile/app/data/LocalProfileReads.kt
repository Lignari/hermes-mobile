package org.hermesmobile.app.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.hermesmobile.app.ui.BackgroundSyncPolicy
import org.hermesmobile.app.ui.ProfileOperationError
import org.hermesmobile.app.ui.profileOperationError
import org.json.JSONObject

private const val PREFETCH_PARALLELISM = 2
// Stock serves 100 sessions per request and issues cursors below offset 1,000.
private const val MAX_INVENTORY_PAGES = 5

/** Main-dispatcher lane for local profile reads, Stage 3 offline queue (PRD §4.4), Stage 4 writes/approvals/images, and Stage 5 voice. */
internal class LocalProfileReads(
    private val scope: CoroutineScope,
    private val authority: () -> ProfileReadAuthority?,
    private val source: ProfileReadSource,
    private val pollIntervalMs: Long = 2_000L,
    private val outboxPersistence: ProfileOutboxPersistence? = null,
    private val clock: () -> Long = { System.currentTimeMillis() },
    private val enableLiveLoop: Boolean = false,
    private val cachePersistence: (() -> ProfileCachePersistence?)? = null,
    private val cacheAuthority: (() -> ProfileReadAuthority?)? = null,
    private val isNetworkOnline: () -> Boolean = { true },
    private val prefetchConfigProvider: () -> BackgroundPrefetchConfig = { BackgroundPrefetchConfig(enabled = false) },
    private val networkTransport: () -> PrefetchTransport = { PrefetchTransport.WIFI },
    private val privateProfilesProvider: () -> Set<String> = { emptySet() },
    private val onClearVideoCache: () -> Unit = {},
) {
    private data class ProofResult(val catalog: List<LocalProfile>, val writesEnabled: Boolean)

    // Only used across explicit Older retries for this exact open window. Never cached.
    private var olderRecovery: MobileViewWindow? = null
    private var moveOnOlderRetry = false
    private fun clearOlderRecovery() {
        olderRecovery = null
        moveOnOlderRetry = false
    }

    private val _state = mutableStateOf(ProfileReadState())
    var state: ProfileReadState
        get() = _state.value
        private set(value) {
            val previous = _state.value.chat
            if (previous?.opening != value.chat?.opening || previous?.window !== value.chat?.window) clearOlderRecovery()
            val prevKey = previous?.key
            val nextKey = value.chat?.key
            if (prevKey != nextKey) {
                org.hermesmobile.app.ui.components.ExportGrantGate.revokeIfChatNot(
                    nextKey?.let { "${it.profileRef}|${it.sessionId}" },
                )
            }
            _state.value = value
        }
    private var listJob: Job? = null
    private var chatJob: Job? = null
    private var sendJob: Job? = null
    private var pollJob: Job? = null
    private var liveJob: Job? = null
    private var liveSocketJob: Job? = null
    private var liveRefreshDebounceJob: Job? = null
    @Volatile
    private var liveWebSocket: okhttp3.WebSocket? = null
    private var liveSocketEpoch = 0L
    private var pcHealthJob: Job? = null
    private var sessionFilesJob: Job? = null
    private val projectsJobs = mutableMapOf<String, Job>()
    private val operationGroupJobs = mutableMapOf<String, Job>()
    private var voiceJob: Job? = null
    private var speechJob: Job? = null
    private var flushJob: Job? = null
    private var outboxRetryJob: Job? = null
    private var retryWakeJob: Job? = null
    private var draftSaveJob: Job? = null
    private var pushResolveJob: Job? = null
    private var prefetchJob: Job? = null
    private var prefetchEpoch = 0L
    private var connectionCheckJob: Job? = null
    private var testPushJob: Job? = null
    private var pushPrefsJob: Job? = null
    private var pendingPushWriteBase: ProfilePushPreferences? = null
    private var voiceProvidersJob: Job? = null
    private var attachJob: Job? = null
    private var skillsJob: Job? = null
    private var activeSendSubmissionId: String? = null
    private var activeVoiceTurnSubmissionId: String? = null
    private var unknownDraftForSubmission: Pair<String, String>? = null
    private val inFlightApprovalIds = mutableSetOf<Pair<Long, String>>()
    private val inFlightClarifyIds = mutableSetOf<Pair<Long, String>>()
    private val activeBgFlushKeys = mutableSetOf<Pair<String, String>>()
    private data class PendingPushTarget(
        val requestRef: String?,
        val profileRef: String?,
        val sessionId: String?,
        val chatTitle: String?,
        val authorityBinding: String,
    )

    private var pendingPushTarget: PendingPushTarget? = null
    private var listEpoch = 0L
    private var chatEpoch = 0L
    private var chatOpeningSeq = 0L
    private var outboxLoaded = false
    private val outboxMutex = Mutex()
    private val visibilityMutex = Mutex()
    private val visibilityJobs = mutableListOf<Job>()
    private var controlsSaveJob: Job? = null
    private var visibilityGen = 0L
    private var pendingVisibilityOps = 0
    private var controlsEpoch = 0L
    private var visibilityBaseVisible: List<String>? = null
    private var visibilityBaseCustomized: Boolean? = null

    private fun cancelVisibilityOps() {
        visibilityGen++
        val toCancel = visibilityJobs.toList()
        visibilityJobs.clear()
        val saveJob = controlsSaveJob
        controlsSaveJob = null
        pendingVisibilityOps = 0
        visibilityBaseVisible = null
        visibilityBaseCustomized = null
        controlsEpoch++
        saveJob?.cancel()
        toCancel.forEach { it.cancel() }
    }
    private val cacheHelper = ProfileViewCacheHelper(scope, clock, cachePersistence, privateProfilesProvider)
    var onAssistantTurnCompleted: ((Any) -> Unit)? = null
    var onAssistantTurnFailed: ((String) -> Unit)? = null

    private fun terminalOutcomeError(outcome: String): String? = when (outcome) {
        "completed" -> null
        "interrupted" -> localizedNotice(
            "Zadanie zostało przerwane.", "Task interrupted.", "Aufgabe unterbrochen.", "Tarea interrumpida.", "Tâche interrompue.",
        )
        "cancelled" -> localizedNotice(
            "Zadanie zostało anulowane.", "Task cancelled.", "Aufgabe abgebrochen.", "Tarea cancelada.", "Tâche annulée.",
        )
        "rejected" -> localizedNotice(
            "PC odrzucił wiadomość.", "The PC rejected the message.", "Der PC hat die Nachricht abgelehnt.",
            "El PC ha rechazado el mensaje.", "Le PC a refusé le message.",
        )
        "failed" -> localizedNotice(
            "Wysyłka nie powiodła się.", "Sending failed.", "Senden fehlgeschlagen.", "Error al enviar.", "Échec de l’envoi.",
        )
        else -> localizedNotice(
            "Nieznany wynik zadania.", "Unknown task outcome.", "Unbekanntes Ergebnis der Aufgabe.",
            "Resultado de la tarea desconocido.", "Résultat de la tâche inconnu.",
        )
    }

    private fun unknownReceipt() = localizedNotice(
        "Status nadal nieznany — spróbuj ponownie za chwilę.", "Status still unknown. Try again shortly.",
        "Status noch unbekannt. Versuche es gleich erneut.", "Estado aún desconocido. Vuelve a intentarlo en breve.",
        "État encore inconnu. Réessayez dans un instant.",
    )

    private fun unconfirmedReceipt() = localizedNotice(
        "Brak potwierdzenia wysyłki. Sprawdź status zamiast wysyłać ponownie.",
        "Delivery unconfirmed. Check the status before sending again.",
        "Zustellung nicht bestätigt. Prüfe den Status vor dem erneuten Senden.",
        "Envío sin confirmar. Comprueba el estado antes de volver a enviar.",
        "Envoi non confirmé. Vérifiez l’état avant de renvoyer le message.",
    )

    private fun failActiveVoiceTurnIfMatching(submissionId: String, errorMessage: String) {
        if (activeVoiceTurnSubmissionId == submissionId) {
            activeVoiceTurnSubmissionId = null
            onAssistantTurnFailed?.invoke(errorMessage)
        }
    }

    private fun notifyAssistantTurnSettled(submissionId: String, err: String?, receipt: JSONObject) {
        if (activeVoiceTurnSubmissionId != submissionId) return
        activeVoiceTurnSubmissionId = null
        if (err != null) {
            onAssistantTurnFailed?.invoke(err)
            return
        }
        // A newer turn can reach history before we observe our receipt. Never guess from the tail.
        val witness = receipt.optJSONObject("persisted_turn")?.opt("final_assistant_row_id")
        val id = if (MobileViewPages.integer(witness) && (witness as Number).toLong() > 0L) {
            ViewMessageId("integer", witness.toString())
        } else null
        val row = if (id == null) null else state.chat?.window?.rows?.singleOrNull {
            it.optString("role") == "assistant" && ViewMessageId.of(it) == id && isVisibleHumanOrAssistantRow(it)
        }
        if (row != null) {
            onAssistantTurnCompleted?.invoke(row.get("row_id"))
        } else {
            onAssistantTurnFailed?.invoke(localizedNotice(
                pl = "Nie udało się potwierdzić odpowiedzi tej tury. Wybierz wiadomość do odczytania w rozmowie.",
                en = "Could not verify the reply to this turn. Select a message in the chat to read aloud.",
                de = "Die Antwort konnte nicht zugeordnet werden. Wähle im Chat eine Nachricht zum Vorlesen aus.",
                es = "No se pudo confirmar la respuesta a este turno. Elige un mensaje del chat para leerlo en voz alta.",
                fr = "La réponse à ce tour n’a pas pu être confirmée. Sélectionnez un message à lire dans la conversation.",
            ))
        }
    }

    private fun saveCacheAsync(binding: String) =
        cacheHelper.saveSnapshotAsync(binding, state.catalog, state.inventory)

    private fun rememberConversationInCache(
        key: ProfileConversationKey,
        title: String,
        owner: MobileViewOwner,
        window: MobileViewWindow,
    ) = cacheHelper.rememberConversation(key, title, owner, window, state.catalog, state.inventory)

    suspend fun peekCachedReplyMedia(ref: String, mediaId: String): ByteArray? {
        val binding = (cacheAuthority ?: authority)()?.binding.orEmpty()
        if (binding.isBlank()) return null
        return cacheHelper.peekCachedReplyMedia(binding, ref, mediaId)
    }

    suspend fun loadReplyMedia(ref: String, mediaId: String): ByteArray? {
        val binding = (cacheAuthority ?: authority)()?.binding.orEmpty()
        return cacheHelper.loadReplyMedia(binding, ref, mediaId) { source.replyMedia(ref, mediaId) }
    }

    suspend fun loadReplyMediaDetailed(ref: String, mediaId: String): Result<ByteArray> {
        val binding = (cacheAuthority ?: authority)()?.binding.orEmpty()
        var lastError: Throwable? = null
        val bytes = cacheHelper.loadReplyMedia(binding, ref, mediaId) {
            try {
                source.replyMedia(ref, mediaId)
            } catch (c: CancellationException) {
                throw c
            } catch (t: Throwable) {
                lastError = t
                throw t
            }
        }
        return if (bytes != null) {
            Result.success(bytes)
        } else {
            Result.failure(lastError ?: java.io.IOException("Reply media unavailable"))
        }
    }

    fun formatReplyMediaError(failure: Throwable?): String {
        val http = failure as? HttpFailure
        val code = http?.detail?.optString("code")?.trim().orEmpty()
        return when {
            code == "MEDIA_NOT_FOUND" || http?.code == 404 -> localizedNotice(
                pl = "Plik nie istnieje już na komputerze PC.",
                en = "This file no longer exists on the PC.",
                de = "Diese Datei existiert nicht mehr auf dem PC.",
                es = "Este archivo ya no existe en el PC.",
                fr = "Ce fichier n'existe plus sur le PC.",
            )
            code == "MEDIA_EXPIRED" || http?.code == 410 -> localizedNotice(
                pl = "Plik wygasł w oknie pobierania (ponad 30 dni).",
                en = "This file expired outside the 30-day download window.",
                de = "Diese Datei liegt außerhalb des 30-Tage-Downloadfensters.",
                es = "Este archivo ha caducado fuera de la ventana de 30 días.",
                fr = "Ce fichier a expiré hors de la fenêtre de 30 jours.",
            )
            code == "MEDIA_MODIFIED" || http?.code == 409 -> localizedNotice(
                pl = "Plik został zmieniony na PC od momentu wygenerowania odpowiedzi — odśwież rozmowę.",
                en = "The file changed on the PC after the reply — refresh the conversation.",
                de = "Die Datei wurde auf dem PC nach der Antwort geändert — aktualisiere den Chat.",
                es = "El archivo cambió en el PC tras la respuesta — actualiza la conversación.",
                fr = "Le fichier a été modifié sur le PC après la réponse — actualisez la conversation.",
            )
            code == "MEDIA_TOO_LARGE" || http?.code == 413 -> localizedNotice(
                pl = "Plik jest za duży do pobrania na telefon.",
                en = "This file is too large to download on the phone.",
                de = "Diese Datei ist zu groß für den Download auf das Telefon.",
                es = "Este archivo es demasiado grande para descargarlo en el teléfono.",
                fr = "Ce fichier est trop volumineux pour être téléchargé sur le téléphone.",
            )
            code == "MEDIA_BLOCKED" || http?.code == 403 -> localizedNotice(
                pl = "Pobieranie tego pliku jest zablokowane ze względów bezpieczeństwa.",
                en = "Downloading this file is blocked for security reasons.",
                de = "Der Download dieser Datei ist aus Sicherheitsgründen blockiert.",
                es = "La descarga de este archivo está bloqueada por motivos de seguridad.",
                fr = "Le téléchargement de ce fichier est bloqué pour des raisons de sécurité.",
            )
            failure != null -> NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline())
            else -> localizedNotice(
                pl = "Nie udało się pobrać pliku z komputera PC.",
                en = "Could not download the file from the PC.",
                de = "Datei konnte nicht vom PC heruntergeladen werden.",
                es = "No se pudo descargar el archivo desde el PC.",
                fr = "Impossible de télécharger le fichier depuis le PC.",
            )
        }
    }

    fun loadSessionFiles(key: ProfileConversationKey? = state.chat?.key) {
        val targetKey = key ?: return
        val chat = state.chat ?: return
        if (!state.enabled || authority() != targetKey.pc || chat.key != targetKey) return
        val opening = chat.opening
        sessionFilesJob?.cancel()
        state = state.copy(chat = chat.copy(sessionFilesLoading = true))
        sessionFilesJob = scope.launch {
            try {
                val res = source.sessionFiles(targetKey.profileRef, targetKey.sessionId)
                if (!state.enabled || authority() != targetKey.pc || state.chat?.key != targetKey || state.chat?.opening != opening) return@launch
                val arr = res.optJSONArray("files")
                val parsed = if (arr != null) {
                    (0 until arr.length()).mapNotNull { idx ->
                        val o = arr.optJSONObject(idx) ?: return@mapNotNull null
                        val mid = o.optString("media_id").trim()
                        if (mid.isBlank()) return@mapNotNull null
                        val mime = o.optString("mime").ifBlank { "application/octet-stream" }
                        val filename = o.optString("filename").ifBlank { mid }
                        val size = o.optLong("size", 0L).coerceAtLeast(0L)
                        val kind = o.optString("kind").ifBlank { if (mime.startsWith("image/")) "image" else "file" }
                        org.hermesmobile.app.ui.ReplyImageRef(
                            mediaId = mid,
                            filename = filename,
                            mime = mime,
                            size = size,
                            kind = kind,
                        )
                    }
                } else emptyList()
                state = state.copy(chat = state.chat?.copy(
                    sessionFiles = parsed,
                    sessionFilesLoading = false,
                ))
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                if (state.enabled && authority() == targetKey.pc && state.chat?.key == targetKey && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(sessionFilesLoading = false))
                }
            }
        }
    }

    fun loadProjects(profileRef: String) {
        val pc = authority() ?: return
        if (!state.enabled || !validLocalProfileRef(profileRef)) return
        projectsJobs[profileRef]?.cancel()
        projectsJobs[profileRef] = scope.launch {
            try {
                val res = source.projects(profileRef)
                if (!state.enabled || authority() != pc) return@launch
                val arr = res.optJSONArray("projects")
                val parsed = if (arr != null) {
                    (0 until arr.length()).mapNotNull { idx ->
                        val item = arr.optJSONObject(idx) ?: return@mapNotNull null
                        val id = item.optString("project_id").ifBlank { item.optString("id") }.trim()
                        val name = item.optString("label").ifBlank { item.optString("name") }.trim()
                        if (id.isBlank() || name.isBlank()) return@mapNotNull null
                        ProfileProjectOption(
                            projectId = id,
                            label = name,
                            sessionCount = item.optInt("session_count", 0).coerceAtLeast(0),
                        )
                    }
                } else emptyList()
                state = state.copy(projectsByProfile = state.projectsByProfile + (profileRef to parsed))
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                // Best-effort project lookup; fallback to default session creation.
            }
        }
    }

    fun refreshPcHealth() {
        val pc = authority() ?: return
        if (!state.enabled) return
        pcHealthJob?.cancel()
        val prev = state.pcHealth ?: PcHealthStatus(connected = false)
        state = state.copy(pcHealth = prev.copy(loading = true, error = null))
        pcHealthJob = scope.launch {
            val started = System.nanoTime()
            try {
                val raw = source.pcHealth()
                if (!state.enabled || authority() != pc) return@launch
                val latency = ((System.nanoTime() - started) / 1_000_000L).coerceAtLeast(1L)
                val status = PcHealthStatus(
                    connected = if (raw.has("connected")) {
                        raw.optBoolean("connected", false)
                    } else {
                        raw.optBoolean("hermes_desktop_reachable", false)
                    },
                    backendMode = raw.optString("backend_mode", "stock").ifBlank { "stock" },
                    bridgeUptimeSeconds = raw.optLong("uptime_seconds", raw.optLong("bridge_uptime_seconds", 0L)).coerceAtLeast(0L),
                    voiceLocalAvailable = raw.optBoolean("voice_local_available", false),
                    tlsCertExpiresAt = raw.optString("tls_cert_expires_at").takeIf { it.isNotBlank() && it != "null" },
                    tlsCertDaysRemaining = if (raw.has("tls_cert_days_remaining") && !raw.isNull("tls_cert_days_remaining")) {
                        raw.optInt("tls_cert_days_remaining")
                    } else null,
                    tlsCertWarning = raw.optBoolean("tls_cert_warning", false),
                    tlsCertRestartRequired = raw.optBoolean("tls_cert_restart_required", false),
                    latencyMs = latency,
                    checkedAtMs = clock(),
                    loading = false,
                    error = null,
                )
                state = state.copy(pcHealth = status)
            } catch (c: CancellationException) {
                throw c
            } catch (failure: Exception) {
                if (!state.enabled || authority() != pc) return@launch
                state = state.copy(pcHealth = prev.copy(
                    connected = false,
                    loading = false,
                    error = NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline()),
                ))
            }
        }
    }

    fun clearCreateError() {
        if (state.createError != null) state = state.copy(createError = null)
    }

    fun clearChatSendError() {
        val chat = state.chat ?: return
        if (chat.sendError != null) state = state.copy(chat = chat.copy(sendError = null))
    }

    fun reportChatError(message: String) {
        val chat = state.chat ?: return
        state = state.copy(chat = chat.copy(sendError = message))
    }

    fun clearPushError() {
        if (state.pushPreferences.error != null) {
            state = state.copy(pushPreferences = state.pushPreferences.copy(error = null))
        }
    }

    fun clearVoiceError() {
        if (state.voiceProviders.error != null) {
            state = state.copy(voiceProviders = state.voiceProviders.copy(error = null))
        }
    }

    /** Live reachability probe for Settings: measures the real catalogue round-trip to the PC Bridge. */
    fun checkConnection() {
        val pc = authority() ?: return
        if (!state.enabled || state.checkingConnection) return
        state = state.copy(checkingConnection = true, connectionCheckError = null)
        connectionCheckJob?.cancel()
        connectionCheckJob = scope.launch {
            val myJob = coroutineContext[Job]
            val started = System.nanoTime()
            fun elapsedMs() = ((System.nanoTime() - started) / 1_000_000L).coerceAtLeast(1L)
            val stamp = { java.time.LocalTime.now().format(java.time.format.DateTimeFormatter.ofPattern("HH:mm:ss")) }
            try {
                source.catalog()
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(
                    checkingConnection = false, connectionCheckOk = true,
                    connectionCheckLatencyMs = elapsedMs(), connectionCheckError = null, connectionCheckTime = stamp(),
                )
                refresh(reopen = true)
            } catch (c: CancellationException) {
                throw c
            } catch (failure: Exception) {
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(
                    checkingConnection = false, connectionCheckOk = false,
                    connectionCheckLatencyMs = elapsedMs(),
                    connectionCheckError = NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline()),
                    connectionCheckTime = stamp(),
                )
            } finally {
                if (connectionCheckJob === myJob && state.checkingConnection) {
                    state = state.copy(checkingConnection = false)
                }
            }
        }
    }

    fun sendTestPush() {
        val pc = authority() ?: return
        if (!state.enabled || state.pushTesting) return
        state = state.copy(pushTesting = true, pushTestStatus = ErrorText.PUSH_TEST_SENDING.text())
        testPushJob?.cancel()
        testPushJob = scope.launch {
            val myJob = coroutineContext[Job]
            try {
                val res = source.sendTestPush()
                if (authority() != pc || !state.enabled) return@launch
                val ok = res.optBoolean("sent", false)
                state = state.copy(
                    pushTesting = false,
                    pushTestStatus = if (ok) ErrorText.PUSH_TEST_SENT.text() else ErrorText.PUSH_TEST_UNCONFIRMED.text(),
                )
            } catch (c: CancellationException) {
                throw c
            } catch (e: HttpFailure) {
                if (authority() != pc || !state.enabled) return@launch
                val code = e.detail?.optString("code")
                val msg = when (code) {
                    "PUSH_NOT_CONFIGURED" -> ErrorText.PUSH_TEST_NOT_CONFIGURED.text()
                    "PUSH_SEND_FAILED", "FCM_SEND_FAILED" -> ErrorText.PUSH_TEST_SEND_FAILED.text()
                    else -> ErrorText.PUSH_TEST_HTTP_ERR.text(args = arrayOf(e.code))
                }
                state = state.copy(pushTesting = false, pushTestStatus = msg)
            } catch (_: Exception) {
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(pushTesting = false, pushTestStatus = ErrorText.PUSH_TEST_CONN_ERR.text())
            } finally {
                if (testPushJob === myJob && state.pushTesting) {
                    state = state.copy(
                        pushTesting = false,
                        pushTestStatus = state.pushTestStatus.takeUnless { it == ErrorText.PUSH_TEST_SENDING.text() },
                    )
                }
            }
        }
    }

    private fun ensureOutboxLoaded(): List<ProfileQueuedItem> {
        if (!outboxLoaded) {
            outboxLoaded = true
            val loaded = runCatching { outboxPersistence?.load().orEmpty() }.getOrDefault(emptyList())
            if (loaded.isNotEmpty()) {
                state = state.copy(queued = loaded)
            }
        }
        return state.queued
    }

    private suspend fun mutateOutboxPersisted(
        transform: (List<ProfileQueuedItem>) -> List<ProfileQueuedItem>,
    ): Boolean = outboxMutex.withLock {
        val current = ensureOutboxLoaded()
        val updated = transform(current)
        if (updated === current) return@withLock true
        val persistence = outboxPersistence
        if (persistence == null) {
            state = state.copy(queued = updated)
            return@withLock true
        }
        val ok = persistence.saveAwait(updated)
        if (ok && outboxLoaded) {
            val sealed = privateProfilesProvider()
            state = state.copy(queued = updated.filterNot { it.profileRef in sealed })
        }
        ok
    }

    private suspend fun mutateQueuedHead(
        pc: ProfileReadAuthority,
        expected: ProfileQueuedItem,
        opening: Long? = null,
        transform: (List<ProfileQueuedItem>) -> List<ProfileQueuedItem>,
    ) = mutateOutboxPersisted { current ->
        val head = current.firstOrNull { it.profileRef == expected.profileRef && it.sessionId == expected.sessionId }
        val chat = state.chat
        val sameOpening = opening == null || (chat != null && chat.opening == opening &&
            chat.key.profileRef == expected.profileRef && chat.key.sessionId == expected.sessionId)
        if (!sameOpening || !state.enabled || authority() != pc || expected.profileRef in privateProfilesProvider() ||
            head != expected || expected.status != "queued") current
        else transform(current)
    }

    // A receipt is final even when the local write fails. Retry only the disk snapshot, never the POST.
    private suspend fun settleOutboxReceipt(
        submissionId: String,
        outcome: String? = null,
        hasEditableCopy: (ProfileQueuedItem) -> Boolean = { false },
    ) = withContext(kotlinx.coroutines.NonCancellable) {
        outboxMutex.withLock {
            val previous = ensureOutboxLoaded()
            val item = previous.firstOrNull { it.submissionId == submissionId } ?: return@withLock
            val remaining = if (outcome == "rejected" && !hasEditableCopy(item)) {
                val code = OutboxErrorCodes.TERMINAL_OUTCOME
                previous.map {
                    if (it == item) it.copy(status = "failed", errorCode = code, errorParam = outcome,
                        error = OutboxErrorCodes.format(code, outcome), retryNotBeforeMs = null)
                    else it
                }
            } else previous.filterNot { it.submissionId == submissionId }
            state = state.copy(queued = remaining)
            val store = outboxPersistence ?: return@withLock
            if (!runCatching { store.saveAwait(remaining) }.getOrDefault(false)) {
                runCatching { store.saveAwait(state.queued) }
            }
        }
    }

    private fun retryDeadline(failure: HttpFailure): Long? {
        if (!failure.isQueueRefusal()) return null
        val seconds = (failure.retryAfterSeconds ?: 3L).coerceIn(1L, 86_400L)
        return clock() + seconds * 1_000L
    }

    fun enable() {
        if (!state.enabled) {
            val loaded = if (outboxPersistence != null && !outboxLoaded) {
                outboxLoaded = true
                runCatching { outboxPersistence?.load().orEmpty() }.getOrDefault(emptyList())
            } else state.queued
            val pc = (cacheAuthority ?: authority)()
            val hydrated = if (pc != null) cacheHelper.hydrateFromDisk(pc) else null
            if (hydrated != null) {
                state = ProfileReadState(
                    enabled = true,
                    catalog = hydrated.first,
                    inventory = hydrated.second,
                    queued = loaded,
                )
            } else {
                state = ProfileReadState(enabled = true, queued = loaded)
            }
            if (authority() != null && !state.voiceProviders.loaded) {
                refreshVoiceProviders()
            }
        } else {
            val pc = (cacheAuthority ?: authority)()
            if (pc != null && cacheHelper.retryDraftHydration(pc)) {
                val chat = state.chat
                if (chat != null && chat.key.pc.binding == pc.binding && chat.draft.isEmpty()) {
                    state = state.copy(chat = chat.copy(draft = cacheHelper.getDraft(chat.key.profileRef, chat.key.sessionId)))
                }
            }
        }
        if (pendingPushTarget != null) {
            authority()?.let { resolvePendingPushTarget(it) }
        }
    }

    fun reset() {
        cancelReads()
        pendingPushTarget = null
        activeSendSubmissionId = null
        activeVoiceTurnSubmissionId = null
        cacheHelper.clearAll(clearDisk = false)
        state = ProfileReadState()
        outboxLoaded = false
        onClearVideoCache()
    }

    /** Full wipe (logout / full app close): cancels all jobs and wipes all chat/inventory/media state from RAM. */
    fun lockAndClearRam() {
        cancelReads()
        activeSendSubmissionId = null
        activeVoiceTurnSubmissionId = null
        cacheHelper.clearAll(clearDisk = false)
        state = ProfileReadState()
        outboxLoaded = false
        onClearVideoCache()
    }

    /**
     * Hardware Vault screen/background lock: stops network jobs and immediately wipes Sealed profiles
     * from RAM, while preserving normal profiles (open chat, inventory, drafts, RAM media) until full app close.
     */
    private fun clearOperationGroupLoading(
        groups: Map<String, OperationGroupState>,
    ): Map<String, OperationGroupState> =
        if (groups.values.none { it.loading }) groups
        else groups.mapValues { (_, state) -> if (state.loading) state.copy(loading = false) else state }

    fun lockSessionPreserveNormal(sealedProfiles: Set<String> = privateProfilesProvider()) {
        cancelReads()
        activeSendSubmissionId = null
        activeVoiceTurnSubmissionId = null
        for (ref in sealedProfiles) {
            cacheHelper.clearProfileRam(ref)
        }
        if (!state.enabled) {
            state = ProfileReadState()
            outboxLoaded = false
        } else {
            val sealedChatOpen = state.chat?.key?.profileRef?.let { it in sealedProfiles } == true
            val nextChat = if (sealedChatOpen) null else state.chat?.copy(
                loading = false,
                sending = false,
                liveReady = false,
                skillsLoading = false,
                uploadingAttachment = false,
                steering = false,
                operationGroups = clearOperationGroupLoading(state.chat?.operationGroups.orEmpty()),
            )
            val nextInventory = if (sealedProfiles.isEmpty()) state.inventory else state.inventory.filterKeys { it !in sealedProfiles }
            val nextFailed = if (sealedProfiles.isEmpty()) state.failedProfiles else state.failedProfiles - sealedProfiles
            val nextQueued = if (sealedProfiles.isEmpty()) state.queued else state.queued.filterNot { it.profileRef in sealedProfiles }
            state = state.copy(
                loading = false,
                creating = false,
                pendingCreate = state.pendingCreate?.takeUnless { it.profileRef in sealedProfiles },
                checkingConnection = false,
                pushTesting = false,
                pushTestStatus = state.pushTestStatus.takeUnless { state.pushTesting },
                pushPreferences = state.pushPreferences.copy(loading = false),
                voiceProviders = state.voiceProviders.copy(loading = false),
                inventory = nextInventory,
                failedProfiles = nextFailed,
                queued = nextQueued,
                chat = nextChat,
            )
        }
        if (sealedProfiles.isNotEmpty()) {
            org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
            org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
            onClearVideoCache()
        }
    }

    /** Immediately purges a newly marked Sealed profile from RAM, disk cache, inventory, open chat, and offline outbox. */
    fun purgePrivateProfile(profileRef: String) {
        val binding = (cacheAuthority ?: authority)()?.binding.orEmpty()
        cacheHelper.purgeProfile(binding, profileRef)
        org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
        org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
        onClearVideoCache()
        val remainingQueued = state.queued.filterNot { it.profileRef == profileRef }
        if (remainingQueued.size != state.queued.size || outboxMutex.isLocked) {
            // Remove immediately from RAM, then recompute after any in-flight persistence finishes.
            state = state.copy(queued = remainingQueued)
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                outboxMutex.withLock {
                    if (!outboxLoaded || (cacheAuthority ?: authority)()?.binding != binding) return@withLock
                    val remaining = state.queued.filterNot { it.profileRef == profileRef }
                    state = state.copy(queued = remaining)
                    outboxPersistence?.saveAwait(remaining)
                }
            }
        }
        if (state.pendingCreate?.profileRef == profileRef) {
            state = state.copy(pendingCreate = null, creating = false, createError = null)
        }
        val closingOpen = state.chat?.key?.profileRef == profileRef
        if (closingOpen) {
            closeChat()
        }
        if (profileRef in state.inventory || profileRef in state.failedProfiles) {
            state = state.copy(
                inventory = state.inventory - profileRef,
                failedProfiles = state.failedProfiles - profileRef,
            )
        }
    }

    private fun clearSealedIfLeaving(prevRef: String?) {
        if (prevRef != null && prevRef in privateProfilesProvider()) {
            cacheHelper.clearProfileRam(prevRef)
            org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
            org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
            onClearVideoCache()
        }
    }

    fun hasDraft(key: ProfileConversationKey): Boolean =
        cacheHelper.getDraft(key.profileRef, key.sessionId).isNotBlank()

    fun openPushTarget(
        requestRef: String?,
        profileRef: String? = null,
        sessionId: String? = null,
        chatTitle: String? = null,
    ) {
        val validRef = requestRef?.takeIf { MobileSafety.validRequestRef(it) }
        val validProfile = profileRef?.takeIf { validLocalProfileRef(it) }
        val validSession = sessionId?.takeIf { it.isNotBlank() }
        if (validRef == null && (validProfile == null || validSession == null)) return
        val binding = (authority() ?: cacheAuthority?.invoke())?.binding.orEmpty()
        pushResolveJob?.cancel()
        pendingPushTarget = PendingPushTarget(validRef, validProfile, validSession, chatTitle?.takeIf { it.isNotBlank() }, binding)
        val pc = authority() ?: return
        if (!state.enabled || state.returnToLegacy) return
        resolvePendingPushTarget(pc)
    }

    private fun resolvePendingPushTarget(pc: ProfileReadAuthority) {
        val pending = pendingPushTarget ?: return
        if (!state.enabled || authority() != pc) return
        if (pending.authorityBinding.isNotBlank() && pending.authorityBinding != pc.binding) {
            pendingPushTarget = null
            return
        }
        if (pending.profileRef != null && pending.sessionId != null) {
            pendingPushTarget = null
            val key = ProfileConversationKey(pc, pending.profileRef, pending.sessionId)
            if (open(key) || openProfileTarget(pending.profileRef, pending.sessionId, pending.chatTitle.orEmpty())) {
                state = state.copy(openChatEvent = state.openChatEvent + 1)
            }
            return
        }
        val ref = pending.requestRef ?: return
        pushResolveJob?.cancel()
        pushResolveJob = scope.launch {
            try {
                val target = source.resolvePushRef(ref)
                if (authority() != pc || !state.enabled || pendingPushTarget !== pending) return@launch
                pendingPushTarget = null
                if (target == null) return@launch
                val profileRef = target.optString("profile_ref")
                val sessionId = target.optString("session_id")
                val title = target.optString("chat_title").takeIf { it.isNotBlank() } ?: pending.chatTitle.orEmpty()
                if (!validLocalProfileRef(profileRef) || sessionId.isBlank()) return@launch
                val key = ProfileConversationKey(pc, profileRef, sessionId)
                if (open(key) || openProfileTarget(profileRef, sessionId, title)) {
                    state = state.copy(openChatEvent = state.openChatEvent + 1)
                }
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                // Keep pendingPushTarget for next successful refresh if transport was briefly unavailable.
            }
        }
    }

    private fun flushDraftSaveNow() {
        draftSaveJob?.cancel()
        draftSaveJob = null
        val binding = (cacheAuthority ?: authority)()?.binding ?: return
        if (binding.isNotBlank()) saveCacheAsync(binding)
    }

    fun suspendReads() {
        flushDraftSaveNow()
        cancelReads()
        // Keep cached catalog, inventory, and active chat window visible across screen lock;
        // mark liveReady = false and clear in-flight loading flags so re-entry stays responsive.
        state = if (state.enabled) state.copy(
            loading = false,
            creating = false,
            checkingConnection = false,
            pushTesting = false,
            pushTestStatus = state.pushTestStatus.takeUnless { state.pushTesting },
            pushPreferences = state.pushPreferences.copy(loading = false),
            voiceProviders = state.voiceProviders.copy(loading = false),
            chat = state.chat?.copy(
                loading = false,
                sending = false,
                liveReady = false,
                skillsLoading = false,
                uploadingAttachment = false,
                steering = false,
                operationGroups = clearOperationGroupLoading(state.chat?.operationGroups.orEmpty()),
            ),
        ) else ProfileReadState()
    }

    fun flushDraftsNow() {
        if (!state.enabled) return
        val chat = state.chat
        if (chat != null && chat.key.profileRef !in privateProfilesProvider()) {
            cacheHelper.putDraft(chat.key.profileRef, chat.key.sessionId, chat.draft)
        }
        val binding = (cacheAuthority ?: authority)()?.binding
        if (!binding.isNullOrBlank()) {
            cacheHelper.flushDraftsSync(binding)
        }
    }

    fun flushDirtyDraftsBeforeLock() {
        if (!state.enabled) return
        draftSaveJob?.cancel()
        draftSaveJob = null
        val binding = (cacheAuthority ?: authority)()?.binding
        if (!binding.isNullOrBlank()) {
            cacheHelper.flushDirtyDraftsBeforeLock(binding)
        }
    }

    private fun cancelReads(preserveActiveMediaAndLive: Boolean = false) {
        clearOlderRecovery()
        listEpoch++; chatEpoch++
        listJob?.cancel(); chatJob?.cancel()
        operationGroupJobs.values.forEach { it.cancel() }
        operationGroupJobs.clear()
        if (!preserveActiveMediaAndLive) {
            sendJob?.cancel(); pollJob?.cancel()
            activeSendSubmissionId = null
            inFlightApprovalIds.clear()
            inFlightClarifyIds.clear()
            activeBgFlushKeys.clear()
            liveJob?.cancel()
            closeLiveSocket()
        }
        pcHealthJob?.cancel(); pcHealthJob = null
        sessionFilesJob?.cancel(); sessionFilesJob = null
        projectsJobs.values.forEach { it.cancel() }
        projectsJobs.clear()
        if (!preserveActiveMediaAndLive) {
            voiceJob?.cancel(); speechJob?.cancel()
            val liveChat = state.chat
            if (liveChat != null && (liveChat.voiceDraft?.status == "processing" || liveChat.speech?.status == "processing")) {
                state = state.copy(chat = liveChat.copy(
                    voiceDraft = liveChat.voiceDraft?.let { draft ->
                        when {
                            draft.status != "processing" -> draft
                            !draft.lookupAvailable || liveChat.key.profileRef in privateProfilesProvider() -> null
                            else -> draft.copy(status = "timeout", error = voiceLookupNotice())
                        }
                    },
                    speech = liveChat.speech?.takeUnless { it.status == "processing" },
                ))
            }
            flushJob?.cancel()
            outboxRetryJob?.cancel()
            retryWakeJob?.cancel()
            draftSaveJob?.cancel()
            pushResolveJob?.cancel()
            attachJob?.cancel(); attachJob = null
        }
        prefetchJob?.cancel()
        connectionCheckJob?.cancel()
        testPushJob?.cancel()
        pushPrefsJob?.cancel()
        pendingPushWriteBase?.let { state = state.copy(pushPreferences = it.copy(loaded = false, loading = false)) }
        pendingPushWriteBase = null
        voiceProvidersJob?.cancel()
        skillsJob?.cancel(); skillsJob = null
        connectionCheckJob = null
        testPushJob = null
        cancelVisibilityOps()
    }

    fun closeChat() {
        val closingRef = state.chat?.key?.profileRef
        val isPriv = closingRef != null && closingRef in privateProfilesProvider()
        if (!isPriv) {
            flushDraftSaveNow()
        } else {
            draftSaveJob?.cancel()
            draftSaveJob = null
        }
        chatEpoch++; chatJob?.cancel(); sendJob?.cancel(); pollJob?.cancel()
        operationGroupJobs.values.forEach { it.cancel() }
        operationGroupJobs.clear()
        activeVoiceTurnSubmissionId = null
        inFlightApprovalIds.clear()
        inFlightClarifyIds.clear()
        liveJob?.cancel()
        liveRefreshDebounceJob?.cancel()
        sessionFilesJob?.cancel(); sessionFilesJob = null
        sendLiveSubscribe(liveWebSocket, null)
        voiceJob?.cancel(); speechJob?.cancel()
        attachJob?.cancel(); attachJob = null
        skillsJob?.cancel(); skillsJob = null
        cancelVisibilityOps()
        if (isPriv) {
            cacheHelper.clearProfileRam(closingRef)
            org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
            org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
        }
        onClearVideoCache()
        state = state.copy(chat = null)
        authority()?.let { scheduleOutboxRetry(it) }
    }

    fun pauseChat() {
        val leavingRef = state.chat?.key?.profileRef
        if (leavingRef != null && leavingRef in privateProfilesProvider()) {
            closeChat()
        }
    }

    fun refresh(reopen: Boolean = false) = inventoryRead(null, reopen, allowWakeRetry = reopen)
    fun more(ref: String) = inventoryRead(ref, false, allowWakeRetry = false)

    fun loadAllPushProjects() {
        if (!state.loading) inventoryRead(null, reopen = false, allProjectPages = true)
    }

    private fun inventoryRead(
        only: String?, reopen: Boolean, allowWakeRetry: Boolean = false, allProjectPages: Boolean = false,
    ) {
        val pc = authority() ?: return
        if (!state.enabled) return
        val prior = only?.let { state.inventory[it] ?: return }
        val cursor = prior?.cursor
        if (only != null && (state.loading || cursor == null)) return
        val epoch = ++listEpoch
        if (only == null) prefetchJob?.cancel()
        listJob?.cancel()
        retryWakeJob?.cancel()
        val prevChatKey = state.chat?.key
        val prevChatOpening = state.chat?.opening
        state = state.copy(loading = true, failedProfiles = if (only == null) emptySet() else state.failedProfiles - only)
        fun current() = state.enabled && authority() == pc && listEpoch == epoch
        listJob = scope.launch {
            try {
                val initial = proof(::current)
                if (initial == null) {
                    if (allowWakeRetry && state.enabled && state.catalogUnavailable && authority() == pc) {
                        scheduleWakeRetry(pc)
                    }
                    return@launch
                }
                val targets = if (only == null) initial.catalog else initial.catalog.filter { it.ref == only }
                val pages = linkedMapOf<String, ProfileInventory?>()
                for (batch in targets.chunked(4)) {
                    if (!current()) return@launch
                    val results = coroutineScope {
                        batch.map { profile -> async {
                            profile.ref to try {
                                if (!current()) throw CancellationException()
                                var page = readInventory(source.inventory(profile.ref, cursor), pc, profile.ref, prior)
                                while (allProjectPages && page.cursor != null) {
                                    if (!current()) throw CancellationException()
                                    page = readInventory(source.inventory(profile.ref, page.cursor), pc, profile.ref, page)
                                }
                                page
                            } catch (c: CancellationException) { throw c }
                            catch (_: Exception) { null }
                        } }.awaitAll()
                    }
                    pages.putAll(results)
                }
                val confirmed = proof(::current) ?: return@launch
                val refs = confirmed.catalog.mapTo(mutableSetOf()) { it.ref }
                val merged = if (only == null) emptyMap() else state.inventory
                val valid = merged.filterKeys { it in refs }.toMutableMap()
                pages.forEach { (ref, page) -> if (ref in refs && page != null) valid[ref] = page }
                if (state.chat?.key?.profileRef?.let { it !in refs } == true) closeChat()
                val failed = (state.failedProfiles + (refs - valid.keys) + pages.filterValues { it == null }.keys).intersect(refs)
                state = state.copy(catalog = confirmed.catalog, writesEnabled = confirmed.writesEnabled,
                    inventory = valid, failedProfiles = failed, inventoryConfirmed = only == null || state.inventoryConfirmed,
                    catalogUnavailable = false, networkError = null, returnToLegacy = false, loading = false)
                saveCacheAsync(pc.binding)
                if (only == null) {
                    ensureLiveSocket(pc)
                    startPriorityPrefetch(pc)
                    if (confirmed.writesEnabled && outboxPersistence != null) {
                        triggerBackgroundOutboxFlush(pc, refs)
                    }
                }
                if (pendingPushTarget != null) {
                    resolvePendingPushTarget(pc)
                } else if (reopen && prevChatKey != null && prevChatOpening != null) {
                    val latestChat = state.chat
                    if (latestChat != null && latestChat.key == prevChatKey && latestChat.opening == prevChatOpening &&
                        latestChat.key.pc == pc && latestChat.key.profileRef in refs) {
                        readChat(latestChat.copy(liveReady = false), older = false)
                    }
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (current()) {
                    unavailable(NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline()))
                    if (allowWakeRetry && state.enabled && authority() == pc) {
                        scheduleWakeRetry(pc)
                    }
                }
            }
        }
    }

    /**
     * Priority background refresh (FR-054): ALL pinned conversations first, then at most 5 recent ones, light text
     * JSON only (never media), max 2 parallel requests, smart-skip for unchanged threads, and immediate yielding
     * to a conversation the user opens.
     */
    private fun startPriorityPrefetch(pc: ProfileReadAuthority) {
        val epoch = ++prefetchEpoch
        prefetchJob?.cancel()
        val config = prefetchConfigProvider()
        val transport = networkTransport()
        val policy = config.policyFor(transport)
        val privateRefs = privateProfilesProvider()
        val inventories = state.inventory.filterKeys { it !in privateRefs }
        val skip = policy == BackgroundSyncPolicy.OFF || inventories.isEmpty()
        state = state.copy(pinnedPrefetchDone = skip)
        if (skip) return
        prefetchJob = scope.launch {
            val gate = Semaphore(PREFETCH_PARALLELISM)
            val job = coroutineContext[Job]
            fun current() = job?.isActive == true && epoch == prefetchEpoch && state.enabled &&
                authority() == pc && networkTransport() == transport
            try {
                // Plan prefetch strictly from already-loaded inventory pages so refresh() never
                // triggers a multi-page network crawl on every cycle (PO review / R18-11).
                val candidates = inventories
                    .filterKeys { it !in privateProfilesProvider() }
                    .values
                    .flatMap { it.rows }
                if (!current()) return@launch
                val targets = BackgroundPrefetchPlanner.plan(candidates, config, transport)
                suspend fun fetch(rows: List<ProfileConversation>) = coroutineScope {
                    rows.map { row -> async {
                        gate.withPermit {
                            if (current() && row.key.profileRef !in privateProfilesProvider()) prefetchOne(pc, row)
                        }
                    } }.awaitAll()
                }
                fetch(targets.filter { it.isPinned() })
                if (!current()) return@launch
                state = state.copy(pinnedPrefetchDone = true)
                fetch(targets.filterNot { it.isPinned() })
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                // Prefetch is best-effort and silent.
            } finally {
                if (epoch == prefetchEpoch && state.enabled && authority() == pc && !state.pinnedPrefetchDone) {
                    state = state.copy(pinnedPrefetchDone = true)
                }
            }
        }
    }

    private suspend fun prefetchOne(pc: ProfileReadAuthority, row: ProfileConversation) {
        if (authority() != pc || !state.enabled) return
        val key = row.key
        val cached = cacheHelper.getCachedConversation(key.profileRef, key.sessionId)
        if (BackgroundPrefetchPlanner.isUpToDate(cached?.lastOpenedAtMs, row.lastActiveEpoch())) return
        try {
            val latest = source.history(key.profileRef, key.sessionId, null)
            if (coroutineContext[Job]?.isActive != true || authority() != pc ||
                !state.enabled || key.profileRef in privateProfilesProvider()) return
            val owner = requireNotNull(latest.optJSONObject("owner")?.let(MobileViewOwner::read))
            val readScope = ViewReadScope(ViewDisplayKey(key.sessionId, key.pc.binding, key.profileRef, owner), key.pc.generation, 0L)
            val window = MobileViewPages.latest(MobileViewPages.read(latest, readScope, null))
            val title = (row.metadata.opt("title") as? String)?.takeIf { it.isNotBlank() } ?: "Bez tytułu"
            rememberConversationInCache(key, title, owner, window)
        } catch (c: CancellationException) {
            throw c
        } catch (_: Exception) {
            // One failing thread must not stop the rest of the prefetch queue.
        }
    }

    fun refreshPushPreferences() {
        val pc = authority() ?: return
        if (!state.enabled || state.pushPreferences.loading) return
        state = state.copy(pushPreferences = state.pushPreferences.copy(loading = true, error = null))
        pushPrefsJob = scope.launch {
            try {
                val raw = source.pushPreferences()
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(pushPreferences = parsePushPreferences(raw))
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(pushPreferences = state.pushPreferences.copy(
                    loading = false, error = ErrorText.PUSH_PREFS_READ_ERR.text()))
            }
        }
    }

    fun updatePushPreferences(
        enabled: Boolean = state.pushPreferences.enabled,
        scope: String = state.pushPreferences.scope,
        allowedProfiles: List<String>? = state.pushPreferences.allowedProfiles,
        allowedProjects: List<String>? = state.pushPreferences.allowedProjects,
    ) {
        val pc = authority() ?: return
        if (!state.enabled) return
        val previous = state.pushPreferences
        if (!previous.loaded || previous.loading) return
        if (previous.allowedProjects == null && allowedProjects != null && state.catalog.isNotEmpty() &&
            !state.canLimitPushProjects) return
        // Serialize edits while showing the pending choice, and roll back only to a confirmed value.
        pendingPushWriteBase = previous
        state = state.copy(pushPreferences = previous.copy(
            enabled = enabled, scope = scope, allowedProfiles = allowedProfiles,
            allowedProjects = allowedProjects, loading = true, error = null,
        ))
        pushPrefsJob = this.scope.launch {
            try {
                val raw = source.updatePushPreferences(enabled, scope, allowedProfiles, allowedProjects)
                if (authority() != pc || !state.enabled || pendingPushWriteBase !== previous) return@launch
                state = state.copy(pushPreferences = parsePushPreferences(raw))
                pendingPushWriteBase = null
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                if (authority() != pc || !state.enabled || pendingPushWriteBase !== previous) return@launch
                pendingPushWriteBase = null
                state = state.copy(pushPreferences = previous.copy(
                    loading = false, error = ErrorText.PUSH_PREFS_SAVE_ERR.text()))
            }
        }
    }

    private fun parsePushPreferences(raw: JSONObject): ProfilePushPreferences {
        fun list(key: String): List<String>? {
            val arr = raw.optJSONArray(key) ?: return null
            return (0 until arr.length()).mapNotNull { arr.optString(it).takeIf { s -> s.isNotBlank() } }
        }
        return ProfilePushPreferences(
            enabled = raw.optBoolean("enabled", true),
            scope = raw.optString("scope", "all").ifBlank { "all" },
            allowedProfiles = list("allowed_profiles"),
            allowedProjects = list("allowed_projects"),
            loaded = true,
        )
    }

    private fun scheduleWakeRetry(pc: ProfileReadAuthority) {
        retryWakeJob?.cancel()
        retryWakeJob = scope.launch {
            delay(1_500L)
            if (state.enabled && state.catalogUnavailable && !state.loading && authority() == pc) {
                inventoryRead(null, reopen = true, allowWakeRetry = false)
            }
        }
    }

    fun open(key: ProfileConversationKey): Boolean {
        if (authority() != key.pc || !state.enabled || state.returnToLegacy ||
            state.catalog.none { it.ref == key.profileRef }) return false
        // An opened conversation never competes with background prefetch (FR-054).
        prefetchJob?.cancel()
        val row = state.inventory[key.profileRef]?.rows?.singleOrNull { it.key == key } ?: return false
        val title = (row.metadata.opt("title") as? String)?.takeIf { it.isNotBlank() } ?: "Bez tytułu"
        val existingChat = state.chat
        if (existingChat != null && existingChat.key == key && existingChat.window != null) {
            // Instant 0 ms reopen of the already-loaded conversation; sync head quietly in background.
            val opening = existingChat.opening
            scope.launch {
                val ok = refreshChatWindowQuietly(key, opening)
                if (ok && state.writesEnabled) refreshChatRequestsQuietly(key, opening)
                if (state.chat?.key == key && state.chat?.opening == opening) {
                    val pendingId = state.chat?.pendingSubmissionId
                    if (pendingId != null && state.chat?.sendStatus != "unknown" && pollJob?.isActive != true) {
                        pollReceiptAndHistory(key, opening, pendingId)
                    }
                    startLiveRefreshLoop(key, opening)
                }
            }
            return true
        }
        val prevRef = existingChat?.key?.profileRef
        if (prevRef != null && existingChat.key != key) {
            clearSealedIfLeaving(prevRef)
        }
        flushDraftSaveNow()
        inFlightApprovalIds.clear()
        inFlightClarifyIds.clear()
        sendJob?.cancel(); pollJob?.cancel(); voiceJob?.cancel(); speechJob?.cancel()
        attachJob?.cancel(); attachJob = null
        skillsJob?.cancel(); skillsJob = null
        cancelVisibilityOps()
        val savedDraft = cacheHelper.getDraft(key.profileRef, key.sessionId)
        val pendingUnknown = ensureOutboxLoaded()
            .firstOrNull { it.profileRef == key.profileRef && it.sessionId == key.sessionId && it.status == "unknown" }
        val cachedEntry = cacheHelper.getCachedConversation(key.profileRef, key.sessionId)
            ?.takeIf { clock() - it.lastOpenedAtMs <= ProfileCacheLimits.CONVERSATION_TTL_MS }
        val initialChat = if (cachedEntry != null) {
            ProfileChat(
                key = key,
                title = title,
                opening = 0L,
                window = cachedEntry.toMobileViewWindow(),
                owner = cachedEntry.owner,
                loading = true,
                draft = savedDraft,
                pendingSubmissionId = pendingUnknown?.submissionId,
                sendStatus = if (pendingUnknown != null) "unknown" else null,
                sendError = pendingUnknown?.error,
                liveReady = false,
            )
        } else {
            ProfileChat(
                key,
                title,
                0L,
                draft = savedDraft,
                pendingSubmissionId = pendingUnknown?.submissionId,
                sendStatus = if (pendingUnknown != null) "unknown" else null,
                sendError = pendingUnknown?.error,
            )
        }
        readChat(initialChat, older = false)
        return true
    }

    fun openProfileTarget(profileRef: String, sessionId: String, title: String = ""): Boolean {
        val pc = authority() ?: return false
        if (!state.enabled || !validLocalProfileRef(profileRef) || sessionId.isBlank()) return false
        val key = ProfileConversationKey(pc, profileRef, sessionId)
        val existingRow = state.inventory[profileRef]?.rows?.singleOrNull { it.key == key }
        val resolvedTitle = (existingRow?.metadata?.opt("title") as? String)?.takeIf { it.isNotBlank() }
            ?: title.takeIf { it.isNotBlank() && profileRef !in privateProfilesProvider() }
            ?: localizedNotice("Rozmowa", "Conversation", "Unterhaltung", "Conversación", "Conversation")
        val prevChat = state.chat
        val prevRef = prevChat?.key?.profileRef
        if (prevRef != null && prevChat.key != key) {
            clearSealedIfLeaving(prevRef)
        }
        flushDraftSaveNow()
        inFlightApprovalIds.clear()
        inFlightClarifyIds.clear()
        sendJob?.cancel(); pollJob?.cancel(); voiceJob?.cancel(); speechJob?.cancel()
        attachJob?.cancel(); attachJob = null
        skillsJob?.cancel(); skillsJob = null
        cancelVisibilityOps()
        val savedDraft = cacheHelper.getDraft(profileRef, sessionId)
        val pendingUnknown = ensureOutboxLoaded()
            .firstOrNull { it.profileRef == profileRef && it.sessionId == sessionId && it.status == "unknown" }
        readChat(
            ProfileChat(
                key,
                resolvedTitle,
                0L,
                draft = savedDraft,
                pendingSubmissionId = pendingUnknown?.submissionId,
                sendStatus = if (pendingUnknown != null) "unknown" else null,
                sendError = pendingUnknown?.error,
            ),
            older = false,
        )
        return true
    }

    fun older() {
        state.chat?.takeIf { !it.loading && it.window?.hasMore == true }?.let { readChat(it, older = true) }
    }
    fun refreshSkills(force: Boolean = false) {
        val chat = state.chat ?: return
        if (!state.enabled || authority() != chat.key.pc) return
        if (!force && (chat.skillsLoaded || chat.skillsLoading)) return
        val key = chat.key
        val opening = chat.opening
        fun current() = state.enabled && authority() == key.pc && state.chat?.key == key && state.chat?.opening == opening
        skillsJob?.cancel()
        state = state.copy(chat = chat.copy(skillsLoading = true, skillsError = null))
        skillsJob = scope.launch {
            val myJob = coroutineContext[Job]
            try {
                val raw = source.skills(key.profileRef, key.sessionId)
                if (!current()) return@launch
                val arr = raw.optJSONArray("skills")
                val parsed = if (arr != null) {
                    (0 until arr.length()).mapNotNull { idx ->
                        val item = arr.optJSONObject(idx) ?: return@mapNotNull null
                        val cmd = item.optString("command").trim()
                        val name = item.optString("name").trim().ifBlank { cmd.removePrefix("/") }
                        if (name.isBlank()) return@mapNotNull null
                        val normalizedCmd = if (cmd.startsWith("/")) cmd else "/$name"
                        ProfileSkillItem(
                            command = normalizedCmd,
                            name = name,
                            description = item.optString("description").trim(),
                            origin = item.optString("origin").trim(),
                            usage = item.optInt("usage", 0).coerceAtLeast(0),
                        )
                    }
                } else emptyList()
                state = state.copy(chat = state.chat?.copy(
                    skills = parsed,
                    skillsLoaded = true,
                    skillsLoading = false,
                    skillsError = null,
                ))
            } catch (c: CancellationException) {
                throw c
            } catch (failure: Exception) {
                if (!current()) return@launch
                state = state.copy(chat = state.chat?.copy(
                    skillsLoading = false,
                    skillsError = NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline()),
                ))
            } finally {
                if (skillsJob === myJob && current() && state.chat?.skillsLoading == true) {
                    state = state.copy(chat = state.chat?.copy(skillsLoading = false))
                }
            }
        }
    }

    fun retryChat() { state.chat?.takeIf { !it.loading }?.let { readChat(it.copy(liveReady = false), older = false) } }

    fun updateDraft(text: String, externalTruncated: Boolean = false) {
        val chat = state.chat ?: return
        if (chat.sending) return
        val (safeText, truncated) = truncateMessageTextSafe(text)
        val putRes = cacheHelper.putDraft(chat.key.profileRef, chat.key.sessionId, safeText)
        val truncNotice = if (truncated || externalTruncated) {
            localizedNotice(
                pl = "Szkic przekroczył limit 32 KiB / 32 000 znaków i został skrócony.",
                en = "Draft exceeded the 32 KiB / 32,000-character limit and was trimmed.",
                de = "Entwurf überschritt das Limit von 32 KiB / 32.000 Zeichen und wurde gekürzt.",
                es = "El borrador superó el límite de 32 KiB / 32.000 caracteres y se recortó.",
                fr = "Le brouillon a dépassé la limite de 32 Kio / 32 000 caractères et a été tronqué.",
            )
        } else if (safeText.length < 31_900 && safeText.toByteArray(Charsets.UTF_8).size < 32_500) {
            null
        } else {
            chat.draftTruncatedNotice
        }
        val evictNotice = if (putRes.evictedCount > 0) {
            localizedNotice(
                pl = "Osiągnięto limit ${ProfileCacheLimits.MAX_DRAFTS} zapisanych szkiców — najstarszy szkic został usunięty.",
                en = "Reached the ${ProfileCacheLimits.MAX_DRAFTS} saved drafts limit — the oldest draft was removed.",
                de = "Limit von ${ProfileCacheLimits.MAX_DRAFTS} gespeicherten Entwürfen erreicht — ältester Entwurf entfernt.",
                es = "Se alcanzó el límite de ${ProfileCacheLimits.MAX_DRAFTS} borradores guardados — se eliminó el más antiguo.",
                fr = "Limite de ${ProfileCacheLimits.MAX_DRAFTS} brouillons enregistrés atteinte — le plus ancien a été supprimé.",
            )
        } else if (safeText.isBlank()) {
            null
        } else {
            chat.draftEvictedNotice
        }
        state = state.copy(chat = chat.copy(
            draft = safeText,
            sendError = null,
            draftTruncatedNotice = truncNotice,
            draftEvictedNotice = evictNotice,
        ))
        if (safeText.contains('/') && !chat.skillsLoaded && !chat.skillsLoading && chat.skillsError == null) {
            refreshSkills()
        }
        val binding = (cacheAuthority ?: authority)()?.binding
        if (!binding.isNullOrBlank()) {
            draftSaveJob?.cancel()
            draftSaveJob = scope.launch {
                delay(300L)
                saveCacheAsync(binding)
            }
        }
    }

    // --- Stage 3: Offline Queue (§7.6) & Send ---

    fun deleteLocalQueued(submissionId: String) {
        if (activeSendSubmissionId == submissionId) {
            sendJob?.cancel()
            activeSendSubmissionId = null
        }
        val persistence = outboxPersistence
        if (persistence == null) {
            val existing = ensureOutboxLoaded()
            if (existing.none { it.submissionId == submissionId }) return
            state = state.copy(queued = existing.filterNot { it.submissionId == submissionId })
        } else {
            scope.launch {
                val ok = mutateOutboxPersisted { existing ->
                    if (existing.none { it.submissionId == submissionId }) existing
                    else existing.filterNot { it.submissionId == submissionId }
                }
                if (!ok) {
                    state = state.copy(
                        chat = state.chat?.copy(sendError = "Nie udało się zapisać usunięcia z kolejki na dysku."),
                    )
                }
            }
        }
        val chat = state.chat
        if (chat != null && (chat.pendingSubmissionId == submissionId || chat.sending)) {
            state = state.copy(chat = chat.copy(
                sending = if (activeSendSubmissionId == null) false else chat.sending,
                pendingSubmissionId = if (chat.pendingSubmissionId == submissionId) null else chat.pendingSubmissionId,
                sendStatus = if (chat.pendingSubmissionId == submissionId) null else chat.sendStatus,
                sendError = null,
            ))
        }
    }

    fun forceSendQueued(submissionId: String) {
        val item = ensureOutboxLoaded().firstOrNull { it.submissionId == submissionId } ?: return
        val chat = state.chat ?: return
        if (chat.key.profileRef != item.profileRef || chat.key.sessionId != item.sessionId) return
        if (chat.sending || chat.pendingSubmissionId != null) return
        if (item.status != "conflict_changed" && item.status != "failed") return
        if (item.expired(clock()) || item.errorCode == OutboxErrorCodes.TERMINAL_OUTCOME) {
            if (item.profileRef in privateProfilesProvider() || authority() != chat.key.pc) return
            val pc = (cacheAuthority ?: authority)()
            // Until hydration succeeds, an empty composer does not prove that the saved draft is empty.
            // Do not mark the key as editedBeforeHydration by calling updateDraft prematurely.
            if (pc == null || pc.binding != chat.key.pc.binding ||
                (!cacheHelper.draftsReady(pc.binding) && !cacheHelper.retryDraftHydration(pc))) {
                state = state.copy(chat = chat.copy(sendError = localizedNotice(
                    pl = "Nie udało się wczytać szkiców. Wiadomość pozostała w kolejce. Spróbuj ponownie.",
                    en = "Could not load drafts. The message remains in the queue. Try again.",
                    de = "Entwürfe konnten nicht geladen werden. Die Nachricht bleibt in der Warteschlange. Versuche es erneut.",
                    es = "No se pudieron cargar los borradores. El mensaje sigue en la cola. Vuelve a intentarlo.",
                    fr = "Impossible de charger les brouillons. Le message reste en attente. Réessayez.",
                )))
                return
            }
            val saved = cacheHelper.getDraft(item.profileRef, item.sessionId)
            if ((chat.draft.isNotBlank() && chat.draft != item.text) ||
                (saved.isNotBlank() && saved != item.text) || chat.pendingAttachment != null) {
                state = state.copy(chat = chat.copy(draft = chat.draft.ifEmpty { saved }, sendError = localizedNotice(
                    pl = "Najpierw opróżnij edytor, aby przywrócić tekst wiadomości.",
                    en = "Clear the composer before restoring the message.",
                    de = "Leere zuerst das Eingabefeld, um die Nachricht wiederherzustellen.",
                    es = "Vacía el editor antes de restaurar el mensaje.",
                    fr = "Videz l’éditeur avant de restaurer le message.",
                )))
                return
            }
            updateDraft(item.text)
            val error = if (item.attachments.isNotEmpty()) OutboxErrorCodes.format(OutboxErrorCodes.ATTACHMENT_EXPIRED, null) else null
            state = state.copy(chat = state.chat?.copy(sendError = error))
            scope.launch {
                val binding = (cacheAuthority ?: authority)()?.binding
                val committed = binding == chat.key.pc.binding && cacheHelper.commitRestoredDraft(
                    binding, item.profileRef, item.sessionId, item.text,
                )
                val removed = committed && authority() == chat.key.pc && mutateOutboxPersisted { list ->
                    if (authority() != chat.key.pc || item.profileRef in privateProfilesProvider() ||
                        cacheHelper.getDraft(item.profileRef, item.sessionId) != item.text) list
                    else list.filterNot { it == item }
                }
                if (!removed && state.chat?.key == chat.key && state.chat?.opening == chat.opening) {
                    state = state.copy(chat = state.chat?.copy(sendError = OutboxErrorCodes.format(OutboxErrorCodes.DISK_WRITE_ERROR, null)))
                }
            }
            return
        }
        val updatedItem = item.copy(
            status = "queued",
            error = null,
            baseUpperBound = chat.window?.upperBound,
            baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
        )
        dispatchQueuedItem(updatedItem, chat.key, chat.opening, expectedQueued = item)
    }

    private fun outboxFullMessage() = localizedNotice(
        pl = "Kolejka jest pełna (100 wiadomości lub 1 MiB tekstu). Wyślij lub usuń oczekujące wiadomości i spróbuj ponownie.",
        en = "Queue full (100 messages or 1 MiB of text). Send or remove pending messages and try again.",
        de = "Warteschlange voll (100 Nachrichten oder 1 MiB Text). Sende oder lösche ausstehende Nachrichten und versuche es erneut.",
        es = "Cola llena (100 mensajes o 1 MiB de texto). Envía o elimina mensajes pendientes e inténtalo de nuevo.",
        fr = "File pleine (100 messages ou 1 Mio de texte). Envoyez ou supprimez des messages en attente et réessayez.",
    )

    private fun enqueueOutboxChecked(
        item: ProfileQueuedItem,
        key: ProfileConversationKey,
        opening: Long,
        clearDraftIfMatches: String?,
        clearAttachmentIds: Set<String>,
        behindActive: Boolean,
        isLiveVoiceTurn: Boolean = false,
        onOutboxPersistResult: ((Boolean) -> Unit)? = null,
    ) {
        val persistence = outboxPersistence
        if (persistence == null) {
            val existing = ensureOutboxLoaded()
            if (!OutboxLimits.canAdd(existing, item)) {
                val error = outboxFullMessage()
                state = state.copy(chat = state.chat?.copy(sending = false, sendError = error))
                if (isLiveVoiceTurn) failActiveVoiceTurnIfMatching(item.submissionId, error)
                onOutboxPersistResult?.invoke(false)
                return
            }
            val nextQueued = existing + item
            state = state.copy(queued = nextQueued)
            val liveChat = state.chat
            val shouldClearDraft = clearDraftIfMatches != null &&
                liveChat != null && liveChat.key == key && liveChat.opening == opening && liveChat.draft == clearDraftIfMatches
            if (shouldClearDraft) {
                cacheHelper.clearDraft(item.profileRef, item.sessionId)
                flushDraftSaveNow()
            }
            if (liveChat != null && liveChat.key == key && liveChat.opening == opening) {
                val remainingAtts = if (clearAttachmentIds.isNotEmpty()) {
                    liveChat.effectiveAttachments.filterNot { it.artifactId in clearAttachmentIds }
                } else liveChat.effectiveAttachments
                state = state.copy(chat = liveChat.copy(
                    draft = if (shouldClearDraft) "" else liveChat.draft,
                    draftEvictedNotice = if (shouldClearDraft) null else liveChat.draftEvictedNotice,
                    pendingAttachment = remainingAtts.firstOrNull(),
                    pendingAttachments = remainingAtts,
                    sendError = null,
                    sendStatus = if (behindActive) liveChat.sendStatus else null,
                ))
            }
            onOutboxPersistResult?.invoke(true)
            return
        }
        val pc = key.pc
        state = state.copy(chat = state.chat?.copy(sending = true, sendError = null))
        scope.launch {
            var full = false
            var admitted = false
            val persisted = mutateOutboxPersisted { currentQueued ->
                if (authority() != pc || item.profileRef in privateProfilesProvider()) return@mutateOutboxPersisted currentQueued
                full = !OutboxLimits.canAdd(currentQueued, item)
                admitted = !full
                if (admitted) currentQueued + item else currentQueued
            }
            val liveChat = state.chat
            val sameChat = state.enabled && authority() == pc && liveChat != null && liveChat.key == key && liveChat.opening == opening
            if (!persisted || !admitted) {
                val errMsg = if (full) outboxFullMessage() else localizedNotice(
                    pl = "Nie udało się zapisać wiadomości w kolejce offline na dysku — spróbuj ponownie.",
                    en = "Failed to save message to offline queue on disk — please try again.",
                    de = "Nachricht konnte nicht in der Offline-Warteschlange gespeichert werden — erneut versuchen.",
                    es = "No se pudo guardar el mensaje en la cola sin conexión — inténtalo de nuevo.",
                    fr = "Impossible d'enregistrer le message dans la file hors ligne — réessayez.",
                )
                if (sameChat) {
                    state = state.copy(chat = liveChat.copy(sending = false, sendError = errMsg))
                }
                if (isLiveVoiceTurn) {
                    failActiveVoiceTurnIfMatching(item.submissionId, errMsg)
                }
                onOutboxPersistResult?.invoke(false)
                return@launch
            }
            if (sameChat) {
                val shouldClearDraft = clearDraftIfMatches != null && liveChat.draft == clearDraftIfMatches
                val remainingAtts = if (clearAttachmentIds.isNotEmpty()) {
                    liveChat.effectiveAttachments.filterNot { it.artifactId in clearAttachmentIds }
                } else liveChat.effectiveAttachments
                if (shouldClearDraft) {
                    cacheHelper.clearDraft(item.profileRef, item.sessionId)
                    flushDraftSaveNow()
                }
                state = state.copy(chat = liveChat.copy(
                    draft = if (shouldClearDraft) "" else liveChat.draft,
                    draftEvictedNotice = if (shouldClearDraft) null else liveChat.draftEvictedNotice,
                    pendingAttachment = remainingAtts.firstOrNull(),
                    pendingAttachments = remainingAtts,
                    sending = false,
                    sendError = null,
                    sendStatus = if (behindActive) liveChat.sendStatus else null,
                ))
            }
            onOutboxPersistResult?.invoke(true)
        }
    }

    /** Explicitly enqueue composer text behind an active running turn (R14-09 UX). */
    fun enqueueCurrent(submissionIdOverride: String? = null) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || state.returnToLegacy) return
        val atts = chat.effectiveAttachments
        if (authority() != pc || chat.sending || chat.uploadingAttachment || chat.retryShare != null || (chat.draft.isBlank() && atts.isEmpty())) return
        val ref = chat.key.profileRef
        if (ref in privateProfilesProvider()) {
            state = state.copy(chat = chat.copy(
                sendError = localizedNotice(
                    pl = "Poczekaj na zakończenie bieżącej tury w Trybie Zamkniętym (brak kolejki lokalnej).",
                    en = "Wait for the current turn to finish in Sealed Mode (no local queue).",
                    de = "Warte im Sealed-Modus auf das Ende des aktuellen Durchlaufs.",
                    es = "Espera a que termine el turno actual en Modo Sellado.",
                    fr = "Attendez la fin du tour actuel en Mode Scellé.",
                ),
            ))
            return
        }
        if (outboxPersistence == null) return
        val originalDraft = chat.draft
        val text = chat.draft.ifBlank {
            when (atts.size) {
                1 -> if (atts.first().isImage) "Załączony obraz." else "Załączony plik: ${atts.first().filename}."
                else -> "Załączone pliki (${atts.size})."
            }
        }
        val attIds = atts.map { it.artifactId }
        val item = ProfileQueuedItem(
            submissionId = submissionIdOverride ?: "mprof-${java.util.UUID.randomUUID()}",
            profileRef = ref,
            sessionId = chat.key.sessionId,
            text = text,
            createdAtMs = clock(),
            status = "queued",
            baseUpperBound = chat.window?.upperBound,
            baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
            attachments = attIds,
            attachmentExpiresAtMs = atts.mapNotNull { it.expiresAtMs }.minOrNull(),
        )
        enqueueOutboxChecked(
            item = item,
            key = chat.key,
            opening = chat.opening,
            clearDraftIfMatches = originalDraft,
            clearAttachmentIds = attIds.toSet(),
            behindActive = true,
        )
    }

    private suspend fun settleBackgroundSubmission(submissionId: String, response: JSONObject) =
        withContext(kotlinx.coroutines.NonCancellable) {
            val status = response.optString("status")
            val outcome = response.optString("outcome")
            if (status in setOf("queued", "admitted", "accepted", "running", "started") ||
                (status == "terminal" && outcome in setOf("completed", "rejected"))) {
                settleOutboxReceipt(submissionId, outcome.takeIf { status == "terminal" })
            } else {
                val failed = status == "terminal"
                val code = if (failed) OutboxErrorCodes.TERMINAL_OUTCOME else OutboxErrorCodes.UNKNOWN_STATUS
                val reason = outcome.takeIf { failed && it in setOf("rejected", "interrupted", "cancelled", "failed") }
                mutateOutboxPersisted { list ->
                    list.map {
                        if (it.submissionId == submissionId && it.status == "sending") it.copy(
                            status = if (failed) "failed" else "unknown",
                            errorCode = code, errorParam = reason, error = OutboxErrorCodes.format(code, reason),
                            retryNotBeforeMs = null,
                        ) else it
                    }
                }
            }
        }

    /** Only an explicit pre-execution refusal sets retryNotBeforeMs. Never wake for ambiguous deliveries. */
    private fun scheduleOutboxRetry(pc: ProfileReadAuthority, attempted: Set<ProfileQueuedItem> = emptySet()) {
        if (authority() != pc) return
        outboxRetryJob?.cancel()
        if (!state.enabled || !state.writesEnabled || state.catalogUnavailable) return
        val now = clock()
        val open = state.chat?.key
        val refs = state.catalog.mapTo(mutableSetOf()) { it.ref } - privateProfilesProvider()
        val deadline = state.queued.asSequence().distinctBy { it.profileRef to it.sessionId }
            // A deadline can pass while another thread is posting. Skip only unchanged attempts
            // (e.g. a failed history read), so they cannot spin on an already expired deadline.
            .filter { it.status == "queued" && it.profileRef in refs && it !in attempted &&
                (open == null || it.profileRef != open.profileRef || it.sessionId != open.sessionId) }
            .mapNotNull { it.retryNotBeforeMs }
            .minOrNull() ?: return
        outboxRetryJob = scope.launch {
            delay((deadline - now).coerceAtLeast(1L))
            flushJob?.join()
            if (clock() < deadline || !state.enabled || !state.writesEnabled || state.catalogUnavailable || authority() != pc) return@launch
            triggerBackgroundOutboxFlush(pc, state.catalog.mapTo(mutableSetOf()) { it.ref }, retryOnly = true)
        }
    }

    private fun triggerBackgroundOutboxFlush(pc: ProfileReadAuthority, availableRefs: Set<String>, retryOnly: Boolean = false) {
        if (flushJob?.isActive == true) return
        val priv = privateProfilesProvider()
        val openKey = state.chat?.key
        val candidates = ensureOutboxLoaded()
            .groupBy { it.profileRef to it.sessionId }
            .filterKeys { (ref, sid) ->
                ref in availableRefs &&
                    ref !in priv &&
                    (openKey == null || openKey.profileRef != ref || openKey.sessionId != sid)
            }
            .mapNotNull { (threadKey, items) ->
                val head = items.firstOrNull() ?: return@mapNotNull null
                if (head.status == "queued" && (!retryOnly || head.retryNotBeforeMs != null) &&
                    (head.retryNotBeforeMs ?: 0L) <= clock()) threadKey to head else null
            }
        if (candidates.isEmpty()) {
            scheduleOutboxRetry(pc)
            return
        }
        flushJob = scope.launch {
            for ((threadKey, headItem) in candidates) {
                if (!state.enabled || authority() != pc || !state.writesEnabled || state.catalogUnavailable) break
                val curOpen = state.chat?.key
                if (curOpen != null && curOpen.profileRef == threadKey.first && curOpen.sessionId == threadKey.second) continue
                if (!activeBgFlushKeys.add(threadKey)) continue
                try {
                    val (ref, sid) = threadKey
                    if (headItem.expired(clock())) {
                        mutateQueuedHead(pc, headItem) { list ->
                            list.map { if (it == headItem) it.withExpiredAttachment() else it }
                        }
                        continue
                    }
                    val raw = try { source.history(ref, sid, null) }
                    catch (c: CancellationException) { throw c }
                    catch (_: Exception) { continue }
                    if (!state.enabled || authority() != pc) break
                    val owner = raw.optJSONObject("owner")?.let(MobileViewOwner::read) ?: continue
                    val viewScope = ViewReadScope(ViewDisplayKey(sid, pc.binding, ref, owner), pc.generation, 0L)
                    val latestWindow = runCatching { MobileViewPages.latest(MobileViewPages.read(raw, viewScope, null)) }.getOrNull() ?: continue
                    val continuity = ProfileOutboxJson.checkConversationContinuity(
                        headItem.baseUpperBound,
                        headItem.baseLastMessageId,
                        latestWindow,
                    )
                    if (continuity != ConversationContinuity.UNCHANGED) {
                        val errCode = if (continuity == ConversationContinuity.UNVERIFIED) {
                            OutboxErrorCodes.CONFLICT_UNVERIFIED
                        } else {
                            OutboxErrorCodes.CONFLICT_CHANGED
                        }
                        val errText = OutboxErrorCodes.format(errCode, null)
                        mutateQueuedHead(pc, headItem) { cur ->
                            cur.map { q ->
                                if (q.profileRef == ref && q.sessionId == sid && q.status == "queued") {
                                    q.copy(
                                        status = "conflict_changed",
                                        error = errText,
                                        errorCode = errCode,
                                        errorParam = null,
                                    )
                                } else q
                            }
                        }
                        continue
                    }
                    var reserved = false
                    val marked = mutateOutboxPersisted { cur ->
                        val headNow = cur.firstOrNull { it.profileRef == ref && it.sessionId == sid }
                        if (headNow != headItem || ref in privateProfilesProvider()) return@mutateOutboxPersisted cur
                        reserved = true
                        cur.map { if (it == headItem) it.copy(status = "sending", error = null, retryNotBeforeMs = null) else it }
                    }
                    if (!reserved || !marked) continue
                    var submittedOverWire = false
                    try {
                        val res = source.submitGuarded(
                            ref = ref,
                            session = sid,
                            submissionId = headItem.submissionId,
                            text = headItem.text,
                            attachments = headItem.attachments,
                            expectedVisibleHead = latestWindow.visibleHead,
                            onWireStart = { submittedOverWire = true },
                        )
                        settleBackgroundSubmission(headItem.submissionId, res)
                    } catch (c: CancellationException) {
                        withContext(kotlinx.coroutines.NonCancellable) {
                            mutateOutboxPersisted { cur ->
                                cur.map {
                                    if (it.submissionId == headItem.submissionId && it.status == "sending") {
                                        it.copy(status = if (submittedOverWire) "unknown" else "queued")
                                    } else it
                                }
                            }
                        }
                        throw c
                    } catch (hf: HttpFailure) {
                        val code = hf.detail?.optString("code")
                        mutateOutboxPersisted { cur ->
                            cur.map { q ->
                                if (q.submissionId != headItem.submissionId) q
                                else when {
                                    hf.code == 409 && code == "HISTORY_CHANGED_CONFLICT" ->
                                        q.copy(
                                            status = "conflict_changed",
                                            error = OutboxErrorCodes.format(OutboxErrorCodes.CONFLICT_CHANGED, null),
                                            errorCode = OutboxErrorCodes.CONFLICT_CHANGED,
                                            errorParam = null,
                                        )
                                    hf.code == 404 && code == OutboxErrorCodes.ATTACHMENT_EXPIRED && q.attachments.isNotEmpty() ->
                                        q.withExpiredAttachment()
                                    hf.isQueueRefusal() || (hf.code == 503 && code == "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE") ->
                                        q.copy(status = "queued", error = null, errorCode = null, errorParam = null,
                                            retryNotBeforeMs = retryDeadline(hf))
                                    hf.code == 409 && code == "BLOCKED_PROFILE_METHOD" ->
                                        q.copy(
                                            status = "failed",
                                            error = OutboxErrorCodes.format(OutboxErrorCodes.BLOCKED_PROFILE_METHOD, null),
                                            errorCode = OutboxErrorCodes.BLOCKED_PROFILE_METHOD,
                                            errorParam = null,
                                        )
                                    hf.code == 413 ->
                                        q.copy(
                                            status = "failed",
                                            error = OutboxErrorCodes.format(OutboxErrorCodes.PAYLOAD_TOO_LARGE, null),
                                            errorCode = OutboxErrorCodes.PAYLOAD_TOO_LARGE,
                                            errorParam = null,
                                        )
                                    hf.code in setOf(400, 403, 404, 422) ->
                                        q.copy(
                                            status = "failed",
                                            error = OutboxErrorCodes.format(OutboxErrorCodes.REJECTED_HTTP, hf.code.toString()),
                                            errorCode = OutboxErrorCodes.REJECTED_HTTP,
                                            errorParam = hf.code.toString(),
                                        )
                                    else ->
                                        q.copy(
                                            status = if (submittedOverWire) "unknown" else "failed",
                                            error = OutboxErrorCodes.format(OutboxErrorCodes.HTTP_ERROR, hf.code.toString()),
                                            errorCode = OutboxErrorCodes.HTTP_ERROR,
                                            errorParam = hf.code.toString(),
                                        )
                                }
                            }
                        }
                    } catch (_: Exception) {
                        mutateOutboxPersisted { cur ->
                            cur.map {
                                if (it.submissionId == headItem.submissionId && it.status == "sending") {
                                    it.copy(status = if (submittedOverWire) "unknown" else "queued")
                                } else it
                            }
                        }
                    }
                } finally {
                    activeBgFlushKeys.remove(threadKey)
                }
            }
            scheduleOutboxRetry(pc, candidates.mapTo(mutableSetOf()) { it.second })
        }
    }

    fun sendCurrent(submissionIdOverride: String? = null) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || state.returnToLegacy) return
        val atts = chat.effectiveAttachments
        if (authority() != pc || chat.sending || chat.uploadingAttachment || chat.retryShare != null || (chat.draft.isBlank() && atts.isEmpty())) return
        if (!state.writesEnabled && !state.catalogUnavailable && !chat.unavailable) return
        val ref = chat.key.profileRef
        val session = chat.key.sessionId
        val opening = chat.opening
        val originalDraft = chat.draft
        val nowMs = clock()
        val expiredAtts = atts.filter { it.expiresAtMs != null && it.expiresAtMs <= nowMs }
        if (expiredAtts.isNotEmpty()) {
            val freshAtts = atts.filterNot { it in expiredAtts }
            state = state.copy(chat = chat.copy(
                pendingAttachment = freshAtts.firstOrNull(),
                pendingAttachments = freshAtts,
                sendError = OutboxErrorCodes.format(OutboxErrorCodes.ATTACHMENT_EXPIRED, null),
            ))
            return
        }
        val text = chat.draft.ifBlank {
            when (atts.size) {
                1 -> if (atts.first().isImage) "Załączony obraz." else "Załączony plik: ${atts.first().filename}."
                else -> "Załączone pliki (${atts.size})."
            }
        }
        val attachments = atts.map { it.artifactId }
        val minExpiry = atts.mapNotNull { it.expiresAtMs }.minOrNull()
        val unresolved = state.queuedFor(ref, session).firstOrNull {
            it.status in setOf("unknown", "sending") && it.text == text && it.attachments == attachments
        }
        if (unresolved != null) {
            state = state.copy(chat = chat.copy(pendingSubmissionId = unresolved.submissionId, sendStatus = "unknown"))
            return
        }
        val submissionId = submissionIdOverride ?: "mprof-${java.util.UUID.randomUUID()}"

        // PRD §7.6: if offline / catalogUnavailable / window unavailable -> enqueue locally without network call.
        val isPrivateProfile = ref in privateProfilesProvider()
        if (state.catalogUnavailable || chat.unavailable || chat.window == null) {
            if (isPrivateProfile) {
                state = state.copy(chat = chat.copy(
                    sendError = "Profil 100% prywatny nie zapisuje wiadomości w kolejce offline na telefonie.",
                ))
                return
            }
            val item = ProfileQueuedItem(
                submissionId = submissionId,
                profileRef = ref,
                sessionId = session,
                text = text,
                createdAtMs = clock(),
                status = "queued",
                baseUpperBound = chat.window?.upperBound,
                baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
                attachments = attachments,
                attachmentExpiresAtMs = minExpiry,
            )
            enqueueOutboxChecked(
                item = item,
                key = chat.key,
                opening = opening,
                clearDraftIfMatches = originalDraft,
                clearAttachmentIds = attachments.toSet(),
                behindActive = false,
            )
            return
        }

        if (chat.pendingSubmissionId != null) {
            if (isPrivateProfile) {
                state = state.copy(chat = chat.copy(
                    sendError = "Poczekaj na zakończenie bieżącej wysyłki w Trybie Zamkniętym.",
                ))
                return
            }
            if (outboxPersistence == null) return
            // Queue locally behind active submission (PRD §7.6).
            val item = ProfileQueuedItem(
                submissionId = submissionId,
                profileRef = ref,
                sessionId = session,
                text = text,
                createdAtMs = clock(),
                status = "queued",
                baseUpperBound = chat.window.upperBound,
                baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
                attachments = attachments,
                attachmentExpiresAtMs = minExpiry,
            )
            enqueueOutboxChecked(
                item = item,
                key = chat.key,
                opening = opening,
                clearDraftIfMatches = originalDraft,
                clearAttachmentIds = attachments.toSet(),
                behindActive = true,
            )
            return
        }

        val item = ProfileQueuedItem(
            submissionId = submissionId,
            profileRef = ref,
            sessionId = session,
            text = text,
            createdAtMs = clock(),
            status = "sending",
            baseUpperBound = chat.window.upperBound,
            baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
            attachments = attachments,
            attachmentExpiresAtMs = minExpiry,
        )
        dispatchQueuedItem(
            item = item,
            key = chat.key,
            opening = opening,
            fromComposer = true,
            originalComposerDraft = originalDraft,
            originalAttachmentIds = attachments.toSet(),
        )
    }

    /** Send a spoken voice turn directly without overwriting unsent composer draft or attaching pending composer files (IND-01). */
    fun sendVoiceTurn(
        text: String,
        submissionIdOverride: String? = null,
        isLiveVoiceTurn: Boolean = false,
        onOutboxPersistResult: ((Boolean) -> Unit)? = null,
    ): Boolean = sendExplicitText(
        text = text,
        submissionIdOverride = submissionIdOverride,
        isLiveVoiceTurn = isLiveVoiceTurn,
        clearComposerDraftIfMatches = null,
        onOutboxPersistResult = onOutboxPersistResult,
    )

    private fun sendExplicitText(
        text: String,
        submissionIdOverride: String? = null,
        isLiveVoiceTurn: Boolean = false,
        clearComposerDraftIfMatches: String? = null,
        onOutboxPersistResult: ((Boolean) -> Unit)? = null,
    ): Boolean {
        val (clean, tooLong) = truncateMessageTextSafe(text.trim())
        if (clean.isBlank()) return false
        val chat = state.chat ?: return false
        if (tooLong) {
            state = state.copy(chat = chat.copy(draftTruncatedNotice = localizedNotice(
                pl = "Transkrypcja przekracza limit 32 KiB lub 32 000 znaków. Nie wysłano jej. Skróć tekst lub podziel go.",
                en = "The transcript exceeds 32 KiB or 32,000 characters. It was not sent. Shorten or split the text.",
                de = "Das Transkript überschreitet 32 KiB oder 32.000 Zeichen. Es wurde nicht gesendet. Kürze oder teile den Text.",
                es = "La transcripción supera los 32 KiB o 32 000 caracteres. No se envió. Acorta o divide el texto.",
                fr = "La transcription dépasse 32 Kio ou 32 000 caractères. Elle n’a pas été envoyée. Raccourcissez ou divisez le texte.",
            )))
            return false
        }
        val pc = chat.key.pc
        if (!state.enabled || state.returnToLegacy) return false
        if (authority() != pc || chat.sending) return false
        if (!state.writesEnabled && !state.catalogUnavailable && !chat.unavailable) return false
        val ref = chat.key.profileRef
        val session = chat.key.sessionId
        val opening = chat.opening
        val submissionId = submissionIdOverride ?: "mprof-${java.util.UUID.randomUUID()}"
        val isPrivateProfile = ref in privateProfilesProvider()
        if (state.catalogUnavailable || chat.unavailable || chat.window == null) {
            if (isPrivateProfile) {
                val errMsg = localizedNotice(
                    pl = "Profil Sealed nie zapisuje wiadomości w kolejce offline na telefonie.",
                    en = "Sealed profiles do not store messages in the phone's offline queue.",
                    de = "Versiegelte Profile speichern keine Nachrichten in der Offline-Warteschlange.",
                    es = "Los perfiles sellados no guardan mensajes en la cola sin conexión.",
                    fr = "Les profils scellés n'enregistrent pas de messages dans la file hors ligne.",
                )
                state = state.copy(chat = chat.copy(sendError = errMsg))
                if (isLiveVoiceTurn) onAssistantTurnFailed?.invoke(errMsg)
                return false
            }
            val item = ProfileQueuedItem(
                submissionId = submissionId,
                profileRef = ref,
                sessionId = session,
                text = clean,
                createdAtMs = clock(),
                status = "queued",
                baseUpperBound = chat.window?.upperBound,
                baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
                attachments = emptyList(),
            )
            if (isLiveVoiceTurn) activeVoiceTurnSubmissionId = submissionId
            enqueueOutboxChecked(
                item = item,
                key = chat.key,
                opening = opening,
                clearDraftIfMatches = clearComposerDraftIfMatches,
                clearAttachmentIds = emptySet(),
                behindActive = false,
                isLiveVoiceTurn = isLiveVoiceTurn,
                onOutboxPersistResult = onOutboxPersistResult,
            )
            return true
        }
        if (chat.pendingSubmissionId != null) {
            if (isLiveVoiceTurn) return false
            if (isPrivateProfile) {
                val errMsg = localizedNotice(
                    pl = "Poczekaj na zakończenie bieżącej wysyłki w Trybie Zamkniętym.",
                    en = "Wait for the current submission to finish in Sealed mode.",
                    de = "Warte, bis der aktuelle Versand im versiegelten Modus abgeschlossen ist.",
                    es = "Espera a que termine el envío actual en modo sellado.",
                    fr = "Attendez la fin de l'envoi en cours en mode scellé.",
                )
                state = state.copy(chat = chat.copy(sendError = errMsg))
                if (isLiveVoiceTurn) onAssistantTurnFailed?.invoke(errMsg)
                return false
            }
            if (outboxPersistence == null) return false
            val item = ProfileQueuedItem(
                submissionId = submissionId,
                profileRef = ref,
                sessionId = session,
                text = clean,
                createdAtMs = clock(),
                status = "queued",
                baseUpperBound = chat.window.upperBound,
                baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
                attachments = emptyList(),
            )
            if (isLiveVoiceTurn) activeVoiceTurnSubmissionId = submissionId
            enqueueOutboxChecked(
                item = item,
                key = chat.key,
                opening = opening,
                clearDraftIfMatches = clearComposerDraftIfMatches,
                clearAttachmentIds = emptySet(),
                behindActive = true,
                isLiveVoiceTurn = isLiveVoiceTurn,
                onOutboxPersistResult = onOutboxPersistResult,
            )
            return true
        }
        val item = ProfileQueuedItem(
            submissionId = submissionId,
            profileRef = ref,
            sessionId = session,
            text = clean,
            createdAtMs = clock(),
            status = "sending",
            baseUpperBound = chat.window.upperBound,
            baseLastMessageId = ProfileOutboxJson.lastMessageKey(chat.window),
            attachments = emptyList(),
        )
        if (isLiveVoiceTurn) activeVoiceTurnSubmissionId = submissionId
        dispatchQueuedItem(
            item = item,
            key = chat.key,
            opening = opening,
            fromComposer = clearComposerDraftIfMatches != null,
            originalComposerDraft = clearComposerDraftIfMatches,
            originalAttachmentIds = emptySet(),
            onOutboxPersistResult = onOutboxPersistResult,
        )
        return true
    }

    private fun dispatchQueuedItem(
        item: ProfileQueuedItem,
        key: ProfileConversationKey,
        opening: Long,
        fromComposer: Boolean = false,
        originalComposerDraft: String? = null,
        originalAttachmentIds: Set<String> = emptySet(),
        expectedVisibleHead: String? = null,
        expectedQueued: ProfileQueuedItem? = null,
        onOutboxPersistResult: ((Boolean) -> Unit)? = null,
    ) {
        val pc = key.pc
        val ref = item.profileRef
        val session = item.sessionId
        val submissionId = item.submissionId
        val useOutbox = outboxPersistence != null && ref !in privateProfilesProvider()
        if (expectedQueued != null && !useOutbox) return
        sendJob?.cancel()
        pollJob?.cancel()
        activeSendSubmissionId = submissionId
        state = state.copy(chat = state.chat?.copy(sending = true, sendError = null, sendStatus = "sending"))
        fun current() = state.enabled && authority() == pc && state.chat?.key == key && state.chat?.opening == opening
        fun clearMatchingComposer() {
            val liveChat = state.chat ?: return
            if (!state.enabled || liveChat.key != key || liveChat.opening != opening) return
            val clearDraft = fromComposer && (originalComposerDraft == null || liveChat.draft == originalComposerDraft)
            val currentAtts = liveChat.effectiveAttachments
            val remainingAtts = if (originalAttachmentIds.isNotEmpty()) {
                currentAtts.filterNot { it.artifactId in originalAttachmentIds }
            } else currentAtts
            val clearAtt = remainingAtts.size != currentAtts.size
            if (clearDraft) {
                cacheHelper.clearDraft(ref, session)
                flushDraftSaveNow()
            }
            if (clearDraft || clearAtt) {
                state = state.copy(chat = liveChat.copy(
                    draft = if (clearDraft) "" else liveChat.draft,
                    draftEvictedNotice = if (clearDraft) null else liveChat.draftEvictedNotice,
                    pendingAttachment = if (clearAtt) remainingAtts.firstOrNull() else liveChat.pendingAttachment,
                    pendingAttachments = if (clearAtt) remainingAtts else liveChat.pendingAttachments,
                ))
            }
        }
        suspend fun persistOutboxFallbackQueued(fallbackErrMsg: String, retryNotBeforeMs: Long? = null) {
            val persisted = withContext(kotlinx.coroutines.NonCancellable) {
                mutateOutboxPersisted { baseList ->
                    val queuedItem = item.copy(status = "queued", error = null, errorCode = null,
                        errorParam = null, retryNotBeforeMs = retryNotBeforeMs)
                    baseList.map { if (it.submissionId == submissionId && it.status == "sending") queuedItem else it }
                }
            }
            if (persisted && retryNotBeforeMs != null && !current()) scheduleOutboxRetry(pc)
            if (!current()) return
            if (!persisted) {
                val diskErr = "Nie udało się zapisać wiadomości w kolejce offline na dysku — spróbuj ponownie."
                state = state.copy(chat = state.chat?.copy(
                    sending = false,
                    pendingSubmissionId = null,
                    sendStatus = null,
                    sendError = diskErr,
                ))
                failActiveVoiceTurnIfMatching(submissionId, diskErr)
                return
            }
            clearMatchingComposer()
            state = state.copy(chat = state.chat?.copy(
                sending = false,
                pendingSubmissionId = null,
                sendStatus = null,
                sendError = fallbackErrMsg,
            ))
            failActiveVoiceTurnIfMatching(submissionId, fallbackErrMsg)
        }
        sendJob = scope.launch {
            var submittedOverWire = false
            try {
                if (useOutbox) {
                    var reserved = false
                    var full = false
                    val persisted = mutateOutboxPersisted { baseList ->
                        // A pending delete or another dispatcher can win while we wait for the outbox lock.
                        val existing = baseList.firstOrNull { it.submissionId == submissionId }
                        val head = baseList.firstOrNull { it.profileRef == ref && it.sessionId == session }
                        if (existing != expectedQueued || ref in privateProfilesProvider() ||
                            (expectedQueued?.status == "queued" && head != expectedQueued)) return@mutateOutboxPersisted baseList
                        if (existing == null && !OutboxLimits.canAdd(baseList, item)) {
                            full = true
                            return@mutateOutboxPersisted baseList
                        }
                        val sendingItem = item.copy(status = "sending", error = null, errorCode = null,
                            errorParam = null, retryNotBeforeMs = null)
                        reserved = true
                        if (existing == null) baseList + sendingItem
                        else baseList.map { if (it == existing) sendingItem else it }
                    }
                    if (!reserved) {
                        val error = if (full) outboxFullMessage() else null
                        if (current()) state = state.copy(chat = state.chat?.copy(
                            sending = false, sendStatus = null, sendError = error,
                        ))
                        if (error != null) failActiveVoiceTurnIfMatching(submissionId, error)
                        onOutboxPersistResult?.invoke(false)
                        return@launch
                    }
                    if (!persisted) {
                        val diskErr = localizedNotice(
                            pl = "Nie udało się zapisać stanu kolejki na dysku — wiadomość nie została wysłana.",
                            en = "Failed to save queue state to disk — message was not sent.",
                            de = "Warteschlangenstatus konnte nicht gespeichert werden — Nachricht nicht gesendet.",
                            es = "No se pudo guardar el estado de la cola en disco — mensaje no enviado.",
                            fr = "Impossible d'enregistrer l'état de la file sur le disque — message non envoyé.",
                        )
                        if (expectedQueued != null) {
                            val reverted = state.queued.map {
                                if (it.submissionId == submissionId) {
                                    it.copy(
                                        status = expectedQueued.status,
                                        error = OutboxErrorCodes.format(OutboxErrorCodes.DISK_WRITE_ERROR, null),
                                        errorCode = OutboxErrorCodes.DISK_WRITE_ERROR,
                                        errorParam = null,
                                    )
                                } else it
                            }
                            state = state.copy(
                                queued = reverted,
                                chat = if (current()) state.chat?.copy(sending = false, sendStatus = null, sendError = diskErr) else state.chat,
                            )
                        } else if (current()) {
                            state = state.copy(chat = state.chat?.copy(sending = false, sendStatus = null, sendError = diskErr))
                        }
                        failActiveVoiceTurnIfMatching(submissionId, diskErr)
                        onOutboxPersistResult?.invoke(false)
                        return@launch
                    }
                    onOutboxPersistResult?.invoke(true)
                }
                val verified = proof(::current)
                if (verified == null) {
                    if (useOutbox && state.catalogUnavailable) {
                        persistOutboxFallbackQueued("Zapisano w kolejce offline — wyśle się automatycznie po powrocie połączenia.")
                    } else if (current()) {
                        val errMsg = "Brak połączenia z komputerem — w Trybie Zamkniętym wiadomość nie jest zapisywana w kolejce."
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = null, sendStatus = null,
                            sendError = errMsg))
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                    }
                    return@launch
                }
                if (useOutbox && state.queued.none { it.submissionId == submissionId }) {
                    if (current()) {
                        state = state.copy(chat = state.chat?.copy(sending = false, sendStatus = null))
                    }
                    return@launch
                }
                if (verified.catalog.none { it.ref == ref }) {
                    failActiveVoiceTurnIfMatching(submissionId, "Profil rozmowy nie jest już dostępny na PC.")
                    missingChat(::current, ref)
                    return@launch
                }
                if (!verified.writesEnabled) {
                    if (current()) {
                        val errMsg = "Komputer nie udostępnia jeszcze wysyłki wieloprofilowej."
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    if (list.any { it.submissionId == submissionId }) {
                                        list.map {
                                            if (it.submissionId == submissionId) {
                                                it.copy(
                                                    status = "failed",
                                                    error = OutboxErrorCodes.format(OutboxErrorCodes.WRITES_DISABLED, null),
                                                    errorCode = OutboxErrorCodes.WRITES_DISABLED,
                                                    errorParam = null,
                                                )
                                            } else it
                                        }
                                    } else {
                                        list
                                    }
                                }
                            }
                        }
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        state = state.copy(writesEnabled = false,
                            chat = state.chat?.copy(sending = false, pendingSubmissionId = null, sendStatus = null,
                                sendError = errMsg))
                    }
                    return@launch
                }
                val res = source.submitGuarded(
                    ref = ref,
                    session = session,
                    submissionId = submissionId,
                    text = item.text,
                    attachments = item.attachments,
                    expectedVisibleHead = expectedVisibleHead,
                    onWireStart = { submittedOverWire = true },
                )
                if (!current()) {
                    if (useOutbox) settleBackgroundSubmission(submissionId, res)
                    return@launch
                }
                val status = res.optString("status")
                val outcome = res.optString("outcome")
                // Without persistence the direct voice draft is the only recoverable copy.
                if (!useOutbox && (status in setOf("queued", "admitted", "accepted", "running", "started") ||
                    (status == "terminal" && outcome == "completed"))) {
                    onOutboxPersistResult?.invoke(true)
                }
                when (status) {
                    "queued", "admitted", "accepted", "running", "started" -> {
                        if (useOutbox) {
                            settleOutboxReceipt(submissionId)
                        }
                        if (!current()) return@launch
                        clearMatchingComposer()
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = submissionId,
                            sendStatus = if (status == "started") "running" else status, sendError = null,
                            executionState = if (status in setOf("running", "started")) "running" else state.chat?.executionState ?: "idle"))
                        pollReceiptAndHistory(key, opening, submissionId)
                    }
                    "terminal" -> {
                        if (useOutbox) {
                            settleOutboxReceipt(submissionId, outcome) {
                                val currentIds = state.chat?.effectiveAttachments?.mapTo(mutableSetOf()) { it.artifactId }.orEmpty()
                                current() && fromComposer && originalComposerDraft != null &&
                                    state.chat?.draft == originalComposerDraft &&
                                    (originalAttachmentIds.isEmpty() || originalAttachmentIds.all { it in currentIds })
                            }
                        }
                        if (!current()) return@launch
                        // A rejected command was never accepted. Keep the user's editable text and attachment.
                        if (outcome != "rejected") clearMatchingComposer()
                        val err = terminalOutcomeError(outcome)
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = null,
                            sendStatus = null, sendError = err, executionState = "idle"))
                        val refreshed = refreshChatWindowQuietly(key, opening)
                        if (current()) {
                            settleTerminalSubmission(key, opening, submissionId, err, refreshed, res)
                        }
                    }
                    else -> {
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    list.map {
                                        if (it.submissionId == submissionId) {
                                            it.copy(
                                                status = "unknown",
                                                error = OutboxErrorCodes.format(OutboxErrorCodes.UNKNOWN_STATUS, null),
                                                errorCode = OutboxErrorCodes.UNKNOWN_STATUS,
                                                errorParam = null,
                                            )
                                        } else it
                                    }
                                }
                            }
                        }
                        val errMsg = localizedNotice(
                            pl = "Nie udało się potwierdzić przyjęcia na PC. Użyj „Sprawdź status” zamiast wysyłać ponownie.",
                            en = "Could not confirm receipt on PC. Use \"Check status\" instead of resending.",
                            de = "Empfang auf dem PC nicht bestätigt. Nutze „Status prüfen“ statt erneut zu senden.",
                            es = "No se pudo confirmar la recepción en el PC. Usa «Comprobar estado» en lugar de reenviar.",
                            fr = "Impossible de confirmer la réception sur le PC. Utilisez « Vérifier l'état » au lieu de renvoyer.",
                        )
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        if (fromComposer) {
                            unknownDraftForSubmission = submissionId to (originalComposerDraft ?: item.text)
                        }
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = submissionId, sendStatus = "unknown",
                            sendError = errMsg))
                    }
                }
            } catch (c: CancellationException) {
                if (useOutbox) {
                    withContext(kotlinx.coroutines.NonCancellable) {
                        if (submittedOverWire) {
                            val saved = mutateOutboxPersisted { list ->
                                list.map {
                                    if (it.submissionId == submissionId && it.status == "sending") it.copy(status = "unknown",
                                        error = OutboxErrorCodes.format(OutboxErrorCodes.UNKNOWN_STATUS, null),
                                        errorCode = OutboxErrorCodes.UNKNOWN_STATUS) else it
                                }
                            }
                            if (!saved) state = state.copy(queued = state.queued.map {
                                if (it.submissionId == submissionId && it.status == "sending") it.copy(status = "unknown") else it
                            })
                            val chat = state.chat
                            if (chat?.key == key && chat.opening == opening &&
                                (chat.pendingSubmissionId == null || chat.pendingSubmissionId == submissionId) &&
                                state.queued.any { it.submissionId == submissionId && it.status == "unknown" }) {
                                clearMatchingComposer()
                                state = state.copy(chat = state.chat?.copy(
                                    sending = false, pendingSubmissionId = submissionId, sendStatus = "unknown",
                                ))
                            }
                        } else {
                            mutateOutboxPersisted { list ->
                                list.map {
                                    if (it.submissionId == submissionId && it.status == "sending") it.copy(status = "queued", error = null) else it
                                }
                            }
                        }
                    }
                    if (!submittedOverWire && state.catalogUnavailable && current()) {
                        clearMatchingComposer()
                        state = state.copy(chat = state.chat?.copy(
                            sending = false,
                            pendingSubmissionId = null,
                            sendStatus = null,
                            sendError = "Zapisano w kolejce offline — wyśle się automatycznie po powrocie połączenia.",
                        ))
                    }
                }
                throw c
            } catch (failure: HttpFailure) {
                if (!useOutbox && !current()) return@launch
                val code = failure.code
                val detailCode = failure.detail?.optString("code")
                when {
                    code == 409 && detailCode == "HISTORY_CHANGED_CONFLICT" -> {
                        val errMsg = OutboxErrorCodes.format(OutboxErrorCodes.CONFLICT_CHANGED, null)!!
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    list.map {
                                        if (it.submissionId == submissionId) {
                                            it.copy(
                                                status = "conflict_changed",
                                                error = OutboxErrorCodes.format(OutboxErrorCodes.CONFLICT_CHANGED, null),
                                                errorCode = OutboxErrorCodes.CONFLICT_CHANGED,
                                                errorParam = null,
                                            )
                                        } else it
                                    }
                                }
                            }
                        }
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = null, sendStatus = null,
                            sendError = errMsg))
                    }
                    code == 404 && detailCode == OutboxErrorCodes.ATTACHMENT_EXPIRED && item.attachments.isNotEmpty() -> {
                        val error = OutboxErrorCodes.format(OutboxErrorCodes.ATTACHMENT_EXPIRED, null)
                        if (useOutbox) {
                            val saved = withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    list.map { if (it.submissionId == submissionId) it.withExpiredAttachment() else it }
                                }
                            }
                            if (saved && current()) clearMatchingComposer()
                        }
                        if (current()) {
                            val remainingAtts = state.chat?.effectiveAttachments.orEmpty()
                                .filterNot { it.artifactId in originalAttachmentIds }
                            state = state.copy(chat = state.chat?.copy(
                                sending = false, pendingSubmissionId = null, sendStatus = null, sendError = error,
                                pendingAttachment = remainingAtts.firstOrNull(),
                                pendingAttachments = remainingAtts,
                            ))
                        }
                    }
                    failure.isQueueRefusal() || (code == 503 && detailCode == "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE") -> {
                        val errMsg = if (!useOutbox) localizedNotice(
                            pl = "Nie wysłano wiadomości. Po odzyskaniu połączenia ponów wysyłkę ręcznie.",
                            en = "Message not sent. Retry manually when connected.",
                            de = "Nachricht nicht gesendet. Versuche es nach dem Verbinden erneut.",
                            es = "Mensaje no enviado. Vuelve a intentarlo manualmente al recuperar la conexión.",
                            fr = "Message non envoyé. Réessayez manuellement après la reconnexion.",
                        ) else localizedNotice(
                            pl = "Hermes Desktop chwilowo niedostępny — wiadomość pozostała w kolejce do ponowienia.",
                            en = "Hermes Desktop temporarily unavailable — message stayed in queue to retry.",
                            de = "Hermes Desktop vorübergehend nicht erreichbar — Nachricht bleibt in der Warteschlange.",
                            es = "Hermes Desktop no disponible temporalmente — el mensaje permanece en cola.",
                            fr = "Hermes Desktop temporairement indisponible — le message reste en file d'attente.",
                        )
                        if (useOutbox) {
                            if (current()) {
                                persistOutboxFallbackQueued(errMsg, retryDeadline(failure))
                            } else {
                                withContext(kotlinx.coroutines.NonCancellable) {
                                    mutateOutboxPersisted { list ->
                                        list.map {
                                            if (it.submissionId == submissionId && it.status == "sending") {
                                                it.copy(status = "queued", error = null, errorCode = null, errorParam = null, retryNotBeforeMs = retryDeadline(failure))
                                            } else it
                                        }
                                    }
                                }
                            }
                        } else if (current()) {
                            state = state.copy(chat = state.chat?.copy(
                                sending = false, pendingSubmissionId = null, sendStatus = null,
                                sendError = errMsg))
                            failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        }
                    }
                    code == 409 && detailCode == "BLOCKED_PROFILE_METHOD" -> {
                        val errMsg = OutboxErrorCodes.format(OutboxErrorCodes.WRITES_DISABLED, null)!!
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    list.map {
                                        if (it.submissionId == submissionId) {
                                            it.copy(
                                                status = "failed",
                                                error = OutboxErrorCodes.format(OutboxErrorCodes.BLOCKED_PROFILE_METHOD, null),
                                                errorCode = OutboxErrorCodes.BLOCKED_PROFILE_METHOD,
                                                errorParam = null,
                                            )
                                        } else it
                                    }
                                }
                            }
                        }
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        state = state.copy(writesEnabled = false,
                            chat = state.chat?.copy(sending = false, pendingSubmissionId = null, sendStatus = null,
                                sendError = errMsg))
                    }
                    code == 413 -> {
                        val errMsg = OutboxErrorCodes.format(OutboxErrorCodes.PAYLOAD_TOO_LARGE, null)!!
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    if (fromComposer && expectedQueued == null) {
                                        list.filterNot { it.submissionId == submissionId }
                                    } else {
                                        list.map {
                                            if (it.submissionId == submissionId) {
                                                it.copy(
                                                    status = "failed",
                                                    error = errMsg,
                                                    errorCode = OutboxErrorCodes.PAYLOAD_TOO_LARGE,
                                                    errorParam = null,
                                                )
                                            } else it
                                        }
                                    }
                                }
                            }
                        }
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = null, sendStatus = null,
                            sendError = errMsg))
                    }
                    code in setOf(400, 403, 404, 422) -> {
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    list.map {
                                        if (it.submissionId == submissionId) {
                                            it.copy(
                                                status = "failed",
                                                error = OutboxErrorCodes.format(OutboxErrorCodes.REJECTED_HTTP, code.toString()),
                                                errorCode = OutboxErrorCodes.REJECTED_HTTP,
                                                errorParam = code.toString(),
                                            )
                                        } else it
                                    }
                                }
                            }
                        }
                        val errMsg = if (useOutbox) {
                            localizedNotice(
                                pl = "Nie udało się wysłać wiadomości (HTTP $code). Treść zachowano w kolejce.",
                                en = "Failed to send message (HTTP $code). Text kept in queue.",
                                de = "Nachricht konnte nicht gesendet werden (HTTP $code). Text bleibt in der Warteschlange.",
                                es = "No se pudo enviar el mensaje (HTTP $code). Texto conservado en cola.",
                                fr = "Échec de l'envoi du message (HTTP $code). Texte conservé dans la file.",
                            )
                        } else {
                            localizedNotice(
                                pl = "Nie udało się wysłać wiadomości (HTTP $code).",
                                en = "Failed to send message (HTTP $code).",
                                de = "Nachricht konnte nicht gesendet werden (HTTP $code).",
                                es = "No se pudo enviar el mensaje (HTTP $code).",
                                fr = "Échec de l'envoi du message (HTTP $code).",
                            )
                        }
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = null, sendStatus = null,
                            sendError = errMsg))
                    }
                    else -> {
                        if (useOutbox) {
                            withContext(kotlinx.coroutines.NonCancellable) {
                                mutateOutboxPersisted { list ->
                                    list.map {
                                        if (it.submissionId == submissionId) {
                                            it.copy(
                                                status = "unknown",
                                                error = OutboxErrorCodes.format(OutboxErrorCodes.HTTP_ERROR, code.toString()),
                                                errorCode = OutboxErrorCodes.HTTP_ERROR,
                                                errorParam = code.toString(),
                                            )
                                        } else it
                                    }
                                }
                            }
                        }
                        val errMsg = localizedNotice(
                            pl = "Brak potwierdzenia wysyłki. Sprawdź status zamiast wysyłać ponownie.",
                            en = "Delivery unconfirmed. Check status instead of resending.",
                            de = "Zustellung nicht bestätigt. Status prüfen statt erneut senden.",
                            es = "Envío sin confirmar. Comprueba el estado en lugar de reenviar.",
                            fr = "Envoi non confirmé. Vérifiez l'état au lieu de renvoyer.",
                        )
                        failActiveVoiceTurnIfMatching(submissionId, errMsg)
                        if (!current()) return@launch
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = submissionId, sendStatus = "unknown",
                            sendError = errMsg))
                    }
                }
            } catch (_: Exception) {
                if (!useOutbox && !current()) return@launch
                if (submittedOverWire) {
                    // Fail-closed after POST /submit started: never revert to auto-flush "queued".
                    if (useOutbox) {
                        withContext(kotlinx.coroutines.NonCancellable) {
                            mutateOutboxPersisted { list ->
                                list.map {
                                    if (it.submissionId == submissionId) {
                                        it.copy(
                                            status = "unknown",
                                            error = OutboxErrorCodes.format(OutboxErrorCodes.UNKNOWN_TRANSPORT, null),
                                            errorCode = OutboxErrorCodes.UNKNOWN_TRANSPORT,
                                            errorParam = null,
                                        )
                                    } else it
                                }
                            }
                        }
                    }
                    val errMsg = localizedNotice(
                        pl = "Brak potwierdzenia wysyłki. Sprawdź status zamiast wysyłać ponownie.",
                        en = "Delivery unconfirmed. Check status instead of resending.",
                        de = "Zustellung nicht bestätigt. Status prüfen statt erneut senden.",
                        es = "Envío sin confirmar. Comprueba el estado en lugar de reenviar.",
                        fr = "Envoi non confirmé. Vérifiez l'état au lieu de renvoyer.",
                    )
                    failActiveVoiceTurnIfMatching(submissionId, errMsg)
                    if (!current()) return@launch
                    if (fromComposer && !useOutbox) {
                        unknownDraftForSubmission = submissionId to (originalComposerDraft ?: item.text)
                    }
                    if (fromComposer && useOutbox) {
                        clearMatchingComposer()
                    }
                    state = state.copy(chat = state.chat?.copy(
                        sending = false, pendingSubmissionId = submissionId, sendStatus = "unknown",
                        sendError = errMsg))
                } else if (useOutbox) {
                    if (current()) {
                        persistOutboxFallbackQueued("Zapisano w kolejce offline — wyśle się automatycznie po powrocie połączenia.")
                    } else {
                        withContext(kotlinx.coroutines.NonCancellable) {
                            mutateOutboxPersisted { list ->
                                list.map {
                                    if (it.submissionId == submissionId && it.status == "sending") {
                                        it.copy(status = "queued", error = null, errorCode = null, errorParam = null)
                                    } else it
                                }
                            }
                        }
                    }
                } else if (current()) {
                    if (fromComposer) {
                        unknownDraftForSubmission = submissionId to (originalComposerDraft ?: item.text)
                    }
                    val errMsg = unconfirmedReceipt()
                    state = state.copy(chat = state.chat?.copy(
                        sending = false, pendingSubmissionId = submissionId, sendStatus = "unknown",
                        sendError = errMsg))
                    failActiveVoiceTurnIfMatching(submissionId, errMsg)
                }
            } finally {
                if (activeSendSubmissionId == submissionId) {
                    activeSendSubmissionId = null
                }
            }
        }
    }

    private suspend fun settleTerminalSubmission(
        key: ProfileConversationKey,
        opening: Long,
        submissionId: String,
        err: String?,
        refreshed: Boolean,
        receipt: JSONObject,
        refreshControls: Boolean = false,
    ) {
        if (err != null || refreshed) {
            notifyAssistantTurnSettled(submissionId, err, receipt)
        } else if (activeVoiceTurnSubmissionId == submissionId) {
            activeVoiceTurnSubmissionId = null
            onAssistantTurnFailed?.invoke("Nie udało się odświeżyć nowej odpowiedzi asystenta.")
        }
        if (refreshControls) {
            refreshSessionControlsQuietly(key, opening)
            if (!state.enabled || authority() != key.pc || state.chat?.key != key || state.chat?.opening != opening) return
        }
        // Keep terminal rejection/failure/interruption visible and avoid auto-flushing follow-up items across all terminal paths.
        if (err == null && refreshed) {
            state.chat?.window?.let { tryAutoFlushForCurrentChat(key, opening, it) }
        }
    }

    private suspend fun tryAutoFlushForCurrentChat(key: ProfileConversationKey, opening: Long, latestWindow: MobileViewWindow) {
        if (outboxPersistence == null || !state.writesEnabled || state.catalogUnavailable) return
        if ((key.profileRef to key.sessionId) in activeBgFlushKeys) return
        val items = state.queuedFor(key.profileRef, key.sessionId)
        if (items.isEmpty()) return
        // Head-of-line safety: never skip past an unresolved ("unknown", "sending", "conflict_changed", "failed") item.
        val next = items.first()
        if (next.status != "queued" || (next.retryNotBeforeMs ?: 0L) > clock()) return
        if (next.expired(clock())) {
            mutateQueuedHead(key.pc, next, opening) { list ->
                list.map { if (it.submissionId == next.submissionId) it.withExpiredAttachment() else it }
            }
            return
        }
        val continuity = ProfileOutboxJson.checkConversationContinuity(
            next.baseUpperBound,
            next.baseLastMessageId,
            latestWindow,
        )
        if (continuity != ConversationContinuity.UNCHANGED) {
            // PRD §4.4 / R15-55: stop auto-flush and require explicit user decision with truthful cause.
            val errCode = if (continuity == ConversationContinuity.UNVERIFIED) {
                OutboxErrorCodes.CONFLICT_UNVERIFIED
            } else {
                OutboxErrorCodes.CONFLICT_CHANGED
            }
            val errText = OutboxErrorCodes.format(errCode, null)
            mutateQueuedHead(key.pc, next, opening) { list ->
                list.map {
                    if (it.profileRef == key.profileRef && it.sessionId == key.sessionId && it.status == "queued") {
                        it.copy(
                            status = "conflict_changed",
                            error = errText,
                            errorCode = errCode,
                            errorParam = null,
                        )
                    } else it
                }
            }
            return
        }
        val chat = state.chat ?: return
        if (chat.sending || chat.pendingSubmissionId != null) return
        val expectedVh = next.baseLastMessageId?.takeIf { it.startsWith("vhead:") }?.removePrefix("vhead:")
        dispatchQueuedItem(
            item = next,
            expectedQueued = next,
            key = key,
            opening = opening,
            fromComposer = false,
            expectedVisibleHead = expectedVh,
        )
    }

    fun checkQueuedReceipt(submissionId: String) {
        val chat = state.chat ?: return
        if (!state.enabled || authority() != chat.key.pc || chat.sending ||
            (chat.pendingSubmissionId != null && chat.sendStatus != "unknown")) return
        val matching = state.queuedFor(chat.key.profileRef, chat.key.sessionId)
            .any { it.submissionId == submissionId && it.status == "unknown" }
        if (!matching) return
        state = state.copy(chat = chat.copy(pendingSubmissionId = submissionId, sendStatus = "unknown"))
        checkPendingReceipt()
    }

    fun checkPendingReceipt() {
        val chat = state.chat ?: return
        val subId = chat.pendingSubmissionId ?: return
        val pc = chat.key.pc
        if (!state.enabled || authority() != pc || chat.sending) return
        val opening = chat.opening
        sendJob?.cancel()
        pollJob?.cancel()
        state = state.copy(chat = chat.copy(sending = true, sendError = null))
        fun current() = state.enabled && authority() == pc && state.chat?.key == chat.key && state.chat?.opening == opening
        sendJob = scope.launch {
            try {
                val res = source.receipt(chat.key.profileRef, subId)
                if (!current()) return@launch
                val status = res.optString("status")
                val outcome = res.optString("outcome")
                when (status) {
                    "queued", "admitted", "accepted", "running", "started" -> {
                        if (outboxPersistence != null) {
                            settleOutboxReceipt(subId)
                            if (!current()) return@launch
                        }
                        val clearDraft = unknownDraftForSubmission?.let { (sid, txt) ->
                            sid == subId && state.chat?.draft == txt
                        } == true
                        if (unknownDraftForSubmission?.first == subId) unknownDraftForSubmission = null
                        if (clearDraft) {
                            cacheHelper.clearDraft(chat.key.profileRef, chat.key.sessionId)
                            flushDraftSaveNow()
                        }
                        state = state.copy(chat = state.chat?.copy(
                            draft = if (clearDraft) "" else state.chat?.draft.orEmpty(),
                            voiceDraft = state.chat?.voiceDraft?.takeUnless { it.directSubmissionId == subId },
                            sending = false, pendingSubmissionId = subId,
                            sendStatus = if (status == "started") "running" else status, sendError = null,
                            executionState = if (status in setOf("running", "started")) "running" else state.chat?.executionState ?: "idle"))
                        pollReceiptAndHistory(chat.key, opening, subId)
                    }
                    "terminal" -> {
                        if (outboxPersistence != null) {
                            settleOutboxReceipt(subId, outcome) { item ->
                                current() && unknownDraftForSubmission?.let { (sid, txt) ->
                                    sid == subId && state.chat?.draft == txt
                                } == true && item.attachments.all { it == state.chat?.pendingAttachment?.artifactId }
                            }
                            if (!current()) return@launch
                        }
                        val clearDraft = outcome != "rejected" && unknownDraftForSubmission?.let { (sid, txt) ->
                            sid == subId && state.chat?.draft == txt
                        } == true
                        if (unknownDraftForSubmission?.first == subId) unknownDraftForSubmission = null
                        if (clearDraft) {
                            cacheHelper.clearDraft(chat.key.profileRef, chat.key.sessionId)
                            flushDraftSaveNow()
                        }
                        val err = terminalOutcomeError(outcome)
                        state = state.copy(chat = state.chat?.copy(
                            draft = if (clearDraft) "" else state.chat?.draft.orEmpty(),
                            voiceDraft = state.chat?.voiceDraft?.takeUnless {
                                outcome == "completed" && it.directSubmissionId == subId
                            },
                            sending = false, pendingSubmissionId = null,
                            sendStatus = null, sendError = err, executionState = "idle"))
                        val refreshed = refreshChatWindowQuietly(chat.key, opening)
                        if (current()) {
                            settleTerminalSubmission(chat.key, opening, subId, err, refreshed, res)
                        }
                    }
                    else -> {
                        state = state.copy(chat = state.chat?.copy(
                            sending = false, pendingSubmissionId = subId, sendStatus = "unknown",
                            sendError = unknownReceipt()))
                    }
                }
            } catch (c: CancellationException) {
                throw c
            } catch (failure: HttpFailure) {
                if (!current()) return@launch
                if (failure.code == 404) {
                    state = state.copy(chat = state.chat?.copy(
                        sending = false, pendingSubmissionId = subId, sendStatus = "unknown",
                        sendError = unconfirmedReceipt() + " (404)"))
                } else {
                    state = state.copy(chat = state.chat?.copy(
                        sending = false, sendError = unknownReceipt()))
                }
            } catch (_: Exception) {
                if (!current()) return@launch
                state = state.copy(chat = state.chat?.copy(
                    sending = false, sendError = unknownReceipt()))
            }
        }
    }

    /** A terminal receipt describes one submission, while /requests describes the current execution. */
    private fun finishPolledSubmission(
        submissionId: String, error: String?, generation: Long, executionConfirmed: Boolean,
    ): Boolean {
        val chat = state.chat ?: return false
        if (chat.pendingSubmissionId != submissionId) return false
        val settled = chat.copy(pendingSubmissionId = null, sendStatus = null, sendError = error, steerNotice = null)
        state = state.copy(chat = if (executionConfirmed || chat.executionGeneration > generation) settled
            else settled.copy(executionState = "idle", activeTool = null, executionStage = null, streamingText = null, liveOperations = emptyList()))
        return true
    }

    private fun pollReceiptAndHistory(key: ProfileConversationKey, opening: Long, submissionId: String) {
        pollJob?.cancel()
        fun current() = state.enabled && authority() == key.pc && state.chat?.key == key && state.chat?.opening == opening
        val initialRowCount = state.chat?.window?.rows?.size ?: 0
        pollJob = scope.launch {
            repeat(120) { tick ->
                val pause = if (tick < 40) minOf(pollIntervalMs, 900L) else minOf(pollIntervalMs * 2, 2_500L)
                delay(pause)
                if (!current()) return@launch
                val rec = try { source.receipt(key.profileRef, submissionId) }
                catch (c: CancellationException) { throw c }
                catch (_: Exception) { null }
                if (!current()) return@launch
                if (rec != null) {
                    val status = rec.optString("status")
                    val outcome = rec.optString("outcome")
                    if (status == "terminal") {
                        val generation = rec.optLong("execution_generation", state.chat?.executionGeneration ?: 0L)
                        val refreshed1 = refreshChatWindowQuietly(key, opening)
                        val executionConfirmed = refreshChatRequestsQuietly(key, opening)
                        if (!current()) return@launch
                        val afterCount = state.chat?.window?.rows?.size ?: 0
                        val voiceWitnessMissing = activeVoiceTurnSubmissionId == submissionId && run {
                            val w = rec.optJSONObject("persisted_turn")?.opt("final_assistant_row_id")
                            val id = if (MobileViewPages.integer(w) && (w as Number).toLong() > 0L) {
                                ViewMessageId("integer", w.toString())
                            } else null
                            id != null && state.chat?.window?.rows?.none {
                                it.optString("role") == "assistant" && ViewMessageId.of(it) == id && isVisibleHumanOrAssistantRow(it)
                            } == true
                        }
                        val refreshed2 = if (afterCount <= initialRowCount || voiceWitnessMissing) {
                            // Fresh session / slow SQLite flush: one extra post-terminal refresh.
                            delay(if (voiceWitnessMissing) 600L else pollIntervalMs)
                            if (current()) refreshChatWindowQuietly(key, opening) else false
                        } else {
                            false
                        }
                        if (!current()) return@launch
                        val err = terminalOutcomeError(outcome)
                        if (!finishPolledSubmission(submissionId, err, generation, executionConfirmed)) return@launch
                        settleTerminalSubmission(
                            key = key,
                            opening = opening,
                            submissionId = submissionId,
                            err = err,
                            refreshed = refreshed1 || refreshed2,
                            receipt = rec,
                            refreshControls = true,
                        )
                        return@launch
                    } else if (status in setOf("queued", "admitted", "accepted", "running", "started")) {
                        state = state.copy(chat = state.chat?.copy(
                            sendStatus = if (status == "started") "running" else status,
                            executionState = if (status in setOf("running", "started")) "running" else state.chat?.executionState ?: "idle"))
                    }
                }
                refreshChatWindowQuietly(key, opening)
                refreshChatRequestsQuietly(key, opening)
            }
            if (current() && state.chat?.pendingSubmissionId == submissionId) {
                val slowMsg = localizedNotice(
                    pl = "Oczekiwanie trwa dłużej niż zwykle — historia odświeża się automatycznie, możesz też użyć „Sprawdź status”.",
                    en = "Waiting longer than usual — history refreshes automatically, or use \"Check status\".",
                    de = "Warten dauert länger als üblich — Verlauf aktualisiert sich automatisch, oder „Status prüfen“ nutzen.",
                    es = "La espera dura más de lo habitual — el historial se actualiza automáticamente o usa «Comprobar estado».",
                    fr = "L'attente est plus longue que d'habitude — l'historique s'actualise automatiquement ou utilisez « Vérifier l'état ».",
                )
                state = state.copy(chat = state.chat?.copy(
                    sendStatus = "polling_slow",
                    sendError = slowMsg,
                ))
                failActiveVoiceTurnIfMatching(submissionId, slowMsg)
            }
        }
    }

    private suspend fun smartBackfillIfSparse(
        ref: String,
        session: String,
        viewScope: ViewReadScope,
        initialWindow: MobileViewWindow,
        initialLastPageSize: Int = initialWindow.rows.size,
        minVisibleRows: Int = MobileViewPages.LIMIT,
        minTotalRows: Int = 0,
        maxExtraPages: Int = 11,
        current: () -> Boolean,
    ): MobileViewWindow {
        var window = initialWindow
        var visibleCount = window.rows.count(::isVisibleHumanOrAssistantRow)
        var lastRawSize = initialLastPageSize
        var extraFetched = 0
        while (
            window.cursor != null &&
            extraFetched < maxExtraPages &&
            (visibleCount == 0 || (lastRawSize >= MobileViewPages.LIMIT && visibleCount < minVisibleRows) || window.rows.size < minTotalRows)
        ) {
            val nextCursor = window.cursor
            val nextRaw = try { source.history(ref, session, nextCursor) }
            catch (c: CancellationException) { throw c }
            catch (_: Exception) { break }
            if (!current()) return window
            val nextPage = try { MobileViewPages.read(nextRaw, viewScope, nextCursor) }
            catch (_: Exception) { break }
            val merged = try { MobileViewPages.prepend(window, nextPage) }
            catch (_: Exception) { break }
            lastRawSize = nextPage.sourceReturned
            visibleCount += nextPage.rows.count(::isVisibleHumanOrAssistantRow)
            window = merged
            extraFetched++
        }
        return window
    }

    private suspend fun refreshChatWindowQuietly(key: ProfileConversationKey, opening: Long): Boolean {
        // Older and Retry keep the same opening. A delayed head or backfill must not undo either action.
        val epoch = chatEpoch
        val initialWindow = state.chat?.window
        fun current() = state.enabled && authority() == key.pc && state.chat?.key == key &&
            state.chat?.opening == opening && chatEpoch == epoch && state.chat?.window === initialWindow
        val latest = try { source.history(key.profileRef, key.sessionId, null) }
        catch (c: CancellationException) { throw c }
        catch (_: Exception) { return false }
        if (!current()) return false
        val existing = state.chat ?: return false
        return try {
            val owner = requireNotNull(latest.optJSONObject("owner")?.let(MobileViewOwner::read))
            require(existing.owner == null || owner.profileId == existing.owner.profileId)
            val ownerChanged = existing.owner != null && owner != existing.owner
            val scope = ViewReadScope(ViewDisplayKey(key.sessionId, key.pc.binding, key.profileRef, owner), key.pc.generation, opening)
            val page = MobileViewPages.read(latest, scope, null)
            val priorWindow = if (ownerChanged) null else existing.window
            val sameTail = priorWindow != null &&
                priorWindow.upperBound == page.upperBound &&
                priorWindow.revision == page.revision &&
                priorWindow.rows.size >= page.rows.size &&
                priorWindow.rows.takeLast(page.rows.size).map { it.toString() } == page.rows.map { it.toString() }
            if (sameTail) {
                val updatedWindow = if (page.visibleHead != null && page.visibleHead != priorWindow.visibleHead) {
                    priorWindow.copy(visibleHead = page.visibleHead)
                } else {
                    priorWindow
                }
                if (current()) {
                    state = state.copy(chat = state.chat?.copy(
                        window = updatedWindow,
                        unavailable = false,
                        liveReady = true,
                        lastConfirmedAt = java.time.ZonedDateTime.now(),
                    ))
                    if (updatedWindow !== priorWindow) {
                        rememberConversationInCache(key, existing.title, owner, updatedWindow)
                    }
                }
                return true
            }
            var fellBackToLatest = false
            val baseWindow = if (priorWindow != null && priorWindow.rows.size > page.rows.size) {
                runCatching { MobileViewPages.refresh(priorWindow, page) }.getOrElse {
                    fellBackToLatest = true
                    MobileViewPages.latest(page)
                }
            } else {
                fellBackToLatest = true
                MobileViewPages.latest(page)
            }
            val hasCompactGroups = page.rows.any { it.optString("display_kind") == "operation_group" }
            val minVisibleQuiet = if (hasCompactGroups) 4 else MobileViewPages.LIMIT
            val window = if (fellBackToLatest && baseWindow.cursor != null &&
                (baseWindow.rows.count(::isVisibleHumanOrAssistantRow) < minVisibleQuiet || baseWindow.rows.size < minOf(priorWindow?.rows?.size ?: 0, 90))
            ) {
                smartBackfillIfSparse(
                    ref = key.profileRef,
                    session = key.sessionId,
                    viewScope = scope,
                    initialWindow = baseWindow,
                    initialLastPageSize = page.sourceReturned,
                    minVisibleRows = minVisibleQuiet,
                    minTotalRows = minOf(priorWindow?.rows?.size ?: 0, 90),
                    maxExtraPages = if (hasCompactGroups) 2 else 11,
                    current = ::current,
                )
            } else {
                baseWindow
            }
            if (!current()) return false
            state = state.copy(chat = state.chat?.copy(
                window = window,
                owner = owner,
                unavailable = false,
                liveReady = true,
                lastConfirmedAt = java.time.ZonedDateTime.now(),
            ))
            rememberConversationInCache(key, existing.title, owner, window)
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun closeLiveSocket() {
        liveSocketEpoch++
        liveSocketJob?.cancel()
        liveSocketJob = null
        liveRefreshDebounceJob?.cancel()
        liveRefreshDebounceJob = null
        val ws = liveWebSocket
        liveWebSocket = null
        runCatching { ws?.close(1000, "closed") }
        if (state.liveStreamConnected) {
            state = state.copy(liveStreamConnected = false)
        }
    }

    private fun sendLiveSubscribe(ws: okhttp3.WebSocket?, key: ProfileConversationKey?) {
        if (ws == null) return
        val payload = if (key != null) {
            JSONObject()
                .put("type", "subscribe")
                .put("profile_ref", key.profileRef)
                .put("session_id", key.sessionId)
        } else {
            JSONObject().put("type", "unsubscribe")
        }
        runCatching { ws.send(payload.toString()) }
    }

    fun bounceLiveSocket() {
        if (!enableLiveLoop || !state.enabled || state.returnToLegacy) return
        val pc = authority() ?: return
        closeLiveSocket()
        ensureLiveSocket(pc)
    }

    private fun ensureLiveSocket(pc: ProfileReadAuthority) {
        if (!enableLiveLoop || !state.enabled || state.returnToLegacy || authority() != pc) return
        if (liveSocketJob?.isActive == true) {
            sendLiveSubscribe(liveWebSocket, state.chat?.key)
            return
        }
        val myEpoch = ++liveSocketEpoch
        val backoffMs = longArrayOf(2_000L, 4_000L, 8_000L, 15_000L, 30_000L)
        liveSocketJob = scope.launch {
            var attempt = 0
            var authRefreshAttempts = 0
            var hadDisconnect = false
            while (liveSocketEpoch == myEpoch && state.enabled && !state.returnToLegacy && authority() == pc) {
                val closedSignal = kotlinx.coroutines.CompletableDeferred<Int>()
                var connectedAtMs = 0L
                var receivedDataFrame = false
                val needsCatchUpOnConnect = hadDisconnect
                val ws = source.openLiveStream(
                    onMessage = { text ->
                        scope.launch {
                            if (liveSocketEpoch == myEpoch && state.enabled && authority() == pc) {
                                if (!text.contains("\"type\":\"pong\"") && !text.contains("\"type\":\"ping\"")) {
                                    receivedDataFrame = true
                                }
                                handleLiveMessage(pc, text)
                            }
                        }
                    },
                    onConnected = {
                        scope.launch {
                            if (liveSocketEpoch == myEpoch && state.enabled && authority() == pc) {
                                connectedAtMs = clock()
                                state = state.copy(liveStreamConnected = true)
                                val activeChat = state.chat
                                sendLiveSubscribe(liveWebSocket, activeChat?.key)
                                if (activeChat != null && (needsCatchUpOnConnect || activeChat.executionState == "running" || activeChat.pendingSubmissionId != null)) {
                                    if (activeChat.window?.browsingOlder != true || activeChat.pendingSubmissionId != null) {
                                        refreshChatWindowQuietly(activeChat.key, activeChat.opening)
                                    }
                                    if (state.writesEnabled) {
                                        refreshChatRequestsQuietly(activeChat.key, activeChat.opening)
                                    }
                                }
                            }
                        }
                    },
                    onClosed = { code ->
                        closedSignal.complete(code)
                    },
                )
                if (ws == null) {
                    if (state.liveStreamConnected) state = state.copy(liveStreamConnected = false)
                    hadDisconnect = true
                    if (authRefreshAttempts < 2) {
                        when (source.refreshLiveAuth()) {
                            LiveAuthRefreshResult.REFRESHED -> {
                                authRefreshAttempts++
                                delay(500L)
                                continue
                            }
                            LiveAuthRefreshResult.TRANSIENT_ERROR -> {
                                val wait = backoffMs[attempt.coerceAtMost(backoffMs.lastIndex)]
                                attempt++
                                delay(wait)
                                continue
                            }
                            LiveAuthRefreshResult.PERMANENT_FAILURE -> return@launch
                        }
                    }
                    return@launch
                }
                liveWebSocket = ws
                val closeCode = try {
                    closedSignal.await()
                } catch (c: CancellationException) {
                    runCatching { ws.close(1000, "cancelled") }
                    throw c
                } finally {
                    if (liveWebSocket === ws) liveWebSocket = null
                }
                hadDisconnect = true
                if (liveSocketEpoch != myEpoch || !state.enabled || authority() != pc) return@launch
                if (state.liveStreamConnected) state = state.copy(liveStreamConnected = false)
                // Only reset backoff after a genuinely healthy session (L1).
                val healthySession = connectedAtMs > 0L && (receivedDataFrame || (clock() - connectedAtMs) >= 10_000L)
                if (healthySession) {
                    attempt = 0
                    authRefreshAttempts = 0
                }
                if (closeCode == 4401 || closeCode == 401 || closeCode == 403) {
                    // Token TTL (15 min) expired (4401 post-accept, or HTTP 403 pre-handshake on uvicorn, N6).
                    if (authRefreshAttempts < 2) {
                        when (source.refreshLiveAuth()) {
                            LiveAuthRefreshResult.REFRESHED -> {
                                authRefreshAttempts++
                                delay(500L)
                                continue
                            }
                            LiveAuthRefreshResult.TRANSIENT_ERROR -> {
                                // Network glitch during refresh: keep loop alive via exponential backoff (N6).
                                val wait = backoffMs[attempt.coerceAtMost(backoffMs.lastIndex)]
                                attempt++
                                delay(wait)
                                continue
                            }
                            LiveAuthRefreshResult.PERMANENT_FAILURE -> return@launch
                        }
                    }
                    return@launch
                }
                if (closeCode == 4403) return@launch
                val wait = backoffMs[attempt.coerceAtMost(backoffMs.lastIndex)]
                attempt++
                delay(wait)
            }
        }
    }

    private fun parseOperations(arr: org.json.JSONArray?, baseOffset: Int = 0): List<ChatOperationStep> {
        if (arr == null || arr.length() == 0) return emptyList()
        return (0 until arr.length()).mapNotNull { idx ->
            val o = arr.optJSONObject(idx) ?: return@mapNotNull null
            val toolName = o.optString("tool").ifBlank {
                o.optString("tool_name").ifBlank { o.optString("name") }
            }.trim()
            if (toolName.isBlank()) return@mapNotNull null
            val id = o.optString("id").ifBlank { "op-${baseOffset + idx}-$toolName" }
            val status = o.optString("status", "completed").ifBlank { "completed" }
            val argsSummary = org.hermesmobile.app.ui.screens.redactOperationText(
                o.optString("args_summary").ifBlank { o.optString("args") }.trim(),
                maxChars = 240,
            )
            val resultPreview = org.hermesmobile.app.ui.screens.redactOperationText(
                o.optString("result_preview").ifBlank { o.optString("result") }.trim(),
                maxChars = 800,
            )
            val rawTs = listOfNotNull(
                o.opt("timestamp")?.takeIf { it != JSONObject.NULL && it.toString().isNotBlank() && it.toString() != "null" },
                o.opt("started_at")?.takeIf { it != JSONObject.NULL && it.toString().isNotBlank() && it.toString() != "null" },
                o.opt("finished_at")?.takeIf { it != JSONObject.NULL && it.toString().isNotBlank() && it.toString() != "null" },
            ).firstOrNull()
            val timestamp = rawTs?.let { raw ->
                org.hermesmobile.app.ui.ChatTimelineFormatting.parseInstant(raw)?.let {
                    org.hermesmobile.app.ui.ChatTimelineFormatting.formatTimeHms(it)
                } ?: raw.toString().takeIf { it.isNotBlank() && it != "null" }
            }
            val durationLabel = org.hermesmobile.app.ui.ChatTimelineFormatting.formatDurationShort(
                o.opt("started_at")?.takeIf { it != JSONObject.NULL },
                o.opt("finished_at")?.takeIf { it != JSONObject.NULL },
            )
            ChatOperationStep(
                id = id,
                toolName = toolName,
                argsSummary = argsSummary.takeIf { it.isNotBlank() },
                status = status,
                resultPreview = resultPreview.takeIf { it.isNotBlank() },
                timestamp = timestamp,
                durationLabel = durationLabel,
            )
        }
    }

    fun loadOperationGroup(
        groupKey: String,
        fromRowId: String,
        toRowId: String,
        append: Boolean = false,
    ) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || authority() != pc || state.returnToLegacy) return
        if (groupKey.isBlank() || fromRowId.isBlank() || toRowId.isBlank()) return
        val existing = chat.operationGroups[groupKey]
        if (existing?.loading == true) return
        if (!append && existing != null && (existing.steps.isNotEmpty() || existing.loadedOnce) && existing.error == null) return
        val offset = if (append && existing != null) existing.nextOffset else 0
        val key = chat.key
        val opening = chat.opening
        val nextMap = chat.operationGroups.toMutableMap()
        nextMap[groupKey] = (existing ?: OperationGroupState()).copy(loading = true, error = null)
        state = state.copy(chat = chat.copy(operationGroups = nextMap))
        operationGroupJobs.remove(groupKey)?.cancel()
        lateinit var job: Job
        job = scope.launch {
            fun current() = state.enabled && authority() == pc && state.chat?.key == key && state.chat?.opening == opening
            try {
                val raw = source.sessionOperations(
                    ref = key.profileRef,
                    sessionId = key.sessionId,
                    fromRowId = fromRowId,
                    toRowId = toRowId,
                    offset = offset,
                    limit = 30,
                )
                if (!current()) return@launch
                val rawArr = raw.optJSONArray("operations")
                val rawCount = rawArr?.length() ?: 0
                val fetched = if (rawCount >= 15) {
                    withContext(Dispatchers.Default) { parseOperations(rawArr, baseOffset = offset) }
                } else {
                    parseOperations(rawArr, baseOffset = offset)
                }
                if (!current()) return@launch
                val total = raw.optInt("total", fetched.size)
                val hasMore = raw.optBoolean("has_more", false)
                val notFound = raw.optBoolean("not_found", false)
                val activeChat = state.chat ?: return@launch
                val prevSteps = if (append) activeChat.operationGroups[groupKey]?.steps.orEmpty() else emptyList()
                val merged = (prevSteps + fetched).distinctBy { it.id }
                val updated = activeChat.operationGroups.toMutableMap()
                updated[groupKey] = OperationGroupState(
                    steps = merged,
                    total = maxOf(total, merged.size),
                    hasMore = hasMore,
                    loading = false,
                    error = null,
                    loadedOnce = true,
                    notFound = notFound,
                    nextOffset = offset + rawCount,
                )
                state = state.copy(chat = activeChat.copy(operationGroups = updated))
            } catch (c: CancellationException) {
                throw c
            } catch (failure: Exception) {
                if (!current()) return@launch
                val activeChat = state.chat ?: return@launch
                val prev = activeChat.operationGroups[groupKey] ?: OperationGroupState()
                val updated = activeChat.operationGroups.toMutableMap()
                updated[groupKey] = prev.copy(
                    loading = false,
                    error = NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline()),
                )
                state = state.copy(chat = activeChat.copy(operationGroups = updated))
            } finally {
                if (operationGroupJobs[groupKey] === job) {
                    operationGroupJobs.remove(groupKey)
                }
                if (current()) {
                    val activeChat = state.chat
                    val currentGroup = activeChat?.operationGroups?.get(groupKey)
                    if (activeChat != null && currentGroup?.loading == true) {
                        val updated = activeChat.operationGroups.toMutableMap()
                        updated[groupKey] = currentGroup.copy(loading = false)
                        state = state.copy(chat = activeChat.copy(operationGroups = updated))
                    }
                }
            }
        }
        operationGroupJobs[groupKey] = job
    }

    private fun handleLiveMessage(pc: ProfileReadAuthority, rawText: String) {
        if (!state.enabled || authority() != pc) return
        val obj = runCatching { JSONObject(rawText) }.getOrNull() ?: return
        val type = obj.optString("type").trim()
        val ref = obj.optString("profile_ref").trim()
        val sid = obj.optString("session_id").trim()
        when (type) {
            "chat_delta" -> {
                val chat = state.chat ?: return
                if (chat.key.profileRef != ref || chat.key.sessionId != sid) return
                val isFull = obj.optBoolean("full", false)
                val fullText = obj.optString("streaming_text").ifBlank { obj.optString("text") }
                val delta = obj.optString("delta")
                val offset = if (obj.has("offset") && !obj.isNull("offset")) obj.optInt("offset", -1) else -1
                val current = chat.streamingText.orEmpty()
                val nextStreaming = when {
                    isFull || fullText.isNotBlank() -> fullText
                    delta.isNotEmpty() -> when {
                        offset < 0 || offset == current.length -> current + delta
                        offset < current.length -> {
                            if (offset + delta.length >= current.length) current.take(offset) + delta else current
                        }
                        else -> {
                            // Gap detected: request a one-shot full snapshot from Bridge (H4).
                            runCatching {
                                liveWebSocket?.send(
                                    JSONObject()
                                        .put("type", "resync")
                                        .put("profile_ref", ref)
                                        .put("session_id", sid)
                                        .toString(),
                                )
                            }
                            chat.streamingText
                        }
                    }
                    else -> chat.streamingText
                }
                val stage = obj.optString("stage").takeIf { it.isNotBlank() } ?: chat.executionStage
                val tool = obj.optString("active_tool").takeIf { it.isNotBlank() } ?: chat.activeTool
                state = state.copy(chat = chat.copy(
                    executionState = "running",
                    streamingText = nextStreaming,
                    executionStage = stage,
                    activeTool = tool,
                    liveReady = true,
                ))
            }
            "chat_ops" -> {
                val chat = state.chat ?: return
                if (chat.key.profileRef != ref || chat.key.sessionId != sid) return
                val ops = parseOperations(obj.optJSONArray("operations"))
                val execState = obj.optString("execution_state", "running").ifBlank { "running" }
                val tool = if (execState == "running") obj.optString("active_tool").takeIf { it.isNotBlank() } ?: ops.lastOrNull { it.status == "running" }?.toolName else null
                val stage = if (execState == "running") obj.optString("stage").takeIf { it.isNotBlank() } ?: chat.executionStage else null
                state = state.copy(chat = chat.copy(
                    executionState = execState,
                    activeTool = tool,
                    executionStage = stage,
                    liveOperations = if (execState == "running") ops else emptyList(),
                    liveReady = true,
                ))
            }
            "chat_refresh" -> {
                val chat = state.chat ?: return
                if (chat.key.profileRef != ref || chat.key.sessionId != sid) return
                val key = chat.key
                val opening = chat.opening
                val wasRunning = chat.executionState == "running"
                val nextExecState = obj.optString("execution_state").takeIf { it.isNotBlank() }
                val reason = obj.optString("reason").trim().lowercase()
                val isTerminal = nextExecState == "idle" || reason in setOf("turn_complete", "turn_error")
                if (isTerminal && (wasRunning || chat.streamingText != null || chat.liveOperations.isNotEmpty())) {
                    state = state.copy(chat = chat.copy(
                        executionState = "idle",
                        activeTool = null,
                        executionStage = null,
                        streamingText = null,
                        liveOperations = emptyList(),
                    ))
                }
                liveRefreshDebounceJob?.cancel()
                liveRefreshDebounceJob = scope.launch {
                    delay(150L)
                    if (!state.enabled || authority() != pc || state.chat?.key != key || state.chat?.opening != opening) return@launch
                    if (state.chat?.window?.browsingOlder == true && state.chat?.pendingSubmissionId == null) return@launch
                    val ok = refreshChatWindowQuietly(key, opening)
                    if (ok && state.writesEnabled) {
                        refreshChatRequestsQuietly(key, opening)
                        if (wasRunning && state.chat?.executionState != "running") {
                            refreshSessionControlsQuietly(key, opening)
                            if (state.chat?.pendingSubmissionId == null) {
                                state.chat?.window?.let { tryAutoFlushForCurrentChat(key, opening, it) }
                            }
                        }
                    }
                }
            }
            "list_update" -> {
                if (ref.isBlank() || sid.isBlank()) return
                val inv = state.inventory[ref] ?: return
                val key = ProfileConversationKey(pc, ref, sid)
                val idx = inv.rows.indexOfFirst { it.key == key }
                if (idx < 0) return
                val existing = inv.rows[idx]
                val nextMeta = JSONObject(existing.metadata.toString())
                for (field in listOf("title", "state", "last_active", "unread", "pinned", "pending_approvals", "pending_clarifies", "needs_input", "active_tool")) {
                    if (obj.has(field) && !obj.isNull(field)) {
                        nextMeta.put(field, obj.opt(field))
                    }
                }
                val updatedRows = inv.rows.toMutableList().apply { set(idx, existing.copy(metadata = nextMeta)) }
                state = state.copy(inventory = state.inventory + (ref to inv.copy(rows = updatedRows)))
            }
        }
    }

    private fun startLiveRefreshLoop(key: ProfileConversationKey, opening: Long) {
        if (!enableLiveLoop) return
        ensureLiveSocket(key.pc)
        sendLiveSubscribe(liveWebSocket, key)
        liveJob?.cancel()
        fun current() = state.enabled && authority() == key.pc && state.chat?.key == key && state.chat?.opening == opening
        liveJob = scope.launch {
            var lastRowCount = state.chat?.window?.rows?.size ?: 0
            while (current()) {
                val waitMs = when {
                    state.liveStreamConnected -> 20_000L
                    state.chat?.executionState == "running" -> 2_500L
                    else -> 5_000L
                }
                delay(waitMs)
                if (!current()) return@launch
                if (state.chat?.loading == true || state.chat?.sending == true) continue
                if (state.chat?.pendingSubmissionId == null && (state.chat?.window?.browsingOlder == true || olderRecovery != null || moveOnOlderRetry)) {
                    if (state.writesEnabled && pollJob?.isActive != true) {
                        refreshChatRequestsQuietly(key, opening)
                    }
                    continue
                }
                if (pollJob?.isActive == true) continue
                val pendingId = state.chat?.pendingSubmissionId
                if (pendingId != null && state.chat?.sendStatus != "unknown") {
                    val rec = try { source.receipt(key.profileRef, pendingId) }
                    catch (c: CancellationException) { throw c }
                    catch (_: Exception) { null }
                    if (!current()) return@launch
                    if (rec != null) {
                        val status = rec.optString("status")
                        val outcome = rec.optString("outcome")
                        if (status == "terminal") {
                            val generation = rec.optLong("execution_generation", state.chat?.executionGeneration ?: 0L)
                            val refreshed = refreshChatWindowQuietly(key, opening)
                            val executionConfirmed = refreshChatRequestsQuietly(key, opening)
                            if (!current()) return@launch
                            val err = terminalOutcomeError(outcome)
                            if (!finishPolledSubmission(pendingId, err, generation, executionConfirmed)) continue
                            settleTerminalSubmission(
                                key = key,
                                opening = opening,
                                submissionId = pendingId,
                                err = err,
                                refreshed = refreshed,
                                receipt = rec,
                                refreshControls = true,
                            )
                            continue
                        } else if (status in setOf("queued", "admitted", "accepted", "running", "started")) {
                            state = state.copy(chat = state.chat?.copy(
                                sendStatus = if (status == "started") "running" else status,
                                executionState = if (status in setOf("running", "started")) "running" else state.chat?.executionState ?: "idle"))
                        }
                    }
                }
                val refreshEpoch = chatEpoch
                val ok = refreshChatWindowQuietly(key, opening)
                if (!current()) return@launch
                if (refreshEpoch != chatEpoch) continue
                if (!ok) {
                    state = state.copy(chat = state.chat?.copy(liveReady = false))
                    if (state.writesEnabled) {
                        refreshChatRequestsQuietly(key, opening)
                    }
                } else if (state.writesEnabled) {
                    refreshChatRequestsQuietly(key, opening)
                    val curRows = state.chat?.window?.rows?.size ?: 0
                    if (state.chat?.controls == null || curRows != lastRowCount) {
                        lastRowCount = curRows
                        refreshSessionControlsQuietly(key, opening)
                    }
                    if (state.chat?.pendingSubmissionId == null) {
                        state.chat?.window?.let { tryAutoFlushForCurrentChat(key, opening, it) }
                    }
                }
            }
        }
    }

    private suspend fun refreshChatRequestsQuietly(key: ProfileConversationKey, opening: Long): Boolean {
        fun current() = state.enabled && authority() == key.pc && state.chat?.key == key && state.chat?.opening == opening
        val raw = try { source.requests(key.profileRef, key.sessionId) }
        catch (c: CancellationException) { throw c }
        catch (_: Exception) { return false }
        if (!current()) return false
        val arr = raw.optJSONArray("requests")
        val approvals = mutableListOf<ProfilePendingApproval>()
        val clarifies = mutableListOf<ProfilePendingClarify>()
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val rid = o.optString("prompt_id").ifBlank { o.optString("request_id").ifBlank { o.optString("id") } }
                if (rid.isBlank()) continue
                val kind = o.optString("kind", "approval")
                val rawSid = o.optString("session_id")
                if (rawSid.isNotBlank() && rawSid != key.sessionId) continue
                val sid = key.sessionId
                val gen = o.optLong("execution_generation", raw.optLong("execution_generation", 0L))
                if (kind == "clarify") {
                    val optsArr = o.optJSONArray("options") ?: o.optJSONArray("choices")
                    val opts = if (optsArr != null) {
                        (0 until optsArr.length()).mapNotNull { idx ->
                            (optsArr.opt(idx) as? String)?.takeIf { it.isNotBlank() }
                        }
                    } else emptyList()
                    val q = o.optString("question").ifBlank {
                        o.optString("prompt").ifBlank { o.optString("summary", "Hermes prosi o doprecyzowanie.") }
                    }
                    clarifies.add(ProfilePendingClarify(rid, sid, gen, q, opts, responding = (opening to rid) in inFlightClarifyIds))
                } else if (kind == "approval" || kind == "tool_approval") {
                    approvals.add(
                        ProfilePendingApproval(
                            requestId = rid,
                            sessionId = sid,
                            executionGeneration = gen,
                            toolName = o.optString("tool").ifBlank {
                                o.optString("tool_name").ifBlank { kind.ifBlank { "Zatwierdzenie" } }
                            },
                            summary = o.optString("summary").ifBlank { o.optString("command").ifBlank { o.optString("description", "Wymagana decyzja") } },
                            deciding = (opening to rid) in inFlightApprovalIds,
                            choices = if (!o.has("choices")) setOf("once", "deny") else {
                                val offered = o.optJSONArray("choices")
                                (0 until (offered?.length() ?: 0)).mapNotNull { offered?.opt(it) as? String }
                                    .intersect(setOf("once", "deny"))
                            },
                        ),
                    )
                }
            }
        }
        val execState = raw.optString("execution_state", state.chat?.executionState ?: "idle")
        val execGen = raw.optLong("execution_generation", state.chat?.executionGeneration ?: 0L)
        val activeTool = if (execState == "running") raw.optString("active_tool").takeIf { it.isNotBlank() } else null
        val stage = if (execState == "running") raw.optString("stage").takeIf { it.isNotBlank() } else null
        val streaming = if (execState == "running") raw.optString("streaming_text").takeIf { it.isNotBlank() } else null
        val ops = if (execState == "running") parseOperations(raw.optJSONArray("operations")) else emptyList()
        if (current()) {
            state = state.copy(chat = state.chat?.copy(
                pendingApprovals = approvals,
                pendingClarifies = clarifies,
                executionState = execState,
                executionGeneration = execGen,
                activeTool = activeTool,
                executionStage = stage,
                streamingText = streaming,
                liveOperations = ops,
            ))
            return raw.opt("execution_state") is String
        }
        return false
    }

    private fun parseSessionControls(raw: JSONObject, existing: ProfileSessionControls? = null): ProfileSessionControls {
        val provArr = raw.optJSONArray("providers")
        val providers = if (provArr != null) {
            (0 until provArr.length()).mapNotNull { idx ->
                val obj = provArr.optJSONObject(idx) ?: return@mapNotNull null
                val slug = obj.optString("slug").trim()
                if (slug.isEmpty()) return@mapNotNull null
                val name = obj.optString("name").trim().ifEmpty { slug }
                val modelsArr = obj.optJSONArray("models")
                val models = if (modelsArr != null) {
                    (0 until modelsArr.length()).mapNotNull { mIdx ->
                        (modelsArr.opt(mIdx) as? String)?.trim()?.takeIf { it.isNotEmpty() }
                    }
                } else emptyList()
                ProfileModelProvider(slug, name, obj.optBoolean("is_current", false), models)
            }
        } else existing?.providers.orEmpty()
        val suggestedArr = raw.optJSONArray("suggested_models")
        val suggestedModels = if (suggestedArr != null) {
            (0 until suggestedArr.length()).mapNotNull { idx ->
                val obj = suggestedArr.optJSONObject(idx) ?: return@mapNotNull null
                val m = obj.optString("model").trim()
                if (m.isEmpty()) return@mapNotNull null
                ProfileSuggestedModel(model = m, provider = obj.optString("provider").trim())
            }
        } else existing?.suggestedModels.orEmpty()
        // A partial settings response can omit the entire measurement. An explicit null invalidates it.
        val hasContext = raw.has("context_tokens") || raw.has("context_percent") || raw.has("context_available")
        val contextAvailable = if (hasContext) {
            raw.optBoolean("context_available", !raw.isNull("context_tokens") || !raw.isNull("context_percent"))
        } else existing?.contextAvailable ?: false
        val ctxPct = when {
            !contextAvailable -> null
            !hasContext -> existing?.contextPercent
            else -> raw.optInt("context_percent", -1).takeIf { it in 0..100 }
        }
        val effort = if (raw.has("reasoning_effort") && !raw.isNull("reasoning_effort")) {
            raw.optString("reasoning_effort").trim()
        } else existing?.reasoningEffort.orEmpty()
        val effortWire = if (raw.has("reasoning_effort_wire") && !raw.isNull("reasoning_effort_wire")) {
            raw.optString("reasoning_effort_wire").trim()
        } else existing?.reasoningEffortWire.orEmpty()
        val visibleArr = raw.optJSONArray("visible_models")
        val visibleModels = if (visibleArr != null) {
            (0 until visibleArr.length()).mapNotNull { idx ->
                (visibleArr.opt(idx) as? String)?.trim()?.takeIf { it.isNotEmpty() && it.contains("::") }
            }.distinct()
        } else if (raw.has("visible_models")) {
            emptyList()
        } else {
            existing?.visibleModels.orEmpty()
        }
        val hiddenProvArr = raw.optJSONArray("hidden_providers")
        val hiddenProviders = if (hiddenProvArr != null) {
            (0 until hiddenProvArr.length()).mapNotNull { idx ->
                (hiddenProvArr.opt(idx) as? String)?.trim()?.takeIf { it.isNotEmpty() }
            }.distinct()
        } else if (raw.has("hidden_providers")) {
            emptyList()
        } else {
            existing?.hiddenProviders.orEmpty()
        }
        val desktopVisibleCustomized = if (raw.has("desktop_visible_customized")) {
            raw.optBoolean("desktop_visible_customized", false)
        } else {
            existing?.desktopVisibleCustomized ?: false
        }
        val visibleModelsSync = if (raw.has("visible_models_sync")) {
            raw.optBoolean("visible_models_sync", false)
        } else {
            existing?.visibleModelsSync ?: false
        }
        val confirmRequired = raw.optBoolean("confirm_required", false)
        return ProfileSessionControls(
            model = raw.optString("model").ifBlank { existing?.model.orEmpty() },
            provider = raw.optString("provider").ifBlank { existing?.provider.orEmpty() },
            reasoningEffort = effort,
            reasoningEffortWire = effortWire,
            contextAvailable = contextAvailable,
            contextTokens = if (hasContext) raw.optLong("context_tokens", 0L) else existing?.contextTokens ?: 0L,
            contextLength = if (raw.has("context_length")) raw.optLong("context_length", 0L) else existing?.contextLength ?: 0L,
            contextPercent = ctxPct,
            contextEstimated = if (hasContext) raw.optBoolean("context_estimated", false) else existing?.contextEstimated ?: false,
            totalTokens = raw.optLong("total_tokens", existing?.totalTokens ?: 0L),
            compressionCount = raw.optInt("compression_count", existing?.compressionCount ?: 0),
            suggestedModels = suggestedModels,
            providers = providers,
            visibleModels = visibleModels,
            hiddenProviders = hiddenProviders,
            desktopVisibleCustomized = desktopVisibleCustomized,
            visibleModelsSync = visibleModelsSync,
            loading = false,
            saving = false,
            compacting = false,
            error = null,
            notice = null,
            confirmToken = if (confirmRequired) raw.optString("confirm_token").takeIf { it.isNotBlank() } else null,
            confirmMessage = if (confirmRequired) raw.optString("confirm_message").takeIf { it.isNotBlank() } else null,
            pendingModel = if (confirmRequired) raw.optString("pending_model").takeIf { it.isNotBlank() } else null,
            pendingProvider = if (confirmRequired) raw.optString("pending_provider").takeIf { it.isNotBlank() } else null,
        )
    }

    private suspend fun refreshSessionControlsQuietly(key: ProfileConversationKey, opening: Long) {
        val reqEpoch = controlsEpoch
        fun current() = state.enabled && authority() == key.pc && state.chat?.key == key && state.chat?.opening == opening
        val raw = try { source.sessionControls(key.profileRef, key.sessionId) }
        catch (c: CancellationException) { throw c }
        catch (_: Exception) { return }
        if (!current() || reqEpoch != controlsEpoch || pendingVisibilityOps > 0) return
        val parsed = parseSessionControls(raw, state.chat?.controls)
        state = state.copy(chat = state.chat?.copy(controls = parsed))
    }

    fun refreshSessionControls(forceRefresh: Boolean = false) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || authority() != pc) return
        val opening = chat.opening
        val reqEpoch = controlsEpoch
        val existing = chat.controls ?: ProfileSessionControls()
        state = state.copy(chat = chat.copy(controls = existing.copy(loading = true, error = null, notice = null)))
        scope.launch {
            try {
                val raw = source.sessionControls(chat.key.profileRef, chat.key.sessionId, forceRefresh = forceRefresh)
                if (authority() == pc && state.chat?.opening == opening) {
                    val cur = state.chat?.controls ?: existing
                    if (reqEpoch != controlsEpoch || pendingVisibilityOps > 0) {
                        state = state.copy(chat = state.chat?.copy(controls = cur.copy(loading = false)))
                    } else {
                        state = state.copy(chat = state.chat?.copy(controls = parseSessionControls(raw, cur)))
                    }
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    val cur = state.chat?.controls ?: existing
                    state = state.copy(chat = state.chat?.copy(
                        controls = cur.copy(loading = false, error = NetworkErrorFormatter.format(failure)),
                    ))
                }
            }
        }
    }

    private fun localizedNotice(pl: String, en: String, de: String, es: String, fr: String): String =
        when (org.hermesmobile.app.ui.AppLanguageRegistry.current) {
            org.hermesmobile.app.ui.AppLanguage.PL -> pl
            org.hermesmobile.app.ui.AppLanguage.EN_UK -> en
            org.hermesmobile.app.ui.AppLanguage.DE -> de
            org.hermesmobile.app.ui.AppLanguage.ES -> es
            org.hermesmobile.app.ui.AppLanguage.FR -> fr
        }

    fun updateModelVisibility(provider: String, model: String, visible: Boolean) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        val cleanProv = provider.trim()
        val cleanModel = model.trim()
        if (cleanProv.isEmpty() || cleanModel.isEmpty()) return
        val keyRef = chat.key
        val opening = chat.opening
        val existing = chat.controls ?: ProfileSessionControls()
        val key = "$cleanProv::$cleanModel"
        val opGen = visibilityGen
        if (pendingVisibilityOps == 0) {
            visibilityBaseVisible = existing.visibleModels
            visibilityBaseCustomized = existing.desktopVisibleCustomized
        }
        val optimisticVisible = if (visible) {
            if (key in existing.visibleModels) existing.visibleModels else existing.visibleModels + key
        } else {
            existing.visibleModels.filterNot { it == key }
        }
        pendingVisibilityOps += 1
        controlsEpoch++
        state = state.copy(
            chat = chat.copy(
                controls = existing.copy(
                    visibleModels = optimisticVisible,
                    desktopVisibleCustomized = true,
                    error = null,
                ),
            ),
        )
        lateinit var job: Job
        job = scope.launch(start = CoroutineStart.LAZY) {
            var decremented = false
            fun finishOp(): Int {
                if (!decremented) {
                    decremented = true
                    if (opGen == visibilityGen) {
                        pendingVisibilityOps = (pendingVisibilityOps - 1).coerceAtLeast(0)
                    }
                }
                return if (opGen == visibilityGen) pendingVisibilityOps else 0
            }
            try {
                visibilityMutex.withLock {
                    if (opGen != visibilityGen || !state.enabled || !state.writesEnabled || authority() != pc ||
                        state.chat?.opening != opening || state.chat?.key != keyRef
                    ) {
                        finishOp()
                        return@withLock
                    }
                    try {
                        val raw = source.updateSessionControls(
                            ref = keyRef.profileRef,
                            sessionId = keyRef.sessionId,
                            visibilityAction = if (visible) "add" else "remove",
                            visibilityProvider = cleanProv,
                            visibilityModel = cleanModel,
                        )
                        val remaining = finishOp()
                        if (opGen == visibilityGen && authority() == pc && state.chat?.opening == opening && state.chat?.key == keyRef) {
                            controlsEpoch++
                            val cur = state.chat?.controls ?: existing
                            val parsed = parseSessionControls(raw, cur)
                            if (remaining == 0) {
                                visibilityBaseVisible = null
                                visibilityBaseCustomized = null
                                state = state.copy(chat = state.chat?.copy(controls = parsed.copy(notice = cur.notice)))
                            } else {
                                // Advance confirmed rollback baseline so a later failure in a burst never wipes this committed change.
                                visibilityBaseVisible = parsed.visibleModels
                                visibilityBaseCustomized = parsed.desktopVisibleCustomized
                            }
                        }
                    } catch (c: CancellationException) {
                        throw c
                    } catch (failure: Exception) {
                        val remaining = finishOp()
                        if (opGen == visibilityGen && authority() == pc && state.chat?.opening == opening && state.chat?.key == keyRef) {
                            controlsEpoch++
                            val cur = state.chat?.controls ?: existing
                            if (remaining == 0) {
                                val baseVis = visibilityBaseVisible ?: existing.visibleModels
                                val baseCust = visibilityBaseCustomized ?: existing.desktopVisibleCustomized
                                visibilityBaseVisible = null
                                visibilityBaseCustomized = null
                                state = state.copy(
                                    chat = state.chat?.copy(
                                        controls = cur.copy(
                                            visibleModels = baseVis,
                                            desktopVisibleCustomized = baseCust,
                                            error = NetworkErrorFormatter.format(failure),
                                        ),
                                    ),
                                )
                            } else {
                                state = state.copy(
                                    chat = state.chat?.copy(
                                        controls = cur.copy(error = NetworkErrorFormatter.format(failure)),
                                    ),
                                )
                            }
                        }
                    }
                }
            } finally {
                finishOp()
                if (opGen == visibilityGen) {
                    visibilityJobs.remove(job)
                }
            }
        }
        visibilityJobs.add(job)
        job.start()
    }

    fun updateSessionControls(
        model: String? = null,
        provider: String? = null,
        reasoningEffort: String? = null,
        confirm: String? = null,
        addToVisibleList: Boolean = false,
    ) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        if (model.isNullOrBlank() && reasoningEffort.isNullOrBlank()) return
        val keyRef = chat.key
        val opening = chat.opening
        val existing = chat.controls ?: ProfileSessionControls()
        if (existing.saving) return
        val visAdd = addToVisibleList && !model.isNullOrBlank() && !provider.isNullOrBlank()
        val opGen = visibilityGen
        if (visAdd) {
            if (pendingVisibilityOps == 0) {
                visibilityBaseVisible = existing.visibleModels
                visibilityBaseCustomized = existing.desktopVisibleCustomized
            }
            pendingVisibilityOps += 1
        }
        val optimisticVisible = if (visAdd) {
            val k = "${provider.trim()}::${model.trim()}"
            if (k in existing.visibleModels) existing.visibleModels else existing.visibleModels + k
        } else {
            existing.visibleModels
        }
        controlsEpoch++
        state = state.copy(
            chat = chat.copy(
                controls = existing.copy(
                    visibleModels = optimisticVisible,
                    desktopVisibleCustomized = existing.desktopVisibleCustomized || visAdd,
                    saving = true,
                    error = null,
                    notice = null,
                ),
            ),
        )
        controlsSaveJob?.cancel()
        lateinit var job: Job
        job = scope.launch(start = CoroutineStart.LAZY) {
            var visDecremented = !visAdd
            fun finishVisOp(): Int {
                if (!visDecremented) {
                    visDecremented = true
                    if (opGen == visibilityGen) {
                        pendingVisibilityOps = (pendingVisibilityOps - 1).coerceAtLeast(0)
                    }
                }
                return if (opGen == visibilityGen) pendingVisibilityOps else 0
            }
            suspend fun perform(): JSONObject = source.updateSessionControls(
                ref = keyRef.profileRef,
                sessionId = keyRef.sessionId,
                model = model,
                provider = provider,
                reasoningEffort = reasoningEffort,
                confirm = confirm,
                visibilityAction = if (visAdd) "add" else null,
                visibilityProvider = if (visAdd) provider else null,
                visibilityModel = if (visAdd) model else null,
            )
            try {
                val raw = if (visAdd) {
                    visibilityMutex.withLock {
                        if (opGen != visibilityGen || !state.enabled || !state.writesEnabled || authority() != pc ||
                            state.chat?.opening != opening || state.chat?.key != keyRef
                        ) {
                            finishVisOp()
                            throw CancellationException("stale controls scope")
                        }
                        perform()
                    }
                } else {
                    perform()
                }
                val remaining = finishVisOp()
                if (opGen == visibilityGen && authority() == pc && state.chat?.opening == opening && state.chat?.key == keyRef) {
                    controlsEpoch++
                    val cur = state.chat?.controls ?: existing
                    val base = parseSessionControls(raw, cur)
                    if (visAdd) {
                        if (remaining == 0) {
                            visibilityBaseVisible = null
                            visibilityBaseCustomized = null
                        } else {
                            visibilityBaseVisible = base.visibleModels
                            visibilityBaseCustomized = base.desktopVisibleCustomized
                        }
                    }
                    val notice = when {
                        !base.confirmToken.isNullOrBlank() -> null
                        raw.optBoolean("visibility_sync_error", false) -> localizedNotice(
                            pl = "Zmieniono model rozmowy, ale nie udało się zaktualizować listy widocznych modeli na Desktopie.",
                            en = "Model updated, but syncing the visible models list on Desktop failed.",
                            de = "Modell geändert, aber Synchronisierung der sichtbaren Modelle auf dem Desktop fehlgeschlagen.",
                            es = "Modelo cambiado, pero falló la sincronización de modelos visibles en Desktop.",
                            fr = "Modèle modifié, mais la synchronisation des modèles visibles sur Desktop a échoué.",
                        )
                        raw.optBoolean("effort_clamped", false) -> {
                            val reqEff = raw.optString("requested_reasoning_effort").ifBlank { reasoningEffort.orEmpty() }
                            val appliedEff = raw.optString("applied_reasoning_effort").ifBlank { base.reasoningEffort }
                            localizedNotice(
                                pl = "Wybrany effort ($reqEff) przekierowano na obsługiwany poziom zastępczy: $appliedEff.",
                                en = "Selected effort ($reqEff) was mapped to a supported fallback level: $appliedEff.",
                                de = "Gewählter Effort ($reqEff) wurde einem unterstützten Ersatzwert zugeordnet: $appliedEff.",
                                es = "El esfuerzo ($reqEff) se redirigió a un nivel alternativo admitido: $appliedEff.",
                                fr = "L'effort ($reqEff) a été redirigé vers un niveau de repli pris en charge : $appliedEff.",
                            )
                        }
                        !reasoningEffort.isNullOrBlank() &&
                            base.reasoningEffort.isNotBlank() &&
                            base.reasoningEffortWire.isNotBlank() &&
                            !base.reasoningEffort.equals(base.reasoningEffortWire, ignoreCase = true) -> localizedNotice(
                            pl = "Zapisano: ${base.reasoningEffort} (desktop przekierowuje na: ${base.reasoningEffortWire}).",
                            en = "Saved: ${base.reasoningEffort} (desktop maps to: ${base.reasoningEffortWire}).",
                            de = "Gespeichert: ${base.reasoningEffort} (Desktop ordnet zu: ${base.reasoningEffortWire}).",
                            es = "Guardado: ${base.reasoningEffort} (desktop redirige a: ${base.reasoningEffortWire}).",
                            fr = "Enregistré : ${base.reasoningEffort} (desktop redirige vers : ${base.reasoningEffortWire}).",
                        )
                        raw.optBoolean("deferred", false) -> localizedNotice(
                            pl = "Zmiana modelu zostanie zastosowana od następnej tury.",
                            en = "Model change will apply on the next turn.",
                            de = "Der Modellwechsel wird ab dem nächsten Zug angewendet.",
                            es = "El cambio de modelo se aplicará en el próximo turno.",
                            fr = "Le changement de modèle s'appliquera au prochain tour.",
                        )
                        else -> localizedNotice(
                            pl = "Zapisano ustawienia rozmowy.",
                            en = "Conversation settings saved.",
                            de = "Gesprächseinstellungen gespeichert.",
                            es = "Ajustes de conversación guardados.",
                            fr = "Paramètres de conversation enregistrés.",
                        )
                    }
                    val merged = if (visAdd && remaining > 0) {
                        base.copy(
                            visibleModels = cur.visibleModels,
                            desktopVisibleCustomized = cur.desktopVisibleCustomized,
                            notice = notice,
                        )
                    } else {
                        base.copy(notice = notice)
                    }
                    state = state.copy(chat = state.chat?.copy(controls = merged))
                }
            } catch (c: CancellationException) {
                throw c
            } catch (failure: Exception) {
                val remaining = finishVisOp()
                if (opGen == visibilityGen && authority() == pc && state.chat?.opening == opening && state.chat?.key == keyRef) {
                    controlsEpoch++
                    val cur = state.chat?.controls ?: existing
                    val reverted = if (visAdd && remaining == 0) {
                        val baseVis = visibilityBaseVisible ?: existing.visibleModels
                        val baseCust = visibilityBaseCustomized ?: existing.desktopVisibleCustomized
                        visibilityBaseVisible = null
                        visibilityBaseCustomized = null
                        cur.copy(
                            visibleModels = baseVis,
                            desktopVisibleCustomized = baseCust,
                            saving = false,
                            error = NetworkErrorFormatter.format(failure),
                        )
                    } else {
                        cur.copy(saving = false, error = NetworkErrorFormatter.format(failure))
                    }
                    state = state.copy(chat = state.chat?.copy(controls = reverted))
                }
            } finally {
                finishVisOp()
                if (controlsSaveJob == job) {
                    controlsSaveJob = null
                }
            }
        }
        controlsSaveJob = job
        job.start()
    }

    fun compactCurrentSession() {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        val opening = chat.opening
        val existing = chat.controls ?: ProfileSessionControls()
        if (existing.compacting || chat.executionState == "running") return
        state = state.copy(chat = chat.copy(controls = existing.copy(compacting = true, error = null, notice = null)))
        scope.launch {
            try {
                val raw = source.compactSession(chat.key.profileRef, chat.key.sessionId)
                if (authority() == pc && state.chat?.opening == opening) {
                    val isDeferred = raw.optBoolean("deferred", false) ||
                        raw.optString("status").lowercase() in setOf("deferred", "queued", "pending") ||
                        (raw.has("compacted") && !raw.optBoolean("compacted", true))
                    val notice = if (isDeferred) {
                        localizedNotice(
                            pl = "Kompresja (/compress) została odłożona — wykona się po zakończeniu bieżącej tury.",
                            en = "Compression (/compress) was deferred and will run after the current turn.",
                            de = "Komprimierung (/compress) wurde zurückgestellt und läuft nach dem aktuellen Durchlauf.",
                            es = "La compresión (/compress) se pospuso y se ejecutará al finalizar el turno actual.",
                            fr = "La compression (/compress) a été différée et s'exécutera après le tour actuel.",
                        )
                    } else {
                        localizedNotice(
                            pl = "Rozmowa została skompresowana (/compress).",
                            en = "Conversation compressed (/compress).",
                            de = "Gespräch komprimiert (/compress).",
                            es = "Conversación comprimida (/compress).",
                            fr = "Conversation compressée (/compress).",
                        )
                    }
                    val parsed = parseSessionControls(raw, existing).copy(notice = notice)
                    state = state.copy(chat = state.chat?.copy(controls = parsed))
                    refreshChatWindowQuietly(chat.key, opening)
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        controls = existing.copy(compacting = false, error = NetworkErrorFormatter.format(failure)),
                    ))
                }
            }
        }
    }

    fun steerCurrent(textOverride: String? = null) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc || chat.steering || chat.uploadingAttachment) return
        val originalDraft = if (textOverride == null) chat.draft else null
        val text = (textOverride ?: chat.draft).trim()
        if (text.isEmpty()) return
        if (chat.executionState != "running") {
            sendExplicitText(text, clearComposerDraftIfMatches = originalDraft)
            return
        }
        val opening = chat.opening
        val gen = chat.executionGeneration.takeIf { it >= 0L }
        state = state.copy(chat = chat.copy(steering = true, steerNotice = null, sendError = null))
        scope.launch {
            try {
                val res = source.steerSession(chat.key.profileRef, chat.key.sessionId, text, gen)
                if (authority() != pc || state.chat?.opening != opening) return@launch
                val status = res.optString("status").trim().lowercase()
                val delivered = if (res.has("delivered")) {
                    res.optBoolean("delivered", false)
                } else {
                    status == "queued" || status == "redirected"
                }
                if (delivered) {
                    val liveChat = state.chat
                    val shouldClearDraft = originalDraft != null && liveChat != null && liveChat.draft == originalDraft
                    if (shouldClearDraft) {
                        cacheHelper.clearDraft(chat.key.profileRef, chat.key.sessionId)
                        flushDraftSaveNow()
                    }
                    state = state.copy(chat = state.chat?.copy(
                        draft = if (shouldClearDraft) "" else state.chat?.draft.orEmpty(),
                        draftEvictedNotice = if (shouldClearDraft) null else state.chat?.draftEvictedNotice,
                        steering = false,
                        steerNotice = localizedNotice(
                            pl = "Wysłano korektę w locie — Hermes uwzględni ją na kolejnym kroku.",
                            en = "Live guidance sent — Hermes will apply it on the next step.",
                            de = "Live-Steuerung gesendet — Hermes berücksichtigt sie im nächsten Schritt.",
                            es = "Corrección en vivo enviada — Hermes la aplicará en el siguiente paso.",
                            fr = "Correction en direct envoyée — Hermes l'appliquera à l'étape suivante.",
                        ),
                    ))
                } else if (status == "idle" || status == "completed") {
                    // Explicit end-of-turn confirmation — fall back to isolated explicit send without clobbering any newer composer draft.
                    state = state.copy(chat = state.chat?.copy(steering = false))
                    sendExplicitText(text, clearComposerDraftIfMatches = originalDraft)
                } else {
                    // R15-15: Ambiguous / non-terminal steer outcome — preserve draft and never silently convert guidance into a new command.
                    val statusSuffix = status.takeIf { it.isNotBlank() }?.let { " ($it)" }.orEmpty()
                    state = state.copy(chat = state.chat?.copy(
                        steering = false,
                        steerNotice = null,
                        sendError = localizedNotice(
                            pl = "Nie udało się zastosować korekty w locie$statusSuffix — tekst pozostał w polu wpisywania.",
                            en = "Could not apply live guidance$statusSuffix — your text was kept in the input field.",
                            de = "Live-Steuerung konnte nicht angewendet werden$statusSuffix — Text blieb im Eingabefeld.",
                            es = "No se pudo aplicar la corrección en vivo$statusSuffix — tu texto sigue en el campo de entrada.",
                            fr = "Impossible d'appliquer la correction en direct$statusSuffix — votre texte reste dans le champ de saisie.",
                        ),
                    ))
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        steering = false,
                        sendError = NetworkErrorFormatter.format(failure),
                    ))
                }
            }
        }
    }

    // --- Stage 4: Create, Approvals, Stop/Interrupt, Image Upload ---

    fun createSession(profileRef: String, title: String, projectId: String? = null) {
        requestCreate(
            PendingProfileCreate(
                profileRef = profileRef,
                title = title.trim(),
                requestId = "mcreate-${java.util.UUID.randomUUID()}",
                projectId = projectId?.trim()?.takeIf { it.isNotBlank() },
            ),
        )
    }

    fun retryPendingCreate() {
        state.pendingCreate?.let(::requestCreate)
    }

    private fun requestCreate(intent: PendingProfileCreate) {
        val pc = authority() ?: return
        val (profileRef, title, requestId, projectId) = intent
        if (!state.enabled || !state.writesEnabled || state.creating || !validLocalProfileRef(profileRef)) return
        state = state.copy(creating = true, pendingCreate = intent, createError = null)
        fun current() = authority() == pc && state.enabled && state.pendingCreate == intent
        scope.launch {
            try {
                val res = if (projectId != null) {
                    source.createSessionInProject(profileRef, title, requestId, projectId)
                } else {
                    source.createSession(profileRef, title, requestId)
                }
                if (!current()) return@launch
                val sid = res.optString("session_id")
                require(sid.isNotBlank())
                val resolvedTitle = res.optString("title").takeIf { it.isNotBlank() } ?: title.ifBlank { "Nowa rozmowa" }
                state = state.copy(creating = false, pendingCreate = null, createError = null)
                readChat(ProfileChat(ProfileConversationKey(pc, profileRef, sid), resolvedTitle, 0L), older = false)
                refresh(reopen = false)
            } catch (c: CancellationException) { throw c }
            catch (e: Exception) {
                if (current()) state = state.copy(
                    creating = false,
                    pendingCreate = intent.takeUnless { e is HttpFailure && e.code in setOf(400, 422) },
                    createError = profileOperationError(ProfileOperationError.CREATE, (e as? HttpFailure)?.code),
                )
            }
        }
    }

    fun decideApproval(approval: ProfilePendingApproval, choice: String) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc || choice !in setOf("once", "deny")) return
        val opening = chat.opening
        if (approval !in chat.pendingApprovals || choice !in approval.choices || approval.deciding) return
        val opKey = opening to approval.requestId
        if (!inFlightApprovalIds.add(opKey)) return
        state = state.copy(chat = chat.copy(
            pendingApprovals = chat.pendingApprovals.map {
                if (it.requestId == approval.requestId) it.copy(deciding = true) else it
            },
        ))
        scope.launch {
            try {
                source.decide(chat.key.profileRef, approval.requestId, approval.sessionId, approval.executionGeneration, choice)
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        pendingApprovals = state.chat?.pendingApprovals.orEmpty().filterNot { it.requestId == approval.requestId },
                    ))
                    refreshChatWindowQuietly(chat.key, opening)
                    refreshChatRequestsQuietly(chat.key, opening)
                }
            } catch (c: CancellationException) { throw c }
            catch (_: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        pendingApprovals = state.chat?.pendingApprovals.orEmpty().map {
                            if (it.requestId == approval.requestId) it.copy(deciding = false) else it
                        },
                        sendError = "Nie udało się wysłać decyzji.",
                    ))
                }
            } finally {
                inFlightApprovalIds.remove(opKey)
            }
        }
    }

    fun respondClarify(clarify: ProfilePendingClarify, answer: String) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        val trimmed = answer.trim()
        if (!state.enabled || !state.writesEnabled || authority() != pc || trimmed.isBlank()) return
        val opening = chat.opening
        val opKey = opening to clarify.requestId
        if (!inFlightClarifyIds.add(opKey)) return
        state = state.copy(chat = chat.copy(
            pendingClarifies = chat.pendingClarifies.map {
                if (it.requestId == clarify.requestId) it.copy(responding = true) else it
            },
            sendError = null,
        ))
        scope.launch {
            try {
                source.clarify(chat.key.profileRef, clarify.requestId, clarify.sessionId, clarify.executionGeneration, trimmed)
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        pendingClarifies = state.chat?.pendingClarifies.orEmpty().filterNot { it.requestId == clarify.requestId },
                    ))
                    refreshChatWindowQuietly(chat.key, opening)
                    refreshChatRequestsQuietly(chat.key, opening)
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        pendingClarifies = state.chat?.pendingClarifies.orEmpty().map {
                            if (it.requestId == clarify.requestId) it.copy(responding = false) else it
                        },
                        sendError = NetworkErrorFormatter.format(failure),
                    ))
                }
            } finally {
                inFlightClarifyIds.remove(opKey)
            }
        }
    }

    fun pinConversation(key: ProfileConversationKey, pinned: Boolean) {
        val pc = authority() ?: return
        if (!state.enabled || !state.writesEnabled || key.pc != pc) return
        scope.launch {
            try {
                source.mutateSession(key.profileRef, key.sessionId, "sidebar", pinned = pinned)
                if (authority() != pc || !state.enabled) return@launch
                val inv = state.inventory[key.profileRef] ?: return@launch
                val updatedRows = inv.rows.map { row ->
                    if (row.key == key) row.copy(metadata = JSONObject(row.metadata.toString()).put("pinned", pinned)) else row
                }
                state = state.copy(inventory = state.inventory + (key.profileRef to inv.copy(rows = updatedRows)))
                saveCacheAsync(pc.binding)
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.enabled) {
                    state = state.copy(createError = NetworkErrorFormatter.format(failure))
                }
            }
        }
    }

    fun renameConversation(key: ProfileConversationKey, newTitle: String) {
        val pc = authority() ?: return
        val trimmed = newTitle.trim()
        if (!state.enabled || !state.writesEnabled || key.pc != pc || trimmed.isBlank()) return
        scope.launch {
            try {
                source.mutateSession(key.profileRef, key.sessionId, "rename", title = trimmed)
                if (authority() != pc || !state.enabled) return@launch
                val inv = state.inventory[key.profileRef] ?: return@launch
                val updatedRows = inv.rows.map { row ->
                    if (row.key == key) row.copy(metadata = JSONObject(row.metadata.toString()).put("title", trimmed)) else row
                }
                val updatedChat = state.chat?.let { c -> if (c.key == key) c.copy(title = trimmed) else c }
                state = state.copy(
                    inventory = state.inventory + (key.profileRef to inv.copy(rows = updatedRows)),
                    chat = updatedChat,
                )
                saveCacheAsync(pc.binding)
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.enabled) {
                    state = state.copy(createError = NetworkErrorFormatter.format(failure))
                }
            }
        }
    }

    fun interruptCurrent() {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        val opening = chat.opening
        scope.launch {
            try {
                val res = source.interrupt(chat.key.profileRef, chat.key.sessionId, chat.executionGeneration)
                if (authority() == pc && state.chat?.opening == opening) {
                    if (state.chat?.executionGeneration != chat.executionGeneration) return@launch
                    if (res.optBoolean("stopped", false)) {
                        state = state.copy(chat = state.chat?.copy(
                            executionState = "idle", sendStatus = null, activeTool = null, executionStage = null,
                            streamingText = null, liveOperations = emptyList(),
                            pendingApprovals = emptyList(), pendingClarifies = emptyList(),
                        ))
                    }
                    refreshChatWindowQuietly(chat.key, opening)
                }
            } catch (c: CancellationException) { throw c }
            catch (_: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(sendError = ErrorText.INTERRUPT_ERR.text()))
                }
            }
        }
    }

    fun attachImage(bytes: ByteArray, mime: String, filename: String): Boolean = attachFile(bytes, mime, filename)

    fun attachFile(
        bytes: ByteArray, mime: String?, filename: String?, expectedOpening: Long? = null,
        fromShare: Boolean = false,
    ): Boolean {
        val chat = state.chat ?: return false
        val pc = chat.key.pc
        if (expectedOpening != null && chat.opening != expectedOpening) return false
        if (!state.enabled || !state.writesEnabled || authority() != pc || chat.uploadingAttachment) return false
        if (chat.effectiveAttachments.size >= MAX_PENDING_ATTACHMENTS) {
            state = state.copy(chat = chat.copy(sendError = localizedNotice(
                pl = "Osiągnięto limit $MAX_PENDING_ATTACHMENTS załączników w jednej wiadomości.",
                en = "Maximum $MAX_PENDING_ATTACHMENTS attachments per message reached.",
                de = "Maximal $MAX_PENDING_ATTACHMENTS Anhänge pro Nachricht erreicht.",
                es = "Se alcanzó el límite de $MAX_PENDING_ATTACHMENTS archivos adjuntos por mensaje.",
                fr = "Limite de $MAX_PENDING_ATTACHMENTS pièces jointes par message atteinte.",
            )))
            return false
        }
        val validated = AttachmentPolicy.validate(bytes, mime, filename).getOrElse { err ->
            state = state.copy(chat = chat.copy(sendError = err.message ?: localizedNotice(
                "Nieprawidłowy załącznik.", "Invalid attachment.", "Ungültiger Anhang.", "Adjunto no válido.", "Pièce jointe non valide.",
            )))
            return false
        }
        val opening = chat.opening
        if (chat.retryShare != null && !fromShare) return false
        // Keep only in this chat's RAM until the PC returns an artifact ID.
        state = state.copy(chat = chat.copy(
            uploadingAttachment = true, sendError = null, retryShare = validated.takeIf { fromShare },
        ))
        attachJob?.cancel()
        attachJob = scope.launch {
            try {
                val res = source.uploadImage(
                    chat.key.profileRef,
                    chat.key.sessionId,
                    validated.bytes,
                    validated.mime,
                    validated.filename,
                )
                val aid = res.optString("artifact_id")
                if (authority() == pc && state.chat?.opening == opening) {
                    if (aid.isNotBlank()) {
                        val draft = ProfileAttachmentDraft(
                            artifactId = aid,
                            filename = validated.filename,
                            mime = validated.mime,
                            previewBytes = if (validated.isImage) validated.bytes else ByteArray(0),
                            isImage = validated.isImage,
                            sizeBytes = validated.bytes.size.toLong(),
                            expiresAtMs = res.optDouble("expires_at", 0.0)
                                .takeIf { it.isFinite() && it > 0 }?.let { (it * 1000).toLong() },
                        )
                        val cur = state.chat
                        val nextList = (cur?.effectiveAttachments.orEmpty().filterNot { it.artifactId == aid } + draft)
                            .take(MAX_PENDING_ATTACHMENTS)
                        state = state.copy(chat = cur?.copy(
                            uploadingAttachment = false,
                            retryShare = null,
                            pendingAttachment = nextList.firstOrNull(),
                            pendingAttachments = nextList,
                        ))
                    } else {
                        state = state.copy(chat = state.chat?.copy(uploadingAttachment = false, sendError = localizedNotice(
                            "Brak ID załącznika.", "Missing attachment ID.", "Anhang-ID fehlt.",
                            "Falta el ID del archivo adjunto.", "Identifiant de pièce jointe manquant.",
                        )))
                    }
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(
                        uploadingAttachment = false,
                        sendError = NetworkErrorFormatter.format(failure),
                    ))
                }
            } finally {
                if (state.chat?.opening == opening && state.chat?.uploadingAttachment == true) {
                    state = state.copy(chat = state.chat?.copy(uploadingAttachment = false))
                }
            }
        }
        return true
    }

    fun attachFilesSequential(files: List<Triple<ByteArray, String?, String?>>) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc || files.isEmpty()) return
        val opening = chat.opening
        val remainingSlots = (MAX_PENDING_ATTACHMENTS - chat.effectiveAttachments.size).coerceAtLeast(0)
        if (remainingSlots == 0) {
            state = state.copy(chat = chat.copy(sendError = localizedNotice(
                pl = "Osiągnięto limit $MAX_PENDING_ATTACHMENTS załączników w jednej wiadomości.",
                en = "Maximum $MAX_PENDING_ATTACHMENTS attachments per message reached.",
                de = "Maximal $MAX_PENDING_ATTACHMENTS Anhänge pro Nachricht erreicht.",
                es = "Se alcanzó el límite de $MAX_PENDING_ATTACHMENTS archivos adjuntos por mensaje.",
                fr = "Limite de $MAX_PENDING_ATTACHMENTS pièces jointes par message atteinte.",
            )))
            return
        }
        val skippedExcess = (files.size - remainingSlots).coerceAtLeast(0)
        val toUpload = files.take(remainingSlots)
        val excessNotice = if (skippedExcess > 0) {
            localizedNotice(
                pl = "Limit to $MAX_PENDING_ATTACHMENTS załączników — pominięto nadmiarowe ($skippedExcess).",
                en = "Limit is $MAX_PENDING_ATTACHMENTS attachments — skipped $skippedExcess extra file(s).",
                de = "Maximal $MAX_PENDING_ATTACHMENTS Anhänge erlaubt — $skippedExcess zusätzliche Datei(en) übersprungen.",
                es = "El límite es de $MAX_PENDING_ATTACHMENTS adjuntos — se omitieron $skippedExcess archivo(s) adicional(es).",
                fr = "Limite de $MAX_PENDING_ATTACHMENTS pièces jointes — $skippedExcess fichier(s) supplémentaire(s) ignoré(s).",
            )
        } else null
        attachJob?.cancel()
        state = state.copy(chat = chat.copy(uploadingAttachment = true, sendError = excessNotice))
        attachJob = scope.launch {
            try {
                for ((bytes, mime, filename) in toUpload) {
                    if (authority() != pc || state.chat?.opening != opening) return@launch
                    val validated = AttachmentPolicy.validate(bytes, mime, filename).getOrElse { err ->
                        state = state.copy(chat = state.chat?.copy(sendError = err.message ?: localizedNotice(
                            "Nieprawidłowy załącznik.", "Invalid attachment.", "Ungültiger Anhang.", "Adjunto no válido.", "Pièce jointe non valide.",
                        )))
                        continue
                    }
                    val res = source.uploadImage(
                        chat.key.profileRef,
                        chat.key.sessionId,
                        validated.bytes,
                        validated.mime,
                        validated.filename,
                    )
                    val aid = res.optString("artifact_id")
                    if (authority() != pc || state.chat?.opening != opening) return@launch
                    if (aid.isNotBlank()) {
                        val draft = ProfileAttachmentDraft(
                            artifactId = aid,
                            filename = validated.filename,
                            mime = validated.mime,
                            previewBytes = if (validated.isImage) validated.bytes else ByteArray(0),
                            isImage = validated.isImage,
                            sizeBytes = validated.bytes.size.toLong(),
                            expiresAtMs = res.optDouble("expires_at", 0.0)
                                .takeIf { it.isFinite() && it > 0 }?.let { (it * 1000).toLong() },
                        )
                        val cur = state.chat
                        val nextList = (cur?.effectiveAttachments.orEmpty().filterNot { it.artifactId == aid } + draft)
                            .take(MAX_PENDING_ATTACHMENTS)
                        state = state.copy(chat = cur?.copy(
                            pendingAttachment = nextList.firstOrNull(),
                            pendingAttachments = nextList,
                        ))
                    }
                }
            } catch (c: CancellationException) {
                throw c
            } catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    state = state.copy(chat = state.chat?.copy(sendError = NetworkErrorFormatter.format(failure)))
                }
            } finally {
                if (state.chat?.opening == opening && state.chat?.uploadingAttachment == true) {
                    state = state.copy(chat = state.chat?.copy(uploadingAttachment = false))
                }
            }
        }
    }

    fun removeAttachment(artifactId: String) {
        val chat = state.chat ?: return
        val remaining = chat.effectiveAttachments.filterNot { it.artifactId == artifactId }
        state = state.copy(chat = chat.copy(
            pendingAttachment = remaining.firstOrNull(),
            pendingAttachments = remaining,
        ))
        val ref = chat.key.profileRef
        scope.launch {
            runCatching { source.deleteArtifact(ref, artifactId) }
        }
    }

    data class ShareAcceptance(val text: Boolean = false, val attachment: Boolean = false)

    fun applyShareIn(
        key: ProfileConversationKey,
        text: String?,
        attachment: ValidatedAttachment?,
        textTruncated: Boolean = false,
    ): ShareAcceptance {
        if (!open(key)) return ShareAcceptance()
        val chat = state.chat ?: return ShareAcceptance()
        if (chat.key != key || chat.sending) return ShareAcceptance()
        val merged = if (chat.draft.isBlank()) text.orEmpty().trim() else "${chat.draft}\n${text.orEmpty().trim()}"
        val acceptText = !text.isNullOrBlank() && !truncateMessageTextSafe(merged).second
        if (acceptText) updateDraft(merged, externalTruncated = textTruncated)
        val acceptAttachment = attachment != null && chat.pendingAttachment == null && chat.retryShare == null &&
            attachFile(attachment.bytes, attachment.mime, attachment.filename, expectedOpening = chat.opening, fromShare = true)
        if (acceptText || acceptAttachment) state = state.copy(openChatEvent = state.openChatEvent + 1)
        return ShareAcceptance(acceptText, acceptAttachment)
    }

    fun retrySharedAttachment() {
        val chat = state.chat ?: return
        val file = chat.retryShare ?: return
        if (chat.uploadingAttachment || chat.sending || chat.pendingAttachment != null) return
        attachFile(file.bytes, file.mime, file.filename, expectedOpening = chat.opening, fromShare = true)
    }

    fun clearAttachment() {
        val chat = state.chat ?: return
        val ids = chat.effectiveAttachments.map { it.artifactId }
        val ref = chat.key.profileRef
        state = state.copy(chat = chat.copy(pendingAttachment = null, pendingAttachments = emptyList(), retryShare = null))
        if (ids.isNotEmpty()) {
            scope.launch {
                ids.forEach { id -> runCatching { source.deleteArtifact(ref, id) } }
            }
        }
    }

    // --- Stage 5: Voice Providers (VoiceStudio PC vs ElevenLabs) & Multi-profile STT / TTS ---

    fun refreshVoiceProviders() {
        val pc = authority() ?: return
        if (!state.enabled) return
        state = state.copy(voiceProviders = state.voiceProviders.copy(loading = true, error = null))
        voiceProvidersJob?.cancel()
        voiceProvidersJob = scope.launch {
            try {
                val res = source.voiceProviders()
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(voiceProviders = parseVoiceProviders(res))
            } catch (c: CancellationException) { throw c }
            catch (_: Exception) {
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(voiceProviders = state.voiceProviders.copy(loading = false, error = VoiceProviderFailure.Read))
            }
        }
    }

    fun updateVoiceProviders(sttProvider: String? = null, ttsProvider: String? = null) {
        val pc = authority() ?: return
        if (!state.enabled) return
        state = state.copy(voiceProviders = state.voiceProviders.copy(loading = true, error = null))
        voiceProvidersJob?.cancel()
        voiceProvidersJob = scope.launch {
            try {
                val res = source.setVoiceProviders(sttProvider, ttsProvider)
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(voiceProviders = parseVoiceProviders(res))
            } catch (c: CancellationException) { throw c }
            catch (e: HttpFailure) {
                if (authority() != pc || !state.enabled) return@launch
                val msg = VoiceProviderFailure.Write(e.code)
                state = state.copy(voiceProviders = state.voiceProviders.copy(loading = false, error = msg))
            } catch (_: Exception) {
                if (authority() != pc || !state.enabled) return@launch
                state = state.copy(voiceProviders = state.voiceProviders.copy(loading = false, error = VoiceProviderFailure.Write()))
            }
        }
    }

    private fun parseVoiceProviders(res: JSONObject): ProfileVoiceProvidersState = ProfileVoiceProvidersState(
        sttProvider = res.optString("stt_provider", "local"),
        ttsProvider = res.optString("tts_provider", "local"),
        localAvailable = res.optBoolean("local_available", true),
        elevenlabsConfigured = res.optBoolean("elevenlabs_configured", false),
        cloudNotice = res.optString("cloud_notice").ifBlank { state.voiceProviders.cloudNotice },
        loaded = true,
        loading = false,
        error = null,
    )

    fun cancelVoiceTranscription() {
        voiceJob?.cancel()
        voiceJob = null
        val chat = state.chat ?: return
        if (chat.voiceDraft?.status == "processing") {
            state = state.copy(chat = chat.copy(voiceDraft = null))
        }
    }

    fun cancelSpeechSynthesis() {
        speechJob?.cancel()
        speechJob = null
        val chat = state.chat ?: return
        if (chat.speech?.status == "processing") {
            state = state.copy(chat = chat.copy(speech = null))
        }
    }

    private fun voiceLookupNotice() = localizedNotice(
        "Sprawdź, czy transkrypcja jest gotowa na PC.", "Check whether your transcript is ready on the PC.",
        "Prüfe, ob das Transkript auf dem PC bereit ist.", "Comprueba si la transcripción está lista en el PC.",
        "Vérifiez si la transcription est prête sur le PC.",
    )

    private fun canRecheckVoice(failure: Exception, accepted: Boolean): Boolean = when (failure) {
        is HttpFailure -> accepted && (failure.code == 429 || failure.code in 500..599)
        is java.io.IOException -> true
        else -> false
    }

    private fun voiceLookupError(failure: Exception): Pair<String, String> = when ((failure as? HttpFailure)?.code) {
        410 -> "failed" to localizedNotice(
            "Wynik wygasł. Nagraj ponownie lub ponów odczyt.", "The result expired. Record again or restart playback.",
            "Das Ergebnis ist abgelaufen. Wiederhole die Aufnahme oder die Wiedergabe.",
            "El resultado ha caducado. Vuelve a grabar o inicia la lectura de nuevo.",
            "Le résultat a expiré. Relancez l’enregistrement ou la lecture.",
        )
        404 -> "failed" to localizedNotice(
            "Nie znaleziono zadania na PC.", "The PC could not find this task.", "Aufgabe auf dem PC nicht gefunden.",
            "No se encontró la tarea en el PC.", "Tâche introuvable sur le PC.",
        )
        else -> "timeout" to localizedNotice(
            "Nie udało się pobrać statusu. Spróbuj ponownie.", "Could not get the status. Try again.",
            "Status nicht verfügbar. Versuche es erneut.", "No se pudo consultar el estado. Vuelve a intentarlo.",
            "Impossible de récupérer l’état. Réessayez.",
        )
    }

    fun checkVoiceDraftStatus() {
        val chat = state.chat ?: return
        val vd = chat.voiceDraft ?: return
        if (vd.status != "timeout") return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        val opening = chat.opening
        val voiceId = vd.voiceId
        voiceJob?.cancel()
        state = state.copy(chat = chat.copy(voiceDraft = vd.copy(status = "processing", error = null, lookupAvailable = true)))
        voiceJob = scope.launch {
            try {
                var currentObj = source.voiceGet(chat.key.profileRef, chat.key.sessionId, voiceId)
                var status = currentObj.optString("status", "failed")
                var ticks = 0
                var consecutiveIoErrors = 0
                while (status in setOf("pending", "processing", "queued", "transcribing", "in_progress") && ticks < 120) {
                    delay(if (consecutiveIoErrors == 0) 1_000L else minOf(1_000L + consecutiveIoErrors * 250L, 2_500L))
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    try {
                        currentObj = source.voiceGet(chat.key.profileRef, chat.key.sessionId, voiceId)
                        status = currentObj.optString("status", "failed")
                        consecutiveIoErrors = 0
                    } catch (io: java.io.IOException) {
                        if (io is HttpFailure && io.code in setOf(404, 410)) throw io
                        consecutiveIoErrors++
                        if (consecutiveIoErrors >= 8) throw io
                    }
                    ticks++
                }
                if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                val provider = currentObj.optString("provider", vd.provider)
                if (status in setOf("draft", "reviewed", "ready")) {
                    val text = currentObj.optString("text").trim()
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "ready", text, provider),
                    ))
                } else if (status in setOf("pending", "processing", "queued", "transcribing", "in_progress")) {
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(
                            voiceId, "timeout", "", provider,
                            "PC nadal przetwarza nagranie — dotknij „Sprawdź status”, aby sprawdzić wynik ponownie.",
                        ),
                    ))
                } else {
                    val err = profileOperationError(ProfileOperationError.STT_FAILED, status = status, provider = provider)
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "failed", "", provider, err),
                    ))
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening && state.chat?.key == chat.key) {
                    val (status, error) = voiceLookupError(failure)
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = vd.copy(status = status, error = error),
                    ))
                }
            }
        }
    }

    fun checkSpeechStatus() {
        val chat = state.chat ?: return
        val sp = chat.speech ?: return
        if (sp.status != "timeout") return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        val opening = chat.opening
        val reqId = sp.requestId
        speechJob?.cancel()
        state = state.copy(chat = chat.copy(speech = sp.copy(status = "processing", error = null)))
        speechJob = scope.launch {
            try {
                var currentObj = source.speechGet(chat.key.profileRef, chat.key.sessionId, reqId)
                var status = currentObj.optString("status", "failed")
                var ticks = 0
                var consecutiveIoErrors = 0
                while (status in setOf("pending", "processing", "queued", "in_progress", "synthesizing") && ticks < 180) {
                    delay(if (consecutiveIoErrors == 0) 1_000L else minOf(1_000L + consecutiveIoErrors * 250L, 2_500L))
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    try {
                        currentObj = source.speechGet(chat.key.profileRef, chat.key.sessionId, reqId)
                        status = currentObj.optString("status", "failed")
                        consecutiveIoErrors = 0
                    } catch (io: java.io.IOException) {
                        if (io is HttpFailure && io.code in setOf(404, 410)) throw io
                        consecutiveIoErrors++
                        if (consecutiveIoErrors >= 8) throw io
                    }
                    ticks++
                }
                if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                val provider = currentObj.optString("provider", sp.provider)
                if (status == "ready") {
                    val wav = source.speechAudio(chat.key.profileRef, chat.key.sessionId, reqId)
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, sp.messageId, "ready", provider, wav),
                    ))
                } else if (status in setOf("pending", "processing", "queued", "in_progress", "synthesizing")) {
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(
                            reqId, sp.messageId, "timeout", provider, null,
                            "PC nadal generuje audio TTS — dotknij „Sprawdź status”.",
                        ),
                    ))
                } else {
                    val err = profileOperationError(ProfileOperationError.TTS_FAILED, status = status, provider = provider)
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, sp.messageId, "failed", provider, null, err),
                    ))
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                if (authority() == pc && state.chat?.opening == opening && state.chat?.key == chat.key) {
                    val (status, error) = voiceLookupError(failure)
                    state = state.copy(chat = state.chat?.copy(
                        speech = sp.copy(status = status, error = error),
                    ))
                }
            }
        }
    }

    fun transcribeProfileAudio(
        wavBytes: ByteArray,
        autoSend: Boolean = false,
        expectedKey: ProfileConversationKey? = null,
        expectedOpening: Long? = null,
        canAutoSend: () -> Boolean = { true },
        isLiveVoice: Boolean = false,
        onTranscribed: ((String) -> Unit)? = null,
        onAutoSendBlocked: ((String) -> Unit)? = null,
        onFailed: ((String) -> Unit)? = null,
    ) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        if (expectedKey != null && chat.key != expectedKey) return
        if (expectedOpening != null && chat.opening != expectedOpening) return
        val opening = chat.opening
        val voiceId = "vp-${java.util.UUID.randomUUID().toString().replace("-", "").take(24)}"
        voiceJob?.cancel()
        state = state.copy(chat = chat.copy(
            voiceDraft = ProfileVoiceDraftState(voiceId, "processing", provider = state.voiceProviders.sttProvider, fromLiveVoice = isLiveVoice),
        ))
        voiceJob = scope.launch {
            try {
                if (!state.voiceProviders.loaded) {
                    val provRes = source.voiceProviders()
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    state = state.copy(voiceProviders = parseVoiceProviders(provRes))
                }
                val vp = state.voiceProviders
                val expectedStt = vp.sttProvider
                if (expectedStt == "local" && !vp.localAvailable) {
                    val err = "Lokalny silnik głosu (VoiceStudio) nie jest skonfigurowany na PC."
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "failed", "", expectedStt, err, fromLiveVoice = isLiveVoice),
                    ))
                    onFailed?.invoke(err)
                    return@launch
                }
                if (expectedStt == "elevenlabs" && !vp.elevenlabsConfigured) {
                    val err = "Silnik ElevenLabs nie jest skonfigurowany na PC."
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "failed", "", expectedStt, err, fromLiveVoice = isLiveVoice),
                    ))
                    onFailed?.invoke(err)
                    return@launch
                }
                // A lost POST response cannot tell us whether the PC accepted this ID.
                state = state.copy(chat = state.chat?.copy(
                    voiceDraft = ProfileVoiceDraftState(voiceId, "processing", provider = expectedStt, lookupAvailable = true, fromLiveVoice = isLiveVoice),
                ))
                var uploadConfirmed = false
                try {
                val initial = source.voiceUpload(chat.key.profileRef, chat.key.sessionId, voiceId, wavBytes, expectedStt)
                uploadConfirmed = true
                var currentObj = initial
                var status = currentObj.optString("status", "queued")
                var ticks = 0
                var consecutiveIoErrors = 0
                // Bridge VoiceInbox returns: queued -> transcribing -> draft | reviewed | failed_unknown.
                // Cold-starting local VoiceStudio container can take up to ~90s on first load.
                while (status in setOf("pending", "processing", "queued", "transcribing", "in_progress") && ticks < 120) {
                    delay(if (consecutiveIoErrors == 0) 1_000L else minOf(1_000L + consecutiveIoErrors * 250L, 2_500L))
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    try {
                        currentObj = source.voiceGet(chat.key.profileRef, chat.key.sessionId, voiceId)
                        status = currentObj.optString("status", "failed")
                        consecutiveIoErrors = 0
                    } catch (io: java.io.IOException) {
                        if (io is HttpFailure && io.code in setOf(404, 410)) throw io
                        consecutiveIoErrors++
                        if (consecutiveIoErrors >= 8) throw io
                    }
                    ticks++
                }
                if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                val provider = currentObj.optString("provider", expectedStt)
                if (status in setOf("draft", "reviewed", "ready")) {
                    val text = currentObj.optString("text").trim()
                    if (autoSend && text.isNotBlank() && canAutoSend()) {
                        // Keep the text in the current chat until durable queueing or direct acceptance.
                        val directId = "mprof-" + java.util.UUID.randomUUID()
                        state = state.copy(chat = state.chat?.copy(
                            voiceDraft = ProfileVoiceDraftState(voiceId, "ready", text, provider, directSubmissionId = directId, fromLiveVoice = isLiveVoice),
                        ))
                        val accepted = sendVoiceTurn(
                            text = text,
                            submissionIdOverride = directId,
                            isLiveVoiceTurn = isLiveVoice,
                            onOutboxPersistResult = { persisted ->
                                if (authority() == pc && state.chat?.opening == opening && state.chat?.key == chat.key) {
                                    if (persisted) {
                                        if (state.chat?.voiceDraft?.voiceId == voiceId) {
                                            state = state.copy(chat = state.chat?.copy(voiceDraft = null))
                                        }
                                        onTranscribed?.invoke(text)
                                    } else {
                                        state = state.copy(chat = state.chat?.copy(
                                            voiceDraft = ProfileVoiceDraftState(voiceId, "ready", text, provider, fromLiveVoice = isLiveVoice),
                                        ))
                                        if (!isLiveVoice) onAutoSendBlocked?.invoke(text)
                                    }
                                }
                            },
                        )
                        if (!accepted) {
                            state = state.copy(chat = state.chat?.copy(
                                voiceDraft = ProfileVoiceDraftState(voiceId, "ready", text, provider, fromLiveVoice = isLiveVoice),
                            ))
                            onAutoSendBlocked?.invoke(text)
                        }
                    } else {
                        state = state.copy(chat = state.chat?.copy(
                            voiceDraft = ProfileVoiceDraftState(voiceId, "ready", text, provider, fromLiveVoice = isLiveVoice),
                        ))
                        onTranscribed?.invoke(text)
                    }
                } else if (status in setOf("pending", "processing", "queued", "transcribing", "in_progress")) {
                    val err = profileOperationError(ProfileOperationError.STT_TIMEOUT, status = status, provider = provider)
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "timeout", "", provider, err, fromLiveVoice = isLiveVoice),
                    ))
                    if (isLiveVoice) onFailed?.invoke(err)
                } else {
                    val err = profileOperationError(ProfileOperationError.STT_FAILED, status = status, provider = provider)
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "failed", "", provider, err, fromLiveVoice = isLiveVoice),
                    ))
                    onFailed?.invoke(err)
                }
                } catch (c: CancellationException) {
                    throw c
                } catch (io: Exception) {
                    if (canRecheckVoice(io, uploadConfirmed) && authority() == pc &&
                        state.chat?.opening == opening && state.chat?.key == chat.key) {
                        val err = voiceLookupNotice()
                        state = state.copy(chat = state.chat?.copy(
                            voiceDraft = ProfileVoiceDraftState(voiceId, "timeout", "", expectedStt, err, fromLiveVoice = isLiveVoice),
                        ))
                        if (isLiveVoice) onFailed?.invoke(err)
                        return@launch
                    }
                    throw io
                }
            } catch (c: CancellationException) { throw c }
            catch (e: HttpFailure) {
                if (authority() == pc && state.chat?.opening == opening) {
                    val code = e.detail?.optString("code")
                    var err = if (e.code == 410) voiceLookupError(e).second else "Błąd STT na PC (HTTP ${e.code}, silnik: ${state.voiceProviders.sttProvider})."
                    if (e.code == 409 && code == "VOICE_PROVIDER_MISMATCH") {
                        state = state.copy(voiceProviders = state.voiceProviders.copy(loaded = false))
                        val synced = runCatching { source.voiceProviders() }.getOrNull()
                        if (synced != null && authority() == pc) {
                            state = state.copy(voiceProviders = parseVoiceProviders(synced))
                            err = "Silnik głosu na PC zmienił się — zsynchronizowano ustawienia, spróbuj ponownie."
                        } else {
                            err = "Silnik głosu na PC zmienił się, ale nie udało się pobrać aktualnych ustawień — odśwież i spróbuj ponownie."
                        }
                    }
                    if (authority() == pc && state.chat?.opening == opening) {
                        state = state.copy(chat = state.chat?.copy(
                            voiceDraft = ProfileVoiceDraftState(voiceId, "failed", "", state.voiceProviders.sttProvider, err, fromLiveVoice = isLiveVoice),
                        ))
                        onFailed?.invoke(err)
                    }
                }
            } catch (_: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    val err = "Silnik STT na PC niedostępny (bez cichego przełączenia)."
                    state = state.copy(chat = state.chat?.copy(
                        voiceDraft = ProfileVoiceDraftState(voiceId, "failed", "", state.voiceProviders.sttProvider, err, fromLiveVoice = isLiveVoice),
                    ))
                    onFailed?.invoke(err)
                }
            }
        }
    }

    fun editVoiceDraft(text: String) {
        val chat = state.chat ?: return
        val draft = chat.voiceDraft?.takeIf { it.status == "ready" } ?: return
        if (!chat.sending) state = state.copy(chat = chat.copy(voiceDraft = draft.copy(text = text, directSubmissionId = null)))
    }

    fun applyVoiceDraftToComposer() {
        val chat = state.chat ?: return
        val vd = chat.voiceDraft ?: return
        if (vd.status != "ready" || vd.text.isBlank() || chat.sending) return
        val merged = if (chat.draft.isBlank()) vd.text else "${chat.draft.trimEnd()} ${vd.text}"
        val (_, wouldTruncate) = truncateMessageTextSafe(merged)
        if (wouldTruncate) {
            val notice = localizedNotice(
                pl = "Brak miejsca w edytorze (limit 32 KiB / 32 000 znaków) — zachowano transkrypcję. Skróć lub wyślij obecny szkic.",
                en = "Not enough room in the composer (32 KiB / 32,000-char limit) — transcription kept. Shorten or send the current draft.",
                de = "Zu wenig Platz im Eingabefeld (32 KiB / 32.000 Zeichen) — Transkription behalten. Kürze oder sende den Entwurf.",
                es = "Sin espacio suficiente en el editor (límite 32 KiB / 32.000 caracteres) — transcripción conservada.",
                fr = "Espace insuffisant dans l'éditeur (limite 32 Kio / 32 000 caractères) — transcription conservée.",
            )
            state = state.copy(chat = chat.copy(draftTruncatedNotice = notice))
            return
        }
        updateDraft(merged)
        state = state.copy(chat = state.chat?.copy(voiceDraft = null))
    }

    fun clearVoiceDraft() {
        voiceJob?.cancel()
        val chat = state.chat ?: return
        state = state.copy(chat = chat.copy(voiceDraft = null))
    }

    /** Clears ONLY transient drafts produced by Live Voice so manual voice-note recovery drafts remain intact. */
    fun clearLiveVoiceDraft() {
        val chat = state.chat ?: return
        if (chat.voiceDraft?.fromLiveVoice == true) {
            voiceJob?.cancel()
            state = state.copy(chat = chat.copy(voiceDraft = null))
        }
    }

    fun speakProfileMessage(
        messageId: Any,
        autoPlay: Boolean = false,
        onAudioReady: ((ByteArray) -> Unit)? = null,
        onFailed: ((String) -> Unit)? = null,
    ) {
        val chat = state.chat ?: return
        val pc = chat.key.pc
        if (!state.enabled || !state.writesEnabled || authority() != pc) return
        val opening = chat.opening
        val reqId = "sp-${java.util.UUID.randomUUID().toString().replace("-", "").take(24)}"
        speechJob?.cancel()
        state = state.copy(chat = chat.copy(
            speech = ProfileSpeechState(reqId, messageId, "processing", state.voiceProviders.ttsProvider),
        ))
        speechJob = scope.launch {
            try {
                if (!state.voiceProviders.loaded) {
                    val provRes = source.voiceProviders()
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    state = state.copy(voiceProviders = parseVoiceProviders(provRes))
                }
                val vp = state.voiceProviders
                val expectedTts = vp.ttsProvider
                if (expectedTts == "local" && !vp.localAvailable) {
                    val err = "Lokalny silnik głosu (VoiceStudio) nie jest skonfigurowany na PC."
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, messageId, "failed", expectedTts, null, err),
                    ))
                    onFailed?.invoke(err)
                    return@launch
                }
                if (expectedTts == "elevenlabs" && !vp.elevenlabsConfigured) {
                    val err = "Silnik ElevenLabs nie jest skonfigurowany na PC."
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, messageId, "failed", expectedTts, null, err),
                    ))
                    onFailed?.invoke(err)
                    return@launch
                }
                var requested = false
                try {
                var currentObj = source.speechRequest(chat.key.profileRef, chat.key.sessionId, reqId, messageId, expectedTts)
                requested = true
                var status = currentObj.optString("status", "queued")
                var ticks = 0
                var consecutiveIoErrors = 0
                // Bridge VoiceInbox TTS returns: queued -> in_progress -> ready | failed_unknown.
                // Cold-starting local VoiceStudio TTS model can take ~2-3 min on CPU; warm is ~3s.
                while (status in setOf("pending", "processing", "queued", "in_progress", "synthesizing") && ticks < 360) {
                    delay(if (consecutiveIoErrors == 0) 1_000L else minOf(1_000L + consecutiveIoErrors * 250L, 2_500L))
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    try {
                        currentObj = source.speechGet(chat.key.profileRef, chat.key.sessionId, reqId)
                        status = currentObj.optString("status", "failed")
                        consecutiveIoErrors = 0
                    } catch (io: java.io.IOException) {
                        if (io is HttpFailure && io.code in setOf(404, 410)) throw io
                        consecutiveIoErrors++
                        if (consecutiveIoErrors >= 8) throw io
                    }
                    ticks++
                }
                if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                val provider = currentObj.optString("provider", state.voiceProviders.ttsProvider)
                if (status == "ready") {
                    val wav = source.speechAudio(chat.key.profileRef, chat.key.sessionId, reqId)
                    if (authority() != pc || state.chat?.opening != opening || state.chat?.key != chat.key) return@launch
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, messageId, "ready", provider, wav),
                    ))
                    if (autoPlay) onAudioReady?.invoke(wav)
                } else if (status in setOf("pending", "processing", "queued", "in_progress", "synthesizing")) {
                    val err = profileOperationError(ProfileOperationError.TTS_TIMEOUT, status = status, provider = provider)
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, messageId, "timeout", provider, null, err),
                    ))
                    if (autoPlay) onFailed?.invoke(err)
                } else {
                    val err = profileOperationError(ProfileOperationError.TTS_FAILED, status = status, provider = provider)
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, messageId, "failed", provider, null, err),
                    ))
                    onFailed?.invoke(err)
                }
                } catch (c: CancellationException) {
                    throw c
                } catch (io: Exception) {
                    if (requested && canRecheckVoice(io, accepted = true) && authority() == pc && state.chat?.opening == opening && state.chat?.key == chat.key) {
                        val err = localizedNotice(
                            pl = "Chwilowy błąd sieci przy odczycie wyniku TTS — dotknij „Sprawdź status”, aby pobrać audio z PC.",
                            en = "Temporary network error while polling TTS — tap \"Check status\" to fetch audio from PC.",
                            de = "Vorübergehender Netzwerkfehler beim TTS-Abruf — tippe auf „Status prüfen“.",
                            es = "Error de red temporal al consultar TTS — pulsa «Comprobar estado».",
                            fr = "Erreur réseau temporaire lors de la vérification TTS — appuyez sur « Vérifier l'état ».",
                        )
                        state = state.copy(chat = state.chat?.copy(
                            speech = ProfileSpeechState(reqId, messageId, "timeout", expectedTts, null, err),
                        ))
                        if (autoPlay) onFailed?.invoke(err)
                        return@launch
                    }
                    throw io
                }
            } catch (c: CancellationException) { throw c }
            catch (e: HttpFailure) {
                if (authority() == pc && state.chat?.opening == opening) {
                    val code = e.detail?.optString("code")
                    var err = if (e.code == 410) voiceLookupError(e).second else "Błąd TTS na PC (HTTP ${e.code}, silnik: ${state.voiceProviders.ttsProvider})."
                    if (e.code == 409 && code == "VOICE_PROVIDER_MISMATCH") {
                        state = state.copy(voiceProviders = state.voiceProviders.copy(loaded = false))
                        val synced = runCatching { source.voiceProviders() }.getOrNull()
                        if (synced != null && authority() == pc) {
                            state = state.copy(voiceProviders = parseVoiceProviders(synced))
                            err = "Silnik głosu na PC zmienił się — zsynchronizowano ustawienia, spróbuj ponownie."
                        } else {
                            err = "Silnik głosu na PC zmienił się, ale nie udało się pobrać aktualnych ustawień — odśwież i spróbuj ponownie."
                        }
                    }
                    if (authority() == pc && state.chat?.opening == opening) {
                        state = state.copy(chat = state.chat?.copy(
                            speech = ProfileSpeechState(reqId, messageId, "failed", state.voiceProviders.ttsProvider, null, err),
                        ))
                        onFailed?.invoke(err)
                    }
                }
            } catch (_: Exception) {
                if (authority() == pc && state.chat?.opening == opening) {
                    val err = "Silnik TTS na PC niedostępny (bez cichego przełączenia)."
                    state = state.copy(chat = state.chat?.copy(
                        speech = ProfileSpeechState(reqId, messageId, "failed", state.voiceProviders.ttsProvider, null, err),
                    ))
                    onFailed?.invoke(err)
                }
            }
        }
    }

    fun clearSpeech() {
        speechJob?.cancel()
        val chat = state.chat ?: return
        state = state.copy(chat = chat.copy(speech = null))
    }

    private fun isVisibleHumanOrAssistantRow(row: JSONObject): Boolean {
        val role = row.optString("role")
        if (role != "user" && role != "assistant") return false
        if (row.opt("hidden") == true) return false
        val kind = row.optString("display_kind")
        if (kind in setOf("hidden", "model_switch", "auto_continue", "personality_switch",
                "async_delegation_complete", "process_complete", "failed_turn")) return false
        val meta = row.opt("display_metadata") as? JSONObject
        if (meta?.opt("model_only") == true) return false
        val hasMedia = (meta?.optJSONArray("reply_media")?.length() ?: 0) > 0 ||
            (row.optJSONArray("attachments")?.length() ?: 0) > 0
        if (hasMedia) return true
        val content = when {
            row.has("display_content") -> row.opt("display_content")
            row.opt("text") is String -> row.opt("text")
            else -> row.opt("content")
        }
        return when (content) {
            is String -> content.isNotBlank()
            is org.json.JSONArray -> (0 until content.length()).any { idx ->
                val obj = content.optJSONObject(idx)
                obj != null && (obj.opt("text") as? String)?.isNotBlank() == true
            }
            else -> false
        }
    }

    private fun readChat(chat: ProfileChat, older: Boolean) {
        val pc = chat.key.pc
        val ref = chat.key.profileRef
        val session = chat.key.sessionId
        if (authority() != pc || state.returnToLegacy) return
        val epoch = ++chatEpoch
        chatJob?.cancel()
        val opening = if (chat.opening > 0L) chat.opening else ++chatOpeningSeq
        if (!older) clearOlderRecovery()
        val continuation = olderRecovery
        val moveOlder = moveOnOlderRetry
        val cursor = if (older) (continuation ?: chat.window)?.cursor else null
        val previousKey = state.chat?.key
        state = state.copy(chat = chat.copy(opening = opening, loading = true, unavailable = false, olderError = null))
        if (previousKey != chat.key) scheduleOutboxRetry(pc)
        fun current() = state.enabled && authority() == pc && chatEpoch == epoch && state.chat?.opening == opening
        chatJob = scope.launch {
            try {
                val first = proof(::current)
                if (first?.catalog?.any { it.ref == ref } != true) { missingChat(::current, ref); return@launch }
                // A truncated cache deliberately has hasMore without a cursor. Recover it from the live head.
                var recoveredFromStaleCursor = older && cursor == null
                var raw: JSONObject = try {
                    source.history(ref, session, cursor)
                } catch (c: CancellationException) {
                    throw c
                } catch (hf: HttpFailure) {
                    if (older && hf.code in setOf(409, 422)) {
                        recoveredFromStaleCursor = true
                        source.history(ref, session, null)
                    } else {
                        throw hf
                    }
                }
                if (!current()) return@launch
                val second = proof(::current)
                if (second?.catalog?.any { it.ref == ref } != true) { missingChat(::current, ref); return@launch }
                var owner = requireNotNull(raw.optJSONObject("owner")?.let(MobileViewOwner::read))
                require(chat.owner == null || owner.profileId == chat.owner.profileId)
                val ownerChanged = chat.owner != null && owner != chat.owner
                if (ownerChanged && older && !recoveredFromStaleCursor) {
                    require(owner == chat.owner)
                }
                val viewScope = ViewReadScope(ViewDisplayKey(session, pc.binding, ref, owner), pc.generation, opening)
                val page = MobileViewPages.read(raw, viewScope, if (recoveredFromStaleCursor) null else cursor)
                val cachedPrior = if (!older && !ownerChanged) chat.window?.takeUnless { it.browsingOlder } else null
                val rebuilding = recoveredFromStaleCursor || (continuation != null && !moveOlder)
                var window: MobileViewWindow
                var skipSmartPaging = false
                var targetMinTotalRows = 0
                if (rebuilding) {
                    window = if (recoveredFromStaleCursor) MobileViewPages.latest(page)
                        else MobileViewPages.prepend(requireNotNull(continuation), page)
                    targetMinTotalRows = (chat.window?.rows?.size ?: 0) + MobileViewPages.LIMIT
                } else if (older) {
                    val prior = requireNotNull(continuation ?: chat.window)
                    window = if (moveOlder) MobileViewPages.moveOlder(prior, page) else MobileViewPages.prepend(prior, page)
                } else if (cachedPrior != null &&
                    !(cachedPrior.hasMore && cachedPrior.cursor == null) &&
                    cachedPrior.upperBound == page.upperBound &&
                    cachedPrior.revision == page.revision &&
                    cachedPrior.rows.size >= page.rows.size &&
                    cachedPrior.rows.takeLast(page.rows.size).map { it.toString() } == page.rows.map { it.toString() }
                ) {
                    // Cache matches PC head exactly and has a live cursor (or complete history): refresh visibleHead without extra pages.
                    window = if (page.visibleHead != null && page.visibleHead != cachedPrior.visibleHead) {
                        cachedPrior.copy(visibleHead = page.visibleHead)
                    } else {
                        cachedPrior
                    }
                    skipSmartPaging = true
                } else if (cachedPrior != null && cachedPrior.hasMore && cachedPrior.cursor == null) {
                    // Truncated disk cache lost its cursor; rebuild from head with backfill to restore live pagination.
                    window = MobileViewPages.latest(page)
                    targetMinTotalRows = minOf(cachedPrior.rows.size, ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION)
                } else if (cachedPrior != null && cachedPrior.rows.size > page.rows.size) {
                    val refreshed = runCatching { MobileViewPages.refresh(cachedPrior, page) }.getOrNull()
                    if (refreshed != null) {
                        window = refreshed
                        skipSmartPaging = true
                    } else {
                        window = MobileViewPages.latest(page)
                        targetMinTotalRows = minOf(cachedPrior.rows.size, ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION)
                    }
                } else {
                    window = MobileViewPages.latest(page)
                }
                // Smart 15+15 visible paging (FR-005 / T-011): if a full raw 15-row page was dominated
                // by tool/empty-assistant noise (e.g. multi-tool thread), keep pulling older pages (max 12)
                // until real human/assistant messages appear. When Bridge already compacted operations
                // into operation_group pills, avoid redundant multi-page waterfalls on weak mobile networks.
                val hasCompactGroups = page.rows.any { it.optString("display_kind") == "operation_group" }
                val compactMinVisible = 4
                val targetVisibleCheck = if (hasCompactGroups) compactMinVisible else MobileViewPages.LIMIT
                if (!skipSmartPaging || (window.cursor != null && window.rows.count(::isVisibleHumanOrAssistantRow) < targetVisibleCheck)) {
                    val priorVisible = chat.window?.rows?.count(::isVisibleHumanOrAssistantRow) ?: 0
                    val minVisibleTarget = if (hasCompactGroups) {
                        if (older && !rebuilding && !moveOlder) priorVisible + compactMinVisible else compactMinVisible
                    } else {
                        if (older && !rebuilding && !moveOlder) priorVisible + MobileViewPages.LIMIT else MobileViewPages.LIMIT
                    }
                    window = smartBackfillIfSparse(
                        ref = ref,
                        session = session,
                        viewScope = viewScope,
                        initialWindow = window,
                        initialLastPageSize = page.sourceReturned,
                        minVisibleRows = minVisibleTarget,
                        minTotalRows = targetMinTotalRows,
                        maxExtraPages = if (hasCompactGroups) 2 else 11,
                        current = ::current,
                    )
                }
                val currentChat = state.chat ?: chat
                if (current()) {
                    val anchor = chat.window?.rows?.firstOrNull()?.let(ViewMessageId::of)
                    if (rebuilding && !ownerChanged && window.hasMore &&
                        (window.rows.size < targetMinTotalRows || (anchor != null && window.rows.none { ViewMessageId.of(it) == anchor }))) {
                        // Do not replace 195+ confirmed rows with a shorter, 12-request recovery batch.
                        olderRecovery = window
                        moveOnOlderRetry = false
                        state = state.copy(chat = currentChat.copy(loading = false, olderError = localizedNotice(
                            pl = "Historia zmieniła się. Ponów, aby kontynuować wczytywanie starszych wiadomości.",
                            en = "History changed. Retry to continue loading older messages.",
                            de = "Der Verlauf hat sich geändert. Versuche es erneut, um ältere Nachrichten weiterzuladen.",
                            es = "El historial cambió. Vuelve a intentarlo para seguir cargando mensajes anteriores.",
                            fr = "L’historique a changé. Réessayez pour continuer à charger les anciens messages.",
                        )))
                        return@launch
                    }
                    clearOlderRecovery()
                    val confirmedAt = java.time.ZonedDateTime.now()
                    state = state.copy(
                        catalog = second.catalog,
                        catalogUnavailable = false,
                        networkError = null,
                        writesEnabled = second.writesEnabled,
                        chat = currentChat.copy(
                            opening = opening,
                            window = window,
                            owner = owner,
                            loading = false,
                            olderError = null,
                            unavailable = false,
                            liveReady = !window.browsingOlder,
                            lastConfirmedAt = if (older && !recoveredFromStaleCursor) currentChat.lastConfirmedAt else confirmedAt,
                        ),
                    )
                    if (!window.browsingOlder) rememberConversationInCache(chat.key, currentChat.title, owner, window)
                    if (!older) {
                        val pendingId = state.chat?.pendingSubmissionId
                        if (pendingId != null && state.chat?.sendStatus != "unknown" && pollJob?.isActive != true) {
                            pollReceiptAndHistory(chat.key, opening, pendingId)
                        }
                        if (second.writesEnabled) {
                            refreshChatRequestsQuietly(chat.key, opening)
                            refreshSessionControlsQuietly(chat.key, opening)
                            tryAutoFlushForCurrentChat(chat.key, opening, window)
                        }
                        startLiveRefreshLoop(chat.key, opening)
                    }
                }
            } catch (c: CancellationException) { throw c }
            catch (failure: Exception) {
                val currentChat = state.chat ?: chat
                if (current()) {
                    if (older && currentChat.window != null && failure is ViewWindowLimit) {
                        moveOnOlderRetry = true
                        state = state.copy(chat = currentChat.copy(loading = false, olderError = localizedNotice(
                            pl = "Osiągnięto limit widoku. Ponów, aby przejść do starszych wiadomości. Odśwież, aby wrócić do najnowszych.",
                            en = "View limit reached. Retry to move to older messages. Refresh to return to the latest.",
                            de = "Ansichtslimit erreicht. Erneut versuchen lädt ältere Nachrichten. Aktualisieren zeigt die neuesten.",
                            es = "Límite de vista alcanzado. Reintenta para ver mensajes anteriores. Actualiza para volver a los últimos.",
                            fr = "Limite d’affichage atteinte. Réessayez pour voir les anciens messages. Actualisez pour revenir aux derniers.",
                        )))
                        return@launch
                    }
                    val transientWithCache = currentChat.window != null &&
                        (failure is java.io.IOException ||
                            failure is HttpFailure ||
                            failure is ViewPageUnavailable ||
                            failure is kotlinx.coroutines.TimeoutCancellationException)
                    if (transientWithCache) {
                        state = state.copy(chat = currentChat.copy(
                            opening = opening,
                            loading = false,
                            olderError = if (older) NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline()) else currentChat.olderError,
                            unavailable = false,
                            liveReady = false,
                        ))
                    } else {
                        state = state.copy(chat = currentChat.copy(
                            opening = opening, window = null, loading = false, unavailable = true, liveReady = false))
                    }
                }
            }
        }
    }

    private fun missingChat(current: () -> Boolean, ref: String) {
        if (!current()) return
        closeChat()
        state = state.copy(catalog = state.catalog.filterNot { it.ref == ref }, inventory = state.inventory - ref,
            failedProfiles = state.failedProfiles - ref)
        refresh()
    }

    private suspend fun proof(current: () -> Boolean): ProofResult? {
        if (!current()) return null
        val supported = try { source.supported() }
        catch (c: CancellationException) { throw c }
        catch (failure: Exception) { if (current()) unavailable(NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline())); return null }
        if (!current()) return null
        if (!supported) {
            // Protocol compatibility is checked separately. A failed catalog probe can omit this flag.
            // Hide the old view until a fresh grant, without treating it as an explicit wipe.
            flushDirtyDraftsBeforeLock()
            cancelReads()
            cacheHelper.clearTransientRam(privateProfilesProvider())
            org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
            org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
            onClearVideoCache()
            state = ProfileReadState(
                enabled = true,
                returnToLegacy = true,
                catalogUnavailable = true,
                networkError = localizedNotice(
                    pl = "Lista profili jest niedostępna. Sprawdź Hermes Desktop i spróbuj ponownie.",
                    en = "Profile list unavailable. Check Hermes Desktop and try again.",
                    de = "Profilliste nicht verfügbar. Prüfe Hermes Desktop und versuche es erneut.",
                    es = "Lista de perfiles no disponible. Revisa Hermes Desktop e inténtalo de nuevo.",
                    fr = "Liste des profils indisponible. Vérifiez Hermes Desktop et réessayez.",
                ),
                queued = state.queued,
            )
            return null
        }
        val writes = try { source.writesSupported() }
        catch (c: CancellationException) { throw c }
        catch (_: Exception) { false }
        val catalog = try { profileCatalog(source.catalog()) }
        catch (c: CancellationException) { throw c }
        catch (failure: Exception) { if (current()) unavailable(NetworkErrorFormatter.format(failure, phoneOnline = isNetworkOnline())); return null }
        return if (current()) ProofResult(catalog, writes) else null
    }

    private fun unavailable(reason: String? = null) {
        cancelReads(preserveActiveMediaAndLive = true)
        // Keep already-loaded catalog, inventory, and active chat window visible while offline/reconnecting.
        state = state.copy(
            enabled = true,
            loading = false,
            checkingConnection = false,
            pushTesting = false,
            pushTestStatus = state.pushTestStatus.takeUnless { state.pushTesting },
            pushPreferences = state.pushPreferences.copy(loading = false),
            voiceProviders = state.voiceProviders.copy(loading = false),
            catalogUnavailable = true,
            networkError = reason ?: state.networkError,
            chat = state.chat?.copy(
                loading = false,
                liveReady = false,
                skillsLoading = false,
                steering = false,
                unavailable = state.chat?.window == null,
                operationGroups = clearOperationGroupLoading(state.chat?.operationGroups.orEmpty()),
            ),
        )
    }

    private fun profileCatalog(body: JSONObject): List<LocalProfile> {
        val array = requireNotNull(body.optJSONArray("profiles"))
        require(array.length() <= 513) // Stock supports the default profile plus 512 named profiles.
        val profiles = (0 until array.length()).map { i ->
            val obj = array.getJSONObject(i)
            val ref = obj.opt("profile_ref") as? String ?: error("Missing profile ref")
            val label = obj.opt("label") as? String ?: error("Missing label")
            require(validLocalProfileRef(ref))
            require(label.isNotBlank() && label.length <= 512)
            LocalProfile(ref, label)
        }
        require(profiles.map { it.ref }.distinct().size == profiles.size)
        return profiles
    }

    private fun readInventory(body: JSONObject, pc: ProfileReadAuthority, ref: String, prior: ProfileInventory?): ProfileInventory {
        val array = requireNotNull(body.optJSONArray("sessions"))
        require(array.length() <= 100)
        val coverage = if (body.opt("pagination_available") == false) {
            // Stock sets pagination_available from next_cursor, including on the final page of a series.
            require(prior == null || (prior.cursor != null && body.opt("has_more") == false && body.opt("complete") == true))
            require(body.opt("coverage") is String && body.opt("next_cursor") == JSONObject.NULL)
            require(body.opt("has_more") is Boolean && body.opt("complete") is Boolean &&
                body.getBoolean("has_more") != body.getBoolean("complete"))
            SourceCoverage.read(body)
        } else PageCoverage.read(body, prior?.cursor)
        require(coverage.cursor == null || coverage.cursor.length <= 16384 && MobileViewPages.opaque(coverage.cursor))
        val rows = (0 until array.length()).map { i ->
            val data = array.getJSONObject(i)
            val id = data.opt("session_id") as? String ?: error("Missing session ID")
            require(id.length <= 2048 && id.isNotBlank() && MobileViewPages.opaque(id))
            val meta = JSONObject().put("session_id", id)
            for (field in listOf("title", "state", "source", "started_at", "last_active", "pinned", "unread", "archived", "project_id", "project_name", "pending_approvals", "pending_clarifies", "needs_input", "active_tool")) {
                val value = data.opt(field)
                if (value is String && value.length <= 4096 || value is Number || value is Boolean) meta.put(field, value)
            }
            ProfileConversation(ProfileConversationKey(pc, ref, id), meta)
        }
        require(rows.map { it.key }.distinct().size == rows.size)
        val pages = (prior?.pages ?: 0) + 1
        val merged = (prior?.rows.orEmpty() + rows).associateBy { it.key }.values.toList()
        return ProfileInventory(merged, if (pages < MAX_INVENTORY_PAGES) coverage.cursor else null, !coverage.complete, pages)
    }
}
