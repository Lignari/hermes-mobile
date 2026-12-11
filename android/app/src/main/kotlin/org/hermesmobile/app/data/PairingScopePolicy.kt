package org.hermesmobile.app.data

import org.json.JSONArray
import org.json.JSONObject

class PairingScopeDenied : IllegalStateException(
    "Zmiana bramy z lokalnymi danymi zablokowana. Dane i kolejka pozostają zachowane."
)

/** Deferred-delivery consent belongs to an explicit endpoint AND TLS pin. */
object PairingScopePolicy {
    private fun sameBinding(saved: JSONObject, endpoint: String, pin: String): Boolean {
        val old = runCatching {
            PairingInvitation.parse(saved.optString("endpoint"), saved.optString("pin"), "x".repeat(32))
        }.getOrNull() ?: return false
        return old.endpoint == endpoint.trimEnd('/') && old.pin == pin
    }

    private fun hasData(saved: JSONObject): Boolean = saved.keys().asSequence().any { key ->
        when {
            key == "selected" -> saved.optString(key).isNotEmpty()
            key == "drafts" -> saved.optJSONObject(key)?.let { drafts ->
                drafts.keys().asSequence().any { drafts.optString(it).isNotEmpty() }
            } ?: saved.has(key)
            key.startsWith("staged:") -> saved.optJSONArray(key)?.length()?.let { it > 0 } ?: true
            key in setOf("sessions", "outbox", "attachments", "requests", ProfileOutboxJson.STORE_KEY) -> {
                val value = saved.opt(key)
                value != null && (value !is JSONArray || value.length() != 0)
            }
            key == "snapshot" || key.startsWith("snapshot:") || key.startsWith("cached_at:") -> true
            else -> false
        }
    }

    fun checkAllowed(saved: JSONObject, endpoint: String, pin: String, liveHasData: Boolean = false) {
        if (!sameBinding(saved, endpoint, pin) && (liveHasData || hasData(saved))) throw PairingScopeDenied()
    }

    fun candidate(saved: JSONObject, endpoint: String, pin: String, access: String,
                  refresh: String, liveHasData: Boolean = false): JSONObject {
        checkAllowed(saved, endpoint, pin, liveHasData)
        // Only proven identical binding may retain session context. Never migrate it.
        val next = if (sameBinding(saved, endpoint, pin)) JSONObject(saved.toString()) else
            JSONObject().put("light_mode", saved.optBoolean("light_mode", false))
        return next.put("endpoint", endpoint).put("pin", pin)
            .put("token", access).put("refresh_token", refresh)
    }
}
