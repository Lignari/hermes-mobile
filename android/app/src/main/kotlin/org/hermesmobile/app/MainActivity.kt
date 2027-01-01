package org.hermesmobile.app

import android.Manifest
import android.app.Application
import android.app.KeyguardManager
import android.app.assist.AssistContent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Bitmap
import android.graphics.Color as AndroidColor
import android.os.PowerManager
import android.os.SystemClock
import android.view.View
import android.view.WindowManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.ui.Alignment
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import androidx.core.content.edit
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import androidx.lifecycle.lifecycleScope
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.UUID
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.hermesmobile.app.data.AppUpdatePhase
import org.hermesmobile.app.data.AttachmentPolicy
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.MobileSafety
import org.hermesmobile.app.data.validLocalProfileRef
import org.hermesmobile.app.data.PairingIntent
import org.hermesmobile.app.data.PairingInvitation
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.ui.AccentSelection
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.ActiveChatAnimation
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppThemeMode
import org.hermesmobile.app.ui.BackgroundSyncPolicy
import org.hermesmobile.app.ui.CustomAccentColor
import org.hermesmobile.app.ui.DeviceAuthGuard
import org.hermesmobile.app.ui.ProvideAppLanguage
import org.hermesmobile.app.ui.applySystemAppLanguage
import org.hermesmobile.app.ui.localizedContext
import org.hermesmobile.app.ui.tr
import org.hermesmobile.app.ui.ProfileConversationPages
import org.hermesmobile.app.ui.SafeBitmapDecoder
import org.hermesmobile.app.ui.SafeShareUri
import org.hermesmobile.app.ui.UiPreferences
import org.hermesmobile.app.ui.components.ActiveVideoPreview
import org.hermesmobile.app.ui.components.AppUpdateBanner
import org.hermesmobile.app.ui.components.HermesLaunchOverlay
import org.hermesmobile.app.ui.components.HermesLockScreen
import org.hermesmobile.app.ui.components.ImagePreviewDialog
import org.hermesmobile.app.ui.components.PrivateExportPolicy
import org.hermesmobile.app.ui.components.PrivateExportUnlockDialog
import org.hermesmobile.app.ui.components.VideoPreviewDialog
import org.hermesmobile.app.ui.hermesColorScheme
import org.hermesmobile.app.ui.hermesShapes
import org.hermesmobile.app.ui.hermesTypography
import org.hermesmobile.app.ui.screens.PairingSetupScreen
import org.hermesmobile.app.ui.screens.PendingShareIn
import org.hermesmobile.app.ui.screens.ProfileSettingsScreen
import org.hermesmobile.app.ui.screens.ShareInTargetDialog
import org.hermesmobile.app.ui.screens.conflictsWith
import org.hermesmobile.app.voice.ProfileVoiceSessionController

internal fun readBoundedAttachment(input: java.io.InputStream?, maxBytes: Int): ByteArray? {
    if (input == null) throw java.io.IOException("Missing stream")
    return input.use {
        val out = ByteArrayOutputStream()
        val buffer = ByteArray(16 * 1024)
        while (true) {
            val count = it.read(buffer)
            if (count == -1) break
            if (count <= 0) throw java.io.IOException("Incomplete stream")
            if (count > maxBytes - out.size()) return null
            out.write(buffer, 0, count)
        }
        out.toByteArray()
    }
}

internal fun readSharedAttachment(
    tooLarge: String,
    readError: String,
    mime: () -> String?,
    name: () -> String,
    read: () -> ByteArray?,
): Result<org.hermesmobile.app.data.ValidatedAttachment> = try {
    val type = mime()
    val filename = name()
    val bytes = read()
    if (bytes == null) Result.failure(IllegalArgumentException(tooLarge))
    else AttachmentPolicy.validate(bytes, type, filename)
} catch (cancelled: kotlinx.coroutines.CancellationException) {
    throw cancelled
} catch (_: Exception) {
    Result.failure(java.io.IOException(readError))
}

class MobileApp : Application() {
    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    lateinit var repository: MobileRepository
        private set
    @Volatile var onScreenOffCallback: (() -> Unit)? = null
    @Volatile var externalPickerInFlight: Boolean = false
    @Volatile var externalPickerStartedAtMs: Long = 0L

    override fun onCreate() {
        super.onCreate()
        // R15-32: Hydrate persisted UI language at Application startup so background services localize on cold start.
        org.hermesmobile.app.ui.AppLanguageRegistry.current =
            runCatching { UiPreferences(this).appLanguage }.getOrDefault(AppLanguage.PL)
        org.hermesmobile.app.ui.components.MediaShareActions.clearSharedCache(this)
        org.hermesmobile.app.ui.components.MediaShareActions.clearReplyVideoCache(this)
        val startupCacheClean = org.hermesmobile.app.data.EncryptedProfileCacheStore.clearFilesOnDisk(cacheDir)
        repository = MobileRepository(this, startupCacheClean = startupCacheClean)
        val screenOffFilter = IntentFilter(Intent.ACTION_SCREEN_OFF)
        val screenOffReceiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context?, intent: Intent?) {
                if (intent?.action == Intent.ACTION_SCREEN_OFF) {
                    onScreenOffCallback?.invoke()
                    repository.lockSession()
                }
            }
        }
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(screenOffReceiver, screenOffFilter, RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("UnspecifiedRegisterReceiverFlag")
            registerReceiver(screenOffReceiver, screenOffFilter)
        }
        appScope.launch {
            snapshotFlow { Triple(repository.paired, repository.stableBindingEpoch, repository.loading) }
                .collect { MobilePush.initialize(this@MobileApp) }
        }
    }

    @Suppress("DEPRECATION")
    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (level >= TRIM_MEMORY_RUNNING_LOW || level >= TRIM_MEMORY_BACKGROUND) {
            org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
            org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
        }
    }

    override fun onLowMemory() {
        super.onLowMemory()
        org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
        org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
    }
}

class MainActivity : ComponentActivity() {
    private companion object {
        const val STATE_SETTINGS_OPEN = "settings_open"
        const val STATE_PENDING_CAMERA_PATH = "pending_camera_path"
        const val STATE_PENDING_CAMERA_OPENING = "pending_camera_opening"
        const val STATE_PENDING_CAMERA_PROFILE_REF = "pending_camera_profile_ref"
        const val STATE_PENDING_CAMERA_SESSION_ID = "pending_camera_session_id"
        const val STATE_PENDING_CAMERA_BINDING = "pending_camera_binding"
        const val STATE_DEFERRED_CAMERA_PATH = "deferred_camera_path"
        const val STATE_DEFERRED_CAMERA_PROFILE_REF = "deferred_camera_profile_ref"
        const val STATE_DEFERRED_CAMERA_SESSION_ID = "deferred_camera_session_id"
        const val STATE_DEFERRED_CAMERA_BINDING = "deferred_camera_binding"
        const val STATE_PENDING_PICKER_OPENING = "pending_picker_opening"
        const val STATE_PENDING_INSTALL_VERSION_CODE = "pending_install_version_code"
    }

    private data class PendingCapturedPhoto(
        val file: File,
        val profileRef: String,
        val sessionId: String,
        val binding: String,
    )

    private val app get() = application as MobileApp
    private var sessionLockedCb: (() -> Unit)? = null
    private var screenOffCb: (() -> Unit)? = null

    private data class ActiveImagePreview(
        val bitmap: Bitmap,
        val sourceKey: ProfileConversationKey,
        val rawBytes: ByteArray? = null,
        val rawMime: String? = null,
        val filename: String = org.hermesmobile.app.ui.components.MediaShareActions.IMAGE_EXPORT_NAME,
    )

    private var activityVisible = false
    private var settingsOpen by mutableStateOf(false)
    private var pairingPrefill by mutableStateOf<PairingInvitation?>(null)
    private var previewImage by mutableStateOf<ActiveImagePreview?>(null)
    private var previewError by mutableStateOf<String?>(null)
    private var previewVideo by mutableStateOf<ActiveVideoPreview?>(null)
    private var pendingShareIn by mutableStateOf<PendingShareIn?>(null)
    private var pendingShareInGeneration by mutableStateOf<Long?>(null)
    private var shareInSeq = 0L
    private var shareInJob: kotlinx.coroutines.Job? = null
    private var pinnedModels by mutableStateOf<List<String>>(emptyList())
    private var hiddenDesktopModels by mutableStateOf<Set<String>>(emptySet())
    private var privateProfiles by mutableStateOf<Set<String>>(emptySet())
    private var dismissedUpdateVersion by mutableStateOf(0L)
    private var exportUnlockedChatKey by mutableStateOf<ProfileConversationKey?>(null)
    private var pendingUnlockExportDialog by mutableStateOf(false)
    private var unlockPromptInFlight = false
    private var unlockCancellation: android.os.CancellationSignal? = null
    private data class PendingPushNav(
        val requestRef: String?,
        val profileRef: String?,
        val sessionId: String?,
        val chatTitle: String?,
    )

