package org.hermesmobile.app.ui

import android.util.LruCache
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.hermesmobile.app.R
import org.hermesmobile.app.rich.*

/** UI-only renderer. Never applies the legacy parser's unconditional backslash deletion. */
private fun displayInline(text: String): List<InlinePart> {
    val source = text.take(MAX_RICH_CHARS)
    val parts = mutableListOf<InlinePart>()
    val plain = StringBuilder()
    fun flush() { if (plain.isNotEmpty()) { parts.add(InlinePart(plain.toString())); plain.setLength(0) } }
    var i = 0
    while (i < source.length) {
        if (parts.size >= 512) { plain.append(source.substring(i)); break }
        val limit = minOf(source.length, i + 2048)
        if (source[i] == '[' && (i == 0 || source[i - 1] != '!')) {
            val marker = source.substring(i + 1, limit).indexOf("](")
            if (marker >= 0) {
                val close = i + 1 + marker
                val ending = source.substring(close + 2, limit).indexOf(')')
                if (ending >= 0) {
                    val end = close + 2 + ending
                    val url = safeHttpUrl(source.substring(close + 2, end))
                    if (url != null) { flush(); parts.add(InlinePart(source.substring(i + 1, close), InlineKind.Link, url)); i = end + 1; continue }
                }
            }
        }
        val delimiter = when {
            source.startsWith("**", i) -> "**"
            source.startsWith("~~", i) -> "~~"
            source[i] == '*' -> "*"
            source[i] == '`' -> "`"
            else -> null
        }
        if (delimiter != null) {
            val window = source.substring(i + delimiter.length, limit)
            val end = window.indexOf(delimiter)
            if (end > 0) {
                flush()
                parts.add(InlinePart(window.substring(0, end), when (delimiter) {
                    "**" -> InlineKind.Bold
                    "~~" -> InlineKind.Strikethrough
                    "*" -> InlineKind.Italic
                    else -> InlineKind.Code
                }))
                i += delimiter.length * 2 + end; continue
            }
        }
        plain.append(source[i]); i++
    }
    flush()
    return parts
}

internal data class DisplayBlock(val source: RichBlock, val parts: List<InlinePart>, val table: List<List<List<InlinePart>>>? = null)
internal data class DisplayDocument(val blocks: List<DisplayBlock>, val truncated: Boolean)

internal object MarkdownDocumentCache {
    private val cache = LruCache<String, DisplayDocument>(128)
    private val generation = java.util.concurrent.atomic.AtomicLong(0L)

    fun currentGeneration(): Long = generation.get()

    fun get(text: String): DisplayDocument? = synchronized(cache) { cache.get(text) }

    fun getOrPrepare(text: String): DisplayDocument {
        val gen = generation.get()
        get(text)?.let { return it }
        val doc = prepareDisplayMarkdown(text)
        synchronized(cache) {
            if (generation.get() == gen) {
                cache.put(text, doc)
            }
        }
        return doc
    }

    fun putIfGeneration(gen: Long, text: String, doc: DisplayDocument) {
        synchronized(cache) {
            if (generation.get() == gen) {
                cache.put(text, doc)
            }
        }
    }

    fun clear() {
        synchronized(cache) {
            generation.incrementAndGet()
            cache.evictAll()
        }
    }
}

private val TABLE_SEP_RE = Regex(":?-{3,}:?")

