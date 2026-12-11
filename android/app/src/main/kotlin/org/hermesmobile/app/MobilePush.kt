package org.hermesmobile.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.compose.runtime.Composable
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import java.util.concurrent.TimeUnit
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.hermesmobile.app.data.Gateway
import org.hermesmobile.app.data.MobileProtocol
import org.hermesmobile.app.data.MobileSafety
import org.hermesmobile.app.data.readBounded
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.UiPreferences
import org.hermesmobile.app.ui.localizedContext
import org.hermesmobile.app.ui.localizedText
import org.hermesmobile.app.ui.tr
import org.json.JSONObject

/** R15-32: Structured push-stream status so Settings and Pairing screens re-translate immediately on language switch. */
sealed class MobilePushStatus {
    data object Inactive : MobilePushStatus()
    data object PairFirst : MobilePushStatus()
    data object NoPermission : MobilePushStatus()
    data object Disabled : MobilePushStatus()
    data object UnlockToActivate : MobilePushStatus()
    data object Connecting : MobilePushStatus()
    data object Connected : MobilePushStatus()
    data object HermesStopped : MobilePushStatus()
    data object TokenExpired : MobilePushStatus()
    data object ChannelDenied : MobilePushStatus()
    data object HermesUnreachable : MobilePushStatus()
    data class Reconnecting(val attempt: Int, val maxAttempts: Int) : MobilePushStatus()
    data class Custom(val text: String) : MobilePushStatus()

