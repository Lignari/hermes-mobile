package org.hermesmobile.app.data
import org.junit.Test
import org.junit.Assert.*
class GatewayTest {
 private val testPin = "sha256/" + "A".repeat(43) + "="
 @Test fun protocolTwoOnOrdinaryRequests() { val r = Gateway("https://fixture.invalid", "fixture", testPin).ordinaryRequest("/sessions").build(); assertEquals("2", r.header("X-Hermes-Mobile-Protocol")); assertEquals("Bearer fixture", r.header("Authorization")) }
 @Test fun refusesCleartextProductionEndpoint() { assertThrows(IllegalArgumentException::class.java) { Gateway("http://example.com", "token", testPin) } }
 @Test fun refusesCredentialsInUrl() { assertThrows(IllegalArgumentException::class.java) { Gateway("https://user:pass@example.com", "token", testPin) } }
 @Test fun refusesBlankOrMalformedCertificatePin() {
  assertThrows(IllegalArgumentException::class.java) { Gateway("https://fixture.invalid", "token", "") }
  assertThrows(IllegalArgumentException::class.java) { Gateway("https://fixture.invalid", "token", "sha256/short") }
  assertThrows(IllegalArgumentException::class.java) { Gateway("https://fixture.invalid", "token", "sha1/" + "A".repeat(43) + "=") }
 }
}
