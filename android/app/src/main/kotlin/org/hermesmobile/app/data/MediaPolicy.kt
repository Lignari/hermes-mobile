package org.hermesmobile.app.data

import org.json.JSONObject

/** Only structured, session-bound references may become media UI or submissions. */
object MediaPolicy {
    private val supported = setOf("image/png", "image/jpeg", "application/pdf", "text/plain", "application/zip",
        "audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "video/mp4", "video/webm")
    fun valid(ref: JSONObject, session: String): Boolean {
        val size = ref.opt("size") as? Number ?: return false
        return session.isNotBlank() && ref.optString("session_id") == session &&
            ref.optString("artifact_id").matches(Regex("[A-Za-z0-9_-]{1,200}")) &&
            ref.optString("sha256").matches(Regex("[a-fA-F0-9]{64}")) &&
            ref.optString("mime") in supported && size.toLong() in 1..10L * 1024 * 1024 &&
            size.toDouble() == size.toLong().toDouble()
    }
    const val MAX_PDF_BYTES = 4 * 1024 * 1024
    private fun positiveInteger(value: Any?): Long? = when (value) {
        is Int -> value.toLong().takeIf { it > 0 }
        is Long -> value.takeIf { it > 0 }
        else -> null
    }
    fun pdfAvailable(capabilities: JSONObject): Boolean =
        capabilities.opt("document_admission") == true && capabilities.opt("pdf_attachments") == true &&
            literalStrings(capabilities.optJSONArray("canonical_capabilities"))?.contains("local-pdf-admission-v1") == true &&
            literalStrings(capabilities.optJSONArray("supported_attachment_mime_types"))?.contains("application/pdf") == true &&
            positiveInteger(capabilities.opt("max_document_bytes")) != null &&
            positiveInteger(capabilities.opt("max_document_attachments")) != null

    fun canSubmit(refs: List<JSONObject>, session: String, capabilities: JSONObject): Boolean {
        if (refs.isEmpty()) return true
        if (refs.size != 1 || !valid(refs.single(), session)) return false
        val ref = refs.single()
        if (ref.opt("mime") == "application/pdf") {
            if (!pdfAvailable(capabilities)) return false
            val maximum = positiveInteger(capabilities.opt("max_document_bytes")) ?: return false
            val originalBytes = positiveInteger(ref.opt("size")) ?: return false
            return originalBytes <= minOf(MAX_PDF_BYTES.toLong(), maximum)
        }
        if (capabilities.has("max_image_attachments") && positiveInteger(capabilities.opt("max_image_attachments")) == null) return false
        if (capabilities.opt("image_attachments") != true) return false
        val allowed = literalStrings(capabilities.optJSONArray("supported_attachment_mime_types")) ?: return false
        val maximum = positiveInteger(capabilities.opt("max_image_attachment_bytes")) ?: return false
        return ref.opt("mime") in setOf("image/png", "image/jpeg") && ref.opt("mime") in allowed && ref.getLong("size") <= maximum
    }
}
