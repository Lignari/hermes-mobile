package org.hermesmobile.app.rich

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import org.hermesmobile.app.ui.SafeClipboard
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** No network or embedded document renderer. Links open only on explicit user action. */
@Composable
fun RichMessage(text: String, modifier: Modifier = Modifier) {
    key(text) { RichMessageContent(text, modifier) }
}

@Composable
private fun RichMessageContent(text: String, modifier: Modifier) {
    // Heavy parsing never blocks the UI thread; do not display an old message while parsing a new one.
    val document by produceState<PreparedRichDocument?>(null, text) {
        value = null
        value = withContext(Dispatchers.Default) { prepareRichText(text) }
    }
    val context = LocalContext.current
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        val current = document
        if (current == null) Text("Przygotowywanie wiadomości…")
        else {
            SelectionContainer {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    current.blocks.forEach { prepared ->
                        val block = prepared.block
                        when (block.kind) {
                            BlockKind.Sources -> CollapsibleSources(block.text, prepared.parts)
                            BlockKind.Code -> Surface(color = MaterialTheme.colorScheme.surfaceVariant, shape = MaterialTheme.shapes.small) {
                                Column(Modifier.fillMaxWidth().padding(8.dp)) {
                                    TextButton(onClick = { SafeClipboard.copySensitive(context, "code", block.text) }) { Text("Kopiuj kod") }
                                    Text(block.text, Modifier.horizontalScroll(rememberScrollState()), fontFamily = FontFamily.Monospace, softWrap = false)
                                }
                            }
                            else -> {
                                val style = when (block.kind) {
                                    BlockKind.Heading -> if (block.level <= 2) MaterialTheme.typography.titleLarge else MaterialTheme.typography.titleMedium
                                    else -> MaterialTheme.typography.bodyLarge
                                }
                                val blockModifier = when (block.kind) {
                                    BlockKind.Heading -> Modifier.semantics { heading() }
                                    BlockKind.Quote -> Modifier.padding(start = 12.dp)
                                    else -> Modifier
                                }
                                InlineText(block.text, prepared.parts, blockModifier, style, block.kind == BlockKind.Quote)
                            }
                        }
                    }
                }
            }
            if (current.truncated) Text("Podgląd ograniczony do 65 536 znaków i 256 bloków.", style = MaterialTheme.typography.labelMedium)
        }
    }
}

/** Accepts a prepared Sources body; never interprets or edits the original message. */
@Composable
internal fun CollapsibleSources(text: String, parts: List<InlinePart>, modifier: Modifier = Modifier) {
    var expanded by remember(text, parts) { mutableStateOf(false) }
    val linkCount = remember(parts) { parts.count { it.clickableHttpUrl() != null } }
    Column(modifier) {
        TextButton(
            onClick = { expanded = !expanded },
            modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp).semantics {
                stateDescription = if (expanded) "Rozwinięte" else "Zwinięte"
            },
            contentPadding = PaddingValues(horizontal = 8.dp),
        ) {
            Icon(if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                contentDescription = null, modifier = Modifier.size(20.dp))
            Spacer(Modifier.width(4.dp))
            Text("Źródła ($linkCount)")
        }
        if (expanded) InlineText(text, parts, Modifier, LocalTextStyle.current, quote = false)
    }
}

// Count exactly the links that can become clickable annotations, not raw targets or delimiters.
private fun InlinePart.clickableHttpUrl(): String? =
    if (kind == InlineKind.Link && text.isNotBlank()) url?.let(::safeHttpUrl) else null

@Composable
private fun InlineText(text: String, parts: List<InlinePart>, modifier: Modifier, style: androidx.compose.ui.text.TextStyle, quote: Boolean) {
    val uriHandler = LocalUriHandler.current
    var openFailed by remember(text) { mutableStateOf(false) }

    val linkColor = MaterialTheme.colorScheme.primary
    val annotated = remember(parts, linkColor, uriHandler) {
        buildAnnotatedString {
            parts.forEach { part ->
                when (part.kind) {
                    InlineKind.Plain -> append(part.text)
                    InlineKind.Bold -> withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(part.text) }
                    InlineKind.Italic -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { append(part.text) }
                    InlineKind.Strikethrough -> withStyle(SpanStyle(textDecoration = TextDecoration.LineThrough)) { append(part.text) }
                    InlineKind.Code -> withStyle(SpanStyle(fontFamily = FontFamily.Monospace)) { append(part.text) }
                    InlineKind.Link -> {
                        val url = part.clickableHttpUrl()
                        if (url == null) append(part.text)
                        else withLink(LinkAnnotation.Clickable(url, TextLinkStyles(SpanStyle(color = linkColor, textDecoration = TextDecoration.Underline))) {
                            try { uriHandler.openUri(url) } catch (_: Exception) { openFailed = true }
                        }) { append(part.text) }
                    }
                }
            }
        }
    }
    Column(modifier) {
        Text(annotated, style = style, fontStyle = if (quote) FontStyle.Italic else null)
        if (openFailed) Text("Nie można otworzyć linku.", style = MaterialTheme.typography.labelMedium)
    }
}
