"""Deterministic Polish TTS normalizer, sentence chunker, and PCM16 WAV stitcher.

Implements Sprint A (PRD §8, FR-025, FR-026; ODBIOR §4):
- Pure deterministic projection `speech_text` without altering canonical `raw_text`.
- Zero LLM calls, zero float rounding (Decimal/string arithmetic only), zero raw digits in output.
- Automatic sentence-boundary chunking above 850 chars (up to 32000 chars total) and
  lossless PCM16 WAV concatenation with brief natural sentence pause.
"""
from __future__ import annotations

import datetime as dt
import io
import re
import unicodedata
import wave
from decimal import Decimal

from .voice_studio import (
    MAX_TTS_AUDIO_BYTES,
    MAX_TTS_AUDIO_SECONDS,
    VoiceStudioUnavailable,
    validate_pcm16_audio,
)

MAX_TTS_SOURCE_CHARS = 32000
MAX_TTS_NORMALIZED_CHARS = 96000
MAX_TTS_TOTAL_CHARS = MAX_TTS_NORMALIZED_CHARS
MAX_TTS_CHUNK_CHARS = 850
MAX_COMBINED_TTS_BYTES = MAX_TTS_AUDIO_BYTES
MAX_COMBINED_TTS_SECONDS = MAX_TTS_AUDIO_SECONDS

_DIGIT_WORDS = (
    'zero', 'jeden', 'dwa', 'trzy', 'cztery',
    'pięć', 'sześć', 'siedem', 'osiem', 'dziewięć',
)
_UNITS_MASC = (
    '', 'jeden', 'dwa', 'trzy', 'cztery',
    'pięć', 'sześć', 'siedem', 'osiem', 'dziewięć',
)
_UNITS_FEM = (
    '', 'jedna', 'dwie', 'trzy', 'cztery',
    'pięć', 'sześć', 'siedem', 'osiem', 'dziewięć',
)
_TEENS = (
    'dziesięć', 'jedenaście', 'dwanaście', 'trzynaście', 'czternaście',
    'piętnaście', 'szesnaście', 'siedemnaście', 'osiemnaście', 'dziewiętnaście',
)
_TENS = (
    '', 'dziesięć', 'dwadzieścia', 'trzydzieści', 'czterdzieści',
    'pięćdziesiąt', 'sześćdziesiąt', 'siedemdziesiąt', 'osiemdziesiąt', 'dziewięćdziesiąt',
)
_HUNDREDS = (
    '', 'sto', 'dwieście', 'trzysta', 'czterysta',
    'pięćset', 'sześćset', 'siedemset', 'osiemset', 'dziewięćset',
)

_UNITS_GEN = (
    '', 'jednego', 'dwóch', 'trzech', 'czterech',
    'pięciu', 'sześciu', 'siedmiu', 'ośmiu', 'dziewięciu',
)
_TEENS_GEN = (
    'dziesięciu', 'jedenastu', 'dwunastu', 'trzynastu', 'czternastu',
    'piętnastu', 'szesnastu', 'siedemnastu', 'osiemnastu', 'dziewiętnastu',
)
_TENS_GEN = (
    '', 'dziesięciu', 'dwudziestu', 'trzydziestu', 'czterdziestu',
    'pięćdziesięciu', 'sześćdziesięciu', 'siedemdziesięciu', 'osiemdziesięciu', 'dziewięćdziesięciu',
)
_HUNDREDS_GEN = (
    '', 'stu', 'dwustu', 'trzystu', 'czterystu',
    'pięciuset', 'sześciuset', 'siedmiuset', 'ośmiuset', 'dziewięciuset',
)

_ORD_GEN_UNITS = (
    '', 'pierwszego', 'drugiego', 'trzeciego', 'czwartego',
    'piątego', 'szóstego', 'siódmego', 'ósmego', 'dziewiątego',
)
_ORD_GEN_TEENS = (
    'dziesiątego', 'jedenastego', 'dwunastego', 'trzynastego', 'czternastego',
    'piętnastego', 'szesnastego', 'siedemnastego', 'osiemnastego', 'dziewiętnastego',
)
_ORD_GEN_TENS = (
    '', 'dziesiątego', 'dwudziestego', 'trzydziestego', 'czterdziestego',
    'pięćdziesiątego', 'sześćdziesiątego', 'siedemdziesiątego', 'osiemdziesiątego', 'dziewięćdziesiątego',
)

_ORD_HOUR_FEM = (
    'zerowa', 'pierwsza', 'druga', 'trzecia', 'czwarta',
    'piąta', 'szósta', 'siódma', 'ósma', 'dziewiąta',
    'dziesiąta', 'jedenasta', 'dwunasta', 'trzynasta', 'czternasta',
    'piętnasta', 'szesnasta', 'siedemnasta', 'osiemnasta', 'dziewiętnasta',
    'dwudziesta', 'dwudziesta pierwsza', 'dwudziesta druga', 'dwudziesta trzecia',
)

