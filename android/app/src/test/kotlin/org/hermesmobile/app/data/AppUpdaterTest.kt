package org.hermesmobile.app.data

import java.io.File
import java.security.MessageDigest
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.withContext
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

@OptIn(ExperimentalCoroutinesApi::class)
class AppUpdaterTest {
    @get:Rule val temp = TemporaryFolder()

    private val signer = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    private val installed = InstalledAppInfo(
        packageName = "org.hermesmobile.app.preview",
        versionCode = 26L,
        versionName = "0.2.24",
        signerSha256 = signer,
    )
    private val fakeApkBytes = byteArrayOf(0x50, 0x4B, 0x03, 0x04) + "hermes-mobile-0.2.25-apk".repeat(64).toByteArray()

    private fun sha256(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    private fun manifestJson(
        versionCode: Long = 27L,
        versionName: String = "0.2.25",
        packageId: String = installed.packageName,
        signerSha: String = signer,
        apkFilename: String = "Hermes-Mobile-0.2.25.apk",
        bytes: ByteArray = fakeApkBytes,
    ): JSONObject = JSONObject()
        .put("available", true)
        .put("schema_version", 1)
        .put("package_id", packageId)
        .put("version_code", versionCode)
        .put("version_name", versionName)
        .put("apk_filename", apkFilename)
        .put("apk_sha256", sha256(bytes))
        .put("apk_size", bytes.size.toLong())
        .put("signer_sha256", signerSha)
        .put("release_notes", "Nowa wersja testowa")
        .put("published_at", "2026-12-03T14:00:00Z")

    private class FakeInspector(
        private val info: InstalledAppInfo,
        var canInstall: Boolean = true,
        var verifyOk: Boolean = true,
    ) : AppUpdateInspector {
        override fun installedInfo(): InstalledAppInfo = info
        override fun verifyDownloadedApk(apkFile: File, expected: AppUpdateRelease, installed: InstalledAppInfo): Boolean =
            verifyOk && apkFile.isFile && apkFile.length() == expected.apkSize &&
                AppUpdateContract.sha256File(apkFile).equals(expected.apkSha256, ignoreCase = true)
        override fun canRequestPackageInstalls(): Boolean = canInstall
    }

    @Test fun parseLatestValidatesStrictSecurityContract() {
        val parsed = AppUpdateContract.parseLatest(manifestJson(), installed)
        assertNotNull(parsed)
        assertEquals(27L, parsed!!.versionCode)
        assertEquals("0.2.25", parsed.versionName)

        assertNull(AppUpdateContract.parseLatest(JSONObject().put("available", false), installed))

        // Invalid release reported by bridge -> throws
        runCatching {
            AppUpdateContract.parseLatest(JSONObject().put("available", false).put("error", "INVALID_RELEASE"), installed)
        }.onSuccess { fail("Expected error for INVALID_RELEASE") }

        // Foreign package rejected
        runCatching {
            AppUpdateContract.parseLatest(manifestJson(packageId = "com.evil.other"), installed)
        }.onSuccess { fail("Expected foreign package rejection") }

        // Mismatched signer rejected
        runCatching {
            AppUpdateContract.parseLatest(manifestJson(signerSha = "f".repeat(64)), installed)
        }.onSuccess { fail("Expected signer mismatch rejection") }

        // Traversal filename rejected
        runCatching {
            AppUpdateContract.parseLatest(manifestJson(apkFilename = "../evil.apk"), installed)
        }.onSuccess { fail("Expected traversal filename rejection") }
    }

    @Test fun controllerUpToDateCleansStaleCachedApks() = runTest {
        val otaDir = temp.newFolder("ota-up-to-date")
        val stale = File(otaDir, "Hermes-Mobile-0.2.24.apk").apply { writeBytes(fakeApkBytes) }
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = FakeInspector(installed),
            fetchLatest = { manifestJson(versionCode = 26L, versionName = "0.2.24") },
            downloadApk = { _, _, _ -> fail("Should not download when up-to-date") },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()

        assertEquals(AppUpdatePhase.UP_TO_DATE, controller.state.phase)
        assertNull(controller.state.readyApkPath)
        assertFalse(stale.exists())
    }

    @Test fun controllerAutoDownloadsVerifiesAndTransitionsToReady() = runTest {
        val otaDir = temp.newFolder("ota-auto")
        var downloads = 0
        val inspector = FakeInspector(installed, canInstall = true, verifyOk = true)
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = inspector,
            fetchLatest = { manifestJson() },
            downloadApk = { release, dest, onProgress ->
                downloads++
                dest.writeBytes(fakeApkBytes)
                onProgress(release.apkSize, release.apkSize)
            },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()

        assertEquals(1, downloads)
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        assertNotNull(controller.state.readyApkPath)
        assertTrue(File(controller.state.readyApkPath!!).isFile)

        // Second check reuses verified cached APK without re-downloading
        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()
        assertEquals(1, downloads)
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
    }

    @Test fun resetBetweenVerificationAndCleanupCannotRepublishAnErrorOrDeleteAnotherApk() = runTest {
        val inspector = FakeInspector(installed)
        val io = StandardTestDispatcher(testScheduler)
        var armed = false
        var checks = 0
        lateinit var controller: AppUpdateController
        val dispatcher = object : kotlinx.coroutines.CoroutineDispatcher() {
            override fun dispatch(context: kotlin.coroutines.CoroutineContext, block: Runnable) {
                io.dispatch(context) {
                    if (armed && ++checks == 2) controller.reset()
                    block.run()
                }
            }
        }
        controller = AppUpdateController(this, temp.newFolder("reset-during-check"), inspector,
            fetchLatest = { manifestJson() },
            downloadApk = { _, dest, _ -> dest.writeBytes(fakeApkBytes) },
            ioDispatcher = dispatcher)
        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()
        val file = File(requireNotNull(controller.state.readyApkPath))
        inspector.verifyOk = false
        armed = true
        var ready: Boolean? = null
        controller.refreshInstallPermissionAsync { ready = it }
        advanceUntilIdle()
        assertEquals(2, checks)
        assertEquals(false, ready)
        assertEquals(AppUpdatePhase.IDLE, controller.state.phase)
        assertNull(controller.state.release)
        assertTrue(file.isFile)
    }

    @Test fun controllerHandlesPermissionRequiredThenGrantOnResume() = runTest {
        val otaDir = temp.newFolder("ota-perm")
        val inspector = FakeInspector(installed, canInstall = false, verifyOk = true)
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = inspector,
            fetchLatest = { manifestJson() },
            downloadApk = { release, dest, onProgress ->
                dest.writeBytes(fakeApkBytes)
                onProgress(release.apkSize, release.apkSize)
            },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.PERMISSION_REQUIRED, controller.state.phase)
        assertFalse(controller.refreshInstallPermission())

        inspector.canInstall = true
        assertTrue(controller.refreshInstallPermission())
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
    }

