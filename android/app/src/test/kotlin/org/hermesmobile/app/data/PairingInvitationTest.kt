package org.hermesmobile.app.data
import org.junit.Assert.*
import org.junit.Test
class PairingInvitationTest {
 private val pin = "sha256/" + java.util.Base64.getEncoder().encodeToString(ByteArray(32))
 private val code = "synthetic_invitation_01234567890123456789"
 @Test fun rejectsNestedInvitationRatherThanOverridingOuterBinding() {
  fun enc(s: String) = java.net.URLEncoder.encode(s, "UTF-8")
  val innerPin = "sha256/" + java.util.Base64.getEncoder().encodeToString(ByteArray(32) { 1 })
  val inner = "hermes-mobile://pair?endpoint=${enc("https://inner.example.ts.net")}&pin=${enc(innerPin)}&pair_token=$code"
  val outer = "hermes-mobile://pair?endpoint=${enc("https://outer.example.ts.net")}&pin=${enc(pin)}&pair_token=${enc(inner)}"
  reject { PairingInvitation.parse("", "", outer) }
 }
 @Test fun acceptsEncodedUri() {
  fun enc(s: String) = java.net.URLEncoder.encode(s, "UTF-8")
  val uri = "hermes-mobile://pair?endpoint=${enc("https://hermes-pc.example.ts.net:8443")}&pin=${enc(pin)}&pair_token=$code"
  assertEquals(code, PairingInvitation.parse("", "", uri).code)
 }
 @Test fun rejectsUnsafeOriginsPinsAndCodes() {
  val invalid = listOf(
   "http://hermes-pc.example.ts.net",
   "https://user@hermes-pc.example.ts.net",
   "https:///missing",
   "https://hermes-pc.example.ts.net/path",
   "https://hermes-pc.example.ts.net?q=secret",
   "https://hermes-pc.example.ts.net#fragment",
   "https://hermes-pc.example.ts.net:0",
   "https://*.ts.net",
   "https://evil.example.com",
   "https://192.168.1.5:8443",
  )
  invalid.forEach { host -> reject { PairingInvitation.parse(host, pin, code) } }
  for (p in listOf("", "sha1/abc", "sha256/not-base64", "sha256/" + "!".repeat(44))) reject { PairingInvitation.parse("https://hermes-pc.example.ts.net", p, code) }
  reject { PairingInvitation.parse("https://hermes-pc.example.ts.net", pin, "short") }
  reject { PairingInvitation.parse("", "", "hermes-mobile://evil?endpoint=x&pin=x&pair_token=x") }
  reject { PairingInvitation.parse("", "", "hermes-mobile://pair?endpoint=x&pin=x&pair_token=x&pin=y") }
 }
 private fun reject(block: () -> Unit) { try { block(); fail("Unsafe invitation accepted") } catch (_: IllegalArgumentException) {} }
 @Test fun acceptsExistingCliInvitation() {
   val invitation = PairingInvitation.parse("https://hermes-pc.example.ts.net:8443", pin, code)
   assertEquals(code, invitation.code)
   assertEquals("https://hermes-pc.example.ts.net:8443", invitation.endpoint)
   val ipInvite = PairingInvitation.parse("https://100.64.0.10:8443", pin, code)
   assertEquals("https://100.64.0.10:8443", ipInvite.endpoint)
 }
}
