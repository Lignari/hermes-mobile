package org.hermesmobile.app.data

import java.io.File
import java.net.SocketTimeoutException
import javax.crypto.KeyGenerator
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

@OptIn(ExperimentalCoroutinesApi::class)
class MobileRepositoryColdStartTest {
    @get:Rule val temp = TemporaryFolder()

    private fun testCipher(): CacheCipher {
        val gen = KeyGenerator.getInstance("AES")
        gen.init(256)
        return CacheCipher(gen.generateKey())
    }

    private class MemoryStore(initial: JSONObject) : LocalStore {
        var data = JSONObject(initial.toString())
        override fun load(): JSONObject = JSONObject(data.toString())
        override fun save(data: JSONObject) { this.data = JSONObject(data.toString()) }
        override fun clear() { data = JSONObject() }
    }

    private class TimeoutGateway : Gateway("https://hermes-pc.example.ts.net:8443", "synthetic-token", "sha256/" + "A".repeat(43) + "=") {
        override fun profileControl(path: String, budget: ViewReadBudget): JSONObject {
            throw SocketTimeoutException("failed to connect to hermes-pc.example.ts.net/100.64.0.10 (port 8443) after 15000ms")
        }
    }

    @Test fun pairedColdStartStaysInModernProfileModeWithCachedConversationsWhenPcIsOffline() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val cacheDir = temp.newFolder("profile-cache")
        val cipher = testCipher()
        val cacheStore = EncryptedProfileCacheStore(cacheDir, cipher)

        val store = MemoryStore(
            JSONObject()
                .put("endpoint", "https://hermes-pc.example.ts.net:8443")
                .put("token", "synthetic-token")
                .put("binding_id", "binding-cold-start-1"),
        )
        // Compute the exact binding fingerprint used by MobileRepository
        val repoForFingerprint = MobileRepository(store, dispatcher, asyncLoad = false, gatewayFactory = { _, _, _ -> TimeoutGateway() })
        val binding = repoForFingerprint.bindingFingerprint()
        val now = System.currentTimeMillis()
        val owner = MobileViewOwner("inst-1", "shop-home", 1)
        val cachedConv = CachedConversationWindow(
            profileRef = "prof_shop",
            sessionId = "moda",
            title = "Shop - Moda",
            owner = owner,
            rows = listOf(JSONObject().put("row_id", "r1").put("role", "assistant").put("text", "Zapisana odpowiedź")),
            revision = "rev-1",
            upperBound = "ub-1",
            hasMore = false,
            cursor = null,
            executionJson = "{}",
            lastOpenedAtMs = now,
        )
        cacheStore.save(
            binding,
            CachedProfileSnapshot(
                catalog = listOf(LocalProfile("prof_shop", "Shop")),
                inventory = mapOf("prof_shop" to listOf(JSONObject().put("session_id", "moda").put("title", "Shop - Moda"))),
                conversations = linkedMapOf(cachedConv.cacheKey() to cachedConv),
                savedAtMs = now,
            ),
            now,
        )

        val repo = MobileRepository(
            store = store,
            dispatcher = dispatcher,
            asyncLoad = false,
            gatewayFactory = { _, _, _ -> TimeoutGateway() },
            profileCacheFactory = { _ -> cacheStore },
        )

        // Immediately on cold start (before network), modern multi-profile mode is enabled & cache hydrated!
        assertTrue("Paired app must never fall back to legacy UI", repo.profileReads.state.enabled)
        assertEquals(1, repo.profileReads.state.rows.size)
        assertEquals("Shop - Moda", repo.profileReads.state.rows.single().metadata.getString("title"))

        // Foreground refresh hits 15s timeout -> stays in modern mode, preserves cached list, shows Polish error!
        repo.visible(true)
        var waited = 0
        while (!repo.profileReads.state.catalogUnavailable && waited < 200) {
            testScheduler.runCurrent()
            withContext(Dispatchers.Default) { delay(10) }
            waited++
        }
        testScheduler.runCurrent()

        assertTrue(repo.profileReads.state.enabled)
        assertTrue(repo.profileReads.state.catalogUnavailable)
        assertEquals(1, repo.profileReads.state.rows.size)
        val err = repo.profileReads.state.networkError
        assertNotNull(err)
        assertTrue("Expected clear Polish error, got: $err", err!!.contains("Hermes") && err.contains("Tailscale"))
        assertFalse("Must not leak raw Java timeout", err.contains("15000ms"))