    private var pendingPushNav by mutableStateOf<PendingPushNav?>(null)
    private var showLaunchOverlay by mutableStateOf(true)
    private var skipLaunchOverlay by mutableStateOf(false)
    private var themeMode by mutableStateOf(AppThemeMode.DARK)
    private var accentSelection by mutableStateOf<AccentSelection>(AccentSelection.Preset(ActiveChatAccent.NEON_BLUE))
    private var customSlots by mutableStateOf<List<CustomAccentColor?>>(listOf(null, null, null))
    private var activeAnimation by mutableStateOf(ActiveChatAnimation.COMET)
    private var appLanguage by mutableStateOf(AppLanguage.EN_UK)
    private var backgroundSyncEnabled by mutableStateOf(true)
    private var wifiSyncPolicy by mutableStateOf(BackgroundSyncPolicy.PINNED_PLUS_5)
    private var cellularSyncPolicy by mutableStateOf(BackgroundSyncPolicy.PINNED)
    private var screenPrivacyEnabled by mutableStateOf(true)
    private var backgroundNotificationsEnabled by mutableStateOf(true)
    private lateinit var uiPrefs: UiPreferences
    private var pendingCameraFile: File? = null
    private var pendingInstallVersionCode: Long? = null
    private var pendingPickerOpening: Long? = null
    private var pendingCameraOpening: Long? = null
    private var pendingCameraProfileRef: String? = null
    private var pendingCameraSessionId: String? = null
    private var pendingCameraBinding: String? = null
    private var pendingCapturedPhoto by mutableStateOf<PendingCapturedPhoto?>(null)
    private var pendingStartupIntent by mutableStateOf<Intent?>(null)
    private var networkCallback: ConnectivityManager.NetworkCallback? = null

    private lateinit var voiceController: ProfileVoiceSessionController

