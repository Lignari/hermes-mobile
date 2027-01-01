"""End-to-end tests for compact_ops grouping, anchor-ID pagination, /operations, GZip, and WS throttling."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from hermes_mobile_bridge.cli import stock_application
from hermes_mobile_bridge.notifications import DirectNotificationHub
from hermes_mobile_bridge.store import Store

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from test_stock_backend import _FakeStockHermes, _pair_and_grant


def _build_heavy_tool_session(
    *,
    middle_ops: int = 150,
    trailing_ops: int = 40,
    media_file: Path | None = None,
) -> list[dict]:
    """Construct chronological raw stock messages: user -> middle_ops -> assistant -> trailing_ops."""
    rows: list[dict] = []
    next_id = 1
    ts = 1735650000  # 2024-12-31 13:00:00 UTC

    rows.append({'id': next_id, 'role': 'user', 'content': 'Please analyze the repository.', 'timestamp': ts})
    next_id += 1
    ts += 2

    for i in range(middle_ops):
        tc_id = f'tc-mid-{i}'
        # Place media-producing write_file BEFORE a trailing terminal step so we also verify non-last-tool media preservation
        tool_name = 'write_file' if (i == middle_ops - 2 and media_file is not None) else 'terminal'
        args_json = (
            json.dumps({'path': str(media_file)})
            if tool_name == 'write_file' and media_file is not None
            else f'{{"command": "step-{i}"}}'
        )
        rows.append({
            'id': next_id,
            'role': 'assistant',
            'content': '',
            'tool_calls': [{'id': tc_id, 'function': {'name': tool_name, 'arguments': args_json}}],
            'timestamp': ts,
        })
        next_id += 1
        content = (
            json.dumps({'success': True, 'path': str(media_file)})
            if tool_name == 'write_file' and media_file is not None
            else f'output line {i} ' + ('x' * 300)
        )
        rows.append({
            'id': next_id,
            'role': 'tool',
            'tool_name': tool_name,
            'tool_call_id': tc_id,
            'content': content,
            'timestamp': ts + 1,
        })
        next_id += 1
        ts += 2

    rows.append({
        'id': next_id,
        'role': 'assistant',
        'content': 'Analysis complete! Here is the summary report.',
        'timestamp': ts,
    })
    next_id += 1
    ts += 5

    for i in range(trailing_ops):
        tc_id = f'tc-trail-{i}'
        rows.append({
            'id': next_id,
            'role': 'assistant',
            'content': '',
            'tool_calls': [{'id': tc_id, 'function': {'name': 'grep_search', 'arguments': f'{{"query": "q{i}"}}'}}],
            'timestamp': ts,
        })
        next_id += 1
        is_failed = (i == 5)
        rows.append({
            'id': next_id,
            'role': 'tool',
            'tool_name': 'grep_search',
            'tool_call_id': tc_id,
            'content': (
                '{"exit_code": 1, "error": "Authorization: Bearer supersecretvalue123456 api_key=\\"sk-secret-token-999999\\""}'
                if is_failed
                else f'match-{i}'
            ),
            'timestamp': ts + 1,
        })
        next_id += 1
        ts += 2

    return rows


def _make_tiny_png(path: Path) -> None:
    # Minimal valid 1x1 PNG
    import struct
    import zlib

    def chunk(ctype: bytes, data: bytes) -> bytes:
        c = ctype + data
        return struct.pack('>I', len(data)) + c + struct.pack('>I', zlib.crc32(c) & 0xFFFFFFFF)

    raw_row = b'\x00\xff\x00\x00\xff'
    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw_row)) + chunk(b'IEND', b'')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


@pytest.fixture()
def fake_stock(tmp_path):
    mock = _FakeStockHermes(tmp_path / 'hermes')
    mock.start()
    try:
        yield mock
    finally:
        mock.stop()


def test_compact_ops_collapses_150_and_40_operations_and_preserves_tool_media(tmp_path, fake_stock, monkeypatch):
    export_img = fake_stock.home / 'mobile-exports' / 'chart.png'
    _make_tiny_png(export_img)
    monkeypatch.setenv('HERMES_REPLY_MEDIA_ROOTS', str(export_img.parent))
    fake_stock.messages = _build_heavy_tool_session(middle_ops=150, trailing_ops=40, media_file=export_img)

    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    _, token = _pair_and_grant(store, fake_stock.home, grant=True)
    app = stock_application(
        store,
        tmp_path / 'artifacts',
        str(fake_stock.home),
        allow_mutations=True,
        allow_images=True,
        notification_hub=DirectNotificationHub(),
        control_transport=fake_stock.control_transport,
    )
    auth = {'Authorization': f'Bearer {token}'}

    async def scenario():
        await app.state.backend.ensure_connected()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hermes-test.ts.net') as client:
            profs = await client.get('/mobile/v1/profiles', headers=auth)
            assert profs.status_code == 200
            ref = profs.json()['profiles'][0]['profile_ref']
            headers = {**auth, 'X-Hermes-Profile-Ref': ref}

            resp = await client.get('/mobile/v1/sessions/sess-1/view?limit=15&compact_ops=1', headers=headers)
            assert resp.status_code == 200
            page = resp.json()
            msgs = page['messages']

            # Single request must deliver: user + 150-op group + assistant text + 40-op trailing group
            assert len(msgs) == 4
            assert msgs[0]['role'] == 'user'
            assert 'analyze the repository' in msgs[0]['text']

            assert msgs[1]['role'] == 'tool'
            assert msgs[1]['display_kind'] == 'operation_group'
            assert msgs[1]['context'] == ''
            dm1 = msgs[1]['display_metadata']
            assert dm1['operation_group'] is True
            assert dm1['operation_count'] == 150
            assert dm1['from_row_id'] is not None
            assert dm1['to_row_id'] is not None
            assert dm1['first_timestamp'] is not None
            assert dm1['last_timestamp'] is not None

            assert msgs[2]['role'] == 'assistant'
            assert 'Analysis complete' in msgs[2]['text']
            # Media generated by the collapsed write_file tool must still attach to the assistant reply!
            reply_media = msgs[2].get('display_metadata', {}).get('reply_media', [])
            assert len(reply_media) == 1
            assert reply_media[0]['filename'] == 'chart.png'

            assert msgs[3]['role'] == 'tool'
            assert msgs[3]['display_kind'] == 'operation_group'
            assert msgs[3]['context'] == ''
            dm3 = msgs[3]['display_metadata']
            assert dm3['operation_count'] == 40
            assert dm3['failed_count'] == 1
            assert page['pagination']['has_older'] is False

            # Legacy view without compact_ops must remain untouched (no operation_group)
            legacy_resp = await client.get('/mobile/v1/sessions/sess-1/view?limit=15', headers=headers)
            assert legacy_resp.status_code == 200
            legacy_msgs = legacy_resp.json()['messages']
            assert len(legacy_msgs) == 15
            assert all(m.get('display_kind') != 'operation_group' for m in legacy_msgs)
        await app.state.backend.close()

    asyncio.run(scenario())


def test_anchor_id_cursor_survives_live_tail_appends_without_409_or_duplicates(tmp_path, fake_stock):
    rows: list[dict] = []
    next_id = 1
    ts = 1735660000
    for turn in range(18):
        rows.append({'id': next_id, 'role': 'user', 'content': f'User turn {turn}', 'timestamp': ts})
        next_id += 1
        ts += 1
        for op in range(4):
            rows.append({'id': next_id, 'role': 'tool', 'tool_name': 'terminal', 'content': f'out-{turn}-{op}', 'timestamp': ts})
            next_id += 1
            ts += 1
        rows.append({'id': next_id, 'role': 'assistant', 'content': f'Assistant reply {turn}', 'timestamp': ts})
        next_id += 1
        ts += 1
    fake_stock.messages = rows

    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    _, token = _pair_and_grant(store, fake_stock.home, grant=True)
    app = stock_application(
        store,
        tmp_path / 'artifacts',
        str(fake_stock.home),
        allow_mutations=True,
        allow_images=True,
        notification_hub=DirectNotificationHub(),
        control_transport=fake_stock.control_transport,
    )
    auth = {'Authorization': f'Bearer {token}'}

    async def scenario():
        await app.state.backend.ensure_connected()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hermes-test.ts.net') as client:
            ref = (await client.get('/mobile/v1/profiles', headers=auth)).json()['profiles'][0]['profile_ref']
            headers = {**auth, 'X-Hermes-Profile-Ref': ref}

            p1_resp = await client.get('/mobile/v1/sessions/sess-1/view?limit=10&compact_ops=1', headers=headers)
            assert p1_resp.status_code == 200
            p1 = p1_resp.json()
            assert p1['pagination']['has_older'] is True
            cursor1 = p1['pagination']['older_cursor']
            assert cursor1

            # Append 25 rapid live tool operations at the tail while user scrolls up!
            cur_id = fake_stock.messages[-1]['id'] + 1
            for extra in range(25):
                fake_stock.messages.append({
                    'id': cur_id + extra,
                    'role': 'tool',
                    'tool_name': 'terminal',
                    'content': f'live-burst-{extra}',
                    'timestamp': ts + extra,
                })

            p2_resp = await client.get(
                f'/mobile/v1/sessions/sess-1/view?limit=10&compact_ops=1&cursor={cursor1}',
                headers=headers,
            )
            assert p2_resp.status_code == 200
            p2 = p2_resp.json()
            # Frozen head fingerprint must match p1 so Android MobileViewPages.prepend() accepts the page!
            assert p2['window']['history_generation'] == p1['window']['history_generation']
            assert p2['window']['upper_bound'] == p1['window']['upper_bound']

            ids1 = {m['row_id'] for m in p1['messages']}
            ids2 = {m['row_id'] for m in p2['messages']}
            assert ids1.isdisjoint(ids2)
            assert len(p2['messages']) == 10
            # Verify no gap between p2's newest human message and p1's oldest message
            combined_texts = [m.get('text', '') for m in (p2['messages'] + p1['messages']) if m['role'] in ('user', 'assistant')]
            assert 'Assistant reply 17' in combined_texts
            assert 'User turn 17' in combined_texts
            assert 'Assistant reply 14' in combined_texts
        await app.state.backend.close()

    asyncio.run(scenario())


def test_operations_endpoint_paginates_redacts_secrets_and_enforces_grant(tmp_path, fake_stock):
    fake_stock.messages = _build_heavy_tool_session(middle_ops=5, trailing_ops=45, media_file=None)

    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    _, token = _pair_and_grant(store, fake_stock.home, grant=True)
    _, ungranted_token = _pair_and_grant(store, fake_stock.home, grant=False)
    app = stock_application(
        store,
        tmp_path / 'artifacts',
        str(fake_stock.home),
        allow_mutations=True,
        allow_images=True,
        notification_hub=DirectNotificationHub(),
        control_transport=fake_stock.control_transport,
    )
    auth = {'Authorization': f'Bearer {token}'}
    ungranted_auth = {'Authorization': f'Bearer {ungranted_token}'}

    async def scenario():
        await app.state.backend.ensure_connected()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hermes-test.ts.net') as client:
            ref = (await client.get('/mobile/v1/profiles', headers=auth)).json()['profiles'][0]['profile_ref']
            headers = {**auth, 'X-Hermes-Profile-Ref': ref}

            view_resp = await client.get('/mobile/v1/sessions/sess-1/view?limit=15&compact_ops=1', headers=headers)
            assert view_resp.status_code == 200
            trailing_group = view_resp.json()['messages'][-1]
            dm = trailing_group['display_metadata']
            from_id = dm['from_row_id']
            to_id = dm['to_row_id']

            # Page 1: 30 of 45
            ops1 = await client.get(
                f'/mobile/v1/sessions/sess-1/operations?from_row_id={from_id}&to_row_id={to_id}&offset=0&limit=30',
                headers=headers,
            )
            assert ops1.status_code == 200
            assert ops1.headers.get('cache-control') == 'no-store'
            body1 = ops1.json()
            assert body1['total'] == 45
            assert body1['has_more'] is True
            assert len(body1['operations']) == 30
            assert body1['operations'][0]['timestamp'] is not None
            assert body1['operations'][0]['args_summary'] is not None

            # Failed step index 5 must have secrets redacted and status == failed
            failed_step = body1['operations'][5]
            assert failed_step['status'] == 'failed'
            assert failed_step['is_error'] is True
            assert 'supersecretvalue123456' not in (failed_step['result_preview'] or '')
            assert 'sk-secret-token-999999' not in (failed_step['result_preview'] or '')
            assert '[redacted]' in (failed_step['result_preview'] or '')

            # Page 2: remaining 15 of 45
            ops2 = await client.get(
                f'/mobile/v1/sessions/sess-1/operations?from_row_id={from_id}&to_row_id={to_id}&offset=30&limit=30',
                headers=headers,
            )
            assert ops2.status_code == 200
            body2 = ops2.json()
            assert body2['total'] == 45
            assert body2['has_more'] is False
            assert len(body2['operations']) == 15

            # Ungranted device must be refused with 403
            denied = await client.get(
                f'/mobile/v1/sessions/sess-1/operations?from_row_id={from_id}&to_row_id={to_id}',
                headers={**ungranted_auth, 'X-Hermes-Profile-Ref': ref},
            )
            assert denied.status_code == 403
        await app.state.backend.close()

    asyncio.run(scenario())


def test_gzip_middleware_compresses_large_json_responses(tmp_path, fake_stock):
    fake_stock.messages = [
        {'id': i + 1, 'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'Long message {i} ' + ('payload ' * 40), 'timestamp': 1735650000 + i}
        for i in range(12)
    ]
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    _, token = _pair_and_grant(store, fake_stock.home, grant=True)
    app = stock_application(
        store,
        tmp_path / 'artifacts',
        str(fake_stock.home),
        allow_mutations=True,
        allow_images=True,
        notification_hub=DirectNotificationHub(),
        control_transport=fake_stock.control_transport,
    )
    auth = {'Authorization': f'Bearer {token}'}

    async def scenario():
        await app.state.backend.ensure_connected()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hermes-test.ts.net') as client:
            ref = (await client.get('/mobile/v1/profiles', headers=auth)).json()['profiles'][0]['profile_ref']
            resp = await client.get(
                '/mobile/v1/sessions/sess-1/view?limit=15&compact_ops=1',
                headers={**auth, 'X-Hermes-Profile-Ref': ref, 'Accept-Encoding': 'gzip'},
            )
            assert resp.status_code == 200
            assert resp.headers.get('content-encoding') == 'gzip'
            assert len(resp.json()['messages']) == 12
        await app.state.backend.close()

    asyncio.run(scenario())


def test_live_chat_ops_burst_coalescing_and_turn_complete_flush(tmp_path, fake_stock):
    store = Store(tmp_path / 'metadata.sqlite3', 'default')
    app = stock_application(
        store,
        tmp_path / 'artifacts',
        str(fake_stock.home),
        allow_mutations=True,
        allow_images=True,
        notification_hub=DirectNotificationHub(),
        control_transport=fake_stock.control_transport,
    )
    backend = app.state.backend

    async def scenario():
        await backend.ensure_connected()
        emitted: list[dict] = []
        backend.on_live_stream_event = emitted.append

        def _ev(ev_type: str, payload: dict) -> dict:
            return {
                'jsonrpc': '2.0',
                'method': 'event',
                'params': {'type': ev_type, 'profile': 'default', 'payload': payload},
            }

        backend._handle_ws_event(_ev('turn.start', {'session_id': 'sess-1', 'execution_generation': 1}))
        # Fire 35 rapid tool start + complete pairs within milliseconds
        for i in range(35):
            backend._handle_ws_event(_ev('tool.start', {
                'session_id': 'sess-1',
                'execution_generation': 1,
                'tool_call_id': f'call-{i}',
                'tool_name': 'terminal',
                'args': {'command': f'cmd-{i}'},
            }))
            backend._handle_ws_event(_ev('tool.complete', {
                'session_id': 'sess-1',
                'execution_generation': 1,
                'tool_call_id': f'call-{i}',
                'tool_name': 'terminal',
                'output': f'result-{i}',
            }))

        # Before turn.complete, rapid burst should have been coalesced far below 70 raw events!
        chat_ops_before = [e for e in emitted if e['type'] == 'chat_ops']
        list_updates_before = [e for e in emitted if e['type'] == 'list_update']
        assert len(chat_ops_before) <= 3
        assert len(list_updates_before) <= 3

        # turn.complete must flush any pending coalesced chat_ops before chat_refresh
        backend._handle_ws_event(_ev('turn.complete', {'session_id': 'sess-1', 'execution_generation': 1}))
        chat_ops_after = [e for e in emitted if e['type'] == 'chat_ops']
        assert len(chat_ops_after) >= 2
        final_ops = chat_ops_after[-1]['operations']
        assert len(final_ops) == 35
        # Oldest 5 entries (>30 tail) should omit heavy args_summary/result_preview; newest 30 keep them
        assert 'args_summary' not in final_ops[0]
        assert 'result_preview' not in final_ops[0]
        assert final_ops[-1].get('args_summary') is not None
        assert final_ops[-1].get('result_preview') is not None
        await backend.close()

    asyncio.run(scenario())
