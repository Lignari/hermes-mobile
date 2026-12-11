package org.hermesmobile.app.rich

import org.junit.Assert.*
import org.junit.Test

class RichTextTest {
    @Test fun blockTypesAndUnclosedFence() {
        val d = parseRichText("# T\n> quote\n- item\n1. item\n```kotlin\nval x = 1")
        assertEquals(listOf(BlockKind.Heading, BlockKind.Quote, BlockKind.ListItem, BlockKind.ListItem, BlockKind.Code), d.blocks.map { it.kind })
        assertEquals("val x = 1", d.blocks.last().text)
    }
    @Test fun safeLinksOnly() {
        for (url in listOf("file:///a", "javascript:alert(1)", "https://u:p@host/a", "https://host/\nfoo", "https://", "content://a", "https://host\\evil")) assertNull(url, safeHttpUrl(url))
        assertEquals("HTTPS://example.org/a?q=b", safeHttpUrl("HTTPS://example.org/a?q=b"))
    }
    @Test fun inlineSubset() {
        val parts = parseInline("**bold** *italic* `code` [link](https://example.org)")
        assertEquals(listOf(InlineKind.Bold, InlineKind.Italic, InlineKind.Code, InlineKind.Link), parts.filter { it.kind != InlineKind.Plain }.map { it.kind })
    }
    @Test fun imagesAndHtmlStayInert() {
        assertTrue(parseInline("![x](https://host/a.png) <script>x</script>").none { it.kind == InlineKind.Link })
        assertTrue(parseInline("[x](file:///etc/passwd)").none { it.kind == InlineKind.Link })
    }
    @Test(timeout = 5000) fun adversarialInputIsBounded() {
        for (input in listOf("[".repeat(200000), "*".repeat(200000), "x\n\n".repeat(30000))) {
            val d = parseRichText(input)
            assertTrue(d.truncated)
            assertTrue(d.blocks.size <= MAX_RICH_BLOCKS)
            assertTrue(d.blocks.sumOf { it.text.length } <= MAX_RICH_CHARS)
            assertTrue(parseInline(input).sumOf { it.text.length } <= MAX_RICH_CHARS)
        }
    }
    @Test fun sizeAndTypeLabels() {
        assertEquals("Rozmiar nieznany", attachmentSizeLabel(-1))
        assertEquals("0 B", attachmentSizeLabel(0))
        assertEquals("1.0 KiB", attachmentSizeLabel(1024))
        assertEquals("1.0 MiB", attachmentSizeLabel(1048576))
        assertEquals("Nagranie audio", attachmentTypeLabel("audio/ogg"))
        assertEquals("Film", attachmentTypeLabel("video/mp4"))
        assertEquals("Plik", attachmentTypeLabel("application/octet-stream"))
    }
    @Test fun preparedDocumentIncludesBoundedInlineWork() {
        val d = prepareRichText("# Hello **Hermes**\n\n```\nplain *code*\n```\n\n[x](https://example.org)")
        assertEquals(3, d.blocks.size)
        assertTrue(d.blocks.first().parts.any { it.kind == InlineKind.Bold })
        assertTrue(d.blocks[1].parts.isEmpty())
        assertEquals("plain *code*", d.blocks[1].block.text)
        assertTrue(d.blocks.last().parts.any { it.kind == InlineKind.Link })
        assertFalse(d.truncated)
    }
    @Test fun plainParagraph() {
        assertEquals(listOf(RichBlock(BlockKind.Paragraph, "hello\nworld")), parseRichText("hello\nworld").blocks)
    }
}
