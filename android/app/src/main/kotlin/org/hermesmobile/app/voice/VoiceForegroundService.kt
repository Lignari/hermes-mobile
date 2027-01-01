package org.hermesmobile.app.voice

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import org.hermesmobile.app.MainActivity
import org.hermesmobile.app.R
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.localizedContext

internal object VoiceServiceBridge {
    @Volatile var onPause: (() -> Unit)? = null
    @Volatile var onResume: (() -> Unit)? = null
    @Volatile var onStop: (() -> Unit)? = null
    @Volatile var isForegroundRunning: Boolean = false
    @Volatile var onForegroundLost: (() -> Unit)? = null
    @Volatile var expectedStop: Boolean = false
}

/**
 * Explicit ForegroundService for Live Voice Chat Hands-Free during background app switches
 * while the screen stays unlocked and awake (locking the screen stops Live Voice).
 * - Never auto-restarts (START_NOT_STICKY).
 * - Always exposes persistent notification with distinct "Pauza" / "Wznów" (auth-required) and "Zakończ" actions.
 */
class VoiceForegroundService : Service() {
    @Volatile private var currentFgType: Int = -1
    @Volatile private var micHeldInFgs: Boolean = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_PAUSE -> {
                VoiceServiceBridge.onPause?.invoke()
                return START_NOT_STICKY
            }
            ACTION_RESUME -> {
                val km = getSystemService(KeyguardManager::class.java)
                if (km == null || !km.isKeyguardLocked) {
                    VoiceServiceBridge.onResume?.invoke()
                }
                return START_NOT_STICKY
            }
            ACTION_STOP -> {
                VoiceServiceBridge.expectedStop = true
                VoiceServiceBridge.onStop?.invoke()
                stopSelfCleanly()
                return START_NOT_STICKY
            }
            ACTION_UPDATE -> {
                VoiceServiceBridge.expectedStop = false
                val lctx = localizedContext(this, AppLanguageRegistry.current)
                val statusText = intent.getStringExtra(EXTRA_STATUS) ?: lctx.getString(R.string.fgs_live_active)
                val paused = intent.getBooleanExtra(EXTRA_PAUSED, false)
                val includeMic = intent.getBooleanExtra(EXTRA_INCLUDE_MIC, false)
                ensureChannel(lctx)
                val fgType = if (Build.VERSION.SDK_INT >= 30) {
                    if (includeMic) {
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                    } else {
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                    }
                } else {
                    0
                }
                val notification = buildNotification(lctx, statusText, paused, openActivityToResume = paused && !includeMic)
                if (VoiceServiceBridge.isForegroundRunning && currentFgType == fgType) {
                    val nm = getSystemService(NotificationManager::class.java)
                    if (nm != null && runCatching { nm.notify(NOTIFICATION_ID, notification); true }.getOrDefault(false)) {
                        micHeldInFgs = includeMic
                        return START_NOT_STICKY
                    }
                }
                val started = runCatching {
                    ServiceCompat.startForeground(this, NOTIFICATION_ID, notification, fgType)
                }.isSuccess
                if (started) {
                    VoiceServiceBridge.isForegroundRunning = true
                    currentFgType = fgType
                    micHeldInFgs = includeMic
                } else if (includeMic && Build.VERSION.SDK_INT >= 30) {
                    // Android 14+/36 may refuse elevating microphone FGS from background after pause;
                    // keep silent mediaPlayback FGS alive in paused state instead of killing the session (R14-44).
                    val fallbackNotif = buildNotification(
                        lctx,
                        lctx.getString(R.string.fgs_live_tap_to_resume),
                        paused = true,
                        openActivityToResume = true,
                    )
                    val fallbackOk = runCatching {
                        ServiceCompat.startForeground(
                            this,
                            NOTIFICATION_ID,
                            fallbackNotif,
                            ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK,
                        )
                    }.isSuccess
                    if (fallbackOk) {
                        VoiceServiceBridge.isForegroundRunning = true
                        currentFgType = ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                        micHeldInFgs = false
                        VoiceServiceBridge.onPause?.invoke()
                    } else {
                        VoiceServiceBridge.isForegroundRunning = false
                        currentFgType = -1
                        micHeldInFgs = false
                        stopSelfCleanly(notifyLost = true)
                    }
                } else {
                    VoiceServiceBridge.isForegroundRunning = false
                    currentFgType = -1
                    micHeldInFgs = false
                    stopSelfCleanly(notifyLost = true)
                }
                return START_NOT_STICKY
            }
            else -> {
                stopSelfCleanly()
                return START_NOT_STICKY
            }
        }
    }

    override fun onDestroy() {
        val unexpected = !VoiceServiceBridge.expectedStop
        VoiceServiceBridge.expectedStop = false
        VoiceServiceBridge.isForegroundRunning = false
        currentFgType = -1
        micHeldInFgs = false
        runCatching { ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE) }
        if (unexpected) {
            VoiceServiceBridge.onForegroundLost?.invoke()
        }
        super.onDestroy()
    }

    private fun stopSelfCleanly(notifyLost: Boolean = false) {
        VoiceServiceBridge.expectedStop = !notifyLost
        runCatching { ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE) }
        stopSelf()
    }

    private fun ensureChannel(lctx: Context) {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        val channel = NotificationChannel(
            CHANNEL_ID,
            lctx.getString(R.string.fgs_live_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = lctx.getString(R.string.fgs_live_channel_desc)
            setSound(null, null)
            enableVibration(false)
        }
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(
        lctx: Context,
        statusText: String,
        paused: Boolean,
        openActivityToResume: Boolean = false,
    ): Notification {
        val openIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val openPending = PendingIntent.getActivity(
            this,
            101,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val pauseIntent = Intent(this, VoiceForegroundService::class.java).setAction(ACTION_PAUSE)
        val pausePending = PendingIntent.getService(
            this,
            102,
            pauseIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val resumePending = if (openActivityToResume) {
            openPending
        } else {
            val resumeIntent = Intent(this, VoiceForegroundService::class.java).setAction(ACTION_RESUME)
            PendingIntent.getService(
                this,
                104,
                resumeIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }
        val stopIntent = Intent(this, VoiceForegroundService::class.java).setAction(ACTION_STOP)
        val stopPending = PendingIntent.getService(
            this,
            103,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val pauseAction = if (paused) {
            NotificationCompat.Action.Builder(0, lctx.getString(R.string.live_resume), resumePending)
                .setAuthenticationRequired(true)
                .build()
        } else {
            NotificationCompat.Action.Builder(0, lctx.getString(R.string.live_pause), pausePending).build()
        }
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(lctx.getString(R.string.fgs_live_title))
            .setContentText(statusText)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setContentIntent(openPending)
            .addAction(pauseAction)
            .addAction(0, lctx.getString(R.string.live_end), stopPending)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "hermes_live_voice"
        private const val NOTIFICATION_ID = 4102
        private const val ACTION_UPDATE = "org.hermesmobile.app.voice.ACTION_UPDATE"
        private const val ACTION_PAUSE = "org.hermesmobile.app.voice.ACTION_PAUSE"
        private const val ACTION_RESUME = "org.hermesmobile.app.voice.ACTION_RESUME"
        private const val ACTION_STOP = "org.hermesmobile.app.voice.ACTION_STOP"
        private const val EXTRA_STATUS = "status"
        private const val EXTRA_PAUSED = "paused"
        private const val EXTRA_INCLUDE_MIC = "include_mic"

        fun startOrUpdate(context: Context, statusText: String, paused: Boolean, includeMic: Boolean): Boolean {
            val intent = Intent(context, VoiceForegroundService::class.java).apply {
                action = ACTION_UPDATE
                putExtra(EXTRA_STATUS, statusText)
                putExtra(EXTRA_PAUSED, paused)
                putExtra(EXTRA_INCLUDE_MIC, includeMic)
            }
            return runCatching {
                ContextCompat.startForegroundService(context, intent)
                true
            }.getOrDefault(false)
        }

        fun stop(context: Context) {
            VoiceServiceBridge.expectedStop = true
            runCatching { context.stopService(Intent(context, VoiceForegroundService::class.java)) }
        }
    }
}
