package org.hermesmobile.app.ui

import android.graphics.Bitmap
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.hermesmobile.app.MobilePush
import org.hermesmobile.app.NetworkTransitionFilter
import org.hermesmobile.app.data.Gateway
import org.hermesmobile.app.data.LocalProfileReads
import org.hermesmobile.app.data.LocalStore
import org.hermesmobile.app.data.MobileRepository
import org.hermesmobile.app.data.ProfileConversationKey
import org.hermesmobile.app.data.ProfileHttpBridge
import org.hermesmobile.app.data.ProfileReadAuthority
import org.hermesmobile.app.data.ProfileReadSource
import org.hermesmobile.app.data.TrustedDevice
import org.hermesmobile.app.data.ViewReadBudget
import org.hermesmobile.app.data.WakeCredentials
import org.hermesmobile.app.data.WakeTokenPersistence
import org.hermesmobile.app.ui.components.ReplyBitmapCache
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk = [35], application = android.app.Application::class)
class TripReliabilityHardeningTest {

    @Test
    fun profileHttpBridgeDoesNotThrowWhenTokenRotatesMidFlight() = runTest {
        val auth = ProfileReadAuthority("bind-1", 1L)
        var currentToken = "tok-old"
        val pin = "sha256/" + java.util.Base64.getEncoder().encodeToString(ByteArray(32) { 7 })
        val bridge = ProfileHttpBridge(
            endpointProvider = { "https://pc.example.ts.net:8443" },
            pinProvider = { pin },
            tokenProvider = { currentToken },
            pairedProvider = { true },
            hasTrustedDevice = { false },
            trustedDeviceProvider = { error("unused") },
            profileReadAuthority = { auth },
            profileReadsEnabled = { true },
            ensureProfileAuth = { _ -> },
            gatewayFactory = { base, tok, cert ->
                object : Gateway(base, tok, cert) {
                    override fun profileControl(path: String, budget: ViewReadBudget): JSONObject {
                        // Simulate concurrent token rotation while HTTP request is already in flight.
                        currentToken = "tok-new"
                        return JSONObject().put("profiles", JSONArray())
                    }
                }
            },
        )
        val res = bridge.catalog()
        assertNotNull(res.optJSONArray("profiles"))
    }

    @Test
    fun mobilePushReconnectWaitHonorsRetryAfterAndEscalatesWhileDelayStaysDeterministic() {
        assertEquals(3_000L, MobilePush.reconnectDelayMs(-1, 0))
        assertEquals(60_000L, MobilePush.reconnectDelayMs(-1, 10))
        assertNull(MobilePush.reconnectWaitMs(4401, 0))
        assertNull(MobilePush.reconnectWaitMs(401, 0))
        assertNull(MobilePush.reconnectWaitMs(403, 0))
        assertNull(MobilePush.reconnectWaitMs(4410, 0))

        // Retry-After overrides shorter jittered backoff.
        val rateLimited = MobilePush.reconnectWaitMs(429, 0, retryAfterSeconds = 45L, randomUnit = 0.5)
        assertEquals(45_000L, rateLimited)

        // Prolonged PC outage escalates to 5-minute cap (+/- 20% jitter).
        val escalated = MobilePush.reconnectWaitMs(-1, 10, retryAfterSeconds = null, randomUnit = 0.5)
        assertEquals(300_000L, escalated)
    }

    private fun validHistoryPayload(session: String): JSONObject = JSONObject()
        .put("schema_version", 1)
        .put("available", true)
        .put("session_id", session)
        .put("coverage", "owner-passive-display-window-v1")
        .put("authoritative_display", true)
        .put("atomic", false)
        .put(
            "owner",
            JSONObject()
                .put("instance_id", "test")
                .put("profile_id", "p1")
                .put("authority_epoch", 1),
        )
        .put(
            "pagination",
            JSONObject()
                .put("limit", 15)
                .put("returned", 1)
                .put("source_returned", 1)
                .put("has_older", false)
                .put("older_cursor", JSONObject.NULL),
        )
        .put("messages", JSONArray().put(JSONObject().put("row_id", "m1").put("role", "assistant").put("text", "Hi")))
        .put(
            "window",
            JSONObject()
                .put("history_generation", "rev")
                .put("upper_bound", "upper")
                .put("projection_version", "canonical-display-v1")
                .put("visible_head", "head"),
        )
        .put(
            "execution",
            JSONObject().put("state", "idle").put("execution_generation", 1).put("inflight", JSONObject.NULL),
        )
        .put(
            "stream",
            JSONObject().put("replay_epoch", JSONObject.NULL).put("last_sequence", JSONObject.NULL),
        )

