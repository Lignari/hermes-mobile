package org.hermesmobile.app.rich

import java.net.URI
import java.util.Locale

const val MAX_RICH_CHARS = 65536
const val MAX_RICH_BLOCKS = 256

enum class BlockKind { Paragraph, Heading, Quote, ListItem, Code, Sources, HorizontalRule }
data class RichBlock(val kind: BlockKind, val text: String, val level: Int = 0, val language: String? = null)
data class RichDocument(val blocks: List<RichBlock>, val truncated: Boolean)

private fun fenceMarker(line: String): String? = line.takeWhile { it == '`' || it == '~' }
    .takeIf { marker -> marker.length >= 3 && marker.all { it == marker[0] } }

private val sourceControlTag = Regex("""</?(?:details|summary)(?:\s|[>/]|$)""", RegexOption.IGNORE_CASE)

/** Look ahead without consuming anything: an incomplete or nested section stays ordinary Markdown. */
private fun sourcesEnd(lines: List<String>, summary: Int, completeLines: Int): Int? {
    if (lines.getOrNull(summary)?.trim() != "<summary>Źródła</summary>") return null
    var hasBody = false
    for (index in summary + 1 until completeLines) {
        val line = lines[index].trim()
        if (line == "</details>") return index.takeIf { hasBody }
        // A group cannot absorb a code block or another details/summary wrapper.
        if (fenceMarker(line) != null || sourceControlTag.matchesAt(line, 0)) return null
        if (line.isNotEmpty()) hasBody = true
    }
    return null
}

private fun sourcesBody(lines: List<String>): String = lines.joinToString("\n") { line ->
    val trimmed = line.trimStart()
    // The old list parser removed this marker; in a single block it would pair with the next bullet as italics.
    if (trimmed.startsWith("* ")) line.take(line.length - trimmed.length) + "-" + trimmed.drop(1) else line
}.trim()

/** Bounded, non-recursive subset; only the public Sources wrapper is structural, never active HTML. */
fun parseRichText(text: String): RichDocument {
    val source = text.take(MAX_RICH_CHARS).replace("\r\n", "\n").replace('\r', '\n')
    val lines = source.lines()
    // The character cap must not turn a partial line into an apparent standalone closing tag.
    val completeLines = if (text.length > MAX_RICH_CHARS && text[MAX_RICH_CHARS] !in "\r\n") {
        lines.lastIndex
    } else lines.size
    val blocks = mutableListOf<RichBlock>()
    var truncated = text.length > MAX_RICH_CHARS
    val paragraph = StringBuilder()
    val code = StringBuilder()
    var fence: String? = null
    var fenceLang: String? = null
    fun add(kind: BlockKind, value: String, level: Int = 0, language: String? = null) {
        if (blocks.size < MAX_RICH_BLOCKS) blocks.add(RichBlock(kind, value, level, language)) else truncated = true
    }
    fun flush() { if (paragraph.isNotEmpty()) { add(BlockKind.Paragraph, paragraph.toString()); paragraph.setLength(0) } }
    var index = 0
    var literalDetailsDepth = 0
    while (index < lines.size) {
        if (blocks.size >= MAX_RICH_BLOCKS) { truncated = true; break }
        val line = lines[index++]
        val trimmed = line.trimStart()
        val activeFence = fence
        if (activeFence != null) {
            if (trimmed.trimEnd() == activeFence) {
                add(BlockKind.Code, code.toString().removeSuffix("\n"), language = fenceLang)
                code.setLength(0); fence = null; fenceLang = null
            } else code.append(line).append('\n')
            continue
        }
        val marker = fenceMarker(trimmed)
        if (marker != null) {
            flush()
            fence = marker
            fenceLang = trimmed.substring(marker.length).trim().takeIf { it.isNotEmpty() && it.length <= 24 && !it.contains(' ') }
            continue
        }
        if (line.isBlank()) { flush(); continue }
        val ruleCandidate = trimmed.trimEnd()
        if (ruleCandidate.length >= 3 && (ruleCandidate.all { it == '-' } || ruleCandidate.all { it == '*' } || ruleCandidate.all { it == '_' })) {
            flush()
            add(BlockKind.HorizontalRule, "")
            continue
        }
        if (trimmed.startsWith('<')) {
            when (trimmed.trimEnd()) {
                "<details>" -> {
                    val end = if (literalDetailsDepth == 0) sourcesEnd(lines, index, completeLines) else null
                    if (end != null) {
                        flush()
                        add(BlockKind.Sources, sourcesBody(lines.subList(index + 1, end)))
                        index = end + 1
                        continue
                    }
                    // Do not recognize a nested group inside an unrecognized bare details wrapper.
                    literalDetailsDepth++
                }
                "</details>" -> if (literalDetailsDepth > 0) literalDetailsDepth--
            }
        }
        val hashes = trimmed.takeWhile { it == '#' }.length
        val numberEnd = trimmed.indexOf('.')
        when {
            hashes in 1..6 && trimmed.getOrNull(hashes) == ' ' -> { flush(); add(BlockKind.Heading, trimmed.substring(hashes + 1), hashes) }
            trimmed.startsWith("> ") -> { flush(); add(BlockKind.Quote, trimmed.substring(2)) }
            trimmed.startsWith("- ") || trimmed.startsWith("* ") || trimmed.startsWith("+ ") -> { flush(); add(BlockKind.ListItem, "• " + trimmed.substring(2)) }
            numberEnd in 1..9 && trimmed.take(numberEnd).all { it in '0'..'9' } && trimmed.getOrNull(numberEnd + 1) == ' ' -> { flush(); add(BlockKind.ListItem, trimmed) }
            else -> { if (paragraph.isNotEmpty()) paragraph.append('\n'); paragraph.append(line) }
        }
    }
    flush()
    if (fence != null) add(BlockKind.Code, code.toString().removeSuffix("\n"), language = fenceLang)
    return RichDocument(blocks, truncated)
}

