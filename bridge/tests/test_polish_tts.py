"""Sprint A tests: deterministic Polish TTS normalizer (ODBIOR §4, T-059..T-062) and WAV chunking."""
from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hermes_mobile_bridge.polish_tts import (
    MAX_TTS_CHUNK_CHARS,
    concat_pcm16_wavs,
    is_incomplete_numeric_fragment,
    normalize_polish_tts,
    split_tts_chunks,
)
from hermes_mobile_bridge.voice_http import VoiceHTTP
from hermes_mobile_bridge.voice_inbox import VoiceInbox, VoiceScope
from hermes_mobile_bridge.voice_providers import RoutedVoiceProcessor, VoiceProviderStore
from hermes_mobile_bridge.voice_studio import VoiceStudioUnavailable


def _make_wav(samples: int = 800, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes((b'\x01\x00' * channels) * samples)
    return buf.getvalue()


@pytest.mark.parametrize(('raw', 'expected'), [
    ('0', 'zero'),
    ('1', 'jeden'),
    ('-12', 'minus dwanaście'),
    ('2 zł', 'dwa złote'),
    ('5 zł', 'pięć złotych'),
    ('12 zł', 'dwanaście złotych'),
    ('22 zł', 'dwadzieścia dwa złote'),
    ('1,01 zł', 'jeden złoty i jeden grosz'),
    ('1 249,50 zł', 'tysiąc dwieście czterdzieści dziewięć złotych i pięćdziesiąt groszy'),
    ('1\u00a0249,50\u00a0zł', 'tysiąc dwieście czterdzieści dziewięć złotych i pięćdziesiąt groszy'),
    ('0,001230', 'zero przecinek zero zero jeden dwa trzy zero'),
    ('12,5%', 'dwanaście i pół procent'),
    ('21.10.2026', 'dwudziestego pierwszego października dwa tysiące dwudziestego szóstego roku'),
    ('dnia 27.10.2026', 'dnia dwudziestego siódmego października dwa tysiące dwudziestego szóstego roku'),
    ('2026-10-27', 'dwudziestego siódmego października dwa tysiące dwudziestego szóstego roku'),
    ('14:30', 'czternasta trzydzieści'),
    ('0007', 'zero zero zero siedem'),
    ('v2.3.10', 'wersja dwa kropka trzy kropka dziesięć'),
    ('10–12 m', 'od dziesięciu do dwunastu metrów'),
    ('-10 m', 'minus dziesięć metrów'),
    ('2.05 kg', 'dwa przecinek zero pięć kilograma'),
    ('-2.05 kg', 'minus dwa przecinek zero pięć kilograma'),
    ('0,005 PLN', 'zero przecinek zero zero pięć złotych'),
    ('-0,005 PLN', 'minus zero przecinek zero zero pięć złotych'),
    ('12.50 zł', 'dwanaście złotych i pięćdziesiąt groszy'),
])
def test_odbior_corpus_exact_polish_inflection(raw: str, expected: str):
    out = normalize_polish_tts(raw)
    assert out == expected
    assert not any(ch.isdigit() for ch in out)


def test_ambiguous_and_invalid_dates_never_guess_or_fix_calendar():
    ambig = normalize_polish_tts('03/04/26')
    assert ambig == 'zero trzy ukośnik zero cztery ukośnik dwadzieścia sześć'
    assert 'kwietnia' not in ambig and 'marca' not in ambig
    assert not any(ch.isdigit() for ch in ambig)

    invalid = normalize_polish_tts('31.04.2026')
    assert 'kwietnia' not in invalid and 'maja' not in invalid
    assert 'trzydzieści jeden kropka zero cztery' in invalid
    assert not any(ch.isdigit() for ch in invalid)

    invalid_iso = normalize_polish_tts('2026-02-30')
    assert 'lutego' not in invalid_iso and 'marca' not in invalid_iso
    assert not any(ch.isdigit() for ch in invalid_iso)


def test_phone_bank_hash_path_unicode_and_empty():
    phone = normalize_polish_tts('+48 601 234 567')
    assert phone == 'plus cztery osiem sześć zero jeden dwa trzy cztery pięć sześć siedem'
    assert not any(ch.isdigit() for ch in phone)

    bank = normalize_polish_tts('02 1020 5558 1111 1234 5678 9000')
    assert bank.startswith('zero dwa jeden zero dwa zero')
    assert bank.endswith('dziewięć zero zero zero')
    assert not any(ch.isdigit() for ch in bank)

    path_out = normalize_polish_tts(r'Plik C:\Users\test-user\123\raport_2.txt i hash b63f0cee0dc3.')
    assert 'jeden dwa trzy' in path_out
    assert not any(ch.isdigit() for ch in path_out)

    # Arabic-Indic and full-width Unicode digits
    uni = normalize_polish_tts('Liczba ٢١ oraz ２０２６')
    assert 'dwadzieścia jeden' in uni
    assert 'dwa tysiące dwadzieścia sześć' in uni
    assert not any(ch.isdigit() for ch in uni)

    assert normalize_polish_tts('') == ''
    assert normalize_polish_tts('   \n\t  ') == ''


def test_incomplete_numeric_fragment_detection():
    assert is_incomplete_numeric_fragment('12.') is True
    assert is_incomplete_numeric_fragment('To jest 21.10.') is True
    assert is_incomplete_numeric_fragment('Godzina 14:') is True
    assert is_incomplete_numeric_fragment('Kwota 12,') is True
    assert is_incomplete_numeric_fragment('To było 21.10.2026 roku.') is False
    assert is_incomplete_numeric_fragment('Zakończone zdanie.') is False


def test_property_immutability_determinism_and_no_raw_digits():
    samples = [
        'Spotkanie 21.10.2026 o 14:30, koszt 1 249,50 zł (12,5% rabatu).',
        'Wersja v2.3.10, kod 0007, zakres 10–12 m, temperatura -10°C.',
        'Pomiar 0,001230 oraz 0,00000100 bez zaokrąglania.',
        'MEDIA:/tmp/sample/photo123.png\nSprawdź [raport](https://example.com/42) dnia 2026-10-27.',
        'Data 03/04/26 i błędna 31.04.2026 oraz kod IR-1 i SKU-904B.',
        'Rachunek 12 3456 7890 1234 5678 9012 3456, tel +48 500 001 002.',
        'Kwota 1 zł, 2 zł, 5 zł, 12 zł, 22 zł, 100 EUR, 3,50 USD.',
        'Powierzchnia 45 m² i objętość 12 m³.',
    ]
    for raw in samples:
        snapshot = {'session_id': 's1', 'messages': [{'id': 1, 'role': 'assistant', 'text': raw}]}
        before = snapshot['messages'][0]['text']
        out1 = VoiceHTTP.canonical_text(snapshot, 's1', 1)
        out2 = VoiceHTTP.canonical_text(snapshot, 's1', 1)
        # T-060: raw_text untouched, deterministic projection, zero raw digits
        assert snapshot['messages'][0]['text'] == before
        assert out1 == out2
        assert out1
        assert not any(ch.isdigit() for ch in out1), f'Raw digit leaked in: {out1!r}'


def test_split_tts_chunks_preserves_all_sentences_above_2000_chars():
    sentences = [f'To jest zdanie numer {i} o długości odpowiedniej do testu podziału.' for i in range(1, 90)]
    long_text = normalize_polish_tts(' '.join(sentences))
    assert len(long_text) > 2500

    chunks = split_tts_chunks(long_text, max_chars=MAX_TTS_CHUNK_CHARS)
    assert len(chunks) >= 2
    assert all(0 < len(c) <= MAX_TTS_CHUNK_CHARS for c in chunks)
    # Rejoined content preserves every word without silent truncation
    assert ' '.join(chunks).split() == long_text.split()


def test_concat_pcm16_wavs_joins_with_pause_and_rejects_mismatch():
    w1 = _make_wav(samples=1600, sample_rate=16000)
    w2 = _make_wav(samples=2400, sample_rate=16000)
    combined = concat_pcm16_wavs([w1, w2], pause_ms=100)
    with wave.open(io.BytesIO(combined), 'rb') as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        # 1600 + 1600 (100ms pause at 16kHz) + 2400 = 5600 frames
        assert wav.getnframes() == 5600

    w_other_rate = _make_wav(samples=800, sample_rate=24000)
    with pytest.raises(VoiceStudioUnavailable):
        concat_pcm16_wavs([w1, w_other_rate])


def test_routed_voice_processor_chunks_long_text_with_zero_silent_fallback(tmp_path: Path):
    store = VoiceProviderStore(tmp_path / 'vp.json', tmp_path, key_loader=lambda: 'el-key', allow_cloud_voice=True)
    local = MagicMock()
    cloud = MagicMock()
    local.synthesize.side_effect = lambda chunk: _make_wav(samples=1600, sample_rate=24000)
    cloud.synthesize.side_effect = lambda chunk: _make_wav(samples=1600, sample_rate=24000)
    router = RoutedVoiceProcessor(local, store, cloud)

    long_text = ' '.join(['To jest długie polskie zdanie do syntezy mowy bez ucinania treści.'] * 65)
    assert len(long_text) > 3500

    # Local provider synthesizes multiple chunks and concatenates; never touches cloud
    out_local = router.synthesize(long_text)
    assert local.synthesize.call_count >= 2
    assert cloud.synthesize.call_count == 0
    with wave.open(io.BytesIO(out_local), 'rb') as wav:
        assert wav.getnframes() > 1600 * local.synthesize.call_count

    # Failure on chunk #2 in local mode MUST NOT fall back to cloud
    local.reset_mock()
    calls = {'n': 0}

    def fail_second(_chunk: str) -> bytes:
        calls['n'] += 1
        if calls['n'] == 2:
            raise VoiceStudioUnavailable('chunk 2 failed')
        return _make_wav(samples=1600, sample_rate=24000)

    local.synthesize.side_effect = fail_second
    with pytest.raises(VoiceStudioUnavailable):
        router.synthesize(long_text)
    assert cloud.synthesize.call_count == 0

    # Explicit ElevenLabs selection chunks through cloud only; never touches local
    store.update(tts_provider='elevenlabs')
    local.reset_mock()
    out_cloud = router.synthesize(long_text)
    assert cloud.synthesize.call_count >= 2
    assert local.synthesize.call_count == 0
    assert out_cloud[:4] == b'RIFF'


def test_voice_inbox_accepts_long_reply_over_2000_chars(tmp_path: Path):
    store = VoiceProviderStore(tmp_path / 'vp.json', tmp_path, key_loader=lambda: None)
    local = MagicMock()
    local.synthesize.side_effect = lambda chunk: _make_wav(samples=1600, sample_rate=16000)
    cloud = MagicMock()
    router = RoutedVoiceProcessor(local, store, cloud)
    inbox = VoiceInbox(tmp_path / 'inbox', router)
    try:
        scope = VoiceScope('home', 'phone', 'session')
        long_text = ' '.join(['Długa odpowiedź asystenta z dnia 21.10.2026 za 1 249,50 zł.'] * 50)
        projected = VoiceHTTP.speech_projection(long_text)
        assert len(projected) > 2500
        assert not any(ch.isdigit() for ch in projected)

        res = asyncio.run(inbox.synthesize(scope, 'long-tts-1', 42, projected))
        assert res['status'] == 'ready'
        audio, _sha = asyncio.run(inbox.get_audio(scope, 'long-tts-1'))
        assert audio[:4] == b'RIFF'
        assert local.synthesize.call_count >= 2
    finally:
        inbox.close()


def test_normalize_strips_crlf_control_chars_emojis_and_fences_preserving_units():
    raw = (
        '\ufeff✅ Raport:\r\n'
        '```python\r\n'
        'print("ok")\r\n'
        '```\r\n'
        '---\r\n'
        'Temperatura -10°C, metraż 45 m², koszt 1 249,50 zł.\x00\x0b\x1b\u200b 🔥\u2028Kolejna linia.'
    )
    out = normalize_polish_tts(raw)
    assert out
    assert not any(ord(ch) < 32 and ch != '\n' for ch in out)
    assert not any(ch.isdigit() for ch in out)
    assert '✅' not in out and '🔥' not in out and '```' not in out
    assert 'minus dziesięć stopni Celsjusza' in out
    assert 'czterdzieści pięć metrów kwadratowych' in out
    assert 'tysiąc dwieście czterdzieści dziewięć złotych i pięćdziesiąt groszy' in out
    assert 'Kolejna linia.' in out


def test_split_tts_chunks_uses_safe_850_char_limit_and_drops_silence_only_chunks():
    assert MAX_TTS_CHUNK_CHARS == 850
    assert split_tts_chunks('--- ... !!!') == []
    text = 'Pierwsze zdanie. ' * 90
    chunks = split_tts_chunks(text)
    assert len(chunks) >= 2
    assert all(0 < len(c) <= 850 and any(ch.isalnum() for ch in c) for c in chunks)

    # Emoji/punctuation-only assistant reply is rejected cleanly at canonical_text
    snap = {'session_id': 's1', 'messages': [{'id': 7, 'role': 'assistant', 'text': '✅ --- 🔥 ...'}]}
    with pytest.raises(ValueError):
        VoiceHTTP.canonical_text(snap, 's1', 7)


def test_ind12_space_grouped_numbers_before_units_and_percent():
    assert normalize_polish_tts('1 500 kg') == normalize_polish_tts('1500 kg') == 'tysiąc pięćset kilogramów'
    assert normalize_polish_tts('1\u00a0500 kg') == 'tysiąc pięćset kilogramów'
    assert normalize_polish_tts('1\u202f500 kg') == 'tysiąc pięćset kilogramów'
    assert normalize_polish_tts('10 000%') == normalize_polish_tts('10000%') == 'dziesięć tysięcy procent'
    assert normalize_polish_tts('1 000–2 500 m') == normalize_polish_tts('1000–2500 m')
    assert normalize_polish_tts('1 500,5%') == 'tysiąc pięćset i pół procent'


def test_ind13_early_wav_cap_stops_before_synthesizing_remaining_chunks(tmp_path: Path):
    from hermes_mobile_bridge import polish_tts as pt

    store = VoiceProviderStore(tmp_path / 'vp.json', tmp_path, key_loader=lambda: None, local_available_probe=lambda: True)
    local = MagicMock()
    cloud = MagicMock()
    # 3 chunks; each returns 300s of 16 kHz mono WAV -> chunk 2 crosses 540s cap, chunk 3 MUST NEVER be called
    # Use small patched MAX_COMBINED_TTS_SECONDS for fast test execution
    orig_sec = pt.MAX_COMBINED_TTS_SECONDS
    try:
        pt.MAX_COMBINED_TTS_SECONDS = 2
        # 1.2s at 16kHz = 19200 samples; chunk 1 = 1.2s (ok), chunk 2 = 1.2s (+0.12s pause = 2.52s > 2s -> abort!)
        local.synthesize.side_effect = lambda _chunk: _make_wav(samples=19200, sample_rate=16000)
        router = RoutedVoiceProcessor(local, store, cloud)
        long_text = ' '.join(['To jest kolejne pełne zdanie do podziału na kilka osobnych segmentów.'] * 45)
        assert len(split_tts_chunks(long_text)) >= 3
        with pytest.raises(VoiceStudioUnavailable):
            router.synthesize(long_text)
        assert local.synthesize.call_count == 2
        assert cloud.synthesize.call_count == 0
    finally:
        pt.MAX_COMBINED_TTS_SECONDS = orig_sec


def test_r14_72_73_74_75_polish_tts_wave2_regressions():
    # R14-72: feminine numerals 1, 2, 21, 22, 101, 1002
    assert normalize_polish_tts('1 min') == 'jedna minuta'
    assert normalize_polish_tts('2 min') == 'dwie minuty'
    assert normalize_polish_tts('21 min') == 'dwadzieścia jeden minut'
    assert normalize_polish_tts('22 min') == 'dwadzieścia dwie minuty'
    assert normalize_polish_tts('101 min') == 'sto jeden minut'
    assert normalize_polish_tts('1002 min') == 'tysiąc dwie minuty'
    # R14-73: fractional genitive singular + squared/cubed units
    assert normalize_polish_tts('1,5 kg') == 'jeden przecinek pięć kilograma'
    assert normalize_polish_tts('0,5 h') == 'zero przecinek pięć godziny'
    assert normalize_polish_tts('1 m²') == 'jeden metr kwadratowy'
    assert normalize_polish_tts('2 m²') == 'dwa metry kwadratowe'
    assert normalize_polish_tts('2 m³') == 'dwa metry sześcienne'
    # R14-74: feminine/thousands/preposition ranges + Polish diacritic boundaries
    assert normalize_polish_tts('1–2 h') == 'od jednej do dwóch godzin'
    assert normalize_polish_tts('1000–2000 m') == 'od tysiąca do dwóch tysięcy metrów'
    assert normalize_polish_tts('Od 3–5 kg') == 'Od trzech do pięciu kilogramów'
    assert 'sekund' not in normalize_polish_tts('10 słów')
    assert 'gramy' not in normalize_polish_tts('2 głów')
    # R14-75: full-century ordinal years (dot + ISO)
    assert normalize_polish_tts('11.11.1800') == 'jedenastego listopada tysiąc osiemsetnego roku'
    assert normalize_polish_tts('1800-11-11') == 'jedenastego listopada tysiąc osiemsetnego roku'
    assert normalize_polish_tts('01.01.2100') == 'pierwszego stycznia dwa tysiące setnego roku'
    # R15-44: standalone 'od' preposition boundary (no doubling mid-sentence, no false match on 'Kod')
    assert normalize_polish_tts('Dystans od 10–12 m') == 'Dystans od dziesięciu do dwunastu metrów'
    assert normalize_polish_tts('Kod 10–12 m') == 'Kod od dziesięciu do dwunastu metrów'
    assert normalize_polish_tts('(od 10–12 m)') == '(od dziesięciu do dwunastu metrów)'
    assert normalize_polish_tts('10–12 m') == 'od dziesięciu do dwunastu metrów'


def test_r18_35_two_tier_tts_source_and_normalized_limits():
    # 500 dates (~5500 source chars) expand to ~38000 normalized chars: allowed under 32k source / 96k normalized caps.
    date_heavy = ' '.join(['21.10.2026'] * 500)
    assert len(date_heavy) < 32000
    snap = {'session_id': 's1', 'messages': [{'id': 9, 'role': 'assistant', 'text': date_heavy}]}
    projected = VoiceHTTP.canonical_text(snap, 's1', 9)
    assert len(projected) > 32000
    assert len(projected) <= 96000

    # Exceeding source limit (32001 chars) is rejected even without numeric expansion.
    too_long_raw = 'a' * 32001
    snap_raw = {'session_id': 's1', 'messages': [{'id': 10, 'role': 'assistant', 'text': too_long_raw}]}
    with pytest.raises(ValueError, match='length limit'):
        VoiceHTTP.canonical_text(snap_raw, 's1', 10)

    # Exceeding post-normalization safety cap (>96000 chars) is rejected.
    huge_dates = ' '.join(['21.10.2026'] * 1400)
    assert len(huge_dates) <= 32000
    snap_norm = {'session_id': 's1', 'messages': [{'id': 11, 'role': 'assistant', 'text': huge_dates}]}
    with pytest.raises(ValueError, match='length limit'):
        VoiceHTTP.canonical_text(snap_norm, 's1', 11)
