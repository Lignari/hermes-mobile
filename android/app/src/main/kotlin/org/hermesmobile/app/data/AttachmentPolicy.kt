package org.hermesmobile.app.data

import org.hermesmobile.app.ui.localizedText
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.security.MessageDigest

internal data class ValidatedAttachment(
    val bytes: ByteArray,
    val mime: String,
    val filename: String,
    val sha256: String,
    val isImage: Boolean,
)

/**
 * Pure client-side validation for clean attachments (PRD §7, §10, FR-016..FR-019).
 * - Validates magic bytes and transfer limits strictly.
 * - NEVER parses DOCX, XLSX, or ZIP contents on the phone.
 * - Sanitizes filenames against path traversal, UNC paths, and control characters.
 */
internal object AttachmentPolicy {
    const val MAX_IMAGE_BYTES = 5 * 1024 * 1024
    const val MAX_PDF_BYTES = 4 * 1024 * 1024
    const val MAX_DOCUMENT_BYTES = 10 * 1024 * 1024

    const val DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    const val XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    const val ZIP_MIME = "application/zip"

    val SUPPORTED_DOCUMENT_MIMES: Array<String> = arrayOf(
        "application/pdf",
        "text/plain",
        "text/markdown",
        "text/csv",
        "application/json",
        ZIP_MIME,
        DOCX_MIME,
        XLSX_MIME,
    )

    private val IMAGE_MIMES = setOf("image/png", "image/jpeg")
    private val TEXT_MIMES = setOf("text/plain", "text/markdown", "text/csv", "application/json")
    private val OFFICE_ZIP_MIMES = setOf(ZIP_MIME, DOCX_MIME, XLSX_MIME)

    fun maxBytesForMime(mime: String): Int? = when (mime.lowercase()) {
        in IMAGE_MIMES -> MAX_IMAGE_BYTES
        "application/pdf" -> MAX_PDF_BYTES
        in TEXT_MIMES, in OFFICE_ZIP_MIMES -> MAX_DOCUMENT_BYTES
        else -> null
    }

    private val DEFAULT_EXT = mapOf(
        "image/png" to ".png",
        "image/jpeg" to ".jpg",
        "application/pdf" to ".pdf",
        "text/plain" to ".txt",
        "text/markdown" to ".md",
        "text/csv" to ".csv",
        "application/json" to ".json",
        ZIP_MIME to ".zip",
        DOCX_MIME to ".docx",
        XLSX_MIME to ".xlsx",
    )

    fun sanitizeFilename(raw: String?, mime: String): String {
        val defaultExt = DEFAULT_EXT[mime] ?: ".bin"
        if (raw.isNullOrBlank()) return "zalacznik$defaultExt"
        val normalized = raw.replace('\\', '/').substringAfterLast('/').trim()
            .filter { it.code >= 32 && it.code != 127 }
        var cleaned = normalized
        while (".." in cleaned) cleaned = cleaned.replace("..", ".")
        cleaned = cleaned.replace(Regex("[^A-Za-z0-9._-]"), "_").trim('.', '_')
        if (cleaned.isBlank()) return "zalacznik$defaultExt"
        val dot = cleaned.lastIndexOf('.')
        return if (dot > 0) {
            val stem = cleaned.substring(0, dot).take(80).trim('.', '_').ifBlank { "zalacznik" }
            val ext = "." + cleaned.substring(dot + 1).take(12).lowercase()
            val finalExt = if (ext == defaultExt || (mime == "image/jpeg" && ext in setOf(".jpg", ".jpeg"))) {
                ext
            } else defaultExt
            stem + finalExt
        } else {
            cleaned.take(80) + defaultExt
        }
    }

    fun formatByteSize(bytes: Long): String = when {
        bytes < 1024L -> "$bytes B"
        bytes < 1024L * 1024L -> "${bytes / 1024L} KB"
        else -> "%.1f MB".format(bytes / (1024.0 * 1024.0)).replace('.', ',')
    }

    fun inferMime(declaredMime: String?, rawFilename: String?, bytes: ByteArray): String? {
        val norm = declaredMime?.substringBefore(';')?.trim()?.lowercase().orEmpty()
        val ext = rawFilename?.substringAfterLast('.', "")?.lowercase().orEmpty()
        return when {
            norm in IMAGE_MIMES || norm == "application/pdf" || norm in TEXT_MIMES || norm in OFFICE_ZIP_MIMES -> norm
            norm == "image/jpg" -> "image/jpeg"
            ext == "png" -> "image/png"
            ext == "jpg" || ext == "jpeg" -> "image/jpeg"
            ext == "pdf" -> "application/pdf"
            ext == "md" || ext == "markdown" -> "text/markdown"
            ext == "csv" -> "text/csv"
            ext == "json" -> "application/json"
            ext == "txt" || ext == "log" -> "text/plain"
            ext == "docx" -> DOCX_MIME
            ext == "xlsx" -> XLSX_MIME
            ext == "zip" -> ZIP_MIME
            hasPngMagic(bytes) -> "image/png"
            hasJpegMagic(bytes) -> "image/jpeg"
            hasPdfMagic(bytes) -> "application/pdf"
            else -> null
        }
    }