enum class InlineKind { Plain, Bold, Italic, Code, Link, Strikethrough }
data class InlinePart(val text: String, val kind: InlineKind = InlineKind.Plain, val url: String? = null)
data class PreparedRichBlock(val block: RichBlock, val parts: List<InlinePart>)
data class PreparedRichDocument(val blocks: List<PreparedRichBlock>, val truncated: Boolean)

/** Run the entire bounded parse on a worker, not once more during composition. */
fun prepareRichText(text: String): PreparedRichDocument {
    val document = parseRichText(text)
    return PreparedRichDocument(document.blocks.map { block ->
        PreparedRichBlock(block, if (block.kind == BlockKind.Code) emptyList() else parseInline(block.text))
    }, document.truncated)
}

fun safeHttpUrl(value: String): String? {
    if (value.length > 2048 || value.any { it.isWhitespace() || it.isISOControl() || it == '\\' }) return null
    return try {
        val uri = URI(value)
        if (uri.scheme?.lowercase(Locale.ROOT) !in listOf("http", "https") || uri.host.isNullOrBlank() || uri.rawUserInfo != null) null else value
    } catch (_: Exception) { null }
}

/** Fixed lookahead prevents adversarial unclosed delimiters from quadratic rescans. */
fun parseInline(text: String): List<InlinePart> {
    val s = text.take(MAX_RICH_CHARS)
    val result = mutableListOf<InlinePart>()
    val plain = StringBuilder()
    fun flush() { if (plain.isNotEmpty()) { result.add(InlinePart(plain.toString())); plain.setLength(0) } }
    var i = 0
    while (i < s.length) {
        if (result.size >= 512) { plain.append(s, i, s.length); break }
        if (s[i] == '\\' && i + 1 < s.length) { plain.append(s[i + 1]); i += 2; continue }
        val limit = minOf(s.length, i + 2048)
        if (s[i] == '[' && (i == 0 || s[i - 1] != '!')) {
            val close = s.substring(i + 1, limit).indexOf("](").takeIf { it >= 0 }?.let { it + i + 1 }
            if (close != null) {
                val end = s.substring(close + 2, limit).indexOf(')').takeIf { it >= 0 }?.let { it + close + 2 }
                val url = end?.let { safeHttpUrl(s.substring(close + 2, it)) }
                if (url != null) { flush(); result.add(InlinePart(s.substring(i + 1, close), InlineKind.Link, url)); i = end!! + 1; continue }
            }
        }
        val delimiter = when {
            s.startsWith("**", i) -> "**"
            s.startsWith("~~", i) -> "~~"
            s[i] == '*' -> "*"
            s[i] == '`' -> "`"
            else -> null
        }
        if (delimiter != null) {
            // Search only a bounded window, not the remainder of the message.
            val window = s.substring(i + delimiter.length, limit)
            val end = window.indexOf(delimiter)
            if (end > 0) {
                flush()
                result.add(InlinePart(window.substring(0, end), when (delimiter) {
                    "**" -> InlineKind.Bold
                    "~~" -> InlineKind.Strikethrough
                    "*" -> InlineKind.Italic
                    else -> InlineKind.Code
                }))
                i += delimiter.length * 2 + end; continue
            }
        }
        plain.append(s[i]); i++
    }
    flush()
    return result
}

fun attachmentSizeLabel(bytes: Long): String = when {
    bytes < 0 -> "Rozmiar nieznany"
    bytes < 1024 -> "$bytes B"
    bytes < 1048576 -> String.format(Locale.ROOT, "%.1f KiB", bytes / 1024.0)
    bytes < 1073741824 -> String.format(Locale.ROOT, "%.1f MiB", bytes / 1048576.0)
    else -> String.format(Locale.ROOT, "%.1f GiB", bytes / 1073741824.0)
}

fun attachmentTypeLabel(mime: String): String = when {
    mime == "application/pdf" -> "Dokument PDF"
    mime.startsWith("image/") -> "Obraz"
    mime.startsWith("audio/") -> "Nagranie audio"
    mime.startsWith("video/") -> "Film"
    mime.startsWith("text/") -> "Dokument tekstowy"
    else -> "Plik"
}