internal fun prepareDisplayMarkdown(text: String): DisplayDocument {
    val document = parseRichText(text)
    fun cells(line: String): List<String> {
        val value = line.trim().removePrefix("|").removeSuffix("|")
        val result = mutableListOf<String>()
        val cell = StringBuilder()
        var code = false
        var escaped = false
        for (char in value) {
            if (char == '`' && !escaped) code = !code
            if (char == '|' && !escaped && !code) { result.add(cell.toString().trim()); cell.setLength(0) }
            else cell.append(char)
            escaped = char == '\\' && !escaped
        }
        result.add(cell.toString().trim())
        return result
    }
    val blocks = document.blocks.flatMap { block ->
        val lines = block.text.lines()
        val separator = if (block.kind == BlockKind.Paragraph) lines.indices.drop(1).firstOrNull { index ->
            lines[index - 1].contains('|') && cells(lines[index]).let { row -> row.size >= 2 && row.all { TABLE_SEP_RE.matches(it) } }
        } else null
        if (separator == null) {
            listOf(DisplayBlock(block, if (block.kind == BlockKind.Code || block.kind == BlockKind.HorizontalRule) emptyList() else displayInline(block.text)))
        } else {
            val header = separator - 1
            val tableEnd = (separator + 1 until lines.size).firstOrNull { !lines[it].contains('|') } ?: lines.size
            val tableLines = listOf(lines[header]) + lines.subList(separator + 1, tableEnd)
            if (tableLines.size > 100 || tableLines.any { cells(it).size > 20 }) listOf(DisplayBlock(block, listOf(InlinePart(block.text))))
            else buildList {
                if (header > 0) {
                    val prefix = lines.take(header).joinToString("\n")
                    add(DisplayBlock(RichBlock(BlockKind.Paragraph, prefix), displayInline(prefix)))
                }
                add(DisplayBlock(block, emptyList(), tableLines.map { cells(it).map(::displayInline) }))
                if (tableEnd < lines.size) {
                    val suffix = lines.drop(tableEnd).joinToString("\n")
                    add(DisplayBlock(RichBlock(BlockKind.Paragraph, suffix), displayInline(suffix)))
                }
            }
        }
    }
    return DisplayDocument(blocks, document.truncated)
}

internal fun visibleMessageText(text: String): String = prepareDisplayMarkdown(text).blocks.joinToString("\n\n") { block ->
    block.table?.joinToString("\n") { row -> row.joinToString(" · ") { cell -> cell.joinToString("") { it.text } } }
        ?: if (block.source.kind == BlockKind.Code) block.source.text else block.parts.joinToString("") { it.text }
}

@Composable
private fun DisplayInline(
    parts: List<InlinePart>,
    modifier: Modifier = Modifier,
    bold: Boolean = false,
    style: TextStyle = LocalTextStyle.current,
) {
    val uri = LocalUriHandler.current
    var failed by remember(parts) { mutableStateOf(false) }
    val linkColor = MaterialTheme.colorScheme.primary
    val codeBg = MaterialTheme.colorScheme.surfaceVariant
    val annotated = remember(parts, linkColor, codeBg, uri) {
        buildAnnotatedString {
            parts.forEach { part ->
                when (part.kind) {
                    InlineKind.Plain -> append(part.text)
                    InlineKind.Bold -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append(part.text) }
                    InlineKind.Italic -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { append(part.text) }
                    InlineKind.Strikethrough -> withStyle(SpanStyle(textDecoration = TextDecoration.LineThrough)) { append(part.text) }
                    InlineKind.Code -> withStyle(SpanStyle(fontFamily = FontFamily.Monospace, background = codeBg)) {
                        append(" ${part.text} ")
                    }
                    InlineKind.Link -> {
                        val url = part.url?.let(::safeHttpUrl)
                        if (url == null) append(part.text) else withLink(
                            LinkAnnotation.Clickable(
                                url,
                                TextLinkStyles(SpanStyle(color = linkColor, textDecoration = TextDecoration.Underline)),
                            ) {
                                runCatching { uri.openUri(url) }.onFailure { failed = true }
                            },
                        ) { append(part.text) }
                    }
                }
            }
        }
    }
    Text(annotated, modifier, style = style, fontWeight = if (bold) FontWeight.SemiBold else style.fontWeight)
    if (failed) Text(tr(R.string.link_open_failed), style = MaterialTheme.typography.labelSmall)
}

