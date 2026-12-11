"""Comprehensive security & privacy regression tests for Hermes Mobile Bridge and tooling."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import struct
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from hermes_mobile_bridge import attachments, cli, notifications, polish_tts, view_projection
from hermes_mobile_bridge.api import create_app, sanitize_device_name
from hermes_mobile_bridge.reply_media import (
    ReplyMediaRegistry,
    default_allowed_roots,
    validate_image_dimensions,
)
from hermes_mobile_bridge.stock_backend import _normalize_pending_item
from hermes_mobile_bridge.stock_control import load_or_create_pc_identity
from hermes_mobile_bridge.store import Store
from hermes_mobile_bridge.voice_providers import VoiceProviderStore, load_elevenlabs_api_key
from hermes_mobile_bridge.voice_studio import VoiceStudioProcessor, VoiceStudioUnavailable


def _png(w: int = 16, h: int = 16) -> bytes:
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I', len(ihdr)) + b'IHDR' + ihdr + b'\x00\x00\x00\x00'


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _pair(store: Store, name: str = 'Phone-1', pc: str | None = None) -> tuple[str, str, str]:
    inv = store.invite()
    dev = store.request_pairing(inv, name)
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, inv)
    if pc:
        store.set_local_profiles(dev, pc=pc)
    return dev, issued['access_token'], issued['refresh_token']


# 1. Stock approvals fail-closed (unknown/secret/sudo rejected, explicit non-mobile choices rejected)
def test_stock_pending_normalization_fails_closed_on_unknown_and_secret_kinds():
    assert _normalize_pending_item({'id': 'p1', 'kind': 'secret', 'choices': ['once', 'deny']}, 1) is None
    assert _normalize_pending_item({'id': 'p2', 'kind': 'sudo', 'choices': ['once', 'deny']}, 1) is None
    assert _normalize_pending_item({'id': 'p3', 'kind': 'password', 'choices': ['once', 'deny']}, 1) is None
    assert _normalize_pending_item({'id': 'p4', 'kind': 'approval', 'choices': ['allow_always', 'grant_all']}, 1) is None
    # Legitimate approval & clarify still normalize properly
    ok_app = _normalize_pending_item({'id': 'p5', 'kind': 'approval', 'choices': ['once', 'deny']}, 2)
    assert ok_app is not None and ok_app['kind'] == 'approval' and set(ok_app['choices']) == {'once', 'deny'}
    ok_cl = _normalize_pending_item({'id': 'p6', 'kind': 'clarify', 'question': 'Which?', 'choices': ['A', 'B']}, 2)
    assert ok_cl is not None and ok_cl['kind'] == 'clarify'


# 2. Revocation works for enrollment_id after migration & unknown ID raises KeyError + CLI non-zero
def test_revoke_by_enrollment_id_and_unknown_raises_and_cli_exits_nonzero(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        dev, tok, _ = _pair(store, 'Phone-Revoke')
        assert store.authenticate(tok) == dev
        # Unknown device raises KeyError
        with pytest.raises(KeyError):
            store.revoke('nonexistent-device-id')
        # Simulate device_keys mapping -> revoke by enrollment_id must revoke device
        with store.transaction() as db:
            cols = [row['name'] for row in db.execute('PRAGMA table_info(device_keys)')]
            placeholders = ','.join('?' for _ in cols)
            vals = []
            for c in cols:
                if c == 'device':
                    vals.append(dev)
                elif c == 'profile':
                    vals.append('default')
                elif c == 'enrollment':
                    vals.append('enr-123')
                elif c in ('created_at', 'expires_at', 'revoked_at'):
                    vals.append(time.time())
                else:
                    vals.append('val')
            db.execute(f"INSERT OR REPLACE INTO device_keys({','.join(cols)}) VALUES({placeholders})", vals)
        store.revoke('enr-123')
        with pytest.raises(PermissionError):
            store.authenticate(tok)
    finally:
        store.close()

    # CLI revoke on unknown ID must exit non-zero
    with pytest.raises(SystemExit) as exc_info:
        cli.main(['--data-dir', str(tmp_path), 'revoke', 'unknown-id-xyz'])
    assert exc_info.value.code != 0


# 3. Random pc_id + Store.migrate_pc_identity preserves existing grants
def test_random_pc_identity_and_grant_migration(tmp_path: Path):
    pc1, prev = load_or_create_pc_identity(tmp_path)
    assert prev is None
    assert len(pc1) == 64 and all(c in '0123456789abcdef' for c in pc1)
    assert load_or_create_pc_identity(tmp_path)[0] == pc1

    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        legacy_pc = 'a' * 64
        dev, _, _ = _pair(store, 'Phone-Mig', pc=legacy_pc)
        assert store.local_profiles_revision(dev, legacy_pc) is not None
        assert store.local_profiles_revision(dev, pc1) is None
        migrated = store.migrate_pc_identity(legacy_pc, pc1)
        assert migrated == 1
        assert store.local_profiles_revision(dev, pc1) is not None
    finally:
        store.close()


# 4. M-09 / F-10: Push scoping requires local_profiles_pc & fails closed on missing project/last_active
def test_push_dispatch_and_allows_push_fail_closed(tmp_path: Path):
    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        pc_id = 'c' * 64
        dev_granted, _, _ = _pair(store, 'Phone-Granted', pc=pc_id)
        dev_ungranted, _, _ = _pair(store, 'Phone-NoGrant')
        store.set_push_preferences(dev_granted, enabled=True, scope='all', allowed_profiles=None, allowed_projects=['alpha'])
        # Missing project_candidates -> fail closed
        assert store.allows_push(dev_granted, {'event': 'approval', 'profile_ref': 'p1'}) is False
        assert store.allows_push(dev_granted, {'event': 'approval', 'project_name': 'alpha'}) is True
        # recent_24h without last_active -> fail closed
        store.set_push_preferences(dev_granted, enabled=True, scope='recent_24h', allowed_profiles=None, allowed_projects=None)
        assert store.allows_push(dev_granted, {'event': 'approval'}) is False
        assert store.allows_push(dev_granted, {'event': 'approval', 'last_active': time.time()}) is True

        # dispatch_events with require_local_profiles_pc must skip ungranted device
        published = []

        class _RecHub(notifications.DirectNotificationHub):
            def publish(self, dev, ev, request_ref=None, *, kind=None):
                published.append((dev, ev, request_ref, kind))
                return super().publish(dev, ev, request_ref, kind=kind)

        hub = _RecHub()
        notifications.dispatch_events(
            store,
            hub,
            [{'session_id': 's1', 'identity': 'id1', 'event': 'approval', 'request_ref': 'a' * 64, 'last_active': time.time()}],
            require_local_profiles_pc=pc_id,
        )
        assert [p[0] for p in published] == [dev_granted]
        assert dev_ungranted not in [p[0] for p in published]
    finally:
        store.close()


# 5. Enhanced Wariant A reply_media policy (H-02 / F-03 / M-08)
def test_reply_media_enhanced_wariant_a(tmp_path: Path):
    # Default roots NEVER contain %TEMP% or bare ~/.hermes
    defaults = default_allowed_roots()
    tmp_res = Path(os.environ.get('TEMP', str(tmp_path))).resolve()
    assert tmp_res not in defaults
    assert (Path.home() / '.hermes').resolve() not in defaults

    export_dir = tmp_path / 'mobile-exports'
    ws_a = tmp_path / 'workspace-a'
    ws_b = tmp_path / 'workspace-b'
    export_dir.mkdir()
    ws_a.mkdir()
    ws_b.mkdir()

    # Export dir allows .json/.txt/.png
    exp_json = export_dir / 'summary.json'
    exp_json.write_text('{"ok": true}', encoding='utf-8')

    # Workspace A: fresh PDF & PNG allowed; .json/.txt/.zip/dotfile/sensitive/stale rejected
    ws_pdf = ws_a / 'report.pdf'
    ws_pdf.write_bytes(b'%PDF-1.7\n%%EOF\n')
    ws_png = ws_a / 'chart.png'
    ws_png.write_bytes(_png(32, 32))
    ws_json = ws_a / 'package.json'
    ws_json.write_text('{"name":"secret"}', encoding='utf-8')
    ws_txt = ws_a / 'notes.txt'
    ws_txt.write_text('hello', encoding='utf-8')
    ws_secret_pdf = ws_a / 'my_password_export.pdf'
    ws_secret_pdf.write_bytes(b'%PDF-1.7\n%%EOF\n')
    dot_dir = ws_a / '.hidden'
    dot_dir.mkdir()
    ws_dot_pdf = dot_dir / 'leak.pdf'
    ws_dot_pdf.write_bytes(b'%PDF-1.7\n%%EOF\n')
    ws_stale_pdf = ws_a / 'old.pdf'
    ws_stale_pdf.write_bytes(b'%PDF-1.7\n%%EOF\n')
    old_ts = time.time() - 7200
    os.utime(ws_stale_pdf, (old_ts, old_ts))

    # Workspace B file (must not be visible to profile A)
    ws_b_pdf = ws_b / 'other.pdf'
    ws_b_pdf.write_bytes(b'%PDF-1.7\n%%EOF\n')

    reg = ReplyMediaRegistry(allowed_roots=(export_dir,), allow_workspace=True, workspace_max_age_seconds=3600)
    reg.set_profile_workspace_roots('prof_a', [ws_a])
    reg.set_profile_workspace_roots('prof_b', [ws_b])

    page = {
        'session_id': 's1',
        'messages': [{
            'row_id': 1,
            'role': 'assistant',
            'text': '\n'.join([
                f'MEDIA:{exp_json}',
                f'MEDIA:{ws_pdf}',
                f'MEDIA:{ws_png}',
                f'MEDIA:{ws_json}',
                f'MEDIA:{ws_txt}',
                f'MEDIA:{ws_secret_pdf}',
                f'MEDIA:{ws_dot_pdf}',
                f'MEDIA:{ws_stale_pdf}',
                f'MEDIA:{ws_b_pdf}',
            ]),
        }],
    }
    enriched = reg.enrich_view_page(page, profile_ref='prof_a', device_id='dev1')
    refs = enriched['messages'][0]['display_metadata']['reply_media']
    names = {r['filename'] for r in refs}
    assert names == {'summary.json', 'report.pdf', 'chart.png'}

    # SHA-256 immutability on read: mutating file after registration -> KeyError
    pdf_id = next(r['media_id'] for r in refs if r['filename'] == 'report.pdf')
    _, raw = reg.read(pdf_id, profile_ref='prof_a', device_id='dev1')
    assert raw.startswith(b'%PDF-1.7')
    ws_pdf.write_bytes(b'%PDF-1.7\nTAMPERED\n%%EOF\n')
    with pytest.raises(KeyError):
        reg.read(pdf_id, profile_ref='prof_a', device_id='dev1')


def test_validate_image_dimensions_fails_closed():
    assert validate_image_dimensions(b'\x89PNG\r\n\x1a\ntruncated', 'image/png') is False
    assert validate_image_dimensions(b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9', 'image/jpeg') is False
    assert validate_image_dimensions(_png(16, 16), 'image/png') is True
    assert validate_image_dimensions(_png(20000, 20000), 'image/png') is False


# 6. Attachments: ZIP traversal & expansion bomb + prune_materialized_attachments
def test_attachments_zip_guards_and_prune(tmp_path: Path):
    traversal_zip = _zip({'../evil.txt': b'nope'})
    with pytest.raises(ValueError):
        attachments.validate_attachment_bytes(traversal_zip, 'application/zip')

    # Expansion bomb: 105 MiB of zeros compresses tiny but exceeds 100 MiB uncompressed limit
    bomb_zip = _zip({'huge.bin': b'\x00' * (105 * 1024 * 1024)})
    with pytest.raises(ValueError):
        attachments.validate_attachment_bytes(bomb_zip, 'application/zip')

    # Materialize + prune expired
    good_zip = _zip({'ok.txt': b'clean'})
    sha = hashlib.sha256(good_zip).hexdigest()
    p = attachments.materialize_clean_attachment(
        tmp_path, 'prof_a', 'sess_1', 'art_1', 'ok.zip', 'application/zip', good_zip, sha,
    )
    assert p.is_file()
    old = time.time() - 7200
    os.utime(p, (old, old))
    removed = attachments.prune_materialized_attachments(tmp_path, ttl_seconds=60)
    assert removed >= 1
    assert not p.exists()


# 7. VoiceStudio explicit dir + VoiceProviders isolation/opt-in + Polish TTS digit cap
def test_voice_studio_fails_closed_and_voice_providers_opt_in_and_polish_tts_cap(tmp_path: Path, monkeypatch):
    monkeypatch.delenv('HERMES_VOICE_STUDIO_DIR', raising=False)
    monkeypatch.delenv('ELEVENLABS_API_KEY', raising=False)

    import wave
    wbuf = io.BytesIO()
    with wave.open(wbuf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b'\x01\x00' * 1600)
    vs = VoiceStudioProcessor(studio_dir=None)
    with pytest.raises(VoiceStudioUnavailable):
        vs.transcribe(wbuf.getvalue())

    # Hermes .env MUST NEVER be read for ElevenLabs key
    fake_hermes = tmp_path / 'hermes_home'
    fake_hermes.mkdir()
    (fake_hermes / '.env').write_text('ELEVENLABS_API_KEY=sk_should_never_be_read_1234567890\n', encoding='utf-8')
    assert load_elevenlabs_api_key(tmp_path, hermes_home=fake_hermes, data_dir=tmp_path / 'data') is None

    # Per-device provider isolation & allow_cloud_voice=False enforcement
    vps_blocked = VoiceProviderStore(
        tmp_path / 'vp1.json', tmp_path, key_loader=lambda: 'sk_test_123', allow_cloud_voice=False,
    )
    with pytest.raises(ValueError, match='CLOUD_VOICE_DISABLED_ON_PC'):
        vps_blocked.update(stt_provider='elevenlabs', device_id='dev-a')

    vps_ok = VoiceProviderStore(
        tmp_path / 'vp2.json', tmp_path, key_loader=lambda: 'sk_test_123', allow_cloud_voice=True,
    )
    vps_ok.update(stt_provider='elevenlabs', device_id='dev-a')
    assert vps_ok.stt_provider_for('dev-a') == 'elevenlabs'
    assert vps_ok.stt_provider_for('dev-b') == 'local'

    # Polish TTS: 5,000-digit integer must not crash with int_max_str_digits ValueError
    huge_digits = '9' * 5000
    out = polish_tts.normalize_polish_tts(f'Kod: {huge_digits} gotowy.')
    assert isinstance(out, str) and len(out) > 0


# 8. Transport, Logout, X-Hermes-Pair-Token, Bidi Sanitization, View Projection, WS scheme
def test_api_logout_pair_header_bidi_sanitization_and_view_projection(tmp_path: Path):
    # Bidi / control chars stripped from device_name
    cleaned = sanitize_device_name('Phone\u202e\x00\nName')
    assert '\u202e' not in cleaned and '\x00' not in cleaned and '\n' not in cleaned

    # view_projection hides hidden=True and model_only=True messages
    assert view_projection.project_display_row({'row_id': 1, 'role': 'assistant', 'content': 'visible'}, 'f1') is not None
    assert view_projection.project_display_row({'row_id': 2, 'role': 'assistant', 'content': 'secret', 'hidden': True}, 'f2') is None
    assert view_projection.project_display_row(
        {'row_id': 3, 'role': 'assistant', 'content': 'internal', 'display_metadata': {'model_only': True}}, 'f3'
    ) is None

    store = Store(tmp_path / 'meta.sqlite3', 'default')
    try:
        app = create_app(store, None, tmp_path / 'files')
        client = TestClient(app, base_url='https://hermes.example.ts.net')

        # Pairing via X-Hermes-Pair-Token header (no query string needed)
        inv = store.invite()
        r_req = client.post('/mobile/v1/pairings', json={'pair_token': inv, 'device_name': 'Pixel\u202e9'})
        assert r_req.status_code == 200
        pid = r_req.json()['pairing_id']
        store.approve_pairing(pid)
        r_poll = client.get(f'/mobile/v1/pairings/{pid}', headers={'X-Hermes-Pair-Token': inv})
        assert r_poll.status_code == 200
        tok = r_poll.json()['access_token']
        assert r_poll.headers.get('cache-control') == 'no-store'

        # POST /mobile/v1/logout clears tokens immediately
        r_out = client.post('/mobile/v1/logout', headers={'Authorization': f'Bearer {tok}'})
        assert r_out.status_code == 200
        assert client.get('/mobile/v1/capabilities', headers={'Authorization': f'Bearer {tok}'}).status_code == 401
    finally:
        store.close()


# 9. Installer, Export Snapshot, Pre-OpenSource Audit hardening
def test_tools_export_snapshot_setup_and_audit_guards(tmp_path: Path, monkeypatch):
    import sys

    tools_dir = Path(__file__).resolve().parents[2] / 'tools'
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import export_public_snapshot
    import hermes_mobile_setup
    import pre_opensource_audit

    monkeypatch.setattr(hermes_mobile_setup, '_is_hermes_running', lambda: False)

    # Unsafe output dirs refused
    repo = tmp_path / 'repo'
    repo.mkdir()
    with pytest.raises(ValueError):
        export_public_snapshot._validate_safe_output_dir(repo, repo)
    with pytest.raises(ValueError):
        export_public_snapshot._validate_safe_output_dir(Path(tmp_path.anchor), repo)
    non_empty = tmp_path / 'non_empty'
    non_empty.mkdir()
    (non_empty / 'keep.txt').write_text('x', encoding='utf-8')
    with pytest.raises(ValueError):
        export_public_snapshot._validate_safe_output_dir(non_empty, repo)

    # _probe_bridge_health rejects file:// scheme
    res = hermes_mobile_setup._probe_bridge_health('file:///C:/Windows/win.ini')
    assert res['reachable'] is False

    # run_init rejects invalid Tailscale hostname
    with pytest.raises(ValueError):
        hermes_mobile_setup.run_init(
            project_root=tmp_path,
            hostname='evil.example.com',
            bind='100.64.0.1',
            hermes_home=tmp_path,
            apply=False,
        )

    # format_repair_report redacts sensitive paths/pins by default
    rep = hermes_mobile_setup.format_repair_report({
        'summary': {'ok': 1, 'warn': 0, 'error': 0},
        'project_root': r'C:\Users\alice\Hermes',
        'hermes_dir': r'C:\Users\alice\.hermes',
        'tls_spki_pin': 'sha256/' + 'A' * 43 + '=',
        'checks': [{'id': 'cfg', 'status': 'ok', 'title': 'Config', 'detail': r'C:\Users\alice\desktop-app.json'}],
    })
    assert 'alice' not in rep and ('A' * 20) not in rep

    # pre_opensource_audit catches JSON double-backslash private paths & forbidden audit reports
    synth = tmp_path / 'synth_repo'
    synth.mkdir()
    (synth / 'fixture.json').write_text('{"cwd": "C:\\\\Users\\\\' + 'janedoe\\\\Projects\\\\secret"}', encoding='utf-8')
    audit_dir = synth / 'Audyty bezpieczenstwa'
    audit_dir.mkdir()
    (audit_dir / 'v0.4.2_audyt.json').write_text('{}', encoding='utf-8')
    report = pre_opensource_audit.audit_repository(synth, scan_dir_only=True)
    assert report['open_source_gate_ready'] is False
    assert report['tracked_secrets_clean'] is False


# ---------------------------------------------------------------------------
# v0.4.3 Astra + Neon Audit Remediation & Opcja A Crypto Regressions
# ---------------------------------------------------------------------------


def test_v043_reply_media_no_global_root_leak_unc_reject_and_hash_keyed_id(tmp_path: Path):
    """H-01/F-01, M-01, M-02: No global media root callback, empty tree clears roots,
    UNC file:// URI rejected before I/O, and file mutation produces a distinct media_id."""
    from hermes_mobile_bridge.reply_media import ReplyMediaRegistry, _normalize_candidate
    from hermes_mobile_bridge.stock_backend import StockHermesBackend

    backend = StockHermesBackend(tmp_path / 'hermes')
    assert not hasattr(backend, '_record_media_roots')
    assert not hasattr(backend, 'on_media_roots_discovered')

    reg = ReplyMediaRegistry(max_entries=32)
    proj_a = tmp_path / 'proj_a'
    proj_a.mkdir()
    reg.set_profile_workspace_roots('prof_a', [proj_a])
    assert reg._profile_workspace_roots.get('prof_a')
    # Empty list clears profile workspace roots (H-01/F-01)
    reg.set_profile_workspace_roots('prof_a', [])
    assert not reg._profile_workspace_roots.get('prof_a')

    # M-01: UNC file:// URI rejected lexically by _normalize_candidate
    assert _normalize_candidate('file:////attacker/share/a.png') is None
    assert _normalize_candidate('file:///\\\\attacker\\share\\a.png') is None

    # M-02: Mutating file bytes yields distinct media_id and never overwrites prior hash binding
    reg.add_allowed_roots([proj_a])
    f = proj_a / 'note.txt'
    f.write_text('version-1', encoding='utf-8')
    page1 = {'session_id': 's1', 'messages': [{'row_id': 1, 'role': 'assistant', 'text': f'MEDIA:{f}'}]}
    r1 = reg.enrich_view_page(page1, profile_ref='prof_a', device_id='dev-1')
    id1 = r1['messages'][0]['display_metadata']['reply_media'][0]['media_id']

    f.write_text('version-2-mutated', encoding='utf-8')
    page2 = {'session_id': 's1', 'messages': [{'row_id': 2, 'role': 'assistant', 'text': f'MEDIA:{f}'}]}
    r2 = reg.enrich_view_page(page2, profile_ref='prof_a', device_id='dev-1')
    id2 = r2['messages'][0]['display_metadata']['reply_media'][0]['media_id']
    assert id1 != id2
    # Earlier media_id now fails integrity check on read (hash preserved, not overwritten)
    with pytest.raises(KeyError):
        reg.read(id1, profile_ref='prof_a', device_id='dev-1')
    meta2, data2 = reg.read(id2, profile_ref='prof_a', device_id='dev-1')
    assert data2 == b'version-2-mutated'


