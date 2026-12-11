package org.hermesmobile.app.security

import android.graphics.Bitmap
import android.net.Uri
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import okhttp3.TlsVersion
import org.hermesmobile.app.MobilePush
import org.hermesmobile.app.data.AttachmentPolicy
import org.hermesmobile.app.data.CacheCipher
import org.hermesmobile.app.data.EncryptedProfileCacheStore
import org.hermesmobile.app.data.Gateway
import org.hermesmobile.app.data.HttpFailure
import org.hermesmobile.app.data.InstallationKeys
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.MobileViewWindow
import org.hermesmobile.app.data.PairingInvitation
import org.hermesmobile.app.data.PairingScopeDenied
import org.hermesmobile.app.data.PairingScopePolicy
import org.hermesmobile.app.data.PendingDeviceKey
import org.hermesmobile.app.data.ProfileHttpBridge
import org.hermesmobile.app.data.ProfileOutboxJson
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileViewCacheHelper
import org.hermesmobile.app.data.TrustedDevice
import org.hermesmobile.app.data.ViewReadBudget
import org.hermesmobile.app.ui.SafeShareUri
import org.hermesmobile.app.ui.components.MediaShareActions
import org.hermesmobile.app.ui.components.ReplyBitmapCache
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class AuditRemediationTest {
    private val pinA = "sha256/" + "A".repeat(43) + "="
    private val pinB = "sha256/" + "B".repeat(43) + "="
    private val code = "synthetic_invitation_01234567890123456789"

    private class MemoryStore(initial: JSONObject = JSONObject()) : LocalStore {
        var stored: JSONObject = JSONObject(initial.toString())
        var saveCount: Int = 0
        override fun load(): JSONObject = JSONObject(stored.toString())
        override fun save(data: JSONObject) {
            stored = JSONObject(data.toString())
            saveCount++
        }
        override fun clear() {
            stored = JSONObject()
        }
    }

    private class RecordingInstallationKeys : InstallationKeys {
        val deleted = mutableListOf<String>()
        override fun create(alias: String): ByteArray = ByteArray(65)
        override fun publicKey(alias: String): ByteArray = ByteArray(65)
        override fun sign(alias: String, message: ByteArray): ByteArray = ByteArray(64)
        override fun delete(alias: String) {
            deleted.add(alias)
        }
    }

    // OTA 401 retry must NEVER send PC B's token to PC A after re-pairing mid-flight.
    @Test
    fun otaFetch401AfterRePairNeverSendsPcBTokenToPcA() = runBlocking {
        var currentEndpoint = "https://pc-a.example.ts.net:8443"
        var currentPin = pinA
        var currentToken = "token-pc-a"
        var currentAuthority = ProfileReadAuthority("bind-a", 1L)
        val observedCalls = mutableListOf<Triple<String, String, String>>()

        val bridge = ProfileHttpBridge(
            endpointProvider = { currentEndpoint },
            pinProvider = { currentPin },
            tokenProvider = { currentToken },
            pairedProvider = { true },
            hasTrustedDevice = { true },
            trustedDeviceProvider = { error("unused") },
            profileReadAuthority = { currentAuthority },
            profileReadsEnabled = { true },
            ensureProfileAuth = { rejected ->
                if (rejected != null) {
                    // Simulate user re-pairing to PC B before the 401 retry runs.
                    currentEndpoint = "https://pc-b.example.ts.net:8443"
                    currentPin = pinB
                    currentToken = "token-pc-b"
                    currentAuthority = ProfileReadAuthority("bind-b", 2L)
                }
            },
            gatewayFactory = { url, access, cert ->
                object : Gateway(url, access, cert) {
                    override fun appUpdateLatest(): JSONObject {
                        observedCalls.add(Triple(url, access, cert))
                        throw HttpFailure(401)
                    }
                }
            },
        )

        var threw = false
        try {
            bridge.fetchAppUpdateLatest()
        } catch (_: IllegalStateException) {
            threw = true
        }
        assertTrue("Expected fetchAppUpdateLatest to abort on mid-flight re-pair", threw)
        assertEquals(1, observedCalls.size)
        assertEquals("https://pc-a.example.ts.net:8443", observedCalls[0].first)
        assertEquals("token-pc-a", observedCalls[0].second)
        assertFalse(observedCalls.any { it.second == "token-pc-b" })
    }

    // AttachmentPolicy supports all 10 clean MIME types including PDF & DOCX.
    @Test
    fun attachmentPolicySupportsPdfDocxAndRejectsExecutables() {
        assertEquals(AttachmentPolicy.MAX_IMAGE_BYTES, AttachmentPolicy.maxBytesForMime("image/png"))
        assertEquals(AttachmentPolicy.MAX_IMAGE_BYTES, AttachmentPolicy.maxBytesForMime("image/jpeg"))
        assertEquals(AttachmentPolicy.MAX_PDF_BYTES, AttachmentPolicy.maxBytesForMime("application/pdf"))
        assertEquals(
            AttachmentPolicy.MAX_DOCUMENT_BYTES,
            AttachmentPolicy.maxBytesForMime("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        )
        assertEquals(AttachmentPolicy.MAX_DOCUMENT_BYTES, AttachmentPolicy.maxBytesForMime("application/zip"))
        assertNull(AttachmentPolicy.maxBytesForMime("application/x-msdownload"))
    }

    // M-07: MediaShareActions writes each share into a unique UUID subdir under cacheDir/shared/
    @Test
    fun mediaShareActionsUsesUniqueUuidSubdirectoriesAndClearsCache() {
        val ctx = RuntimeEnvironment.getApplication()
        val sharedRoot = File(ctx.cacheDir, "shared")
        sharedRoot.deleteRecursively()

        // Both calls may fail on startActivity in Robolectric, but the unique staged files are created before FileProvider.
        MediaShareActions.shareBytes(ctx, "%PDF-1.7\n".toByteArray(), "application/pdf", "raport.pdf")
        MediaShareActions.shareBytes(ctx, "%PDF-1.7\n2".toByteArray(), "application/pdf", "raport.pdf")

        val subdirs = sharedRoot.listFiles()?.filter { it.isDirectory }.orEmpty()
        assertEquals("Expected 2 distinct UUID subdirs", 2, subdirs.size)
        assertNotEquals(subdirs[0].name, subdirs[1].name)
        assertTrue(File(subdirs[0], "raport.pdf").isFile)
        assertTrue(File(subdirs[1], "raport.pdf").isFile)

        MediaShareActions.clearSharedCache(ctx)
        assertFalse(sharedRoot.exists())
    }

    // L-01: Manifest declares USE_BIOMETRIC
    @Test
    fun manifestDeclaresUseBiometricPermission() {
        val cwd = File(System.getProperty("user.dir") ?: ".")
        val manifestFile = listOf(
            File(cwd, "src/main/AndroidManifest.xml"),
            File(cwd, "app/src/main/AndroidManifest.xml"),
            File(cwd, "android/app/src/main/AndroidManifest.xml"),
        ).first { it.isFile }
        val manifest = manifestFile.readText()
        assertTrue(manifest.contains("android.permission.USE_BIOMETRIC"))
    }

    // L-03 / F-09: Internal intent nonce validation rejects missing/forged nonces
    @Test
    fun mobilePushInternalIntentNonceRejectsForgedValues() {
        val valid = MobilePush.currentInternalIntentNonce()
        assertTrue(valid.length == 32)
        assertTrue(MobilePush.isValidInternalIntentNonce(valid))
        assertFalse(MobilePush.isValidInternalIntentNonce(null))
        assertFalse(MobilePush.isValidInternalIntentNonce(""))
        assertFalse(MobilePush.isValidInternalIntentNonce("0".repeat(32)))
        assertFalse(MobilePush.isValidInternalIntentNonce(valid.dropLast(1) + if (valid.endsWith("0")) "1" else "0"))
    }

    // HM-MED-08: PairingInvitation restricts hosts strictly to *.ts.net and 100.64.0.0/10
    @Test
    fun pairingInvitationAllowsOnlyTailscaleHosts() {
        assertEquals(
            "https://my-pc.example.ts.net:8443",
            PairingInvitation.parse("https://my-pc.example.ts.net:8443", pinA, code).endpoint,
        )
        assertEquals(
            "https://100.64.0.20:8443",
            PairingInvitation.parse("https://100.64.0.20:8443", pinA, code).endpoint,
        )
        for (bad in listOf(
            "https://attacker.example.com:8443",
            "https://127.0.0.1:8443",
            "https://10.0.0.5:8443",
            "https://192.168.0.5:8443",
            "https://100.128.0.1:8443",
        )) {
            var rejected = false
            try {
                PairingInvitation.parse(bad, pinA, code)
            } catch (_: IllegalArgumentException) {
                rejected = true
            }
            assertTrue("Expected non-Tailscale host to be rejected: $bad", rejected)
        }
    }

    // F-17 / L-04: logout() clears KeyStore aliases, ReplyBitmapCache, shared/OTA cache, notifications, and store
    @Test
    fun logoutScrubsKeysCachesNotificationsAndStore() {
        val ctx = RuntimeEnvironment.getApplication()
        val sharedDir = File(ctx.cacheDir, "test-logout-shared").apply {
            mkdirs()
            File(this, "leak.pdf").writeText("secret")
        }
        val otaDir = File(ctx.cacheDir, "test-logout-ota").apply {
            mkdirs()
            File(this, "update.apk").writeText("apk")
        }
        val deviceId = "11111111-1111-4111-8111-111111111111"
        val pairingId = "22222222-2222-4222-8222-222222222222"
        val trustedAlias = "hermes-device-33333333-3333-4333-8333-333333333333"
        val pendingAlias = "hermes-device-44444444-4444-4444-8444-444444444444"
        val fp = "a".repeat(64)
        val trustedDevice = TrustedDevice(deviceId, pairingId, "default", trustedAlias, fp)
        val pendingDevice = PendingDeviceKey(
            TrustedDevice(deviceId, pairingId, "default", pendingAlias, fp),
            "https://pc-a.example.ts.net:8443",
            pinA,
            "bind-1",
        )
        val initial = JSONObject()
            .put("endpoint", "https://pc-a.example.ts.net:8443")
            .put("pin", pinA)
            .put("token", "access-123")
            .put("refresh_token", "refresh-123")
            .put("binding_id", "bind-1")
            .put("trusted_device", trustedDevice.json())
            .put("pending_device_key", pendingDevice.json())
        val store = MemoryStore(initial)
        val keys = RecordingInstallationKeys()
        var notificationsCleared = 0

        val bmp = Bitmap.createBitmap(4, 4, Bitmap.Config.ARGB_8888)
        ReplyBitmapCache.putIfGeneration(ReplyBitmapCache.currentGeneration(), "rm_test_logout", bmp)
        assertTrue(ReplyBitmapCache.get("rm_test_logout") != null)

        val repo = MobileRepository(
            store = store,
            dispatcher = kotlinx.coroutines.Dispatchers.Unconfined,
            asyncLoad = false,
            installationKeys = keys,
            gatewayFactory = { url, access, cert ->
                object : Gateway(url, access, cert) {
                    override fun call(path: String, body: JSONObject?, method: String): JSONObject =
                        JSONObject().put("ok", true)
                }
            },
            otaDir = otaDir,
            sharedCacheDir = sharedDir,
            onClearNotifications = { notificationsCleared++ },
        )

        assertTrue(repo.paired)
        repo.logout()
        // Wait briefly for IO cleanup coroutine
        Thread.sleep(250)

        assertFalse(repo.paired)
        assertNull(ReplyBitmapCache.get("rm_test_logout"))
        assertEquals(1, notificationsCleared)
        assertTrue("Expected TrustedDevice KeyStore alias to be deleted", keys.deleted.contains(trustedAlias))
        assertTrue("Expected PendingDeviceKey KeyStore alias to be deleted", keys.deleted.contains(pendingAlias))
        assertFalse("Expected shared cache dir to be deleted", sharedDir.exists())
        assertFalse("Expected OTA cache dir to be deleted", otaDir.exists())
        assertEquals("{}", store.stored.toString())
    }

    // Gateway OkHttp client enforces TLS 1.3-only ConnectionSpec.
    @Test
    fun gatewayEnforcesTls13OnlyConnectionSpec() {
        val client = Gateway.sharedClient("https://my-pc.example.ts.net:8443", "my-pc.example.ts.net", pinA)
        assertEquals(1, client.connectionSpecs.size)
        assertEquals(listOf(TlsVersion.TLS_1_3), client.connectionSpecs.single().tlsVersions)
    }

    // EncryptedProfileCacheStore drops stale async writes after clear().
    @Test
    fun encryptedProfileCacheStoreDropsStaleWritesAfterClear() {
        val ctx = RuntimeEnvironment.getApplication()
        val cacheDir = File(ctx.cacheDir, "test-gen-cache").apply { deleteRecursively() }
        val cipher = CacheCipher(javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES"))
        val store = EncryptedProfileCacheStore(cacheDir, cipher)
        val beforeClear = store.currentGeneration()
        store.clear()
        val afterClear = store.currentGeneration()
        assertTrue("Expected generation to advance on clear()", afterClear > beforeClear)
        store.saveReplyMediaIfGeneration(beforeClear, "bind-1", "prof-a", "rm_stale", byteArrayOf(1, 2, 3), 1_000L)
        assertNull(store.loadReplyMedia("bind-1", "prof-a", "rm_stale", 1_000L))
    }

    // ProfileViewCacheHelper enforces 4 MiB per-entry cap and 32 MiB total RAM budget.
    @Test
    fun profileViewCacheHelperEnforcesRamByteBudgetAndEntryCap() = runBlocking {
        val helper = ProfileViewCacheHelper(
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined),
            clock = { 1_000L },
            cachePersistence = null,
        )
        // Entry > 4 MiB is returned but NOT retained in RAM cache
        var oversizedCalls = 0
        val big = ByteArray(4 * 1024 * 1024 + 1)
        helper.loadReplyMedia("b", "p", "rm_big") { oversizedCalls++; big }
        helper.loadReplyMedia("b", "p", "rm_big") { oversizedCalls++; big }
        assertEquals(2, oversizedCalls)

        // 10 x 4 MiB = 40 MiB > 32 MiB budget -> oldest entry ("rm_0") must be evicted
        var callsForZero = 0
        val chunk = ByteArray(4 * 1024 * 1024)
        for (i in 0 until 10) {
            helper.loadReplyMedia("b", "p", "rm_$i") {
                if (i == 0) callsForZero++
                chunk
            }
        }
        assertEquals(1, callsForZero)
        // Fetching rm_0 again must miss RAM cache and invoke fetcher a second time
        helper.loadReplyMedia("b", "p", "rm_0") { callsForZero++; chunk }
        assertEquals(2, callsForZero)
    }

    // Gateway rejects dot-segments and slash-injected strict IDs across endpoints.
    @Test
    fun gatewayRejectsTraversalPathSegments() {
        val gw = Gateway("https://pc.example.ts.net:8443", "tok-1", pinA)
        assertTrue(runCatching { gw.profileSessionControls("r-A", "..", ViewReadBudget()) }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gw.profileSessionControls("r-A", ".", ViewReadBudget()) }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gw.profileDecide("r-A", "..", "s1", 1L, "once") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gw.profileDecide("r-A", "a/b", "s1", 1L, "once") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gw.profileArtifactBytes("r-A", "../secret") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gw.profileReplyMedia("r-A", "../secret") }.exceptionOrNull() is IllegalArgumentException)
        assertTrue(runCatching { gw.profileVoiceUpload("r-A", "..", "v1", ByteArray(44)) }.exceptionOrNull() is IllegalArgumentException)
    }

    // SafeShareUri rejects userInfo, ports, '@' in authority, and own-package authorities.
    @Test
    fun safeMediaRejectsSpoofedAndSelfAuthorities() {
        val ctx = RuntimeEnvironment.getApplication()
        assertFalse(SafeShareUri.isAllowedExternalUri(Uri.parse("content://user@com.other.provider/file"), ctx.packageName))
        assertFalse(SafeShareUri.isAllowedExternalUri(Uri.parse("content://com.other.provider:8080/file"), ctx.packageName))
        assertFalse(SafeShareUri.isAllowedExternalUri(Uri.parse("content://${ctx.packageName}/file"), ctx.packageName))
        assertFalse(SafeShareUri.isAllowedExternalUri(Uri.parse("content://${ctx.packageName}.files/file"), ctx.packageName))
        assertTrue(SafeShareUri.isAllowedExternalUri(Uri.parse("content://com.android.providers.media.documents/document/image:1"), ctx.packageName))
    }

    // PairingInvitation rejects leading-zero IPv4 octets and accepts canonical CGNAT IPv4.
    @Test
    fun pairingInvitationRejectsLeadingZeroIpv4Octets() {
        val cgnatPrefix = "100"
        val badHost = "$cgnatPrefix.064.1.1"
        val okHost = "$cgnatPrefix.64.1.1"
        assertTrue(runCatching { PairingInvitation.parse("", "", "hermes-mobile://pair?endpoint=https://$badHost:8443&pin=$pinA&pair_token=$code") }.isFailure)
        assertTrue(runCatching { PairingInvitation.parse("", "", "hermes-mobile://pair?endpoint=https://$okHost:8443&pin=$pinA&pair_token=$code") }.isSuccess)
    }

    // ProfileOutboxJson fails closed on baseLastMessageId mismatch and PairingScopePolicy guards profile_outbox_v1.
    @Test
    fun outboxFailsClosedOnLastMessageMismatchAndScopePolicyGuardsOutbox() {
        val savedWithOutbox = JSONObject()
            .put("endpoint", "https://pc-a.example.ts.net:8443")
            .put("pin", pinA)
            .put(ProfileOutboxJson.STORE_KEY, org.json.JSONArray().put(JSONObject().put("submission_id", "sub-1")))
        assertTrue(
            runCatching {
                PairingScopePolicy.checkAllowed(savedWithOutbox, "https://pc-b.example.ts.net:8443", pinB)
            }.exceptionOrNull() is PairingScopeDenied
        )
        val win = MobileViewWindow(
            rows = listOf(JSONObject().put("row_id", "r2").put("role", "assistant").put("text", "New reply")),
            revision = "rev-1",
            hasMore = false,
            cursor = null,
            upperBound = "ub-1",
            execution = JSONObject().put("state", "idle").put("execution_generation", 1),
        )
        val latestKey = ProfileOutboxJson.lastMessageKey(win)
        assertTrue(latestKey != null)
        assertTrue(ProfileOutboxJson.hasConversationChanged("ub-1", "different-message-key", win))
        assertFalse(ProfileOutboxJson.hasConversationChanged("ub-1", latestKey, win))
    }

    // R3: ProfileOutboxJson.decode maps unknown/corrupted statuses and "sending" to "unknown" (never "queued").
    @Test
    fun outboxDecodeMapsUnknownAndSendingToUnknown() {
        val arr = org.json.JSONArray()
            .put(JSONObject().put("submission_id", "s1").put("profile_ref", "p1").put("session_id", "chat1").put("text", "hi").put("status", "corrupted_value"))
            .put(JSONObject().put("submission_id", "s2").put("profile_ref", "p1").put("session_id", "chat1").put("text", "hi2").put("status", "sending"))
            .put(JSONObject().put("submission_id", "s3").put("profile_ref", "p1").put("session_id", "chat1").put("text", "hi3"))
        val decoded = ProfileOutboxJson.decode(arr)
        assertEquals(3, decoded.size)
        assertEquals("unknown", decoded[0].status)
        assertEquals("unknown", decoded[1].status)
        assertEquals("unknown", decoded[2].status)
    }

    // R3: EncryptedProfileCacheStore.clear invokes onRotateKey callback and advances generation.
    @Test
    fun encryptedProfileCacheStoreClearInvokesOnRotateKey() {
        val ctx = RuntimeEnvironment.getApplication()
        val cacheDir = File(ctx.cacheDir, "test-rotate-cache").apply { deleteRecursively() }
        val cipher = CacheCipher(javax.crypto.spec.SecretKeySpec(ByteArray(32) { 9 }, "AES"))
        var rotations = 0
        val store = EncryptedProfileCacheStore(cacheDir, { cipher }, onRotateKey = { rotations++; true })
        val genBefore = store.currentGeneration()
        store.clear()
        assertEquals(1, rotations)
        assertTrue(store.lastClearClean)
        assertTrue(store.currentGeneration() > genBefore)
    }

    // R3: MarkdownDocumentCache and ReplyBitmapCache drop stale generation writes after clear().
    @Test
    fun markdownAndBitmapCachesDropStaleGenerationWrites() {
        val mdGen = org.hermesmobile.app.ui.MarkdownDocumentCache.currentGeneration()
        val doc = org.hermesmobile.app.ui.prepareDisplayMarkdown("**secret**")
        org.hermesmobile.app.ui.MarkdownDocumentCache.clear()
        org.hermesmobile.app.ui.MarkdownDocumentCache.putIfGeneration(mdGen, "**secret**", doc)
        assertNull(org.hermesmobile.app.ui.MarkdownDocumentCache.get("**secret**"))

        val bmpGen = ReplyBitmapCache.currentGeneration()
        val bmp = Bitmap.createBitmap(4, 4, Bitmap.Config.ARGB_8888)
        ReplyBitmapCache.clear()
        ReplyBitmapCache.putIfGeneration(bmpGen, "rm_stale_bmp", bmp)
        assertNull(ReplyBitmapCache.get("rm_stale_bmp"))
    }

    // R4: ProfileOutboxJson.decode marks malformed attachments as "failed" (never auto-sends as plain text).
    @Test
    fun outboxDecodeMarksMalformedAttachmentsAsFailed() {
        val arr = org.json.JSONArray()
            .put(
                JSONObject()
                    .put("submission_id", "s-bad-att")
                    .put("profile_ref", "p1")
                    .put("session_id", "chat1")
                    .put("text", "sprawdź ten dokument")
                    .put("status", "queued")
                    .put("attachments", "not-an-array"),
            )
        val decoded = ProfileOutboxJson.decode(arr)
        assertEquals(1, decoded.size)
        assertEquals("failed", decoded[0].status)
    }

    // R7-03: ExportGrantGate prevents commit and cleans up temp share directory on relock/revocation.
    @Test
    fun exportGrantGateBlocksCommitAndCleansTempShareOnRelock() {
        val ctx = RuntimeEnvironment.getApplication()
        val sharedRoot = File(ctx.cacheDir, "shared")
        sharedRoot.deleteRecursively()

        org.hermesmobile.app.ui.components.ExportGrantGate.updatePolicy(
            sessionUnlocked = true,
            sealedProfiles = setOf("p-sealed"),
            unlockedChatKeyId = "p-sealed|chat-1",
        )
        val token = org.hermesmobile.app.ui.components.ExportGrantGate.captureToken("p-sealed", "p-sealed|chat-1")
        org.junit.Assert.assertNotNull(token)
        assertNull(org.hermesmobile.app.ui.components.ExportGrantGate.captureToken("p-sealed", "p-sealed|chat-2"))

        // Relock invalidates captured token before commit.
        org.hermesmobile.app.ui.components.ExportGrantGate.revokeAll()
        val res = MediaShareActions.shareBytes(
            ctx,
            "%PDF-1.7\nsecret".toByteArray(),
            "application/pdf",
            "sealed.pdf",
            exportGuard = token,
        )
        assertTrue(res.isFailure)
        val remaining = sharedRoot.listFiles()?.filter { it.isDirectory }.orEmpty()
        assertEquals("Revoked share must clean up temp directory", 0, remaining.size)
    }

    // R9-06: EncryptedProfileCacheStore persists quarantine state via callback and refuses reads/writes while quarantined.
    @Test
    fun encryptedProfileCacheStoreDurableQuarantineAndClearFilesOnDisk() {
        val ctx = RuntimeEnvironment.getApplication()
        val cacheDir = File(ctx.cacheDir, "test-r9-quarantine").apply { deleteRecursively(); mkdirs() }
        val cipher = CacheCipher(javax.crypto.spec.SecretKeySpec(ByteArray(32) { 9 }, "AES"))
        val quarantineEvents = mutableListOf<Boolean>()

        // Initial quarantined=true blocks writes & reads until a clean clear() succeeds
        val quarantinedStore = EncryptedProfileCacheStore(
            cacheDir = cacheDir,
            cipherProvider = { cipher },
            onRotateKey = { true },
            initialQuarantined = true,
            onQuarantineChanged = { quarantineEvents += it; true },
        )
        quarantinedStore.saveReplyMedia("bind-1", "prof-a", "rm_q", byteArrayOf(1, 2, 3), 1_000L)
        assertNull(quarantinedStore.loadReplyMedia("bind-1", "prof-a", "rm_q", 1_000L))

        // Clean clear() lifts quarantine and notifies durable callback with false
        quarantinedStore.clear()
        assertTrue(quarantinedStore.lastClearClean)
        assertEquals(listOf(false), quarantineEvents)

        // Failed key rotation during clear() re-enables quarantine and notifies callback with true
        val failingKeyStore = EncryptedProfileCacheStore(
            cacheDir = cacheDir,
            cipherProvider = { cipher },
            onRotateKey = { false },
            initialQuarantined = false,
            onQuarantineChanged = { quarantineEvents += it; true },
        )
        failingKeyStore.clear()
        assertFalse(failingKeyStore.lastClearClean)
        assertEquals(listOf(false, true), quarantineEvents)

        // Failed durable preference clear keeps store quarantined (R10-06)
        val failingPrefStore = EncryptedProfileCacheStore(
            cacheDir = cacheDir,
            cipherProvider = { cipher },
            onRotateKey = { true },
            initialQuarantined = true,
            onQuarantineChanged = { false },
        )
        failingPrefStore.clear()
        assertFalse(failingPrefStore.lastClearClean)

        // clearFilesOnDisk returns true when files are cleanly removed
        File(cacheDir, "profile-cache-v1.enc").writeBytes(byteArrayOf(4, 5))
        assertTrue(EncryptedProfileCacheStore.clearFilesOnDisk(cacheDir))
        assertFalse(File(cacheDir, "profile-cache-v1.enc").exists())
    }

    // R9-05 + R10-07 + R10-14: Switching active chat via LocalProfileReads synchronously revokes previous ExportGrantGate token.
    @Test
    fun exportGrantGateRevokesSynchronouslyOnChatSwitch() = runBlocking<Unit> {
        val pc = org.hermesmobile.app.data.ProfileReadAuthority("paired-r10", 1L)
        val owner = org.hermesmobile.app.data.MobileViewOwner("pc", "p-sealed", 1L)
        fun fakePage(id: String) = JSONObject()
            .put("schema_version", 1)
            .put("available", true)
            .put("session_id", id)
            .put("coverage", "owner-passive-display-window-v1")
            .put("authoritative_display", true)
            .put("atomic", false)
            .put("owner", JSONObject().put("instance_id", owner.instanceId).put("profile_id", owner.profileId).put("authority_epoch", owner.authorityEpoch))
            .put("pagination", JSONObject().put("limit", 15).put("returned", 0).put("source_returned", 0).put("has_older", false).put("older_cursor", JSONObject.NULL))
            .put("messages", org.json.JSONArray())
            .put("window", JSONObject().put("history_generation", "r1").put("upper_bound", "u1").put("projection_version", "canonical-display-v1"))
            .put("raw_state", JSONObject().put("known", true).put("is_empty", true))
            .put("execution", JSONObject().put("state", "idle").put("execution_generation", JSONObject.NULL).put("inflight", JSONObject.NULL))
            .put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))

        val source = object : org.hermesmobile.app.data.ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun catalog() = JSONObject().put(
                "profiles",
                org.json.JSONArray().put(JSONObject().put("profile_ref", "p-sealed").put("label", "Sealed")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                .put("sessions", org.json.JSONArray())
                .put("has_more", false)
            override suspend fun history(ref: String, sessionId: String, cursor: String?) = fakePage(sessionId)
        }

        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val reads = org.hermesmobile.app.data.LocalProfileReads(scope, { pc }, source, pollIntervalMs = 60_000L)
        reads.enable()
        assertTrue(reads.openProfileTarget("p-sealed", "chat-a", "Chat A"))

        org.hermesmobile.app.ui.components.ExportGrantGate.updatePolicy(
            sessionUnlocked = true,
            sealedProfiles = setOf("p-sealed"),
            unlockedChatKeyId = "p-sealed|chat-a",
        )
        val tokA = org.hermesmobile.app.ui.components.ExportGrantGate.captureToken("p-sealed", "p-sealed|chat-a")
        org.junit.Assert.assertNotNull(tokA)

        // Switching to chat-b via real LocalProfileReads navigation synchronously revokes tokA BEFORE any Compose effect
        assertTrue(reads.openProfileTarget("p-sealed", "chat-b", "Chat B"))
        assertTrue(
            runCatching {
                org.hermesmobile.app.ui.components.ExportGrantGate.commitAuthorized(tokA!!) { "exported" }
            }.isFailure,
        )
        reads.reset()
    }

    // R11-01: VoiceAudioGuard stays active for playback when a cancelled capture does not call deactivate().
    @Test
    fun voiceAudioGuardPreservesNoisyPauseReceiverForActivePlayback() {
        val ctx = RuntimeEnvironment.getApplication()
        var pauseReason: String? = null
        val guard = org.hermesmobile.app.voice.VoiceAudioGuard(ctx) { reason -> pauseReason = reason }
        guard.activate()
        // Simulate playback holding audio guard; broadcast ACTION_AUDIO_BECOMING_NOISY must trigger auto-pause callback
        ctx.sendBroadcast(android.content.Intent(android.media.AudioManager.ACTION_AUDIO_BECOMING_NOISY))
        org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
        assertTrue("Expected noisy audio broadcast to trigger auto-pause", pauseReason != null)
        guard.deactivate()
    }

    // IND-01 + IND-02 + IND-03: Isolated sendVoiceTurn preserves draft/attachment, pre-POST cancel reverts to queued, checkPendingReceipt preserves new draft B.
    @Test
    fun ind01Ind02Ind03VoiceTurnOutboxCancelAndReceiptDraftPreservation() = runBlocking<Unit> {
        val pc = org.hermesmobile.app.data.ProfileReadAuthority("paired-ind", 1L)
        val owner = org.hermesmobile.app.data.MobileViewOwner("pc", "p1", 1L)
        val submitted = mutableListOf<Triple<String, String, List<String>>>()
        var holdCatalog = kotlinx.coroutines.CompletableDeferred<Unit>()
        var receiptStatus = "running"

        fun fakePage(id: String) = JSONObject()
            .put("schema_version", 1)
            .put("available", true)
            .put("session_id", id)
            .put("coverage", "owner-passive-display-window-v1")
            .put("authoritative_display", true)
            .put("atomic", false)
            .put("owner", JSONObject().put("instance_id", owner.instanceId).put("profile_id", owner.profileId).put("authority_epoch", owner.authorityEpoch))
            .put("pagination", JSONObject().put("limit", 15).put("returned", 0).put("source_returned", 0).put("has_older", false).put("older_cursor", JSONObject.NULL))
            .put("messages", org.json.JSONArray())
            .put("window", JSONObject().put("history_generation", "r1").put("upper_bound", "u1").put("projection_version", "canonical-display-v1"))
            .put("raw_state", JSONObject().put("known", true).put("is_empty", true))
            .put("execution", JSONObject().put("state", "idle").put("execution_generation", JSONObject.NULL).put("inflight", JSONObject.NULL))
            .put("stream", JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL))

        val outboxMem = mutableListOf<org.hermesmobile.app.data.ProfileQueuedItem>()
        val outboxStore = object : org.hermesmobile.app.data.ProfileOutboxPersistence {
            override fun load(): List<org.hermesmobile.app.data.ProfileQueuedItem> = outboxMem.toList()
            override fun save(items: List<org.hermesmobile.app.data.ProfileQueuedItem>) {
                outboxMem.clear(); outboxMem.addAll(items)
            }
        }
        val source = object : org.hermesmobile.app.data.ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog(): JSONObject {
                holdCatalog.await()
                return JSONObject().put("profiles", org.json.JSONArray().put(JSONObject().put("profile_ref", "p1").put("label", "Work")))
            }
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                .put("sessions", org.json.JSONArray()).put("has_more", false)
            override suspend fun history(ref: String, session: String, cursor: String?) = fakePage(session)
            override suspend fun submit(ref: String, session: String, submissionId: String, text: String): JSONObject {
                submitted += Triple(submissionId, text, emptyList())
                return JSONObject().put("submission_id", submissionId).put("status", "running")
            }
            override suspend fun submitWithAttachments(
                ref: String, session: String, submissionId: String, text: String, attachments: List<String>,
            ): JSONObject {
                submitted += Triple(submissionId, text, attachments)
                return JSONObject().put("submission_id", submissionId).put("status", "running")
            }
            override suspend fun receipt(ref: String, submissionId: String): JSONObject =
                JSONObject().put("submission_id", submissionId).put("status", receiptStatus)
        }

        holdCatalog.complete(Unit)
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val reads = org.hermesmobile.app.data.LocalProfileReads(
            scope = scope,
            authority = { pc },
            source = source,
            outboxPersistence = outboxStore,
            pollIntervalMs = 60_000L,
        )
        reads.enable()
        assertTrue(reads.openProfileTarget("p1", "c1", "Chat 1"))
        reads.updateDraft("Moja pisana wiadomość B")

        // IND-01: sendVoiceTurn sends ONLY voice text with empty attachments, preserving unsent draft B
        reads.sendVoiceTurn("Wypowiedź głosowa A", submissionIdOverride = "sub-voice-1")
        assertEquals(1, submitted.size)
        assertEquals("Wypowiedź głosowa A", submitted[0].second)
        assertTrue(submitted[0].third.isEmpty())
        assertEquals("Moja pisana wiadomość B", reads.state.chat?.draft)

        // IND-03: Manual checkPendingReceipt for sub-voice-1 preserves newly typed draft B on both running and terminal
        receiptStatus = "running"
        reads.checkPendingReceipt()
        assertEquals("Moja pisana wiadomość B", reads.state.chat?.draft)
        receiptStatus = "terminal"
        reads.checkPendingReceipt()
        assertEquals("Moja pisana wiadomość B", reads.state.chat?.draft)

        // IND-02: Cancelling sendCurrent before POST (while awaiting catalog) reverts outbox status from sending -> queued
        holdCatalog = kotlinx.coroutines.CompletableDeferred()
        reads.sendCurrent(submissionIdOverride = "sub-cancel-prepost")
        assertEquals("sending", outboxMem.single().status)
        reads.closeChat()
        assertEquals("queued", outboxMem.single().status)
        reads.reset()
    }

    // IND-09: AppUpdateContract.parseLatest throws explicit error on REMOTE_CHECK_FAILED instead of reporting UP_TO_DATE.
    @Test
    fun appUpdateContractReportsRemoteCheckFailedAsError() {
        val installed = org.hermesmobile.app.data.InstalledAppInfo("org.hermesmobile.app", 77L, "0.5.0", "a".repeat(64))
        val json = JSONObject().put("available", false).put("error", "REMOTE_CHECK_FAILED")
        val err = runCatching { org.hermesmobile.app.data.AppUpdateContract.parseLatest(json, installed) }.exceptionOrNull()
        assertTrue("Expected IllegalStateException on REMOTE_CHECK_FAILED", err is IllegalStateException)
    }
}