    @Test
    fun clearLiveVoiceDraftOnlyClearsLiveVoiceDraftsAndPreservesManualDrafts() = runTest {
        val auth = ProfileReadAuthority("bind-voice", 1L)
        val key = ProfileConversationKey(auth, "default", "s1")
        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = JSONObject().put(
                "profiles",
                JSONArray().put(JSONObject().put("profile_ref", "default").put("label", "Default")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                .put("sessions", JSONArray().put(JSONObject().put("session_id", "s1").put("title", "Chat")))
                .put("has_more", false).put("complete", true).put("pagination_available", false)
                .put("coverage", "complete").put("next_cursor", JSONObject.NULL)
            override suspend fun history(ref: String, session: String, cursor: String?) =
                validHistoryPayload(session)
            override suspend fun voiceUpload(
                ref: String,
                sessionId: String,
                voiceId: String,
                wav: ByteArray,
                expectedProvider: String?,
            ) = JSONObject().put("status", "ready").put("text", "hello world").put("provider", "local")
        }
        val reads = LocalProfileReads(
            scope = this,
            authority = { auth },
            source = source,
            enableLiveLoop = false,
        )
        reads.enable()
        reads.refresh()
        advanceUntilIdle()
        assertTrue(reads.open(key))
        advanceUntilIdle()

        val validWav = ByteArray(48).also { w ->
            "RIFF".toByteArray().copyInto(w, 0)
            "WAVE".toByteArray().copyInto(w, 8)
        }
        // 1. Live-voice draft is tagged fromLiveVoice=true and cleared by clearLiveVoiceDraft().
        reads.transcribeProfileAudio(validWav, autoSend = false, isLiveVoice = true)
        advanceUntilIdle()
        assertEquals("ready", reads.state.chat?.voiceDraft?.status)
        assertTrue(reads.state.chat?.voiceDraft?.fromLiveVoice == true)
        reads.clearLiveVoiceDraft()
        assertNull(reads.state.chat?.voiceDraft)

        // 2. Manual voice note draft is tagged fromLiveVoice=false and preserved by clearLiveVoiceDraft().
        reads.transcribeProfileAudio(validWav, autoSend = false, isLiveVoice = false)
        advanceUntilIdle()
        assertEquals("ready", reads.state.chat?.voiceDraft?.status)
        assertFalse(reads.state.chat?.voiceDraft?.fromLiveVoice == true)
        reads.clearLiveVoiceDraft()
        assertNotNull(reads.state.chat?.voiceDraft)
        assertEquals("hello world", reads.state.chat?.voiceDraft?.text)
    }

    @Test
    fun replyBitmapCacheRespectsByteBudgetAndGenerationClear() {
        ReplyBitmapCache.clear()
        val gen1 = ReplyBitmapCache.currentGeneration()
        assertTrue(ReplyBitmapCache.maxBudgetBytes in (8 * 1024 * 1024)..(32 * 1024 * 1024))
        val bmp = Bitmap.createBitmap(64, 64, Bitmap.Config.ARGB_8888)
        ReplyBitmapCache.putIfGeneration(gen1, "k1", bmp)
        assertNotNull(ReplyBitmapCache.get("k1"))
        assertTrue(ReplyBitmapCache.sizeBytes() > 0)
        ReplyBitmapCache.clear()
        assertNull(ReplyBitmapCache.get("k1"))
        assertTrue(ReplyBitmapCache.currentGeneration() > gen1)
        // Stale generation write is ignored.
        ReplyBitmapCache.putIfGeneration(gen1, "k1", bmp)
        assertNull(ReplyBitmapCache.get("k1"))
    }

    @Test
    fun loadOperationGroupHandlesArchivedNotFoundErrorsAndPaginationOffset() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val scope = TestScope(dispatcher)
        val auth = ProfileReadAuthority("bind-ops", 1L)
        val owner = JSONObject().put("profile_id", "p1").put("profile_name", "Default")
        var mode = "archived"
        val seenOffsets = mutableListOf<Int>()
        val source = object : ProfileReadSource {
            override suspend fun supported() = true
            override suspend fun writesSupported() = true
            override suspend fun catalog() = JSONObject().put(
                "profiles",
                JSONArray().put(JSONObject().put("profile_ref", "default").put("label", "Default")),
            )
            override suspend fun inventory(ref: String, cursor: String?) = JSONObject()
                .put("sessions", JSONArray().put(JSONObject().put("session_id", "s1").put("title", "Chat")))
                .put("has_more", false).put("complete", true).put("pagination_available", false)
                .put("coverage", "complete").put("next_cursor", JSONObject.NULL)
            override suspend fun history(ref: String, session: String, cursor: String?) = JSONObject()
                .put("owner", owner)
                .put("messages", JSONArray())
                .put("has_more", false)
                .put("next_cursor", JSONObject.NULL)
                .put("upper_bound", "0")
                .put("revision", 1)
            override suspend fun sessionOperations(
                ref: String,
                sessionId: String,
                fromRowId: String,
                toRowId: String,
                offset: Int,
                limit: Int,
            ): JSONObject {
                seenOffsets += offset
                return when (mode) {
                    "archived" -> JSONObject()
                        .put("operations", JSONArray())
                        .put("total", 0)
                        .put("has_more", false)
                        .put("not_found", true)
                    "page1" -> JSONObject()
                        .put(
                            "operations",
                            JSONArray()
                                .put(JSONObject().put("tool", "terminal").put("status", "completed"))
                                .put(JSONObject().put("tool", "").put("status", "completed")), // filtered out
                        )
                        .put("total", 3)
                        .put("has_more", true)
                    "error" -> throw java.io.IOException("network drop")
                    else -> JSONObject()
                        .put("operations", JSONArray().put(JSONObject().put("tool", "read_file").put("status", "completed")))
                        .put("total", 3)
                        .put("has_more", false)
                }
            }
        }
        val reads = LocalProfileReads(
            scope = scope,
            authority = { auth },
            source = source,
            enableLiveLoop = false,
        )
        reads.enable()
        reads.openProfileTarget("default", "s1", "Chat")
        advanceUntilIdle()

        // 1. Archived / compacted range sets loadedOnce=true, notFound=true, loading=false.
        reads.loadOperationGroup("g-archived", "10", "20", append = false)
        advanceUntilIdle()
        val archivedState = reads.state.chat?.operationGroups?.get("g-archived")
        assertNotNull(archivedState)
        assertTrue(archivedState!!.loadedOnce)
        assertTrue(archivedState.notFound)
        assertFalse(archivedState.loading)
        assertTrue(archivedState.steps.isEmpty())

        // 2. Pagination advances nextOffset by raw returned count (2), not filtered count (1).
        mode = "page1"
        reads.loadOperationGroup("g-paged", "30", "40", append = false)
        advanceUntilIdle()
        val p1 = reads.state.chat?.operationGroups?.get("g-paged")!!
        assertEquals(1, p1.steps.size)
        assertEquals(2, p1.nextOffset)
        assertTrue(p1.hasMore)

        // 3. Error on append clears loading=false and preserves existing steps + error text.
        mode = "error"
        reads.loadOperationGroup("g-paged", "30", "40", append = true)
        advanceUntilIdle()
        val pErr = reads.state.chat?.operationGroups?.get("g-paged")!!
        assertFalse(pErr.loading)
        assertEquals(1, pErr.steps.size)
        assertNotNull(pErr.error)
        assertEquals(listOf(0, 0, 2), seenOffsets)
    }