def test_v043_voice_per_device_routing_and_no_plaintext_key_fallback(tmp_path: Path, monkeypatch):
    """Per-device voice routing through VoiceInbox + RoutedVoiceProcessor
    isolates local vs cloud devices, and plaintext .private secret files are ignored."""
    import io
    import wave

    from hermes_mobile_bridge.voice_inbox import VoiceInbox, VoiceScope
    from hermes_mobile_bridge.voice_providers import (
        RoutedVoiceProcessor,
        VoiceProviderStore,
        load_elevenlabs_api_key,
    )

    monkeypatch.delenv('ELEVENLABS_API_KEY', raising=False)
    priv = tmp_path / '.private'
    priv.mkdir()
    (priv / 'elevenlabs.key').write_text('sk_should_be_ignored_00000000000000\n', encoding='utf-8')
    (priv / 'voice-providers.json').write_text(
        json.dumps({'api_key': 'sk_should_be_ignored_11111111111111', 'stt_provider': 'elevenlabs', 'tts_provider': 'elevenlabs'}),
        encoding='utf-8',
    )
    assert load_elevenlabs_api_key(tmp_path) is None

    monkeypatch.setenv('ELEVENLABS_API_KEY', 'test-env-key')
    pstore = VoiceProviderStore(tmp_path / 'voice-providers.json', tmp_path, allow_cloud_voice=True)
    # Even if legacy global state was elevenlabs, dev-local stays local and dev-cloud uses elevenlabs
    pstore.update(stt_provider='local', tts_provider='local', device_id='dev-local')
    pstore.update(stt_provider='elevenlabs', tts_provider='elevenlabs', device_id='dev-cloud')

    def _wav() -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b'\x00\x00' * 1600)
        return buf.getvalue()

    class _FakeProc:
        def __init__(self, tag: str):
            self.tag = tag
            self.stt_calls = 0
            self.tts_calls = 0

        def transcribe(self, data: bytes) -> str:
            self.stt_calls += 1
            return f'{self.tag}-stt'

        def synthesize(self, text: str) -> bytes:
            self.tts_calls += 1
            return _wav()

    local_p = _FakeProc('local')
    cloud_p = _FakeProc('cloud')
    routed = RoutedVoiceProcessor(local_p, pstore, cloud_p)
    inbox = VoiceInbox(tmp_path / 'voice', routed)
    try:
        async def run():
            s_local = VoiceScope('default', 'dev-local', 'sess-1')
            s_cloud = VoiceScope('default', 'dev-cloud', 'sess-1')
            d_local = await inbox.upload(s_local, 'v-local', _wav())
            assert d_local['text'] == 'local-stt'
            assert cloud_p.stt_calls == 0
            assert local_p.stt_calls == 1

            d_cloud = await inbox.upload(s_cloud, 'v-cloud', _wav())
            assert d_cloud['text'] == 'cloud-stt'
            assert cloud_p.stt_calls == 1

            t_local = await inbox.synthesize(s_local, 'sp-local', 1, 'Cześć')
            assert t_local['status'] == 'ready'
            assert cloud_p.tts_calls == 0
            assert local_p.tts_calls == 1

            t_cloud = await inbox.synthesize(s_cloud, 'sp-cloud', 2, 'Cześć')
            assert t_cloud['status'] == 'ready'
            assert cloud_p.tts_calls == 1

        asyncio.run(run())
    finally:
        inbox.close()


