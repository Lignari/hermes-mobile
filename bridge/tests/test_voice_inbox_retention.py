"""Disposable retention tests: synchronous fixture processor, real Windows DPAPI."""
import asyncio
import os
import sqlite3
import threading
from pathlib import Path

import pytest
from test_voice_inbox import Processor, pcm

from hermes_mobile_bridge.voice_inbox import VoiceInbox, VoiceScope


class Clock:
    def __init__(self):
        self.value = 1_800_000_000.0

    def __call__(self):
        return self.value


def test_default_retention_expires_payload_without_replaying_stable_id(tmp_path):
    import hermes_mobile_bridge.voice_inbox as module

    clock = Clock()
    processor = Processor()
    root = tmp_path / 'inbox'
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(root, processor, time_source=clock)
    try:
        draft = asyncio.run(inbox.upload(scope, 'stable', pcm()))
        clock.value += 86399
        assert asyncio.run(inbox.get(scope, 'stable')) == draft
        assert inbox.reserve_upload(scope, 'stable', pcm()) == draft
        clock.value += 1
        expired = getattr(module, 'VoiceExpired', None)
        assert expired is not None, 'Known expiry must have a distinct refusal'
        assert inbox.cleanup() == 1
        with pytest.raises(expired):
            asyncio.run(inbox.get(scope, 'stable'))
        row = inbox.db.execute('SELECT * FROM drafts').fetchone()
        assert row['status'] == 'expired'
        assert row['text'] is None
        assert row['audio_hash'] == draft['audio_sha256']
        assert row['revision'] == draft['revision']
        assert not list(root.glob('*.bin'))
    finally:
        inbox.close()
    reopened = VoiceInbox(root, processor, time_source=clock)
    try:
        with pytest.raises(expired):
            reopened.reserve_upload(scope, 'stable', pcm())
        assert processor.stt_calls == 1
    finally:
        reopened.close()


def test_default_budget_counts_both_lanes_not_duplicate_ids(tmp_path):
    from hermes_mobile_bridge.voice_inbox import VoiceBusy, VoiceExpired

    processor = Processor()
    clock = Clock()
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(tmp_path / 'inbox', processor, time_source=clock)
    try:
        for index in range(10):
            asyncio.run(inbox.upload(scope, f'stt{index}', pcm()))
            asyncio.run(inbox.synthesize(scope, f'tts{index}', index, 'canonical'))
        assert inbox.reserve_upload(scope, 'stt0', pcm())['status'] == 'draft'
        assert inbox.reserve_speech(scope, 'tts0', 0, 'canonical')['status'] == 'ready'
        with pytest.raises(VoiceBusy):
            inbox.reserve_upload(scope, 'over-stt', pcm())
        with pytest.raises(VoiceBusy):
            inbox.reserve_speech(scope, 'over-tts', 999, 'canonical')
        clock.value += 86400
        assert inbox.cleanup() == 20
        assert inbox.reserve_upload(scope, 'new-id', pcm())['status'] == 'queued'
        with pytest.raises(VoiceExpired):
            inbox.reserve_upload(scope, 'stt0', pcm())
        assert processor.stt_calls == processor.tts_calls == 10
    finally:
        inbox.close()


def test_unlink_failure_keeps_tombstone_and_holds_disk_slot_until_retry(tmp_path, monkeypatch):
    from hermes_mobile_bridge.voice_inbox import VoiceBusy, VoiceExpired

    clock = Clock()
    root = tmp_path / 'inbox'
    scope = VoiceScope('home', 'device', 'session')
    processor = Processor()
    inbox = VoiceInbox(root, processor, retention_seconds=10, max_payloads=1, time_source=clock)
    asyncio.run(inbox.upload(scope, 'old', pcm()))
    target = next(root.glob('*.bin'))
    original = Path.unlink

    def locked(path, *args, **kwargs):
        if path == target:
            raise PermissionError('fixture locked encrypted audio')
        return original(path, *args, **kwargs)

    try:
        clock.value += 10
        with monkeypatch.context() as patch:
            patch.setattr(Path, 'unlink', locked)
            assert inbox.cleanup() == 1
            with pytest.raises(VoiceExpired):
                inbox.reserve_upload(scope, 'old', pcm())
            with pytest.raises(VoiceBusy):
                inbox.reserve_upload(scope, 'new', pcm())
            assert target.exists()
            assert inbox.db.execute('SELECT text FROM drafts').fetchone()[0] is None
        assert inbox.cleanup() == 0
        assert not target.exists()
        assert inbox.reserve_upload(scope, 'new', pcm())['status'] == 'queued'
    finally:
        inbox.close()