    private fun failure(reason: String): Result<ValidatedAttachment> =
        Result.failure(IllegalArgumentException(reason))

    private fun tooLarge(limit: Int) = failure(localizedText(
        "Plik przekracza limit $limit MiB.", "The file exceeds the $limit MiB limit.",
        "Die Datei ist größer als $limit MiB.", "El archivo supera el límite de $limit MiB.",
        "Le fichier dépasse la limite de $limit Mio.",
    ))

    private fun invalidHeader(type: String) = failure(localizedText(
        "Plik nie ma prawidłowego nagłówka $type.", "The file has an invalid $type header.",
        "Die Datei hat keinen gültigen $type-Header.", "La cabecera $type del archivo no es válida.",
        "L’en-tête $type du fichier n’est pas valide.",
    ))

    private fun unsupported() = failure(localizedText(
        "Nieobsługiwany typ pliku. Obsługiwane formaty", "Unsupported file type. Supported formats",
        "Dateityp nicht unterstützt. Unterstützte Formate", "Tipo de archivo no admitido. Formatos compatibles",
        "Type de fichier non pris en charge. Formats acceptés",
    ) + " — PNG, JPEG, PDF, TXT, MD, CSV, JSON, DOCX, XLSX, ZIP.")

    fun validate(bytes: ByteArray, declaredMime: String?, rawFilename: String?): Result<ValidatedAttachment> {
        if (bytes.isEmpty()) return failure(localizedText(
            "Wybrany plik jest pusty.", "The selected file is empty.", "Die ausgewählte Datei ist leer.",
            "El archivo seleccionado está vacío.", "Le fichier sélectionné est vide.",
        ))
        val mime = inferMime(declaredMime, rawFilename, bytes)
            ?: return unsupported()

        when (mime) {
            "image/png" -> {
                if (bytes.size > MAX_IMAGE_BYTES) return tooLarge(5)
                if (!hasPngMagic(bytes)) return invalidHeader("PNG")
            }
            "image/jpeg" -> {
                if (bytes.size > MAX_IMAGE_BYTES) return tooLarge(5)
                if (!hasJpegMagic(bytes)) return invalidHeader("JPEG")
            }
            "application/pdf" -> {
                if (bytes.size > MAX_PDF_BYTES) return tooLarge(4)
                if (!hasPdfMagic(bytes)) return invalidHeader("PDF")
            }
            in TEXT_MIMES -> {
                if (bytes.size > MAX_DOCUMENT_BYTES) return tooLarge(10)
                if (bytes.any { it == 0.toByte() } || !isValidUtf8(bytes)) {
                    return failure(localizedText(
                        "Plik tekstowy zawiera nieprawidłowe dane binarne.", "The text file contains invalid binary data.",
                        "Die Textdatei enthält ungültige Binärdaten.", "El archivo de texto contiene datos binarios no válidos.",
                        "Le fichier texte contient des données binaires non valides.",
                    ))
                }
            }
            in OFFICE_ZIP_MIMES -> {
                if (bytes.size > MAX_DOCUMENT_BYTES) return tooLarge(10)
                if (!hasZipMagic(bytes)) {
                    return invalidHeader("DOCX/XLSX/ZIP")
                }
            }
            else -> return unsupported()
        }

        val sha = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
        val safeName = sanitizeFilename(rawFilename, mime)
        return Result.success(ValidatedAttachment(bytes, mime, safeName, sha, isImage = mime in IMAGE_MIMES))
    }

    private fun hasPngMagic(b: ByteArray): Boolean = b.size >= 8 &&
        b[0] == 0x89.toByte() && b[1] == 0x50.toByte() && b[2] == 0x4E.toByte() && b[3] == 0x47.toByte() &&
        b[4] == 0x0D.toByte() && b[5] == 0x0A.toByte() && b[6] == 0x1A.toByte() && b[7] == 0x0A.toByte()

    private fun hasJpegMagic(b: ByteArray): Boolean = b.size >= 3 &&
        b[0] == 0xFF.toByte() && b[1] == 0xD8.toByte() && b[2] == 0xFF.toByte()

    private fun hasPdfMagic(b: ByteArray): Boolean = b.size >= 5 &&
        b[0] == '%'.code.toByte() && b[1] == 'P'.code.toByte() && b[2] == 'D'.code.toByte() &&
        b[3] == 'F'.code.toByte() && b[4] == '-'.code.toByte()

    private fun hasZipMagic(b: ByteArray): Boolean = b.size >= 4 &&
        b[0] == 'P'.code.toByte() && b[1] == 'K'.code.toByte() &&
        ((b[2] == 0x03.toByte() && b[3] == 0x04.toByte()) ||
            (b[2] == 0x05.toByte() && b[3] == 0x06.toByte()) ||
            (b[2] == 0x07.toByte() && b[3] == 0x08.toByte()))

    private fun isValidUtf8(bytes: ByteArray): Boolean = runCatching {
        Charsets.UTF_8.newDecoder()
            .onMalformedInput(CodingErrorAction.REPORT)
            .onUnmappableCharacter(CodingErrorAction.REPORT)
            .decode(ByteBuffer.wrap(bytes))
        true
    }.getOrDefault(false)
}