    @Test fun controllerRejectsTamperedApkAndDeletesPartFile() = runTest {
        val otaDir = temp.newFolder("ota-tampered")
        val inspector = FakeInspector(installed, canInstall = true, verifyOk = false)
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = inspector,
            fetchLatest = { manifestJson() },
            downloadApk = { _, dest, _ -> dest.writeBytes(fakeApkBytes) },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()

        assertEquals(AppUpdatePhase.ERROR, controller.state.phase)
        assertNull(controller.state.readyApkPath)
        assertTrue(otaDir.listFiles().orEmpty().isEmpty())
    }

    @Test fun gatewayDownloadsAndVerifiesApkOverHttps() {
        val host = java.net.InetAddress.getByName("localhost").canonicalHostName
        val cert = HeldCertificate.Builder()
            .commonName("localhost")
            .addSubjectAlternativeName("localhost")
            .addSubjectAlternativeName("127.0.0.1")
            .addSubjectAlternativeName(host)
            .build()
        val serverCerts = HandshakeCertificates.Builder().heldCertificate(cert).build()
        val server = MockWebServer()
        server.useHttps(serverCerts.sslSocketFactory(), false)
        server.start()
        try {
            val sha = sha256(fakeApkBytes)
            // 1. /latest
            server.enqueue(
                MockResponse()
                    .setResponseCode(200)
                    .setHeader("Content-Type", "application/json")
                    .setBody(manifestJson().toString()),
            )
            // 2. /apk valid
            server.enqueue(
                MockResponse()
                    .setResponseCode(200)
                    .setHeader("Content-Type", "application/vnd.android.package-archive")
                    .setHeader("X-Content-SHA256", sha)
                    .setBody(Buffer().write(fakeApkBytes)),
            )
            // 3. /apk tampered hash
            server.enqueue(
                MockResponse()
                    .setResponseCode(200)
                    .setHeader("Content-Type", "application/vnd.android.package-archive")
                    .setHeader("X-Content-SHA256", sha)
                    .setBody(Buffer().write(byteArrayOf(0x50, 0x4B, 0x03, 0x04) + ByteArray(fakeApkBytes.size - 4))),
            )

            // Install server cert into Gateway's OkHttpClient via reflection-free test subclass?
            // Gateway uses sharedClient(); verify with local HTTPS cert via standard SSLContext default or pin:
            val clientCerts = HandshakeCertificates.Builder().addTrustedCertificate(cert.certificate).build()
            val prev = javax.net.ssl.HttpsURLConnection.getDefaultSSLSocketFactory()
            // Directly test Gateway's URL/header/SHA validation by injecting a custom trusted client into Gateway.clients
            // or testing via the same TLS trust store:
            val baseUrl = server.url("/").toString().trimEnd('/')
            val gw = Gateway(baseUrl, "test-bearer-token", okhttp3.CertificatePinner.pin(cert.certificate))
            val field = Gateway::class.java.getDeclaredField("client")
            field.isAccessible = true
            val baseClient = field.get(gw) as okhttp3.OkHttpClient
            field.set(
                gw,
                baseClient.newBuilder()
                    .sslSocketFactory(clientCerts.sslSocketFactory(), clientCerts.trustManager)
                    .build(),
            )

            val latest = gw.appUpdateLatest()
            assertTrue(latest.getBoolean("available"))
            val req1 = server.takeRequest()
            assertEquals("/mobile/v1/app-update/latest", req1.path)
            assertEquals("Bearer test-bearer-token", req1.getHeader("Authorization"))

            val outFile = File(temp.root, "downloaded.apk")
            var lastProgress = 0L
            gw.downloadAppUpdateApk(sha, fakeApkBytes.size.toLong(), outFile) { done, _ -> lastProgress = done }
            assertEquals(fakeApkBytes.size.toLong(), lastProgress)
            assertTrue(outFile.readBytes().contentEquals(fakeApkBytes))
            val req2 = server.takeRequest()
            assertEquals("/mobile/v1/app-update/apk?sha256=$sha", req2.path)

            val badFile = File(temp.root, "tampered.apk")
            val rejected = runCatching {
                gw.downloadAppUpdateApk(sha, fakeApkBytes.size.toLong(), badFile)
            }.isFailure
            assertTrue("Tampered APK bytes must fail SHA-256 check", rejected)
            assertFalse("Failed download must delete partial file", badFile.exists())
            assertNotNull(prev)
        } finally {
            server.shutdown()
        }
    }

