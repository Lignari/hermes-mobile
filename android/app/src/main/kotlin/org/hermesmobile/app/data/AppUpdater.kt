package org.hermesmobile.app.data

import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.FileProvider
import java.io.File
import java.io.FileInputStream
import java.security.MessageDigest
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.hermesmobile.app.ui.localizedText
import org.json.JSONObject

internal data class InstalledAppInfo(
    val packageName: String,
    val versionCode: Long,
    val versionName: String,
    val signerSha256: String,
)

internal data class AppUpdateRelease(
    val packageId: String,
    val versionCode: Long,
    val versionName: String,
    val apkFilename: String,
    val apkSha256: String,
    val apkSize: Long,
    val signerSha256: String,
    val releaseNotes: String,
    val publishedAt: String,
)

internal enum class AppUpdatePhase {
    IDLE,
    CHECKING,
    UNCONFIGURED,
    UP_TO_DATE,
    AVAILABLE,
    DOWNLOADING,
    READY_TO_INSTALL,
    PERMISSION_REQUIRED,
    ERROR,
}

internal enum class AppUpdateRetry { CHECK, DOWNLOAD, INSTALL }

internal data class AppUpdateState(
    val installedVersionName: String,
    val installedVersionCode: Long,
    val phase: AppUpdatePhase = AppUpdatePhase.IDLE,
    val release: AppUpdateRelease? = null,
    val downloadedBytes: Long = 0L,
    val totalBytes: Long = 0L,
    val readyApkPath: String? = null,
    val message: String? = null,
    val error: String? = null,
    val lastCheckedAtMs: Long? = null,
    val bannerVisibleOnError: Boolean = false,
    val retryOperation: AppUpdateRetry = AppUpdateRetry.CHECK,
    val remoteCheckFailed: Boolean = false,
) {
    val progressFraction: Float
        get() = if (totalBytes > 0L) (downloadedBytes.toFloat() / totalBytes.toFloat()).coerceIn(0f, 1f) else 0f
}

internal object AppUpdateContract {
    const val MAX_APK_BYTES = 64L * 1024L * 1024L
    private val SAFE_APK_NAME = Regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\\.apk$")
    private val HEX64 = Regex("^[0-9a-f]{64}$")

    fun unavailableReason(json: JSONObject): String? =
        if (json.optBoolean("available", false)) null
        else json.optString("reason").trim().takeIf { it.isNotEmpty() }