def test_v043_logout_when_not_ready_health_body_and_coalescing(tmp_path: Path):
    """M-04/F-03, M-07: POST /mobile/v1/logout works when mobile_ready=False and revokes device;
    GET /mobile/v1/health rejects non-empty body and coalesces concurrent capabilities()."""
    from hermes_mobile_bridge.api import create_app
    from hermes_mobile_bridge.desktop_app import install_full_scope_guard
    from hermes_mobile_bridge.store import Store

    store = Store(tmp_path / 'meta.sqlite3', 'default')
    cap_calls = {'n': 0}

    class _SlowBackend:
        _expected_runtime = 'rt-1'
        generation = 1
        local_profiles_available = False
        local_profiles_write_available = False
        local_profiles_pc = 'a' * 64

        async def capabilities(self):
            cap_calls['n'] += 1
            await asyncio.sleep(0.05)
            return {'connected': True, 'sessions': []}

    backend = _SlowBackend()
    app = create_app(store, backend, tmp_path / 'artifacts')
    install_full_scope_guard(app, store, backend, {'mobile_ready': False, 'generation': 0, 'missing': ['mobile_history_available']})

    inv = store.invite()
    dev = store.request_pairing(inv, 'Phone-Guard')
    store.approve_pairing(dev)
    issued = store.poll_pairing(dev, inv)
    headers = {'Authorization': f"Bearer {issued['access_token']}"}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://localhost') as client:
            # M-07: non-empty GET /health body rejected with 400
            r_bad = await client.request('GET', '/mobile/v1/health', content=b'junk')
            assert r_bad.status_code == 400

            # Concurrent /health calls coalesce capabilities()
            res = await asyncio.gather(*[client.get('/mobile/v1/health') for _ in range(5)])
            assert all(r.status_code == 200 for r in res)
            assert cap_calls['n'] == 1

            # POST /mobile/v1/logout allowed even when mobile_ready=False and revokes device
            r_out = await client.post('/mobile/v1/logout', headers=headers)
            assert r_out.status_code == 200
            assert r_out.json().get('logged_out') is True
            # Subsequent authenticated call fails with 401
            r_after = await client.post('/mobile/v1/logout', headers=headers)
            assert r_after.status_code == 401

    try:
        asyncio.run(run())
    finally:
        store.close()