def test_completed_gc_does_not_revisit_all_historical_tombstones(tmp_path, monkeypatch):
    clock = Clock()
    root = tmp_path / 'inbox'
    inbox = VoiceInbox(root, Processor(), retention_seconds=1, time_source=clock)
    scope = VoiceScope('home', 'device', 'session')
    try:
        asyncio.run(inbox.upload(scope, 'old', pcm()))
        clock.value += 1
        assert inbox.cleanup() == 1
        calls = []
        original = Path.unlink

        def tracked(path, *args, **kwargs):
            calls.append(path)
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'unlink', tracked)
        assert inbox.cleanup() == 0
        assert calls == []
    finally:
        inbox.close()


@pytest.mark.parametrize('lane', ['stt', 'tts'])
def test_expiry_refuses_every_operation_and_reopen_without_cross_scope_leak(tmp_path, lane):
    from hermes_mobile_bridge.voice_inbox import VoiceConflict, VoiceExpired

    clock = Clock()
    processor = Processor()
    scope = VoiceScope('home', 'device', 'session')
    foreign = VoiceScope('home', 'device', 'elsewhere')
    root = tmp_path / 'inbox'
    inbox = VoiceInbox(root, processor, retention_seconds=10, time_source=clock)
    if lane == 'stt':
        original = asyncio.run(inbox.upload(scope, 'stable', pcm()))
        asyncio.run(inbox.review(scope, 'stable', 1, 'private reviewed text'))
    else:
        original = asyncio.run(inbox.synthesize(scope, 'stable', 7, 'canonical text'))
    table = 'drafts' if lane == 'stt' else 'tts'
    before = dict(inbox.db.execute(f'SELECT * FROM {table}').fetchone())
    clock.value += 10
    assert inbox.cleanup() == 1
    inbox.close()
    clock.value -= 1000  # Persisted tombstones/high-water survive clock rollback.
    inbox = VoiceInbox(root, processor, retention_seconds=999999, time_source=clock)
    try:
        row = dict(inbox.db.execute(f'SELECT * FROM {table}').fetchone())
        for key in ('owner', 'id', 'session', 'audio_hash', 'created_at', 'expires_at'):
            assert row[key] == before[key]
        assert row['status'] == 'expired'
        if lane == 'stt':
            assert row['revision'] == 2
            assert row['text'] is None
            operations = [
                inbox.get(scope, 'stable'), inbox.get_recording(scope, 'stable'),
                inbox.review(scope, 'stable', 2, 'another text'),
                inbox.process_upload(scope, 'stable'), inbox.upload(scope, 'stable', pcm() + b'changed'),
            ]
            with pytest.raises(VoiceExpired):
                inbox.reserve_upload(scope, 'stable', pcm() + b'changed')
            with pytest.raises(VoiceConflict):
                inbox.reserve_upload(foreign, 'stable', pcm())
            for other in (foreign, VoiceScope('else', 'device', 'session'),
                          VoiceScope('home', 'other', 'session')):
                with pytest.raises(KeyError):
                    asyncio.run(inbox.get(other, 'stable'))
        else:
            assert row['message_id'] == '7'  # Literal int JSON, not string "7".
            assert row['text_hash'] == before['text_hash']
            operations = [
                inbox.get_speech(scope, 'stable'), inbox.get_audio(scope, 'stable'),
                inbox.process_speech(scope, 'stable', 'different text'),
                inbox.synthesize(scope, 'stable', '7', 'different text'),
            ]
            with pytest.raises(VoiceExpired):
                inbox.reserve_speech(scope, 'stable', '7', 'different text')
            with pytest.raises(VoiceConflict):
                inbox.reserve_speech(foreign, 'stable', 7, 'canonical text')
            for other in (foreign, VoiceScope('else', 'device', 'session'),
                          VoiceScope('home', 'other', 'session')):
                with pytest.raises(KeyError):
                    asyncio.run(inbox.get_speech(other, 'stable'))
        for operation in operations:
            with pytest.raises(VoiceExpired):
                asyncio.run(operation)
        assert processor.stt_calls + processor.tts_calls == 1
        assert original['id'] == row['id']
        assert not list(root.glob('*.bin'))
        if lane == 'stt':
            assert inbox._dto(scope, row)['submission_id'] == original['submission_id']
    finally:
        inbox.close()