    fun parseLatest(json: JSONObject, installed: InstalledAppInfo): AppUpdateRelease? {
        if (!json.optBoolean("available", false)) {
            val err = json.optString("error").trim()
            if (err == "REMOTE_CHECK_FAILED") {
                throw IllegalStateException(
                    localizedText(
                        pl = "Nie udało się sprawdzić aktualizacji ze źródła zdalnego — spróbuj ponownie.",
                        en = "Could not check remote update source — try again.",
                        de = "Remote-Update-Quelle konnte nicht geprüft werden — erneut versuchen.",
                        es = "No se pudo comprobar la fuente remota de actualizaciones — inténtalo de nuevo.",
                        fr = "Impossible de vérifier la source de mise à jour distante — réessayez.",
                    ),
                )
            }
            if (err.isNotEmpty()) {
                throw IllegalStateException(
                    localizedText(
                        pl = "Brama zgłosiła nieprawidłowy manifest aktualizacji ($err)",
                        en = "Bridge reported an invalid update manifest ($err)",
                        de = "Bridge meldete ein ungültiges Update-Manifest ($err)",
                        es = "El puente informó un manifiesto de actualización no válido ($err)",
                        fr = "Le pont a signalé un manifeste de mise à jour invalide ($err)",
                    ),
                )
            }
            return null
        }
        val schemaVersion = json.optInt("schema_version", -1)
        require(schemaVersion == 1) {
            localizedText(
                pl = "Nieobsługiwana wersja manifestu OTA ($schemaVersion)",
                en = "Unsupported OTA manifest version ($schemaVersion)",
                de = "Nicht unterstützte OTA-Manifestversion ($schemaVersion)",
                es = "Versión de manifiesto OTA no compatible ($schemaVersion)",
                fr = "Version de manifeste OTA non prise en charge ($schemaVersion)",
            )
        }
        val packageId = json.optString("package_id")
        require(packageId == installed.packageName) {
            localizedText(
                pl = "Niezgodny pakiet aktualizacji ($packageId != ${installed.packageName})",
                en = "Update package mismatch ($packageId != ${installed.packageName})",
                de = "Update-Paket stimmt nicht überein ($packageId != ${installed.packageName})",
                es = "Paquete de actualización no coincidente ($packageId != ${installed.packageName})",
                fr = "Paquet de mise à jour incompatible ($packageId != ${installed.packageName})",
            )
        }
        val versionCode = json.optLong("version_code", -1L)
        require(versionCode > 0L) {
            localizedText(
                pl = "Nieprawidłowy version_code aktualizacji",
                en = "Invalid update version_code",
                de = "Ungültiger Update-version_code",
                es = "version_code de actualización no válido",
                fr = "version_code de mise à jour invalide",
            )
        }
        val versionName = json.optString("version_name").trim()
        require(versionName.isNotEmpty() && versionName.length <= 64) {
            localizedText(
                pl = "Nieprawidłowy version_name aktualizacji",
                en = "Invalid update version_name",
                de = "Ungültiger Update-version_name",
                es = "version_name de actualización no válido",
                fr = "version_name de mise à jour invalide",
            )
        }
        val apkFilename = json.optString("apk_filename")
        require(SAFE_APK_NAME.matches(apkFilename)) {
            localizedText(
                pl = "Nieprawidłowa nazwa pliku APK",
                en = "Invalid APK filename",
                de = "Ungültiger APK-Dateiname",
                es = "Nombre de archivo APK no válido",
                fr = "Nom de fichier APK invalide",
            )
        }
        val apkSha256 = json.optString("apk_sha256").lowercase()
        require(HEX64.matches(apkSha256)) {
            localizedText(
                pl = "Nieprawidłowy SHA-256 paczki APK",
                en = "Invalid APK SHA-256 digest",
                de = "Ungültiger APK-SHA-256-Hash",
                es = "SHA-256 del paquete APK no válido",
                fr = "Empreinte SHA-256 de l'APK invalide",
            )
        }
        val apkSize = json.optLong("apk_size", -1L)
        require(apkSize in 1L..MAX_APK_BYTES) {
            localizedText(
                pl = "Nieprawidłowy rozmiar paczki APK",
                en = "Invalid APK package size",
                de = "Ungültige APK-Paketgröße",
                es = "Tamaño del paquete APK no válido",
                fr = "Taille du paquet APK invalide",
            )
        }
        val signerSha256 = json.optString("signer_sha256").lowercase()
        require(HEX64.matches(signerSha256) && signerSha256.equals(installed.signerSha256, ignoreCase = true)) {
            localizedText(
                pl = "Niezgodny certyfikat podpisu w manifeście OTA — aktualizacja odrzucona",
                en = "Signing certificate mismatch in OTA manifest — update rejected",
                de = "Signaturzertifikat im OTA-Manifest stimmt nicht überein — Update abgelehnt",
                es = "Certificado de firma no coincidente en el manifiesto OTA — actualización rechazada",
                fr = "Certificat de signature incompatible dans le manifeste OTA — mise à jour rejetée",
            )
        }
        val notes = json.optString("release_notes", "").take(2000)
        val publishedAt = json.optString("published_at", "").take(64)
        return AppUpdateRelease(
            packageId = packageId,
            versionCode = versionCode,
            versionName = versionName,
            apkFilename = apkFilename,
            apkSha256 = apkSha256,
            apkSize = apkSize,
            signerSha256 = signerSha256,
            releaseNotes = notes,
            publishedAt = publishedAt,
        )
    }

    fun sha256File(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(32 * 1024)
        FileInputStream(file).use { input ->
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                if (n > 0) digest.update(buf, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }
}

internal interface AppUpdateInspector {
    fun installedInfo(): InstalledAppInfo
    fun verifyDownloadedApk(apkFile: File, expected: AppUpdateRelease, installed: InstalledAppInfo): Boolean
    fun canRequestPackageInstalls(): Boolean
}

internal class AndroidAppUpdateInspector(private val context: Context) : AppUpdateInspector {
    private fun extractSingleSignerSha256(info: PackageInfo?): String? {
        val signingInfo = info?.signingInfo ?: return null
        if (signingInfo.hasMultipleSigners()) return null
        val signers = signingInfo.apkContentsSigners
        if (signers == null || signers.size != 1) return null
        val digest = MessageDigest.getInstance("SHA-256").digest(signers[0].toByteArray())
        return digest.joinToString("") { "%02x".format(it) }
    }

    @Suppress("DEPRECATION")
    private fun getInstalledPackageInfo(): PackageInfo {
        val pm = context.packageManager
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            pm.getPackageInfo(
                context.packageName,
                PackageManager.PackageInfoFlags.of(PackageManager.GET_SIGNING_CERTIFICATES.toLong()),
            )
        } else {
            pm.getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
        }
    }

    @Suppress("DEPRECATION")
    private fun getArchivePackageInfo(apkFile: File): PackageInfo? {
        val pm = context.packageManager
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            pm.getPackageArchiveInfo(
                apkFile.absolutePath,
                PackageManager.PackageInfoFlags.of(PackageManager.GET_SIGNING_CERTIFICATES.toLong()),
            )
        } else {
            pm.getPackageArchiveInfo(apkFile.absolutePath, PackageManager.GET_SIGNING_CERTIFICATES)
        }
    }

