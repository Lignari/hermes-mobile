package org.hermesmobile.app.ui

import org.json.JSONArray
import org.json.JSONObject

/** Opaque, Bridge-verified inline image, video, or result file attached to a Hermes reply. */
data class ReplyImageRef(
    val mediaId: String,
    val filename: String,
    val mime: String,
    val size: Long,
    val kind: String = when {
        mime.startsWith("image/") -> "image"
        mime.startsWith("video/") -> "video"
        else -> "file"
    },
) {
    val isImage: Boolean get() = kind == "image" && mime.startsWith("image/")
    val isVideo: Boolean get() = kind == "video" && mime.startsWith("video/")
}

/** Typed visible projection; never decode assistant prose or promote model sidecars. */
data class MessagePresentation(
    val role: String,
    val text: String,
    val operation: Boolean = false,
    val replyImages: List<ReplyImageRef> = emptyList(),
    val replyVideos: List<ReplyImageRef> = emptyList(),
    val replyFiles: List<ReplyImageRef> = emptyList(),
) {
    val speakable: Boolean get() = role == "assistant" && text.isNotBlank() && !operation
}

private fun noticeText(kind: String, language: AppLanguage): String? = when (kind) {
    "model_switch" -> localizedText(
        "Zmieniono model.", "Model changed.", "Modell geändert.", "Modelo cambiado.", "Modèle modifié.", language,
    )
    "auto_continue" -> localizedText(
        "Wznowiono przerwane zadanie.", "Interrupted task resumed.", "Unterbrochene Aufgabe fortgesetzt.",
        "Se reanudó la tarea interrumpida.", "Reprise de la tâche interrompue.", language,
    )
    "personality_switch" -> localizedText(
        "Zmieniono osobowość.", "Personality changed.", "Persönlichkeit geändert.",
        "Personalidad cambiada.", "Personnalité modifiée.", language,
    )
    "async_delegation_complete" -> localizedText(
        "Zakończono pracę agentów w tle.", "Background agents finished.", "Hintergrundagenten haben ihre Arbeit beendet.",
        "Los agentes en segundo plano han terminado.", "Les agents en arrière-plan ont terminé.", language,
    )
    "process_complete" -> localizedText(
        "Zakończono proces w tle.", "Background process finished.", "Hintergrundprozess abgeschlossen.",
        "El proceso en segundo plano ha terminado.", "Processus en arrière-plan terminé.", language,
    )
    "failed_turn" -> localizedText(
        "Wykonanie zadania zakończyło się błędem.", "The task failed.", "Die Aufgabe ist fehlgeschlagen.",
        "La tarea falló.", "La tâche a échoué.", language,
    )
    else -> null
}

private fun visibleParts(value: Any?): String = when (value) {
    is String -> value
    is JSONArray -> (0 until value.length()).mapNotNull { index ->
        value.optJSONObject(index)?.let { visibleParts(it) }
    }.joinToString("")
    is JSONObject -> if (value.optString("type") in setOf("text", "input_text", "output_text")) {
        value.opt("text") as? String ?: ""
    } else ""
    else -> ""
}

