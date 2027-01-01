package org.hermesmobile.app.voice

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import androidx.core.content.ContextCompat
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.localizedText

/** Pure policy identifying private audio headsets (Bluetooth / wired / USB) vs built-in speaker. */
internal object PrivateAudioDevicePolicy {
    fun isPrivateHeadsetType(deviceType: Int): Boolean = when (deviceType) {
        AudioDeviceInfo.TYPE_BLUETOOTH_A2DP,
        AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
        AudioDeviceInfo.TYPE_WIRED_HEADSET,
        AudioDeviceInfo.TYPE_WIRED_HEADPHONES,
        AudioDeviceInfo.TYPE_USB_HEADSET,
        AudioDeviceInfo.TYPE_BLE_HEADSET,
        AudioDeviceInfo.TYPE_BLE_SPEAKER,
        -> true
        else -> false
    }
}

/** Explicit opt-in gate for background Live Voice ForegroundService (FR-023, T-049, T-050, T-069). */
internal object VoiceFgsPolicy {
    fun canStartForeground(
        explicitlyEnabled: Boolean,
        activityVisible: Boolean,
        hasMicPermission: Boolean,
        hasNotificationPermission: Boolean,
        sdkInt: Int = Build.VERSION.SDK_INT,
    ): Boolean = explicitlyEnabled && activityVisible && hasMicPermission && (sdkInt < 33 || hasNotificationPermission)

    fun missingRequirementMessage(
        explicitlyEnabled: Boolean,
        activityVisible: Boolean,
        hasMicPermission: Boolean,
        hasNotificationPermission: Boolean,
        sdkInt: Int = Build.VERSION.SDK_INT,
    ): String? = when {
        !explicitlyEnabled -> localizedText(
            pl = "Praca w tle (FGS) jest wyłączona.",
            en = "Background mode (FGS) is disabled.",
            de = "Hintergrundmodus (FGS) ist deaktiviert.",
            es = "El modo en segundo plano (FGS) está desactivado.",
            fr = "Le mode arrière-plan (FGS) est désactivé.",
        )
        !activityVisible -> localizedText(
            pl = "Tryb w tle (FGS) można włączyć wyłącznie z widocznej aplikacji.",
            en = "Background mode (FGS) can only be enabled while the app is visible.",
            de = "Der Hintergrundmodus (FGS) kann nur bei sichtbarer App aktiviert werden.",
            es = "El modo en segundo plano (FGS) solo se puede activar con la app visible.",
            fr = "Le mode arrière-plan (FGS) ne peut être activé que lorsque l'application est visible.",
        )
        !hasMicPermission -> localizedText(
            pl = "Brak uprawnienia do mikrofonu dla pracy w tle.",
            en = "Microphone permission is required for background mode.",
            de = "Mikrofonberechtigung für den Hintergrundmodus erforderlich.",
            es = "Se requiere permiso de micrófono para el modo en segundo plano.",
            fr = "Autorisation du microphone requise pour le mode arrière-plan.",
        )
        sdkInt >= 33 && !hasNotificationPermission -> localizedText(
            pl = "Włącz uprawnienie powiadomień (POST_NOTIFICATIONS), aby korzystać z Live Voice Chat w tle.",
            en = "Enable notifications permission (POST_NOTIFICATIONS) to use Live Voice Chat in the background.",
            de = "Aktiviere die Benachrichtigungsberechtigung (POST_NOTIFICATIONS) für Live Voice Chat im Hintergrund.",
            es = "Activa el permiso de notificaciones (POST_NOTIFICATIONS) para usar Live Voice Chat en segundo plano.",
            fr = "Activez l'autorisation de notifications (POST_NOTIFICATIONS) pour utiliser Live Voice Chat en arrière-plan.",
        )
        else -> null
    }
}

/**
 * Protects private TTS playback and Live Voice Chat against:
 * 1. Active Bluetooth / wired / USB headset disconnect (ACTION_AUDIO_BECOMING_NOISY + AudioDeviceCallback) -> auto-pause, never speaker (T-053, R14-66).
 * 2. Incoming phone calls or other audio focus interruptions -> auto-pause with explicit state (T-054).
 */