    private val imagePicker = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        app.externalPickerInFlight = false
        app.externalPickerStartedAtMs = 0L
        val opening = pendingPickerOpening
        pendingPickerOpening = null
        if (uris.isNotEmpty()) {
            attachFromUris(uris, defaultMime = "image/jpeg", defaultName = "obraz.jpg", expectedOpening = opening)
        }
    }

    private val documentPicker = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        app.externalPickerInFlight = false
        app.externalPickerStartedAtMs = 0L
        val opening = pendingPickerOpening
        pendingPickerOpening = null
        if (uris.isNotEmpty()) {
            attachFromUris(uris, defaultMime = null, defaultName = "dokument", expectedOpening = opening)
        }
    }

    private fun locStr(@androidx.annotation.StringRes id: Int, vararg args: Any): String =
        if (args.isEmpty()) localizedContext(this, appLanguage).getString(id)
        else localizedContext(this, appLanguage).getString(id, *args)

    private val cameraLauncher = registerForActivityResult(ActivityResultContracts.TakePicture()) { captured ->
        app.externalPickerInFlight = false
        app.externalPickerStartedAtMs = 0L
        val file = pendingCameraFile
        val expectedOpening = pendingCameraOpening
        val targetProfile = pendingCameraProfileRef
        val targetSession = pendingCameraSessionId
        val targetBinding = pendingCameraBinding
        pendingCameraFile = null
        pendingCameraOpening = null
        pendingCameraProfileRef = null
        pendingCameraSessionId = null
        pendingCameraBinding = null
        if (!captured || file == null || !file.isFile) {
            runCatching { file?.delete() }
            return@registerForActivityResult
        }
        val r = app.repository
        val liveMatch = r.paired && !r.loading && r.sessionUnlocked &&
            r.profileReads.state.enabled && r.profileReads.state.writesEnabled &&
            expectedOpening != null && r.profileReads.state.chat?.opening == expectedOpening
        if (!liveMatch) {
            // R15-13: Activity/process was recreated while system camera ran; retain photo until unlocked & target reopened.
            if (!targetProfile.isNullOrBlank() && !targetSession.isNullOrBlank() && !targetBinding.isNullOrBlank()) {
                pendingCapturedPhoto = PendingCapturedPhoto(file, targetProfile, targetSession, targetBinding)
            } else {
                runCatching { file.delete() }
                r.reportError(locStr(R.string.err_camera_read))
            }
            return@registerForActivityResult
        }
        attachCapturedPhotoFile(file, expectedOpening)
    }

    private fun attachCapturedPhotoFile(file: File, expectedOpening: Long?) {
        lifecycleScope.launch(Dispatchers.IO) {
            try {
                val length = file.length()
                if (length <= 0L || length > AttachmentPolicy.MAX_IMAGE_BYTES.toLong()) {
                    runCatching { file.delete() }
                    withContext(Dispatchers.Main) {
                        app.repository.reportError(locStr(R.string.err_camera_read))
                    }
                    return@launch
                }
                val bytes = file.inputStream().use { input ->
                    val out = java.io.ByteArrayOutputStream(length.toInt().coerceAtMost(AttachmentPolicy.MAX_IMAGE_BYTES))
                    val buf = ByteArray(16 * 1024)
                    var total = 0
                    while (true) {
                        val n = input.read(buf)
                        if (n <= 0) break
                        total += n
                        if (total > AttachmentPolicy.MAX_IMAGE_BYTES) throw java.io.IOException("Camera image too large")
                        out.write(buf, 0, n)
                    }
                    out.toByteArray()
                }
                val name = file.name
                runCatching { file.delete() }
                withContext(Dispatchers.Main) {
                    val accepted = app.repository.profileReads.attachFile(bytes, "image/jpeg", name, expectedOpening = expectedOpening)
                    if (!accepted) {
                        app.repository.reportError(locStr(R.string.err_camera_read))
                    }
                }
            } catch (_: Exception) {
                runCatching { file.delete() }
                withContext(Dispatchers.Main) {
                    app.repository.reportError(locStr(R.string.err_camera_read))
                }
            }
        }
    }

    private fun launchCameraCapture() {
        val activeChat = app.repository.profileReads.state.chat
        val activeProfileRef = activeChat?.key?.profileRef
        if (activeProfileRef != null && activeProfileRef in privateProfiles) {
            return
        }
        runCatching {
            val dir = File(cacheDir, "capture").apply { mkdirs() }
            val file = File(dir, "aparat_${UUID.randomUUID().toString().take(8)}.jpg")
            pendingCameraFile = file
            pendingCameraOpening = activeChat?.opening
            pendingCameraProfileRef = activeProfileRef
            pendingCameraSessionId = activeChat?.key?.sessionId
            pendingCameraBinding = app.repository.bindingFingerprint()
            val uri = FileProvider.getUriForFile(this, "${packageName}.files", file)
            app.externalPickerInFlight = true
            app.externalPickerStartedAtMs = SystemClock.elapsedRealtime()
            cameraLauncher.launch(uri)
        }.onFailure {
            app.externalPickerInFlight = false
            app.externalPickerStartedAtMs = 0L
            pendingCameraFile = null
            pendingCameraOpening = null
            pendingCameraProfileRef = null
            pendingCameraSessionId = null
            pendingCameraBinding = null
            app.repository.reportError(locStr(R.string.err_camera_launch))
        }
    }

    private fun readBoundedUri(uri: Uri, maxBytes: Int = AttachmentPolicy.MAX_DOCUMENT_BYTES): ByteArray? {
        if (uri.scheme.equals("file", ignoreCase = true)) throw java.io.IOException("Unsupported file URI")
        return readBoundedAttachment(contentResolver.openInputStream(uri), maxBytes)
    }

    private fun resolveDisplayName(uri: Uri, fallback: String): String {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
            if (cursor.moveToFirst()) {
                val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0) cursor.getString(idx)?.takeIf { it.isNotBlank() }?.let { return it }
            }
        }
        return uri.lastPathSegment?.substringAfterLast('/')?.ifBlank { fallback } ?: fallback
    }

    private fun attachFromUris(uris: List<Uri>, defaultMime: String?, defaultName: String, expectedOpening: Long? = null) {
        if (uris.size == 1) {
            attachFromUri(uris.first(), defaultMime, defaultName, expectedOpening)
            return
        }
        val targetOpening = expectedOpening ?: app.repository.profileReads.state.chat?.opening
        val existingCount = app.repository.profileReads.state.chat?.effectiveAttachments?.size ?: 0
        val remainingSlots = (org.hermesmobile.app.data.MAX_PENDING_ATTACHMENTS - existingCount).coerceAtLeast(0)
        if (remainingSlots == 0) {
            app.repository.profileReads.reportChatError(
                locStr(R.string.attachments_limit_reached, org.hermesmobile.app.data.MAX_PENDING_ATTACHMENTS),
            )
            return
        }
        val skippedExcess = (uris.size - remainingSlots).coerceAtLeast(0)
        val limited = uris.take(remainingSlots)
        lifecycleScope.launch(Dispatchers.IO) {
            val loaded = mutableListOf<Triple<ByteArray, String?, String?>>()
            var tooBig = false
            var readErr = false
            for (uri in limited) {
                try {
                    val mime = contentResolver.getType(uri) ?: defaultMime
                    val bytes = readBoundedUri(uri)
                    val name = resolveDisplayName(uri, defaultName)
                    if (bytes == null) {
                        tooBig = true
                    } else {
                        loaded += Triple(bytes, mime, name)
                    }
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    readErr = true
                }
            }
            withContext(Dispatchers.Main) {
                if (targetOpening != null && app.repository.profileReads.state.chat?.opening != targetOpening) return@withContext
                if (loaded.isNotEmpty()) {
                    app.repository.profileReads.attachFilesSequential(loaded)
                }
                if (skippedExcess > 0) {
                    app.repository.profileReads.reportChatError(locStr(R.string.attachment_limit_truncated, skippedExcess))
                } else if (tooBig) {
                    app.repository.reportError(locStr(R.string.err_file_too_big))
                } else if (readErr && loaded.isEmpty()) {
                    app.repository.reportError(locStr(R.string.err_file_read))
                }
            }
        }
    }

    private fun openOverlayPermissionSettings() {
        runCatching {
            val intent = Intent(
                android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:$packageName"),
            )
            startActivity(intent)
        }
    }

    private fun attachFromUri(uri: Uri, defaultMime: String?, defaultName: String, expectedOpening: Long? = null) {
        val targetOpening = expectedOpening ?: app.repository.profileReads.state.chat?.opening
        lifecycleScope.launch(Dispatchers.IO) {
            try {
                val mime = contentResolver.getType(uri) ?: defaultMime
                val bytes = readBoundedUri(uri)
                val name = resolveDisplayName(uri, defaultName)
                withContext(Dispatchers.Main) {
                    if (bytes == null) {
                        app.repository.reportError(locStr(R.string.err_file_too_big))
                    } else {
                        app.repository.profileReads.attachFile(bytes, mime, name, expectedOpening = targetOpening)
                    }
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                withContext(Dispatchers.Main) {
                    app.repository.reportError(locStr(R.string.err_file_read))
                }
            }
        }
    }

    private val micPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        voiceController.onMicPermissionResult(granted)
    }

    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) MobilePush.initialize(app)
        else app.repository.updatePushStatus(MobilePushStatus.NoPermission)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        installSplashScreen()
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // Bank Mode: mandatory FLAG_SECURE + block Autofill & Content Capture across entire window.
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        window.decorView.importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS
        window.decorView.importantForContentCapture = View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS
        // R14-49 / R15-13 / R15-46: Restore in-flight camera/picker/OTA state BEFORE cleaning stale capture files.
        val captureDir = File(cacheDir, "capture").canonicalFile
        fun restoreCaptureFile(rawPath: String?): File? = rawPath?.let { p ->
            val cand = File(p).canonicalFile
            if (cand.parentFile == captureDir && cand.isFile) cand else null
        }
        val restoredCameraFile = restoreCaptureFile(savedInstanceState?.getString(STATE_PENDING_CAMERA_PATH))
        val restoredDeferredFile = restoreCaptureFile(savedInstanceState?.getString(STATE_DEFERRED_CAMERA_PATH))
        if (savedInstanceState != null) {
            pendingCameraFile = restoredCameraFile
            pendingCameraOpening = if (savedInstanceState.containsKey(STATE_PENDING_CAMERA_OPENING)) {
                savedInstanceState.getLong(STATE_PENDING_CAMERA_OPENING)
            } else null
            pendingCameraProfileRef = savedInstanceState.getString(STATE_PENDING_CAMERA_PROFILE_REF)
            pendingCameraSessionId = savedInstanceState.getString(STATE_PENDING_CAMERA_SESSION_ID)
            pendingCameraBinding = savedInstanceState.getString(STATE_PENDING_CAMERA_BINDING)
            if (restoredDeferredFile != null) {
                val dp = savedInstanceState.getString(STATE_DEFERRED_CAMERA_PROFILE_REF)
                val ds = savedInstanceState.getString(STATE_DEFERRED_CAMERA_SESSION_ID)
                val db = savedInstanceState.getString(STATE_DEFERRED_CAMERA_BINDING)
                if (!dp.isNullOrBlank() && !ds.isNullOrBlank() && !db.isNullOrBlank()) {
                    pendingCapturedPhoto = PendingCapturedPhoto(restoredDeferredFile, dp, ds, db)
                }
            }
            pendingPickerOpening = if (savedInstanceState.containsKey(STATE_PENDING_PICKER_OPENING)) {
                savedInstanceState.getLong(STATE_PENDING_PICKER_OPENING)
            } else null
            pendingInstallVersionCode = if (savedInstanceState.containsKey(STATE_PENDING_INSTALL_VERSION_CODE)) {
                savedInstanceState.getLong(STATE_PENDING_INSTALL_VERSION_CODE)
            } else null
        }
        runCatching {
            val keepPaths = setOfNotNull(restoredCameraFile?.canonicalPath, restoredDeferredFile?.canonicalPath)
            File(cacheDir, "capture").listFiles()?.forEach { f ->
                if (f.isFile && f.canonicalPath !in keepPaths) f.delete()
            }
        }
        org.hermesmobile.app.ui.components.MediaShareActions.clearSharedCache(this)
        org.hermesmobile.app.ui.components.MediaShareActions.clearReplyVideoCache(this)
        uiPrefs = UiPreferences(this)
        themeMode = uiPrefs.themeMode
        accentSelection = uiPrefs.resolveAccentSelection()
        customSlots = (0..2).map { uiPrefs.customAccent(it) }
        activeAnimation = uiPrefs.activeChatAnimation
        appLanguage = uiPrefs.appLanguage
        org.hermesmobile.app.ui.AppLanguageRegistry.current = appLanguage
        backgroundSyncEnabled = uiPrefs.backgroundSyncEnabled
        wifiSyncPolicy = uiPrefs.wifiSyncPolicy
        cellularSyncPolicy = uiPrefs.cellularSyncPolicy
        screenPrivacyEnabled = true
        backgroundNotificationsEnabled = uiPrefs.backgroundNotificationsEnabled
        dismissedUpdateVersion = uiPrefs.dismissedUpdateVersionCode
        if (savedInstanceState != null) {
            // Recreation (e.g. per-app language change): stay where the user was, never replay the cold-start splash.
            settingsOpen = savedInstanceState.getBoolean(STATE_SETTINGS_OPEN, false)
            showLaunchOverlay = false
            skipLaunchOverlay = true
        }
        // Skip the brand splash delay on direct push deep-link or Android Share-in (FR-049 / R17-40).
        val incomingAction = intent?.action
        if (incomingAction == Intent.ACTION_SEND || incomingAction?.startsWith("org.hermesmobile.app.") == true) {
            skipLaunchOverlay = true
            showLaunchOverlay = false
        }
        voiceController = ProfileVoiceSessionController(
            context = this,
            scope = lifecycleScope,
            profileReads = { app.repository.profileReads },
            onRequestMicPermission = { micPermission.launch(Manifest.permission.RECORD_AUDIO) },
            onRequestNotificationPermission = ::requestNotifications,
            onBackgroundKeepAliveChanged = { app.repository.setLiveVoiceBackgroundActive(it) },
            onError = {
                app.repository.reportError(it)
                app.repository.profileReads.reportChatError(it)
            },
            isSealedActive = { app.repository.profileReads.state.chat?.key?.profileRef in privateProfiles },
        )
        val onLocked: () -> Unit = {
            runOnUiThread {
                previewImage = null
                previewError = null
                previewVideo = null
                exportUnlockedChatKey = null
                pendingUnlockExportDialog = false
                voiceController.stopSessionForLock()
            }
        }
        sessionLockedCb = onLocked
        app.repository.onSessionLocked = onLocked
        val onScreenOff: () -> Unit = {
            runOnUiThread {
                app.externalPickerInFlight = false
                app.externalPickerStartedAtMs = 0L
                settingsOpen = false
                exportUnlockedChatKey = null
                pendingUnlockExportDialog = false
                previewImage = null
                previewError = null
                previewVideo = null
                voiceController.stopSessionForLock()
            }
        }
        screenOffCb = onScreenOff
        app.onScreenOffCallback = onScreenOff
        consumeIntent(intent)
        setContent { HermesMobileApp() }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(STATE_SETTINGS_OPEN, settingsOpen)
        pendingCameraFile?.absolutePath?.let { outState.putString(STATE_PENDING_CAMERA_PATH, it) }
        pendingCameraOpening?.let { outState.putLong(STATE_PENDING_CAMERA_OPENING, it) }
        pendingCameraProfileRef?.let { outState.putString(STATE_PENDING_CAMERA_PROFILE_REF, it) }
        pendingCameraSessionId?.let { outState.putString(STATE_PENDING_CAMERA_SESSION_ID, it) }
        pendingCameraBinding?.let { outState.putString(STATE_PENDING_CAMERA_BINDING, it) }
        pendingCapturedPhoto?.let { deferred ->
            outState.putString(STATE_DEFERRED_CAMERA_PATH, deferred.file.absolutePath)
            outState.putString(STATE_DEFERRED_CAMERA_PROFILE_REF, deferred.profileRef)
            outState.putString(STATE_DEFERRED_CAMERA_SESSION_ID, deferred.sessionId)
            outState.putString(STATE_DEFERRED_CAMERA_BINDING, deferred.binding)
        }
        pendingPickerOpening?.let { outState.putLong(STATE_PENDING_PICKER_OPENING, it) }
        pendingInstallVersionCode?.let { outState.putLong(STATE_PENDING_INSTALL_VERSION_CODE, it) }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        consumeIntent(intent)
    }

    override fun onProvideAssistData(data: Bundle?) {
        data?.clear()
    }

    override fun onProvideAssistContent(outContent: AssistContent?) {
        outContent?.intent = null
        outContent?.webUri = null
        outContent?.structuredData = null
    }

    private fun authenticateForPairing(onSuccess: () -> Unit) {
        DeviceAuthGuard.authenticateAppUnlock(
            activity = this,
            title = locStr(R.string.bank_lock_prompt_title),
            subtitle = locStr(R.string.pair_auth_prompt_subtitle),
            cancelledMessage = locStr(R.string.bank_lock_cancelled),
            noLockMessage = locStr(R.string.bank_lock_no_screen_lock),
            unavailableMessage = locStr(R.string.bank_lock_auth_unavailable),
            onSuccess = onSuccess,
            onCancelled = { msg -> app.repository.reportError(msg) },
        )
    }

    private fun promptBankUnlock() {
        val r = app.repository
        if (!r.paired || r.sessionUnlocked || unlockPromptInFlight) return
        unlockPromptInFlight = true
        val signal = android.os.CancellationSignal()
        unlockCancellation = signal
        val noLockMsg = locStr(R.string.bank_lock_no_screen_lock)
        val unavailableMsg = locStr(R.string.bank_lock_auth_unavailable)
        DeviceAuthGuard.authenticateAppUnlock(
            activity = this,
            title = locStr(R.string.bank_lock_prompt_title),
            subtitle = locStr(R.string.bank_lock_prompt_subtitle),
            cancelledMessage = locStr(R.string.bank_lock_cancelled),
            noLockMessage = noLockMsg,
            unavailableMessage = unavailableMsg,
            cancellationSignal = signal,
            onSuccess = {
                if (unlockCancellation === signal) unlockCancellation = null
                unlockPromptInFlight = false
                r.unlockSession()
            },
            onCancelled = { msg ->
                if (unlockCancellation === signal) unlockCancellation = null
                unlockPromptInFlight = false
                r.reportUnlockError(msg)
                val km = getSystemService(KeyguardManager::class.java)
                if (msg == noLockMsg || msg == unavailableMsg || km?.isDeviceSecure != true) {
                    android.widget.Toast.makeText(this, msg, android.widget.Toast.LENGTH_LONG).show()
                }
            },
        )
    }

    private fun revokeExportGrantSync(inSettings: Boolean = settingsOpen) {
        exportUnlockedChatKey = null
        pendingUnlockExportDialog = false
        syncExportGate(unlockedKey = null, inSettings = inSettings)
    }

    private fun syncExportGate(
        sessionUnlocked: Boolean = app.repository.paired && app.repository.sessionUnlocked,
        sealed: Set<String> = privateProfiles,
        unlockedKey: ProfileConversationKey? = exportUnlockedChatKey,
        inSettings: Boolean = settingsOpen,
    ) {
        org.hermesmobile.app.ui.components.ExportGrantGate.updatePolicy(
            sessionUnlocked = sessionUnlocked,
            sealedProfiles = sealed,
            unlockedChatKeyId = if (!inSettings && sessionUnlocked) unlockedKey?.let { "${it.profileRef}|${it.sessionId}" } else null,
        )
    }

    override fun onStart() {
        super.onStart()
        activityVisible = true
        sessionLockedCb?.let { app.repository.onSessionLocked = it }
        screenOffCb?.let { app.onScreenOffCallback = it }
        voiceController.bindServiceCallbacks()
        val stalePicker = app.externalPickerInFlight && app.externalPickerStartedAtMs > 0L &&
            (SystemClock.elapsedRealtime() - app.externalPickerStartedAtMs) > 90_000L
        app.externalPickerInFlight = false
        app.externalPickerStartedAtMs = 0L
        if (stalePicker && app.repository.paired) {
            settingsOpen = false
            exportUnlockedChatKey = null
            pendingUnlockExportDialog = false
            syncExportGate(sessionUnlocked = false, unlockedKey = null)
            voiceController.stopSessionForLock()
            app.repository.lockSession()
        }
        app.repository.reloadIfLockedStorePending()
        voiceController.setActivityVisible(true)
        getSystemService(ConnectivityManager::class.java)?.let { manager ->
            val lastTransportMask = java.util.concurrent.atomic.AtomicInteger(-1)
            val callback = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    runOnUiThread { if (activityVisible) app.repository.trustedNetworkAvailable() }
                }

                override fun onLost(network: Network) {
                    org.hermesmobile.app.data.Gateway.evictIdleConnections()
                    runOnUiThread {
                        if (activityVisible) app.repository.profileReads.bounceLiveSocket()
                    }
                }

                override fun onCapabilitiesChanged(network: Network, caps: android.net.NetworkCapabilities) {
                    val mask = (if (caps.hasTransport(android.net.NetworkCapabilities.TRANSPORT_WIFI)) 1 else 0) or
                        (if (caps.hasTransport(android.net.NetworkCapabilities.TRANSPORT_CELLULAR)) 2 else 0) or
                        (if (caps.hasTransport(android.net.NetworkCapabilities.TRANSPORT_VPN)) 4 else 0)
                    val prev = lastTransportMask.getAndSet(mask)
                    if (prev != -1 && prev != mask) {
                        org.hermesmobile.app.data.Gateway.evictIdleConnections()
                        runOnUiThread {
                            if (activityVisible) {
                                app.repository.profileReads.bounceLiveSocket()
                                app.repository.trustedNetworkAvailable()
                            }
                        }
                    }
                }
            }
            if (runCatching { manager.registerDefaultNetworkCallback(callback) }.isSuccess) {
                networkCallback = callback
            }
        }
        app.repository.visible(true)
    }

    override fun onResume() {
        super.onResume()
        app.repository.reloadIfLockedStorePending()
        MobilePush.initialize(app)
        // R14-53: Consume pending install flag on first resume and match release versionCode.
        val expectedVersion = pendingInstallVersionCode
        pendingInstallVersionCode = null
        app.repository.appUpdater?.refreshInstallPermissionAsync { ready ->
            val currentVersion = app.repository.appUpdater?.state?.release?.versionCode
            if (expectedVersion != null && ready && activityVisible && currentVersion == expectedVersion) {
                launchAppUpdateInstall()
            }
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) {
            app.repository.reloadIfLockedStorePending()
        }
    }

    override fun onStop() {
        activityVisible = false
        unlockCancellation?.let { runCatching { it.cancel() } }
        unlockCancellation = null
        unlockPromptInFlight = false
        networkCallback?.let { cb ->
            runCatching { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) }
        }
        networkCallback = null
        previewImage = null
        previewError = null
        previewVideo = null
        val pm = getSystemService(PowerManager::class.java)
        val km = getSystemService(KeyguardManager::class.java)
        val screenOffOrLocked = pm?.isInteractive == false || km?.isKeyguardLocked == true
        val liveVoiceBgActive = !screenOffOrLocked && voiceController.shouldKeepAliveInBackground()
        val pickerActive = app.externalPickerInFlight && !screenOffOrLocked && app.externalPickerStartedAtMs > 0L &&
            (SystemClock.elapsedRealtime() - app.externalPickerStartedAtMs) <= 90_000L
        if (shouldLockOnStop(isChangingConfigurations, screenOffOrLocked, app.repository.paired, pickerActive, liveVoiceBgActive)) {
            app.repository.setBackgroundState(visible = false, keepVoiceAlive = false)
            settingsOpen = false
            exportUnlockedChatKey = null
            pendingUnlockExportDialog = false
            syncExportGate(sessionUnlocked = false, unlockedKey = null)
            voiceController.stopSessionForLock()
            app.repository.lockSession()
        } else if (!isChangingConfigurations) {
            app.repository.setBackgroundState(visible = false, keepVoiceAlive = liveVoiceBgActive)
            voiceController.onActivityStop()
        }
        super.onStop()
    }

    override fun onDestroy() {
        if (app.onScreenOffCallback === screenOffCb) {
            app.onScreenOffCallback = null
        }
        if (app.repository.onSessionLocked === sessionLockedCb) {
            app.repository.onSessionLocked = null
        }
        voiceController.stopAll()
        if (isFinishing && !isChangingConfigurations) {
            app.repository.clearConversationsOnAppClose()
        }
        super.onDestroy()
    }

    private fun consumeIntent(intent: Intent) {
        if ((intent.action == Intent.ACTION_VIEW || intent.action == Intent.ACTION_SEND) && app.repository.loading) {
            pendingStartupIntent = Intent(intent)
            intent.data = null
            setIntent(Intent(this, MainActivity::class.java))
            return
        }
        if (intent.action == Intent.ACTION_VIEW) {
            val r = app.repository
            val candidate = PairingIntent.prefill(
                intent.action,
                intent.dataString,
                r.loading || r.paired || r.busy || r.pairingState in setOf("starting", "pending") || pairingPrefill != null,
            )
            intent.data = null
            setIntent(Intent(this, MainActivity::class.java))
            if (candidate != null) pairingPrefill = candidate
            else Toast.makeText(
                this,
                locStr(R.string.err_invite_rejected),
                Toast.LENGTH_LONG,
            ).show()
        } else if (intent.action == Intent.ACTION_SEND) {
            if (!app.repository.paired) {
                setIntent(Intent(this, MainActivity::class.java))
                return
            }
            val (sharedText, sharedTextTruncated) = intent.getStringExtra(Intent.EXTRA_TEXT)?.let {
                org.hermesmobile.app.data.truncateMessageTextSafe(it)
            } ?: (null to false)
            @Suppress("DEPRECATION")
            val sharedUri: Uri? = runCatching {
                if (Build.VERSION.SDK_INT >= 33) {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    intent.getParcelableExtra<android.os.Parcelable>(Intent.EXTRA_STREAM) as? Uri
                }
            }.getOrNull()
            val declaredMime = intent.type
            setIntent(Intent(this, MainActivity::class.java))
            if (sharedUri != null) {
                if (!SafeShareUri.isAllowedExternalUri(sharedUri, packageName)) {
                    Toast.makeText(this, locStr(R.string.err_share_unsupported), Toast.LENGTH_LONG).show()
                    return
                }
                val capturedGen = app.repository.currentScopeGeneration()
                val capturedSeq = ++shareInSeq
                shareInJob?.cancel()
                shareInJob = lifecycleScope.launch(Dispatchers.IO) {
                    val validated = readSharedAttachment(
                        tooLarge = locStr(R.string.err_share_too_big),
                        readError = locStr(R.string.err_file_read),
                        mime = { contentResolver.getType(sharedUri) ?: declaredMime },
                        name = { resolveDisplayName(sharedUri, "udostepniony_plik") },
                        read = { readBoundedUri(sharedUri) },
                    )
                    withContext(Dispatchers.Main) {
                        if (
                            !app.repository.paired
                            || app.repository.currentScopeGeneration() != capturedGen
                            || shareInSeq != capturedSeq
                        ) {
                            return@withContext
                        }
                        validated.onSuccess { att ->
                            pendingShareInGeneration = capturedGen
                            pendingShareIn = PendingShareIn(text = sharedText, attachment = att, textTruncated = sharedTextTruncated)
                        }.onFailure { err ->
                            Toast.makeText(
                                this@MainActivity,
                                err.message ?: locStr(R.string.err_share_unsupported),
                                Toast.LENGTH_LONG,
                            ).show()
                        }
                    }
                }
            } else if (!sharedText.isNullOrBlank()) {
                shareInSeq++
                shareInJob?.cancel()
                shareInJob = null
                pendingShareInGeneration = app.repository.currentScopeGeneration()
                pendingShareIn = PendingShareIn(text = sharedText, textTruncated = sharedTextTruncated)
            }
        } else if (intent.action?.startsWith("org.hermesmobile.app.") == true) {
            val providedNonce = intent.getStringExtra(MobilePush.INTERNAL_INTENT_NONCE_EXTRA)
            setIntent(Intent(this, MainActivity::class.java))
            if (!MobilePush.isValidInternalIntentNonce(providedNonce)) {
                return
            }
            val ref = intent.getStringExtra("request_ref")?.takeIf { MobileSafety.validRequestRef(it) }
            val profileRef = intent.getStringExtra("profile_ref")?.takeIf { validLocalProfileRef(it) }
            val sessionId = intent.getStringExtra("session_id")?.takeIf { it.isNotBlank() }
            if (ref != null || (profileRef != null && sessionId != null)) {
                settingsOpen = false
                revokeExportGrantSync(inSettings = false)
                voiceController.stopLiveVoiceChat()
                voiceController.cancelCapture()
                voiceController.stopSpeech()
                val r = app.repository
                if (r.paired && !r.loading && r.sessionUnlocked) {
                    r.profileReads.openPushTarget(ref, profileRef, sessionId, null)
                } else {
                    pendingPushNav = PendingPushNav(ref, profileRef, sessionId, null)
                }
            }
        }
    }

    private fun requestNotifications() {
        if (Build.VERSION.SDK_INT >= 33) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            getSharedPreferences("ui_preferences", MODE_PRIVATE).edit { putBoolean("legacy_push_consent", true) }
            MobilePush.initialize(app)
        }
    }

    private fun selectAppLanguage(next: AppLanguage) {
        appLanguage = next
        uiPrefs.appLanguage = next
        org.hermesmobile.app.ui.AppLanguageRegistry.current = next
        applySystemAppLanguage(this, next)
        MobilePush.initialize(app)
    }

    private fun openBatterySettings() {
        val list = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        val details = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
            .setData(Uri.parse("package:$packageName"))
        for (intent in listOf(list, details)) {
            if (runCatching { startActivity(intent) }.isSuccess) return
        }
    }

    private fun launchAppUpdateInstall() {
        val updater = app.repository.appUpdater ?: return
        val needsPermission = updater.state.phase == AppUpdatePhase.PERMISSION_REQUIRED
        val targetVersion = updater.state.release?.versionCode
        updater.prepareInstallIntentAsync(this) { intent ->
            if (!activityVisible) return@prepareInstallIntentAsync
            if (needsPermission || intent.action == Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES) {
                pendingInstallVersionCode = targetVersion
            }
            runCatching { startActivity(intent) }.onFailure { err ->
                pendingInstallVersionCode = null
                updater.reportInstallError(err.message ?: locStr(R.string.err_installer))
            }
        }
    }

    @Composable
    private fun HermesMobileApp() {
        val r = app.repository
        val light = themeMode == AppThemeMode.LIGHT
        var overlayEnabled by remember { mutableStateOf(voiceController.hasOverlayPermission()) }
        androidx.compose.runtime.DisposableEffect(lifecycle) {
            val obs = androidx.lifecycle.LifecycleEventObserver { _, event ->
                if (event == androidx.lifecycle.Lifecycle.Event.ON_RESUME) {
                    overlayEnabled = voiceController.hasOverlayPermission()
                }
            }
            lifecycle.addObserver(obs)
            onDispose { lifecycle.removeObserver(obs) }
        }
        LaunchedEffect(light) {
            val barStyle = if (light) {
                SystemBarStyle.light(AndroidColor.TRANSPARENT, AndroidColor.TRANSPARENT)
            } else {
                SystemBarStyle.dark(AndroidColor.TRANSPARENT)
            }
            enableEdgeToEdge(statusBarStyle = barStyle, navigationBarStyle = barStyle)
        }
        val colors = hermesColorScheme(light)
        val unavailableVersion = locStr(R.string.version_unavailable)
        val versionLabel = remember(appLanguage) {
            runCatching {
                val info = packageManager.getPackageInfo(packageName, 0)
                info.versionName?.takeIf { it.isNotBlank() }?.let { "v$it" } ?: unavailableVersion
            }.getOrDefault(unavailableVersion)
        }

        LaunchedEffect(r.paired, r.loading, r.sessionUnlocked, pendingPushNav) {
            val nav = pendingPushNav
            if (nav != null && r.paired && !r.loading && r.sessionUnlocked) {
                pendingPushNav = null
                settingsOpen = false
                voiceController.stopLiveVoiceChat()
                voiceController.cancelCapture()
                voiceController.stopSpeech()
                r.profileReads.openPushTarget(nav.requestRef, nav.profileRef, nav.sessionId, nav.chatTitle)
            }
        }

        LaunchedEffect(r.paired, r.stableBindingEpoch) {
            if (r.paired && r.stableBindingEpoch.isNotBlank()) {
                val loaded = uiPrefs.privateProfilesFor(r.stableBindingEpoch)
                privateProfiles = loaded
                r.setActivePrivateProfiles(loaded)
            } else {
                privateProfiles = emptySet()
                r.setActivePrivateProfiles(emptySet())
            }
        }

        LaunchedEffect(r.loading, r.initialReadFailed, pendingStartupIntent) {
            val deferred = pendingStartupIntent
            if (!r.loading && !r.initialReadFailed && deferred != null) {
                pendingStartupIntent = null
                consumeIntent(deferred)
            }
        }

        LaunchedEffect(r.paired, r.loading, r.sessionUnlocked) {
            if (r.paired && !r.loading && !r.sessionUnlocked) {
                promptBankUnlock()
            }
        }

        LaunchedEffect(r.paired, r.loading, r.lockedStorePending, r.sessionUnlocked) {
            if (!r.paired || !r.sessionUnlocked) {
                exportUnlockedChatKey = null
                pendingUnlockExportDialog = false
                previewImage = null
                previewError = null
                previewVideo = null
            }
            if (r.paired) {
                pairingPrefill = null
                MobilePush.initialize(app)
                if (r.sessionUnlocked) {
                    r.appUpdater?.checkForUpdate(autoDownload = false)
                }
            } else if (!r.loading && !r.initialReadFailed && !r.lockedStorePending) {
                uiPrefs.clearAllModelPrefs()
                pinnedModels = emptyList()
                hiddenDesktopModels = emptySet()
                privateProfiles = emptySet()
                r.setActivePrivateProfiles(emptySet())
                shareInJob?.cancel()
                shareInJob = null
                pendingShareIn = null
                pendingShareInGeneration = null
                voiceController.stopLiveVoiceChat()
                voiceController.cancelCapture()
                voiceController.stopSpeech()
            }
        }

        BackHandler(settingsOpen) { settingsOpen = false }

        SideEffect {
            window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }

        val updateState = r.appUpdater?.state
        val updateReleaseVersion = updateState?.release?.versionCode ?: 0L
        val showUpdateErrorBanner = updateState?.phase == AppUpdatePhase.ERROR && updateState.bannerVisibleOnError
        val updateBannerContent: (@Composable () -> Unit)? = if (
            updateState != null &&
            (
                showUpdateErrorBanner ||
                (
                    updateState.phase in setOf(
                        AppUpdatePhase.AVAILABLE,
                        AppUpdatePhase.DOWNLOADING,
                        AppUpdatePhase.READY_TO_INSTALL,
                        AppUpdatePhase.PERMISSION_REQUIRED,
                    ) &&
                    (updateReleaseVersion == 0L || updateReleaseVersion != dismissedUpdateVersion)
                )
            )
        ) {
            {
                AppUpdateBanner(
                    state = updateState,
                    onDownload = {
                        if (updateState.phase == AppUpdatePhase.ERROR) {
                            r.appUpdater?.retryFailedOperation(onInstall = ::launchAppUpdateInstall)
                        } else {
                            r.appUpdater?.downloadAvailable()
                        }
                    },
                    onInstall = ::launchAppUpdateInstall,
                    onDismiss = {
                        r.appUpdater?.dismissBanner()?.let { version ->
                            uiPrefs.dismissedUpdateVersionCode = version
                            dismissedUpdateVersion = version
                        }
                    },
                )
            }
        } else null

        val activeChatKey = r.profileReads.state.chat?.key
        LaunchedEffect(activeChatKey) {
            previewImage = null
            previewError = null
            previewVideo = null
            if (exportUnlockedChatKey != activeChatKey) {
                exportUnlockedChatKey = null
                pendingUnlockExportDialog = false
                syncExportGate(unlockedKey = null)
            }
        }
        val activeChatExportUnlocked = activeChatKey != null && exportUnlockedChatKey == activeChatKey
        val unlockedSession = r.paired && r.sessionUnlocked
        androidx.compose.runtime.SideEffect {
            syncExportGate(
                sessionUnlocked = unlockedSession,
                sealed = privateProfiles,
                unlockedKey = exportUnlockedChatKey,
            )
        }
        val imageAllowExport = unlockedSession && (previewImage?.sourceKey?.let { src ->
            src == activeChatKey && PrivateExportPolicy.allowExport(
                profileRef = src.profileRef,
                sessionId = src.sessionId,
                privateProfiles = privateProfiles,
                unlockedKey = exportUnlockedChatKey,
            )
        } ?: false)
        val videoAllowExport = unlockedSession && (previewVideo?.sourceKey?.let { src ->
            src == activeChatKey && PrivateExportPolicy.allowExport(
                profileRef = src.profileRef,
                sessionId = src.sessionId,
                privateProfiles = privateProfiles,
                unlockedKey = exportUnlockedChatKey,
            )
        } ?: false)

        ProvideAppLanguage(appLanguage) {
        MaterialTheme(colorScheme = colors, typography = hermesTypography(), shapes = hermesShapes()) {
            PrivateExportUnlockDialog(
                visible = unlockedSession && pendingUnlockExportDialog,
                onDismiss = { pendingUnlockExportDialog = false },
                onConfirmUnlock = {
                    val key = r.profileReads.state.chat?.key
                    exportUnlockedChatKey = key
                    syncExportGate(sessionUnlocked = unlockedSession, unlockedKey = key)
                },
            )
            if (unlockedSession) {
                ImagePreviewDialog(
                    bitmap = previewImage?.bitmap,
                    error = previewError,
                    onDismiss = { previewImage = null; previewError = null },
                    screenPrivacyEnabled = screenPrivacyEnabled,
                    allowExport = imageAllowExport,
                    sourceKey = previewImage?.sourceKey,
                    rawBytes = previewImage?.rawBytes,
                    rawMime = previewImage?.rawMime,
                    filename = previewImage?.filename ?: org.hermesmobile.app.ui.components.MediaShareActions.IMAGE_EXPORT_NAME,
                )
                VideoPreviewDialog(
                    video = previewVideo,
                    onDismiss = { previewVideo = null },
                    screenPrivacyEnabled = screenPrivacyEnabled,
                    allowExport = videoAllowExport,
                )
            }
            pendingShareIn?.let { share ->
                val expectedGen = pendingShareInGeneration
                if (r.paired && !r.loading && r.sessionUnlocked && (expectedGen == null || expectedGen == r.currentScopeGeneration())) {
                    ShareInTargetDialog(
                        share = share,
                        state = r.profileReads.state,
                        onMore = r.profileReads::more,
                        onConfirm = { key, confirmed ->
                            if (!r.paired || (expectedGen != null && expectedGen != r.currentScopeGeneration())) {
                                pendingShareIn = null
                                pendingShareInGeneration = null
                                return@ShareInTargetDialog
                            }
                            settingsOpen = false
                            revokeExportGrantSync(inSettings = false)
                            voiceController.stopLiveVoiceChat()
                            voiceController.cancelCapture()
                            voiceController.stopSpeech()
                            val accepted = r.profileReads.applyShareIn(
                                key, confirmed.text, confirmed.attachment, textTruncated = confirmed.textTruncated,
                            )
                            pendingShareIn = confirmed.copy(
                                text = confirmed.text.takeUnless { accepted.text },
                                textTruncated = confirmed.textTruncated && !accepted.text,
                                attachment = confirmed.attachment.takeUnless { accepted.attachment },
                            ).takeIf { !it.text.isNullOrBlank() || it.attachment != null }
                            val remaining = pendingShareIn
                            if (remaining == null) {
                                pendingShareInGeneration = null
                            } else {
                                val target = r.profileReads.state.chat?.takeIf { it.key == key }
                                val reason = remaining.conflictsWith(target).message ?: R.string.share_busy_error
                                Toast.makeText(this@MainActivity, locStr(reason), Toast.LENGTH_LONG).show()
                            }
                        },
                        onDismiss = {
                            pendingShareIn = null
                            pendingShareInGeneration = null
                        },
                    )
                }
            }
            // R15-13: Recover deferred camera photo once unlocked and target conversation is validated.
            LaunchedEffect(
                pendingCapturedPhoto,
                r.paired,
                r.loading,
                r.lockedStorePending,
                r.sessionUnlocked,
                r.profileReads.state.enabled,
                r.profileReads.state.writesEnabled,
                r.profileReads.state.catalog,
            ) {
                val deferred = pendingCapturedPhoto ?: return@LaunchedEffect
                if (!r.paired && !r.loading && !r.lockedStorePending) {
                    runCatching { deferred.file.delete() }
                    pendingCapturedPhoto = null
                    return@LaunchedEffect
                }
                if (!r.paired || r.loading || !r.sessionUnlocked || !r.profileReads.state.enabled || !r.profileReads.state.writesEnabled) {
                    return@LaunchedEffect
                }
                val catalog = r.profileReads.state.catalog
                if (catalog.isEmpty()) return@LaunchedEffect
                pendingCapturedPhoto = null
                val bindingMatches = deferred.binding == r.bindingFingerprint()
                val allowedProfile = deferred.profileRef !in privateProfiles && catalog.any { it.ref == deferred.profileRef }
                if (!bindingMatches || !allowedProfile || !deferred.file.isFile) {
                    runCatching { deferred.file.delete() }
                    r.reportError(locStr(R.string.err_camera_read))
                    return@LaunchedEffect
                }
                val existingRow = r.profileReads.state.rows.firstOrNull {
                    it.key.profileRef == deferred.profileRef && it.key.sessionId == deferred.sessionId
                }
                if (existingRow != null) {
                    r.profileReads.open(existingRow.key)
                } else {
                    r.profileReads.openProfileTarget(deferred.profileRef, deferred.sessionId)
                }
                val opened = r.profileReads.state.chat?.opening
                attachCapturedPhotoFile(deferred.file, opened)
            }
            Surface(Modifier.fillMaxSize(), color = colors.background) {
                Box(Modifier.fillMaxSize()) {
                    Column(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding().imePadding()) {
                        when {
                            r.loading -> Box(
                                Modifier.fillMaxSize().testTag("NeutralStartupLoading"),
                                contentAlignment = Alignment.Center,
                            ) {
                                CircularProgressIndicator()
                            }
                            r.initialReadFailed || !r.paired -> PairingSetupScreen(
                                repository = r,
                                invitation = pairingPrefill,
                                onClearInvitation = { pairingPrefill = null },
                                onAuthenticateForPairing = ::authenticateForPairing,
                                appLanguage = appLanguage,
                                onSelectLanguage = ::selectAppLanguage,
                            )
                            !r.sessionUnlocked -> Unit
                            settingsOpen -> ProfileSettingsScreen(
                                repository = r,
                                onLoadAllPushProjects = r.profileReads::loadAllPushProjects,
                                light = light,
                                onBack = { settingsOpen = false },
                                onRequestPush = ::requestNotifications,
                                onInstallUpdate = ::launchAppUpdateInstall,
                                localVadEnabled = voiceController.localVadEnabled,
                                onToggleLocalVad = voiceController::toggleLocalVad,
                                backgroundFgsEnabled = voiceController.backgroundFgsEnabled,
                                onToggleBackgroundFgs = voiceController::toggleBackgroundFgs,
                                themeMode = themeMode,
                                onSelectThemeMode = { next ->
                                    themeMode = next
                                    uiPrefs.themeMode = next
                                },
                                accentSelection = accentSelection,
                                customSlots = customSlots,
                                onSelectAccentSelection = { next ->
                                    uiPrefs.selectedAccentId = next.id
                                    accentSelection = uiPrefs.resolveAccentSelection()
                                },
                                onSaveCustomAccent = { slot, color ->
                                    uiPrefs.setCustomAccent(slot, color)
                                    customSlots = (0..2).map { uiPrefs.customAccent(it) }
                                },
                                onDeleteCustomAccent = { slot ->
                                    uiPrefs.setCustomAccent(slot, null)
                                    customSlots = (0..2).map { uiPrefs.customAccent(it) }
                                    if ((accentSelection as? AccentSelection.Custom)?.slot == slot) {
                                        uiPrefs.selectedAccentId = ActiveChatAccent.NEON_BLUE.id
                                        accentSelection = uiPrefs.resolveAccentSelection()
                                    }
                                },
                                activeAnimation = activeAnimation,
                                onSelectAnimation = { next ->
                                    activeAnimation = next
                                    uiPrefs.activeChatAnimation = next
                                },
                                appLanguage = appLanguage,
                                onSelectLanguage = ::selectAppLanguage,
                                backgroundSyncEnabled = backgroundSyncEnabled,
                                onBackgroundSyncEnabledChange = { next ->
                                    backgroundSyncEnabled = next
                                    uiPrefs.backgroundSyncEnabled = next
                                },
                                wifiSyncPolicy = wifiSyncPolicy,
                                onWifiSyncPolicyChange = { next ->
                                    wifiSyncPolicy = next
                                    uiPrefs.wifiSyncPolicy = next
                                },
                                cellularSyncPolicy = cellularSyncPolicy,
                                onCellularSyncPolicyChange = { next ->
                                    cellularSyncPolicy = next
                                    uiPrefs.cellularSyncPolicy = next
                                },
                                screenPrivacyEnabled = screenPrivacyEnabled,
                                onScreenPrivacyEnabledChange = { next ->
                                    screenPrivacyEnabled = next
                                    uiPrefs.screenPrivacyEnabled = next
                                },
                                backgroundNotificationsEnabled = backgroundNotificationsEnabled,
                                onBackgroundNotificationsEnabledChange = { next ->
                                    backgroundNotificationsEnabled = next
                                    uiPrefs.backgroundNotificationsEnabled = next
                                    if (!next) {
                                        r.revokeWakeTokenOnToggleOff()
                                    } else {
                                        r.enableBackgroundNotificationsSync {
                                            MobilePush.initialize(app)
                                        }
                                    }
                                    MobilePush.initialize(app)
                                },
                                onOpenBatterySettings = ::openBatterySettings,
                                onRequireDangerAuth = { title, sub, cancelled, ok, onCancel ->
                                    DeviceAuthGuard.authenticateDangerAction(
                                        activity = this@MainActivity,
                                        title = title,
                                        subtitle = sub,
                                        cancelledMessage = cancelled,
                                        onSuccess = ok,
                                        onCancelled = onCancel,
                                    )
                                },
                                privateProfiles = privateProfiles,
                                onTogglePrivateProfile = { ref, enabled ->
                                    val scope = r.stableBindingEpoch
                                    if (scope.isNotBlank()) {
                                        val next = uiPrefs.togglePrivateProfile(scope, ref, enabled)
                                        privateProfiles = next
                                        r.setActivePrivateProfiles(next)
                                        r.syncSealedProfilesNow(next)
                                        exportUnlockedChatKey = null
                                        pendingUnlockExportDialog = false
                                        syncExportGate(sealed = next, unlockedKey = null)
                                        if (enabled) {
                                            voiceController.cancelCapture()
                                            r.profileReads.purgePrivateProfile(ref)
                                        }
                                    }
                                },
                                onLockNow = {
                                    settingsOpen = false
                                    exportUnlockedChatKey = null
                                    pendingUnlockExportDialog = false
                                    r.lockSession()
                                },
                                onManualUpdateCheck = {
                                    uiPrefs.dismissedUpdateVersionCode = 0L
                                    dismissedUpdateVersion = 0L
                                    r.appUpdater?.checkForUpdate(autoDownload = false, force = true)
                                },
                                onAuthenticateForPairing = ::authenticateForPairing,
                            )
                            else -> {
                                val modelScopeKey = r.profileReads.state.chat?.key?.let { "${it.pc.binding}|${it.profileRef}" }.orEmpty()
                                LaunchedEffect(modelScopeKey) {
                                    if (modelScopeKey.isNotEmpty()) {
                                        pinnedModels = uiPrefs.pinnedModelsFor(modelScopeKey)
                                        hiddenDesktopModels = uiPrefs.hiddenDesktopModelsFor(modelScopeKey)
                                    } else {
                                        pinnedModels = emptyList()
                                        hiddenDesktopModels = emptySet()
                                    }
                                }
                                ProfileConversationPages(
                                state = r.profileReads.state,
                                light = light,
                                onSettings = {
                                    exportUnlockedChatKey = null
                                    pendingUnlockExportDialog = false
                                    syncExportGate(unlockedKey = null, inSettings = true)
                                    voiceController.stopLiveVoiceChat()
                                    voiceController.cancelCapture()
                                    voiceController.stopSpeech()
                                    settingsOpen = true
                                },
                                onRefresh = { r.refresh() },
                                onMore = r.profileReads::more,
                                onOpen = { key ->
                                    if (r.profileReads.state.chat?.key != key) {
                                        voiceController.cancelCapture()
                                    }
                                    if (exportUnlockedChatKey != null && exportUnlockedChatKey != key) {
                                        revokeExportGrantSync(inSettings = false)
                                    }
                                    r.profileReads.open(key)
                                },
                                onClose = {
                                    exportUnlockedChatKey = null
                                    pendingUnlockExportDialog = false
                                    syncExportGate(unlockedKey = null)
                                    voiceController.stopLiveVoiceChat()
                                    voiceController.cancelCapture()
                                    r.profileReads.closeChat()
                                },
                                onRetry = r.profileReads::retryChat,
                                onOlder = r.profileReads::older,
                                onDraftChange = r.profileReads::updateDraft,
                                onSend = { r.profileReads.sendCurrent() },
                                onEnqueue = { r.profileReads.enqueueCurrent() },
                                onCheckReceipt = r.profileReads::checkPendingReceipt,
                                onDeleteQueued = r.profileReads::deleteLocalQueued,
                                onCheckQueuedReceipt = r.profileReads::checkQueuedReceipt,
                                onForceSendQueued = r.profileReads::forceSendQueued,
                                onCreateSession = { ref, title -> r.profileReads.createSession(ref, title) },
                                onCreateSessionInProject = { ref, title, projId -> r.profileReads.createSession(ref, title, projId) },
                                onLoadProjects = r.profileReads::loadProjects,
                                onRetryCreate = r.profileReads::retryPendingCreate,
                                onDecideApproval = r.profileReads::decideApproval,
                                onRespondClarify = r.profileReads::respondClarify,
                                onPinConversation = r.profileReads::pinConversation,
                                onRenameConversation = r.profileReads::renameConversation,
                                onInterrupt = r.profileReads::interruptCurrent,
                                onPickImage = {
                                    pendingPickerOpening = r.profileReads.state.chat?.opening
                                    app.externalPickerInFlight = true
                                    app.externalPickerStartedAtMs = SystemClock.elapsedRealtime()
                                    imagePicker.launch("image/*")
                                },
                                onTakePhoto = ::launchCameraCapture,
                                onPickDocument = {
                                    pendingPickerOpening = r.profileReads.state.chat?.opening
                                    app.externalPickerInFlight = true
                                    app.externalPickerStartedAtMs = SystemClock.elapsedRealtime()
                                    documentPicker.launch(AttachmentPolicy.SUPPORTED_DOCUMENT_MIMES)
                                },
                                onClearAttachment = r.profileReads::clearAttachment,
                                onRemoveAttachment = r.profileReads::removeAttachment,
                                onRetryShare = r.profileReads::retrySharedAttachment,
                                onPreviewAttachment = { bytes ->
                                    val srcKey = r.profileReads.state.chat?.key
                                    if (srcKey != null) {
                                        val matchedDraft = r.profileReads.state.chat?.effectiveAttachments
                                            ?.firstOrNull { it.previewBytes.contentEquals(bytes) }
                                        lifecycleScope.launch {
                                            val bmp = withContext(Dispatchers.IO) {
                                                SafeBitmapDecoder.decodeBounded(bytes, maxDim = 2048)
                                            }
                                            if (r.profileReads.state.chat?.key != srcKey || !r.sessionUnlocked) return@launch
                                            if (bmp != null) {
                                                val detectedMime = matchedDraft?.mime?.takeIf { it.startsWith("image/") }
                                                    ?: detectImageMime(bytes)
                                                val detectedName = matchedDraft?.filename?.takeIf { it.isNotBlank() }
                                                    ?: defaultImageFilename(detectedMime)
                                                previewImage = ActiveImagePreview(
                                                    bmp,
                                                    srcKey,
                                                    rawBytes = bytes,
                                                    rawMime = detectedMime,
                                                    filename = detectedName,
                                                )
                                                previewError = null
                                            } else {
                                                previewImage = null
                                                previewError = locStr(R.string.err_image_preview)
                                            }
                                        }
                                    }
                                },
                                onLoadReplyImage = r.profileReads::loadReplyMedia,
                                onLoadReplyMediaDetailed = r.profileReads::loadReplyMediaDetailed,
                                onFormatReplyMediaError = r.profileReads::formatReplyMediaError,
                                onPeekCachedReplyMedia = r.profileReads::peekCachedReplyMedia,
                                onPreviewBitmap = { bmp ->
                                    val srcKey = r.profileReads.state.chat?.key
                                    if (srcKey != null) {
                                        previewImage = ActiveImagePreview(bmp, srcKey)
                                        previewError = null
                                    }
                                },
                                onPreviewImageBytes = { bmp, bytes, mime, filename ->
                                    val srcKey = r.profileReads.state.chat?.key
                                    if (srcKey != null) {
                                        previewImage = ActiveImagePreview(bmp, srcKey, rawBytes = bytes, rawMime = mime, filename = filename)
                                        previewError = null
                                    }
                                },
                                onRefreshSessionFiles = { r.profileReads.loadSessionFiles() },
                                onToggleLocalVad = voiceController::toggleLocalVad,
                                overlayEnabled = overlayEnabled,
                                onRequestOverlayPermission = ::openOverlayPermissionSettings,
                                onLoadOperationGroup = r.profileReads::loadOperationGroup,
                                isRecordingVoice = voiceController.isRecording,
                                isManualRecordingPaused = voiceController.isManualRecordingPaused,
                                manualRecordingPauseReason = voiceController.manualPauseReason,
                                recordingElapsedMsProvider = { voiceController.elapsedMs },
                                recordingLevelProvider = { voiceController.liveLevel },
                                onStartRecordVoice = voiceController::startVoiceNote,
                                onResumeRecordVoice = voiceController::resumeManualRecording,
                                onCancelRecordVoice = voiceController::cancelCapture,
                                onStopRecordToDraft = { voiceController.stopCapture(autoSend = false) },
                                onStopRecordAndSend = { voiceController.stopCapture(autoSend = true) },
                                liveVoicePhase = voiceController.liveVoicePhase,
                                liveVoiceError = voiceController.liveVoiceError,
                                onStartLiveVoiceChat = voiceController::startLiveVoiceChat,
                                onLiveVoicePrimaryAction = voiceController::onLiveVoicePrimaryAction,
                                onCloseLiveVoiceChat = voiceController::stopLiveVoiceChat,
                                localVadEnabled = voiceController.localVadEnabled,
                                vadSpeechDetected = voiceController.vadSpeechDetected,
                                vadSilenceProgress = voiceController.vadSilenceProgress,
                                backgroundFgsEnabled = voiceController.backgroundFgsEnabled,
                                liveVoicePauseReason = voiceController.pauseReason,
                                onToggleBackgroundFgs = voiceController::toggleBackgroundFgs,
                                onToggleLiveVoicePause = voiceController::toggleLiveVoicePause,
                                awaitingManualLiveConfirm = voiceController.awaitingManualLiveConfirm,
                                onConfirmPendingLiveVoice = voiceController::confirmPendingLiveManualRecording,
                                onDiscardPendingLiveVoice = voiceController::discardPendingLiveManualRecording,
                                onApplyVoiceDraft = {
                                    if (voiceController.liveVoicePhase == org.hermesmobile.app.ui.LiveVoicePhase.PAUSED) {
                                        voiceController.stopLiveVoiceChat()
                                    }
                                    r.profileReads.applyVoiceDraftToComposer()
                                },
                                onEditVoiceDraft = r.profileReads::editVoiceDraft,
                                onClearVoiceDraft = r.profileReads::clearVoiceDraft,
                                onCheckVoiceDraftStatus = r.profileReads::checkVoiceDraftStatus,
                                onSpeakMessage = { id ->
                                    if (voiceController.liveVoicePhase == org.hermesmobile.app.ui.LiveVoicePhase.IDLE) {
                                        r.profileReads.speakProfileMessage(id)
                                    }
                                },
                                isPlayingSpeech = voiceController.isPlayingSpeech,
                                onPlaySpeech = { voiceController.playSpeech(it) },
                                onStopSpeech = voiceController::stopSpeech,
                                onClearSpeech = { voiceController.stopSpeech(); r.profileReads.clearSpeech() },
                                onCheckSpeechStatus = r.profileReads::checkSpeechStatus,
                                onPauseChat = {
                                    exportUnlockedChatKey = null
                                    pendingUnlockExportDialog = false
                                    syncExportGate(unlockedKey = null)
                                    voiceController.stopLiveVoiceChat()
                                    voiceController.cancelCapture()
                                    r.profileReads.pauseChat()
                                },
                                hasDraftFor = r.profileReads::hasDraft,
                                activeAccent = (accentSelection as? AccentSelection.Preset)?.accent ?: ActiveChatAccent.NEON_BLUE,
                                activeAnimation = activeAnimation,
                                accentSelection = accentSelection,
                                updateBanner = updateBannerContent,
                                onDismissCreateError = r.profileReads::clearCreateError,
                                onDismissSendError = r.profileReads::clearChatSendError,
                                onRefreshControls = { r.profileReads.refreshSessionControls(forceRefresh = false) },
                                onForceRefreshControls = { r.profileReads.refreshSessionControls(forceRefresh = true) },
                                onUpdateControls = { m, p, eff, conf -> r.profileReads.updateSessionControls(m, p, eff, conf) },
                                onSelectAndAddModel = { prov, model ->
                                    if (r.profileReads.state.chat?.controls?.visibleModelsSync == true) {
                                        r.profileReads.updateSessionControls(model = model, provider = prov, addToVisibleList = true)
                                    } else {
                                        if (modelScopeKey.isNotEmpty()) {
                                            val dv = r.profileReads.state.chat?.controls?.visibleModels?.toSet().orEmpty()
                                            val (nextPinned, nextHidden) = uiPrefs.addSelectedModel(prov, model, dv, scopeKey = modelScopeKey)
                                            pinnedModels = nextPinned
                                            hiddenDesktopModels = nextHidden
                                        }
                                        r.profileReads.updateSessionControls(model = model, provider = prov)
                                    }
                                },
                                onCompactSession = r.profileReads::compactCurrentSession,
                                onSteer = { r.profileReads.steerCurrent() },
                                pinnedModels = pinnedModels,
                                hiddenDesktopModels = hiddenDesktopModels,
                                onTogglePinModel = { prov, model ->
                                    if (modelScopeKey.isNotEmpty()) {
                                        pinnedModels = uiPrefs.togglePinnedModel(prov, model, scopeKey = modelScopeKey)
                                    }
                                },
                                onAddSelectedModel = { prov, model ->
                                    if (r.profileReads.state.chat?.controls?.visibleModelsSync == true) {
                                        r.profileReads.updateModelVisibility(prov, model, visible = true)
                                    } else if (modelScopeKey.isNotEmpty()) {
                                        val dv = r.profileReads.state.chat?.controls?.visibleModels?.toSet().orEmpty()
                                        val (nextPinned, nextHidden) = uiPrefs.addSelectedModel(prov, model, dv, scopeKey = modelScopeKey)
                                        pinnedModels = nextPinned
                                        hiddenDesktopModels = nextHidden
                                    }
                                },
                                onRemoveSelectedModel = { prov, model ->
                                    if (r.profileReads.state.chat?.controls?.visibleModelsSync == true) {
                                        r.profileReads.updateModelVisibility(prov, model, visible = false)
                                    } else if (modelScopeKey.isNotEmpty()) {
                                        val dv = r.profileReads.state.chat?.controls?.visibleModels?.toSet().orEmpty()
                                        val (nextPinned, nextHidden) = uiPrefs.removeSelectedModel(prov, model, dv, scopeKey = modelScopeKey)
                                        pinnedModels = nextPinned
                                        hiddenDesktopModels = nextHidden
                                    }
                                },
                                onPreviewVideo = { previewVideo = it },
                                onEnsureSkillsLoaded = { r.profileReads.refreshSkills() },
                                privateProfiles = privateProfiles,
                                exportUnlockedForChat = activeChatExportUnlocked,
                                onRequestTogglePrivateExport = {
                                    if (activeChatExportUnlocked) {
                                        exportUnlockedChatKey = null
                                        syncExportGate(unlockedKey = null)
                                    } else {
                                        pendingUnlockExportDialog = true
                                    }
                                },
                            )
                            }
                        }
                    }
                    if (!r.loading && r.paired && !r.sessionUnlocked) {
                        HermesLockScreen(
                            light = light,
                            palette = accentSelection.palette(light),
                            onUnlock = ::promptBankUnlock,
                        )
                    }
                    if (showLaunchOverlay) {
                        HermesLaunchOverlay(
                            light = light,
                            palette = accentSelection.palette(light),
                            versionLabel = versionLabel,
                            hydrated = !r.loading,
                            skipImmediately = skipLaunchOverlay,
                            pinnedPrefetchDone = !r.paired || !backgroundSyncEnabled || r.profileReads.state.pinnedPrefetchDone,
                            onFinished = { showLaunchOverlay = false },
                        )
                    }
                }
            }
        }
        }
    }
}

