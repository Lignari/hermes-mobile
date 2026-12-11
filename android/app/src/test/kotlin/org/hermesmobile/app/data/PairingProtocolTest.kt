package org.hermesmobile.app.data
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
class PairingProtocolTest {
 private val id = "12345678-1234-1234-1234-123456789abc"
 private fun response(status: String) = JSONObject().put("pairing_id", id).put("status", status)
 private fun approved() = response("approved").put("access_token", "synthetic-access").put("refresh_token", "synthetic-refresh").put("token_type", "Bearer").put("expires_in", 900)
 private fun rejected(block: () -> Unit) { try { block(); fail("Should reject") } catch (_: IllegalArgumentException) {} }
 @Test fun acceptsActualAsgiPairingLifecycle() {
  val project = generateSequence(java.io.File(requireNotNull(System.getProperty("user.dir")))) { it.parentFile }
      .first { java.io.File(it, "bridge/src/hermes_mobile_bridge/store.py").isFile &&
          java.io.File(it, "contracts/fixtures/pairing-roundtrip.json").isFile }
  val fixture = JSONObject(java.io.File(project, "contracts/fixtures/pairing-roundtrip.json").readText(Charsets.UTF_8))
  assertTrue(fixture.getBoolean("synthetic_authority_fixture_not_production"))
  assertTrue(fixture.getBoolean("credentials_replaced_with_obvious_test_values"))
  val protocol = PairingProtocol()
  val fixtureId = protocol.start(fixture.getJSONObject("started"))
  assertEquals("pending", protocol.accept(fixtureId, fixture.getJSONObject("waiting")) { fail("Pending cannot save credentials") })
  var saves = 0
  assertEquals("approved", protocol.accept(fixtureId, fixture.getJSONObject("approved")) {
   saves++
   assertEquals("synthetic-refresh", it.getString("refresh_token"))
  })
  assertEquals(1, saves)
 }
 @Test fun pendingAndTerminalNeverSave() {
  val p = PairingProtocol()
  assertEquals(id, p.start(response("pending")))
  for (s in listOf("pending", "expired", "denied", "revoked")) assertEquals(s, p.accept(id, response(s)) { fail("No credentials") })
 }
 @Test fun approvedSavesOnceComplete() {
  var saves = 0
  assertEquals("approved", PairingProtocol().accept(id, approved()) { saves++; assertEquals("synthetic-refresh", it.getString("refresh_token")) })
  assertEquals(1, saves)
 }
 @Test fun mismatchOrPartialNeverSave() {
  val p = PairingProtocol()
  val cases = listOf(approved().put("pairing_id", "other"), approved().apply { remove("refresh_token") }, approved().put("token_type", "Basic"), approved().put("expires_in", 0), response("pending").put("access_token", "secret"), approved().put("status", "unrecognized"))
  cases.forEach { r -> rejected { p.accept(id, r) { fail("Partial save") } } }
 }
 @Test fun saveFailureIsNotApproval() {
  try { PairingProtocol().accept(id, approved()) { throw java.io.IOException("synthetic storage failure") }; fail() } catch (_: java.io.IOException) {}
 }
}