@pytest.mark.parametrize('lane', ['stt', 'tts'])
def test_unstarted_queued_claim_expires_and_frees_slot(tmp_path, lane):
    from hermes_mobile_bridge.voice_inbox import VoiceExpired

    clock = Clock()
    processor = Processor()
    inbox = VoiceInbox(tmp_path / 'inbox', processor, retention_seconds=2,
                       max_payloads=1, time_source=clock)
    scope = VoiceScope('home', 'device', 'session')
    try:
        if lane == 'stt':
            inbox.reserve_upload(scope, 'queued', pcm())
        else:
            inbox.reserve_speech(scope, 'queued', '007', 'canonical')
        clock.value += 2
        with pytest.raises(VoiceExpired):
            asyncio.run(inbox.process_upload(scope, 'queued') if lane == 'stt'
                        else inbox.process_speech(scope, 'queued', 'canonical'))
        assert processor.stt_calls == processor.tts_calls == 0
        assert inbox.reserve_upload(scope, 'next', pcm())['status'] == 'queued'
    finally:
        inbox.close()


@pytest.mark.parametrize('lane', ['stt', 'tts'])
def test_only_active_inference_is_protected_and_awaiter_cancel_does_not_cancel_thread(tmp_path, lane):
    from hermes_mobile_bridge.voice_inbox import VoiceExpired

    clock = Clock()
    processor = Processor()
    entered, release = threading.Event(), threading.Event()
    original = processor.transcribe if lane == 'stt' else processor.synthesize

    def blocked(value):
        entered.set()
        assert release.wait(5)
        return original(value)

    if lane == 'stt':
        processor.transcribe = blocked
    else:
        processor.synthesize = blocked
    inbox = VoiceInbox(tmp_path / 'inbox', processor, retention_seconds=2, time_source=clock)
    scope = VoiceScope('home', 'device', 'session')

    async def scenario():
        task = asyncio.create_task(inbox.upload(scope, 'active', pcm()) if lane == 'stt'
                                   else inbox.synthesize(scope, 'active', 3, 'canonical'))
        try:
            for _ in range(400):
                if entered.is_set():
                    break
                await asyncio.sleep(0.005)
            assert entered.is_set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            clock.value += 2
            assert inbox.cleanup() == 0
            table = 'drafts' if lane == 'stt' else 'tts'
            assert inbox.db.execute(f'SELECT status FROM {table}').fetchone()[0] == 'in_progress'
            assert inbox._active
            if lane == 'stt':
                assert len(list(inbox.root.glob('*.bin'))) == 1
        finally:
            release.set()
            await asyncio.gather(*list(inbox._active.values()))
        assert inbox.cleanup() == 1
        with pytest.raises(VoiceExpired):
            await (inbox.get(scope, 'active') if lane == 'stt'
                   else inbox.get_speech(scope, 'active'))
        assert processor.stt_calls + processor.tts_calls == 1
        assert not list(inbox.root.glob('*.bin'))

    try:
        asyncio.run(scenario())
    finally:
        inbox.close()