/**
 * Configuration changes (e.g. tablet rotation or attaching a physical keyboard) must NOT lock
 * the session or kill Live Voice unless the screen is actually off/locked (M8).
 */
internal fun shouldLockOnStop(
    isChangingConfigurations: Boolean,
    screenOffOrLocked: Boolean,
    paired: Boolean,
    pickerActive: Boolean,
    liveVoiceBgActive: Boolean,
): Boolean = screenOffOrLocked || (!isChangingConfigurations && paired && !pickerActive && !liveVoiceBgActive)

internal fun detectImageMime(bytes: ByteArray): String = when {
    bytes.size >= 3 && bytes[0] == 0xFF.toByte() && bytes[1] == 0xD8.toByte() && bytes[2] == 0xFF.toByte() -> "image/jpeg"
    bytes.size >= 12 &&
        bytes[0] == 'R'.code.toByte() && bytes[1] == 'I'.code.toByte() && bytes[2] == 'F'.code.toByte() && bytes[3] == 'F'.code.toByte() &&
        bytes[8] == 'W'.code.toByte() && bytes[9] == 'E'.code.toByte() && bytes[10] == 'B'.code.toByte() && bytes[11] == 'P'.code.toByte() -> "image/webp"
    else -> "image/png"
}

internal fun defaultImageFilename(mime: String): String = when (mime.lowercase()) {
    "image/jpeg", "image/jpg" -> "hermes_image.jpg"
    "image/webp" -> "hermes_image.webp"
    else -> org.hermesmobile.app.ui.components.MediaShareActions.IMAGE_EXPORT_NAME
}
