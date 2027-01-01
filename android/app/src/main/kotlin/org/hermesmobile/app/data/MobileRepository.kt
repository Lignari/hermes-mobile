package org.hermesmobile.app.data

import android.app.Application
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.io.File
import java.security.MessageDigest
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import org.hermesmobile.app.MobilePushStatus
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.UiPreferences
import org.hermesmobile.app.ui.localizedText
import org.hermesmobile.app.ui.localizedText

fun JSONArray.objects(): List<JSONObject> = (0 until length()).mapNotNull { optJSONObject(it) }

/**
 * Root multi-profile repository owning encrypted pairing credentials, trusted device token
 * rotation, direct Tailscale notifications, private OTA updates, and the LocalProfileReads engine.
 * Always enters modern multi-profile mode on paired cold start — never falls back to legacy UI.
 */
class MobileRepository internal constructor(
    private val store: LocalStore,
    private val dispatcher: CoroutineDispatcher = Dispatchers.Main.immediate,
    private val asyncLoad: Boolean = false,
    private val installationKeys: InstallationKeys = AndroidInstallationKeys,
    private val gatewayFactory: (String, String, String) -> Gateway = { url, access, pin -> Gateway(url, access, pin) },
    private val profileCacheFactory: ((LocalStore) -> ProfileCachePersistence)? = null,
    private val otaDir: File? = null,
    private val updateInspector: AppUpdateInspector? = null,
    private val isNetworkOnline: () -> Boolean = { true },
    private val prefetchConfigProvider: () -> BackgroundPrefetchConfig = { BackgroundPrefetchConfig(enabled = false) },
    private val networkTransport: () -> PrefetchTransport = { PrefetchTransport.WIFI },
    private val sharedCacheDir: File? = null,
    private val captureCacheDir: File? = null,
    private val videoCacheDir: File? = null,
    private val onClearVideoCacheFiles: (() -> Unit)? = null,
    private val onClearNotifications: () -> Unit = {},
    private val onClearModelPrefs: () -> Unit = {},
    private val onClearPrivateProfiles: () -> Unit = {},
    private val requireAppUnlock: Boolean = false,
    private val wakeStore: WakeTokenPersistence? = null,
    private val onUnlockCacheCipher: (() -> Boolean)? = null,
    private val onLockCacheCipher: (() -> Unit)? = null,
    private val isDeviceLocked: () -> Boolean = { false },
    private val backgroundNotificationsEnabledProvider: () -> Boolean = { true },
    private val privateProfilesProvider: (() -> Set<String>)? = null,
    private val onWakeTokenUpdated: () -> Unit = {},
    private val privateProfilesLoader: ((String) -> Set<String>)? = null,
) {
    constructor(app: Application, startupCacheClean: Boolean = true) : this(
        store = SecureStore(app),
        asyncLoad = true,
        requireAppUnlock = true,
        wakeStore = WakeStore(app),
        profileCacheFactory = { s ->
            val ss = s as SecureStore
            val prefs = UiPreferences(app)
            val prefQuarantined = try { prefs.cacheQuarantined } catch (_: Exception) { true }
            EncryptedProfileCacheStore(
                cacheDir = app.cacheDir,
                cipherProvider = { ss.cacheCipher() },
                onRotateKey = { ss.rotateCacheKey() },
                initialQuarantined = !startupCacheClean || prefQuarantined,
                onQuarantineChanged = { q -> try { prefs.setCacheQuarantinedDurable(q) } catch (_: Exception) { false } },
                draftsDir = app.noBackupFilesDir,
            )
        },
        otaDir = File(app.cacheDir, "ota"),
        sharedCacheDir = File(app.cacheDir, "shared"),
        captureCacheDir = File(app.cacheDir, "capture"),
        videoCacheDir = File(app.cacheDir, "reply-video-cache"),
        onClearVideoCacheFiles = {
            org.hermesmobile.app.ui.components.MediaShareActions.clearReplyVideoCache(app)
        },
        onClearNotifications = {
            try {
                app.getSystemService(android.app.NotificationManager::class.java)?.cancelAll()
            } catch (_: Exception) {
            }
        },
        onClearModelPrefs = {
            try {
                UiPreferences(app).clearAllModelPrefs()
            } catch (_: Exception) {
            }
        },
        onClearPrivateProfiles = {
            try {
                UiPreferences(app).clearAllPrivateProfiles()
            } catch (_: Exception) {
            }
        },
        isDeviceLocked = {
            try {
                app.getSystemService(android.app.KeyguardManager::class.java)?.isKeyguardLocked == true
            } catch (_: Exception) {
                false
            }
        },
        backgroundNotificationsEnabledProvider = {
            try {
                UiPreferences(app).backgroundNotificationsEnabled
            } catch (_: Exception) {
                true
            }
        },
        onWakeTokenUpdated = {
            (app as? org.hermesmobile.app.MobileApp)?.let { org.hermesmobile.app.MobilePush.initialize(it) }
        },
        privateProfilesLoader = { scopeId ->
            if (scopeId.isBlank()) emptySet()
            else try {
                UiPreferences(app).privateProfilesFor(scopeId)
            } catch (_: Exception) {
                emptySet()
            }
        },
        updateInspector = AndroidAppUpdateInspector(app),
        prefetchConfigProvider = {
            val prefs = UiPreferences(app)
            BackgroundPrefetchConfig(prefs.backgroundSyncEnabled, prefs.wifiSyncPolicy, prefs.cellularSyncPolicy)
        },
        networkTransport = {
            try {
                val cm = app.getSystemService(ConnectivityManager::class.java)
                val net = cm?.activeNetwork
                val caps = if (net != null) cm.getNetworkCapabilities(net) else null
                prefetchTransport(
                    wifi = caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true,
                    cellular = caps?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true,
                    ethernet = caps?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true,
                )
            } catch (_: Exception) {
                PrefetchTransport.UNKNOWN
            }
        },
        isNetworkOnline = {
            try {
                val cm = app.getSystemService(ConnectivityManager::class.java)
                val net = cm?.activeNetwork
                val caps = if (net != null) cm.getNetworkCapabilities(net) else null
                caps?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true
            } catch (_: Exception) {
                true
            }
        },
    )

    private val scope = CoroutineScope(SupervisorJob() + dispatcher)
    private val authMutex = Mutex()
    private val persistMutex = Mutex()
    private val wakeMutex = Mutex()
    private val sealedSyncMutex = Mutex()
    private val notificationLock = Any()

    private val profileCache: ProfileCachePersistence? by lazy {
        runCatching { profileCacheFactory?.invoke(store) }.getOrNull()
    }
    internal val appUpdater: AppUpdateController? by lazy {
        val dir = otaDir ?: return@lazy null
        val inspector = updateInspector ?: return@lazy null
        AppUpdateController(
            scope = scope,
            otaDir = dir,
            inspector = inspector,
            fetchLatest = httpBridge::fetchAppUpdateLatest,
            downloadApk = httpBridge::downloadAppUpdateApk,
        )
    }

    private var cacheFailure by mutableStateOf(false)
    internal val initialReadFailed: Boolean get() = cacheFailure
    private var saved: JSONObject = try {
        if (asyncLoad) JSONObject() else store.load()
    } catch (_: Exception) {
        cacheFailure = true
        JSONObject()
    }

    var endpoint by mutableStateOf(saved.optString("endpoint"))
        private set
    private var token = saved.optString("token")
    private var refreshToken = saved.optString("refresh_token")
    private var pin = saved.optString("pin")

    var lightMode by mutableStateOf(saved.optBoolean("light_mode", false))
        private set
    var status by mutableStateOf(
        if (cacheFailure) localizedText(
            pl = "Błąd odszyfrowania — dane zachowane",
            en = "Decryption error — data preserved",
            de = "Entschlüsselungsfehler — Daten erhalten",
            es = "Error de descifrado — datos conservados",
            fr = "Erreur de déchiffrement — données conservées",
        ) else "",
    )
        private set
    private var statusResolver by mutableStateOf<((AppLanguage) -> String)?>(
        if (cacheFailure) ({ lang ->
            localizedText(
                pl = "Błąd odszyfrowania — dane zachowane",
                en = "Decryption error — data preserved",
                de = "Entschlüsselungsfehler — Daten erhalten",
                es = "Error de descifrado — datos conservados",
                fr = "Erreur de déchiffrement — données conservées",
                language = lang,
            )
        }) else null,
    )
    fun localizedStatus(language: AppLanguage = AppLanguageRegistry.current): String =
        statusResolver?.invoke(language) ?: status
    var pushStatusState by mutableStateOf<MobilePushStatus>(MobilePushStatus.Inactive)
        private set
    val pushStatus: String
        get() = pushStatusState.format(AppLanguageRegistry.current)
    var busy by mutableStateOf(false)
        private set
    var loading by mutableStateOf(asyncLoad)
        private set
    var paired by mutableStateOf(token.isNotBlank() || saved.has(TRUSTED_DEVICE))
        private set
    var stableBindingEpoch by mutableStateOf(if (paired) saved.optString("binding_id") else "")
        private set

    @Volatile
    private var scopeGeneration = 0L
    @Volatile
    private var sessionLockGeneration = 0L
    @Volatile
    private var wakeConsentGeneration = 0L
    @Volatile
    private var sealedProfilesDirty = false
    @Volatile
    private var isVisible = false
    @Volatile
    private var liveVoiceBackgroundActive = false

    @Volatile
    var onSessionLocked: (() -> Unit)? = null

    private fun clearVideoCacheNow() {
        val cb = onClearVideoCacheFiles
        if (cb != null) runCatching { cb() }
        else runCatching { videoCacheDir?.deleteRecursively() }
    }
    @Volatile
    private var trustedExpiresAt = Long.MAX_VALUE
    @Volatile
    private var trustedRetryAt = 0L
    @Volatile
    private var logoutSaveFailed = false
    private var initialLoad: Job? = null

    private fun pairingAuthority(): ProfileReadAuthority? =
        if (paired && !loading && !cacheFailure) ProfileReadAuthority(bindingFingerprint(), scopeGeneration) else null

    private fun profileReadAuthority(): ProfileReadAuthority? =
        if ((isVisible || liveVoiceBackgroundActive) && paired && !loading && !cacheFailure && (!requireAppUnlock || sessionUnlocked)) {
            ProfileReadAuthority(bindingFingerprint(), scopeGeneration)
        } else null

    private val httpBridge = ProfileHttpBridge(
        endpointProvider = { endpoint },
        pinProvider = { pin },
        tokenProvider = { token },
        pairedProvider = { paired },
        hasTrustedDevice = { saved.has(TRUSTED_DEVICE) },
        trustedDeviceProvider = ::trust,
        profileReadAuthority = ::profileReadAuthority,
        profileReadsEnabled = { profileReads.state.enabled },
        ensureProfileAuth = ::ensureProfileAuth,
        gatewayFactory = gatewayFactory,
    )

    private var activePrivateProfiles: Set<String> = emptySet()

    fun setActivePrivateProfiles(profiles: Set<String>) {
        activePrivateProfiles = profiles
    }

    private fun currentPrivateProfiles(): Set<String> =
        privateProfilesProvider?.invoke()
            ?: privateProfilesLoader?.invoke(stableBindingEpoch)
            ?: activePrivateProfiles

    internal fun loadWakeCredentials(): WakeCredentials? = runCatching { wakeStore?.load() }.getOrNull()

    var sessionUnlocked by mutableStateOf(!requireAppUnlock)
        private set
    var unlockError by mutableStateOf<String?>(null)
        private set
    internal var lockedStorePending by mutableStateOf(false)
        private set
    val bankModeEnabled: Boolean get() = requireAppUnlock
    private var verifiedHardwareKey by mutableStateOf<Boolean?>(null)
    val hardwareKeyProtected: Boolean
        get() = verifiedHardwareKey ?: (saved.optJSONObject(TRUSTED_DEVICE)?.optBoolean("hardware_auth", false) == true)

    internal val profileReads: LocalProfileReads = LocalProfileReads(
        scope = scope,
        authority = ::profileReadAuthority,
        source = httpBridge,
        outboxPersistence = object : ProfileOutboxPersistence {
            override fun load(): List<ProfileQueuedItem> =
                if (loading || cacheFailure) emptyList()
                else ProfileOutboxJson.decode(saved.optJSONArray(ProfileOutboxJson.STORE_KEY))

            override fun save(items: List<ProfileQueuedItem>) {
                scope.launch(start = kotlinx.coroutines.CoroutineStart.UNDISPATCHED) { saveAwait(items) }
            }

            override suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
                val generation = scopeGeneration
                val original = saved
                return try {
                    persistMutex.withLock {
                        if (loading || cacheFailure || scopeGeneration != generation || saved !== original) {
                            return@withLock false
                        }
                        val priv = currentPrivateProfiles()
                        val persistable = items.filterNot { it.profileRef in priv }
                        val committed = settingsSnapshot()
                        // Detach mutable settings on Main. Only the worker builds and serializes the queue.
                        val encoded = withContext(Dispatchers.IO) {
                            val array = persistable.takeIf { it.isNotEmpty() }?.let(ProfileOutboxJson::encode)
                            if (array != null) committed.put(ProfileOutboxJson.STORE_KEY, array)
                            store.save(committed)
                            array
                        }
                        if (scopeGeneration != generation || saved !== original) return@withLock false
                        if (encoded == null) saved.remove(ProfileOutboxJson.STORE_KEY)
                        else saved.put(ProfileOutboxJson.STORE_KEY, encoded)
                        true
                    }
                } catch (c: CancellationException) {
                    throw c
                } catch (_: Exception) {
                    false
                }
            }
        },
        enableLiveLoop = true,
        cachePersistence = { profileCache },
        cacheAuthority = ::pairingAuthority,
        isNetworkOnline = isNetworkOnline,
        prefetchConfigProvider = prefetchConfigProvider,
        networkTransport = networkTransport,
        privateProfilesProvider = ::currentPrivateProfiles,
        onClearVideoCache = {
            scope.launch(Dispatchers.IO) { clearVideoCacheNow() }
        },
    )

    private val pairingController = DevicePairingController(
        scope = scope,
        installationKeys = installationKeys,
        gatewayFactory = gatewayFactory,
        savedProvider = { saved },
        endpointProvider = { endpoint },
        pinProvider = { pin },
        pairedProvider = { paired },
        bindingFingerprint = ::bindingFingerprint,
        mobileDeviceIdentity = ::mobileDeviceIdentity,
        savePendingTrust = ::savePendingTrust,
        clearPendingTrust = ::clearPendingTrust,
        installPairing = ::installPairing,
        onStatus = {
            statusResolver = null
            status = it
        },
        onStatusLocalized = { resolver ->
            statusResolver = resolver
            status = resolver(AppLanguageRegistry.current)
        },
        onPairedReady = { forceLocked ->
            if (requireAppUnlock && (forceLocked || token.isBlank())) {
                sessionUnlocked = false
                unlockError = null
            } else {
                if (requireAppUnlock) {
                    val cipherOk = (onUnlockCacheCipher ?: { (store as? SecureStore)?.unlockCacheCipher() ?: true }).invoke()
                    if (!cipherOk) {
                        lockSession()
                        return@DevicePairingController
                    }
                    sessionUnlocked = true
                    unlockError = null
                }
                profileReads.enable()
                profileReads.refresh(reopen = true)
                scope.launch {
                    ensureWakeTokenSynced()
                    syncSealedProfilesToBridge()
                }
            }
        },
        runAction = ::action,
        currentLockGeneration = { synchronized(notificationLock) { sessionLockGeneration } },
        isForegroundUnlockedForPairing = { isVisible && !isDeviceLocked() },
        requireTrustedDevice = requireAppUnlock,
    )

    val pairingId: String get() = pairingController.pairingId
    val pairingState: String get() = pairingController.pairingState
    val pairingFingerprint: String get() = pairingController.pairingFingerprint
    val hasPendingDeviceKey: Boolean get() = !paired && !loading && !cacheFailure && pairingController.hasPendingTrust()

    internal val recoveryPairingAvailable: Boolean
        get() = paired && !saved.has(TRUSTED_DEVICE) && !loading && !cacheFailure && stableBindingEpoch.isNotBlank()

    internal val trustMigrationAvailable: Boolean
        get() = paired && !saved.has(TRUSTED_DEVICE) && mobileDeviceIdentity() != null && !loading && !cacheFailure

    private fun startInitialLoad() {
        initialLoad = scope.launch {
            try {
                // R15-54: Bound initial encrypted store read so hydrated/loading never hangs indefinitely.
                val loaded = withTimeoutOrNull(10_000L) { withContext(Dispatchers.IO) { store.load() } }
                    ?: throw java.io.IOException("Initial read timed out")
                statusResolver = null
                lockedStorePending = false
                cacheFailure = false
                saved = loaded
                endpoint = loaded.optString("endpoint")
                token = if (requireAppUnlock || loaded.has(TRUSTED_DEVICE)) "" else loaded.optString("token")
                refreshToken = if (requireAppUnlock || loaded.has(TRUSTED_DEVICE)) "" else loaded.optString("refresh_token")
                pin = loaded.optString("pin")
                lightMode = loaded.optBoolean("light_mode", false)
                paired = loaded.optString("token").isNotBlank() || loaded.has(TRUSTED_DEVICE)
                if (paired && loaded.optString("binding_id").isBlank()) {
                    loaded.put("binding_id", UUID.randomUUID().toString())
                    withContext(Dispatchers.IO) { store.save(sanitizedForDisk(loaded)) }
                }
                stableBindingEpoch = if (paired) loaded.optString("binding_id") else ""
                val trustedAlias = loaded.optJSONObject(TRUSTED_DEVICE)?.optString("alias").orEmpty()
                verifiedHardwareKey = if (trustedAlias.isNotBlank()) {
                    withContext(Dispatchers.IO) { runCatching { installationKeys.isHardwareBacked(trustedAlias) }.getOrDefault(false) }
                } else {
                    null
                }
                status = if (paired) {
                    localizedText(
                        pl = "Połączenie wieloprofilowe aktywne",
                        en = "Multi-profile connection active",
                        de = "Multi-Profil-Verbindung aktiv",
                        es = "Conexión multiperfil activa",
                        fr = "Connexion multi-profil active",
                    )
                } else {
                    localizedText(
                        pl = "Nie skonfigurowano połączenia",
                        en = "Connection not configured",
                        de = "Verbindung nicht konfiguriert",
                        es = "Conexión no configurada",
                        fr = "Connexion non configurée",
                    )
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                if (isDeviceLocked()) {
                    lockedStorePending = true
                    status = localizedText(
                        pl = "Odblokuj ekran urządzenia, aby wczytać dane",
                        en = "Unlock device screen to load data",
                        de = "Bildschirm entsperren, um Daten zu laden",
                        es = "Desbloquea la pantalla para cargar los datos",
                        fr = "Déverrouillez l'écran pour charger les données",
                    )
                } else {
                    cacheFailure = true
                    status = localizedText(
                        pl = "Błąd odszyfrowania — dane zachowane",
                        en = "Decryption error — data preserved",
                        de = "Entschlüsselungsfehler — Daten erhalten",
                        es = "Error de descifrado — datos conservados",
                        fr = "Erreur de déchiffrement — données préservées",
                    )
                }
            } finally {
                loading = false
            }
            if (!cacheFailure && !lockedStorePending) {
                if (!paired && saved.has(PENDING_DEVICE_KEY)) {
                    pairingController.hydratePendingIdentity()
                    if (isVisible) {
                        resumePendingTrust()
                    }
                } else if (paired && (!requireAppUnlock || sessionUnlocked)) {
                    profileReads.enable()
                    if (isVisible && !resumePendingTrust()) {
                        Gateway.evictIdleConnections()
                        profileReads.refresh(reopen = true)
                    }
                }
            }
        }
    }

    init {
        if (asyncLoad) {
            startInitialLoad()
        } else if (paired && !cacheFailure) {
            if (saved.optString("binding_id").isBlank()) {
                saved.put("binding_id", UUID.randomUUID().toString())
                stableBindingEpoch = saved.optString("binding_id")
            }
            if (!requireAppUnlock || sessionUnlocked) {
                profileReads.enable()
            }
        }
    }

    internal fun retryInitialRead() {
        if (!cacheFailure || loading || busy || lockedStorePending) return
        loading = true
        startInitialLoad()
    }

    fun reloadIfLockedStorePending() {
        if (!lockedStorePending || loading) return
        if (isDeviceLocked()) return
        loading = true
        startInitialLoad()
    }

    fun unlockSession() {
        if (!paired || loading || cacheFailure) return
        val unlockedCache = (onUnlockCacheCipher ?: { (store as? SecureStore)?.unlockCacheCipher() ?: true }).invoke()
        if (!unlockedCache && store is SecureStore) {
            // Non-fatal: normal-profile disk cache stays unavailable until re-unlocked, RAM reads still work.
        }
        sessionUnlocked = true
        unlockError = null
        profileReads.enable()
        if (!resumePendingTrust()) {
            Gateway.evictIdleConnections()
            scope.launch {
                try {
                    ensureProfileAuth(null)
                    ensureWakeTokenSynced()
                    syncSealedProfilesToBridge()
                } catch (c: CancellationException) {
                    throw c
                } catch (_: Exception) {
                    // Refresh will surface network/auth errors cleanly if PC is unreachable.
                }
                if (sessionUnlocked && paired) {
                    profileReads.refresh(reopen = true)
                }
            }
        }
    }

    fun reportUnlockError(message: String) {
        unlockError = message
    }

    /** Bank Mode lock: wipes RAM token, RAM messages/caches, zero-fills cache DEK, and revokes session token on PC Bridge. */
    fun lockSession() {
        val wasPaired: Boolean
        val prevEndpoint: String
        val prevPin: String
        val prevToken: String
        synchronized(notificationLock) {
            // Always advance lock generation even while unpaired so in-flight first pairing cannot bypass screen-off lock.
            sessionLockGeneration++
            liveVoiceBackgroundActive = false
            org.hermesmobile.app.ui.components.ExportGrantGate.revokeAll()
            wasPaired = paired
            if (!wasPaired) {
                if (requireAppUnlock) sessionUnlocked = false
                return
            }
            prevEndpoint = endpoint
            prevPin = pin
            prevToken = token
            token = ""
            refreshToken = ""
            trustedExpiresAt = 0L
            trustedRetryAt = 0L
            if (requireAppUnlock) {
                sessionUnlocked = false
            }
        }
        runCatching { onSessionLocked?.invoke() }
        if (prevEndpoint.isNotBlank() && prevPin.isNotBlank() && prevToken.isNotBlank()) {
            scope.launch(Dispatchers.IO) {
                runCatching {
                    gatewayFactory(prevEndpoint, prevToken, prevPin)
                        .call("/device-auth/lock", JSONObject(), method = "POST")
                }
            }
        }
        // R15-08: Pre-encrypt dirty normal-profile drafts in RAM right before locking the cache cipher
        // so fast exits (<300ms debounce) or ACTION_SCREEN_OFF never drop the latest edits.
        runCatching { profileReads.flushDirtyDraftsBeforeLock() }
        (onLockCacheCipher ?: { (store as? SecureStore)?.lockCacheCipher() }).invoke()
        val sealed = currentPrivateProfiles()
        profileReads.lockSessionPreserveNormal(sealed)
        runCatching { Gateway.evictIdleConnections() }
        scope.launch(Dispatchers.IO) {
            runCatching {
                val cutoff = System.currentTimeMillis() - 3L * 60_000L
                sharedCacheDir?.listFiles()?.forEach { entry ->
                    if (entry.lastModified() < cutoff) entry.deleteRecursively()
                }
            }
        }
    }

    /** Full app close (Activity finish / Recents swipe): wipes conversations & media while preserving biometric-encrypted normal drafts (R14-01). */
    fun clearConversationsOnAppClose() {
        runCatching { profileReads.flushDraftsNow() }
        if (paired) {
            lockSession()
        }
        profileReads.lockAndClearRam()
        org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
        org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
        runCatching { profileCache?.clearTransient() }
        clearVideoCacheNow()
    }

    internal suspend fun ensureWakeTokenSynced() = wakeMutex.withLock {
        val ws = wakeStore ?: return@withLock
        val startGen = wakeConsentGeneration
        val startScope = scopeGeneration
        if (!paired || !backgroundNotificationsEnabledProvider()) return@withLock
        val ep = endpoint
        val cert = pin
        val access = token
        val binding = bindingFingerprint()
        if (ep.isBlank() || cert.isBlank() || access.isBlank()) return@withLock
        val existing = withContext(Dispatchers.IO) { runCatching { ws.load() }.getOrNull() }
        val nowMs = System.currentTimeMillis()
        val remainingMs = when {
            existing == null -> -1L
            existing.expiresAtMs == Long.MAX_VALUE -> Long.MAX_VALUE
            else -> existing.expiresAtMs - nowMs
        }
        val wakeRenewThresholdMs = 15L * 24L * 60L * 60L * 1000L
        if (existing != null &&
            existing.endpoint == ep &&
            existing.pin == cert &&
            existing.binding == binding &&
            remainingMs > wakeRenewThresholdMs
        ) {
            return@withLock
        }
        runCatching {
            val res = withContext(Dispatchers.IO) {
                gatewayFactory(ep, access, cert).call("/device-auth/wake-token", JSONObject(), method = "POST")
            }
            val wk = res.optString("wake_token").trim()
            if (wk.startsWith("wk1_")) {
                if (wakeConsentGeneration != startGen || scopeGeneration != startScope || !paired || !backgroundNotificationsEnabledProvider()) {
                    // Consent was revoked while POST was in flight — immediately revoke server-side.
                    withContext(Dispatchers.IO) {
                        runCatching {
                            gatewayFactory(ep, access, cert).call("/device-auth/wake-token", null, method = "DELETE")
                        }
                    }
                    return@withLock
                }
                val expiresInSec = res.optLong("expires_in", 30L * 86_400L).coerceIn(60L, 365L * 86_400L)
                val nextExpiresAtMs = System.currentTimeMillis() + expiresInSec * 1000L
                withContext(Dispatchers.IO) {
                    ws.save(WakeCredentials(ep, cert, wk, binding, nextExpiresAtMs))
                    if (wakeConsentGeneration != startGen || scopeGeneration != startScope || !paired || !backgroundNotificationsEnabledProvider()) {
                        runCatching { ws.clear() }
                        return@withContext
                    }
                }
                if (wakeConsentGeneration == startGen && scopeGeneration == startScope && paired && backgroundNotificationsEnabledProvider()) {
                    withContext(dispatcher) { onWakeTokenUpdated() }
                }
            }
        }
    }

    fun revokeWakeTokenOnToggleOff() {
        val offGen = ++wakeConsentGeneration
        val ep = endpoint
        val cert = pin
        val access = token
        scope.launch {
            wakeMutex.withLock {
                if (wakeConsentGeneration != offGen || backgroundNotificationsEnabledProvider()) return@withLock
                withContext(Dispatchers.IO) {
                    runCatching { wakeStore?.clear() }
                    if (ep.isNotBlank() && cert.isNotBlank() && access.isNotBlank()) {
                        runCatching {
                            gatewayFactory(ep, access, cert).call("/device-auth/wake-token", null, method = "DELETE")
                        }
                    }
                }
            }
        }
    }

    fun enableBackgroundNotificationsSync(onReady: () -> Unit) {
        scope.launch {
            ensureWakeTokenSynced()
            withContext(Dispatchers.Main) { onReady() }
        }
    }

    internal suspend fun syncSealedProfilesToBridge() = sealedSyncMutex.withLock {
        if (!paired) return@withLock
        var attempts = 0
        while (attempts < 4) {
            attempts++
            val desired = currentPrivateProfiles()
            val (ep, cert, access) = synchronized(notificationLock) { Triple(endpoint, pin, token) }
            if (ep.isBlank() || cert.isBlank() || access.isBlank()) {
                sealedProfilesDirty = true
                return@withLock
            }
            val arr = JSONArray()
            desired.sorted().forEach { arr.put(it) }
            val ok = runCatching {
                withContext(Dispatchers.IO) {
                    gatewayFactory(ep, access, cert).call(
                        "/device-auth/sealed-profiles",
                        JSONObject().put("sealed_profiles", arr),
                        method = "PUT",
                    )
                }
                true
            }.getOrDefault(false)
            if (!ok) {
                sealedProfilesDirty = true
                return@withLock
            }
            if (currentPrivateProfiles() == desired) {
                sealedProfilesDirty = false
                return@withLock
            }
        }
        sealedProfilesDirty = true
    }

    fun syncSealedProfilesNow(@Suppress("UNUSED_PARAMETER") refs: Set<String> = currentPrivateProfiles()) {
        sealedProfilesDirty = true
        scope.launch(Dispatchers.IO) {
            syncSealedProfilesToBridge()
        }
    }

    fun bindingFingerprint(): String = MessageDigest.getInstance("SHA-256")
        .digest("$endpoint\n$pin\n${saved.optString("binding_id")}".toByteArray(Charsets.UTF_8))
        .joinToString("") { "%02x".format(it) }

    fun bindingGeneration(): Pair<Long, Long> = scopeGeneration to 0L

    fun setLiveVoiceBackgroundActive(active: Boolean) {
        val wasActive = liveVoiceBackgroundActive
        liveVoiceBackgroundActive = active
        if (!active && !isVisible) {
            profileReads.suspendReads()
            if (wasActive && paired && requireAppUnlock) {
                lockSession()
            }
        }
    }

    fun setBackgroundState(visible: Boolean, keepVoiceAlive: Boolean) {
        if (!visible) {
            liveVoiceBackgroundActive = keepVoiceAlive
            isVisible = false
            pairingController.cancelPendingTrust()
            if (!keepVoiceAlive) {
                profileReads.suspendReads()
            }
            return
        }
        visible(true)
    }

    fun visible(active: Boolean) {
        val entering = active && !isVisible
        isVisible = active
        if (!active) {
            pairingController.cancelPendingTrust()
            if (!liveVoiceBackgroundActive) {
                profileReads.suspendReads()
            }
            return
        }
        if (loading || cacheFailure) return
        if (!paired) {
            if (saved.has(PENDING_DEVICE_KEY)) {
                pairingController.hydratePendingIdentity()
                if (entering) {
                    resumePendingTrust()
                }
            }
            return
        }
        if (requireAppUnlock && !sessionUnlocked) return
        profileReads.enable()
        if (entering) {
            if (resumePendingTrust()) return
            Gateway.evictIdleConnections()
            profileReads.refresh(reopen = true)
        }
    }

    internal fun trustedNetworkAvailable() {
        if (!isVisible || loading || cacheFailure || !paired || (requireAppUnlock && !sessionUnlocked)) return
        if (sealedProfilesDirty) {
            syncSealedProfilesNow()
        }
        if (backgroundNotificationsEnabledProvider() && loadWakeCredentials() == null) {
            scope.launch { ensureWakeTokenSynced() }
        }
        profileReads.enable()
        if (!profileReads.state.loading) {
            Gateway.evictIdleConnections()
            profileReads.refresh(reopen = true)
        }
    }

    fun retryPendingTrust() {
        if (loading || cacheFailure || busy) return
        pairingController.hydratePendingIdentity()
        resumePendingTrust()
    }

    fun cancelPendingPairing() = action {
        val pendingAlias = persistMutex.withLock {
            val alias = saved.optJSONObject(PENDING_DEVICE_KEY)?.let { pd ->
                runCatching { PendingDeviceKey.read(pd).trust.alias }.getOrNull()
            }
            if (saved.has(PENDING_DEVICE_KEY)) {
                val next = JsonCacheSnapshot.copy(saved).apply { remove(PENDING_DEVICE_KEY) }
                withContext(Dispatchers.IO) { store.save(sanitizedForDisk(next)) }
                saved.remove(PENDING_DEVICE_KEY)
            }
            alias
        }
        if (!pendingAlias.isNullOrBlank()) {
            withContext(Dispatchers.IO) { runCatching { installationKeys.delete(pendingAlias) } }
        }
        pairingController.resetState()
        status = "Anulowano oczekujące parowanie"
    }

    fun refresh() {
        if (loading || cacheFailure || !paired) return
        if (requireAppUnlock && !sessionUnlocked) return
        if (sealedProfilesDirty) {
            syncSealedProfilesNow()
        }
        if (backgroundNotificationsEnabledProvider() && loadWakeCredentials() == null) {
            scope.launch { ensureWakeTokenSynced() }
        }
        profileReads.enable()
        Gateway.evictIdleConnections()
        profileReads.refresh(reopen = true)
    }

    fun checkConnection() {
        if (loading || cacheFailure || !paired) return
        if (requireAppUnlock && !sessionUnlocked) return
        profileReads.enable()
        Gateway.evictIdleConnections()
        profileReads.checkConnection()
    }

    fun toggleTheme() {
        if (loading || cacheFailure) return
        scope.launch {
            lightMode = !lightMode
            try {
                persist()
            } catch (_: Exception) {
                lightMode = !lightMode
                status = "Nie zapisano ustawienia motywu; dane zachowano"
            }
        }
    }

    fun updatePushStatus(value: MobilePushStatus) {
        pushStatusState = value
    }

    fun updatePushStatus(value: String) {
        pushStatusState = MobilePushStatus.Custom(value)
    }

    fun reportError(message: String) {
        statusResolver = null
        status = message
    }

    /**
     * Credentials for the background notification stream. Waits briefly for the encrypted store,
     * rotates the trusted-device access token when due or rejected, never exposes unpaired state.
     */
    internal suspend fun prepareBackgroundAuth(rejectedToken: String? = null): Triple<String, String, String>? {
        repeat(40) {
            if (!loading) return@repeat
            delay(250)
        }
        if (!paired || loading || cacheFailure) return null
        try {
            ensureProfileAuth(rejectedToken)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Keep the current token; the stream reports the failure and retries with backoff.
        }
        val url = endpoint
        val certificatePin = pin
        val access = token
        return if (paired && !loading && !cacheFailure && url.isNotBlank() && certificatePin.isNotBlank() &&
            access.isNotBlank()) Triple(url, certificatePin, access) else null
    }

    fun beginPairing(url: String, certificatePin: String, codeOrUri: String): Boolean {
        if (busy || loading || cacheFailure || lockedStorePending || paired) return false
        pairingController.beginPairing(url, certificatePin, codeOrUri)
        return true
    }

    internal fun beginRecoveryPairing(code: String) =
        pairingController.beginRecoveryPairing(code, recoveryPairingAvailable, trustMigrationAvailable, busy)

    private fun extractAliasesFrom(json: JSONObject): List<String> {
        val out = mutableListOf<String>()
        json.optJSONObject(TRUSTED_DEVICE)?.let { td ->
            val alias = runCatching { TrustedDevice.read(td).alias }.getOrNull()
                ?: td.optString("alias").takeIf { it.isNotBlank() }
                ?: td.optString("key_alias").takeIf { it.isNotBlank() }
            if (!alias.isNullOrBlank()) out.add(alias)
        }
        json.optJSONObject(PENDING_DEVICE_KEY)?.let { pd ->
            val alias = runCatching { PendingDeviceKey.read(pd).trust.alias }.getOrNull()
                ?: pd.optJSONObject("device")?.optString("alias")?.takeIf { it.isNotBlank() }
                ?: pd.optString("key_alias").takeIf { it.isNotBlank() }
            if (!alias.isNullOrBlank()) out.add(alias)
        }
        return out
    }

    fun currentScopeGeneration(): Long = synchronized(notificationLock) { scopeGeneration }

    fun logout() {
        val prevEndpoint: String
        val prevPin: String
        val prevToken: String
        val prevAliases = mutableListOf<String>()
        val wasLoading: Boolean
        synchronized(notificationLock) {
            if (!paired && !loading && !logoutSaveFailed) return
            wasLoading = loading
            prevEndpoint = endpoint
            prevPin = pin
            prevToken = token
            prevAliases.addAll(extractAliasesFrom(saved))
            paired = false
            liveVoiceBackgroundActive = false
            scopeGeneration++
            wakeConsentGeneration++
            sessionLockGeneration++
            org.hermesmobile.app.ui.components.ExportGrantGate.revokeAll()
        }
        val logoutEpoch = scopeGeneration
        runCatching { appUpdater?.reset() }
        pairingController.resetState()
        profileReads.reset()
        profileCache?.clear()
        org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
        org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
        runCatching { Gateway.evictIdleConnections() }
        runCatching { onClearNotifications() }
        runCatching { onClearModelPrefs() }
        runCatching { onClearPrivateProfiles() }
        runCatching { wakeStore?.clear() }
        scope.launch {
            wakeMutex.withLock {
                if (scopeGeneration == logoutEpoch) {
                    withContext(Dispatchers.IO) { runCatching { wakeStore?.clear() } }
                }
            }
        }
        verifiedHardwareKey = null
        // R15-08: Pre-encrypt dirty normal-profile drafts in RAM right before locking the cache cipher
        // so fast exits (<300ms debounce) or ACTION_SCREEN_OFF never drop the latest edits.
        runCatching { profileReads.flushDirtyDraftsBeforeLock() }
        (onLockCacheCipher ?: { (store as? SecureStore)?.lockCacheCipher() }).invoke()
        if (requireAppUnlock) {
            sessionUnlocked = false
        }
        val loadingJob = initialLoad
        loadingJob?.cancel()
        trustedExpiresAt = Long.MAX_VALUE
        trustedRetryAt = 0L
        token = ""
        refreshToken = ""
        cacheFailure = false
        stableBindingEpoch = ""
        endpoint = ""
        pin = ""
        saved = JSONObject()
        status = "Wylogowywanie…"
        ClientDiagnostics.clear()
        val loggedOut = JsonCacheSnapshot.copy(saved)
        if (prevEndpoint.isNotBlank() && prevPin.isNotBlank() && prevToken.isNotBlank()) {
            scope.launch(Dispatchers.IO) {
                runCatching { gatewayFactory(prevEndpoint, prevToken, prevPin).call("/logout", JSONObject(), method = "POST") }
            }
        }
        scope.launch {
            loadingJob?.join()
            if (wasLoading && prevAliases.isEmpty()) {
                val diskJson = runCatching { withContext(Dispatchers.IO) { store.load() } }.getOrNull()
                if (diskJson != null) {
                    prevAliases.addAll(extractAliasesFrom(diskJson))
                }
            }
            var savedClean = false
            var stateKeyRotatedOk = true
            persistMutex.withLock {
                if (!paired && scopeGeneration == logoutEpoch) {
                    savedClean = runCatching {
                        withContext(Dispatchers.IO) {
                            if (store is SecureStore) {
                                store.clear()
                                stateKeyRotatedOk = store.rotateStateKey()
                            }
                            store.save(loggedOut)
                        }
                    }.isSuccess
                }
            }
            logoutSaveFailed = !savedClean
            val dirCleanupOk = withContext(Dispatchers.IO) {
                val aliasesOk = prevAliases.distinct().all { alias -> runCatching { installationKeys.delete(alias); true }.getOrDefault(false) }
                val cacheOk = (profileCache as? EncryptedProfileCacheStore)?.lastClearClean ?: true
                val sOk = sharedCacheDir?.let { !it.exists() || runCatching { it.deleteRecursively() }.getOrDefault(false) } ?: true
                val cOk = captureCacheDir?.let { !it.exists() || runCatching { it.deleteRecursively() }.getOrDefault(false) } ?: true
                val vOk = runCatching { clearVideoCacheNow(); videoCacheDir?.exists() != true }.getOrDefault(false)
                val oOk = otaDir?.let { !it.exists() || runCatching { it.deleteRecursively() }.getOrDefault(false) } ?: true
                aliasesOk && stateKeyRotatedOk && cacheOk && sOk && cOk && vOk && oOk
            }
            if (!paired && scopeGeneration == logoutEpoch) {
                status = when {
                    !savedClean -> "Błąd zapisu wylogowania — spróbuj ponownie"
                    !dirCleanupOk -> "Wylogowano lokalnie (część plików tymczasowych wymaga czyszczenia)"
                    else -> "Wylogowano lokalnie"
                }
            }
        }
    }

    private fun action(block: suspend () -> Unit) {
        if (busy || loading || cacheFailure) return
        busy = true
        scope.launch {
            try {
                block()
            } finally {
                busy = false
            }
        }
    }

    private fun trust() = TrustedDevice.read(saved.getJSONObject(TRUSTED_DEVICE))

    private fun trustedAccessDue() =
        token.isBlank() || android.os.SystemClock.elapsedRealtime() >= trustedExpiresAt

    private fun mobileDeviceIdentity(): String? {
        val raw = saved.opt("mobile_device_id") as? String ?: return null
        val valid = Regex("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}").matches(raw)
        return raw.takeIf { valid && paired && saved.opt("mobile_device_binding") == bindingFingerprint() }
    }

    private fun resumePendingTrust(): Boolean =
        pairingController.resumePendingTrust(isVisible, loading, cacheFailure, busy) { busy = it }

    private suspend fun ensureProfileAuth(rejectedToken: String? = null) {
        if (!saved.has(TRUSTED_DEVICE)) return
        if (rejectedToken != null || trustedAccessDue()) {
            ensureTrustedAccess(rejected = rejectedToken)
        }
    }

    private suspend fun ensureTrustedAccess(rejected: String? = null): Boolean = authMutex.withLock {
        if (!paired || !saved.has(TRUSTED_DEVICE)) return@withLock false
        val device = trust()
        val binding = bindingFingerprint()
        val generation = scopeGeneration
        val lockGen = sessionLockGeneration
        fun sameBinding() = paired && generation == scopeGeneration && lockGen == sessionLockGeneration &&
            (!requireAppUnlock || sessionUnlocked) && binding == bindingFingerprint() &&
            runCatching { trust() == device }.getOrDefault(false)
        if (rejected != null && rejected != token) return@withLock true
        if (rejected == null && !trustedAccessDue()) return@withLock false
        val started = android.os.SystemClock.elapsedRealtime()
        if (started < trustedRetryAt) throw HttpFailure(429)
        val grantEndpoint = endpoint
        val grantPin = pin
        val issuedSlot = java.util.concurrent.atomic.AtomicReference<String?>(null)
        try {
            val access = try {
                pairingController.deviceGrant(device, grantEndpoint, grantPin, issuedSlot = issuedSlot)
            } catch (_: DeviceAuthRequiredException) {
                if (paired && generation == scopeGeneration && requireAppUnlock) {
                    lockSession()
                }
                throw CancellationException("Wymagana ponowna biometria")
            } catch (failure: HttpFailure) {
                if (sameBinding() && failure.code == 429) {
                    trustedRetryAt = started + (failure.retryAfterSeconds ?: 60L).coerceIn(1L, 3600L) * 1000L
                }
                throw failure
            }
            persistMutex.withLock {
                val installed = synchronized(notificationLock) {
                    if (!sameBinding()) {
                        false
                    } else {
                        // Hardware Vault: never persist ephemeral access tokens to mobile.enc; hold strictly in RAM.
                        saved.remove("token")
                        saved.remove("refresh_token")
                        token = access
                        trustedExpiresAt = started + ((device.lastGrantedExpiresInSeconds - 60L).coerceIn(60L, 3540L) * 1000L)
                        trustedRetryAt = 0L
                        issuedSlot.set(null)
                        true
                    }
                }
                if (!installed) {
                    throw CancellationException("Sesja została zablokowana podczas odnawiania tokenu")
                }
            }
        } finally {
            issuedSlot.getAndSet(null)?.let { leftover ->
                if (grantEndpoint.isNotBlank() && grantPin.isNotBlank() && leftover.isNotBlank()) {
                    scope.launch(Dispatchers.IO) {
                        runCatching {
                            withTimeoutOrNull(4_000L) {
                                gatewayFactory(grantEndpoint, leftover, grantPin).call("/device-auth/lock", JSONObject(), method = "POST")
                            }
                        }
                    }
                }
            }
        }
        if (sealedProfilesDirty) {
            scope.launch(Dispatchers.IO) { syncSealedProfilesToBridge() }
        }
        true
    }

    private suspend fun savePendingTrust(binding: String, pending: PendingDeviceKey) = persistMutex.withLock {
        check(binding == bindingFingerprint() && !saved.has(TRUSTED_DEVICE))
        val prevPendingAlias = saved.optJSONObject(PENDING_DEVICE_KEY)?.let { pd ->
            runCatching { PendingDeviceKey.read(pd).trust.alias }.getOrNull()
        }
        val next = JsonCacheSnapshot.copy(saved).put(PENDING_DEVICE_KEY, pending.json())
        withContext(Dispatchers.IO) { store.save(sanitizedForDisk(next)) }
        check(binding == bindingFingerprint())
        saved.put(PENDING_DEVICE_KEY, pending.json())
        if (!prevPendingAlias.isNullOrBlank() && prevPendingAlias != pending.trust.alias) {
            withContext(Dispatchers.IO) { runCatching { installationKeys.delete(prevPendingAlias) } }
        }
    }

    private suspend fun clearPendingTrust(expectedAlias: String) = persistMutex.withLock {
        val currentAlias = saved.optJSONObject(PENDING_DEVICE_KEY)?.let { pd ->
            runCatching { PendingDeviceKey.read(pd).trust.alias }.getOrNull()
        }
        if (currentAlias == null || currentAlias != expectedAlias) return@withLock
        val next = JsonCacheSnapshot.copy(saved)
        next.remove(PENDING_DEVICE_KEY)
        withContext(Dispatchers.IO) { store.save(sanitizedForDisk(next)) }
        saved.remove(PENDING_DEVICE_KEY)
    }

    private suspend fun installPairing(
        url: String,
        certificatePin: String,
        access: String,
        refresh: String,
        approvedDevice: String?,
        pending: PendingDeviceKey?,
        forceLocked: Boolean = false,
        startLockGen: Long? = null,
    ): Boolean = authMutex.withLock {
        persistMutex.withLock {
            check(!saved.has(TRUSTED_DEVICE)) { "Zapisane parowanie korzysta z klucza instalacji" }
            if (pending != null) {
                check(pairingController.pendingIsCurrent(pending) && pending.trust.device == approvedDevice)
            }
            val prevEndpoint = endpoint
            val prevPin = pin
            val prevPendingAlias = saved.optJSONObject(PENDING_DEVICE_KEY)?.let { pd ->
                runCatching { PendingDeviceKey.read(pd).trust.alias }.getOrNull()
            }
            val candidate = PairingScopePolicy.candidate(saved, url, certificatePin, access, refresh, false)
            if (pending?.trust?.migration != true) candidate.put("binding_id", UUID.randomUUID().toString())
            if (pending != null) candidate.put(TRUSTED_DEVICE, pending.trust.json())
            candidate.remove(PENDING_DEVICE_KEY)
            candidate.remove("mobile_device_id")
            candidate.remove("mobile_device_binding")
            if (approvedDevice != null) {
                val binding = MessageDigest.getInstance("SHA-256")
                    .digest("$url\n$certificatePin\n${candidate.getString("binding_id")}".toByteArray(Charsets.UTF_8))
                    .joinToString("") { "%02x".format(it) }
                candidate.put("mobile_device_id", approvedDevice).put("mobile_device_binding", binding)
            }
            val committed = sanitizedForDisk(candidate)
            withContext(Dispatchers.IO) { store.save(committed) }
            val bindingChanged = prevEndpoint.isNotBlank() && (prevEndpoint != url || prevPin != certificatePin)
            if (bindingChanged) {
                runCatching { appUpdater?.reset() }
                profileReads.reset()
                profileCache?.clear()
                org.hermesmobile.app.ui.components.ReplyBitmapCache.clear()
                org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
                runCatching { Gateway.evictIdleConnections() }
                runCatching { onClearNotifications() }
                runCatching { onClearModelPrefs() }
                wakeMutex.withLock {
                    withContext(Dispatchers.IO) { runCatching { wakeStore?.clear() } }
                }
                // R15-08: Pre-encrypt dirty normal-profile drafts in RAM right before locking the cache cipher
        // so fast exits (<300ms debounce) or ACTION_SCREEN_OFF never drop the latest edits.
        runCatching { profileReads.flushDirtyDraftsBeforeLock() }
        (onLockCacheCipher ?: { (store as? SecureStore)?.lockCacheCipher() }).invoke()
                if (requireAppUnlock) {
                    sessionUnlocked = false
                }
                withContext(Dispatchers.IO) {
                    runCatching { sharedCacheDir?.deleteRecursively() }
                    runCatching { captureCacheDir?.deleteRecursively() }
                    clearVideoCacheNow()
                    runCatching { otaDir?.deleteRecursively() }
                }
            }
            if (!prevPendingAlias.isNullOrBlank() && prevPendingAlias != pending?.trust?.alias) {
                withContext(Dispatchers.IO) { runCatching { installationKeys.delete(prevPendingAlias) } }
            }
            val committedLocked = synchronized(notificationLock) {
                val lockMismatch = forceLocked ||
                    (startLockGen != null && sessionLockGeneration != startLockGen) ||
                    (requireAppUnlock && (!isVisible || isDeviceLocked()))
                val mustLock = requireAppUnlock && (lockMismatch || access.isBlank())
                scopeGeneration++
                saved = committed
                endpoint = url
                pin = certificatePin
                token = if (mustLock) "" else access
                refreshToken = if (mustLock) "" else refresh
                paired = token.isNotBlank() || pending != null
                if (mustLock) {
                    sessionUnlocked = false
                }
                logoutSaveFailed = false
                trustedExpiresAt = if (pending != null && token.isNotBlank()) {
                    android.os.SystemClock.elapsedRealtime() + 870_000L
                } else Long.MAX_VALUE
                trustedRetryAt = 0L
                stableBindingEpoch = if (paired) candidate.getString("binding_id") else ""
                mustLock
            }
            verifiedHardwareKey = pending?.trust?.hardwareAuth
            if (committedLocked && access.isNotBlank() && url.isNotBlank() && certificatePin.isNotBlank()) {
                scope.launch(Dispatchers.IO) {
                    runCatching {
                        withTimeoutOrNull(4_000L) {
                            gatewayFactory(url, access, certificatePin).call("/device-auth/lock", JSONObject(), method = "POST")
                        }
                    }
                }
            }
            committedLocked
        }
    }

    private fun sanitizedForDisk(source: JSONObject): JSONObject {
        val copy = JsonCacheSnapshot.copy(source)
        if (requireAppUnlock || copy.has(TRUSTED_DEVICE)) {
            copy.remove("token")
            copy.remove("refresh_token")
        }
        return copy
    }

    private fun settingsSnapshot(): JSONObject {
        check(!loading) { "Trwa wczytywanie danych" }
        check(!cacheFailure) { "Cache zablokowany — nie nadpisano danych" }
        saved.put("light_mode", lightMode)
            .put("endpoint", endpoint)
            .put("pin", pin)
        if (!requireAppUnlock && !saved.has(TRUSTED_DEVICE)) {
            saved.put("refresh_token", refreshToken).put("token", token)
        } else {
            saved.remove("refresh_token")
            saved.remove("token")
        }
        val settings = JSONObject()
        saved.keys().forEach { key ->
            if (key != ProfileOutboxJson.STORE_KEY) settings.put(key, saved.get(key))
        }
        return sanitizedForDisk(settings)
    }

    private suspend fun persist() = persistMutex.withLock {
        val committed = settingsSnapshot()
        // A published outbox array is immutable and replaced as a unit by saveAwait.
        saved.optJSONArray(ProfileOutboxJson.STORE_KEY)?.let { committed.put(ProfileOutboxJson.STORE_KEY, it) }
        withContext(Dispatchers.IO) { store.save(committed) }
    }
}