private const val SKILL_INVOCATION_PREFIX = "[IMPORTANT: The user has invoked the "
private const val SINGLE_SKILL_MARKER = "The full skill content is loaded below.]"
private const val SINGLE_SKILL_INSTRUCTION = "The user has provided the following instruction alongside the skill invocation: "
private const val RUNTIME_NOTE_MARKER = "\n\n[Runtime note:"
private const val BUNDLE_SKILL_MARKER = " skill bundle,"
private const val BUNDLE_SKILL_INSTRUCTION = "\nUser instruction: "
private const val BUNDLE_SKILL_BLOCK = "\n\n[Loaded as part of the "
private const val AUTO_LOAD_PREFIX = "[IMPORTANT: The \""
private val AUTO_LOAD_SUFFIX_RE = Regex("\" skill is auto-loaded\\. Follow its instructions for this session\\.\\]")
private const val SKILL_DIR_NOTE_END = "then run them with the terminal tool using the absolute path."
private const val SKILL_EXCERPT_JOINT = "\u001e"
private val TRAILING_BLOCK_ENDS = listOf(
    "[Skill config (" to "\n]",
    "[Skill setup note: " to "]\n\n",
    "[This skill has supporting files" to "/scripts/foo.js`).",
)
private val SKILL_NAME_RE = Regex("^\\[IMPORTANT: The user has invoked the \"([^\"]*)\"")
private val AUTO_LOAD_NAME_RE = Regex("^\\[IMPORTANT: The \"([^\"]*)\"")
private val WHITESPACE_RE = Regex("\\s+")
private val REPLY_MEDIA_ID_RE = Regex("rm_[0-9a-f]{32}")
private val MD_MEDIA_RE = Regex("!?\\[[^\\]]*\\]\\(#media:[^)\\n]+\\)", RegexOption.IGNORE_CASE)
private val MEDIA_LINE_RE = Regex("(?m)^[ \\t]*[`\"'*]*MEDIA:[^\\n]*\\n?", RegexOption.IGNORE_CASE)
private val MEDIA_INLINE_RE = Regex("(?<![#\\w])[`\"'*]*MEDIA:\\s*(?:`[^`\\n]+`|\"[^\"\\n]+\"|'[^'\\n]+'|[^\\s`\"\\n]+)[`\"'*]*", RegexOption.IGNORE_CASE)
private val MULTI_NL_RE = Regex("\\n{3,}")

private fun cutSkillBetween(text: String, marker: String, stopMarker: String, fromEnd: Boolean): String {
    val idx = if (fromEnd) text.lastIndexOf(marker) else text.indexOf(marker)
    if (idx < 0) return ""
    val tail = text.substring(idx + marker.length)
    val stop = tail.indexOf(stopMarker)
    val part = (if (stop >= 0) tail.substring(0, stop) else tail).substringBefore(SKILL_EXCERPT_JOINT)
    return part.trim().replace(WHITESPACE_RE, " ")
}

/** Collapse Stock Hermes slash-skill or auto-loaded skill scaffolding to what the user actually typed. */
internal fun collapseSkillInvocation(text: String): String {
    if (text.isEmpty()) return text
    if (text.startsWith(AUTO_LOAD_PREFIX)) {
        val firstLine = text.substringBefore('\n')
        if (!AUTO_LOAD_SUFFIX_RE.containsMatchIn(firstLine)) return text
        val name = AUTO_LOAD_NAME_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        val footerEnd = text.lastIndexOf(SKILL_DIR_NOTE_END)
        if (footerEnd < 0) return if (name.isNotEmpty()) "/$name" else text
        var tail = text.substring(footerEnd + SKILL_DIR_NOTE_END.length).trimStart()
        while (true) {
            val blockEnd = TRAILING_BLOCK_ENDS.firstOrNull { (start, _) -> tail.startsWith(start) }?.second ?: break
            val cut = tail.indexOf(blockEnd)
            tail = if (cut >= 0) tail.substring(cut + blockEnd.length).trimStart() else ""
        }
        val cleaned = tail.trim().replace(WHITESPACE_RE, " ")
        return when {
            cleaned.isNotEmpty() -> cleaned
            name.isNotEmpty() -> "/$name"
            else -> text
        }
    }
    if (!text.startsWith(SKILL_INVOCATION_PREFIX)) return text
    val name = SKILL_NAME_RE.find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
    if (name.isEmpty()) return text
    val label = if (name.startsWith("/")) name else "/$name"
    val instruction = when {
        text.contains(BUNDLE_SKILL_MARKER) -> cutSkillBetween(text, BUNDLE_SKILL_INSTRUCTION, BUNDLE_SKILL_BLOCK, fromEnd = false)
        text.contains(SINGLE_SKILL_MARKER) -> cutSkillBetween(text, SINGLE_SKILL_INSTRUCTION, RUNTIME_NOTE_MARKER, fromEnd = true)
        else -> return text
    }
    return if (instruction.isNotEmpty()) "$label $instruction" else label
}

private fun displayMetadata(value: Any?): JSONObject? = when (value) {
    is JSONObject -> value
    // Only this producer-owned boundary sanctions legacy JSON-string decoding.
    is String -> try { JSONObject(value) } catch (_: org.json.JSONException) { null }
    else -> null
}