    fun format(language: AppLanguage = AppLanguageRegistry.current): String = when (this) {
        Inactive -> localizedText(
            pl = "Powiadomienia w tle nieaktywne",
            en = "Background notifications inactive",
            de = "Hintergrundbenachrichtigungen inaktiv",
            es = "Notificaciones en segundo plano inactivas",
            fr = "Notifications en arrière-plan inactives",
            language = language,
        )
        PairFirst -> localizedText(
            pl = "Powiadomienia w tle — najpierw sparuj urządzenie",
            en = "Background notifications — pair the device first",
            de = "Hintergrundbenachrichtigungen — Gerät zuerst koppeln",
            es = "Notificaciones en segundo plano — empareja primero el dispositivo",
            fr = "Notifications en arrière-plan — appairez d'abord l'appareil",
            language = language,
        )
        NoPermission -> localizedText(
            pl = "Powiadomienia: brak uprawnienia powiadomień",
            en = "Notifications: notification permission missing",
            de = "Benachrichtigungen: Berechtigung fehlt",
            es = "Notificaciones: falta el permiso de notificaciones",
            fr = "Notifications : autorisation manquante",
            language = language,
        )
        Disabled -> localizedText(
            pl = "Powiadomienia w tle wyłączone",
            en = "Background notifications disabled",
            de = "Hintergrundbenachrichtigungen deaktiviert",
            es = "Notificaciones en segundo plano desactivadas",
            fr = "Notifications en arrière-plan désactivées",
            language = language,
        )
        UnlockToActivate -> localizedText(
            pl = "Powiadomienia w tle — odblokuj aplikację, aby aktywować kanał",
            en = "Background notifications — unlock the app to activate the channel",
            de = "Hintergrundbenachrichtigungen — App entsperren, um den Kanal zu aktivieren",
            es = "Notificaciones en segundo plano — desbloquea la app para activar el canal",
            fr = "Notifications en arrière-plan — déverrouillez l'app pour activer le canal",
            language = language,
        )
        Connecting -> localizedText(
            pl = "Łączenie w tle (Tailscale)…",
            en = "Connecting in background (Tailscale)…",
            de = "Verbindet im Hintergrund (Tailscale)…",
            es = "Conectando en segundo plano (Tailscale)…",
            fr = "Connexion en arrière-plan (Tailscale)…",
            language = language,
        )
        Connected -> localizedText(
            pl = "Połączono w tle (wake-only · Tailscale)",
            en = "Connected in background (wake-only · Tailscale)",
            de = "Im Hintergrund verbunden (wake-only · Tailscale)",
            es = "Conectado en segundo plano (wake-only · Tailscale)",
            fr = "Connecté en arrière-plan (wake-only · Tailscale)",
            language = language,
        )
        HermesStopped -> localizedText(
            pl = "Hermes na PC wyłączony — usługa w tle zatrzymana",
            en = "Hermes on PC is stopped — background service stopped",
            de = "Hermes auf dem PC ist beendet — Hintergrunddienst gestoppt",
            es = "Hermes en el PC está detenido — servicio en segundo plano detenido",
            fr = "Hermes sur PC est arrêté — service d'arrière-plan arrêté",
            language = language,
        )
        TokenExpired -> localizedText(
            pl = "Powiadomienia w tle: odblokuj aplikację, aby odświeżyć token wake-only",
            en = "Background notifications: unlock the app to refresh the wake-only token",
            de = "Hintergrundbenachrichtigungen: App entsperren, um das Wake-only-Token zu erneuern",
            es = "Notificaciones en segundo plano: desbloquea la app para renovar el token wake-only",
            fr = "Notifications en arrière-plan : déverrouillez l'app pour actualiser le jeton wake-only",
            language = language,
        )
        ChannelDenied -> localizedText(
            pl = "Powiadomienia w tle: odmowa lub wyłączony kanał na PC — sprawdź parowanie",
            en = "Background notifications: denied or channel disabled on PC — check pairing",
            de = "Hintergrundbenachrichtigungen: abgelehnt oder Kanal auf PC deaktiviert — Kopplung prüfen",
            es = "Notificaciones en segundo plano: denegado o canal desactivado en PC — revisa el emparejamiento",
            fr = "Notifications en arrière-plan : refusé ou canal désactivé sur PC — vérifiez l'appairage",
            language = language,
        )
        HermesUnreachable -> localizedText(
            pl = "Hermes na PC niedostępny — usługa w tle zatrzymana",
            en = "Hermes on PC unreachable — background service stopped",
            de = "Hermes auf dem PC nicht erreichbar — Hintergrunddienst gestoppt",
            es = "Hermes en el PC inaccesible — servicio en segundo plano detenido",
            fr = "Hermes sur PC inaccessible — service d'arrière-plan arrêté",
            language = language,
        )
        is Reconnecting -> localizedText(
            pl = "Powiadomienia w tle: łączenie ponownie ($attempt/$maxAttempts)…",
            en = "Background notifications: reconnecting ($attempt/$maxAttempts)…",
            de = "Hintergrundbenachrichtigungen: erneutes Verbinden ($attempt/$maxAttempts)…",
            es = "Notificaciones en segundo plano: reconectando ($attempt/$maxAttempts)…",
            fr = "Notifications en arrière-plan : reconnexion ($attempt/$maxAttempts)…",
            language = language,
        )
        is Custom -> text
    }
}

@Composable
internal fun localizedPushStatus(status: MobilePushStatus): String = when (status) {
    MobilePushStatus.Inactive -> tr(R.string.push_status_inactive)
    MobilePushStatus.PairFirst -> tr(R.string.push_status_pair_first)
    MobilePushStatus.NoPermission -> tr(R.string.push_status_no_permission)
    MobilePushStatus.Disabled -> tr(R.string.push_status_disabled)
    MobilePushStatus.UnlockToActivate -> tr(R.string.push_status_unlock_to_activate)
    MobilePushStatus.Connecting -> tr(R.string.push_status_connecting)
    MobilePushStatus.Connected -> tr(R.string.push_status_connected)
    MobilePushStatus.HermesStopped -> tr(R.string.push_status_hermes_stopped)
    MobilePushStatus.TokenExpired -> tr(R.string.push_status_token_expired)
    MobilePushStatus.ChannelDenied -> tr(R.string.push_status_channel_denied)
    MobilePushStatus.HermesUnreachable -> tr(R.string.push_status_hermes_unreachable)
    is MobilePushStatus.Reconnecting -> tr(R.string.push_status_reconnecting, status.attempt, status.maxAttempts)
    is MobilePushStatus.Custom -> status.text
}