    @Test
    fun networkTransitionFilterIgnoresRssiJitterAndWakesOnRealHandoff() {
        val filter = NetworkTransitionFilter(minResetIntervalMs = 10_000L)

        // Initial online transition wakes and resets backoff.
        val first = filter.onCapabilitiesChanged(handle = 100L, nowHasInternet = true, mask = 2, nowMs = 1_000L)
        assertTrue(first.shouldWake)
        assertTrue(first.shouldResetBackoff)

        // 50 consecutive 5G/LTE RSSI or bandwidth capability updates on the SAME handle/transport must be silent.
        for (i in 1..50) {
            val jitter = filter.onCapabilitiesChanged(handle = 100L, nowHasInternet = true, mask = 2, nowMs = 1_000L + i * 2_000L)
            assertFalse("RSSI jitter #$i must not wake backoff", jitter.shouldWake)
            assertFalse("RSSI jitter #$i must not reset backoff", jitter.shouldResetBackoff)
        }

        // Real Wi-Fi <-> Cellular transport handoff wakes & resets backoff (after >=10s throttle).
        val handoff = filter.onCapabilitiesChanged(handle = 100L, nowHasInternet = true, mask = 1, nowMs = 120_000L)
        assertTrue(handoff.shouldWake)
        assertTrue(handoff.shouldResetBackoff)

        // Rapid second handoff within 10s wakes for fresh socket but throttles backoff reset.
        val rapid = filter.onCapabilitiesChanged(handle = 200L, nowHasInternet = true, mask = 2, nowMs = 122_000L)
        assertTrue(rapid.shouldWake)
        assertFalse(rapid.shouldResetBackoff)

        // Real offline -> online transition wakes and resets once throttle elapsed.
        val lost = filter.onLost()
        assertTrue(lost.shouldWake)
        assertFalse(lost.shouldResetBackoff)
        val restored = filter.onAvailable(handle = 300L, nowMs = 135_000L)
        assertTrue(restored.shouldWake)
        assertTrue(restored.shouldResetBackoff)
    }