MONTHS_GENITIVE_PL = {
    1: 'stycznia', 2: 'lutego', 3: 'marca', 4: 'kwietnia',
    5: 'maja', 6: 'czerwca', 7: 'lipca', 8: 'sierpnia',
    9: 'września', 10: 'października', 11: 'listopada', 12: 'grudnia',
}

# Unit forms: (one, few, many, genitive_singular, genitive_plural)
_UNIT_FORMS: dict[str, tuple[str, str, str, str, str]] = {
    'km²': ('kilometr kwadratowy', 'kilometry kwadratowe', 'kilometrów kwadratowych', 'kilometra kwadratowego', 'kilometrów kwadratowych'),
    'km2': ('kilometr kwadratowy', 'kilometry kwadratowe', 'kilometrów kwadratowych', 'kilometra kwadratowego', 'kilometrów kwadratowych'),
    'cm²': ('centymetr kwadratowy', 'centymetry kwadratowe', 'centymetrów kwadratowych', 'centymetra kwadratowego', 'centymetrów kwadratowych'),
    'cm2': ('centymetr kwadratowy', 'centymetry kwadratowe', 'centymetrów kwadratowych', 'centymetra kwadratowego', 'centymetrów kwadratowych'),
    'm²': ('metr kwadratowy', 'metry kwadratowe', 'metrów kwadratowych', 'metra kwadratowego', 'metrów kwadratowych'),
    'm2': ('metr kwadratowy', 'metry kwadratowe', 'metrów kwadratowych', 'metra kwadratowego', 'metrów kwadratowych'),
    'm³': ('metr sześcienny', 'metry sześcienne', 'metrów sześciennych', 'metra sześciennego', 'metrów sześciennych'),
    'm3': ('metr sześcienny', 'metry sześcienne', 'metrów sześciennych', 'metra sześciennego', 'metrów sześciennych'),
    'm': ('metr', 'metry', 'metrów', 'metra', 'metrów'),
    'cm': ('centymetr', 'centymetry', 'centymetrów', 'centymetra', 'centymetrów'),
    'mm': ('milimetr', 'milimetry', 'milimetrów', 'milimetra', 'milimetrów'),
    'km': ('kilometr', 'kilometry', 'kilometrów', 'kilometra', 'kilometrów'),
    'kg': ('kilogram', 'kilogramy', 'kilogramów', 'kilograma', 'kilogramów'),
    'g': ('gram', 'gramy', 'gramów', 'grama', 'gramów'),
    'mg': ('miligram', 'miligramy', 'miligramów', 'miligrama', 'miligramów'),
    'l': ('litr', 'litry', 'litrów', 'litra', 'litrów'),
    'ml': ('mililitr', 'mililitry', 'mililitrów', 'mililitra', 'mililitrów'),
    's': ('sekunda', 'sekundy', 'sekund', 'sekundy', 'sekund'),
    'sek': ('sekunda', 'sekundy', 'sekund', 'sekundy', 'sekund'),
    'min': ('minuta', 'minuty', 'minut', 'minuty', 'minut'),
    'h': ('godzina', 'godziny', 'godzin', 'godziny', 'godzin'),
    'godz': ('godzina', 'godziny', 'godzin', 'godziny', 'godzin'),
    'ms': ('milisekunda', 'milisekundy', 'milisekund', 'milisekundy', 'milisekund'),
    '°C': ('stopień Celsjusza', 'stopnie Celsjusza', 'stopni Celsjusza', 'stopnia Celsjusza', 'stopni Celsjusza'),
    'KB': ('kilobajt', 'kilobajty', 'kilobajtów', 'kilobajta', 'kilobajtów'),
    'MB': ('megabajt', 'megabajty', 'megabajtów', 'megabajta', 'megabajtów'),
    'GB': ('gigabajt', 'gigabajty', 'gigabajtów', 'gigabajta', 'gigabajtów'),
    'TB': ('terabajt', 'terabajty', 'terabajtów', 'terabajta', 'terabajtów'),
    'KiB': ('kibibajt', 'kibibajty', 'kibibajtów', 'kibibajta', 'kibibajtów'),
    'MiB': ('mebibajt', 'mebibajty', 'mebibajtów', 'mebibajta', 'mebibajtów'),
    'GiB': ('gibibajt', 'gibibajty', 'gibibajtów', 'gibibajta', 'gibibajtów'),
}
_ORD_GEN_HUNDREDS = {
    1: 'setnego', 2: 'dwusetnego', 3: 'trzysetnego', 4: 'czterysetnego', 5: 'pięćsetnego',
    6: 'sześćsetnego', 7: 'siedemsetnego', 8: 'osiemsetnego', 9: 'dziewięćsetnego',
}
_FEMININE_UNITS = frozenset({'s', 'sek', 'min', 'h', 'godz', 'ms'})
_UNIT_ALT = '|'.join(re.escape(k) for k in sorted(_UNIT_FORMS, key=len, reverse=True))