/** Content-free wake signal received over the private Tailscale channel. */
internal data class WakeFrame(val requestRef: String?, val kind: String?, val seq: Long?)

/** Bounded notification metadata resolved for non-Sealed profiles only (never populated for Sealed profiles). */
internal data class WakePreviewMeta(
    val chatTitle: String? = null,
    val profileLabel: String? = null,
    val profileRef: String? = null,
    val sessionId: String? = null,
)

object MobilePush {
    const val CHANNEL = "hermes-events"
    const val SERVICE_CHANNEL = "hermes-connection"
    const val SERVICE_NOTIFICATION_ID = 4105
    internal const val WS_CLOSE_HERMES_STOPPED = 4408
    internal const val MAX_TRANSIENT_RECONNECT_ATTEMPTS = 3
    internal const val INTERNAL_INTENT_NONCE_EXTRA = "hermes_internal_nonce"

    /**
     * T1 lifecycle policy: stop the foreground notification service completely (zero lingering task)
     * when PC Hermes exits (`4408` / `1013`), auth fails (`4401`/`401`/`4403`/`403`), or after
     * [MAX_TRANSIENT_RECONNECT_ATTEMPTS] failed reconnect attempts.
     */
    internal fun shouldStopStreamAfterClose(closeCode: Int, consecutiveFailures: Int): Boolean {
        if (closeCode in setOf(WS_CLOSE_HERMES_STOPPED, 1013, 4401, 401, 4403, 403)) return true
        return consecutiveFailures >= MAX_TRANSIENT_RECONNECT_ATTEMPTS
    }

    private val reconnectDelays = longArrayOf(3_000, 8_000, 15_000)

    internal fun reconnectDelayMs(closeCode: Int, scheduled: Int): Long? =
        if (shouldStopStreamAfterClose(closeCode, scheduled)) null else reconnectDelays.getOrNull(scheduled)

    private val internalIntentNonce: String = ByteArray(16).also {
        java.security.SecureRandom().nextBytes(it)
    }.joinToString("") { "%02x".format(it) }

    internal fun currentInternalIntentNonce(): String = internalIntentNonce

    internal fun isValidInternalIntentNonce(provided: String?): Boolean {
        if (provided.isNullOrBlank()) return false
        return java.security.MessageDigest.isEqual(
            provided.toByteArray(Charsets.UTF_8),
            internalIntentNonce.toByteArray(Charsets.UTF_8),
        )
    }

    private val ALLOWED_KEYS = setOf("wake", "request_ref", "kind", "seq", "ts")
    private val ALLOWED_KINDS = setOf(
        "approval", "approval.request", "clarify", "clarify.request",
        "input", "completed", "failed", "unknown", "test",
    )

    /** True only while the background stream holds an open authenticated WebSocket. */
    @Volatile internal var streamConnected = false

    /**
     * Fail-closed privacy allowlist: any key outside [ALLOWED_KEYS], a wrong wake marker,
     * a non-opaque reference or an unknown kind is dropped. Pings return null as well.
     */
    internal fun parseWakeFrame(raw: String): WakeFrame? {
        if (raw.length > 2048) return null
        val obj = runCatching { JSONObject(raw) }.getOrNull() ?: return null
        if (obj.optString("type") == "ping" && !obj.has("wake")) return null
        if (!obj.keys().asSequence().all { it in ALLOWED_KEYS }) return null
        if (obj.opt("wake") != "1") return null
        val ref = if (obj.has("request_ref")) {
            (obj.opt("request_ref") as? String)?.takeIf { MobileSafety.validRequestRef(it) } ?: return null
        } else null
        val kind = if (obj.has("kind")) {
            (obj.opt("kind") as? String)?.takeIf { it in ALLOWED_KINDS } ?: return null
        } else null
        val seq = if (obj.has("seq")) {
            (obj.opt("seq") as? Number)?.toLong()?.takeIf { it >= 0 } ?: return null
        } else null
        return WakeFrame(ref, kind, seq)
    }

