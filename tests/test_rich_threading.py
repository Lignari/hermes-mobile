from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_inline_parsing_is_not_executed_during_main_thread_composition():
    source = (ROOT / 'android/app/src/main/kotlin/org/hermesmobile/app/rich/RichMessage.kt').read_text(encoding='utf-8')
    inline_composable = source.split('private fun InlineText(', 1)[1]
    assert 'parseInline(' not in inline_composable, 'Inline Markdown still parses on the Compose Main thread'
    assert 'withContext(Dispatchers.Default) { prepareRichText(text) }' in source