    override fun installedInfo(): InstalledAppInfo {
        val info = runCatching { getInstalledPackageInfo() }.getOrNull()
        val versionCode = info?.longVersionCode ?: 0L
        val versionName = info?.versionName ?: "unknown"
        val signer = extractSingleSignerSha256(info) ?: ""
        return InstalledAppInfo(
            packageName = context.packageName,
            versionCode = versionCode,
            versionName = versionName,
            signerSha256 = signer,
        )
    }

    override fun verifyDownloadedApk(apkFile: File, expected: AppUpdateRelease, installed: InstalledAppInfo): Boolean {
        if (!apkFile.isFile || apkFile.length() != expected.apkSize) return false
        val actualSha = runCatching { AppUpdateContract.sha256File(apkFile) }.getOrNull() ?: return false
        if (!actualSha.equals(expected.apkSha256, ignoreCase = true)) return false
        if (installed.signerSha256.isBlank()) return false
        val archive = runCatching { getArchivePackageInfo(apkFile) }.getOrNull() ?: return false
        if (archive.packageName != installed.packageName) return false
        if (archive.longVersionCode != expected.versionCode) return false
        if (archive.longVersionCode <= installed.versionCode) return false
        if (archive.versionName != expected.versionName) return false
        val archiveSigner = extractSingleSignerSha256(archive) ?: return false
        return archiveSigner.equals(expected.signerSha256, ignoreCase = true) &&
            archiveSigner.equals(installed.signerSha256, ignoreCase = true)
    }

    override fun canRequestPackageInstalls(): Boolean =
        runCatching { context.packageManager.canRequestPackageInstalls() }.getOrDefault(false)
}