    @Test
    fun wakeTokenProactiveRenewalTriggersUnder15DaysAndSkipsWhenFresh() = runTest {
        val pin = "sha256/" + java.util.Base64.getEncoder().encodeToString(ByteArray(32) { 9 })
        val ep = "https://pc.example.ts.net:8443"
        val savedJson = JSONObject()
            .put("endpoint", ep)
            .put("pin", pin)
            .put("token", "tok-live-1")
            .put("refresh_token", "ref-live-1")
        val localStore = object : LocalStore {
            override fun load(): JSONObject = JSONObject(savedJson.toString())
            override fun save(data: JSONObject) = Unit
            override fun clear() = Unit
        }
        var storedWake: WakeCredentials? = null
        val wakeStore = object : WakeTokenPersistence {
            override fun load(): WakeCredentials? = storedWake
            override fun save(creds: WakeCredentials) { storedWake = creds }
            override fun clear() { storedWake = null }
        }
        var wakePosts = 0
        val testDispatcher = StandardTestDispatcher(testScheduler)
        val repo = MobileRepository(
            store = localStore,
            dispatcher = testDispatcher,
            wakeStore = wakeStore,
            gatewayFactory = { base, tok, cert ->
                object : Gateway(base, tok, cert) {
                    override fun call(path: String, body: JSONObject?, method: String): JSONObject {
                        if (path == "/device-auth/wake-token" && method == "POST") {
                            wakePosts++
                            return JSONObject()
                                .put("wake_token", "wk1_renewed_token_$wakePosts")
                                .put("expires_in", 30L * 86_400L)
                        }
                        return JSONObject()
                    }
                }
            },
        )
        val binding = repo.bindingFingerprint()
        val now = System.currentTimeMillis()

        // 1. Fresh token (25 days remaining) -> must NOT hit /device-auth/wake-token.
        storedWake = WakeCredentials(ep, pin, "wk1_fresh_token", binding, expiresAtMs = now + 25L * 86_400_000L)
        repo.ensureWakeTokenSynced()
        advanceUntilIdle()
        assertEquals(0, wakePosts)
        assertEquals("wk1_fresh_token", storedWake?.wakeToken)

        // 2. Expiring token (7 days remaining, under 15-day threshold) -> MUST proactively renew.
        storedWake = WakeCredentials(ep, pin, "wk1_expiring_token", binding, expiresAtMs = now + 7L * 86_400_000L)
        repo.ensureWakeTokenSynced()
        advanceUntilIdle()
        assertEquals(1, wakePosts)
        assertEquals("wk1_renewed_token_1", storedWake?.wakeToken)
        assertTrue((storedWake?.expiresAtMs ?: 0L) > now + 25L * 86_400_000L)
    }
}
