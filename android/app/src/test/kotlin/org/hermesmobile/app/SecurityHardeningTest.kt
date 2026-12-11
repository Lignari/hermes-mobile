package org.hermesmobile.app

import java.io.File
import org.hermesmobile.app.data.Gateway
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/** OWASP MASVS security invariants for manifest, network security config, R8 rules, and Gateway TLS pinning. */
class SecurityHardeningTest {
    private fun appDir(): File {
        val cwd = File(System.getProperty("user.dir") ?: ".")
        return when {
            File(cwd, "src/main/AndroidManifest.xml").isFile -> cwd
            File(cwd, "app/src/main/AndroidManifest.xml").isFile -> File(cwd, "app")
            File(cwd, "android/app/src/main/AndroidManifest.xml").isFile -> File(cwd, "android/app")
            else -> error("Unable to locate android/app directory from ${cwd.absolutePath}")
        }
    }

    @Test fun manifestEnforcesBackupOffCleartextOffAndSingleExportedActivity() {
        val manifest = File(appDir(), "src/main/AndroidManifest.xml").readText()
        assertTrue(manifest.contains("""android:allowBackup="false""""))
        assertTrue(manifest.contains("""android:usesCleartextTraffic="false""""))
        assertTrue(manifest.contains("""android:networkSecurityConfig="@xml/network_security_config""""))
        assertTrue(manifest.contains("""android:dataExtractionRules="@xml/data_extraction_rules""""))
        // Only MainActivity should be exported="true"; services, providers, and receivers must stay exported="false".
        val exportedTrueCount = Regex("""android:exported="true"""").findAll(manifest).count()
        assertTrue("Expected exactly 1 exported component (MainActivity), found $exportedTrueCount", exportedTrueCount == 1)
    }

    @Test fun networkSecurityConfigForbidsCleartextAndUserCAs() {
        val nsc = File(appDir(), "src/main/res/xml/network_security_config.xml").readText()
        assertTrue(nsc.contains("""cleartextTrafficPermitted="false""""))
        assertTrue(nsc.contains("""<certificates src="system" />"""))
        assertFalse("Must never trust user-installed MITM proxy CAs", nsc.contains("""src="user""""))
    }

    @Test fun proguardStripsDebugAndInfoLogs() {
        val rules = File(appDir(), "proguard-rules.pro").readText()
        assertTrue(rules.contains("assumenosideeffects class android.util.Log"))
        assertTrue(rules.contains("d(...)"))
        assertTrue(rules.contains("v(...)"))
    }

    @Test fun gatewayRejectsCleartextUserinfoQueryAndMalformedPins() {
        val validPin = "sha256/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
        for (badUrl in listOf(
            "http://hermes-pc.example.ts.net:8443",
            "https://user:pass@hermes-pc.example.ts.net:8443",
            "https://hermes-pc.example.ts.net:8443?foo=bar",
            "https://hermes-pc.example.ts.net:8443#frag",
        )) {
            try {
                Gateway(badUrl, "tok", validPin)
                fail("Gateway must reject unsafe URL: $badUrl")
            } catch (_: IllegalArgumentException) {
                // expected
            }
        }
        for (badPin in listOf("", "sha256/not-base64", "md5/AAAA", "AAAA")) {
            try {
                Gateway("https://hermes-pc.example.ts.net:8443", "tok", badPin)
                fail("Gateway must reject invalid certificate pin: $badPin")
            } catch (_: IllegalArgumentException) {
                // expected
            }
        }
    }
}
