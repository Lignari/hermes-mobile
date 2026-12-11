package org.hermesmobile.app.data

object PairingIntent {
    /** Pure, bounded and fail-closed. Never retain raw input or expose parser errors. */
    fun prefill(action: String?, uri: String?, blocked: Boolean): PairingInvitation? {
        if (blocked || action != "android.intent.action.VIEW" || uri == null ||
            uri.length > 8192 || !uri.startsWith("hermes-mobile://pair?")) return null
        return try {
            PairingInvitation.parse("", "", uri)
        } catch (_: Exception) {
            null
        }
    }
}
