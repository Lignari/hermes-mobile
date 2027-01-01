package org.hermesmobile.app.voice

import android.Manifest
import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.os.Build
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.hermesmobile.app.data.LocalProfileReads
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.ui.LiveVoicePhase
import org.hermesmobile.app.ui.localizedText

/**
 * Owns PCM16 WAV capture (16 kHz mono, 60 FPS dB metering), on-device VAD (~1.5 s silence),
 * Live Voice Chat hands-free phase loop, Bluetooth/AudioFocus auto-pause, optional explicit FGS
 * for background app switches while the screen stays unlocked and awake (locking stops Live Voice),
 * and MediaPlayer WAV playback outside MainActivity.
 */
internal class ProfileVoiceSessionController(
    private val context: Context,
    private val scope: CoroutineScope,
    private val profileReads: () -> LocalProfileReads,
    private val onRequestMicPermission: () -> Unit,
    private val onRequestNotificationPermission: () -> Unit = {},
    private val onBackgroundKeepAliveChanged: (Boolean) -> Unit = {},
    private val onError: (String) -> Unit,
    private val isSealedActive: () -> Boolean = { false },
) {
    var isRecording by mutableStateOf(false)
        private set
    var isManualRecordingPaused by mutableStateOf(false)
        private set
    var manualPauseReason by mutableStateOf<String?>(null)
        private set
    var elapsedMs by mutableStateOf(0L)
        private set
    var liveLevel by mutableStateOf(0f)
        private set
    var isPlayingSpeech by mutableStateOf(false)
        private set
    var liveVoicePhase by mutableStateOf(LiveVoicePhase.IDLE)
        private set
    var liveVoiceError by mutableStateOf<String?>(null)
        private set
    var localVadEnabled by mutableStateOf(true)
        private set
    var backgroundFgsEnabled by mutableStateOf(false)
        private set
    var vadSpeechDetected by mutableStateOf(false)
        private set
    var vadSilenceProgress by mutableStateOf(0f)
        private set
    var pauseReason by mutableStateOf<String?>(null)
        private set
    var isMicMuted by mutableStateOf(false)
        private set
    var awaitingManualLiveConfirm by mutableStateOf(false)
        private set

    private enum class PendingMicAction { NONE, VOICE_NOTE, LIVE_VOICE, BACKGROUND_FGS }

    private class CaptureSession(
        val generation: Long,
        val recorder: AudioRecord,
        val liveMode: Boolean,
        val expectedKey: ProfileConversationKey,
        val expectedOpening: Long,
        initialAutoSend: Boolean,
        val priorPcm: ByteArray? = null,
        val priorElapsedMs: Long = 0L,
    ) {
        val active = AtomicBoolean(true)
        val cancelled = AtomicBoolean(false)
        val pauseKeepInRam = AtomicBoolean(false)
        val autoSend = AtomicBoolean(initialAutoSend)
        val cleanedUp = AtomicBoolean(false)
    }

    private fun cleanupCapture(session: CaptureSession, asyncRelease: Boolean = false) {
        if (session.cleanedUp.compareAndSet(false, true)) {
            session.active.set(false)
            if (asyncRelease) {
                scope.launch(Dispatchers.IO) {
                    runCatching { session.recorder.stop() }
                    runCatching { session.recorder.release() }
                }
            } else {
                runCatching { session.recorder.stop() }
                runCatching { session.recorder.release() }
            }
        }
        activeCapture.compareAndSet(session, null)
    }

    fun shouldKeepAliveInBackground(): Boolean =
        !isSealedActive() &&
            backgroundFgsEnabled &&
            VoiceServiceBridge.isForegroundRunning &&
            liveVoicePhase != LiveVoicePhase.IDLE &&
            hasMicPermission() &&
            (Build.VERSION.SDK_INT < 33 || hasNotificationPermission())

    private var activityVisible = false
    private val controllerDisposed = AtomicBoolean(false)
    private val captureGeneration = java.util.concurrent.atomic.AtomicLong(0L)
    private val liveSessionGen = java.util.concurrent.atomic.AtomicLong(0L)
    private val liveTurnGen = java.util.concurrent.atomic.AtomicLong(0L)
    private var pausedManualPcm: ByteArray? = null
    private var pausedManualKey: ProfileConversationKey? = null
    private var pausedManualOpening: Long? = null
    private var pausedManualElapsedMs: Long = 0L
    private var pendingLiveManualPcm: ByteArray? = null
    private var pendingLiveManualKey: ProfileConversationKey? = null
    private var pendingLiveManualOpening: Long? = null
    private var pendingMicAction = PendingMicAction.NONE
    private var captureJob: Job? = null
    private val activeCapture = AtomicReference<CaptureSession?>(null)
    private var pauseCb: (() -> Unit)? = null
    private var resumeCb: (() -> Unit)? = null
    private var stopCb: (() -> Unit)? = null
    private var fgLostCb: (() -> Unit)? = null
    private var speechPlayer: MediaPlayer? = null
    private var liveChatKey: ProfileConversationKey? = null
    private var liveChatOpening: Long? = null
    private val vad = LocalVoiceActivityDetector()
    private val floatingOverlay by lazy {
        VoiceFloatingOverlay(
            context = context.applicationContext,
            onToggleMute = { scope.launch(Dispatchers.Main) { toggleLiveMicMute() } },
            onEndCall = { scope.launch(Dispatchers.Main) { stopLiveVoiceChat() } },
            onReturnToApp = {
                val intent = Intent(context.applicationContext, org.hermesmobile.app.MainActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
                }
                runCatching { context.applicationContext.startActivity(intent) }
            },
        )
    }

    fun hasOverlayPermission(): Boolean =
        runCatching { Settings.canDrawOverlays(context.applicationContext) }.getOrDefault(false)

    private fun isScreenLockedNow(): Boolean {
        val pm = context.applicationContext.getSystemService(PowerManager::class.java)
        val km = context.applicationContext.getSystemService(KeyguardManager::class.java)
        return pm?.isInteractive == false || km?.isKeyguardLocked == true
    }

    private fun syncFloatingOverlay() {
        val show = VoiceFloatingOverlayPolicy.shouldShowOverlay(
            isAppInBackground = !activityVisible,
            isScreenLocked = isScreenLockedNow(),
            isSealedProfile = isSealedActive(),
            phase = liveVoicePhase,
            hasOverlayPermission = hasOverlayPermission(),
        )
        if (!show) {
            floatingOverlay.dismiss()
            return
        }
        val status = fgsStatusText(liveVoicePhase, localVadEnabled).orEmpty()
        floatingOverlay.showOrUpdate(
            statusText = status,
            level = if (liveVoicePhase == LiveVoicePhase.LISTENING) liveLevel else 0f,
            paused = isMicMuted || liveVoicePhase == LiveVoicePhase.PAUSED,
        )
    }

    private fun clearPausedManualBuffer() {
        pausedManualPcm?.fill(0)
        pausedManualPcm = null
        pausedManualKey = null
        pausedManualOpening = null
        pausedManualElapsedMs = 0L
        isManualRecordingPaused = false
        manualPauseReason = null
    }

    private fun clearPendingLiveManualBuffer() {
        pendingLiveManualPcm?.fill(0)
        pendingLiveManualPcm = null
        pendingLiveManualKey = null
        pendingLiveManualOpening = null
        awaitingManualLiveConfirm = false
    }

    private val audioGuard = VoiceAudioGuard(
        context = context,
        activeDeviceIdsProvider = {
            setOfNotNull(
                runCatching { activeCapture.get()?.recorder?.routedDevice?.id }.getOrNull(),
                runCatching { speechPlayer?.routedDevice?.id }.getOrNull(),
            )
        },
        isAudioActiveProvider = {
            isRecording || isPlayingSpeech || activeCapture.get() != null
        },
        onDuckChanged = { ducked ->
            val vol = if (ducked) 0.25f else 1.0f
            runCatching { speechPlayer?.setVolume(vol, vol) }
        },
        onPauseRequired = { reason ->
            if (liveVoicePhase != LiveVoicePhase.IDLE) {
                pauseLiveVoiceChat(reason)
            } else if (isRecording) {
                if (isSealedActive()) {
                    cancelCapture()
                } else {
                    pauseManualRecording(reason)
                }
                stopSpeech()
                onError(reason)
            } else if (isPlayingSpeech) {
                stopSpeech()
                onError(reason)
            }
        },
    )

    init {
        bindServiceCallbacks()
    }

    fun bindServiceCallbacks() {
        val onPause: () -> Unit = {
            scope.launch(Dispatchers.Main) {
                if (liveVoicePhase != LiveVoicePhase.IDLE && liveVoicePhase != LiveVoicePhase.PAUSED) {
                    pauseLiveVoiceChat()
                }
            }
        }
        val onResume: () -> Unit = {
            scope.launch(Dispatchers.Main) {
                if (liveVoicePhase == LiveVoicePhase.PAUSED) {
                    resumeLiveVoiceChat()
                }
            }
        }
        val onStop: () -> Unit = {
            scope.launch(Dispatchers.Main) { stopLiveVoiceChat() }
        }
        val onFgLost: () -> Unit = {
            scope.launch(Dispatchers.Main) {
                if (!activityVisible) {
                    stopLiveVoiceChat()
                }
            }
        }
        pauseCb = onPause
        resumeCb = onResume
        stopCb = onStop
        fgLostCb = onFgLost
        VoiceServiceBridge.onPause = onPause
        VoiceServiceBridge.onResume = onResume
        VoiceServiceBridge.onStop = onStop
        VoiceServiceBridge.onForegroundLost = onFgLost
    }

    fun setActivityVisible(visible: Boolean) {
        activityVisible = visible
        if (visible) {
            floatingOverlay.dismiss()
            if (liveVoicePhase == LiveVoicePhase.IDLE) {
                onBackgroundKeepAliveChanged(false)
            }
        }
    }

    private val manualPausePending = java.util.concurrent.atomic.AtomicBoolean(false)

    internal fun fgsStatusText(phase: LiveVoicePhase, vadOn: Boolean): String? = when (phase) {
        LiveVoicePhase.LISTENING -> if (vadOn) {
            localizedText("Słucham (lokalny VAD aktywny)…", "Listening (local VAD active)…", "Höre zu (lokales VAD aktiv)…", "Escuchando (VAD local activo)…", "Écoute en cours (VAD local actif)…")
        } else {
            localizedText("Słucham (tryb ręczny — bez VAD)…", "Listening (manual mode — VAD off)…", "Höre zu (manueller Modus — VAD aus)…", "Escuchando (modo manual — sin VAD)…", "Écoute en cours (mode manuel — VAD désactivé)…")
        }
        LiveVoicePhase.TRANSCRIBING -> localizedText("Transkrypcja mowy na PC…", "Transcribing speech on PC…", "Sprachtranskription auf PC…", "Transcribiendo voz en PC…", "Transcription vocale sur PC…")
        LiveVoicePhase.THINKING -> localizedText("Hermes przygotowuje odpowiedź…", "Hermes is preparing a reply…", "Hermes bereitet eine Antwort vor…", "Hermes está preparando una respuesta…", "Hermes prépare une réponse…")
        LiveVoicePhase.SPEAKING -> localizedText("Odtwarzanie odpowiedzi…", "Playing reply…", "Antwort wird abgespielt…", "Reproduciendo respuesta…", "Lecture de la réponse…")
        LiveVoicePhase.PAUSED -> localizedText("Wstrzymano — kliknij Wznów", "Paused — tap Resume", "Pausiert — tippe auf Fortsetzen", "En pausa — toca Reanudar", "En pause — appuyez sur Reprendre")
        LiveVoicePhase.IDLE -> null
    }

    fun toggleLocalVad() {
        localVadEnabled = !localVadEnabled
        if (!localVadEnabled) {
            vadSpeechDetected = false
            vadSilenceProgress = 0f
        }
        if (liveVoicePhase == LiveVoicePhase.LISTENING) {
            syncForegroundService()
        }
    }

    fun toggleBackgroundFgs() {
        if (backgroundFgsEnabled) {
            backgroundFgsEnabled = false
            VoiceForegroundService.stop(context)
            onBackgroundKeepAliveChanged(false)
            return
        }
        val missing = VoiceFgsPolicy.missingRequirementMessage(
            explicitlyEnabled = true,
            activityVisible = activityVisible,
            hasMicPermission = hasMicPermission(),
            hasNotificationPermission = hasNotificationPermission(),
        )
        if (missing != null) {
            if (Build.VERSION.SDK_INT >= 33 && !hasNotificationPermission()) {
                onRequestNotificationPermission()
            } else if (!hasMicPermission()) {
                pendingMicAction = PendingMicAction.BACKGROUND_FGS
                onRequestMicPermission()
            }
            liveVoiceError = missing
            onError(missing)
            return
        }
        backgroundFgsEnabled = true
        liveVoiceError = null
        syncForegroundService()
    }

    fun onMicPermissionResult(granted: Boolean) {
        val action = pendingMicAction
        pendingMicAction = PendingMicAction.NONE
        if (granted) {
            when (action) {
                PendingMicAction.LIVE_VOICE -> startLiveVoiceTurn()
                PendingMicAction.VOICE_NOTE -> {
                    val vdStatus = profileReads().state.chat?.voiceDraft?.status
                    if (vdStatus !in setOf("processing", "ready", "timeout")) {
                        if (isManualRecordingPaused) resumeManualRecording() else startCapture(liveMode = false)
                    }
                }
                PendingMicAction.BACKGROUND_FGS -> toggleBackgroundFgs()
                PendingMicAction.NONE -> Unit
            }
        } else {
            if (action == PendingMicAction.LIVE_VOICE) {
                liveVoicePhase = LiveVoicePhase.IDLE
            }
            onError(
                localizedText(
                    pl = "Brak uprawnienia do mikrofonu.",
                    en = "Microphone permission denied.",
                    de = "Mikrofonberechtigung verweigert.",
                    es = "Permiso de micrófono denegado.",
                    fr = "Autorisation du microphone refusée.",
                ),
            )
        }
    }

    private fun voiceConfigError(needTts: Boolean): String? {
        val vp = profileReads().state.voiceProviders
        if (!vp.loaded) {
            profileReads().refreshVoiceProviders()
            return localizedText(
                pl = "Sprawdzanie konfiguracji głosu na PC — spróbuj ponownie za chwilę.",
                en = "Checking PC voice configuration — please try again in a moment.",
                de = "PC-Sprachkonfiguration wird geprüft — bitte gleich erneut versuchen.",
                es = "Comprobando configuración de voz en PC — inténtalo en un momento.",
                fr = "Vérification de la configuration vocale sur PC — réessayez dans un instant.",
            )
        }
        if ((vp.sttProvider == "local" || (needTts && vp.ttsProvider == "local")) && !vp.localAvailable) {
            return localizedText(
                pl = "Lokalny silnik głosu (VoiceStudio) nie jest skonfigurowany na PC. Ustaw voice_studio_dir w desktop/desktop-app.json lub przełącz na ElevenLabs w Ustawieniach.",
                en = "Local voice engine (VoiceStudio) is not configured on PC. Set voice_studio_dir in desktop/desktop-app.json or switch to ElevenLabs in Settings.",
                de = "Lokale Sprach-Engine (VoiceStudio) ist auf dem PC nicht konfiguriert. Setze voice_studio_dir in desktop/desktop-app.json oder wechsle in den Einstellungen zu ElevenLabs.",
                es = "El motor de voz local (VoiceStudio) no está configurado en el PC. Configura voice_studio_dir en desktop/desktop-app.json o cambia a ElevenLabs en Ajustes.",
                fr = "Le moteur vocal local (VoiceStudio) n'est pas configuré sur le PC. Définissez voice_studio_dir dans desktop/desktop-app.json ou passez à ElevenLabs dans les Paramètres.",
            )
        }
        if ((vp.sttProvider == "elevenlabs" || (needTts && vp.ttsProvider == "elevenlabs")) && !vp.elevenlabsConfigured) {
            return localizedText(
                pl = "Silnik ElevenLabs nie jest skonfigurowany na PC.",
                en = "ElevenLabs engine is not configured on PC.",
                de = "ElevenLabs ist auf dem PC nicht konfiguriert.",
                es = "ElevenLabs no está configurado en el PC.",
                fr = "ElevenLabs n'est pas configuré sur le PC.",
            )
        }
        return null
    }

    fun startVoiceNote() {
        if (isRecording || liveVoicePhase != LiveVoicePhase.IDLE) return
        val currentChat = profileReads().state.chat ?: return
        if (currentChat.voiceDraft?.status in setOf("processing", "ready", "timeout")) {
            onError(
                localizedText(
                    pl = "Najpierw wstaw lub odrzuć bieżący szkic głosowy przed nowym nagraniem.",
                    en = "Insert or dismiss the current voice draft before starting a new recording.",
                    de = "Füge zuerst den aktuellen Sprachentwurf ein oder verwirf ihn.",
                    es = "Inserta o descarta el borrador de voz actual antes de grabar de nuevo.",
                    fr = "Insérez ou supprimez le brouillon vocal actuel avant un nouvel enregistrement.",
                ),
            )
            return
        }
        voiceConfigError(needTts = false)?.let { msg ->
            onError(msg)
            return
        }
        clearPausedManualBuffer()
        if (!hasMicPermission()) {
            pendingMicAction = PendingMicAction.VOICE_NOTE
            onRequestMicPermission()
        } else {
            startCapture(liveMode = false)
        }
    }

    fun resumeManualRecording() {
        if (!isManualRecordingPaused || isRecording || liveVoicePhase != LiveVoicePhase.IDLE) return
        val currentChat = profileReads().state.chat
        if (isSealedActive() || currentChat == null || currentChat.key != pausedManualKey || currentChat.opening != pausedManualOpening) {
            clearPausedManualBuffer()
            return
        }
        val prior = pausedManualPcm
        if (prior == null || prior.size >= MAX_MANUAL_PCM_BYTES) {
            stopCapture(autoSend = false)
            return
        }
        if (!hasMicPermission()) {
            pendingMicAction = PendingMicAction.VOICE_NOTE
            onRequestMicPermission()
            return
        }
        val priorElapsed = pausedManualElapsedMs
        // R15-05: Only detach pausedManualPcm AFTER startCapture() confirms microphone acquisition succeeded.
        val started = startCapture(liveMode = false, priorPcm = prior, priorElapsedMs = priorElapsed)
        if (started) {
            pausedManualPcm = null
            pausedManualKey = null
            pausedManualOpening = null
            pausedManualElapsedMs = 0L
            isManualRecordingPaused = false
            manualPauseReason = null
        }
    }

    fun pauseManualRecording(reason: String? = null) {
        if (isSealedActive()) {
            cancelCapture()
            return
        }
        val session = activeCapture.get()
        if (session == null || session.liveMode) return
        manualPauseReason = reason ?: localizedText(
            pl = "Nagranie wstrzymane w pamięci RAM — dotknij Wznów, aby kontynuować.",
            en = "Recording paused in RAM — tap Resume to continue.",
            de = "Aufnahme im RAM pausiert — tippe auf Fortsetzen.",
            es = "Grabación en pausa en RAM — toca Reanudar para continuar.",
            fr = "Enregistrement en pause en RAM — appuyez sur Reprendre.",
        )
        // R15-04: Mark synchronous pending-pause flag so a second stopSessionForLock() before Main handoff never cancels PCM.
        manualPausePending.set(true)
        session.pauseKeepInRam.set(true)
        session.active.set(false)
        isRecording = false
    }

    fun startLiveVoiceChat() {
        bindServiceCallbacks()
        liveVoiceError = null
        pauseReason = null
        val currentChat = profileReads().state.chat ?: return
        if (currentChat.voiceDraft?.status in setOf("processing", "ready", "timeout")) {
            val msg = localizedText(
                pl = "Najpierw wstaw, sprawdź lub odrzuć bieżący szkic głosowy przed uruchomieniem Live Voice.",
                en = "Insert, check, or dismiss the current voice draft before starting Live Voice.",
                de = "Füge zuerst den aktuellen Sprachentwurf ein, prüfe oder verwirf ihn vor Live Voice.",
                es = "Inserta, comprueba o descarta el borrador de voz actual antes de iniciar Live Voice.",
                fr = "Insérez, vérifiez ou supprimez le brouillon vocal actuel avant de démarrer Live Voice.",
            )
            liveVoiceError = msg
            onError(msg)
            return
        }
        if (currentChat.sending || currentChat.pendingSubmissionId != null) {
            val msg = localizedText(
                pl = "Poczekaj na zakończenie bieżącej wysyłki przed uruchomieniem Live Voice.",
                en = "Wait for the current send to finish before starting Live Voice.",
                de = "Warte, bis der aktuelle Versand abgeschlossen ist.",
                es = "Espera a que termine el envío actual antes de iniciar Live Voice.",
                fr = "Attendez la fin de l'envoi actuel avant de démarrer Live Voice.",
            )
            liveVoiceError = msg
            onError(msg)
            return
        }
        voiceConfigError(needTts = true)?.let { msg ->
            liveVoiceError = msg
            onError(msg)
            return
        }
        clearPausedManualBuffer()
        liveSessionGen.incrementAndGet()
        liveChatKey = currentChat.key
        liveChatOpening = currentChat.opening
        if (!hasMicPermission()) {
            pendingMicAction = PendingMicAction.LIVE_VOICE
            onRequestMicPermission()
        } else {
            startLiveVoiceTurn()
        }
    }

    fun toggleLiveVoicePause() {
        if (liveVoicePhase == LiveVoicePhase.PAUSED) {
            isMicMuted = false
            resumeLiveVoiceChat()
        } else if (liveVoicePhase != LiveVoicePhase.IDLE) {
            pauseLiveVoiceChat(
                localizedText(
                    pl = "Wstrzymano sesję Live Voice Chat — kliknij Wznów, aby kontynuować.",
                    en = "Live Voice Chat paused — tap Resume to continue.",
                    de = "Live Voice Chat pausiert — tippe auf Fortsetzen.",
                    es = "Live Voice Chat en pausa — toca Reanudar para continuar.",
                    fr = "Live Voice Chat en pause — appuyez sur Reprendre.",
                ),
            )
        }
    }

    /**
     * Floating overlay mic mute toggle (L6):
     * - While LISTENING: mutes mic and pauses capture.
     * - While TRANSCRIBING/THINKING/SPEAKING: toggles mic mute WITHOUT aborting reply or TTS playback;
     *   when playback completes, muted state transitions to PAUSED instead of reopening the microphone.
     * - While PAUSED: unmutes and resumes listening.
     */
    fun toggleLiveMicMute() {
        when (liveVoicePhase) {
            LiveVoicePhase.PAUSED -> {
                isMicMuted = false
                resumeLiveVoiceChat()
            }
            LiveVoicePhase.LISTENING -> {
                isMicMuted = true
                pauseLiveVoiceChat(
                    localizedText(
                        pl = "Mikrofon wyciszony — kliknij Wznów, aby mówić dalej.",
                        en = "Microphone muted — tap Resume to continue speaking.",
                        de = "Mikrofon stummgeschaltet — tippe auf Fortsetzen.",
                        es = "Micrófono silenciado — toca Reanudar para seguir hablando.",
                        fr = "Micro coupé — appuyez sur Reprendre pour continuer.",
                    ),
                )
            }
            LiveVoicePhase.TRANSCRIBING, LiveVoicePhase.THINKING, LiveVoicePhase.SPEAKING -> {
                isMicMuted = !isMicMuted
                syncFloatingOverlay()
            }
            LiveVoicePhase.IDLE -> Unit
        }
    }

    fun pauseLiveVoiceChat(reason: String? = null) {
        if (liveVoicePhase == LiveVoicePhase.IDLE) return
        clearPendingLiveManualBuffer()
        liveTurnGen.incrementAndGet()
        profileReads().onAssistantTurnCompleted = null
        profileReads().onAssistantTurnFailed = null
        profileReads().cancelVoiceTranscription()
        profileReads().clearLiveVoiceDraft()
        profileReads().cancelSpeechSynthesis()
        liveVoicePhase = LiveVoicePhase.PAUSED
        pauseReason = reason ?: localizedText(
            pl = "Sesja Live Voice Chat została wstrzymana.",
            en = "Live Voice Chat session paused.",
            de = "Live Voice Chat-Sitzung pausiert.",
            es = "Sesión de Live Voice Chat en pausa.",
            fr = "Session Live Voice Chat en pause.",
        )
        cancelCapture()
        stopSpeech()
        audioGuard.abandonFocus()
        vadSpeechDetected = false
        vadSilenceProgress = 0f
        syncForegroundService()
    }

    fun resumeLiveVoiceChat() {
        if (liveVoicePhase != LiveVoicePhase.PAUSED) return
        clearPendingLiveManualBuffer()
        val currentChat = profileReads().state.chat ?: return
        if (currentChat.voiceDraft?.status in setOf("processing", "ready", "timeout")) {
            val msg = localizedText(
                pl = "Najpierw wstaw, sprawdź lub odrzuć bieżący szkic głosowy przed wznowieniem Live Voice.",
                en = "Insert, check, or dismiss the current voice draft before resuming Live Voice.",
                de = "Füge zuerst den aktuellen Sprachentwurf ein, prüfe oder verwirf ihn vor dem Fortsetzen.",
                es = "Inserta, comprueba o descarta el borrador de voz actual antes de reanudar Live Voice.",
                fr = "Insérez, vérifiez ou supprimez le brouillon vocal actuel avant de reprendre Live Voice.",
            )
            liveVoiceError = msg
            onError(msg)
            return
        }
        if (currentChat.sending || currentChat.pendingSubmissionId != null) {
            val msg = localizedText(
                pl = "Poczekaj na zakończenie bieżącej wysyłki przed uruchomieniem Live Voice.",
                en = "Wait for the current send to finish before starting Live Voice.",
                de = "Warte, bis der aktuelle Versand abgeschlossen ist.",
                es = "Espera a que termine el envío actual antes de iniciar Live Voice.",
                fr = "Attendez la fin de l'envoi actuel avant de démarrer Live Voice.",
            )
            liveVoiceError = msg
            onError(msg)
            return
        }
        voiceConfigError(needTts = true)?.let { msg ->
            liveVoiceError = msg
            pauseReason = msg
            onError(msg)
            return
        }
        if (!hasMicPermission()) {
            pendingMicAction = PendingMicAction.LIVE_VOICE
            onRequestMicPermission()
            return
        }
        pauseReason = null
        isMicMuted = false
        liveVoiceError = null
        liveChatKey = currentChat.key
        liveChatOpening = currentChat.opening
        startLiveVoiceTurn()
    }

    fun onLiveVoicePrimaryAction() {
        when (liveVoicePhase) {
            LiveVoicePhase.LISTENING -> stopCapture(autoSend = true)
            LiveVoicePhase.SPEAKING -> {
                isMicMuted = false
                liveTurnGen.incrementAndGet()
                profileReads().cancelSpeechSynthesis()
                stopSpeech()
                startLiveVoiceTurn()
            }
            LiveVoicePhase.PAUSED -> resumeLiveVoiceChat()
            LiveVoicePhase.IDLE -> startLiveVoiceTurn()
            else -> Unit
        }
    }

    fun stopLiveVoiceChat() {
        clearPendingLiveManualBuffer()
        liveSessionGen.incrementAndGet()
        liveTurnGen.incrementAndGet()
        profileReads().onAssistantTurnCompleted = null
        profileReads().onAssistantTurnFailed = null
        profileReads().cancelVoiceTranscription()
        profileReads().clearLiveVoiceDraft()
        profileReads().cancelSpeechSynthesis()
        liveVoicePhase = LiveVoicePhase.IDLE
        liveVoiceError = null
        pauseReason = null
        isMicMuted = false
        liveChatKey = null
        liveChatOpening = null
        pendingMicAction = PendingMicAction.NONE
        vadSpeechDetected = false
        vadSilenceProgress = 0f
        cancelCapture()
        stopSpeech()
        audioGuard.deactivate()
        VoiceForegroundService.stop(context)
        floatingOverlay.dismiss()
        onBackgroundKeepAliveChanged(false)
    }

    /**
     * Called from MainActivity.onStop():
     * - Manual voice note pauses in RAM on normal profiles and wipes immediately on Sealed (R14-68).
     * - Live Voice Chat with explicit FGS keeps running/paused in background with ongoing notification (R14-44).
     */
    fun onActivityStop() {
        activityVisible = false
        if (isSealedActive()) {
            stopSessionForLock()
            return
        }
        if (liveVoicePhase == LiveVoicePhase.IDLE) {
            if (isRecording) {
                pauseManualRecording()
            }
            stopSpeech()
            audioGuard.deactivate()
            onBackgroundKeepAliveChanged(false)
            return
        }
        val canKeepAlive = shouldKeepAliveInBackground()
        if (canKeepAlive) {
            onBackgroundKeepAliveChanged(true)
            syncForegroundService()
            syncFloatingOverlay()
        } else {
            floatingOverlay.dismiss()
            onBackgroundKeepAliveChanged(false)
            if (liveVoicePhase != LiveVoicePhase.PAUSED) {
                pauseLiveVoiceChat(
                    localizedText(
                        pl = "Wstrzymano po wyjściu z aplikacji — włącz „W tle (FGS)”, aby kontynuować przy schowanej aplikacji (odblokowany ekran).",
                        en = "Paused after leaving the app — enable Background (FGS) to continue while minimized (unlocked screen).",
                        de = "Nach Verlassen der App pausiert — aktiviere Hintergrund (FGS) zum Fortfahren.",
                        es = "En pausa al salir de la app — activa Segundo plano (FGS) para continuar.",
                        fr = "En pause après avoir quitté l'app — activez Arrière-plan (FGS) pour continuer.",
                    ),
                )
            }
            VoiceForegroundService.stop(context)
        }
    }

    fun cancelCapture() {
        manualPausePending.set(false)
        captureGeneration.incrementAndGet()
        clearPausedManualBuffer()
        clearPendingLiveManualBuffer()
        val session = activeCapture.get()
        if (session != null) {
            session.cancelled.set(true)
            session.pauseKeepInRam.set(false)
            session.active.set(false)
        }
        captureJob?.cancel()
        if (session != null) {
            cleanupCapture(session, asyncRelease = true)
        }
        if (activeCapture.get() == null) {
            isRecording = false
            liveLevel = 0f
            vadSilenceProgress = 0f
            elapsedMs = 0L
            if (liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) {
                audioGuard.deactivate()
            }
        }
    }

    fun stopCapture(autoSend: Boolean = false) {
        val session = activeCapture.get()
        if (session != null) {
            session.cancelled.set(false)
            session.pauseKeepInRam.set(false)
            session.autoSend.set(autoSend)
            session.active.set(false)
            isRecording = false
            return
        }
        // Finalize a paused in-RAM manual recording (R14-68).
        val buffered = pausedManualPcm
        val expectedKey = pausedManualKey
        val expectedOpening = pausedManualOpening
        if (isManualRecordingPaused && buffered != null && expectedKey != null && expectedOpening != null) {
            val copy = buffered.copyOf()
            clearPausedManualBuffer()
            elapsedMs = 0L
            val chatNow = profileReads().state.chat
            if (!isSealedActive() && chatNow != null && chatNow.key == expectedKey && chatNow.opening == expectedOpening && copy.size >= 640) {
                val wav = wrapPcm16ToWav(copy, 16000)
                copy.fill(0)
                profileReads().transcribeProfileAudio(
                    wavBytes = wav,
                    autoSend = autoSend,
                    expectedKey = expectedKey,
                    expectedOpening = expectedOpening,
                    isLiveVoice = false,
                )
            } else {
                copy.fill(0)
            }
        }
    }

    fun playSpeech(wavBytes: ByteArray, onCompleted: (() -> Unit)? = null) {
        fun failPlayback(msg: String) {
            stopSpeech()
            onError(msg)
            if (liveVoicePhase == LiveVoicePhase.SPEAKING) {
                liveVoiceError = msg
                if (!activityVisible) {
                    stopLiveVoiceChat()
                } else {
                    pauseLiveVoiceChat(msg)
                }
            }
        }
        // R15-26: Never silently delete an active manual recording when TTS Play is tapped.
        if (isRecording && liveVoicePhase == LiveVoicePhase.IDLE) {
            onError(
                localizedText(
                    pl = "Zatrzymaj lub wstrzymaj bieżące nagranie przed odtworzeniem odpowiedzi głosowej.",
                    en = "Stop or pause the active recording before playing back a voice reply.",
                    de = "Stoppe oder pausiere die laufende Aufnahme vor der Wiedergabe.",
                    es = "Detén o pausa la grabación activa antes de reproducir la respuesta de voz.",
                    fr = "Arrêtez ou mettez en pause l'enregistrement en cours avant de lire la réponse vocale.",
                ),
            )
            return
        }
        // Anti-echo (T-055): never record while playing TTS in Live Voice.
        if (liveVoicePhase != LiveVoicePhase.IDLE && isRecording) cancelCapture()
        stopSpeech()
        audioGuard.activate()
        if (!audioGuard.requestFocus(forRecording = false)) {
            failPlayback(
                localizedText(
                    pl = "Nie można uzyskać dostępu do audio — inne źródło dźwięku jest aktywne.",
                    en = "Cannot acquire audio focus — another audio source is active.",
                    de = "Kein Audiozugriff — eine andere Audioquelle ist aktiv.",
                    es = "No se puede obtener acceso al audio — otra fuente de audio está activa.",
                    fr = "Impossible d'accéder à l'audio — une autre source audio est active.",
                ),
            )
            return
        }
        var createdPlayer: MediaPlayer? = null
        try {
            val mp = MediaPlayer()
            createdPlayer = mp
            mp.setAudioAttributes(
                android.media.AudioAttributes.Builder()
                    .setUsage(android.media.AudioAttributes.USAGE_MEDIA)
                    .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            mp.setDataSource(object : MediaDataSource() {
                override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
                    if (position >= wavBytes.size) return -1
                    val count = minOf(size, (wavBytes.size - position).toInt())
                    System.arraycopy(wavBytes, position.toInt(), buffer, offset, count)
                    return count
                }
                override fun getSize(): Long = wavBytes.size.toLong()
                override fun close() {}
            })
            mp.setOnCompletionListener {
                if (speechPlayer === mp) {
                    stopSpeech()
                    onCompleted?.invoke()
                }
            }
            mp.setOnErrorListener { _, _, _ ->
                if (speechPlayer === mp) {
                    failPlayback(
                        localizedText(
                            pl = "Błąd odtwarzania audio WAV.",
                            en = "WAV audio playback error.",
                            de = "Fehler bei der WAV-Audiowiedergabe.",
                            es = "Error de reproducción de audio WAV.",
                            fr = "Erreur de lecture audio WAV.",
                        ),
                    )
                }
                true
            }
            speechPlayer = mp
            isPlayingSpeech = true
            mp.setOnPreparedListener { prepared ->
                if (speechPlayer === prepared) {
                    runCatching { prepared.start() }.onFailure {
                        failPlayback(
                            localizedText(
                                pl = "Nie udało się odtworzyć audio WAV.",
                                en = "Failed to play WAV audio.",
                                de = "WAV-Audio konnte nicht abgespielt werden.",
                                es = "No se pudo reproducir el audio WAV.",
                                fr = "Impossible de lire l'audio WAV.",
                            ),
                        )
                    }
                } else {
                    runCatching { prepared.release() }
                }
            }
            mp.prepareAsync()
            syncForegroundService()
        } catch (_: Exception) {
            if (speechPlayer !== createdPlayer) {
                runCatching { createdPlayer?.release() }
            }
            failPlayback(
                localizedText(
                    pl = "Nie udało się odtworzyć audio WAV.",
                    en = "Failed to play WAV audio.",
                    de = "WAV-Audio konnte nicht abgespielt werden.",
                    es = "No se pudo reproducir el audio WAV.",
                    fr = "Impossible de lire l'audio WAV.",
                ),
            )
        }
    }

    fun stopSpeech() {
        runCatching { speechPlayer?.stop() }
        runCatching { speechPlayer?.release() }
        speechPlayer = null
        isPlayingSpeech = false
        if (liveVoicePhase == LiveVoicePhase.IDLE) {
            audioGuard.deactivate()
        } else {
            audioGuard.abandonFocus()
        }
    }

    /** Reversible lock stop: halts Live Voice, TTS, mic and FGS; preserves paused manual RAM note on normal profiles, wipes on Sealed (R14-68 / R15-04). */
    fun stopSessionForLock() {
        clearPendingLiveManualBuffer()
        val preserveManual = !isSealedActive() &&
            liveVoicePhase == LiveVoicePhase.IDLE &&
            (isRecording || isManualRecordingPaused || manualPausePending.get())
        if (preserveManual) {
            if (isRecording) pauseManualRecording()
        } else {
            if (liveVoicePhase != LiveVoicePhase.IDLE) {
                stopLiveVoiceChat()
            } else {
                cancelCapture()
            }
        }
        stopSpeech()
        audioGuard.deactivate()
        VoiceForegroundService.stop(context)
        floatingOverlay.dismiss()
        onBackgroundKeepAliveChanged(false)
    }

    fun stopAll() {
        controllerDisposed.set(true)
        val ownsSharedService = VoiceServiceBridge.onStop === stopCb
        if (VoiceServiceBridge.onPause === pauseCb) {
            VoiceServiceBridge.onPause = null
        }
        if (VoiceServiceBridge.onResume === resumeCb) {
            VoiceServiceBridge.onResume = null
        }
        if (VoiceServiceBridge.onStop === stopCb) {
            VoiceServiceBridge.onStop = null
        }
        if (VoiceServiceBridge.onForegroundLost === fgLostCb) {
            VoiceServiceBridge.onForegroundLost = null
        }
        if (ownsSharedService) {
            stopSessionForLock()
        } else {
            // Release only this Activity's local capture/playback resources without clobbering a surviving Activity's shared voice session.
            liveVoicePhase = LiveVoicePhase.IDLE
            liveVoiceError = null
            pauseReason = null
            liveChatKey = null
            liveChatOpening = null
            pendingMicAction = PendingMicAction.NONE
            vadSpeechDetected = false
            vadSilenceProgress = 0f
            cancelCapture()
            stopSpeech()
            audioGuard.deactivate()
            floatingOverlay.dismiss()
        }
    }

    private fun hasMicPermission(): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    private fun hasNotificationPermission(): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun isSameLiveConversation(): Boolean {
        val expected = liveChatKey ?: return false
        val expectedOpening = liveChatOpening ?: return false
        val chat = profileReads().state.chat ?: return false
        return chat.key == expected && chat.opening == expectedOpening
    }

    private fun syncForegroundService() {
        if (!backgroundFgsEnabled || liveVoicePhase == LiveVoicePhase.IDLE) {
            VoiceForegroundService.stop(context)
            floatingOverlay.dismiss()
            onBackgroundKeepAliveChanged(false)
            return
        }
        if (!activityVisible && !shouldKeepAliveInBackground()) {
            VoiceForegroundService.stop(context)
            floatingOverlay.dismiss()
            onBackgroundKeepAliveChanged(false)
            return
        }
        val canRun = hasMicPermission() && (Build.VERSION.SDK_INT < 33 || hasNotificationPermission())
        if (!canRun) {
            backgroundFgsEnabled = false
            VoiceForegroundService.stop(context)
            floatingOverlay.dismiss()
            onBackgroundKeepAliveChanged(false)
            return
        }
        val status = fgsStatusText(liveVoicePhase, localVadEnabled) ?: return
        val started = VoiceForegroundService.startOrUpdate(
            context = context,
            statusText = status,
            paused = liveVoicePhase == LiveVoicePhase.PAUSED,
            includeMic = VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(liveVoicePhase),
        )
        if (!started) {
            VoiceServiceBridge.isForegroundRunning = false
            floatingOverlay.dismiss()
            onBackgroundKeepAliveChanged(false)
        } else {
            syncFloatingOverlay()
        }
    }

    private fun startLiveVoiceTurn() {
        if (!isSameLiveConversation()) {
            stopLiveVoiceChat()
            return
        }
        if (isMicMuted) {
            pauseLiveVoiceChat(
                localizedText(
                    pl = "Mikrofon wyciszony — kliknij Wznów, aby mówić dalej.",
                    en = "Microphone muted — tap Resume to continue speaking.",
                    de = "Mikrofon stummgeschaltet — tippe auf Fortsetzen.",
                    es = "Micrófono silenciado — toca Reanudar para seguir hablando.",
                    fr = "Micro coupé — appuyez sur Reprendre pour continuer.",
                ),
            )
            return
        }
        val sGen = liveSessionGen.get()
        val tGen = liveTurnGen.incrementAndGet()
        profileReads().cancelSpeechSynthesis()
        stopSpeech()
        liveVoiceError = null
        pauseReason = null
        liveVoicePhase = LiveVoicePhase.LISTENING
        syncForegroundService()
        val expectedKey = liveChatKey
        val expectedOpening = liveChatOpening
        profileReads().onAssistantTurnFailed = { err ->
            if (liveSessionGen.get() == sGen && liveTurnGen.get() == tGen &&
                (liveVoicePhase == LiveVoicePhase.THINKING || liveVoicePhase == LiveVoicePhase.TRANSCRIBING) &&
                profileReads().state.chat?.key == expectedKey &&
                profileReads().state.chat?.opening == expectedOpening
            ) {
                liveVoiceError = err
                pauseLiveVoiceChat(err)
            }
        }
        profileReads().onAssistantTurnCompleted = { messageId ->
            if (liveSessionGen.get() == sGen && liveTurnGen.get() == tGen &&
                liveVoicePhase == LiveVoicePhase.THINKING &&
                profileReads().state.chat?.key == expectedKey &&
                profileReads().state.chat?.opening == expectedOpening
            ) {
                liveVoicePhase = LiveVoicePhase.SPEAKING
                syncForegroundService()
                profileReads().speakProfileMessage(
                    messageId = messageId,
                    autoPlay = true,
                    onAudioReady = { wav ->
                        if (liveSessionGen.get() == sGen && liveTurnGen.get() == tGen &&
                            liveVoicePhase == LiveVoicePhase.SPEAKING &&
                            profileReads().state.chat?.key == expectedKey &&
                            profileReads().state.chat?.opening == expectedOpening
                        ) {
                            playSpeech(wav) {
                                if (liveSessionGen.get() == sGen && liveTurnGen.get() == tGen &&
                                    liveVoicePhase == LiveVoicePhase.SPEAKING &&
                                    profileReads().state.chat?.key == expectedKey &&
                                    profileReads().state.chat?.opening == expectedOpening
                                ) {
                                    if (isMicMuted) {
                                        pauseLiveVoiceChat(
                                            localizedText(
                                                pl = "Mikrofon wyciszony — kliknij Wznów, aby mówić dalej.",
                                                en = "Microphone muted — tap Resume to continue speaking.",
                                                de = "Mikrofon stummgeschaltet — tippe auf Fortsetzen.",
                                                es = "Micrófono silenciado — toca Reanudar para seguir hablando.",
                                                fr = "Micro coupé — appuyez sur Reprendre pour continuer.",
                                            ),
                                        )
                                    } else {
                                        startLiveVoiceTurn()
                                    }
                                }
                            }
                        }
                    },
                    onFailed = { err ->
                        if (liveSessionGen.get() == sGen && liveTurnGen.get() == tGen && liveVoicePhase != LiveVoicePhase.IDLE) {
                            liveVoiceError = err
                            pauseLiveVoiceChat(err)
                        }
                    },
                )
            }
        }
        startCapture(liveMode = true)
    }

    fun confirmPendingLiveManualRecording() {
        val buffered = pendingLiveManualPcm
        val expectedKey = pendingLiveManualKey
        val expectedOpening = pendingLiveManualOpening
        if (!awaitingManualLiveConfirm || buffered == null || expectedKey == null || expectedOpening == null) {
            clearPendingLiveManualBuffer()
            return
        }
        val copy = buffered.copyOf()
        clearPendingLiveManualBuffer()
        val chatNow = profileReads().state.chat
        if (liveVoicePhase != LiveVoicePhase.PAUSED || chatNow == null ||
            chatNow.key != expectedKey || chatNow.opening != expectedOpening || copy.size < 640
        ) {
            copy.fill(0)
            if (liveVoicePhase != LiveVoicePhase.IDLE && (chatNow == null || chatNow.key != expectedKey || chatNow.opening != expectedOpening)) {
                stopLiveVoiceChat()
            }
            return
        }
        pauseReason = null
        isMicMuted = false
        liveVoiceError = null
        submitLiveVoicePcm(copy, sampleRate = 16000, expectedKey = expectedKey, expectedOpening = expectedOpening, autoSend = true, liveMode = true)
        copy.fill(0)
    }

    fun discardPendingLiveManualRecording() {
        clearPendingLiveManualBuffer()
        if (liveVoicePhase == LiveVoicePhase.PAUSED) {
            pauseReason = localizedText(
                pl = "Nagranie odrzucone — kliknij Wznów.",
                en = "Recording discarded — tap Resume.",
                de = "Aufnahme verworfen — tippe auf Fortsetzen.",
                es = "Grabación descartada — toca Reanudar.",
                fr = "Enregistrement supprimé — appuyez sur Reprendre.",
            )
            syncForegroundService()
        }
    }

    private fun submitLiveVoicePcm(
        rawPcm: ByteArray,
        sampleRate: Int,
        expectedKey: ProfileConversationKey,
        expectedOpening: Long,
        autoSend: Boolean,
        liveMode: Boolean,
    ) {
        val wav = wrapPcm16ToWav(rawPcm, sampleRate)
        if (liveMode) {
            audioGuard.abandonFocus()
            liveVoicePhase = LiveVoicePhase.TRANSCRIBING
            syncForegroundService()
        }
        profileReads().transcribeProfileAudio(
            wavBytes = wav,
            autoSend = autoSend,
            expectedKey = expectedKey,
            expectedOpening = expectedOpening,
            canAutoSend = {
                val c = profileReads().state.chat
                val sameChat = c != null && c.key == expectedKey && c.opening == expectedOpening
                sameChat && (!liveMode || liveVoicePhase == LiveVoicePhase.TRANSCRIBING)
            },
            isLiveVoice = liveMode,
            onTranscribed = { text ->
                val c = profileReads().state.chat
                if (liveMode && liveVoicePhase == LiveVoicePhase.TRANSCRIBING &&
                    c != null && c.key == expectedKey && c.opening == expectedOpening
                ) {
                    if (text.isBlank()) {
                        if (isMicMuted) {
                            pauseLiveVoiceChat(
                                localizedText(
                                    pl = "Mikrofon wyciszony — kliknij Wznów, aby mówić dalej.",
                                    en = "Microphone muted — tap Resume to continue speaking.",
                                    de = "Mikrofon stummgeschaltet — tippe auf Fortsetzen.",
                                    es = "Micrófono silenciado — toca Reanudar para seguir hablando.",
                                    fr = "Micro coupé — appuyez sur Reprendre pour continuer.",
                                ),
                            )
                        } else {
                            liveVoiceError = localizedText(
                                pl = "Nie rozpoznano mowy — spróbuj ponownie.",
                                en = "No speech recognized — please try again.",
                                de = "Keine Sprache erkannt — bitte erneut versuchen.",
                                es = "No se reconoció voz — inténtalo de nuevo.",
                                fr = "Aucune parole reconnue — veuillez réessayer.",
                            )
                            liveVoicePhase = LiveVoicePhase.LISTENING
                            syncForegroundService()
                            if (!startCapture(liveMode = true) && liveVoicePhase == LiveVoicePhase.LISTENING) {
                                pauseLiveVoiceChat()
                            }
                        }
                    } else {
                        liveVoicePhase = LiveVoicePhase.THINKING
                        syncForegroundService()
                    }
                }
            },
            onAutoSendBlocked = {
                if (liveMode && liveVoicePhase != LiveVoicePhase.IDLE) {
                    val msg = localizedText(
                        pl = "Nie udało się wysłać rozpoznanej wypowiedzi — kanał wysyłki jest zajęty lub niedostępny.",
                        en = "Could not send recognized speech — send channel is busy or unavailable.",
                        de = "Erkannte Sprache konnte nicht gesendet werden — Kanal belegt oder nicht verfügbar.",
                        es = "No se pudo enviar la voz reconocida — canal ocupado o no disponible.",
                        fr = "Impossible d'envoyer la parole reconnue — canal occupé ou indisponible.",
                    )
                    liveVoiceError = msg
                    pauseLiveVoiceChat(msg)
                }
            },
            onFailed = { err ->
                if (liveMode && liveVoicePhase != LiveVoicePhase.IDLE) {
                    liveVoiceError = err
                    pauseLiveVoiceChat(err)
                }
            },
        )
    }

    private fun startCapture(
        liveMode: Boolean,
        priorPcm: ByteArray? = null,
        priorElapsedMs: Long = 0L,
    ): Boolean {
        if (isRecording || isPlayingSpeech || activeCapture.get() != null) return false
        val currentChat = profileReads().state.chat
        val expectedKey = if (liveMode) liveChatKey else currentChat?.key
        val expectedOpening = if (liveMode) liveChatOpening else currentChat?.opening
        if (expectedKey == null || expectedOpening == null || currentChat == null ||
            currentChat.key != expectedKey || currentChat.opening != expectedOpening
        ) {
            if (liveMode) stopLiveVoiceChat()
            return false
        }
        stopSpeech()
        audioGuard.activate()
        if (!audioGuard.requestFocus(forRecording = true)) {
            if (liveMode) {
                pauseLiveVoiceChat(
                    localizedText(
                        pl = "Brak dostępu do audio — połączenie lub inna aplikacja używa mikrofonu.",
                        en = "Audio unavailable — a call or another app is using the microphone.",
                        de = "Kein Audiozugriff — ein Anruf oder eine andere App nutzt das Mikrofon.",
                        es = "Audio no disponible — una llamada u otra app usa el micrófono.",
                        fr = "Audio indisponible — un appel ou une autre app utilise le microphone.",
                    ),
                )
            } else {
                audioGuard.deactivate()
                onError(
                    localizedText(
                        pl = "Brak dostępu do audio — inna aplikacja używa mikrofonu.",
                        en = "Audio unavailable — another app is using the microphone.",
                        de = "Kein Audiozugriff — eine andere App nutzt das Mikrofon.",
                        es = "Audio no disponible — otra app usa el micrófono.",
                        fr = "Audio indisponible — une autre app utilise le microphone.",
                    ),
                )
            }
            return false
        }
        val sampleRate = 16000
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        ).coerceAtLeast(3200)
        val recorder = try {
            var candidate = AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                sampleRate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                minBuf * 2,
            )
            if (candidate.state != AudioRecord.STATE_INITIALIZED) {
                candidate.release()
                candidate = AudioRecord(
                    MediaRecorder.AudioSource.MIC,
                    sampleRate,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    minBuf * 2,
                )
            }
            candidate
        } catch (_: SecurityException) {
            if (liveMode) stopLiveVoiceChat() else audioGuard.deactivate()
            onError(
                localizedText(
                    pl = "Brak uprawnienia do mikrofonu.",
                    en = "Microphone permission denied.",
                    de = "Mikrofonberechtigung verweigert.",
                    es = "Permiso de micrófono denegado.",
                    fr = "Autorisation du microphone refusée.",
                ),
            )
            return false
        }
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            if (liveMode) stopLiveVoiceChat() else audioGuard.deactivate()
            onError(
                localizedText(
                    pl = "Nie udało się uruchomić mikrofonu.",
                    en = "Could not start the microphone.",
                    de = "Mikrofon konnte nicht gestartet werden.",
                    es = "No se pudo iniciar el micrófono.",
                    fr = "Impossible de démarrer le microphone.",
                ),
            )
            return false
        }
        val session = CaptureSession(
            generation = captureGeneration.incrementAndGet(),
            recorder = recorder,
            liveMode = liveMode,
            expectedKey = expectedKey,
            expectedOpening = expectedOpening,
            initialAutoSend = liveMode,
            priorPcm = priorPcm,
            priorElapsedMs = priorElapsedMs,
        )
        activeCapture.set(session)
        elapsedMs = priorElapsedMs
        liveLevel = 0f
        vadSpeechDetected = false
        vadSilenceProgress = 0f
        isRecording = true
        val startedAt = SystemClock.elapsedRealtime()
        vad.reset(startedAt)

        captureJob = scope.launch(Dispatchers.IO) {
            val pcm = ByteArrayOutputStream()
            if (session.priorPcm != null) {
                val safePriorLen = minOf(session.priorPcm.size, MAX_MANUAL_PCM_BYTES) and 1.inv()
                if (safePriorLen > 0) {
                    pcm.write(session.priorPcm, 0, safePriorLen)
                }
                session.priorPcm.fill(0)
            }
            val buf = ByteArray(960) // ~30 ms at 16 kHz mono PCM16 for 60 FPS metering + responsive VAD
            var lastUiUpdate = 0L
            var lastOverlayPolicyCheck = 0L
            var noSpeechTimedOut = false
            var hitTimeLimit = false
            var captureReadError: String? = null
            try {
                recorder.startRecording()
                // Hard cap at 105s (16000 * 2 * 105 = 3_360_000 bytes, R14-57 / R15-57 even-byte clamp)
                while (session.active.get() && pcm.size() < MAX_MANUAL_PCM_BYTES) {
                    val remaining = MAX_MANUAL_PCM_BYTES - pcm.size()
                    val toRead = minOf(buf.size, remaining) and 1.inv()
                    if (toRead <= 0) break
                    val read = recorder.read(buf, 0, toRead)
                    if (read > 0) {
                        val toWrite = minOf(read, remaining) and 1.inv()
                        if (toWrite > 0) pcm.write(buf, 0, toWrite)
                        val now = SystemClock.elapsedRealtime()
                        val frame = vad.onFrame(buf, read, now)
                        val vadActiveNow = liveMode && localVadEnabled
                        if (vadActiveNow) {
                            when (frame.decision) {
                                VadDecision.END_OF_UTTERANCE -> {
                                    session.autoSend.set(true)
                                    session.active.set(false)
                                }
                                VadDecision.NO_SPEECH_TIMEOUT -> {
                                    noSpeechTimedOut = true
                                    session.active.set(false)
                                }
                                else -> Unit
                            }
                        }
                        if (now - lastUiUpdate >= 28L || !session.active.get()) {
                            lastUiUpdate = now
                            val elapsed = session.priorElapsedMs + (now - startedAt)
                            withContext(Dispatchers.Main) {
                                if (activeCapture.get() === session) {
                                    elapsedMs = elapsed
                                    liveLevel = frame.level
                                    if (liveMode && localVadEnabled) {
                                        vadSpeechDetected = frame.speechDetected
                                        vadSilenceProgress = frame.silenceProgress
                                    }
                                    if (liveMode && !activityVisible) {
                                        if (now - lastOverlayPolicyCheck >= 1_000L) {
                                            lastOverlayPolicyCheck = now
                                            syncFloatingOverlay()
                                        } else {
                                            floatingOverlay.updateLevel(frame.level)
                                        }
                                    }
                                }
                            }
                        }
                    } else if (read < 0) {
                        if (session.active.get() && !session.cancelled.get() && !session.pauseKeepInRam.get()) {
                            captureReadError = localizedText(
                                pl = "Błąd odczytu mikrofonu ($read) — nagrywanie przerwane.",
                                en = "Microphone read error ($read) — recording stopped.",
                                de = "Mikrofon-Lesefehler ($read) — Aufnahme gestoppt.",
                                es = "Error de lectura del micrófono ($read) — grabación detenida.",
                                fr = "Erreur de lecture du microphone ($read) — enregistrement arrêté.",
                            )
                        }
                        break
                    }
                }
                hitTimeLimit = session.active.get() && pcm.size() >= MAX_MANUAL_PCM_BYTES
            } catch (c: kotlinx.coroutines.CancellationException) {
                throw c
            } catch (_: Exception) {
                if (!session.cancelled.get() && !session.pauseKeepInRam.get()) {
                    captureReadError = localizedText(
                        pl = "Błąd mikrofonu — nagrywanie przerwane.",
                        en = "Microphone error — recording stopped.",
                        de = "Mikrofonfehler — Aufnahme gestoppt.",
                        es = "Error de micrófono — grabación detenida.",
                        fr = "Erreur de microphone — enregistrement arrêté.",
                    )
                }
            } finally {
                cleanupCapture(session)
                val rawPcm = pcm.toByteArray()
                val wasCancelled = session.cancelled.get()
                val wasPausedToRam = session.pauseKeepInRam.get() && !liveMode
                val shouldAutoSend = session.autoSend.get()
                val finalElapsed = session.priorElapsedMs + (SystemClock.elapsedRealtime() - startedAt)
                withContext(kotlinx.coroutines.NonCancellable + Dispatchers.Main) {
                    if (controllerDisposed.get() || captureGeneration.get() != session.generation) {
                        manualPausePending.set(false)
                        rawPcm.fill(0)
                        return@withContext
                    }
                    val replacedByNewCapture = activeCapture.get() != null
                    if (replacedByNewCapture) {
                        manualPausePending.set(false)
                        rawPcm.fill(0)
                        return@withContext
                    }
                    isRecording = false
                    liveLevel = 0f
                    vadSilenceProgress = 0f
                    if (wasPausedToRam && !isSealedActive()) {
                        pausedManualPcm?.fill(0)
                        pausedManualPcm = rawPcm
                        pausedManualKey = session.expectedKey
                        pausedManualOpening = session.expectedOpening
                        pausedManualElapsedMs = finalElapsed
                        elapsedMs = finalElapsed
                        isManualRecordingPaused = true
                        manualPausePending.set(false)
                        if (liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) audioGuard.deactivate()
                        return@withContext
                    }
                    manualPausePending.set(false)
                    if (wasCancelled) {
                        rawPcm.fill(0)
                        elapsedMs = 0L
                        if (liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) audioGuard.deactivate()
                        return@withContext
                    }
                    if (liveMode && liveVoicePhase != LiveVoicePhase.LISTENING) {
                        elapsedMs = 0L
                        if (liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) audioGuard.deactivate()
                        return@withContext
                    }
                    if (noSpeechTimedOut && liveMode && liveVoicePhase == LiveVoicePhase.LISTENING) {
                        pauseLiveVoiceChat(
                            localizedText(
                                pl = "Nie wykryto mowy przez 12 s — kliknij Wznów, gdy będziesz gotowy.",
                                en = "No speech detected for 12 s — tap Resume when ready.",
                                de = "12 s lang keine Sprache erkannt — tippe auf Fortsetzen.",
                                es = "No se detectó voz durante 12 s — toca Reanudar cuando estés listo.",
                                fr = "Aucune parole détectée pendant 12 s — appuyez sur Reprendre.",
                            ),
                        )
                        return@withContext
                    }
                    val readErr = captureReadError
                    if (readErr != null) {
                        if (liveMode) {
                            rawPcm.fill(0)
                            elapsedMs = 0L
                            liveVoiceError = readErr
                            pauseLiveVoiceChat(readErr)
                        } else {
                            // R15-05: If microphone failed mid-recording/resume on a normal profile, keep captured PCM paused in RAM.
                            if (!isSealedActive() && rawPcm.size >= 640) {
                                pausedManualPcm?.fill(0)
                                pausedManualPcm = rawPcm
                                pausedManualKey = session.expectedKey
                                pausedManualOpening = session.expectedOpening
                                pausedManualElapsedMs = finalElapsed
                                elapsedMs = finalElapsed
                                manualPauseReason = readErr
                                isManualRecordingPaused = true
                            } else {
                                rawPcm.fill(0)
                                elapsedMs = 0L
                            }
                            if (liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) audioGuard.deactivate()
                            onError(readErr)
                        }
                        return@withContext
                    }
                    val chatNow = profileReads().state.chat
                    if (chatNow == null || chatNow.key != session.expectedKey || chatNow.opening != session.expectedOpening) {
                        if (liveMode) stopLiveVoiceChat()
                        else if (liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) audioGuard.deactivate()
                        return@withContext
                    }
                    if (!liveMode && liveVoicePhase == LiveVoicePhase.IDLE && !isPlayingSpeech) {
                        audioGuard.deactivate()
                    }
                    // R18-34 (Decision 9A): In manual Live Voice mode (VAD off), hitting the 105 s cap
                    // holds the PCM in RAM and waits for explicit Send or Discard instead of auto-sending.
                    if (hitTimeLimit && liveMode && !localVadEnabled && liveVoicePhase == LiveVoicePhase.LISTENING) {
                        if (rawPcm.size >= 640) {
                            clearPendingLiveManualBuffer()
                            pendingLiveManualPcm = rawPcm
                            pendingLiveManualKey = session.expectedKey
                            pendingLiveManualOpening = session.expectedOpening
                            awaitingManualLiveConfirm = true
                            liveVoicePhase = LiveVoicePhase.PAUSED
                            pauseReason = localizedText(
                                pl = "Osiągnięto limit 105 s — wyślij lub odrzuć nagranie.",
                                en = "105 s limit reached — send or discard the recording.",
                                de = "105-s-Limit erreicht — Aufnahme senden oder verwerfen.",
                                es = "Límite de 105 s alcanzado — envía o descarta la grabación.",
                                fr = "Limite de 105 s atteinte — envoyez ou supprimez l’enregistrement.",
                            )
                            audioGuard.abandonFocus()
                            syncForegroundService()
                        } else {
                            rawPcm.fill(0)
                            pauseLiveVoiceChat(
                                localizedText(
                                    pl = "Nagranie było zbyt krótkie — kliknij Wznów.",
                                    en = "Recording was too short — tap Resume.",
                                    de = "Aufnahme war zu kurz — tippe auf Fortsetzen.",
                                    es = "La grabación fue demasiado corta — toca Reanudar.",
                                    fr = "L'enregistrement était trop court — appuyez sur Reprendre.",
                                ),
                            )
                        }
                        return@withContext
                    }
                    if (rawPcm.size >= 640) {
                        submitLiveVoicePcm(
                            rawPcm = rawPcm,
                            sampleRate = sampleRate,
                            expectedKey = session.expectedKey,
                            expectedOpening = session.expectedOpening,
                            autoSend = shouldAutoSend,
                            liveMode = liveMode,
                        )
                    } else if (liveMode) {
                        pauseLiveVoiceChat(
                            localizedText(
                                pl = "Nagranie było zbyt krótkie — kliknij Wznów.",
                                en = "Recording was too short — tap Resume.",
                                de = "Aufnahme war zu kurz — tippe auf Fortsetzen.",
                                es = "La grabación fue demasiado corta — toca Reanudar.",
                                fr = "L'enregistrement était trop court — appuyez sur Reprendre.",
                            ),
                        )
                    }
                }
            }
        }
        return true
    }

    private fun wrapPcm16ToWav(pcm: ByteArray, sampleRate: Int): ByteArray {
        val totalDataLen = pcm.size + 36
        val byteRate = sampleRate * 2
        val out = ByteArrayOutputStream(pcm.size + 44)
        fun leInt(v: Int) {
            out.write(v and 0xff); out.write((v shr 8) and 0xff)
            out.write((v shr 16) and 0xff); out.write((v shr 24) and 0xff)
        }
        fun leShort(v: Int) {
            out.write(v and 0xff); out.write((v shr 8) and 0xff)
        }
        out.write("RIFF".toByteArray(Charsets.US_ASCII))
        leInt(totalDataLen)
        out.write("WAVEfmt ".toByteArray(Charsets.US_ASCII))
        leInt(16); leShort(1); leShort(1); leInt(sampleRate); leInt(byteRate); leShort(2); leShort(16)
        out.write("data".toByteArray(Charsets.US_ASCII))
        leInt(pcm.size)
        out.write(pcm)
        return out.toByteArray()
    }

    companion object {
        // 105 s at 16 kHz mono PCM16 = 3_360_000 bytes (R14-57)
        const val MAX_MANUAL_PCM_BYTES = 3_360_000
    }
}