def test_v043_ota_fail_closed_unsigned_zip_and_tls13_enforced(tmp_path: Path, monkeypatch):
    """AppUpdateStore.read_apk() fails closed on unsigned ZIP;
    TLS 1.3 minimum version is enforced in cli.validate_server."""
    import io
    import ssl
    import zipfile

    from hermes_mobile_bridge import cli
    from hermes_mobile_bridge.app_updates import EXPECTED_PACKAGE_ID, AppUpdateStore

    ota_dir = tmp_path / 'ota'
    ota_dir.mkdir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('AndroidManifest.xml', b'unsigned')
    unsigned_apk = buf.getvalue()
    (ota_dir / 'Hermes-Mobile-0.4.3.apk').write_bytes(unsigned_apk)
    signer = 'c' * 64
    monkeypatch.setenv('HERMES_OTA_SIGNER_SHA256', signer)
    (ota_dir / 'manifest.json').write_text(
        json.dumps({
            'schema_version': 1,
            'package_id': EXPECTED_PACKAGE_ID,
            'version_code': 49,
            'version_name': '0.4.3',
            'apk_filename': 'Hermes-Mobile-0.4.3.apk',
            'apk_sha256': hashlib.sha256(unsigned_apk).hexdigest(),
            'apk_size': len(unsigned_apk),
            'signer_sha256': signer,
            'release_notes': 'unsigned test',
            'published_at': '2026-12-08T12:00:00Z',
        }),
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='UPDATE_INTEGRITY_FAILED'):
        AppUpdateStore(ota_dir).read_apk()

    # Verify TLS 1.3 constant present in cli.validate_server source
    import inspect
    src = inspect.getsource(cli.validate_server)
    assert 'TLSv1_3' in src and ssl.TLSVersion.TLSv1_3 is not None