def test_same_audio_hash_keeps_other_live_claim_and_unknown_files(tmp_path):
    clock = Clock()
    inbox = VoiceInbox(tmp_path / 'inbox', Processor(), retention_seconds=10, time_source=clock)
    scope = VoiceScope('home', 'device', 'session')
    try:
        first = asyncio.run(inbox.upload(scope, 'older', pcm()))
        clock.value += 5
        second = asyncio.run(inbox.upload(scope, 'younger', pcm()))
        speech = asyncio.run(inbox.synthesize(scope, 'speech', 1, 'canonical'))
        assert first['audio_sha256'] == second['audio_sha256'] == speech['audio_sha256']
        assert len(list(inbox.root.glob('*.bin'))) == 3  # Storage is per claim, NOT hash-dedup.
        unknown = inbox.root / ('a' * 64 + '.bin')
        unknown.write_bytes(b'unknown fixture')
        fixture = inbox.root / 'fixture.tmp'
        fixture.write_bytes(b'fixture')
        clock.value += 5
        assert inbox.cleanup() == 1
        assert asyncio.run(inbox.get_recording(scope, 'younger'))[0] == pcm()
        assert asyncio.run(inbox.get_audio(scope, 'speech'))[0] == pcm()
        assert unknown.read_bytes() == b'unknown fixture'
        assert fixture.read_bytes() == b'fixture'
        assert (inbox.root / 'voice-inbox.sqlite3').is_file()
        assert (inbox.root / 'inbox.lock').is_file()
    finally:
        inbox.close()


@pytest.mark.parametrize('commit_number', [1, 2])
@pytest.mark.parametrize('after_commit', [False, True])
def test_cleanup_commit_ack_failure_never_restores_inference(tmp_path, commit_number, after_commit):
    from hermes_mobile_bridge.voice_inbox import VoiceExpired

    clock = Clock()
    processor = Processor()
    root = tmp_path / 'inbox'
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(root, processor, retention_seconds=2, time_source=clock)
    inbox.reserve_upload(scope, 'old', pcm())
    real = inbox.db

    class CommitFault:
        calls = 0

        def execute(self, *args):
            return real.execute(*args)

        def commit(self):
            self.calls += 1
            if self.calls == commit_number:
                if after_commit:
                    real.commit()
                raise OSError('fixture lost cleanup ACK')
            return real.commit()

        def rollback(self):
            return real.rollback()

    clock.value += 2
    inbox.db = CommitFault()
    try:
        with pytest.raises(OSError, match='cleanup ACK'):
            inbox.cleanup()
        if commit_number == 1:
            assert len(list(root.glob('*.bin'))) == 1  # No unlink before durable ACK.
        else:
            assert not list(root.glob('*.bin'))
    finally:
        inbox.db = real
        if commit_number == 1 and not after_commit:
            clock.value -= 1000
            # Even an uncommitted sweep must not grant execution again in this
            # process just because the wall clock subsequently moves backwards.
            with pytest.raises(VoiceExpired):
                asyncio.run(inbox.process_upload(scope, 'old'))
        inbox.close()
    reopened = VoiceInbox(root, processor, time_source=clock)
    try:
        with pytest.raises(VoiceExpired):
            reopened.reserve_upload(scope, 'old', pcm())
        with pytest.raises(VoiceExpired):
            asyncio.run(reopened.process_upload(scope, 'old'))
        assert reopened.cleanup() == 0
        assert not list(root.glob('*.bin'))
        assert processor.stt_calls == 0
    finally:
        reopened.close()