    /**
     * Dual-layer Sealed notification guard:
     * - If the PC Bridge marked the event as `sealed=true` OR `profile_ref` is in [localSealedProfiles]
     *   -> keep ONLY `profile_label` (strictly strip `chat_title`, `profile_ref`, and `session_id`).
     * - Otherwise (normal profile) returns full bounded profile + chat title metadata.
     */
    internal fun resolveSafeWakePreview(rawJson: String?, localSealedProfiles: Set<String>): WakePreviewMeta {
        if (rawJson.isNullOrBlank() || rawJson.length > 4096) return WakePreviewMeta()
        val obj = runCatching { JSONObject(rawJson) }.getOrNull() ?: return WakePreviewMeta()
        val profileLabel = obj.optString("profile_label").trim().take(40).takeIf { it.isNotEmpty() }
        val profileRef = obj.optString("profile_ref").trim()
            .takeIf { org.hermesmobile.app.data.validLocalProfileRef(it) }
        val isSealed = obj.optBoolean("sealed", false) || (profileRef != null && profileRef in localSealedProfiles)
        if (isSealed) {
            return WakePreviewMeta(
                chatTitle = null,
                profileLabel = profileLabel,
                profileRef = null,
                sessionId = null,
            )
        }
        val sessionId = obj.optString("session_id").trim().take(128).takeIf { it.isNotEmpty() }
        val chatTitle = obj.optString("chat_title").trim().take(80).takeIf { it.isNotEmpty() }
        return WakePreviewMeta(
            chatTitle = chatTitle,
            profileLabel = profileLabel,
            profileRef = profileRef,
            sessionId = sessionId,
        )
    }

    internal fun loadWakeCreds(app: MobileApp): org.hermesmobile.app.data.WakeCredentials? =
        app.repository.loadWakeCredentials()
            ?: runCatching { org.hermesmobile.app.data.WakeStore(app).load() }.getOrNull()

    internal fun ensureChannels(context: Context): Context {
        val lang = runCatching { UiPreferences(context).appLanguage }.getOrDefault(AppLanguageRegistry.current)
        val lctx = localizedContext(context, lang)
        val manager = context.getSystemService(NotificationManager::class.java)
        manager?.createNotificationChannel(
            NotificationChannel(CHANNEL, lctx.getString(R.string.push_channel_events_name), NotificationManager.IMPORTANCE_DEFAULT)
                .apply { lockscreenVisibility = Notification.VISIBILITY_PRIVATE }
        )
        manager?.createNotificationChannel(
            NotificationChannel(SERVICE_CHANNEL, lctx.getString(R.string.push_channel_service_name), NotificationManager.IMPORTANCE_MIN)
                .apply {
                    description = lctx.getString(R.string.push_channel_service_desc)
                    setSound(null, null)
                    enableVibration(false)
                    setShowBadge(false)
                }
        )
        return lctx
    }

    /** Syncs the background notification service with pairing, consent and the user toggle. */
    fun initialize(app: MobileApp) {
        ensureChannels(app)
        val wakeCreds = loadWakeCreds(app)
        val hasPairedOrWake = app.repository.paired || wakeCreds != null
        // The encrypted store loads asynchronously; if wake credentials already exist we can keep the wake stream alive while locked.
        if (app.repository.loading && wakeCreds == null) return
        if (!hasPairedOrWake) {
            NotificationStreamService.stop(app)
            app.getSharedPreferences("notification_stream", Context.MODE_PRIVATE).edit().remove("last_seq").apply()
            app.repository.updatePushStatus(MobilePushStatus.PairFirst)
            return
        }
        if (!notificationsAllowed(app)) {
            NotificationStreamService.stop(app)
            app.repository.updatePushStatus(MobilePushStatus.NoPermission)
            return
        }
        if (!UiPreferences(app).backgroundNotificationsEnabled) {
            NotificationStreamService.stop(app)
            app.repository.updatePushStatus(MobilePushStatus.Disabled)
            return
        }
        if (wakeCreds == null) {
            NotificationStreamService.stop(app)
            app.repository.updatePushStatus(MobilePushStatus.UnlockToActivate)
            return
        }
        NotificationStreamService.start(app)
        if (!streamConnected) app.repository.updatePushStatus(MobilePushStatus.Connecting)
    }

