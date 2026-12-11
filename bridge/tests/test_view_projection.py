"""Unit tests for Phase H1 passive view projection (view_projection.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

from hermes_mobile_bridge import local_profiles as lp
from hermes_mobile_bridge.reply_media import ReplyMediaRegistry
from hermes_mobile_bridge.view_projection import (
    decode_cursor,
    project_view_page,
)

OWNER = {
    'instance_id': 'inst-stock-001',
    'profile_id': 'C:/Users/example/.hermes',
    'authority_epoch': 7,
}
SECRET = b'0123456789abcdef0123456789abcdef'


def _simulate_stock_slice(all_rows: list[dict], *, offset: int, limit: int) -> list[dict]:
    """Mirror stock Hermes db.get_messages(..., latest=True, offset=offset, limit=limit)."""
    total = len(all_rows)
    end = max(0, total - offset)
    start = max(0, end - limit)
    return all_rows[start:end]


def test_empty_session_projects_cleanly():
    page = project_view_page(
        [],
        session_id='sess-empty',
        owner=OWNER,
        limit=15,
        secret_key=SECRET,
    )
    assert page['messages'] == []
    assert page['raw_state'] == {'known': True, 'is_empty': True}
    assert page['pagination']['has_older'] is False
    assert page['pagination']['older_cursor'] is None
    assert page['window']['upper_bound'] == 'empty'


def test_15_plus_15_pagination_no_gaps_no_duplicates():
    all_rows = [
        {'id': i + 1, 'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'msg-{i + 1}', 'timestamp': 1000 + i}
        for i in range(35)
    ]
    fetch_limit = 76
    latest = all_rows[-1]

    # Page 1 (latest 15: 21..35)
    p1 = project_view_page(
        _simulate_stock_slice(all_rows, offset=0, limit=fetch_limit),
        session_id='sess-35',
        owner=OWNER,
        limit=15,
        raw_offset=0,
        fetch_limit=fetch_limit,
        latest_raw_row=latest,
        secret_key=SECRET,
    )
    assert [m['row_id'] for m in p1['messages']] == list(range(21, 36))
    assert p1['pagination']['has_older'] is True
    c1 = p1['pagination']['older_cursor']
    assert c1 is not None

    # Page 2 (6..20)
    d1 = decode_cursor(c1, secret_key=SECRET, session_id='sess-35', owner=OWNER)
    p2 = project_view_page(
        _simulate_stock_slice(all_rows, offset=d1['off'], limit=fetch_limit),
        session_id='sess-35',
        owner=OWNER,
        limit=15,
        cursor=c1,
        raw_offset=d1['off'],
        fetch_limit=fetch_limit,
        latest_raw_row=latest,
        secret_key=SECRET,
    )
    assert [m['row_id'] for m in p2['messages']] == list(range(6, 21))
    assert p2['pagination']['has_older'] is True
    c2 = p2['pagination']['older_cursor']
    assert c2 is not None and c2 != c1

    # Page 3 (1..5, end of history)
    d2 = decode_cursor(c2, secret_key=SECRET, session_id='sess-35', owner=OWNER)
    p3 = project_view_page(
        _simulate_stock_slice(all_rows, offset=d2['off'], limit=fetch_limit),
        session_id='sess-35',
        owner=OWNER,
        limit=15,
        cursor=c2,
        raw_offset=d2['off'],
        fetch_limit=fetch_limit,
        latest_raw_row=latest,
        secret_key=SECRET,
    )
    assert [m['row_id'] for m in p3['messages']] == list(range(1, 6))
    assert p3['pagination']['has_older'] is False
    assert p3['pagination']['older_cursor'] is None

    combined = [m['row_id'] for m in p3['messages'] + p2['messages'] + p1['messages']]
    assert combined == list(range(1, 36))


def test_hidden_rows_skipped_and_display_content_and_tools_projected():
    raw = [
        {'id': 1, 'role': 'user', 'content': '[System: scaffold]', 'display_kind': 'hidden'},
        {'id': 2, 'role': 'assistant', 'content': 'internal', 'model_only': True},
        {'id': 3, 'role': 'user', 'content': 'raw text', 'display_content': 'clean steer text'},
        {'id': 4, 'role': 'tool', 'tool_name': 'terminal', 'content': '{"exit":0,"out":"ok"}'},
        {
            'id': 5,
            'role': 'assistant',
            'content': [{'type': 'text', 'text': 'Line 1'}, {'type': 'image_url'}, {'type': 'text', 'text': 'Line 2'}],
        },
    ]
    page = project_view_page(raw, session_id='sess-mix', owner=OWNER, limit=15, secret_key=SECRET)
    assert [m['row_id'] for m in page['messages']] == [3, 4, 5]
    assert page['messages'][0]['text'] == 'clean steer text'
    assert page['messages'][1]['role'] == 'tool'
    assert page['messages'][1]['name'] == 'terminal'
    assert 'exit' in page['messages'][1]['context']
    assert page['messages'][2]['text'] == 'Line 1\n[image]\nLine 2'


def test_media_marker_preserved_for_reply_media_enrichment(tmp_path):
    img = tmp_path / 'chart.png'
    # Valid 1x1 PNG header + IHDR chunk
    img.write_bytes(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00')
    raw = [
        {'id': 10, 'role': 'assistant', 'content': f'Oto wykres:\nMEDIA: {img}'},
    ]
    page = project_view_page(raw, session_id='sess-media', owner=OWNER, limit=15, secret_key=SECRET)
    assert f'MEDIA: {img}' in page['messages'][0]['text']

    registry = ReplyMediaRegistry(allowed_roots=[tmp_path])
    enriched = registry.enrich_view_page(page, profile_ref='lp-11111111-2222-3333-4444-555555555555')
    media = (enriched['messages'][0].get('display_metadata') or {}).get('reply_media') or []
    assert len(media) == 1
    assert media[0]['mime'] == 'image/png'


def test_cursor_tamper_wrong_session_owner_drift_and_head_drift():
    all_rows = [{'id': i + 1, 'role': 'user', 'content': f'm{i}'} for i in range(20)]
    p1 = project_view_page(all_rows, session_id='sess-a', owner=OWNER, limit=15, secret_key=SECRET)
    c1 = p1['pagination']['older_cursor']
    assert c1 is not None

    # Tampered signature -> 422 LOCAL_PROFILES_INVALID_REQUEST
    with pytest.raises(lp.LocalProfilesError) as exc1:
        decode_cursor(c1[:-1] + ('0' if c1[-1] != '0' else '1'), secret_key=SECRET, session_id='sess-a', owner=OWNER)
    assert exc1.value.code == 'LOCAL_PROFILES_INVALID_REQUEST'

    # Wrong session -> 422 LOCAL_PROFILES_INVALID_REQUEST
    with pytest.raises(lp.LocalProfilesError) as exc2:
        decode_cursor(c1, secret_key=SECRET, session_id='sess-other', owner=OWNER)
    assert exc2.value.code == 'LOCAL_PROFILES_INVALID_REQUEST'

    # Owner epoch drift -> 409 refresh_required
    new_owner = {**OWNER, 'authority_epoch': 8}
    with pytest.raises(lp.LocalProfilesError) as exc3:
        decode_cursor(c1, secret_key=SECRET, session_id='sess-a', owner=new_owner)
    assert exc3.value.code == 'refresh_required'

    # New message arrived at head while paging -> 409 refresh_required
    new_head = {'id': 21, 'role': 'assistant', 'content': 'fresh reply'}
    with pytest.raises(lp.LocalProfilesError) as exc4:
        project_view_page(
            all_rows[:5],
            session_id='sess-a',
            owner=OWNER,
            limit=15,
            cursor=c1,
            raw_offset=15,
            latest_raw_row=new_head,
            secret_key=SECRET,
        )
    assert exc4.value.code == 'refresh_required'


def test_project_skill_invocation_collapses_single_bundle_and_autoload_and_drops_bloat():
    from hermes_mobile_bridge.view_projection import project_display_row, project_skill_invocation

    single_bare = (
        '[IMPORTANT: The user has invoked the "work" skill. '
        'The full skill content is loaded below.]\n\n# Work Skill\nLots of instructions here.'
    )
    assert project_skill_invocation(single_bare) == '/work'

    single_with_inst = (
        '[IMPORTANT: The user has invoked the "video-gen" skill. '
        'The full skill content is loaded below.]\n\n# Video Gen\nLong body...\n'
        'The user has provided the following instruction alongside the skill invocation: '
        'zrób klip z kotem\n\n[Runtime note: platform=desktop]'
    )
    assert project_skill_invocation(single_with_inst) == '/video-gen zrób klip z kotem'

    bundle = (
        '[IMPORTANT: The user has invoked the "/clean /work" skill bundle, '
        'which loads multiple skills.]\nUser instruction: sprawdź   testy\n\n'
        '[Loaded as part of the bundle: clean]\nBody 1'
    )
    assert project_skill_invocation(bundle) == '/clean /work sprawdź testy'

    autoload = (
        '[IMPORTANT: The "daily-ops" skill is auto-loaded. Follow its instructions for this session.]\n'
        'Skill body...\n'
        'If scripts exist, then run them with the terminal tool using the absolute path.\n'
        '[Skill config (daily-ops):\nkey=val\n]\n'
        '[Skill setup note: ready]\n\n'
        '[This skill has supporting files. Run `/scripts/foo.js`).\n\n'
        'Pokaż raport z dzisiaj'
    )
    assert project_skill_invocation(autoload) == 'Pokaż raport z dzisiaj'

    autoload_bare = (
        '[IMPORTANT: The "daily-ops" skill is auto-loaded. Follow its instructions for this session.]\n'
        'Skill body...\n'
        'then run them with the terminal tool using the absolute path.\n'
    )
    assert project_skill_invocation(autoload_bare) == '/daily-ops'

    assert project_skill_invocation('Zwykła wiadomość użytkownika') is None
    assert project_skill_invocation('[IMPORTANT: The "config" file is broken]') is None

    row = project_display_row(
        {
            'id': 42,
            'role': 'user',
            'content': single_with_inst,
            'reasoning_details': [{'big': 'blob'}],
            'codex_reasoning_items': [{'id': 'r1'}],
            'codex_message_items': [{'id': 'm1'}],
        },
        fallback_id='fallback-1',
    )
    assert row is not None
    assert row['text'] == '/video-gen zrób klip z kotem'
    assert row['display_content'] == '/video-gen zrób klip z kotem'
    assert row['display_kind'] == 'skill_invocation'
    assert 'content' not in row
    assert 'reasoning_details' not in row
    assert 'codex_reasoning_items' not in row
    assert 'codex_message_items' not in row


def test_ind09_all_hidden_full_batch_preserves_older_cursor_and_passes_mobile_view():
    from hermes_mobile_bridge.mobile_view import parse_session_view_page

    # 1 older visible message followed by 76 hidden records (full fetch_limit=76 batch)
    all_rows = [{'id': 1, 'role': 'user', 'content': 'starsza widoczna wiadomość', 'timestamp': 100}] + [
        {'id': i + 2, 'role': 'user', 'content': f'hidden-{i}', 'display_kind': 'hidden', 'timestamp': 200 + i}
        for i in range(76)
    ]
    latest = all_rows[-1]
    batch1 = _simulate_stock_slice(all_rows, offset=0, limit=76)
    p1 = project_view_page(
        batch1,
        session_id='sess-hidden',
        owner=OWNER,
        limit=15,
        raw_offset=0,
        fetch_limit=76,
        latest_raw_row=latest,
        secret_key=SECRET,
    )
    assert p1['messages'] == []
    assert p1['pagination']['has_older'] is True
    assert p1['pagination']['source_returned'] > 0
    assert p1['pagination']['older_cursor'] is not None
    # Frozen mobile_view contract MUST accept the continuation page
    parsed1 = parse_session_view_page(p1, session_id='sess-hidden', owner=OWNER, limit=15, cursor=None)
    assert parsed1['pagination']['has_older'] is True

    # Next page via older_cursor retrieves the older visible message
    d1 = decode_cursor(p1['pagination']['older_cursor'], secret_key=SECRET, session_id='sess-hidden', owner=OWNER)
    batch2 = _simulate_stock_slice(all_rows, offset=d1['off'], limit=76)
    p2 = project_view_page(
        batch2,
        session_id='sess-hidden',
        owner=OWNER,
        limit=15,
        cursor=p1['pagination']['older_cursor'],
        raw_offset=d1['off'],
        fetch_limit=76,
        latest_raw_row=latest,
        secret_key=SECRET,
    )
    assert [m['row_id'] for m in p2['messages']] == [1]
    assert p2['pagination']['has_older'] is False


def test_ind10_hidden_record_changes_upper_bound_but_keeps_visible_head_stable():
    base_rows = [
        {'id': 1, 'role': 'user', 'content': 'Cześć', 'timestamp': 100},
        {'id': 2, 'role': 'assistant', 'content': 'Hej!', 'timestamp': 101},
    ]
    p1 = project_view_page(base_rows, session_id='sess-vh', owner=OWNER, limit=15, secret_key=SECRET)
    # Appending a hidden record changes raw upper_bound (cursor safety), but visible_head stays identical
    with_hidden = base_rows + [{'id': 3, 'role': 'user', 'content': 'internal', 'display_kind': 'hidden', 'timestamp': 102}]
    p2 = project_view_page(with_hidden, session_id='sess-vh', owner=OWNER, limit=15, secret_key=SECRET)
    assert p1['window']['upper_bound'] != p2['window']['upper_bound']
    assert p1['window']['visible_head'] == p2['window']['visible_head']
    # Appending a visible assistant message changes visible_head
    with_visible = with_hidden + [{'id': 4, 'role': 'assistant', 'content': 'Nowa odpowiedź', 'timestamp': 103}]
    p3 = project_view_page(with_visible, session_id='sess-vh', owner=OWNER, limit=15, secret_key=SECRET)
    assert p3['window']['visible_head'] != p2['window']['visible_head']


def test_r14_31_32_70_tool_media_truncation_boundary_and_byte_budget(tmp_path: Path):
    import base64
    import json
    from hermes_mobile_bridge.reply_media import ReplyMediaRegistry, strip_internal_media_metadata

    img = tmp_path / 'gen.png'
    # Minimal valid 1x1 PNG
    img.write_bytes(base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
    ))
    long_tool_json = json.dumps({'success': True, 'host_image': str(img), 'notes': 'x' * 6000})
    # Place media-producing tool row right before the 15-row page boundary, followed by assistant "Gotowe" + 14 rows
    rows = [
        {'id': 1, 'role': 'tool', 'tool_name': 'image_generate', 'content': long_tool_json},
        {'id': 2, 'role': 'assistant', 'content': 'Gotowe'},
    ] + [{'id': i + 3, 'role': 'user', 'content': f'msg {i}'} for i in range(14)]
    page = project_view_page(rows, session_id='sess-media', owner=OWNER, limit=15, secret_key=SECRET)
    # R14-32: no raw 'content' on tool rows
    assert all('content' not in m for m in page['messages'])
    # R14-31 & R14-70: boundary media carried over from truncated tool JSON -> enriched onto row 2 -> internal keys stripped
    reg = ReplyMediaRegistry(allowed_roots=(tmp_path,), allow_workspace=False)
    enriched = strip_internal_media_metadata(reg.enrich_view_page(page, profile_ref='p1', device_id='dev1'))
    first = enriched['messages'][0]
    assert first['row_id'] == 2
    assert len(first['display_metadata']['reply_media']) == 1
    assert '_boundary_tool_media' not in first['display_metadata']
    assert '_tool_media_candidates' not in first['display_metadata']


def test_r15_14_sparse_hidden_page_reports_source_returned_limit():
    # 70 hidden rows + 6 visible rows in a 76-row raw slice -> source_returned == 15 so Android backfills
    rows = [
        {'id': i + 1, 'role': 'assistant', 'content': 'hidden', 'display_kind': 'hidden'}
        for i in range(70)
    ] + [
        {'id': 71 + i, 'role': 'user', 'content': f'visible {i}'}
        for i in range(6)
    ]
    page = project_view_page(rows, session_id='sess-sparse', owner=OWNER, limit=15, fetch_limit=76, secret_key=SECRET)
    assert page['pagination']['returned'] == 6
    assert page['pagination']['source_returned'] == 15
    assert page['pagination']['has_older'] is True


def test_r15_59_single_oversized_row_with_nested_tool_calls_and_emoji_fits_budget():
    import json
    from hermes_mobile_bridge.mobile_view import parse_session_view_page
    from hermes_mobile_bridge.view_projection import _MAX_PAGE_JSON_BYTES

    huge_tool_calls = [{'name': f'tool_{i}', 'args': {'payload': 'A' * 60_000}} for i in range(100)]
    row = {
        'id': 1,
        'role': 'assistant',
        'content': '',
        'tool_calls': huge_tool_calls,
        'display_metadata': {'_tool_media_candidates': ['/tmp/pic.png'], 'blob': 'B' * 50_000},
    }
    page = project_view_page([row], session_id='sess-big', owner=OWNER, limit=15, secret_key=SECRET)
    raw_bytes = len(json.dumps(page['messages'], ensure_ascii=False).encode('utf-8'))
    assert raw_bytes <= _MAX_PAGE_JSON_BYTES
    assert bool(page['messages'][0]['tool_calls']) is True
    assert parse_session_view_page(page, session_id='sess-big', owner=OWNER)['messages'][0]['row_id'] == 1

    emoji_row = {
        'id': 2,
        'role': 'assistant',
        'content': '🔥' * 250_000,
        'display_content': '🔥' * 250_000,
        'reasoning': '🔥' * 250_000,
    }
    page2 = project_view_page([emoji_row], session_id='sess-emoji', owner=OWNER, limit=15, secret_key=SECRET)
    raw_bytes2 = len(json.dumps(page2['messages'], ensure_ascii=False).encode('utf-8'))
    assert raw_bytes2 <= _MAX_PAGE_JSON_BYTES
    assert parse_session_view_page(page2, session_id='sess-emoji', owner=OWNER)['messages'][0]['row_id'] == 2
