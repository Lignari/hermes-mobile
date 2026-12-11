"""Bank Mode & wake_only notification token isolation tests for PC Bridge."""
from __future__ import annotations

import asyncio

import httpx
import pytest
from starlette.testclient import TestClient

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.notifications import DirectNotificationHub
from hermes_mobile_bridge.stock_backend import StockHermesBackend, _ProfileEntry
from hermes_mobile_bridge.store import Store


def test_store_wake_token_and_session_lock_isolation(tmp_path):
    store = Store(tmp_path / 'bank.sqlite3', 'default')
    inv = store.invite()
    dev = store.request_pairing(inv, 'BankPhone')
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, inv)
    access = issued['access_token']

    assert store.authenticate(access) == dev
    wake_info = store.issue_wake_token(dev)
    wake = wake_info['wake_token']
    assert wake.startswith('wk1_')
    assert wake_info['scope'] == 'wake_only'

    # wake_only token MUST NEVER pass store.authenticate() (full API auth)
    with pytest.raises(PermissionError):
        store.authenticate(wake)
    assert store.authenticate_wake(wake) == dev
    assert store.authenticate_stream(wake) == (dev, 'wake_only')
    assert store.authenticate_stream(access) == (dev, 'full')

    # lock_device_session kills ephemeral access token while keeping pairing & wake_only stream alive
    store.lock_device_session(dev)
    with pytest.raises(PermissionError):
        store.authenticate(access)
    assert store.authenticate_wake(wake) == dev

    # revoke kills BOTH pairing and wake_only token
    store.revoke(dev)
    with pytest.raises(PermissionError):
        store.authenticate_wake(wake)
    store.close()


