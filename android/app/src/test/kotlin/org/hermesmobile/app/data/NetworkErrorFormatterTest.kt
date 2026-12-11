package org.hermesmobile.app.data

import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLHandshakeException
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NetworkErrorFormatterTest {
    @org.junit.Before fun usePolishForAssertions() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.PL
    }
    @org.junit.After fun restoreDefaultLanguage() {
        org.hermesmobile.app.ui.AppLanguageRegistry.current = org.hermesmobile.app.ui.AppLanguage.EN_UK
    }

    @Test fun formatsTimeoutAndConnectErrorsAsActionablePolishMessage() {
        val timeout = NetworkErrorFormatter.format(
            SocketTimeoutException("failed to connect to hermes-pc.example.ts.net/100.64.0.10 (port 8443) after 15000ms"),
        )
        assertTrue(timeout.contains("Hermes") && timeout.contains("Tailscale"))
        assertFalse(timeout.contains("15000ms"))
        assertFalse(timeout.contains("failed to connect"))

        val refused = NetworkErrorFormatter.format(ConnectException("Connection refused"))
        assertTrue(refused.contains("Hermes") && refused.contains("Tailscale"))
    }

    @Test fun formatsDnsTlsAndHttpErrorsCleanly() {
        assertTrue(NetworkErrorFormatter.format(UnknownHostException("hermes-pc.example.ts.net")).contains("Tailscale"))
        assertTrue(NetworkErrorFormatter.format(SSLHandshakeException("pin mismatch")).contains("TLS"))
        assertTrue(NetworkErrorFormatter.format(HttpFailure(401)).contains("Token"))
        assertTrue(NetworkErrorFormatter.format(HttpFailure(403)).contains("uprawnień"))
        assertTrue(NetworkErrorFormatter.format(HttpFailure(503)).contains("Hermes Desktop"))
        assertTrue(NetworkErrorFormatter.format(HttpFailure(500)).contains("HTTP 500"))
    }

    @Test fun preservesLocalContractValidationMessages() {
        val msg = NetworkErrorFormatter.format(
            IllegalStateException("Niezgodny certyfikat podpisu w manifeście OTA — aktualizacja odrzucona"),
        )
        assertTrue(msg.contains("certyfikat podpisu"))

        val genericIo = NetworkErrorFormatter.format(IOException("broken pipe"))
        assertTrue(genericIo.contains("Tailscale"))
    }

    @Test fun redactedDiagnosticReportStripsPrivateIdentifiersAndPreservesSummary() {
        ClientDiagnostics.clear()
        val syntheticHost = "demo-pc.example.ts.net"
        val syntheticTsIp = "100.64.0.99"
        val syntheticSid = "S-1-5-" + "21-111-222-333-1001"
        val raw = "Failed to reach $syntheticHost ($syntheticTsIp / 192.168.0.15) " +
            "pin sha256/ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 Bearer super-secret-tok-123 " +
            "C:\\Users\\alice\\data /home/bob/work $syntheticSid"
        val clean = ClientDiagnostics.redactSupportText(raw)
        listOf(
            syntheticHost,
            syntheticTsIp,
            "192.168.0.15",
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ123456",
            "super-secret-tok-123",
            "alice",
            "bob",
            "222-333",
        ).forEach { secret ->
            assertFalse("Leaked $secret in $clean", clean.contains(secret))
        }
        ClientDiagnostics.recordDiagnostic(
            FormattedDiagnostic(
                category = ErrorCategory.TAILSCALE_OR_PC_UNREACHABLE,
                message = raw,
                correlationId = "cid-test-1",
            ),
        )
        val report = ClientDiagnostics.buildRedactedReport(
            appVersionName = "1.0.0",
            appVersionCode = 51L,
            androidRelease = "15",
            androidSdkInt = 35,
            paired = true,
            multiProfileEnabled = true,
            writesEnabled = true,
            sttProvider = "local",
            ttsProvider = "local",
            queuedCount = 2,
        )
        assertTrue(report.contains("1.0.0"))
        assertTrue(report.contains("51"))
        assertTrue(report.contains("TAILSCALE_OR_PC_UNREACHABLE"))
        assertTrue(report.contains("cid-test-1"))
        assertTrue(report.contains("outbox_queued=`2`"))
        assertFalse(report.contains(syntheticHost))
        assertFalse(report.contains("super-secret-tok-123"))
        ClientDiagnostics.clear()
    }
}
