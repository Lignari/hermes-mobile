package org.hermesmobile.app.data

import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

/** Consume the exported HTTP bodies from the normal HM-7.02 Python gateway's synthetic test. */
class ProfileProducedContractTest {
    @Test fun capturedBridgeCatalogInventoryAndViewReachTheActualAndroidReadModel() = runBlocking {
        val raw = checkNotNull(javaClass.getResourceAsStream("/hm7-profiles-http.json"))
            .bufferedReader(Charsets.UTF_8).use { it.readText() }
        val examples = JSONArray(raw).objects()
        val prefix = "/mobile/v1"
        val header = "X-Hermes-Profile-Ref"
        val caps = examples.filter { it.opt("target") == "$prefix/capabilities" }
        val supported = caps.last().getJSONObject("body")
        assertTrue(MobileProtocol.supported(supported))
        assertTrue(supported.opt("local_profiles_v1") == true)
        val catalogs = examples.filter { it.opt("target") == "$prefix/profiles" && it.getInt("status") == 200 }
        assertEquals(2, catalogs.size)
        assertEquals(setOf(401, 403), examples.filter { it.opt("target") == "$prefix/profiles" && it.getInt("status") != 200 }
            .map { it.getInt("status") }.toSet())
        val calls = mutableListOf<Pair<String, String>>()
        fun response(ref: String, path: String): JSONObject {
            calls += ref to path
            val hits = examples.filter { it.opt("method") == "GET" && it.opt("target") == path && it.getJSONObject("headers").opt(header) == ref }
            assertTrue(hits.isNotEmpty())
            assertTrue(hits.all { it.getInt("status") == 200 && it.opt("cache_control") == "no-store" })
            val result = hits.first().getJSONObject("body")
            assertTrue(hits.all { result.toString() == it.getJSONObject("body").toString() })
            return result
        }
        var cAdded = false
        val gateway = Gateway("https://fixture.invalid", "synthetic", "sha256/" + "A".repeat(43) + "=")
        val reads = LocalProfileReads(this, { ProfileReadAuthority("fixture-pairing", 1) }, object : ProfileReadSource {
            override suspend fun supported() = MobileProtocol.supported(supported) && supported.opt("local_profiles_v1") == true
            override suspend fun catalog() = catalogs[if (cAdded) 1 else 0].getJSONObject("body")
            override suspend fun inventory(ref: String, cursor: String?): JSONObject {
                assertNull(cursor)
                return response(ref, "$prefix/sessions")
            }
            override suspend fun history(ref: String, session: String, cursor: String?): JSONObject {
                val request = gateway.profileViewRequest(ref, session, cursor)
                val path = request.url.encodedPath + "?" + request.url.encodedQuery
                return response(checkNotNull(request.header(header)), path)
            }
        })
        suspend fun listIdle() = withTimeout(2_000) { while (reads.state.loading) yield() }
        reads.enable(); reads.refresh(); listIdle()
        assertEquals(listOf("Profil A", "Profil B"), reads.state.catalog.map { it.label })
        assertEquals(1, reads.state.rows.map { it.key.sessionId }.distinct().size)
        assertEquals(2, reads.state.rows.map { it.key }.distinct().size)
        assertEquals(listOf("Ten sam tytuł", "Ten sam tytuł"), reads.state.rows.map { it.metadata.optString("title") })
        assertEquals(2, calls.size)
        suspend fun open(label: String) {
            val ref = reads.state.catalog.single { it.label == label }.ref
            assertTrue(reads.open(reads.state.rows.single { it.key.profileRef == ref }.key))
            withTimeout(2_000) { while (reads.state.chat?.loading == true) yield() }
            val chat = checkNotNull(reads.state.chat)
            assertEquals(ref, chat.key.profileRef)
            assertEquals("fixture-pc", chat.owner?.instanceId)
            assertEquals("synthetic text for $ref", chat.window!!.rows.single().getString("text"))
        }
        open("Profil A"); open("Profil B"); open("Profil A")
        cAdded = true; reads.refresh(); listIdle()
        assertEquals(listOf("Profil A", "Profil B", "Profil C"), reads.state.catalog.map { it.label })
        assertTrue(calls.none { it.first == "lp_fixture-C" && it.second.contains("/view") })
        open("Profil C")
    }
}