def test_api_bank_mode_lock_and_wake_only_scope_enforcement(tmp_path):
    async def run():
        home = tmp_path / 'hermes_bank'
        home.mkdir()
        backend = StockHermesBackend(home, pc_id='f' * 64)
        pref = 'lp-11111111-2222-3333-4444-555555555555'
        entry = _ProfileEntry(ref=pref, name='default', label='Default', profile_id=str(home), home=str(home))
        backend._profiles[pref] = entry
        backend._profiles_by_name['default'] = entry
        backend._instance_id = 'inst-bank'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:1'
        backend._ws = object()

        async def fake_ensure():
            return None

        backend.ensure_connected = fake_ensure

        store = Store(tmp_path / 'api_bank.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'BankPhone')
        store.approve_pairing(dev)
        issued = store.poll_pairing(dev, inv)
        access = issued['access_token']
        store.set_local_profiles(dev, pc='f' * 64)
        hub = DirectNotificationHub()
        app = create_app(store, backend, tmp_path / 'artifacts', notification_hub=hub)

        orig_avail = type(backend).local_profiles_available
        type(backend).local_profiles_available = property(lambda _self: True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                full_h = {'Authorization': f'Bearer {access}'}
                # 1. Mint strictly wake_only token
                r_wk = await client.post('/mobile/v1/device-auth/wake-token', headers=full_h)
                assert r_wk.status_code == 200
                wake_tok = r_wk.json()['wake_token']
                assert wake_tok.startswith('wk1_')
                wake_h = {'Authorization': f'Bearer {wake_tok}'}

                # 2. wake_only token is hard-rejected with 403 WAKE_TOKEN_SCOPE_DENIED on EVERY HTTP chat/meta endpoint
                for method, path in (
                    ('GET', '/mobile/v1/capabilities'),
                    ('GET', '/mobile/v1/profiles'),
                    ('GET', '/mobile/v1/sessions'),
                    ('GET', f'/mobile/v1/profile-push-ref/{"a" * 64}'),
                    ('POST', '/mobile/v1/device-auth/lock'),
                    ('POST', '/mobile/v1/device-auth/wake-token'),
                ):
                    resp = await client.request(method, path, headers=wake_h)
                    assert resp.status_code == 403, f'{method} {path} returned {resp.status_code}'
                    assert resp.json().get('detail', {}).get('code') == 'WAKE_TOKEN_SCOPE_DENIED'

                # 3. POST /device-auth/lock immediately revokes the ephemeral session access token
                r_lock = await client.post('/mobile/v1/device-auth/lock', headers=full_h)
                assert r_lock.status_code == 200
                assert r_lock.json()['locked'] is True
                r_after_lock = await client.get('/mobile/v1/profiles', headers=full_h)
                assert r_after_lock.status_code == 401

                # 4. Even after session lock, wake_only token STILL connects to WS /notifications/stream
                hub.publish(dev, 'approval', 'b' * 64, kind='approval')
                with (
                    TestClient(app, base_url='https://localhost') as tc,
                    tc.websocket_connect(
                        'wss://localhost/mobile/v1/notifications/stream?since=0',
                        headers={'Authorization': f'Bearer {wake_tok}'},
                    ) as ws,
                ):
                        msg = ws.receive_json()
                        assert msg['wake'] == '1'
                        assert msg['kind'] == 'approval'
        finally:
            type(backend).local_profiles_available = orig_avail
            store.close()

    asyncio.run(run())


def test_sealed_profiles_redact_wake_preview_and_bootstrap_apk_is_bounded(tmp_path, monkeypatch):
    async def run():
        import hashlib
        import json
        from test_app_updates import _make_signed_apk, _write_valid_ota

        apk_bytes, signer_sha = _make_signed_apk(b'HERMES_SEALED_TEST_V2', version_code=61)
        monkeypatch.setenv('HERMES_OTA_SIGNER_SHA256', signer_sha)
        home = tmp_path / 'hermes_sealed'
        home.mkdir()
        backend = StockHermesBackend(home, pc_id='e' * 64)
        pref_normal = 'lp-11111111-2222-3333-4444-555555555555'
        pref_sealed = 'lp-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
        for pref, name, label in (
            (pref_normal, 'default', 'Normal'),
            (pref_sealed, 'vault', 'TopSecretProfile'),
        ):
            entry = _ProfileEntry(ref=pref, name=name, label=label, profile_id=str(home), home=str(home))
            backend._profiles[pref] = entry
            backend._profiles_by_name[name] = entry
        backend._instance_id = 'inst-sealed'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:1'
        backend._ws = object()

        async def fake_ensure():
            return None

        backend.ensure_connected = fake_ensure

        ota_dir = tmp_path / 'ota'
        manifest = _write_valid_ota(ota_dir, version_code=61, version_name='0.5.0', data=apk_bytes)
        manifest['signer_sha256'] = signer_sha
        (ota_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')

        store = Store(tmp_path / 'sealed.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'VaultPhone')
        store.approve_pairing(dev)
        access = store.poll_pairing(dev, inv)['access_token']
        store.set_local_profiles(dev, pc='e' * 64)
        rev = store.local_profiles_revision(dev, 'e' * 64)
        hub = DirectNotificationHub()
        app = create_app(store, backend, tmp_path / 'artifacts', notification_hub=hub, ota_dir=ota_dir)

        orig_avail = type(backend).local_profiles_available
        type(backend).local_profiles_available = property(lambda _self: True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                full_h = {'Authorization': f'Bearer {access}'}
                wake_tok = (await client.post('/mobile/v1/device-auth/wake-token', headers=full_h)).json()['wake_token']
                wake_h = {'Authorization': f'Bearer {wake_tok}'}

                # 1. wake_only token CANNOT mutate sealed-profiles
                r_deny = await client.put(
                    '/mobile/v1/device-auth/sealed-profiles',
                    headers=wake_h,
                    json={'sealed_profiles': [pref_sealed]},
                )
                assert r_deny.status_code == 403
                assert r_deny.json()['detail']['code'] == 'WAKE_TOKEN_SCOPE_DENIED'

                # 2. Full session token sets pref_sealed as Sealed
                r_set = await client.put(
                    '/mobile/v1/device-auth/sealed-profiles',
                    headers=full_h,
                    json={'sealed_profiles': [pref_sealed]},
                )
                assert r_set.status_code == 200
                assert r_set.json()['sealed_profiles'] == [pref_sealed]

                # 3. Register one push ref for normal profile and one for sealed profile
                ref_norm = '1' * 64
                ref_seal = '2' * 64
                app.state.remember_profile_push_ref(
                    ref_norm, pref_normal, 'sess-normal', 'completed',
                    device=dev, grant_rev=rev, profile_label='Normal', chat_title='Lunch plan',
                )
                app.state.remember_profile_push_ref(
                    ref_seal, pref_sealed, 'sess-secret', 'approval',
                    device=dev, grant_rev=rev, profile_label='TopSecretProfile', chat_title='Classified deal',
                )

                # 3b. Full Bearer token also works on GET /wake-preview/{ref} (awaits auth) and rejects non-empty body
                r_full_prev = await client.get(f'/mobile/v1/wake-preview/{ref_norm}', headers=full_h)
                assert r_full_prev.status_code == 200
                assert r_full_prev.json()['chat_title'] == 'Lunch plan'
                r_body_reject = await client.request(
                    'GET', f'/mobile/v1/wake-preview/{ref_norm}', headers=wake_h, content=b'unexpected',
                )
                assert r_body_reject.status_code == 400
                r_chunked_reject = await client.request(
                    'GET', f'/mobile/v1/wake-preview/{ref_norm}',
                    headers={**wake_h, 'Transfer-Encoding': 'chunked'},
                )
                assert r_chunked_reject.status_code == 400

                # 4. Lock session — wake_only token STILL previews normal profile title, HARD-REDACTS sealed profile!
                assert (await client.post('/mobile/v1/device-auth/lock', headers=full_h)).status_code == 200
                r_norm = await client.get(f'/mobile/v1/wake-preview/{ref_norm}', headers=wake_h)
                assert r_norm.status_code == 200
                assert r_norm.json()['sealed'] is False
                assert r_norm.json()['chat_title'] == 'Lunch plan'
                assert r_norm.json()['profile_label'] == 'Normal'

                r_seal = await client.get(f'/mobile/v1/wake-preview/{ref_seal}', headers=wake_h)
                assert r_seal.status_code == 200
                assert r_seal.json() == {'sealed': True, 'profile_label': 'TopSecretProfile'}
                assert 'Classified' not in r_seal.text
                assert 'chat_title' not in r_seal.json()
                assert 'session_id' not in r_seal.json()
                assert 'profile_ref' not in r_seal.json()

                # 5. One-time APK bootstrap endpoint: default max_uses=1 + expected_sha256 binding
                assert (await client.get('/mobile/v1/bootstrap-apk?t=apk1_invalid_token_1234567890')).status_code == 403
                apk_sha = hashlib.sha256(apk_bytes).hexdigest()
                issued_apk = store.issue_apk_bootstrap_token(ttl_seconds=120, expected_sha256=apk_sha)
                assert issued_apk['max_uses'] == 1
                tok = issued_apk['token']
                r1 = await client.get(f'/mobile/v1/bootstrap-apk?t={tok}')
                assert r1.status_code == 200
                assert r1.content == apk_bytes
                r2 = await client.get(f'/mobile/v1/bootstrap-apk?t={tok}')
                assert r2.status_code == 403
                assert r2.json()['detail']['code'] == 'APK_BOOTSTRAP_INVALID'

                # Mismatched expected_sha256 binding fails closed with 409
                bad_bind = store.issue_apk_bootstrap_token(ttl_seconds=120, expected_sha256='0' * 64)
                r_bad = await client.get(f"/mobile/v1/bootstrap-apk?t={bad_bind['token']}")
                assert r_bad.status_code == 409
        finally:
            type(backend).local_profiles_available = orig_avail
            store.close()

    asyncio.run(run())


def test_hermes_gateway_presence_probe_and_stream_4408_shutdown(tmp_path):
    from starlette.websockets import WebSocketDisconnect
    from hermes_mobile_bridge.stock_control import is_hermes_gateway_present

    # 1. Missing Hermes home MUST return False cleanly without raising
    assert is_hermes_gateway_present(tmp_path / 'nonexistent_hermes_home') is False

    # 2. DirectNotificationHub.close_all_streams(4408) cleanly closes an active wk1_* WS stream with 4408
    home = tmp_path / 'hermes_close4408'
    home.mkdir()
    backend = StockHermesBackend(home, pc_id='d' * 64)
    store = Store(tmp_path / 'close4408.sqlite3', 'default')
    inv = store.invite()
    dev = store.request_pairing(inv, 'ShutdownPhone')
    store.approve_pairing(dev)
    store.poll_pairing(dev, inv)
    wake_tok = store.issue_wake_token(dev)['wake_token']
    hub = DirectNotificationHub()
    app = create_app(store, backend, tmp_path / 'artifacts', notification_hub=hub)
    try:
        with (
            TestClient(app, base_url='https://localhost') as tc,
            tc.websocket_connect(
                'wss://localhost/mobile/v1/notifications/stream?since=0',
                headers={'Authorization': f'Bearer {wake_tok}'},
            ) as ws,
        ):
            signaled = hub.close_all_streams(4408)
            assert signaled == 1
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 4408
    finally:
        store.close()


def test_background_active_session_tracking_covers_normal_and_sealed_profiles_while_locked(tmp_path):
    async def run():
        from hermes_mobile_bridge.notifications import dispatch_events, request_reference

        home = tmp_path / 'hermes_bg_track'
        home.mkdir()
        backend = StockHermesBackend(home, pc_id='c' * 64)
        pref_normal = 'lp-11111111-2222-3333-4444-555555555555'
        pref_sealed = 'lp-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
        for pref, name, label in (
            (pref_normal, 'work', 'Work'),
            (pref_sealed, 'vault', 'VaultProfile'),
        ):
            entry = _ProfileEntry(ref=pref, name=name, label=label, profile_id=str(home), home=str(home))
            backend._profiles[pref] = entry
            backend._profiles_by_name[name] = entry
        backend._instance_id = 'inst-bg'
        backend._authority_epoch = 1
        backend._api_origin = 'http://127.0.0.1:1'
        backend._ws = object()

        async def fake_ensure():
            return None

        active_by_profile = {
            'work': [{'session_id': 'sess-norm-1', 'status': 'waiting'}],
            'vault': [{'session_id': 'sess-priv-1', 'status': 'waiting'}],
        }

        async def fake_ws_rpc(method, params, *, timeout=20.0):
            if method == 'session.active_list':
                return {'sessions': list(active_by_profile.get(params['profile'], []))}
            if method == 'session.resume':
                sid = params['session_id']
                return {
                    'execution_generation': 7,
                    'running': True,
                    'prompts': [
                        {
                            'kind': 'approval',
                            'prompt_id': f'p-{sid}',
                            'execution_generation': 7,
                            'tool_name': 'terminal',
                        }
                    ],
                }
            raise AssertionError(f'Unexpected RPC: {method}')

        async def fake_native_http(profile_id, method, path, *, params=None, json_body=None):
            if path == '/api/sessions':
                if params['profile'] == 'work':
                    return {'sessions': [{'id': 'sess-norm-1', 'title': 'Sprint roadmap'}]}
                return {'sessions': [{'id': 'sess-priv-1', 'title': 'Secret merger notes'}]}
            raise AssertionError(f'Unexpected HTTP: {path}')

        backend.ensure_connected = fake_ensure
        backend._ws_rpc = fake_ws_rpc
        backend._native_http = fake_native_http

        store = Store(tmp_path / 'bg_track.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'LockedPhone')
        store.approve_pairing(dev)
        access = store.poll_pairing(dev, inv)['access_token']
        store.set_local_profiles(dev, pc='c' * 64)
        store.set_sealed_profiles(dev, [pref_sealed])
        wake_tok = store.issue_wake_token(dev)['wake_token']
        # Lock the device session — simulating Hardware Vault locked phone with zero full Bearer token.
        store.lock_device_session(dev)
        with pytest.raises(PermissionError):
            store.authenticate(access)

        hub = DirectNotificationHub()
        app = create_app(store, backend, tmp_path / 'artifacts', notification_hub=hub)
        emitted: list[dict] = []

        def on_live(ev):
            emitted.append(ev)
            pref = ev['profile_ref']
            sid = ev['session_id']
            pid = ev.get('prompt_id') or 'ev'
            egen = ev.get('execution_generation', 0)
            kind = ev['kind']

            def make_dev_ev(dev_id, base_ev):
                ref = request_reference(
                    f'profile:{pref}', sid, pid, egen,
                    binding=(backend.local_profiles_pc, pref), device=dev_id,
                )
                app.state.remember_profile_push_ref(
                    ref, pref, sid, kind, prompt_id=pid, device=dev_id,
                    chat_title=ev.get('chat_title'), profile_label=ev.get('profile_label'),
                )
                return {**base_ev, 'request_ref': ref}

            dispatch_events(
                store, hub,
                [{
                    'profile_ref': pref,
                    'profile_name': ev.get('profile_name'),
                    'session_id': f'{pref}:{sid}',
                    'identity': f'{egen}:{pid}',
                    'event': kind,
                    'last_active': 1700000000.0,
                }],
                require_local_profiles_pc=backend.local_profiles_pc,
                make_device_event=make_dev_ev,
            )

        backend.on_live_event = on_live
        orig_avail = type(backend).local_profiles_available
        type(backend).local_profiles_available = property(lambda _self: True)
        try:
            # 1. Autonomous background sync discovers BOTH normal and Sealed waiting sessions while phone is locked
            count = await backend.sync_active_sessions_for_notifications()
            assert count == 2
            kinds_by_profile = {(e['profile_ref'], e['kind']) for e in emitted}
            assert (pref_normal, 'approval') in kinds_by_profile
            assert (pref_sealed, 'approval') in kinds_by_profile

            # 2. Verify wake-preview using wake_only token while session is LOCKED:
            #    - Normal profile shows profile_label + chat_title
            #    - Sealed profile shows ONLY profile_label (no chat_title / session_id / profile_ref)
            ref_norm = request_reference(
                f'profile:{pref_normal}', 'sess-norm-1', 'p-sess-norm-1', 7,
                binding=(backend.local_profiles_pc, pref_normal), device=dev,
            )
            ref_seal = request_reference(
                f'profile:{pref_sealed}', 'sess-priv-1', 'p-sess-priv-1', 7,
                binding=(backend.local_profiles_pc, pref_sealed), device=dev,
            )
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                wake_h = {'Authorization': f'Bearer {wake_tok}'}
                rn = await client.get(f'/mobile/v1/wake-preview/{ref_norm}', headers=wake_h)
                assert rn.status_code == 200
                assert rn.json()['sealed'] is False
                assert rn.json()['profile_label'] == 'Work'
                assert rn.json()['chat_title'] == 'Sprint roadmap'

                rs = await client.get(f'/mobile/v1/wake-preview/{ref_seal}', headers=wake_h)
                assert rs.status_code == 200
                assert rs.json() == {'sealed': True, 'profile_label': 'VaultProfile'}
                assert 'Secret merger' not in rs.text

            # 3. Transient RPC error preserves active sessions and does NOT emit false 'completed'
            emitted.clear()
            orig_rpc = backend._ws_rpc

            async def failing_rpc(method, params, *, timeout=20.0):
                raise RuntimeError('transient pipe hiccup')

            backend._ws_rpc = failing_rpc
            await backend.sync_active_sessions_for_notifications()
            assert emitted == []
            backend._ws_rpc = orig_rpc

            # 4. When active sessions finish on PC, background sync emits 'completed' for both profiles
            emitted.clear()
            active_by_profile['work'] = []
            active_by_profile['vault'] = []
            count2 = await backend.sync_active_sessions_for_notifications()
            assert count2 == 0
            done_by_profile = {(e['profile_ref'], e['kind']) for e in emitted}
            assert (pref_normal, 'completed') in done_by_profile
            assert (pref_sealed, 'completed') in done_by_profile
        finally:
            type(backend).local_profiles_available = orig_avail
            store.close()

    asyncio.run(run())


def test_full_scope_guard_allows_lock_sealed_sync_and_wake_delete_when_offline(tmp_path):
    async def run():
        from hermes_mobile_bridge.desktop_app import install_full_scope_guard

        home = tmp_path / 'hermes_guard_sec'
        home.mkdir()
        backend = StockHermesBackend(home, pc_id='b' * 64)
        store = Store(tmp_path / 'guard_sec.sqlite3', 'default')
        inv = store.invite()
        dev = store.request_pairing(inv, 'GuardPhone')
        store.approve_pairing(dev)
        access = store.poll_pairing(dev, inv)['access_token']
        full_h = {'Authorization': f'Bearer {access}'}
        app = create_app(store, backend, tmp_path / 'artifacts')
        state = {'mobile_ready': False, 'bridge': 'starting', 'generation': 0, 'missing': ['hermes_offline']}
        install_full_scope_guard(app, store, backend, state)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
                # Sealed profiles sync, wake-token revoke, and session lock MUST work even while Hermes is offline
                r_sealed = await client.put(
                    '/mobile/v1/device-auth/sealed-profiles',
                    headers=full_h,
                    json={'sealed_profiles': ['lp-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee']},
                )
                assert r_sealed.status_code == 200

                r_del_wk = await client.delete('/mobile/v1/device-auth/wake-token', headers=full_h)
                assert r_del_wk.status_code == 200

                r_lock = await client.post('/mobile/v1/device-auth/lock', headers=full_h)
                assert r_lock.status_code == 200
                assert r_lock.json()['locked'] is True

            # Authenticated WS /notifications/stream receives accepted WS 1012 while starting and 4408 only when stopping
            from starlette.websockets import WebSocketDisconnect

            wake_tok = store.issue_wake_token(dev)['wake_token']
            with TestClient(app, base_url='https://localhost') as tc:
                with tc.websocket_connect(
                    'wss://localhost/mobile/v1/notifications/stream?since=0',
                    headers={'Authorization': f'Bearer {wake_tok}'},
                ) as ws:
                    with pytest.raises(WebSocketDisconnect) as exc_start:
                        ws.receive_text()
                    assert exc_start.value.code == 1012

                state['bridge'] = 'stopping'
                with tc.websocket_connect(
                    'wss://localhost/mobile/v1/notifications/stream?since=0',
                    headers={'Authorization': f'Bearer {wake_tok}'},
                ) as ws:
                    with pytest.raises(WebSocketDisconnect) as exc_stop:
                        ws.receive_text()
                    assert exc_stop.value.code == 4408
        finally:
            store.close()

    asyncio.run(run())


def test_bridge_instance_lock_prevents_duplicate_and_releases(tmp_path):
    """OS-enforced bridge.lock blocks a second concurrent instance and re-acquires cleanly after release."""
    from hermes_mobile_bridge.desktop_app import (
        _acquire_bridge_instance_lock,
        _release_bridge_instance_lock,
    )

    h1 = _acquire_bridge_instance_lock(tmp_path)
    assert h1 is not None
    try:
        # Second acquisition while h1 is held must fail non-blockingly and return None.
        h2 = _acquire_bridge_instance_lock(tmp_path)
        assert h2 is None
    finally:
        _release_bridge_instance_lock(h1)

    # After release, a new instance acquires the lock cleanly.
    h3 = _acquire_bridge_instance_lock(tmp_path)
    assert h3 is not None
    _release_bridge_instance_lock(h3)


def test_stock_live_dispatcher_delivers_events_and_drains_terminal_queue(tmp_path):
    """Production _create_stock_live_dispatcher delivers live events without NameError and drains pending_terminal_events."""
    import asyncio
    from types import SimpleNamespace
    from hermes_mobile_bridge.desktop_app import _create_stock_live_dispatcher
    from hermes_mobile_bridge.notifications import DirectNotificationHub
    from hermes_mobile_bridge.store import Store

    async def run():
        store = Store(tmp_path / 'live_disp.sqlite3', 'default')
        try:
            inv = store.invite()
            dev = store.request_pairing(inv, 'PhoneLive')
            store.approve_pairing(dev)
            store.poll_pairing(dev, inv)
            pc = 'd' * 64
            store.set_local_profiles(dev, pc=pc)
            hub = DirectNotificationHub()
            remembered: list[tuple] = []
            app = SimpleNamespace(
                state=SimpleNamespace(
                    notification_hub=hub,
                    remember_profile_push_ref=lambda *a, **kw: remembered.append((a, kw)),
                )
            )
            link = SimpleNamespace(
                local_profiles_pc=pc,
                get_push_context=lambda pref, sid: ('Work', 'Chat title'),
                get_push_metadata=lambda pref, sid: {'profile_name': 'work', 'pinned': False},
            )
            loop = asyncio.get_running_loop()
            bg_tasks: set[asyncio.Task] = set()
            pending_term: dict = {}
            cb = _create_stock_live_dispatcher(store, app, link, loop, bg_tasks, pending_term)

            cb({
                'profile_ref': 'lp-11111111-2222-3333-4444-555555555555',
                'session_id': 'sess-live-1',
                'prompt_id': 'p-1',
                'execution_generation': 3,
                'kind': 'approval',
            })
            assert len(bg_tasks) == 1
            await asyncio.gather(*list(bg_tasks))
            assert len(remembered) == 1
            backlog, _q, unsub = hub.subscribe(dev, since=0)
            unsub()
            assert len(backlog) == 1
            assert backlog[0]['kind'] == 'approval'
        finally:
            store.close()

    asyncio.run(run())


def test_store_prune_push_events_expires_legacy_and_old_rows(tmp_path):
    """Legacy migrated push_events (created_at=0) receive a baseline and old rows expire via Store.prune_push_events."""
    import time
    from hermes_mobile_bridge.store import Store

    db_path = tmp_path / 'prune.sqlite3'
    s1 = Store(db_path, 'default')
    inv = s1.invite()
    dev = s1.request_pairing(inv, 'PhonePrune')
    s1.approve_pairing(dev)
    s1.poll_pairing(dev, inv)
    with s1.transaction() as db:
        db.execute(
            'INSERT INTO push_events(profile, device, identity, event, created_at) VALUES(?,?,?,?,?)',
            ('default', dev, 'legacy-id', 'approval', 0.0),
        )
        db.execute(
            'INSERT INTO push_events(profile, device, identity, event, created_at) VALUES(?,?,?,?,?)',
            ('default', dev, 'expired-id', 'completed', time.time() - 20 * 86400.0),
        )
    s1.close()

    # Reopening Store migrates created_at<=0 rows to current time baseline.
    s2 = Store(db_path, 'default')
    try:
        rows_before = {
            r['identity']: r['created_at']
            for r in s2.db.execute('SELECT identity, created_at FROM push_events').fetchall()
        }
        assert rows_before['legacy-id'] > 0
        removed = s2.prune_push_events(ttl_seconds=14 * 86400.0, min_interval=0.0)
        assert removed == 1
        remaining = {r['identity'] for r in s2.db.execute('SELECT identity FROM push_events').fetchall()}
        assert remaining == {'legacy-id'}
    finally:
        s2.close()


def test_r7_bridge_presence_prune_retry_push_filter_and_dispatcher_closing(tmp_path, monkeypatch):
    """Verify r7 Bridge hardening: tri-state presence, post-commit prune throttle, metadata_unknown fail-closed, dispatcher closing."""
    import asyncio
    import sqlite3
    import time
    from contextlib import contextmanager
    from types import SimpleNamespace
    from hermes_mobile_bridge.desktop_app import _create_stock_live_dispatcher
    from hermes_mobile_bridge.notifications import DirectNotificationHub
    from hermes_mobile_bridge.stock_control import probe_hermes_gateway_presence
    from hermes_mobile_bridge.store import Store

    # 1. Tri-state presence returns 'absent' for nonexistent home
    assert probe_hermes_gateway_presence(tmp_path / 'no_gateway_home') == 'absent'

    # 2. Store.prune_push_events does NOT advance throttle on failed transaction
    store = Store(tmp_path / 'r7_store.sqlite3', 'default')
    try:
        inv = store.invite()
        dev = store.request_pairing(inv, 'PhoneR7')
        store.approve_pairing(dev)
        store.poll_pairing(dev, inv)
        store.set_push_preferences(dev, enabled=True, scope='pinned', allowed_profiles=None, allowed_projects=None)

        # 3. Store.allows_push fails closed when metadata_unknown=True for pinned/project-filtered devices
        assert store.allows_push(dev, {'pinned': True, 'metadata_unknown': True}) is False
        assert store.allows_push(dev, {'pinned': True, 'metadata_unknown': False}) is True

        @contextmanager
        def _failing_tx():
            raise sqlite3.OperationalError('database is locked')
            yield  # pragma: no cover

        monkeypatch.setattr(store, 'transaction', _failing_tx)
        try:
            store.prune_push_events(min_interval=3600.0)
            assert False, 'Expected OperationalError'
        except sqlite3.OperationalError:
            pass
        assert store._last_push_events_prune == 0.0
    finally:
        store.close()

    # 4. _create_stock_live_dispatcher respects closing_flag, >=64 backpressure, distinct-turn keys, and draining
    async def run_disp():
        s = Store(tmp_path / 'r7_disp.sqlite3', 'default')
        try:
            inv = s.invite()
            dev = s.request_pairing(inv, 'PhoneDispR8')
            s.approve_pairing(dev)
            s.poll_pairing(dev, inv)
            pc = 'e' * 64
            s.set_local_profiles(dev, pc=pc)
            hub = DirectNotificationHub()
            app = SimpleNamespace(state=SimpleNamespace(notification_hub=hub, remember_profile_push_ref=None))
            link = SimpleNamespace(
                local_profiles_pc=pc,
                get_push_context=lambda p, sid: ('W', 'T'),
                get_push_metadata=lambda p, sid: {'profile_name': 'work', 'pinned': False, 'last_active': time.time()},
            )
            loop = asyncio.get_running_loop()
            bg_tasks: set[asyncio.Task] = set()
            pending_term: dict = {}
            closing_flag = {'closing': True}
            cb_closed = _create_stock_live_dispatcher(s, app, link, loop, bg_tasks, pending_term, closing_flag=closing_flag)
            assert cb_closed({'profile_ref': 'lp-1', 'session_id': 's1', 'prompt_id': 'p1', 'execution_generation': 1, 'kind': 'completed'}) is False
            assert len(bg_tasks) == 0
            assert len(pending_term) == 0

            # Active dispatcher with 64 real blocking tasks queues distinct execution generations,
            # enforces 512 pending cap, and drains all queued terminal events cleanly once unblocked.
            import concurrent.futures
            import threading

            closing_flag['closing'] = False
            gate = threading.Event()
            delivered: list[tuple[str, str, str | None]] = []
            real_publish = hub.publish

            def blocking_publish(device_id, event, request_ref=None, *, kind=None, grant_rev=None):
                if event == 'approval':
                    gate.wait(timeout=5.0)
                else:
                    delivered.append((device_id, event, request_ref))
                return real_publish(device_id, event, request_ref, kind=kind, grant_rev=grant_rev)

            hub.publish = blocking_publish
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=64)
            try:
                cb = _create_stock_live_dispatcher(
                    s, app, link, loop, bg_tasks, pending_term,
                    closing_flag=closing_flag, executor=executor,
                )
                for i in range(64):
                    assert cb({
                        'profile_ref': 'lp-1',
                        'session_id': f'block-{i}',
                        'prompt_id': f'apr-{i}',
                        'execution_generation': 1,
                        'kind': 'approval',
                    }) is True
                assert len(bg_tasks) == 64

                # Queue two distinct execution generations with the same prompt_id
                assert cb({'profile_ref': 'lp-1', 'session_id': 's1', 'prompt_id': 'turn-0', 'execution_generation': 1, 'kind': 'completed'}) is True
                assert cb({'profile_ref': 'lp-1', 'session_id': 's1', 'prompt_id': 'turn-0', 'execution_generation': 2, 'kind': 'completed'}) is True
                assert len(pending_term) == 2
                assert ('lp-1', 's1', 'completed', 1, 'turn-0') in pending_term
                assert ('lp-1', 's1', 'completed', 2, 'turn-0') in pending_term

                # Fill up to 512 and verify 513th distinct terminal event returns False
                for extra in range(510):
                    assert cb({'profile_ref': 'lp-1', 'session_id': f's-cap-{extra}', 'prompt_id': 'turn-0', 'execution_generation': 1, 'kind': 'completed'}) is True
                assert len(pending_term) == 512
                assert cb({'profile_ref': 'lp-1', 'session_id': 's-overflow', 'prompt_id': 'turn-0', 'execution_generation': 1, 'kind': 'completed'}) is False

                # Keep only our two target turns for fast deterministic drain verification
                for extra in range(510):
                    pending_term.pop(('lp-1', f's-cap-{extra}', 'completed', 1, 'turn-0'), None)
                assert len(pending_term) == 2

                # Release blocking tasks and wait until all bg_tasks and pending_term finish draining
                gate.set()
                for _ in range(100):
                    if not bg_tasks and not pending_term:
                        break
                    await asyncio.sleep(0.02)
                assert len(pending_term) == 0
                assert len(bg_tasks) == 0
                completed_refs = [ref for _d, ev_name, ref in delivered if ev_name == 'completed']
                assert len(completed_refs) == 2
                assert len(set(completed_refs)) == 2
            finally:
                gate.set()
                executor.shutdown(wait=True)
        finally:
            s.close()

    asyncio.run(run_disp())