internal class VoiceAudioGuard(
    private val context: Context,
    private val activeDeviceIdsProvider: () -> Set<Int> = { emptySet() },
    private val isAudioActiveProvider: () -> Boolean = { true },
    private val onDuckChanged: (Boolean) -> Unit = {},
    private val onPauseRequired: (String) -> Unit,
) {
    private val audioManager: AudioManager? = context.getSystemService(AudioManager::class.java)
    private val mainHandler = Handler(Looper.getMainLooper())
    private var active = false
    private var focusRequest: AudioFocusRequest? = null

    private fun headsetDisconnectedMessage(deviceType: Int?): String = when (deviceType) {
        AudioDeviceInfo.TYPE_WIRED_HEADSET, AudioDeviceInfo.TYPE_WIRED_HEADPHONES -> localizedText(
            pl = "Odłączono słuchawki przewodowe — wstrzymano sesję głosową, aby nie przełączyć na głośnik.",
            en = "Wired headphones disconnected — voice session paused to avoid switching to speaker.",
            de = "Kabelgebundene Kopfhörer getrennt — Sprachsitzung pausiert, um nicht auf den Lautsprecher umzuschalten.",
            es = "Auriculares con cable desconectados — sesión de voz en pausa para no cambiar al altavoz.",
            fr = "Écouteurs filaires déconnectés — session vocale en pause pour éviter le passage sur haut-parleur.",
        )
        AudioDeviceInfo.TYPE_USB_HEADSET -> localizedText(
            pl = "Odłączono zestaw słuchawkowy USB — wstrzymano sesję głosową, aby nie przełączyć na głośnik.",
            en = "USB headset disconnected — voice session paused to avoid switching to speaker.",
            de = "USB-Headset getrennt — Sprachsitzung pausiert, um nicht auf den Lautsprecher umzuschalten.",
            es = "Auriculares USB desconectados — sesión de voz en pausa para no cambiar al altavoz.",
            fr = "Casque USB déconnecté — session vocale en pause pour éviter le passage sur haut-parleur.",
        )
        else -> localizedText(
            pl = "Rozłączono słuchawki Bluetooth — wstrzymano sesję głosową, aby nie przełączyć na głośnik.",
            en = "Bluetooth headphones disconnected — voice session paused to avoid switching to speaker.",
            de = "Bluetooth-Kopfhörer getrennt — Sprachsitzung pausiert, um nicht auf den Lautsprecher umzuschalten.",
            es = "Auriculares Bluetooth desconectados — sesión de voz en pausa para no cambiar al altavoz.",
            fr = "Écouteurs Bluetooth déconnectés — session vocale en pause pour éviter le passage sur haut-parleur.",
        )
    }

    private val noisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(ctx: Context?, intent: Intent?) {
            if (intent?.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) {
                mainHandler.post {
                    onPauseRequired(headsetDisconnectedMessage(null))
                }
            }
        }
    }

    private val deviceCallback = object : AudioDeviceCallback() {
        override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
            val privateRemoved = removedDevices.filter { PrivateAudioDevicePolicy.isPrivateHeadsetType(it.type) }
            if (privateRemoved.isEmpty()) return
            val activeIds = runCatching { activeDeviceIdsProvider() }.getOrDefault(emptySet())
            val commId = runCatching { audioManager?.communicationDevice?.id }.getOrNull()
            val trackedIds = if (commId != null) activeIds + commId else activeIds
            val matched = if (trackedIds.isNotEmpty()) {
                privateRemoved.firstOrNull { it.id in trackedIds } ?: return
            } else if (isAudioActiveProvider()) {
                privateRemoved.first()
            } else {
                return
            }
            mainHandler.post {
                onPauseRequired(headsetDisconnectedMessage(matched.type))
            }
        }
    }

    private val focusListener = AudioManager.OnAudioFocusChangeListener { change ->
        when (change) {
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> mainHandler.post {
                onDuckChanged(true)
            }
            AudioManager.AUDIOFOCUS_GAIN -> mainHandler.post {
                onDuckChanged(false)
            }
            AudioManager.AUDIOFOCUS_LOSS,
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT,
            -> mainHandler.post {
                onDuckChanged(false)
                onPauseRequired(
                    localizedText(
                        pl = "Wstrzymano sesję głosową — połączenie lub inne źródło dźwięku ma pierwszeństwo.",
                        en = "Voice session paused — a call or another audio source has priority.",
                        de = "Sprachsitzung pausiert — ein Anruf oder eine andere Audioquelle hat Vorrang.",
                        es = "Sesión de voz en pausa — una llamada u otra fuente de audio tiene prioridad.",
                        fr = "Session vocale en pause — un appel ou une autre source audio est prioritaire.",
                    ),
                )
            }
        }
    }

    fun activate() {
        if (active) return
        active = true
        runCatching {
            ContextCompat.registerReceiver(
                context,
                noisyReceiver,
                IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY),
                ContextCompat.RECEIVER_NOT_EXPORTED,
            )
        }
        runCatching { audioManager?.registerAudioDeviceCallback(deviceCallback, mainHandler) }
    }

    fun requestFocus(forRecording: Boolean): Boolean {
        val manager = audioManager ?: return false
        abandonFocus()
        val attrs = AudioAttributes.Builder()
            .setUsage(if (forRecording) AudioAttributes.USAGE_VOICE_COMMUNICATION else AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        val req = AudioFocusRequest.Builder(
            if (forRecording) AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE else AudioManager.AUDIOFOCUS_GAIN_TRANSIENT,
        )
            .setAudioAttributes(attrs)
            .setOnAudioFocusChangeListener(focusListener, mainHandler)
            .build()
        val granted = try {
            manager.requestAudioFocus(req) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        } catch (_: Exception) {
            false
        }
        if (granted) focusRequest = req
        return granted
    }

    fun abandonFocus() {
        val req = focusRequest ?: return
        focusRequest = null
        runCatching { audioManager?.abandonAudioFocusRequest(req) }
    }

    fun deactivate() {
        abandonFocus()
        if (!active) return
        active = false
        runCatching { context.unregisterReceiver(noisyReceiver) }
        runCatching { audioManager?.unregisterAudioDeviceCallback(deviceCallback) }
    }
}