def plural_pl(n: int, one: str, few: str, many: str) -> str:
    v = abs(n)
    if v == 1:
        return one
    if v % 10 in (2, 3, 4) and v % 100 not in (12, 13, 14):
        return few
    return many


def spell_digits(text: str) -> str:
    words: list[str] = []
    for ch in text:
        if ch.isdigit():
            try:
                d = unicodedata.digit(ch)
            except ValueError:
                continue
            if 0 <= d <= 9:
                words.append(_DIGIT_WORDS[d])
    return ' '.join(words)


def _group_pl(n: int, *, feminine: bool = False, standalone: bool = True) -> str:
    parts: list[str] = []
    h, rem = divmod(n, 100)
    if h:
        parts.append(_HUNDREDS[h])
    if 10 <= rem <= 19:
        parts.append(_TEENS[rem - 10])
    else:
        t, u = divmod(rem, 10)
        if t:
            parts.append(_TENS[t])
        if u:
            if u == 1:
                parts.append('jedna' if (feminine and standalone and h == 0 and t == 0) else 'jeden')
            elif u == 2:
                parts.append('dwie' if feminine else 'dwa')
            else:
                parts.append(_UNITS_MASC[u])
    return ' '.join(parts)


def cardinal_pl(n: int, *, feminine: bool = False) -> str:
    if n == 0:
        return 'zero'
    if n < 0:
        return 'minus ' + cardinal_pl(-n, feminine=feminine)
    if n >= 10**12:
        return spell_digits(str(n))

    parts: list[str] = []
    scales = (
        (10**9, 'miliard', 'miliardy', 'miliardów'),
        (10**6, 'milion', 'miliony', 'milionów'),
        (10**3, 'tysiąc', 'tysiące', 'tysięcy'),
    )
    rem = n
    for divisor, one, few, many in scales:
        chunk, rem = divmod(rem, divisor)
        if chunk == 0:
            continue
        if chunk == 1:
            parts.append(one)
        else:
            parts.append(_group_pl(chunk))
            parts.append(plural_pl(chunk, one, few, many))
    if rem:
        parts.append(_group_pl(rem, feminine=feminine, standalone=not parts))
    return ' '.join(parts)


def _genitive_group_pl(n: int, *, feminine: bool = False, standalone: bool = True) -> str:
    parts: list[str] = []
    h, rem = divmod(n, 100)
    if h:
        parts.append(_HUNDREDS_GEN[h])
    if 10 <= rem <= 19:
        parts.append(_TEENS_GEN[rem - 10])
    else:
        t, u = divmod(rem, 10)
        if t:
            parts.append(_TENS_GEN[t])
        if u:
            if u == 1:
                if standalone and h == 0 and t == 0:
                    parts.append('jednej' if feminine else 'jednego')
                else:
                    parts.append('jeden')
            else:
                parts.append(_UNITS_GEN[u])
    return ' '.join(parts)


def genitive_cardinal_pl(n: int, *, feminine: bool = False) -> str:
    if n == 0:
        return 'zera'
    if n < 0:
        return 'minus ' + genitive_cardinal_pl(-n, feminine=feminine)
    if n >= 10**6:
        return cardinal_pl(n, feminine=feminine)
    if n >= 1000:
        thousands, rem = divmod(n, 1000)
        parts: list[str] = []
        if thousands == 1:
            parts.append('tysiąca')
        else:
            parts.append(f'{_genitive_group_pl(thousands)} tysięcy')
        if rem:
            parts.append(_genitive_group_pl(rem, feminine=feminine, standalone=False))
        return ' '.join(parts)
    return _genitive_group_pl(n, feminine=feminine, standalone=True)


def ordinal_genitive_masc_pl(n: int) -> str:
    if not 1 <= n <= 99:
        return cardinal_pl(n)
    if n < 10:
        return _ORD_GEN_UNITS[n]
    if n < 20:
        return _ORD_GEN_TEENS[n - 10]
    t, u = divmod(n, 10)
    if u == 0:
        return _ORD_GEN_TENS[t]
    return f'{_ORD_GEN_TENS[t]} {_ORD_GEN_UNITS[u]}'


def ordinal_hour_fem_pl(h: int) -> str:
    if 0 <= h <= 23:
        return _ORD_HOUR_FEM[h]
    return cardinal_pl(h)


def year_genitive_pl(year: int) -> str:
    if year == 1000:
        return 'tysięcznego roku'
    if year == 2000:
        return 'dwutysięcznego roku'
    if 2001 <= year <= 2099:
        return f'dwa tysiące {ordinal_genitive_masc_pl(year - 2000)} roku'
    if 1901 <= year <= 1999:
        return f'tysiąc dziewięćset {ordinal_genitive_masc_pl(year - 1900)} roku'
    century_base, rem = divmod(year, 100)
    if rem == 0:
        thousands, hundreds = divmod(century_base, 10)
        if thousands == 1 and hundreds in _ORD_GEN_HUNDREDS:
            return f'tysiąc {_ORD_GEN_HUNDREDS[hundreds]} roku'
        if thousands == 2 and hundreds in _ORD_GEN_HUNDREDS:
            return f'dwa tysiące {_ORD_GEN_HUNDREDS[hundreds]} roku'
        return f'{cardinal_pl(year)} roku'
    return f'{cardinal_pl(century_base * 100)} {ordinal_genitive_masc_pl(rem)} roku'