def test_v043_rollback_modified_guard_export_backup_and_audit_akia(tmp_path: Path, monkeypatch):
    """run_rollback refuses locally modified files unless force=True;
    export_public_snapshot validates output dir; pre_opensource_audit catches 20-char key patterns."""
    import sys

    tools_dir = Path(__file__).resolve().parents[2] / 'tools'
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import export_public_snapshot
    import hermes_mobile_setup
    import pre_opensource_audit

    monkeypatch.setattr(hermes_mobile_setup, '_is_hermes_running', lambda: False)

    # run_rollback refuses locally modified file without force=True
    proj = tmp_path / 'proj'
    (proj / 'desktop-plugin').mkdir(parents=True)
    (proj / 'desktop-plugin' / 'plugin.js').write_bytes(b'// installed v2\n')
    target = tmp_path / 'target'
    target.mkdir()
    (target / 'plugin.js').write_bytes(b'// original v1\n')
    backup_root = tmp_path / 'backups'
    res = hermes_mobile_setup.run_setup(target_dir=target, backup_root=backup_root, project_root=proj, apply=True)
    bdir = Path(res['backup_dir'])
    (target / 'plugin.js').write_bytes(b'// user customized after install\n')
    with pytest.raises(ValueError, match='locally modified'):
        hermes_mobile_setup.run_rollback(backup_dir=bdir, apply=True)
    # force=True restores original
    rb = hermes_mobile_setup.run_rollback(backup_dir=bdir, apply=True, force=True)
    assert rb['applied'] is True
    assert (target / 'plugin.js').read_bytes() == b'// original v1\n'

    # 20-char AWS access key pattern caught by pre_opensource_audit
    synth = tmp_path / 'akia_repo'
    synth.mkdir()
    (synth / 'leak.txt').write_text('key=' + 'AKIA' + '0' * 16 + '\n', encoding='utf-8')
    rep = pre_opensource_audit.audit_repository(synth, scan_dir_only=True)
    assert rep['open_source_gate_ready'] is False
    assert any(f['rule'] == 'aws_access_key_id' for f in rep['advisory_findings'])
    assert rep['files_read'] >= 1
    assert rep['files_unreadable_count'] == 0

    # export_public_snapshot validates safe output dir
    assert hasattr(export_public_snapshot, '_validate_safe_output_dir')


def test_asgi_ws_host_and_full_scope_guards(tmp_path: Path):
    """Pure ASGI host and full-scope guards reject disallowed WebSocket scopes."""
    from fastapi import FastAPI, WebSocket
    from starlette.websockets import WebSocketDisconnect

    from hermes_mobile_bridge.desktop_app import install_full_scope_guard, install_host_guard

    store = Store(tmp_path / 'ws-guard.sqlite3', 'default')
    try:
        app = FastAPI()

        @app.websocket('/mobile/v1/notifications/stream')
        async def ws_ok(ws: WebSocket):
            await ws.accept()
            await ws.close()

        @app.websocket('/admin/evil')
        async def ws_bad(ws: WebSocket):
            await ws.accept()
            await ws.close()

        class _DummyLink:
            def connected(self):
                return True

        install_full_scope_guard(app, store, _DummyLink(), {'ready': True})
        install_host_guard(app, {'pc.example.ts.net', 'pc.example.ts.net:8443'})

        with TestClient(app) as client:
            with pytest.raises(WebSocketDisconnect) as exc_host, client.websocket_connect(
                '/mobile/v1/notifications/stream',
                headers={'host': 'evil.invalid:8443'},
            ):
                pass
            assert exc_host.value.code == 4403

            with pytest.raises(WebSocketDisconnect) as exc_scope, client.websocket_connect(
                '/admin/evil',
                headers={'host': 'pc.example.ts.net:8443'},
            ):
                pass
            assert exc_scope.value.code == 1008
    finally:
        store.close()


def test_notification_hub_grant_rev_and_clear_device():
    """DirectNotificationHub tracks grant_rev and evicts buffers/subscribers on clear_device."""
    hub = notifications.DirectNotificationHub()

    async def run():
        hub.publish('dev-1', 'approval', kind='approval', grant_rev=3)
        backlog, queue, unsub = hub.subscribe('dev-1', include_grant_rev=True)
        try:
            assert len(backlog) == 1
            assert backlog[0][1] == 3
            hub.clear_device('dev-1')
            evicted = await asyncio.wait_for(queue.get(), timeout=1.0)
            assert evicted is None
            backlog2, _q2, unsub2 = hub.subscribe('dev-1', include_grant_rev=True)
            try:
                assert backlog2 == []
            finally:
                unsub2()
        finally:
            unsub()

    asyncio.run(run())


def test_voice_provider_store_atomic_save_and_ooxml_validation(tmp_path: Path, monkeypatch):
    """VoiceProviderStore.update does not mutate memory on save failure; OOXML ZIP requires Content_Types."""
    vp = VoiceProviderStore(
        tmp_path / 'vp.json',
        tmp_path,
        key_loader=lambda: 'sk_test_12345',
        allow_cloud_voice=True,
    )
    assert vp.stt_provider_for('dev-1') == 'local'

    def _boom(_payload):
        raise OSError('disk full')

    monkeypatch.setattr(vp, '_save', _boom)
    with pytest.raises(OSError):
        vp.update(stt_provider='elevenlabs', device_id='dev-1')
    assert vp.stt_provider_for('dev-1') == 'local'

    # OOXML .docx missing [Content_Types].xml must be rejected
    bad_docx = _zip({'word/document.xml': b'<w:document/>'})
    with pytest.raises(ValueError, match='UNSUPPORTED_OR_MISMATCHED_TYPE'):
        attachments.validate_attachment_bytes(
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            bad_docx,
            'bad.docx',
        )