internal class AppUpdateController(
    private val scope: CoroutineScope,
    private val otaDir: File,
    private val inspector: AppUpdateInspector,
    private val fetchLatest: suspend () -> JSONObject,
    private val downloadApk: suspend (AppUpdateRelease, File, (Long, Long) -> Unit) -> Unit,
    private val clock: () -> Long = { System.currentTimeMillis() },
    private val minAutoCheckIntervalMs: Long = 5 * 60 * 1000L,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    private val initialInstalled = runCatching { inspector.installedInfo() }.getOrElse {
        InstalledAppInfo("", 0L, "unknown", "")
    }

    var state by mutableStateOf(
        AppUpdateState(
            installedVersionName = initialInstalled.versionName,
            installedVersionCode = initialInstalled.versionCode,
        )
    )
        private set

    private var activeJob: Job? = null
    private val activeJobId = java.util.concurrent.atomic.AtomicLong(0L)
    private val otaFsLock = Any()
    private val activePartFiles = mutableSetOf<String>()

    private fun readyMessage(versionName: String, canInstall: Boolean): String = if (canInstall) {
        localizedText(
            pl = "Aktualizacja $versionName gotowa (SHA-256 i podpis OK)",
            en = "Update $versionName ready (SHA-256 & signature OK)",
            de = "Update $versionName bereit (SHA-256 & Signatur OK)",
            es = "Actualización $versionName lista (SHA-256 y firma OK)",
            fr = "Mise à jour $versionName prête (SHA-256 et signature OK)",
        )
    } else {
        localizedText(
            pl = "Aktualizacja $versionName gotowa — włącz jednorazowo instalację z tego źródła",
            en = "Update $versionName ready — allow installing from this source once",
            de = "Update $versionName bereit — Installation aus dieser Quelle einmalig erlauben",
            es = "Actualización $versionName lista — permite instalar desde esta fuente una vez",
            fr = "Mise à jour $versionName prête — autorisez l'installation depuis cette source une fois",
        )
    }

    private fun integrityLostMessage(): String = localizedText(
        pl = "Pobrany plik APK utracił spójność — pobierz ponownie.",
        en = "Downloaded APK lost integrity — download again.",
        de = "Heruntergeladene APK ist nicht mehr integer — erneut herunterladen.",
        es = "El APK descargado perdió integridad — descárgalo de nuevo.",
        fr = "L'APK téléchargé a perdu son intégrité — retéléchargez-le.",
    )

    private fun verifyFailedMessage(): String = localizedText(
        pl = "Weryfikacja podpisu lub SHA-256 APK nie powiodła się — odrzucono.",
        en = "APK signature or SHA-256 verification failed — rejected.",
        de = "APK-Signatur- oder SHA-256-Prüfung fehlgeschlagen — abgelehnt.",
        es = "Falló la verificación de firma o SHA-256 del APK — rechazado.",
        fr = "Échec de la vérification de signature ou SHA-256 de l'APK — rejeté.",
    )

    fun dismissBanner(): Long? {
        if (state.phase == AppUpdatePhase.ERROR) {
            dismissBannerError()
            return null
        }
        return state.release?.versionCode?.takeIf { it > 0L }
    }

    fun dismissBannerError() {
        if (state.bannerVisibleOnError) {
            state = state.copy(bannerVisibleOnError = false)
        }
    }

    fun cancel() {
        activeJobId.incrementAndGet()
        activeJob?.cancel()
        activeJob = null
        if (state.phase == AppUpdatePhase.CHECKING || state.phase == AppUpdatePhase.DOWNLOADING) {
            state = state.copy(
                phase = if (state.release != null) AppUpdatePhase.AVAILABLE else AppUpdatePhase.IDLE,
                downloadedBytes = 0L,
                totalBytes = 0L,
                message = null,
                bannerVisibleOnError = false,
            )
        }
    }

    fun reset() {
        activeJobId.incrementAndGet()
        activeJob?.cancel()
        activeJob = null
        state = state.copy(
            phase = AppUpdatePhase.IDLE,
            release = null,
            downloadedBytes = 0L,
            totalBytes = 0L,
            readyApkPath = null,
            message = null,
            error = null,
            lastCheckedAtMs = null,
            remoteCheckFailed = false,
            bannerVisibleOnError = false,
        )
    }

    fun retryFailedOperation(
        onInstall: () -> Unit,
        onCheck: () -> Unit = { checkForUpdate(autoDownload = false, force = true) },
    ) {
        if (state.phase != AppUpdatePhase.ERROR) return
        when (state.retryOperation) {
            AppUpdateRetry.CHECK -> onCheck()
            AppUpdateRetry.DOWNLOAD -> downloadAvailable()
            AppUpdateRetry.INSTALL -> onInstall()
        }
    }

    fun checkForUpdate(autoDownload: Boolean = true, force: Boolean = false) {
        val now = clock()
        if (!force) {
            if (state.phase == AppUpdatePhase.CHECKING || state.phase == AppUpdatePhase.DOWNLOADING) return
            val last = state.lastCheckedAtMs
            if (last != null && now - last < minAutoCheckIntervalMs &&
                state.phase !in setOf(AppUpdatePhase.IDLE, AppUpdatePhase.ERROR)
            ) {
                return
            }
        }
        val jobId = activeJobId.incrementAndGet()
        activeJob?.cancel()
        activeJob = scope.launch {
            val installed = withContext(ioDispatcher) { inspector.installedInfo() }
            if (activeJobId.get() != jobId) return@launch
            state = state.copy(
                installedVersionName = installed.versionName,
                installedVersionCode = installed.versionCode,
                phase = AppUpdatePhase.CHECKING,
                remoteCheckFailed = false,
                error = null,
                bannerVisibleOnError = false,
                message = localizedText(
                    pl = "Sprawdzanie aktualizacji na PC…",
                    en = "Checking for updates on PC…",
                    de = "Suche nach Updates auf dem PC…",
                    es = "Buscando actualizaciones en el PC…",
                    fr = "Recherche de mises à jour sur le PC…",
                ),
            )
            try {
                if (installed.signerSha256.isBlank()) {
                    throw IllegalStateException(
                        localizedText(
                            pl = "Nie udało się odczytać certyfikatu podpisu aplikacji",
                            en = "Could not read app signing certificate",
                            de = "App-Signaturzertifikat konnte nicht gelesen werden",
                            es = "No se pudo leer el certificado de firma de la aplicación",
                            fr = "Impossible de lire le certificat de signature de l'application",
                        ),
                    )
                }
                val json = fetchLatest()
                if (activeJobId.get() != jobId) return@launch
                val release = AppUpdateContract.parseLatest(json, installed)
                val checkedAt = clock()
                if (release == null) {
                    val reason = AppUpdateContract.unavailableReason(json)
                    withContext(ioDispatcher) {
                        cleanOtaDirLocked(keepFilename = null, expectedJobId = jobId)
                    }
                    if (activeJobId.get() != jobId) return@launch
                    val unconfiguredMessage = if (reason == "NO_PACKAGE_PUBLISHED") {
                        localizedText(
                            pl = "Brak opublikowanej paczki aktualizacji w skonfigurowanym źródle na PC (${installed.versionName})",
                            en = "No update package published in the configured PC source (${installed.versionName})",
                            de = "Kein Update-Paket in der konfigurierten PC-Quelle veröffentlicht (${installed.versionName})",
                            es = "No hay ningún paquete de actualización publicado en la fuente configurada del PC (${installed.versionName})",
                            fr = "Aucun paquet de mise à jour publié dans la source configurée sur le PC (${installed.versionName})",
                        )
                    } else {
                        localizedText(
                            pl = "Brak skonfigurowanego źródła aktualizacji na PC (${installed.versionName})",
                            en = "No update source configured on the PC (${installed.versionName})",
                            de = "Keine Update-Quelle auf dem PC konfiguriert (${installed.versionName})",
                            es = "No hay ninguna fuente de actualizaciones configurada en el PC (${installed.versionName})",
                            fr = "Aucune source de mise à jour configurée sur le PC (${installed.versionName})",
                        )
                    }
                    state = state.copy(
                        phase = AppUpdatePhase.UNCONFIGURED,
                        release = null,
                        downloadedBytes = 0L,
                        totalBytes = 0L,
                        readyApkPath = null,
                        message = unconfiguredMessage,
                        error = null,
                        lastCheckedAtMs = checkedAt,
                        bannerVisibleOnError = false,
                    )
                    return@launch
                }
                val remoteFailed = json.optBoolean("remote_check_failed", false)
                if (release.versionCode <= installed.versionCode) {
                    withContext(ioDispatcher) {
                        cleanOtaDirLocked(keepFilename = null, expectedJobId = jobId)
                    }
                    if (activeJobId.get() != jobId) return@launch
                    state = state.copy(
                        phase = if (remoteFailed) AppUpdatePhase.ERROR else AppUpdatePhase.UP_TO_DATE,
                        remoteCheckFailed = remoteFailed,
                        retryOperation = AppUpdateRetry.CHECK,
                        release = null,
                        downloadedBytes = 0L,
                        totalBytes = 0L,
                        readyApkPath = null,
                        message = if (remoteFailed) null else localizedText(
                            pl = "Masz najnowszą wersję (${installed.versionName})",
                            en = "You have the latest version (${installed.versionName})",
                            de = "Du hast die neueste Version (${installed.versionName})",
                            es = "Tienes la última versión (${installed.versionName})",
                            fr = "Vous avez la dernière version (${installed.versionName})",
                        ),
                        error = null,
                        lastCheckedAtMs = checkedAt,
                        bannerVisibleOnError = false,
                    )
                    return@launch
                }

                val cachedApk = File(otaDir, release.apkFilename)
                val cachedValid = withContext(ioDispatcher) {
                    inspector.verifyDownloadedApk(cachedApk, release, installed)
                }
                if (activeJobId.get() != jobId) return@launch
                if (cachedValid) {
                    val canInstall = inspector.canRequestPackageInstalls()
                    state = state.copy(
                        phase = if (canInstall) AppUpdatePhase.READY_TO_INSTALL else AppUpdatePhase.PERMISSION_REQUIRED,
                        release = release,
                        downloadedBytes = release.apkSize,
                        totalBytes = release.apkSize,
                        readyApkPath = cachedApk.absolutePath,
                        remoteCheckFailed = remoteFailed,
                        message = readyMessage(release.versionName, canInstall),
                        error = null,
                        lastCheckedAtMs = checkedAt,
                        bannerVisibleOnError = false,
                    )
                    return@launch
                }

                state = state.copy(
                    phase = AppUpdatePhase.AVAILABLE,
                    remoteCheckFailed = remoteFailed,
                    release = release,
                    downloadedBytes = 0L,
                    totalBytes = release.apkSize,
                    readyApkPath = null,
                    message = localizedText(
                        pl = "Dostępna aktualizacja ${release.versionName} (build ${release.versionCode})",
                        en = "Update ${release.versionName} available (build ${release.versionCode})",
                        de = "Update ${release.versionName} verfügbar (Build ${release.versionCode})",
                        es = "Actualización ${release.versionName} disponible (build ${release.versionCode})",
                        fr = "Mise à jour ${release.versionName} disponible (build ${release.versionCode})",
                    ),
                    error = null,
                    lastCheckedAtMs = checkedAt,
                    bannerVisibleOnError = false,
                )
                if (autoDownload) {
                    performDownload(release, installed, jobId)
                }
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                if (activeJobId.get() != jobId) return@launch
                state = state.copy(
                    phase = AppUpdatePhase.ERROR,
                    retryOperation = if (state.phase == AppUpdatePhase.DOWNLOADING) AppUpdateRetry.DOWNLOAD else AppUpdateRetry.CHECK,
                    error = NetworkErrorFormatter.format(
                        failure,
                        localizedText(
                            pl = "Nie udało się sprawdzić aktualizacji",
                            en = "Could not check for updates",
                            de = "Update-Prüfung fehlgeschlagen",
                            es = "No se pudieron comprobar las actualizaciones",
                            fr = "Impossible de vérifier les mises à jour",
                        ),
                    ),
                    message = null,
                    lastCheckedAtMs = clock(),
                    bannerVisibleOnError = false,
                )
            }
        }
    }

    fun downloadAvailable() {
        val release = state.release ?: return
        if (state.phase == AppUpdatePhase.DOWNLOADING) return
        val jobId = activeJobId.incrementAndGet()
        activeJob?.cancel()
        activeJob = scope.launch {
            val installed = withContext(ioDispatcher) { inspector.installedInfo() }
            if (activeJobId.get() != jobId) return@launch
            // R15-35: Reuse verified local APK if already downloaded (e.g. retry after installer startActivity error).
            val existingApk = File(otaDir, release.apkFilename)
            val existingValid = withContext(ioDispatcher) {
                existingApk.isFile && inspector.verifyDownloadedApk(existingApk, release, installed)
            }
            if (activeJobId.get() != jobId) return@launch
            if (existingValid) {
                val canInstall = inspector.canRequestPackageInstalls()
                state = state.copy(
                    phase = if (canInstall) AppUpdatePhase.READY_TO_INSTALL else AppUpdatePhase.PERMISSION_REQUIRED,
                    downloadedBytes = release.apkSize,
                    totalBytes = release.apkSize,
                    readyApkPath = existingApk.absolutePath,
                    message = readyMessage(release.versionName, canInstall),
                    error = null,
                    bannerVisibleOnError = false,
                )
                return@launch
            }
            try {
                performDownload(release, installed, jobId)
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                if (activeJobId.get() != jobId) return@launch
                state = state.copy(
                    phase = AppUpdatePhase.ERROR,
                    retryOperation = AppUpdateRetry.DOWNLOAD,
                    error = NetworkErrorFormatter.format(
                        failure,
                        localizedText(
                            pl = "Pobieranie aktualizacji nie powiodło się",
                            en = "Update download failed",
                            de = "Update-Download fehlgeschlagen",
                            es = "Error al descargar la actualización",
                            fr = "Échec du téléchargement de la mise à jour",
                        ),
                    ),
                    message = null,
                    bannerVisibleOnError = true,
                )
            }
        }
    }

    private suspend fun performDownload(release: AppUpdateRelease, installed: InstalledAppInfo, jobId: Long) {
        if (activeJobId.get() != jobId) return
        state = state.copy(
            phase = AppUpdatePhase.DOWNLOADING,
            release = release,
            downloadedBytes = 0L,
            totalBytes = release.apkSize,
            readyApkPath = null,
            message = localizedText(
                pl = "Pobieranie aktualizacji ${release.versionName}…",
                en = "Downloading update ${release.versionName}…",
                de = "Lade Update ${release.versionName} herunter…",
                es = "Descargando actualización ${release.versionName}…",
                fr = "Téléchargement de la mise à jour ${release.versionName}…",
            ),
            error = null,
            bannerVisibleOnError = false,
        )
        val partFile = File(otaDir, "${release.apkFilename}.${jobId}-${UUID.randomUUID().toString().take(8)}.part")
        val finalFile = File(otaDir, release.apkFilename)
        var lastEmitMs = 0L
        var lastEmitBytes = 0L
        withContext(ioDispatcher) {
            synchronized(otaFsLock) {
                otaDir.mkdirs()
                activePartFiles.add(partFile.name)
                partFile.delete()
            }
        }
        try {
            downloadApk(release, partFile) { downloaded, total ->
                val now = clock()
                if (downloaded >= total || now - lastEmitMs >= 150L || downloaded - lastEmitBytes >= 65_536L) {
                    lastEmitMs = now
                    lastEmitBytes = downloaded
                    scope.launch {
                        if (activeJobId.get() == jobId && state.phase == AppUpdatePhase.DOWNLOADING) {
                            state = state.copy(downloadedBytes = downloaded, totalBytes = total)
                        }
                    }
                }
            }
            if (activeJobId.get() != jobId) {
                withContext(kotlinx.coroutines.NonCancellable + ioDispatcher) { partFile.delete() }
                return
            }
            // R15-36: Verify, publish, and clean inside otaFsLock under atomic activeJobId check so older jobs
            // can never overwrite finalFile or delete a newer job's active .part file.
            val verified = withContext(ioDispatcher) {
                val ok = inspector.verifyDownloadedApk(partFile, release, installed)
                if (!ok) {
                    partFile.delete()
                    return@withContext false
                }
                synchronized(otaFsLock) {
                    if (activeJobId.get() != jobId) {
                        partFile.delete()
                        return@synchronized false
                    }
                    if (finalFile.exists()) finalFile.delete()
                    val moved = partFile.renameTo(finalFile)
                    if (!moved) {
                        partFile.copyTo(finalFile, overwrite = true)
                        partFile.delete()
                    }
                    cleanOtaDirUnsafe(keepFilename = release.apkFilename)
                    inspector.verifyDownloadedApk(finalFile, release, installed)
                }
            }
            if (activeJobId.get() != jobId) return
            if (!verified) {
                withContext(ioDispatcher) {
                    synchronized(otaFsLock) {
                        if (activeJobId.get() == jobId) {
                            finalFile.delete()
                        }
                        partFile.delete()
                    }
                }
                if (activeJobId.get() != jobId) return
                state = state.copy(
                    phase = AppUpdatePhase.ERROR,
                    retryOperation = AppUpdateRetry.DOWNLOAD,
                    readyApkPath = null,
                    message = null,
                    error = verifyFailedMessage(),
                    bannerVisibleOnError = true,
                )
                return
            }
            val canInstall = inspector.canRequestPackageInstalls()
            state = state.copy(
                phase = if (canInstall) AppUpdatePhase.READY_TO_INSTALL else AppUpdatePhase.PERMISSION_REQUIRED,
                downloadedBytes = release.apkSize,
                totalBytes = release.apkSize,
                readyApkPath = finalFile.absolutePath,
                message = readyMessage(release.versionName, canInstall),
                error = null,
                bannerVisibleOnError = false,
            )
        } catch (failure: Throwable) {
            withContext(kotlinx.coroutines.NonCancellable + ioDispatcher) { partFile.delete() }
            throw failure
        } finally {
            synchronized(otaFsLock) {
                activePartFiles.remove(partFile.name)
            }
        }
    }

    private suspend fun discardInvalidApk(jobId: Long, release: AppUpdateRelease, file: File): Boolean {
        withContext(ioDispatcher) {
            synchronized(otaFsLock) {
                if (activeJobId.get() == jobId) runCatching { file.delete() }
            }
        }
        return activeJobId.get() == jobId && state.release == release && state.readyApkPath == file.path
    }

    fun refreshInstallPermissionAsync(onReady: ((Boolean) -> Unit)? = null) {
        val release = state.release
        val path = state.readyApkPath
        if (release == null || path == null || state.phase == AppUpdatePhase.CHECKING ||
            (state.phase == AppUpdatePhase.ERROR && state.retryOperation == AppUpdateRetry.CHECK)
        ) {
            onReady?.invoke(false)
            return
        }
        val expectedJobId = activeJobId.get()
        scope.launch {
            val apkFile = File(path)
            val valid = withContext(ioDispatcher) {
                val installed = runCatching { inspector.installedInfo() }.getOrNull() ?: return@withContext false
                inspector.verifyDownloadedApk(apkFile, release, installed)
            }
            if (activeJobId.get() != expectedJobId || state.release != release || state.readyApkPath != path) {
                onReady?.invoke(false)
                return@launch
            }
            if (!valid) {
                if (!discardInvalidApk(expectedJobId, release, apkFile)) {
                    onReady?.invoke(false)
                    return@launch
                }
                state = state.copy(
                    phase = AppUpdatePhase.ERROR,
                    retryOperation = AppUpdateRetry.DOWNLOAD,
                    readyApkPath = null,
                    message = null,
                    error = integrityLostMessage(),
                    bannerVisibleOnError = true,
                )
                onReady?.invoke(false)
                return@launch
            }
            val canInstall = inspector.canRequestPackageInstalls()
            state = state.copy(
                phase = if (canInstall) AppUpdatePhase.READY_TO_INSTALL else AppUpdatePhase.PERMISSION_REQUIRED,
                message = readyMessage(release.versionName, canInstall),
                error = null,
                bannerVisibleOnError = false,
            )
            onReady?.invoke(canInstall)
        }
    }

    fun prepareInstallIntentAsync(context: Context, onIntentReady: (Intent) -> Unit) {
        val release = state.release ?: return
        val path = state.readyApkPath ?: return
        val expectedJobId = activeJobId.get()
        scope.launch {
            val apkFile = File(path)
            val valid = withContext(ioDispatcher) {
                val installed = runCatching { inspector.installedInfo() }.getOrNull() ?: return@withContext false
                inspector.verifyDownloadedApk(apkFile, release, installed)
            }
            if (activeJobId.get() != expectedJobId || state.release != release || state.readyApkPath != path) return@launch
            if (!valid) {
                if (!discardInvalidApk(expectedJobId, release, apkFile)) return@launch
                state = state.copy(
                    phase = AppUpdatePhase.ERROR,
                    retryOperation = AppUpdateRetry.DOWNLOAD,
                    readyApkPath = null,
                    message = null,
                    error = verifyFailedMessage(),
                    bannerVisibleOnError = true,
                )
                return@launch
            }
            if (!inspector.canRequestPackageInstalls()) {
                state = state.copy(phase = AppUpdatePhase.PERMISSION_REQUIRED)
                onIntentReady(
                    Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:${context.packageName}"),
                    ),
                )
                return@launch
            }
            val contentUri = FileProvider.getUriForFile(context, "${context.packageName}.files", apkFile)
            onIntentReady(
                Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(contentUri, "application/vnd.android.package-archive")
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                },
            )
        }
    }

    fun refreshInstallPermission(): Boolean {
        if (state.phase == AppUpdatePhase.CHECKING ||
            (state.phase == AppUpdatePhase.ERROR && state.retryOperation == AppUpdateRetry.CHECK)
        ) return false
        val release = state.release ?: return false
        val path = state.readyApkPath ?: return false
        val apkFile = File(path)
        val installed = runCatching { inspector.installedInfo() }.getOrNull() ?: return false
        if (!inspector.verifyDownloadedApk(apkFile, release, installed)) {
            runCatching { apkFile.delete() }
            state = state.copy(
                phase = AppUpdatePhase.ERROR,
                retryOperation = AppUpdateRetry.DOWNLOAD,
                readyApkPath = null,
                message = null,
                error = integrityLostMessage(),
                bannerVisibleOnError = true,
            )
            return false
        }
        val canInstall = inspector.canRequestPackageInstalls()
        state = state.copy(
            phase = if (canInstall) AppUpdatePhase.READY_TO_INSTALL else AppUpdatePhase.PERMISSION_REQUIRED,
            message = readyMessage(release.versionName, canInstall),
            error = null,
            bannerVisibleOnError = false,
        )
        return canInstall
    }

    fun buildInstallIntent(context: Context): Intent? {
        val release = state.release ?: return null
        val path = state.readyApkPath ?: return null
        val apkFile = File(path)
        val installed = runCatching { inspector.installedInfo() }.getOrNull() ?: return null
        if (!inspector.verifyDownloadedApk(apkFile, release, installed)) {
            runCatching { apkFile.delete() }
            state = state.copy(
                phase = AppUpdatePhase.ERROR,
                retryOperation = AppUpdateRetry.DOWNLOAD,
                readyApkPath = null,
                message = null,
                error = verifyFailedMessage(),
                bannerVisibleOnError = true,
            )
            return null
        }
        if (!inspector.canRequestPackageInstalls()) {
            state = state.copy(phase = AppUpdatePhase.PERMISSION_REQUIRED)
            return Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}"),
            )
        }
        val contentUri = FileProvider.getUriForFile(context, "${context.packageName}.files", apkFile)
        return Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(contentUri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
    }

    fun reportInstallError(message: String) {
        state = state.copy(
            phase = AppUpdatePhase.ERROR,
            retryOperation = AppUpdateRetry.INSTALL,
            error = message.take(220),
            message = null,
            bannerVisibleOnError = true,
        )
    }

    private fun cleanOtaDirLocked(keepFilename: String?, expectedJobId: Long) {
        synchronized(otaFsLock) {
            if (activeJobId.get() != expectedJobId) return
            cleanOtaDirUnsafe(keepFilename)
        }
    }

    private fun cleanOtaDirUnsafe(keepFilename: String?) {
        if (!otaDir.isDirectory) return
        otaDir.listFiles()?.forEach { entry ->
            if (entry.isFile && entry.name != keepFilename && entry.name !in activePartFiles) {
                runCatching { entry.delete() }
            }
        }
    }
}