fun presentMessage(message: JSONObject, language: AppLanguage = AppLanguage.PL): MessagePresentation? {
    val kind = message.optString("display_kind")
    val metadata = displayMetadata(message.opt("display_metadata"))
    if (message.opt("hidden") == true || kind == "hidden" || metadata?.opt("model_only") == true) return null
    val role = message.optString("role")
    if (role !in setOf("user", "assistant", "system", "tool")) return null
    noticeText(kind, language)?.let { fallback ->
        val display = metadata?.opt("display_text") as? String
        val count = metadata?.opt("task_count")
        val text = when {
            kind !in setOf("async_delegation_complete", "process_complete") -> fallback
            !display.isNullOrBlank() -> display
            kind == "async_delegation_complete" && count is Int && count >= 0 ->
                localizedText(
                    "Zakończono pracę w tle. Liczba zadań: $count.", "Background work finished. Tasks: $count.",
                    "Hintergrundarbeit abgeschlossen. Aufgaben: $count.", "Trabajo en segundo plano finalizado. Tareas: $count.",
                    "Travail en arrière-plan terminé. Tâches : $count.", language,
                )
            else -> fallback
        }
        return MessagePresentation("system", text, operation = true)
    }
    if (role == "tool") return MessagePresentation(role,
        if (message.optInt("operation_count", 1) > 1) {
            val count = message.optInt("operation_count")
            localizedText(
                "Operacje na komputerze ($count)", "PC operations ($count)", "PC-Vorgänge ($count)",
                "Operaciones en el PC ($count)", "Opérations sur le PC ($count)", language,
            )
        } else localizedText(
            "Operacja na komputerze", "PC operation", "PC-Vorgang", "Operación en el PC", "Opération sur le PC", language,
        ),
        operation = true)
    if (role !in setOf("user", "assistant")) return null
    val value = when {
        message.has("display_content") -> message.opt("display_content")
        message.opt("text") is String -> message.opt("text")
        else -> message.opt("content")
    }
    val rawText = visibleParts(value)
    val allReplyMedia = metadata?.optJSONArray("reply_media")?.let { arr ->
        (0 until arr.length()).mapNotNull { i ->
            val item = arr.optJSONObject(i) ?: return@mapNotNull null
            val mid = item.optString("media_id")
            if (!REPLY_MEDIA_ID_RE.matches(mid)) return@mapNotNull null
            val mime = item.optString("mime").ifBlank { "application/octet-stream" }
            val kind = item.optString("kind").ifBlank {
                when {
                    mime.startsWith("image/") -> "image"
                    mime.startsWith("video/") -> "video"
                    else -> "file"
                }
            }
            ReplyImageRef(
                mediaId = mid,
                filename = item.optString("filename").ifBlank {
                    when (kind) {
                        "image" -> "obraz.jpg"
                        "video" -> "wideo.mp4"
                        else -> "plik"
                    }
                },
                mime = mime,
                size = item.optLong("size", 0L),
                kind = kind,
            )
        }
    }.orEmpty()
    val replyImages = allReplyMedia.filter { it.isImage }
    val replyVideos = allReplyMedia.filter { it.isVideo }
    val replyFiles = allReplyMedia.filter { !it.isImage && !it.isVideo }
    val cleanedText = if (allReplyMedia.isNotEmpty()) {
        rawText
            .replace(MD_MEDIA_RE, "")
            .replace(MEDIA_LINE_RE, "")
            .replace(MEDIA_INLINE_RE, "")
            .replace(MULTI_NL_RE, "\n\n")
            .trim()
    } else rawText
    val text = if (role == "user") collapseSkillInvocation(cleanedText) else cleanedText
    if (text.isBlank() && replyImages.isEmpty() && replyVideos.isEmpty() && replyFiles.isEmpty() && (message.optJSONArray("attachments")?.length() ?: 0) == 0) return null
    return MessagePresentation(role, text, replyImages = replyImages, replyVideos = replyVideos, replyFiles = replyFiles)
}