    internal fun registrationGate(app: MobileApp, expectedBinding: String = ""): () -> Boolean {
        val initiallyAllowed = notificationsAllowed(app) && UiPreferences(app).backgroundNotificationsEnabled
        return {
            val wake = loadWakeCreds(app)
            initiallyAllowed && wake != null && notificationsAllowed(app) &&
                UiPreferences(app).backgroundNotificationsEnabled &&
                (expectedBinding.isBlank() || wake.binding.isBlank() || wake.binding == expectedBinding)
        }
    }

    internal fun notificationsAllowed(app: Context): Boolean =
        app.getSystemService(NotificationManager::class.java).areNotificationsEnabled() &&
            if (Build.VERSION.SDK_INT >= 33) {
                app.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
            } else {
                // API 31/32 grant notifications by default, which is not conscious opt-in.
                app.getSharedPreferences("ui_preferences", Context.MODE_PRIVATE)
                    .getBoolean("legacy_push_consent", false)
            }

    fun notify(
        app: MobileApp,
        ref: String?,
        type: String? = null,
        chatTitle: String? = null,
        profileLabel: String? = null,
        profileRef: String? = null,
        sessionId: String? = null,
    ) {
        if ((!app.repository.paired && loadWakeCreds(app) == null) || !notificationsAllowed(app)) return
        val manager = app.getSystemService(NotificationManager::class.java)
        val lctx = ensureChannels(app)
        fun launch(action: String): PendingIntent {
            val intent =
                Intent(app, MainActivity::class.java)
                    .setAction(action)
                    .putExtra(INTERNAL_INTENT_NONCE_EXTRA, internalIntentNonce)
                    .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            if (ref != null) intent.putExtra("request_ref", ref)
            if (type != null) intent.putExtra("request_type", type)
            if (!profileRef.isNullOrBlank()) intent.putExtra("profile_ref", profileRef)
            if (!sessionId.isNullOrBlank()) intent.putExtra("session_id", sessionId)
            return PendingIntent.getActivity(
                app,
                (ref.orEmpty() + sessionId.orEmpty() + action).hashCode(),
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }
        val public =
            Notification.Builder(app, CHANNEL)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle("Hermes")
                .setContentText(lctx.getString(R.string.push_public_text))
                .build()
        val cleanTitle = chatTitle?.trim()?.take(80)?.takeIf { it.isNotEmpty() }
        val cleanProfile = profileLabel?.trim()?.take(40)?.takeIf { it.isNotEmpty() }
        val contentTitle = when {
            cleanProfile != null && cleanTitle != null -> "$cleanProfile • $cleanTitle"
            cleanTitle != null -> cleanTitle
            cleanProfile != null -> if (cleanProfile.equals("Hermes", ignoreCase = true)) "Hermes" else "Hermes • $cleanProfile"
            else -> "Hermes"
        }
        val bodyText = when (type) {
            "approval", "approval.request" -> lctx.getString(R.string.push_body_approval)
            "clarify", "clarify.request" -> lctx.getString(R.string.push_body_clarify)
            "completed" -> lctx.getString(R.string.push_body_completed)
            "failed" -> lctx.getString(R.string.push_body_failed)
            "test" -> lctx.getString(R.string.push_body_test)
            else -> lctx.getString(R.string.push_body_default)
        }
        val builder =
            Notification.Builder(app, CHANNEL)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(contentTitle)
                .setContentText(bodyText)
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .setPublicVersion(public)
                .setAutoCancel(true)
                .setContentIntent(launch("org.hermesmobile.app.OPEN"))
        if (ref != null && type in setOf("approval", "approval.request", null)) {
            builder.addAction(
                Notification.Action.Builder(
                    null,
                    lctx.getString(R.string.push_action_review),
                    launch("org.hermesmobile.app.REVIEW_REQUEST"),
                )
                    .setAuthenticationRequired(true)
                    .build()
            )
        }
        manager.notify(ref?.hashCode() ?: 901, builder.build())
    }
}

/**
 * T1 lifecycle policy: do NOT auto-start a persistent foreground service on phone boot/update.
 * The stream starts automatically when the user opens Hermes Mobile while PC Hermes is running.
 */
class NotificationBootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        // Intentionally quiet under T1 policy: zero background tasks after reboot until user opens the app.
    }
}