def test_reply_media_workspace_eviction_and_setup_security_guards(tmp_path: Path):
    """ReplyMediaRegistry evicts removed profile workspace roots; setup/audit enforce strict guards."""
    import sys

    ws1 = tmp_path / 'ws1'
    ws1.mkdir()
    csv_file = ws1 / 'report.csv'
    csv_file.write_text('a,b\n1,2\n', encoding='utf-8')
    reg = ReplyMediaRegistry(allowed_roots=[], allow_workspace=True)
    reg.sync_profile_workspace_roots({'p1': [ws1]})
    page = {'messages': [{'role': 'assistant', 'text': f'MEDIA:{csv_file}\n'}]}
    enriched = reg.enrich_view_page(page, profile_ref='p1', device_id='dev-1')
    items = (enriched['messages'][0].get('display_metadata') or {}).get('reply_media') or []
    assert len(items) == 1
    media_id = items[0]['media_id']
    assert reg.read(media_id, profile_ref='p1', device_id='dev-1') is not None
    # Removing profile p1 evicts its workspace root and registered entry
    reg.sync_profile_workspace_roots({})
    with pytest.raises(KeyError):
        reg.read(media_id, profile_ref='p1', device_id='dev-1')

    tools_dir = Path(__file__).resolve().parents[2] / 'tools'
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import hermes_mobile_setup
    import pre_opensource_audit

    # Health probe refuses non-tailnet hosts
    probe_bad = hermes_mobile_setup._probe_bridge_health('https://example.com:8443/mobile/v1/health')
    assert probe_bad['reachable'] is False and probe_bad['error'] == 'DISALLOWED_HOST'

    # UNC path rejected by validate_safe_directory
    with pytest.raises(ValueError, match='UNC'):
        hermes_mobile_setup.validate_safe_directory(r'\\server\share\dir')

    # Rollback rejects disallowed filename and non-bool existed_before
    bdir = tmp_path / 'bad-backup'
    (bdir / 'files').mkdir(parents=True)
    target = tmp_path / 'rb-target'
    target.mkdir()
    (bdir / 'manifest.json').write_text(
        json.dumps({
            'schema_version': 1,
            'target_dir': str(target),
            'installed_files': [{'rel_path': 'desktop-app.json', 'existed_before': False}],
        }),
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='Unsafe rel_path'):
        hermes_mobile_setup.run_rollback(backup_dir=bdir, apply=False)

    # pre_opensource_audit catches .pyc and JSON dict-key secrets
    scan_dir = tmp_path / 'scan-repo'
    scan_dir.mkdir()
    (scan_dir / 'mod.pyc').write_bytes(b'\x00\x01\x02\x03')
    synth_key = 'AKIA' + '1' * 16
    (scan_dir / 'keys.json').write_text(json.dumps({synth_key: 'ok'}), encoding='utf-8')
    rep = pre_opensource_audit.audit_repository(scan_dir, scan_dir_only=True)
    assert rep['open_source_gate_ready'] is False
    assert 'mod.pyc' in rep['forbidden_files']
    assert any(f['rule'] == 'aws_access_key_id' for f in rep['advisory_findings'])