@Composable
fun MessageMarkdown(
    text: String,
    selectable: Boolean = true,
    allowCopyCode: Boolean = true,
    allowCache: Boolean = true,
) {
    // Flicker-free LruCache lookup (UI_DESIGN_SYSTEM §6); bypass global LRU cache completely for Sealed profiles.
    val cached = remember(text, allowCache) {
        if (!allowCache) {
            if (text.length <= 4096) prepareDisplayMarkdown(text) else null
        } else {
            MarkdownDocumentCache.get(text) ?: if (text.length <= 4096) MarkdownDocumentCache.getOrPrepare(text) else null
        }
    }
    val asyncDoc by produceState<DisplayDocument?>(initialValue = null, text, allowCache) {
        value = if (cached != null) {
            cached
        } else if (!allowCache) {
            withContext(Dispatchers.Default) { prepareDisplayMarkdown(text) }
        } else {
            withContext(Dispatchers.Default) { MarkdownDocumentCache.getOrPrepare(text) }
        }
    }
    val context = LocalContext.current
    val ready = cached ?: asyncDoc
    if (ready == null) {
        Text(text.take(512), style = LocalTextStyle.current)
        return
    }
    val content: @Composable () -> Unit = {
        Column {
            ready.blocks.forEachIndexed { index, block ->
                if (index > 0) {
                    val previous = ready.blocks[index - 1].source.kind
                    val gap = when {
                        previous == BlockKind.ListItem && block.source.kind == BlockKind.ListItem -> 4
                        previous == BlockKind.ListItem || block.source.kind == BlockKind.ListItem -> 9
                        else -> 8
                    }
                    Spacer(Modifier.height(gap.dp))
                }
                val table = block.table
                when {
                    block.source.kind == BlockKind.HorizontalRule ->
                        HorizontalDivider(Modifier.fillMaxWidth().padding(vertical = 4.dp), color = MaterialTheme.colorScheme.outline)
                    block.source.kind == BlockKind.Sources -> CollapsibleSources(block.source.text, block.parts)
                    table != null -> Column(Modifier.ownConversationGestures().horizontalScroll(rememberScrollState())) {
                        val colCount = remember(table) { table.maxOfOrNull { it.size } ?: 0 }
                        table.forEachIndexed { rowIndex, row ->
                            Row {
                                repeat(colCount) { cell ->
                                    DisplayInline(row.getOrElse(cell) { emptyList() }, Modifier.width(160.dp).padding(8.dp), bold = rowIndex == 0)
                                }
                            }
                            HorizontalDivider(Modifier.width((colCount * 160).dp))
                        }
                    }
                    block.source.kind == BlockKind.Code -> {
                        var copied by remember(block.source.text) { mutableStateOf(false) }
                        LaunchedEffect(copied) { if (copied) { delay(1800L); copied = false } }
                        Surface(
                            modifier = Modifier.fillMaxWidth().ownConversationGestures(),
                            color = MaterialTheme.colorScheme.surfaceVariant,
                            shape = RoundedCornerShape(12.dp),
                        ) {
                            Column(Modifier.fillMaxWidth().padding(10.dp)) {
                                Row(
                                    Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        block.source.language?.uppercase() ?: "KOD",
                                        style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                    if (allowCopyCode) {
                                        TextButton(
                                            onClick = {
                                                SafeClipboard.copySensitive(context, "code", block.source.text)
                                                copied = true
                                            },
                                            modifier = Modifier.heightIn(min = 48.dp),
                                        ) {
                                            Text(if (copied) tr(R.string.code_copied) else tr(R.string.copy_code))
                                        }
                                    }
                                }
                                Text(
                                    block.source.text,
                                    Modifier.horizontalScroll(rememberScrollState()),
                                    fontFamily = FontFamily.Monospace,
                                    fontSize = 13.sp,
                                    lineHeight = 19.sp,
                                    softWrap = false,
                                )
                            }
                        }
                    }
                    block.source.kind == BlockKind.Quote -> Row(
                        Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Box(
                            Modifier
                                .width(3.dp)
                                .fillMaxHeight()
                                .background(MaterialTheme.colorScheme.outline, RoundedCornerShape(2.dp)),
                        )
                        DisplayInline(
                            block.parts,
                            Modifier.weight(1f),
                            style = LocalTextStyle.current.copy(color = MaterialTheme.colorScheme.onSurfaceVariant),
                        )
                    }
                    block.source.kind == BlockKind.Heading -> {
                        val headingStyle = when (block.source.level) {
                            1 -> MaterialTheme.typography.titleLarge.copy(fontSize = 20.sp, lineHeight = 26.sp, fontWeight = FontWeight.SemiBold)
                            2 -> MaterialTheme.typography.titleMedium.copy(fontSize = 17.5.sp, lineHeight = 23.sp, fontWeight = FontWeight.SemiBold)
                            else -> MaterialTheme.typography.titleMedium.copy(fontSize = 15.5.sp, lineHeight = 21.sp, fontWeight = FontWeight.SemiBold)
                        }
                        DisplayInline(block.parts, bold = true, style = headingStyle)
                    }
                    else -> DisplayInline(block.parts)
                }
            }
            if (ready.truncated) Text(tr(R.string.markdown_truncated), style = MaterialTheme.typography.labelSmall)
        }
    }
    if (selectable) SelectionContainer { content() } else content()
}