/**
 * Keeps one TLS-pinned, bearer-authenticated WebSocket to the PC Bridge over Tailscale and turns
 * content-free wake frames into local notifications. No third-party push service is involved.
 */
class NotificationStreamService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val loopLock = Any()
    private var job: Job? = null
    @Volatile private var latestStartId: Int = -1
    private val startGen = java.util.concurrent.atomic.AtomicLong(0L)
    @Volatile private var socket: WebSocket? = null
    private val wake = Channel<Unit>(Channel.CONFLATED)
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private val main = Handler(Looper.getMainLooper())

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!startForegroundSafely()) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        registerNetworkCallback()
        synchronized(loopLock) {
            latestStartId = startId
            startGen.incrementAndGet()
            wake.trySend(Unit)
            if (job?.isActive != true) {
                job = scope.launch { runLoop() }
            }
        }
        return START_NOT_STICKY
    }

    private fun startForegroundSafely(): Boolean {
        if (getSystemService(NotificationManager::class.java) == null) return false
        val lctx = MobilePush.ensureChannels(this)
        val open = PendingIntent.getActivity(
            this, 104, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = Notification.Builder(this, MobilePush.SERVICE_CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Hermes")
            .setContentText(lctx.getString(R.string.push_service_fgs_text))
            .setOngoing(true)
            .setVisibility(Notification.VISIBILITY_SECRET)
            .setContentIntent(open)
            .build()
        val type = if (Build.VERSION.SDK_INT >= 34) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING
        } else {
            0
        }
        return runCatching {
            ServiceCompat.startForeground(this, MobilePush.SERVICE_NOTIFICATION_ID, notification, type)
        }.isSuccess
    }

    private fun registerNetworkCallback() {
        if (networkCallback != null) return
        val manager = getSystemService(ConnectivityManager::class.java) ?: return
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                wake.trySend(Unit)
            }
        }
        if (runCatching { manager.registerDefaultNetworkCallback(callback) }.isSuccess) networkCallback = callback
    }

    private fun setStatus(status: MobilePushStatus) {
        val app = application as? MobileApp ?: return
        main.post { app.repository.updatePushStatus(status) }
    }

    private suspend fun shouldContinueOrStop(
        observedGen: Long,
        status: MobilePushStatus? = null,
        checkWakeStore: Boolean = false,
        wakeStore: org.hermesmobile.app.data.WakeStore? = null,
    ): Boolean {
        val hasFreshWake = if (checkWakeStore && wakeStore != null) {
            withContext(Dispatchers.IO) { runCatching { wakeStore.load() }.getOrNull() != null }
        } else {
            false
        }
        return synchronized(loopLock) {
            if (startGen.get() != observedGen || hasFreshWake) {
                true
            } else {
                job = null
                if (status != null) setStatus(status)
                stopSelf(latestStartId)
                false
            }
        }
    }

    private suspend fun runLoop() {
        val currentJob = coroutineContext[Job]
        val app = application as MobileApp
        val wakeStore = org.hermesmobile.app.data.WakeStore(app)
        val prefs = getSharedPreferences("notification_stream", Context.MODE_PRIVATE)
        var attempt = 0
        try {
        while (scope.isActive) {
            val loopGen = startGen.get()
            if (!MobilePush.notificationsAllowed(app) || !UiPreferences(app).backgroundNotificationsEnabled) {
                MobilePush.streamConnected = false
                if (shouldContinueOrStop(loopGen)) {
                    attempt = 0
                    continue
                }
                return
            }
            val wakeCreds = withContext(Dispatchers.IO) { MobilePush.loadWakeCreds(app) ?: runCatching { wakeStore.load() }.getOrNull() }
            if (wakeCreds == null) {
                MobilePush.streamConnected = false
                if (shouldContinueOrStop(loopGen, checkWakeStore = true, wakeStore = wakeStore)) {
                    attempt = 0
                    continue
                }
                return
            }
            val endpoint = wakeCreds.endpoint
            val pin = wakeCreds.pin
            val token = wakeCreds.wakeToken
            val closed = CompletableDeferred<Int>()
            var opened = false
            var openedAtMs = 0L
            var receivedFrame = false
            val client = runCatching { Gateway.backgroundStreamClient(endpoint, pin) }.getOrNull()
            if (client == null) {
                if (shouldContinueOrStop(loopGen)) {
                    attempt = 0
                    continue
                }
                return
            }
            val since = prefs.getLong("last_seq", 0L)
            val request = Request.Builder()
                .url(endpoint.trimEnd('/') + "/mobile/v1/notifications/stream?since=$since")
                .header("Authorization", "Bearer $token")
                .header("X-Hermes-Mobile-Protocol", MobileProtocol.CURRENT.toString())
                .build()
            val streamGate = MobilePush.registrationGate(app, wakeCreds.binding)
            val listener = object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    opened = true
                    openedAtMs = android.os.SystemClock.elapsedRealtime()
                    MobilePush.streamConnected = true
                    setStatus(MobilePushStatus.Connected)
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    receivedFrame = true
                    val frame = MobilePush.parseWakeFrame(text) ?: return
                    if (!streamGate()) return
                    frame.seq?.let { value ->
                        if (value > prefs.getLong("last_seq", 0L)) prefs.edit().putLong("last_seq", value).apply()
                    }
                    scope.launch(Dispatchers.IO) {
                        val meta = if (frame.requestRef != null) {
                            fetchWakePreview(client, endpoint, token, frame.requestRef, UiPreferences(app).allPrivateProfiles())
                        } else {
                            WakePreviewMeta()
                        }
                        main.post {
                            if (streamGate()) {
                                // Re-check Sealed profile policy on main thread right before posting (Astra R4-17).
                                val latestSealed = UiPreferences(app).allPrivateProfiles()
                                val becameSealed = meta.profileRef != null && meta.profileRef in latestSealed
                                MobilePush.notify(
                                    app = app,
                                    ref = frame.requestRef,
                                    type = frame.kind,
                                    chatTitle = if (becameSealed) null else meta.chatTitle,
                                    profileLabel = meta.profileLabel,
                                    profileRef = if (becameSealed) null else meta.profileRef,
                                    sessionId = if (becameSealed) null else meta.sessionId,
                                )
                            }
                        }
                    }
                }

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    webSocket.close(1000, null)
                    closed.complete(code)
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    closed.complete(code)
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    closed.complete(response?.code ?: -1)
                }
            }
            val ws = client.newWebSocket(request, listener)
            socket = ws
            val code = try {
                closed.await()
            } catch (cancelled: CancellationException) {
                ws.cancel()
                throw cancelled
            } finally {
                socket = null
                MobilePush.streamConnected = false
            }
            val healthySession = opened &&
                code != 4410 &&
                (receivedFrame || (openedAtMs > 0L && (android.os.SystemClock.elapsedRealtime() - openedAtMs) >= 10_000L))
            if (healthySession) attempt = 0
            when (code) {
                MobilePush.WS_CLOSE_HERMES_STOPPED, 1013 -> {
                    if (shouldContinueOrStop(loopGen, status = MobilePushStatus.HermesStopped)) {
                        attempt = 0
                        continue
                    }
                    return
                }
                4401, 401, 403 -> {
                    val observedGen = startGen.get()
                    // Atomically clear wakeStore ONLY if stored credentials still match this socket's captured token.
                    val clearedOrEmpty = withContext(Dispatchers.IO) {
                        val cleared = runCatching { wakeStore.clearIfMatches(endpoint, pin, token, wakeCreds.binding) }.getOrDefault(false)
                        if (cleared) true else runCatching { wakeStore.load() }.getOrNull() == null
                    }
                    if (!clearedOrEmpty) {
                        attempt = 0
                        continue
                    }
                    if (shouldContinueOrStop(
                            observedGen,
                            status = MobilePushStatus.TokenExpired,
                            checkWakeStore = true,
                            wakeStore = wakeStore,
                        )
                    ) {
                        attempt = 0
                        continue
                    }
                    return
                }
                4403, 4410 -> {
                    if (shouldContinueOrStop(loopGen, status = MobilePushStatus.ChannelDenied)) {
                        attempt = 0
                        continue
                    }
                    return
                }
            }
            val wait = MobilePush.reconnectDelayMs(code, attempt)
            if (wait == null) {
                if (shouldContinueOrStop(loopGen, status = MobilePushStatus.HermesUnreachable)) {
                    attempt = 0
                    continue
                }
                return
            }
            attempt++
            setStatus(MobilePushStatus.Reconnecting(attempt, MobilePush.MAX_TRANSIENT_RECONNECT_ATTEMPTS))
            withTimeoutOrNull(wait) { wake.receive() }
        }
        } finally {
            synchronized(loopLock) {
                if (job === currentJob) {
                    job = null
                }
            }
        }
    }

    private fun fetchWakePreview(
        client: okhttp3.OkHttpClient,
        endpoint: String,
        wakeToken: String,
        requestRef: String,
        localSealedProfiles: Set<String>,
    ): WakePreviewMeta = runCatching {
        val req = Request.Builder()
            .url(endpoint.trimEnd('/') + "/mobile/v1/wake-preview/$requestRef")
            .header("Authorization", "Bearer $wakeToken")
            .header("X-Hermes-Mobile-Protocol", MobileProtocol.CURRENT.toString())
            .get()
            .build()
        val previewClient = client.newBuilder()
            .callTimeout(3, TimeUnit.SECONDS)
            .readTimeout(3, TimeUnit.SECONDS)
            .build()
        previewClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) return@runCatching WakePreviewMeta()
            val body = resp.body?.let { it.byteStream().readBounded(4096).toString(Charsets.UTF_8) } ?: return@runCatching WakePreviewMeta()
            MobilePush.resolveSafeWakePreview(body, localSealedProfiles)
        }
    }.getOrDefault(WakePreviewMeta())

    override fun onTaskRemoved(rootIntent: Intent?) {
        (application as? MobileApp)?.repository?.clearConversationsOnAppClose()
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        MobilePush.streamConnected = false
        socket?.cancel()
        socket = null
        networkCallback?.let { cb ->
            runCatching { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) }
        }
        networkCallback = null
        scope.cancel()
        runCatching { ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE) }
        super.onDestroy()
    }

    companion object {
        fun start(context: Context) {
            runCatching {
                ContextCompat.startForegroundService(context, Intent(context, NotificationStreamService::class.java))
            }
        }

        fun stop(context: Context) {
            runCatching { context.stopService(Intent(context, NotificationStreamService::class.java)) }
        }
    }
}
