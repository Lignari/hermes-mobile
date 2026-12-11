package org.hermesmobile.app.data

import org.json.JSONObject

internal object TimelineKeys {
    fun messages(session: String, messages: List<JSONObject>): List<String> {
        val occurrences = mutableMapOf<String, Int>()
        return messages.mapIndexed { index, message ->
            val id = if (message.has("id")) message.opt("id") else message.opt("message_id")
            val base = when (id) {
                is String -> "server:string:$id"
                is Int, is Long -> "server:integer:$id"
                else -> "position:${message.optString("role")}:$index"
            }
            val occurrence = occurrences.getOrDefault(base, 0)
            occurrences[base] = occurrence + 1
            "message:$session:$base:$occurrence"
        }
    }
}