        // Logout clears pairing, resets profileReads, and wipes encrypted cache
        repo.logout()
        waited = 0
        while (repo.paired && waited < 200) {
            testScheduler.runCurrent()
            withContext(Dispatchers.Default) { delay(10) }
            waited++
        }
        testScheduler.runCurrent()
        assertFalse(repo.paired)
        assertFalse(repo.profileReads.state.enabled)
        assertNull(cacheStore.load(binding, now))
    }

    @Test fun appUpdateControllerFormatsTimeoutInPolish() = runTest {
        val otaDir = temp.newFolder("ota-timeout")
        val inspector = object : AppUpdateInspector {
            override fun installedInfo() = InstalledAppInfo("org.hermesmobile.app.preview", 27L, "0.2.25", "a".repeat(64))
            override fun verifyDownloadedApk(apkFile: File, expected: AppUpdateRelease, installed: InstalledAppInfo) = false
            override fun canRequestPackageInstalls() = true
        }
        val controller = AppUpdateController(
            scope = this,
            otaDir = otaDir,
            inspector = inspector,
            fetchLatest = {
                throw SocketTimeoutException("failed to connect to hermes-pc.example.ts.net/100.64.0.10 (port 8443) after 15000ms")
            },
            downloadApk = { _, _, _ -> },
            ioDispatcher = StandardTestDispatcher(testScheduler),
        )

        controller.checkForUpdate(autoDownload = true, force = true)
        advanceUntilIdle()

        assertEquals(AppUpdatePhase.ERROR, controller.state.phase)
        val err = controller.state.error
        assertNotNull(err)
        assertTrue(err!!.contains("Hermes") && err.contains("Tailscale"))
        assertFalse(err.contains("15000ms"))
    }

    @Test fun unpairedBankModeResumesPendingTrustEvenWhenBiometricWindowExpired() = runTest {
        val url = "https://hermes-pc.example.ts.net:8443"
        val pin = "sha256/${"a".repeat(43)}="
        val deviceId = "11111111-2222-3333-4444-555555555555"
        val alias = "hermes-device-66666666-7777-8888-9999-aaaaaaaaaaaa"
        val pubDer = byteArrayOf(1, 2, 3, 4, 5, 6, 7, 8)
        val fp = signingFingerprint(pubDer)
        val trust = TrustedDevice(deviceId, deviceId, "default", alias, fp, hardwareAuth = true)
        val emptyBinding = java.security.MessageDigest.getInstance("SHA-256")
            .digest("\n\n".toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
        val pending = PendingDeviceKey(trust, url, pin, emptyBinding)

        var stored = JSONObject().put(PENDING_DEVICE_KEY, pending.json())
        val localStore = object : LocalStore {
            override fun load() = JSONObject(stored.toString())
            override fun save(data: JSONObject) { stored = JSONObject(data.toString()) }
            override fun clear() { stored = JSONObject() }
        }
        val expiredBioKeys = object : InstallationKeys {
            override val hardwareAuthBacked: Boolean = true
            override fun create(alias: String): ByteArray = pubDer
            override fun publicKey(alias: String): ByteArray = pubDer
            override fun sign(alias: String, message: ByteArray): ByteArray {
                throw DeviceAuthRequiredException()
            }
        }
        val challengeGateway = object : Gateway(url, "", pin) {
            override fun call(path: String, body: JSONObject?, method: String): JSONObject = when (path) {
                "/device-auth/challenges" -> JSONObject()
                    .put("mode", DEVICE_KEY_MODE)
                    .put("device_id", deviceId)
                    .put("pairing_id", deviceId)
                    .put("profile", "default")
                    .put("purpose", "access")
                    .put("origin", deviceAuthOrigin(url))
                    .put("challenge", "A".repeat(43))
                else -> throw AssertionError("Unexpected call: $path")
            }
        }

        val repo = MobileRepository(
            store = localStore,
            dispatcher = StandardTestDispatcher(testScheduler),
            asyncLoad = false,
            installationKeys = expiredBioKeys,
            gatewayFactory = { _, _, _ -> challengeGateway },
            requireAppUnlock = true,
        )

        assertFalse(repo.paired)
        assertFalse(repo.sessionUnlocked)
        assertTrue(repo.hasPendingDeviceKey)

        // Unconfirmed pending trust MUST NOT be installed locally on DeviceAuthRequiredException;
        // it stays pending and prompts biometric retry instead of faking a paired state.
        repo.visible(true)
        var waited = 0
        while (repo.status.isBlank() && waited < 200) {
            testScheduler.runCurrent()
            withContext(Dispatchers.Default) { delay(10) }
            waited++
        }
        testScheduler.runCurrent()

        assertFalse("Unconfirmed pending trust must not falsely mark paired", repo.paired)
        assertFalse(repo.sessionUnlocked)
        assertTrue("Pending device key must remain until biometric proof succeeds", stored.has(PENDING_DEVICE_KEY))
        assertFalse(stored.has(TRUSTED_DEVICE))
        assertTrue(repo.status.isNotBlank())

        // Calling lockSession() even while unpaired MUST keep sessionUnlocked=false (advancing lock epoch for in-flight pairing)
        repo.lockSession()
        assertFalse(repo.sessionUnlocked)
    }
}
