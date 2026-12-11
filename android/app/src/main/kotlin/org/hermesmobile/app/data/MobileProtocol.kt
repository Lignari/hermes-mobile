package org.hermesmobile.app.data

import org.json.JSONObject

/** One explicit version shape. Missing, floating-point, string and duplicate versions fail closed. */
object MobileProtocol {
    const val CURRENT = 2
    fun supported(capabilities: JSONObject): Boolean {
        val versions = capabilities.optJSONArray("supported_mobile_protocols") ?: return false
        if (versions.length() !in 1..16) return false
        val seen = mutableSetOf<Long>()
        for (index in 0 until versions.length()) {
            val literal = versions.opt(index)
            if (literal !is Int && literal !is Long) return false
            val version = (literal as Number).toLong()
            if (version !in 1..Int.MAX_VALUE.toLong() || !seen.add(version)) return false
        }
        return CURRENT.toLong() in seen
    }
}
