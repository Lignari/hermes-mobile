package org.hermesmobile.app.data

import org.json.JSONArray
import org.json.JSONObject

/** Freeze mutable state before IO; expensive encoding/encryption stays in the store worker. */
internal object JsonCacheSnapshot {
    fun copy(source: JSONObject): JSONObject = detach(source, 0) as JSONObject
    private fun detach(value: Any, depth: Int): Any {
        require(depth <= 32) { "Zbyt złożony cache" }
        return when (value) {
            is JSONObject -> JSONObject().also { out -> value.keys().forEach { out.put(it, detach(value.get(it), depth + 1)) } }
            is JSONArray -> JSONArray().also { out -> for (i in 0 until value.length()) out.put(detach(value.get(i), depth + 1)) }
            else -> value
        }
    }
}