def test_r3_voice_toctou_and_device_purge(tmp_path: Path):
    """RoutedVoiceProcessor enforces expected_provider (anti-TOCTOU); VoiceInbox.purge_device scrubs only target device."""
    from hermes_mobile_bridge.voice_inbox import VoiceInbox, VoiceScope
    from hermes_mobile_bridge.voice_providers import RoutedVoiceProcessor
    from hermes_mobile_bridge.voice_studio import VoiceStudioUnavailable

    vp = VoiceProviderStore(
        tmp_path / 'vp.json',
        tmp_path,
        key_loader=lambda: 'sk_test_12345',
        allow_cloud_voice=True,
    )
    vp.update(stt_provider='elevenlabs', tts_provider='elevenlabs', device_id='dev-a')
    assert vp.stt_provider_for('dev-a') == 'elevenlabs'

    class _DummyProc:
        def transcribe(self, data: bytes) -> str:
            return 'ok'

        def synthesize(self, text: str) -> bytes:
            return b'\x00' * 320

    routed = RoutedVoiceProcessor(_DummyProc(), vp, _DummyProc())
    # Mismatched expected_provider fails closed before invoking either backend
    with pytest.raises(VoiceStudioUnavailable):
        routed.transcribe(b'\x00' * 320, device_id='dev-a', expected_provider='local')
    with pytest.raises(VoiceStudioUnavailable):
        routed.synthesize('hello', device_id='dev-a', expected_provider='local')

    vp.clear_device('dev-a')
    assert vp.stt_provider_for('dev-a') == 'local'
    assert vp.tts_provider_for('dev-a') == 'local'

    # VoiceInbox.purge_device expires only dev-a records and keeps dev-b intact
    class _LocalOk:
        @staticmethod
        def validate_audio(_data: bytes) -> dict:
            return {'sample_rate': 16000, 'channels': 1, 'sample_width': 2}

        def transcribe(self, _data: bytes) -> str:
            return 'transcript'

        def synthesize(self, _text: str) -> bytes:
            import io
            import wave

            buf = io.BytesIO()
            with wave.open(buf, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(b'\x00\x00' * 2400)
            return buf.getvalue()

    inbox = VoiceInbox(tmp_path / 'inbox', _LocalOk())
    try:
        scope_a = VoiceScope('home', 'dev-a', 'sess-1')
        scope_b = VoiceScope('home', 'dev-b', 'sess-1')
        asyncio.run(inbox.synthesize(scope_a, 'tts-a', 1, 'hello a'))
        asyncio.run(inbox.synthesize(scope_b, 'tts-b', 1, 'hello b'))
        purged = inbox.purge_device('dev-a')
        assert purged >= 1
        row_a = inbox.db.execute("SELECT status FROM tts WHERE id='tts-a'").fetchone()
        row_b = inbox.db.execute("SELECT status FROM tts WHERE id='tts-b'").fetchone()
        assert row_a['status'] == 'expired'
        assert row_b['status'] == 'ready'
    finally:
        inbox.close()


def test_r3_reply_media_workspace_and_future_mtime_guards(tmp_path: Path):
    """ReplyMediaRegistry rejects UNC roots, denied ancestor segments (.ssh/sub), and future mtime > 300s."""
    import os
    import time

    from hermes_mobile_bridge.reply_media import _is_valid_allowed_root

    # UNC & device roots rejected without disk resolution
    assert _is_valid_allowed_root(Path(r'\\server\share\exports'), is_workspace=True) is None

    # Workspace root nested under .ssh is rejected (full-path denied segments check)
    ssh_sub = tmp_path / '.ssh' / 'sub'
    ssh_sub.mkdir(parents=True)
    assert _is_valid_allowed_root(ssh_sub, is_workspace=True) is None

    # Workspace file with mtime > 300s in the future is rejected
    ws = tmp_path / 'ws_future'
    ws.mkdir()
    future_csv = ws / 'future.csv'
    future_csv.write_text('a,b\n1,2\n', encoding='utf-8')
    now = time.time()
    os.utime(future_csv, (now + 600, now + 600))

    reg = ReplyMediaRegistry(allowed_roots=[], allow_workspace=True)
    reg.sync_profile_workspace_roots({'p1': [ws]})
    page = {'messages': [{'role': 'assistant', 'text': f'MEDIA:{future_csv}\n'}]}
    enriched = reg.enrich_view_page(page, profile_ref='p1', device_id='dev-1')
    items = (enriched['messages'][0].get('display_metadata') or {}).get('reply_media') or []
    assert items == []


def test_r3_stock_backend_strict_identity_and_rpc_validation(tmp_path: Path):
    """StockHermesBackend preserves None execution_generation, rejects explicit null choices, and validates RPC results."""
    from hermes_mobile_bridge.stock_backend import StockHermesBackend, _normalize_pending_item

    # Missing execution_generation stays None (never fabricated as 0)
    norm = _normalize_pending_item({'prompt_id': 'p1', 'kind': 'approval', 'command': 'ls'})
    assert norm is not None and norm['execution_generation'] is None
    # Explicit null choices rejected
    assert _normalize_pending_item({'prompt_id': 'p2', 'kind': 'approval', 'choices': None}) is None

    # interrupt_local_profile reflects interrupted=False rather than hardcoding stopped=True
    backend = StockHermesBackend(hermes_home=tmp_path)
    backend._profiles = {'p1': type('E', (), {'name': 'default', 'profile_ref': 'p1'})()}
    backend._resolve_profile = lambda ref: backend._profiles[ref]

    async def _noop_ensure():
        return None

    async def _fake_rpc(method, params):
        if method == 'session.interrupt':
            return {'interrupted': False}
        if method == 'session.steer':
            return {}
        return {}

    backend.ensure_connected = _noop_ensure
    backend._ws_rpc = _fake_rpc
    res = asyncio.run(backend.interrupt_local_profile('p1', 'sess-1', 1, authorize=lambda: None))
    assert res['stopped'] is False
    assert res['interrupted'] is False

    from hermes_mobile_bridge import local_profiles as lp
    with pytest.raises(lp.LocalProfilesError):
        asyncio.run(backend.steer_local_profile('p1', 'sess-1', 'nudge', execution_generation=1, authorize=lambda: None))


def test_r3_apk_multi_signer_png_crc_and_setup_guards(tmp_path: Path, monkeypatch):
    """APK v2 rejects >1 signer block; PNG scanner flags bad CRC & trailing bytes; _is_hermes_running fails closed."""
    import struct
    import subprocess
    import sys
    import zlib

    from hermes_mobile_bridge.app_updates import extract_apk_v2_v3_signer_sha256

    # Build a synthetic APK Signing Block with 2 identical signer entries under v2 ID (0x7109871a)
    cert = b'\x30\x82\x01\x00' + b'C' * 32
    certs_seq = struct.pack('<I', len(cert)) + cert
    signed_data = struct.pack('<I', 0) + struct.pack('<I', len(certs_seq)) + certs_seq
    signer = struct.pack('<I', len(signed_data)) + signed_data
    two_signers = struct.pack('<I', len(signer)) + signer + struct.pack('<I', len(signer)) + signer
    v2_val = struct.pack('<I', len(two_signers)) + two_signers
    pair = struct.pack('<QI', 4 + len(v2_val), 0x7109871A) + v2_val
    block_size = len(pair) + 8 + 16
    sig_block = struct.pack('<Q', block_size) + pair + struct.pack('<Q', block_size) + b'APK Sig Block 42'
    # Minimal ZIP EOCD pointing cd_offset right after sig_block
    cd_offset = len(sig_block)
    eocd = struct.pack('<IHHHHIIH', 0x06054B50, 0, 0, 0, 0, 0, cd_offset, 0)
    assert extract_apk_v2_v3_signer_sha256(sig_block + eocd) == set()

    tools_dir = Path(__file__).resolve().parents[2] / 'tools'
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import hermes_mobile_setup
    import pre_opensource_audit

    # PNG with valid IHDR + IEND + trailing bytes -> flagged
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack('>I', len(data)) + ctype + data + struct.pack('>I', crc)

    ihdr = _chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
    iend = _chunk(b'IEND', b'')
    trailing_png = tmp_path / 'trailing.png'
    trailing_png.write_bytes(b'\x89PNG\r\n\x1a\n' + ihdr + iend + b'EXTRA')
    assert any('trailing' in s.lower() for s in pre_opensource_audit._scan_png_chunks(trailing_png))

    # PNG with corrupted CRC -> flagged
    bad_crc_png = tmp_path / 'badcrc.png'
    bad_crc_png.write_bytes(b'\x89PNG\r\n\x1a\n' + ihdr[:-1] + bytes([ihdr[-1] ^ 0xFF]) + iend)
    assert any('crc' in s.lower() for s in pre_opensource_audit._scan_png_chunks(bad_crc_png))

    # _is_hermes_running fails closed (returns True) on subprocess failure on Windows
    if sys.platform == 'win32':
        monkeypatch.setattr(subprocess, 'check_output', lambda *a, **kw: (_ for _ in ()).throw(OSError('blocked')))
        assert hermes_mobile_setup._is_hermes_running() is True


def test_r4_tts_chunk_recheck_and_active_voice_purge(tmp_path: Path):
    """Multi-chunk TTS aborts mid-loop on provider revoke; purge_device scrubs active task on completion."""
    import io
    import wave

    from hermes_mobile_bridge.voice_inbox import VoiceExpired, VoiceInbox, VoiceScope
    from hermes_mobile_bridge.voice_providers import RoutedVoiceProcessor
    from hermes_mobile_bridge.voice_studio import VoiceStudioUnavailable

    vp = VoiceProviderStore(
        tmp_path / 'vp.json',
        tmp_path,
        key_loader=lambda: 'sk_test_12345',
        allow_cloud_voice=True,
    )
    vp.update(tts_provider='elevenlabs', device_id='dev-c')

    def _wav() -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(b'\x00\x00' * 1200)
        return buf.getvalue()

    calls = {'count': 0}

    class _CloudProc:
        def transcribe(self, _d: bytes) -> str:
            return 'ok'

        def synthesize(self, _t: str) -> bytes:
            calls['count'] += 1
            if calls['count'] == 1:
                vp.clear_device('dev-c')
            return _wav()

    routed = RoutedVoiceProcessor(_CloudProc(), vp, _CloudProc())
    long_text = ('To jest długie zdanie testowe do podziału na dwa fragmenty. ' * 45).strip()
    with pytest.raises(VoiceStudioUnavailable):
        routed.synthesize(long_text, device_id='dev-c', expected_provider='elevenlabs')
    assert calls['count'] == 1

    # Active TTS task purged mid-flight must expire & leave no ready audio on completion
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowLocal:
        @staticmethod
        def validate_audio(_d: bytes) -> dict:
            return {'sample_rate': 16000, 'channels': 1, 'sample_width': 2}

        def transcribe(self, _d: bytes) -> str:
            return 'ok'

        def synthesize(self, _t: str) -> bytes:
            import time as _tmod
            started.set()
            deadline = _tmod.monotonic() + 3.0
            while not release.is_set() and _tmod.monotonic() < deadline:
                _tmod.sleep(0.01)
            return _wav()

    inbox = VoiceInbox(tmp_path / 'inbox-active', _SlowLocal())
    try:
        async def _run():
            scope = VoiceScope('home', 'dev-z', 'sess-1')
            inbox.reserve_speech(scope, 'tts-active', 1, 'hello')
            task = asyncio.create_task(inbox.process_speech(scope, 'tts-active', 'hello'))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            assert inbox.purge_device('dev-z') >= 1
            release.set()
            with pytest.raises(VoiceExpired):
                await task

        asyncio.run(_run())
        row = inbox.db.execute("SELECT status, audio_hash FROM tts WHERE id='tts-active'").fetchone()
        assert row['status'] == 'expired'
        assert row['audio_hash'] is None
    finally:
        inbox.close()


def test_r4_stock_backend_strict_rpc_and_duplicate_apk_scheme(tmp_path: Path):
    """StockHermesBackend rejects string 'false' / None revision / empty force_refresh; APK rejects duplicate v2 ID."""
    import struct

    from hermes_mobile_bridge import local_profiles as lp
    from hermes_mobile_bridge.app_updates import extract_apk_v2_v3_signer_sha256
    from hermes_mobile_bridge.stock_backend import StockHermesBackend

    backend = StockHermesBackend(hermes_home=tmp_path)
    backend._profiles = {'p1': type('E', (), {'name': 'default', 'profile_ref': 'p1', 'profile_id': 'p1'})()}
    backend._resolve_profile = lambda ref: backend._profiles[ref]

    async def _noop():
        return None

    backend.ensure_connected = _noop

    # interrupt with string 'false' must fail closed (not bool('false') == True)
    async def _rpc_str_false(_m, _p):
        return {'interrupted': 'false'}

    backend._ws_rpc = _rpc_str_false
    with pytest.raises(lp.LocalProfilesError):
        asyncio.run(backend.interrupt_local_profile('p1', 's1', 1, authorize=lambda: None))

    # _validate_mutate_result rejects {'revision': None} and {'applied': False}
    with pytest.raises(lp.LocalProfilesError):
        backend._validate_mutate_result({'revision': None})
    with pytest.raises(lp.LocalProfilesError):
        backend._validate_mutate_result({'applied': False})

    # Duplicate v2 scheme ID in APK signing block is rejected even with 1 signer each
    cert = b'\x30\x82\x01\x00' + b'D' * 32
    certs_seq = struct.pack('<I', len(cert)) + cert
    signed_data = struct.pack('<I', 0) + struct.pack('<I', len(certs_seq)) + certs_seq
    signer = struct.pack('<I', len(signed_data)) + signed_data
    one_signer = struct.pack('<I', len(signer)) + signer
    v2_val = struct.pack('<I', len(one_signer)) + one_signer
    pair = struct.pack('<QI', 4 + len(v2_val), 0x7109871A) + v2_val
    pairs = pair + pair
    block_size = len(pairs) + 8 + 16
    sig_block = struct.pack('<Q', block_size) + pairs + struct.pack('<Q', block_size) + b'APK Sig Block 42'
    eocd = struct.pack('<IHHHHIIH', 0x06054B50, 0, 0, 0, 0, 0, len(sig_block), 0)
    assert extract_apk_v2_v3_signer_sha256(sig_block + eocd) == set()


def test_r5_logout_purges_submitted_blobs_cli_prune_and_fstat_signer(tmp_path: Path, monkeypatch, capsys):
    """POST /logout purges submitted blobs & addressed_uploads_v1; CLI prune-submitted-artifacts works; signer rejects oversize."""
    import json as _json
    from fastapi.testclient import TestClient
    from test_api import SyntheticBackend

    from hermes_mobile_bridge.api import create_app
    from hermes_mobile_bridge.app_updates import resolve_expected_signer
    from hermes_mobile_bridge.cli import main as cli_main
    from hermes_mobile_bridge.store import Store

    # 1. resolve_expected_signer rejects > 256 byte file via fstat and accepts valid <= 256 byte file
    monkeypatch.delenv('HERMES_OTA_SIGNER_SHA256', raising=False)
    ota_root = tmp_path / '.private' / 'ota'
    ota_root.mkdir(parents=True)
    signer_file = tmp_path / '.private' / 'ota-signer.sha256'
    signer_file.write_text('a' * 64 + (' ' * 300), encoding='utf-8')
    assert resolve_expected_signer(ota_root) != 'a' * 64
    signer_file.write_text('a' * 64 + '\n', encoding='utf-8')
    assert resolve_expected_signer(ota_root) == 'a' * 64

    # 2. Logout purges submitted blobs + frees staging quota; CLI prune-submitted-artifacts removes old submitted blobs
    data_dir = tmp_path / 'bridge-data'
    art_dir = data_dir / 'artifacts'
    art_dir.mkdir(parents=True)
    store = Store(data_dir / 'metadata.sqlite3')
    backend = SyntheticBackend()

    async def _caps():
        return {'configured': True, 'connected': True, 'attachments': True}

    backend.capabilities = _caps

    inv1 = store.invite()
    dev1 = store.request_pairing(inv1, 'phone-1')
    store.approve_pairing(dev1)
    tok1 = store.poll_pairing(dev1, inv1)['access_token']

    inv2 = store.invite()
    dev2 = store.request_pairing(inv2, 'phone-2')
    store.approve_pairing(dev2)
    tok2 = store.poll_pairing(dev2, inv2)['access_token']

    app = create_app(store, backend, art_dir, allow_loopback_http=True, staging_ttl_seconds=60)
    png_data = (
        b'\x89PNG\r\n\x1a\n'
        + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
        + b'synthetic'
    )
    try:
        with TestClient(app, base_url='http://127.0.0.1') as client:
            r1 = client.post(
                '/mobile/v1/uploads',
                headers={'Authorization': f'Bearer {tok1}'},
                data={'session_id': 's1'},
                files={'file': ('a.png', png_data, 'image/png')},
            )
            aid1 = r1.json()['artifact_id']
            s1 = client.post(
                '/mobile/v1/sessions/s1/submissions',
                headers={'Authorization': f'Bearer {tok1}'},
                json={'submission_id': 'sub-1', 'text': 'hi', 'attachments': [aid1]},
            )
            assert s1.status_code == 200
            assert (art_dir / aid1).is_file()

            r2 = client.post(
                '/mobile/v1/uploads',
                headers={'Authorization': f'Bearer {tok2}'},
                data={'session_id': 's1'},
                files={'file': ('b.png', png_data, 'image/png')},
            )
            aid2 = r2.json()['artifact_id']
            s2 = client.post(
                '/mobile/v1/sessions/s1/submissions',
                headers={'Authorization': f'Bearer {tok2}'},
                json={'submission_id': 'sub-2', 'text': 'hi', 'attachments': [aid2]},
            )
            assert s2.status_code == 200

            # Logout dev1 -> removes dev1's submitted blob & DB row, leaves dev2's intact
            lo = client.post('/mobile/v1/logout', headers={'Authorization': f'Bearer {tok1}'}, json={})
            assert lo.status_code == 200
            assert not (art_dir / aid1).exists()
            assert store.db.execute('SELECT COUNT(*) FROM artifacts WHERE id=?', (aid1,)).fetchone()[0] == 0
            assert (art_dir / aid2).is_file()
    finally:
        store.close()

    # CLI prune-submitted-artifacts --older-than-hours 0 cleans dev2's submitted blob
    capsys.readouterr()
    rc = cli_main(['--data-dir', str(data_dir), 'prune-submitted-artifacts', '--older-than-hours', '0'])
    assert rc == 0
    out = _json.loads(capsys.readouterr().out)
    assert out['pruned_submitted_artifacts'] == 1
    assert not (art_dir / aid2).exists()


def test_v100_support_report_redaction_strips_hosts_ips_sids_tokens_and_paths():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        '_setup_redact_check',
        Path(__file__).resolve().parents[2] / 'tools' / 'hermes_mobile_setup.py',
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    synthetic_host = 'demo-pc.example.ts.net'
    synthetic_ts_ip = '100.64.0.99'
    synthetic_sid = 'S-1-5-' + '21-123456789-987654321-111111111-1001'
    sample = (
        f'Host {synthetic_host} ip {synthetic_ts_ip} lan 192.168.1.45 '
        'pin sha256/ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 '
        'Bearer secret-token-123456 '
        r'path C:\Users\alice\AppData and C:/Users/bob/Desktop '
        f'sid {synthetic_sid}'
    )
    redacted = mod._redact_support_text(sample)
    for forbidden in (synthetic_host, synthetic_ts_ip, '192.168.1.45', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ123456', 'secret-token-123456', 'alice', 'bob', '987654321'):
        assert forbidden not in redacted
    assert '<redacted>.ts.net' in redacted
    assert '100.x.x.<redacted>' in redacted
    assert '<lan-ip>' in redacted
    assert 'sha256/<redacted>' in redacted
    assert 'Bearer <redacted>' in redacted
    assert 'S-1-5-21-<redacted>' in redacted
