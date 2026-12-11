package org.hermesmobile.app.data

class PairingInvitation private constructor(val endpoint: String, val pin: String, val code: String) {
    companion object {
        fun parse(endpoint: String, pin: String, code: String): PairingInvitation {
            if (code.startsWith("hermes-mobile:")) {
                val uri = java.net.URI(code)
                require(uri.scheme == "hermes-mobile" && uri.host == "pair" && uri.rawUserInfo == null && uri.port == -1 && uri.rawFragment == null && uri.rawPath.isNullOrEmpty())
                val entries = (uri.rawQuery ?: "").split('&').map {
                    val parts = it.split('=', limit = 2)
                    require(parts.size == 2)
                    java.net.URLDecoder.decode(parts[0], "UTF-8") to java.net.URLDecoder.decode(parts[1], "UTF-8")
                }
                require(entries.size == 3 && entries.map { it.first }.toSet() == setOf("endpoint", "pin", "pair_token"))
                val values = entries.toMap()
                return literal(values.getValue("endpoint"), values.getValue("pin"), values.getValue("pair_token"))
            }
            return literal(endpoint, pin, code)
        }

        private val TS_DNS_RE = Regex("^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+ts\\.net$")

        private val CANONICAL_OCTET_RE = Regex("^(?:0|[1-9][0-9]{0,2})$")

        private fun isTailscaleHost(host: String): Boolean {
            val lower = host.lowercase()
            if (TS_DNS_RE.matches(lower)) return true
            val parts = lower.split('.')
            if (parts.size == 4) {
                if (!parts.all { CANONICAL_OCTET_RE.matches(it) }) return false
                val octets = parts.map { it.toIntOrNull() ?: return false }
                if (octets.all { it in 0..255 } && octets[0] == 100 && octets[1] in 64..127) {
                    return true
                }
            }
            return false
        }

        private fun literal(endpoint: String, pin: String, code: String): PairingInvitation {
            val root = java.net.URI(endpoint)
            require(
                root.scheme == "https" &&
                    !root.host.isNullOrBlank() &&
                    root.rawUserInfo == null &&
                    root.rawQuery == null &&
                    root.rawFragment == null &&
                    root.rawPath in listOf("", "/") &&
                    root.port in -1..65535 &&
                    root.port != 0 &&
                    !root.host.contains('*') &&
                    isTailscaleHost(root.host),
            ) { "Wymagany adres HTTPS Tailscale (*.ts.net lub 100.64.0.0/10) bez loginu, ścieżki i parametrów" }
            require(pin.startsWith("sha256/") && pin.length == 51 && java.util.Base64.getDecoder().decode(pin.removePrefix("sha256/")).size == 32) { "Wymagany pin sha256/… z zaufanego PC" }
            require(code.matches(Regex("[A-Za-z0-9_-]{32,256}"))) { "Nieprawidłowy kod zaproszenia" }
            return PairingInvitation(endpoint.trimEnd('/'), pin, code)
        }
    }
}