def test_legacy_migration_expires_unknown_age_without_regranting_execution(tmp_path):
    from hermes_mobile_bridge.voice_inbox import VoiceExpired, _digest

    root = tmp_path / 'legacy'
    root.mkdir()
    scope = VoiceScope('home', 'device', 'session')
    db = sqlite3.connect(root / 'voice-inbox.sqlite3')
    db.execute('CREATE TABLE drafts (owner TEXT, id TEXT, session TEXT, audio_hash TEXT, '
               'status TEXT, revision INTEGER, text BLOB, PRIMARY KEY(owner,id))')
    db.execute('CREATE TABLE tts (owner TEXT, id TEXT, session TEXT, message_id TEXT, '
               'text_hash TEXT, status TEXT, audio_hash TEXT, PRIMARY KEY(owner,id))')
    owner = _digest(scope.profile_id, scope.device_id)
    db.execute('INSERT INTO drafts VALUES (?,?,?,?,?,?,?)',
               (owner, 'legacy', _digest(scope.session_id), 'a' * 64, 'queued', 0, None))
    db.execute('INSERT INTO tts VALUES (?,?,?,?,?,?,?)',
               (owner, 'legacy-speech', _digest(scope.session_id), '"007"', 'b' * 64,
                'failed_unknown', None))
    db.commit()
    db.close()
    processor = Processor()
    inbox = VoiceInbox(root, processor, time_source=Clock())
    try:
        assert inbox.cleanup() == 2
        with pytest.raises(VoiceExpired):
            inbox.reserve_upload(scope, 'legacy', pcm())
        with pytest.raises(VoiceExpired):
            inbox.reserve_speech(scope, 'legacy-speech', '007', 'canonical')
        assert processor.stt_calls == processor.tts_calls == 0
    finally:
        inbox.close()


@pytest.mark.parametrize('lane', ['stt', 'tts'])
def test_failed_unknown_never_becomes_fresh_queued_before_or_after_expiry(tmp_path, lane):
    from hermes_mobile_bridge.voice_inbox import VoiceExpired

    class Unknown(Processor):
        def transcribe(self, audio):
            self.stt_calls += 1
            raise TimeoutError('fixture lost ACK')

        def synthesize(self, text):
            self.tts_calls += 1
            raise TimeoutError('fixture lost ACK')

    clock = Clock()
    processor = Unknown()
    root = tmp_path / 'inbox'
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(root, processor, retention_seconds=10, time_source=clock)
    result = asyncio.run(inbox.upload(scope, 'unknown', pcm()) if lane == 'stt'
                         else inbox.synthesize(scope, 'unknown', '1', 'canonical'))
    assert result['status'] == 'failed_unknown'
    inbox.close()
    clock.value += 5
    inbox = VoiceInbox(root, processor, retention_seconds=9999, time_source=clock)
    try:
        result = asyncio.run(inbox.upload(scope, 'unknown', pcm()) if lane == 'stt'
                             else inbox.synthesize(scope, 'unknown', '1', 'canonical'))
        assert result['status'] == 'failed_unknown'
        clock.value += 5
        with pytest.raises(VoiceExpired):
            asyncio.run(inbox.upload(scope, 'unknown', pcm()) if lane == 'stt'
                        else inbox.synthesize(scope, 'unknown', '1', 'canonical'))
        assert processor.stt_calls + processor.tts_calls == 1
    finally:
        inbox.close()


@pytest.mark.parametrize('after_commit', [False, True])
def test_reservation_commit_failure_leaves_no_unclaimed_encrypted_audio(tmp_path, after_commit):
    clock = Clock()
    inbox = VoiceInbox(tmp_path / 'inbox', Processor(), time_source=clock)
    scope = VoiceScope('home', 'device', 'session')
    real = inbox.db

    class ReservationFault:
        calls = 0

        def execute(self, *args):
            return real.execute(*args)

        def commit(self):
            self.calls += 1
            if self.calls == 2:  # Sweep clock ACK, then reservation claim ACK.
                if after_commit:
                    real.commit()
                raise OSError('fixture reservation ACK')
            return real.commit()

        def rollback(self):
            return real.rollback()

    inbox.db = ReservationFault()
    try:
        with pytest.raises(OSError, match='reservation ACK'):
            inbox.reserve_upload(scope, 'claim', pcm())
        assert not list(inbox.root.glob('*.bin'))
    finally:
        inbox.db = real
        inbox.close()