def _part_word_or_digits(part: str) -> str:
    if len(part) > 1 and part.startswith('0'):
        return spell_digits(part)
    return cardinal_pl(int(part))


def _speak_decimal_str(sign: str, int_part: str, frac_part: str) -> str:
    prefix = 'minus ' if sign == '-' else ''
    int_words = spell_digits(int_part) if (len(int_part) > 1 and int_part.startswith('0')) else cardinal_pl(int(int_part))
    if len(frac_part) <= 2 and not frac_part.startswith('0') and not frac_part.endswith('0'):
        frac_words = cardinal_pl(int(frac_part))
    else:
        frac_words = spell_digits(frac_part)
    return f'{prefix}{int_words} przecinek {frac_words}'


def _normalize_unicode_digits(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if '0' <= ch <= '9':
            out.append(ch)
        elif ch.isdigit():
            try:
                out.append(str(unicodedata.digit(ch)))
            except ValueError:
                out.append(ch)
        else:
            out.append(ch)
    return ''.join(out)


def _spell_path_or_hash(token: str) -> str:
    parts: list[str] = []
    buf: list[str] = []
    for ch in token:
        if ch.isdigit():
            if buf:
                parts.append(''.join(buf))
                buf.clear()
            parts.append(_DIGIT_WORDS[int(ch)])
        elif ch in ('/', '\\'):
            if buf:
                parts.append(''.join(buf))
                buf.clear()
            parts.append('ukośnik')
        elif ch == '.':
            if buf:
                parts.append(''.join(buf))
                buf.clear()
            parts.append('kropka')
        elif ch == ':':
            if buf:
                parts.append(''.join(buf))
                buf.clear()
            parts.append('dwukropek')
        elif ch in ('_', '-'):
            if buf:
                parts.append(''.join(buf))
                buf.clear()
        else:
            buf.append(ch)
    if buf:
        parts.append(''.join(buf))
    return ' '.join(parts)


_RE_PATH_WITH_DIGITS = re.compile(
    r'(?:[A-Za-z]:\\|(?<![A-Za-z0-9])/(?=[A-Za-z0-9._-]))[^\s,;\])}]*\d[^\s,;\])}]*'
)
_RE_HEX_HASH = re.compile(
    r'\b(?:0[xX][0-9a-fA-F]{4,}|(?=[0-9a-fA-F]{8,}\b)(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,})\b'
)
_RE_VERSION = re.compile(r'\b([vV]?)(\d+(?:\.\d+){2,})\b')
_RE_AMBIG_SLASH_DATE = re.compile(r'\b(\d{2})/(\d{2})/(\d{2})\b')
_RE_DOT_DATE = re.compile(r'\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b')
_RE_ISO_DATE = re.compile(r'\b(\d{4})-(\d{2})-(\d{2})\b')
_RE_TIME = re.compile(r'\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b')
_GROUPED_OR_PLAIN_INT = r'(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)'
_RE_CURRENCY = re.compile(
    rf'(?<![^\W_.,-])(-?)({_GROUPED_OR_PLAIN_INT})(?:[,.](\d+))?[ \u00a0\u202f]*(zł|PLN|EUR|USD|€|\$)(?![^\W\d_])'
)
_RE_PERCENT = re.compile(rf'(?<![^\W_.,-])(-?)({_GROUPED_OR_PLAIN_INT})(?:[,.](\d+))?[ \u00a0\u202f]*%')
_RANGE_ENDPOINT = rf'([-−+]?)({_GROUPED_OR_PLAIN_INT})(?:[,.](\d+))?'
_RE_UNIT_RANGE = re.compile(
    rf'(?<![^\W_])(?<!\d[.,]){_RANGE_ENDPOINT}[ \u00a0\u202f]*[–—-][ \u00a0\u202f]*'
    rf'{_RANGE_ENDPOINT}[ \u00a0\u202f]*({_UNIT_ALT})(?![^\W\d_])'
)
_RE_UNIT_SINGLE = re.compile(
    rf'(?<![^\W_.,-])(-?)({_GROUPED_OR_PLAIN_INT})(?:[,.](\d+))?[ \u00a0\u202f]*({_UNIT_ALT})(?![^\W\d_])'
)
_RE_BANK_OR_PHONE = re.compile(
    r'(?:\+\d{2}(?:[ \u00a0-]\d{2,4}){2,}|\b\d{2}(?:[ \u00a0]\d{4}){6}\b|\b\d{3}-\d{3}-\d{3}\b|\b\d{9,}\b)'
)
_RE_LEADING_ZERO_ID = re.compile(r'\b0\d+\b')
_RE_DECIMAL = re.compile(rf'(?<![^\W_])(-?)({_GROUPED_OR_PLAIN_INT})[,.](\d+)(?![^\W_])')
_RE_GROUPED_INT = re.compile(r'(?<![^\W_])(-?)(\d{1,3}(?:[ \u00a0\u202f]\d{3})+)(?![^\W_])')
_RE_PLAIN_INT = re.compile(r'(?<![^\W_])(-?)(\d+)(?![^\W_])')


def is_incomplete_numeric_fragment(text: str) -> bool:
    """Return True when a streaming fragment ends mid-number/date (e.g. '12.', '21.10.', '14:')."""
    stripped = text.strip()
    if not stripped:
        return False
    return re.search(r'(?:^|\s)\d+(?:[.,:]\d+)*[.,:]$', stripped) is not None


def normalize_polish_tts(raw_text: str) -> str:
    """Deterministic Polish TTS projection (FR-026). Never mutates raw_text; outputs zero raw digits."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return ''

    text = raw_text.replace('\r\n', '\n').replace('\r', '\n').replace('\u2028', '\n').replace('\u2029', '\n')
    text = text.translate({
        0xFEFF: None,
        0x200B: None,
        0x200C: None,
        0x200D: None,
        0x200E: None,
        0x200F: None,
        0x2060: None,
        0xFE0E: None,
        0xFE0F: None,
        0x0009: ' ',
    })
    text = ''.join(
        ch for ch in text
        if ch == '\n' or (ord(ch) >= 32 and not (0x7F <= ord(ch) <= 0x9F))
    )
    text = re.sub(r'(?m)^\s*```[A-Za-z0-9_+-]*\s*$', '', text)
    text = re.sub(r'(?m)^\s*[-*_═─━]{3,}\s*$', '', text)
    text = re.sub(r'(?m)^\s*MEDIA:[^\n]*\n?', '', text)
    text = re.sub(r'\[([^\]]+)\]\(https?://[^)\s]+\)', r'\1', text)
    text = re.sub(r'https?://\S+', '', text)
    text = re.sub(r'(?m)^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*$', '', text)
    text = re.sub(r'(?m)^\s*#{1,6}\s+', '', text)
    text = text.replace('**', '').replace('__', '').replace('`', '')
    text = text.replace('|', ', ')

    text = _normalize_unicode_digits(text)

    # 1. Paths and hex hashes containing digits
    text = _RE_PATH_WITH_DIGITS.sub(lambda m: _spell_path_or_hash(m.group(0)), text)
    text = _RE_HEX_HASH.sub(lambda m: _spell_path_or_hash(m.group(0)), text)

    # 2. Ambiguous DD/MM/YY slash dates (never guess order/century)
    def _repl_ambig_slash(m: re.Match) -> str:
        return ' ukośnik '.join(_part_word_or_digits(m.group(i)) for i in (1, 2, 3))

    text = _RE_AMBIG_SLASH_DATE.sub(_repl_ambig_slash, text)

    # 3. Dot dates DD.MM.YYYY (validated against real calendar; must run BEFORE software versions)
    def _repl_dot_date(m: re.Match) -> str:
        d_s, m_s, y_s = m.group(1), m.group(2), m.group(3)
        day, month, year = int(d_s), int(m_s), int(y_s)
        if 1000 <= year <= 2999:
            try:
                dt.date(year, month, day)
                return f'{ordinal_genitive_masc_pl(day)} {MONTHS_GENITIVE_PL[month]} {year_genitive_pl(year)}'
            except ValueError:
                pass
        return f'{_part_word_or_digits(d_s)} kropka {_part_word_or_digits(m_s)} kropka {cardinal_pl(year)}'

    text = _RE_DOT_DATE.sub(_repl_dot_date, text)

    # 4. ISO dates YYYY-MM-DD (validated against real calendar)
    def _repl_iso_date(m: re.Match) -> str:
        y_s, m_s, d_s = m.group(1), m.group(2), m.group(3)
        year, month, day = int(y_s), int(m_s), int(d_s)
        if 1000 <= year <= 2999:
            try:
                dt.date(year, month, day)
                return f'{ordinal_genitive_masc_pl(day)} {MONTHS_GENITIVE_PL[month]} {year_genitive_pl(year)}'
            except ValueError:
                pass
        return f'{cardinal_pl(year)} myślnik {_part_word_or_digits(m_s)} myślnik {_part_word_or_digits(d_s)}'

    text = _RE_ISO_DATE.sub(_repl_iso_date, text)

    # 5. Software versions (e.g. v2.3.10, 0.2.27)
    def _repl_version(m: re.Match) -> str:
        prefix = 'wersja ' if m.group(1) else ''
        parts = m.group(2).split('.')
        return prefix + ' kropka '.join(_part_word_or_digits(p) for p in parts)

    text = _RE_VERSION.sub(_repl_version, text)

    # 6. Times HH:MM(:SS)
    def _repl_time(m: re.Match) -> str:
        h_s, m_s, s_s = m.group(1), m.group(2), m.group(3)
        h, minute = int(h_s), int(m_s)
        sec = int(s_s) if s_s is not None else None
        if 0 <= h <= 23 and 0 <= minute <= 59 and (sec is None or 0 <= sec <= 59):
            if minute == 0:
                min_words = 'zero zero'
            elif minute < 10:
                min_words = f'zero {cardinal_pl(minute)}'
            else:
                min_words = cardinal_pl(minute)
            res = f'{ordinal_hour_fem_pl(h)} {min_words}'
            if sec is not None:
                res += f' i {cardinal_pl(sec, feminine=True)} {plural_pl(sec, "sekunda", "sekundy", "sekund")}'
            return res
        parts = [_part_word_or_digits(h_s), _part_word_or_digits(m_s)]
        if s_s is not None:
            parts.append(_part_word_or_digits(s_s))
        return ' dwukropek '.join(parts)

    text = _RE_TIME.sub(_repl_time, text)

    # 7. Currency amounts (Decimal, zero float)
    def _repl_currency(m: re.Match) -> str:
        sign = m.group(1)
        whole_clean = re.sub(r'[ \u00a0\u202f]', '', m.group(2))
        frac_s = m.group(3)
        sym = m.group(4)
        if len(whole_clean) > 18 or (frac_s is not None and len(frac_s) > 18):
            return m.group(0)
        # High-precision currency (>2 decimal digits, e.g. 0,005 PLN) -> speak full decimal value cleanly.
        if frac_s is not None and len(frac_s) > 2:
            if sym in ('zł', 'PLN'):
                gen_major = 'złotych'
            elif sym in ('EUR', '€'):
                gen_major = 'euro'
            else:
                gen_major = 'dolarów'
            return f'{_speak_decimal_str(sign, whole_clean, frac_s)} {gen_major}'
        dec_str = f'{sign}{whole_clean}' + (f'.{frac_s}' if frac_s is not None else '')
        val = Decimal(dec_str)
        neg = val < 0
        abs_val = -val if neg else val
        whole = int(abs_val)
        cents = int((abs_val - Decimal(whole)) * Decimal(100)) if frac_s is not None else 0

        if sym in ('zł', 'PLN'):
            major = plural_pl(whole, 'złoty', 'złote', 'złotych')
            minor = plural_pl(cents, 'grosz', 'grosze', 'groszy')
        elif sym in ('EUR', '€'):
            major = 'euro'
            minor = plural_pl(cents, 'cent', 'centy', 'centów')
        else:
            major = plural_pl(whole, 'dolar', 'dolary', 'dolarów')
            minor = plural_pl(cents, 'cent', 'centy', 'centów')

        prefix = 'minus ' if neg else ''
        res = f'{prefix}{cardinal_pl(whole)} {major}'
        if frac_s is not None and cents > 0:
            res += f' i {cardinal_pl(cents)} {minor}'
        return res

    text = _RE_CURRENCY.sub(_repl_currency, text)

    # 8. Percentages
    def _repl_percent(m: re.Match) -> str:
        sign = m.group(1)
        int_s = re.sub(r'[ \u00a0\u202f]', '', m.group(2))
        frac_s = m.group(3)
        if len(int_s) > 18 or (frac_s is not None and len(frac_s) > 18):
            return m.group(0)
        prefix = 'minus ' if sign == '-' else ''
        if frac_s == '5':
            whole = int(int_s)
            if whole == 0:
                return f'{prefix}pół procent'
            return f'{prefix}{cardinal_pl(whole)} i pół procent'
        if frac_s is not None:
            return f'{_speak_decimal_str(sign, int_s, frac_s)} procent'
        return f'{prefix}{cardinal_pl(int(int_s))} procent'

    text = _RE_PERCENT.sub(_repl_percent, text)

    # 9. Ranges with units vs negative/single values with units
    def _repl_unit_range(m: re.Match) -> str:
        sign_a, a, frac_a, sign_b, b, frac_b, unit = m.groups()
        a = re.sub(r'[ \u00a0\u202f]', '', a)
        b = re.sub(r'[ \u00a0\u202f]', '', b)
        if any(len(part) > 18 for part in (a, b, frac_a or '', frac_b or '')):
            return m.group(0)
        fem = unit in _FEMININE_UNITS
        gen_sg, gen_pl = _UNIT_FORMS[unit][3:5]
        gen_unit = gen_sg if frac_b is not None or int(b) == 1 else gen_pl

        def endpoint(sign: str, digits: str, fraction: str | None) -> str:
            prefix = 'minus ' if sign in ('-', '−') else 'plus ' if sign == '+' else ''
            if fraction is None:
                return prefix + genitive_cardinal_pl(int(digits), feminine=fem)
            if digits == '1' and fraction == '5':
                return prefix + ('półtorej' if fem else 'półtora')
            return prefix + _speak_decimal_str('', digits, fraction)

        has_od = re.search(r'(?i)(?<![^\W\d_])od[ \u00a0\u202f\n]+$', text[:m.start()]) is not None
        prefix = '' if has_od else 'od '
        return f'{prefix}{endpoint(sign_a, a, frac_a)} do {endpoint(sign_b, b, frac_b)} {gen_unit}'

    text = _RE_UNIT_RANGE.sub(_repl_unit_range, text)

    def _repl_unit_single(m: re.Match) -> str:
        sign = m.group(1)
        int_s = re.sub(r'[ \u00a0\u202f]', '', m.group(2))
        frac_s, unit = m.group(3), m.group(4)
        if len(int_s) > 18 or (frac_s is not None and len(frac_s) > 18):
            return m.group(0)
        one, few, many, gen_sg, _gen_pl = _UNIT_FORMS[unit]
        if frac_s is not None:
            return f'{_speak_decimal_str(sign, int_s, frac_s)} {gen_sg}'
        n = int(int_s)
        fem = unit in _FEMININE_UNITS
        prefix = 'minus ' if sign == '-' else ''
        return f'{prefix}{cardinal_pl(n, feminine=fem)} {plural_pl(n, one, few, many)}'

    text = _RE_UNIT_SINGLE.sub(_repl_unit_single, text)

    # 10. Phone numbers and long bank account numbers
    def _repl_phone_or_bank(m: re.Match) -> str:
        raw = m.group(0)
        prefix = 'plus ' if raw.startswith('+') else ''
        return prefix + spell_digits(raw)

    text = _RE_BANK_OR_PHONE.sub(_repl_phone_or_bank, text)

    # 11. Decimal numbers (exact Decimal/string precision, never float; must run BEFORE leading-zero IDs)
    def _repl_decimal(m: re.Match) -> str:
        int_s = re.sub(r'[ \u00a0\u202f]', '', m.group(2))
        frac_s = m.group(3)
        if len(int_s) > 18 or len(frac_s) > 18:
            return m.group(0)
        return _speak_decimal_str(m.group(1), int_s, frac_s)

    text = _RE_DECIMAL.sub(_repl_decimal, text)

    # 12. Leading-zero identifiers (e.g. 0007)
    text = _RE_LEADING_ZERO_ID.sub(lambda m: spell_digits(m.group(0)), text)

    # 13. Space-grouped and plain integers
    def _repl_grouped_int(m: re.Match) -> str:
        sign = m.group(1)
        clean = re.sub(r'[ \u00a0\u202f]', '', m.group(2))
        if len(clean) > 18:
            return spell_digits(clean)
        prefix = 'minus ' if sign == '-' else ''
        return prefix + cardinal_pl(int(clean))

    text = _RE_GROUPED_INT.sub(_repl_grouped_int, text)

    def _repl_plain_int(m: re.Match) -> str:
        sign, digits = m.group(1), m.group(2)
        if len(digits) > 18:
            return spell_digits(digits)
        prefix = 'minus ' if sign == '-' else ''
        return prefix + cardinal_pl(int(digits))

    text = _RE_PLAIN_INT.sub(_repl_plain_int, text)

    # 14. Final digit-free safety sweep (e.g. IR-1 or arbitrary codes)
    if any(ch.isdigit() for ch in text):
        text = re.sub(r'\d', lambda m: f' {_DIGIT_WORDS[int(m.group(0))]} ', text)

    text = ''.join(
        ch if ch == '\n' else (' ' if unicodedata.category(ch) in ('So', 'Cc', 'Cf') else ch)
        for ch in text
    )
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    text = re.sub(r'\n{2,}', '\n', text)
    return text.strip()


def _split_oversized_segment(segment: str, max_chars: int) -> list[str]:
    if len(segment) <= max_chars:
        return [segment]
    # Try clause boundaries first
    clauses = re.split(r'(?<=[,;:])\s+', segment)
    if len(clauses) > 1:
        packed = _pack_segments(clauses, max_chars, joiner=' ')
        if all(len(c) <= max_chars for c in packed):
            return packed
    # Fall back to whitespace boundaries
    words = segment.split()
    out: list[str] = []
    cur = ''
    for word in words:
        if len(word) > max_chars:
            if cur:
                out.append(cur)
                cur = ''
            for i in range(0, len(word), max_chars):
                out.append(word[i:i + max_chars])
            continue
        candidate = f'{cur} {word}' if cur else word
        if len(candidate) <= max_chars:
            cur = candidate
        else:
            if cur:
                out.append(cur)
            cur = word
    if cur:
        out.append(cur)
    return out


def _pack_segments(segments: list[str], max_chars: int, *, joiner: str) -> list[str]:
    chunks: list[str] = []
    cur = ''
    for raw_seg in segments:
        seg = raw_seg.strip()
        if not seg:
            continue
        if len(seg) > max_chars:
            if cur:
                chunks.append(cur)
                cur = ''
            chunks.extend(_split_oversized_segment(seg, max_chars))
            continue
        candidate = f'{cur}{joiner}{seg}' if cur else seg
        if len(candidate) <= max_chars:
            cur = candidate
        else:
            if cur:
                chunks.append(cur)
            cur = seg
    if cur:
        chunks.append(cur)
    return chunks


def split_tts_chunks(speech_text: str, max_chars: int = MAX_TTS_CHUNK_CHARS) -> list[str]:
    """Split long normalized speech text along paragraph/sentence boundaries without losing content."""
    cleaned = speech_text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned] if any(ch.isalnum() for ch in cleaned) else []

    paragraphs = [p.strip() for p in re.split(r'\n+', cleaned) if p.strip()]
    sentences: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            sentences.append(para)
        else:
            parts = [s.strip() for s in re.split(r'(?<=[.!?…])\s+', para) if s.strip()]
            sentences.extend(parts)
    return [c for c in _pack_segments(sentences, max_chars, joiner=' ') if any(ch.isalnum() for ch in c)]


class WavConcatAccumulator:
    """Incrementally validates and accumulates PCM16 WAV chunks enforcing duration/size caps early."""

    def __init__(self, *, pause_ms: int = 120):
        self.pause_ms = pause_ms
        self._params: tuple[int, int, int] | None = None
        self._raw_chunks: list[bytes] = []
        self._pcm_parts: list[bytes] = []
        self._total_frames = 0
        self._total_pcm_bytes = 0

    def has_budget_for_another(self) -> bool:
        if self._params is None:
            return True
        ch, sw, rate = self._params
        pause_frames = int(rate * self.pause_ms / 1000) if self.pause_ms > 0 else 0
        next_frames = self._total_frames + pause_frames + 1
        next_bytes = self._total_pcm_bytes + (pause_frames + 1) * ch * sw + 44
        return next_frames <= rate * MAX_COMBINED_TTS_SECONDS and next_bytes <= MAX_COMBINED_TTS_BYTES

    def add_chunk(self, chunk: bytes) -> None:
        try:
            validate_pcm16_audio(
                chunk,
                max_bytes=MAX_COMBINED_TTS_BYTES,
                max_seconds=MAX_COMBINED_TTS_SECONDS,
            )
            with wave.open(io.BytesIO(chunk), 'rb') as src:
                ch, sw, rate = src.getnchannels(), src.getsampwidth(), src.getframerate()
                frames_count = src.getnframes()
                raw_pcm = src.readframes(frames_count)
        except (ValueError, wave.Error, EOFError) as exc:
            raise VoiceStudioUnavailable('Nieprawidłowy segment WAV z silnika TTS.') from exc

        if self._params is None:
            self._params = (ch, sw, rate)
        elif self._params != (ch, sw, rate):
            raise VoiceStudioUnavailable('Niespójne parametry audio między segmentami TTS.')

        if self._pcm_parts and self.pause_ms > 0:
            pause_frames = int(rate * self.pause_ms / 1000)
            if pause_frames > 0:
                pause_bytes = pause_frames * ch * sw
                self._pcm_parts.append(b'\x00' * pause_bytes)
                self._total_frames += pause_frames
                self._total_pcm_bytes += pause_bytes

        self._raw_chunks.append(chunk)
        self._pcm_parts.append(raw_pcm)
        self._total_frames += frames_count
        self._total_pcm_bytes += len(raw_pcm)

        if self._total_frames > rate * MAX_COMBINED_TTS_SECONDS:
            raise VoiceStudioUnavailable(f'Łączne nagranie TTS przekracza maksymalny czas {MAX_COMBINED_TTS_SECONDS} sekund.')
        if self._total_pcm_bytes + 44 > MAX_COMBINED_TTS_BYTES:
            raise VoiceStudioUnavailable('Łączne nagranie TTS przekracza maksymalny rozmiar 24 MiB.')

    def build(self) -> bytes:
        if not self._raw_chunks or self._params is None:
            raise VoiceStudioUnavailable('Brak segmentów audio do połączenia.')
        if len(self._raw_chunks) == 1:
            return self._raw_chunks[0]
        ch, sw, rate = self._params
        combined_pcm = b''.join(self._pcm_parts)
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as out:
            out.setnchannels(ch)
            out.setsampwidth(sw)
            out.setframerate(rate)
            out.writeframes(combined_pcm)
        result = buf.getvalue()
        validate_pcm16_audio(
            result,
            max_bytes=MAX_COMBINED_TTS_BYTES,
            max_seconds=MAX_COMBINED_TTS_SECONDS,
        )
        return result


def concat_pcm16_wavs(wav_chunks: list[bytes], *, pause_ms: int = 120) -> bytes:
    """Concatenate validated PCM16 WAV chunks into a single bounded RIFF PCM16 WAV."""
    if not wav_chunks:
        raise VoiceStudioUnavailable('Brak segmentów audio do połączenia.')
    acc = WavConcatAccumulator(pause_ms=pause_ms)
    for chunk in wav_chunks:
        acc.add_chunk(chunk)
    return acc.build()