    @Test fun checkForUpdateWithoutAutoDownloadStopsInAvailableUntilUserStartsDownload() = runTest {
        val otaDir = temp.newFolder("ota-non-forcing")
        var downloadCalls = 0
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = FakeInspector(installed),
            fetchLatest = { manifestJson(versionCode = 28L, versionName = "0.5.1") },
            downloadApk = { _, target, onProgress ->
                downloadCalls++
                target.writeBytes(fakeApkBytes)
                onProgress(fakeApkBytes.size.toLong(), fakeApkBytes.size.toLong())
            },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        // Non-forcing check: discovers update, stays in AVAILABLE without downloading
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.AVAILABLE, controller.state.phase)
        assertEquals(28L, controller.state.release?.versionCode)
        assertEquals(0, downloadCalls)

        // Explicit user tap starts download -> verifies -> READY_TO_INSTALL
        controller.downloadAvailable()
        advanceUntilIdle()
        assertEquals(1, downloadCalls)
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        assertNotNull(controller.state.readyApkPath)
    }

    @Test fun userInitiatedDownloadFailureSetsBannerVisibleOnErrorUntilDismissed() = runTest {
        val otaDir = temp.newFolder("ota-banner-err")
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = FakeInspector(installed),
            fetchLatest = { manifestJson(versionCode = 29L, versionName = "0.5.2") },
            downloadApk = { _, _, _ -> throw java.io.IOException("network dropped") },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.AVAILABLE, controller.state.phase)
        assertFalse(controller.state.bannerVisibleOnError)

        controller.downloadAvailable()
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.ERROR, controller.state.phase)
        assertTrue(controller.state.bannerVisibleOnError)

        controller.dismissBannerError()
        assertFalse(controller.state.bannerVisibleOnError)
    }

    @Test fun dismissingDownloadingBannerPreservesTransferAndCancelRestoresAvailable() = runTest {
        lateinit var controller: AppUpdateController
        var cancelled = false
        controller = AppUpdateController(
            scope = this,
            otaDir = temp.newFolder("ota-dismiss"),
            inspector = FakeInspector(installed),
            fetchLatest = { manifestJson(versionCode = 30L, versionName = "0.5.3") },
            downloadApk = { release, target, progress ->
                assertEquals(AppUpdatePhase.DOWNLOADING, controller.state.phase)
                if (!cancelled) {
                    controller.cancel()
                    cancelled = true
                } else {
                    assertEquals(release.versionCode, controller.dismissBanner())
                    assertEquals(AppUpdatePhase.DOWNLOADING, controller.state.phase)
                    target.writeBytes(fakeApkBytes)
                    progress(release.apkSize, release.apkSize)
                }
            },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        controller.downloadAvailable()
        advanceUntilIdle()
        assertTrue(cancelled)
        assertEquals(AppUpdatePhase.AVAILABLE, controller.state.phase)
        controller.downloadAvailable()
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
    }

    @Test fun retryAfterFailedCheckRechecksWithoutLaunchingCachedApk() = runTest {
        var checks = 0
        var downloads = 0
        var installs = 0
        val controller = AppUpdateController(
            scope = this,
            otaDir = temp.newFolder("ota-retry-check"),
            inspector = FakeInspector(installed),
            fetchLatest = {
                if (++checks == 2) throw java.io.IOException("offline")
                manifestJson()
            },
            downloadApk = { _, dest, _ -> downloads++; dest.writeBytes(fakeApkBytes) },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )
        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        val readyPath = requireNotNull(controller.state.readyApkPath)
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        controller.refreshInstallPermissionAsync()
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.ERROR, controller.state.phase)
        assertEquals(readyPath, controller.state.readyApkPath)
        controller.retryFailedOperation(onInstall = { installs++ })
        advanceUntilIdle()
        assertEquals(3, checks)
        assertEquals(1, downloads)
        assertEquals(0, installs)
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        controller.reportInstallError("installer unavailable")
        controller.retryFailedOperation(onInstall = { installs++ })
        assertEquals(1, installs)
    }

    @Test fun failedRemoteCheckNeverClaimsCurrentAndRetainsLocalOfferUntilRecovery() = runTest {
        var version = installed.versionCode
        var remoteFailed = true
        val controller = AppUpdateController(
            scope = this,
            otaDir = temp.newFolder("ota-local-fallback"),
            inspector = FakeInspector(installed),
            fetchLatest = { manifestJson(versionCode = version).put("remote_check_failed", remoteFailed) },
            downloadApk = { _, dest, _ -> dest.writeBytes(fakeApkBytes) },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.ERROR, controller.state.phase)
        assertTrue(controller.state.remoteCheckFailed)
        version++
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.AVAILABLE, controller.state.phase)
        assertTrue(controller.state.remoteCheckFailed)
        controller.downloadAvailable()
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        assertTrue(controller.state.remoteCheckFailed)
        remoteFailed = false
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        assertFalse(controller.state.remoteCheckFailed)
    }

    @Test fun staleDownloadJobCannotOverwriteNewerDownloadWithUniquePartFiles() = runTest {
        val otaDir = temp.newFolder("ota-race")
        val usedPartNames = mutableListOf<String>()
        val completed = mutableListOf<Long>()
        val releaseFirst = CompletableDeferred<Unit>()
        val newerBytes = fakeApkBytes + 42.toByte()
        var version = 30L
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = FakeInspector(installed),
            fetchLatest = {
                manifestJson(versionCode = version, versionName = "0.5.$version",
                    bytes = if (version == 30L) fakeApkBytes else newerBytes)
            },
            downloadApk = { release, dest, onProgress ->
                usedPartNames += dest.name
                if (release.versionCode == 30L) {
                    dest.writeBytes(fakeApkBytes)
                    // Simulate a late transport callback even after cancellation.
                    withContext(NonCancellable) {
                        releaseFirst.await()
                        dest.writeBytes(fakeApkBytes)
                        completed += release.versionCode
                    }
                } else {
                    dest.writeBytes(newerBytes)
                    completed += release.versionCode
                }
                onProgress(release.apkSize, release.apkSize)
            },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )
        controller.checkForUpdate(autoDownload = false, force = true)
        advanceUntilIdle()
        controller.downloadAvailable()
        runCurrent()
        try {
            assertEquals(1, usedPartNames.size)
            assertTrue(File(otaDir, usedPartNames.single()).readBytes().contentEquals(fakeApkBytes))
            controller.cancel()
            version = 31L
            controller.checkForUpdate(autoDownload = false, force = true)
            runCurrent()
            controller.downloadAvailable()
            runCurrent()
            assertEquals(listOf(31L), completed)
            assertEquals(2, usedPartNames.size)
            assertEquals(2, usedPartNames.distinct().size)
            assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
            assertTrue(File(requireNotNull(controller.state.readyApkPath)).readBytes().contentEquals(newerBytes))
        } finally {
            releaseFirst.complete(Unit)
        }
        advanceUntilIdle()
        assertEquals(listOf(31L, 30L), completed)
        assertEquals(31L, controller.state.release?.versionCode)
        assertTrue(File(requireNotNull(controller.state.readyApkPath)).readBytes().contentEquals(newerBytes))
        assertTrue(usedPartNames.none { File(otaDir, it).exists() })
        assertEquals(AppUpdatePhase.READY_TO_INSTALL, controller.state.phase)
        assertNotNull(controller.state.readyApkPath)
        assertTrue(usedPartNames.all { it.contains(".apk.") && it.endsWith(".part") })
    }
}