def test_expired_access_is_refused_even_beyond_bounded_cleanup_batch(tmp_path):
    from hermes_mobile_bridge.voice_inbox import VoiceExpired, _digest

    clock = Clock()
    inbox = VoiceInbox(tmp_path / 'inbox', Processor(), time_source=clock)
    scope = VoiceScope('home', 'device', 'session')
    try:
        owner = _digest(scope.profile_id, scope.device_id)
        for ident in range(130):
            inbox.db.execute('INSERT INTO drafts '
                             '(owner,id,session,audio_hash,status,revision,text,created_at,expires_at) '
                             'VALUES (?,?,?,?,?,?,?,?,?)',
                             (owner, f'id{ident:03}', _digest(scope.session_id), 'a' * 64,
                              'draft', 1, inbox.codec(b'fixture private text'), 0, 0))
        inbox.db.commit()
        with pytest.raises(VoiceExpired):
            asyncio.run(inbox.get(scope, 'id129'))
        assert inbox.db.execute("SELECT text FROM drafts WHERE id='id129'").fetchone()[0] is None
    finally:
        inbox.close()


def test_cleanup_preserves_hardlink_guard_after_durable_tombstone(tmp_path):
    clock = Clock()
    processor = Processor()
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(tmp_path / 'inbox', processor, retention_seconds=1, time_source=clock)
    try:
        asyncio.run(inbox.upload(scope, 'guarded', pcm()))
        target = next(inbox.root.glob('*.bin'))
        outside = tmp_path / 'outside-fixture.bin'
        os.link(target, outside)
        ciphertext = outside.read_bytes()
        clock.value += 1
        with pytest.raises(ValueError, match='Unsafe voice storage path'):
            inbox.cleanup()
        row = inbox.db.execute('SELECT status,text FROM drafts').fetchone()
        assert tuple(row) == ('expired', None)
        assert target.exists()
        assert outside.read_bytes() == ciphertext
        outside.unlink()
        assert inbox.cleanup() == 0
        assert not target.exists()
        assert processor.stt_calls == 1
    finally:
        inbox.close()


def test_r14_14_evict_oldest_completed_allows_12_plus_consecutive_turns(tmp_path):
    """R14-14: evict_oldest_completed=True allows >12 full STT+TTS turns without VoiceBusy while tombstoning evicted IDs."""
    from hermes_mobile_bridge.voice_inbox import VoiceExpired

    clock = Clock()
    processor = Processor()
    scope = VoiceScope('home', 'device', 'session')
    inbox = VoiceInbox(
        tmp_path / 'inbox-evict',
        processor,
        max_payloads=4,
        retention_seconds=86400,
        time_source=clock,
        evict_oldest_completed=True,
    )
    try:
        for i in range(12):
            clock.value += 1
            stt_res = asyncio.run(inbox.upload(scope, f'turn-stt-{i}', pcm()))
            assert stt_res['status'] == 'draft'
            clock.value += 1
            tts_res = asyncio.run(inbox.synthesize(scope, f'turn-tts-{i}', i, f'odpowiedź {i}'))
            assert tts_res['status'] == 'ready'
        assert processor.stt_calls == 12
        assert processor.tts_calls == 12
        # Oldest evicted IDs keep their replay-fence tombstone (VoiceExpired, never re-processed)
        with pytest.raises(VoiceExpired):
            inbox.reserve_upload(scope, 'turn-stt-0', pcm())
        # Disk payload files remain strictly bounded <= max_payloads
        assert len(list(inbox.root.glob('*.bin'))) <= 4
    finally:
        inbox.close()
