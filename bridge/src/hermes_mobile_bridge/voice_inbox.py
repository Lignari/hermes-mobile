"""Encrypted, tool-free voice drafts. This module never submits to Hermes.

The root is trusted startup configuration inside a private user directory, NOT an
HTTP parameter. Windows ACLs are inherited; callers must supply a private root.
HTTP owns bearer/canonical-session authorization before and after every await.
Profile identity is the literal canonical home, never a runtime process epoch.
"""
import asyncio
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import stat
import threading
import time
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

from .secrets import protect
from .voice_studio import MAX_TTS_AUDIO_BYTES, MAX_TTS_AUDIO_SECONDS

_LIVE_STATUSES = "('queued','in_progress','draft','reviewed','ready','failed_unknown')"


class VoiceConflict(ValueError):
    """Stable ID/revision conflict, deliberately contains no private payload."""


class VoiceBusy(RuntimeError):
    """One inference is running; no unbounded waiting queue is accepted."""


class VoiceExpired(RuntimeError):
    """Known stable ID lost its payload; never infer it again (HTTP 410)."""


def _guard_path(path):
    """Defense in depth beneath private ACLs, not a same-account sandbox."""
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & 0x400
                or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise ValueError('Unsafe voice storage path')
        if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
            raise ValueError('Unsafe voice storage object')


@dataclass(frozen=True)
class VoiceScope:
    profile_id: str
    device_id: str
    session_id: str

    def __post_init__(self):
        for value in (self.profile_id, self.device_id, self.session_id):
            if (not isinstance(value, str) or not value or value != value.strip()
                    or len(value) > 4096 or any(ord(c) < 32 for c in value)):
                raise ValueError('Invalid literal voice scope')


def _digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True,
                                     separators=(',', ':')).encode()).hexdigest()


def _validate_pcm16(data, *, max_bytes=12 * 1024 * 1024, max_seconds=120):
    if not isinstance(data, bytes) or not 44 <= len(data) <= max_bytes:
        raise ValueError(f'Audio must be PCM16 WAV up to {max_bytes // (1024 * 1024)} MiB')
    try:
        if data[:4] != b'RIFF' or int.from_bytes(data[4:8], 'little') + 8 != len(data):
            raise ValueError('Invalid WAV length')
        with wave.open(io.BytesIO(data), 'rb') as wav:
            if (wav.getsampwidth() != 2 or wav.getnchannels() not in (1, 2)
                    or not 16000 <= wav.getframerate() <= 48000
                    or not 0 < wav.getnframes() <= max_seconds * wav.getframerate()
                    or wav.getcomptype() != 'NONE'):
                raise ValueError(f'Audio must be PCM16, 16–48 kHz, mono/stereo, up to {max_seconds} s')
            expected = wav.getnframes() * wav.getnchannels() * 2
            if len(wav.readframes(wav.getnframes())) != expected:
                raise ValueError('Truncated WAV')
    except (wave.Error, EOFError) as exc:
        raise ValueError('Invalid PCM16 WAV') from exc


def _validate_tts_pcm16(data):
    _validate_pcm16(data, max_bytes=MAX_TTS_AUDIO_BYTES, max_seconds=MAX_TTS_AUDIO_SECONDS)


class VoiceInbox:
    """Single service instance; upload awaits STT and returns only a draft.

    Inject a synchronous validate_audio/transcribe/synthesize processor. None
    means unavailable: no lazy provider selection, fake preview or cloud fallback.
    """

    def __init__(self, root: Path, processor=None, *, codec=protect,
                 retention_seconds=24 * 60 * 60, max_payloads=20,
                 time_source=time.time, evict_oldest_completed: bool = False):
        if (isinstance(retention_seconds, bool)
                or not isinstance(retention_seconds, (int, float))
                or not math.isfinite(retention_seconds) or retention_seconds <= 0):
            raise ValueError('Positive finite voice retention required')
        if type(max_payloads) is not int or max_payloads < 1:
            raise ValueError('Positive integer voice payload budget required')
        if not callable(time_source):
            raise ValueError('Voice time source required')
        self.retention_seconds = retention_seconds
        self.max_payloads = max_payloads
        self.evict_oldest_completed = bool(evict_oldest_completed)
        self._time_source = time_source
        self._clock_floor = 0.0
        self.root = Path(root)
        if not self.root.is_absolute() or '..' in self.root.parts:
            raise ValueError('Absolute trusted voice root required')
        _guard_path(self.root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lease = None
        self._closed = False
        self.processor = processor
        self.codec = codec
        self._active = {}
        self._purged_active = set()
        self._audio_reads: set[asyncio.Task] = set()
        self._thread_running = threading.Event()
        self._check_paths()
        self._lease = os.open(self.root / 'inbox.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if not os.fstat(self._lease).st_size:
                os.write(self._lease, b'\0')
            os.lseek(self._lease, 0, os.SEEK_SET)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self._lease, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(self._lease)
            self._lease = None
            raise VoiceBusy('Voice root already in use') from exc
        try:
            self._initialize()
        except BaseException:
            if hasattr(self, 'db'):
                self.db.close()
            os.close(self._lease)
            self._lease = None
            raise

    def _initialize(self):
        self.db = sqlite3.connect(self.root / 'voice-inbox.sqlite3')
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA journal_mode=DELETE')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.execute('''CREATE TABLE IF NOT EXISTS drafts (
            owner TEXT NOT NULL, id TEXT NOT NULL, session TEXT NOT NULL,
            audio_hash TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
            text BLOB, PRIMARY KEY (owner,id))''')
        self.db.execute("UPDATE drafts SET status='failed_unknown',text=NULL "
                        "WHERE status IN ('queued','in_progress')")
        self.db.execute('''CREATE TABLE IF NOT EXISTS tts (
            owner TEXT NOT NULL, id TEXT NOT NULL, session TEXT NOT NULL,
            message_id TEXT NOT NULL, text_hash TEXT NOT NULL,
            status TEXT NOT NULL, audio_hash TEXT, PRIMARY KEY (owner,id))''')
        self.db.execute("UPDATE tts SET status='failed_unknown',audio_hash=NULL "
                        "WHERE status IN ('queued','in_progress')")
        # Namespace-local additive migration. Legacy creation times are unknown:
        # expire conservatively instead of granting a new lifetime on restart.
        for table in ('drafts', 'tts'):
            columns = {row['name'] for row in self.db.execute(f'PRAGMA table_info({table})')}
            for column in ('created_at', 'expires_at'):
                if column not in columns:
                    self.db.execute(f'ALTER TABLE {table} ADD COLUMN {column} REAL NOT NULL DEFAULT 0')
            if 'audio_pending' not in columns:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN audio_pending INTEGER NOT NULL DEFAULT 1')
            if table == 'tts' and 'audio_size' not in columns:
                self.db.execute('ALTER TABLE tts ADD COLUMN audio_size INTEGER')
            if 'provider' not in columns:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN provider TEXT')
            if 'device_id' not in columns:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN device_id TEXT')
            self.db.execute(f'CREATE INDEX IF NOT EXISTS {table}_expiry '
                            f'ON {table}(status,expires_at)')
            self.db.execute(f'CREATE INDEX IF NOT EXISTS {table}_gc '
                            f'ON {table}(status,audio_pending)')
        self.db.execute('''CREATE TABLE IF NOT EXISTS retention_clock (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), high_water REAL NOT NULL)''')
        self.db.commit()

    def _now(self):
        now = self._time_source()
        if (isinstance(now, bool) or not isinstance(now, (int, float))
                or not math.isfinite(now) or now < 0):
            raise ValueError('Invalid voice clock')
        row = self.db.execute('SELECT high_water FROM retention_clock WHERE singleton=1').fetchone()
        # A failed commit must not erase already observed expiry in this process.
        # Durable high-water/tombstones cover reopen; this floor covers retry
        # after a failed sweep followed by a backwards wall-clock adjustment.
        self._clock_floor = max(now, self._clock_floor, row[0] if row is not None else 0)
        return self._clock_floor

    def cleanup(self) -> int:
        """Sync metadata/payload-only GC; return newly tombstoned record count.

        Never delete claims, touch models, or cancel worker threads. Commit the
        tombstone BEFORE unlink; failed unlink is retried on the next sweep and
        continues holding a disk slot. At most 128 expirations/unlinks per lane
        per sweep; historical completed tombstones are not enumerated again.
        Only deterministic files belonging to durable claims are candidates;
        unknown files (including temporary files) are never swept.
        """
        if self._closed:
            raise RuntimeError('Voice inbox closed')
        self._check_paths()
        now = self._now()
        expired = []
        for table in ('drafts', 'tts'):
            for row in self.db.execute(f'SELECT owner,id FROM {table} '
                                       f'WHERE status IN {_LIVE_STATUSES} '
                                       'AND expires_at<=? LIMIT 128', (now,)):
                key = (table, row['owner'], row['id'])
                if key not in self._active:
                    expired.append(key)
        try:
            self.db.execute('INSERT INTO retention_clock VALUES (1,?) '
                            'ON CONFLICT(singleton) DO UPDATE SET high_water=excluded.high_water',
                            (now,))
            for table, owner, ident in expired:
                text = ',text=NULL' if table == 'drafts' else ''
                self.db.execute(f"UPDATE {table} SET status='expired'{text} WHERE owner=? AND id=?",
                                (owner, ident))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        for table, lane in (('drafts', 'stt'), ('tts', 'tts')):
            rows = self.db.execute(f"SELECT owner,id FROM {table} WHERE status='expired' "
                                   'AND audio_pending=1 LIMIT 128').fetchall()
            for row in rows:
                target = self.root / (_digest(lane, row['owner'], row['id']) + '.bin')
                _guard_path(target)
                if target.exists() and not stat.S_ISREG(target.lstat().st_mode):
                    raise ValueError('Owned voice audio must be a regular file')
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    continue  # Durable tombstone remains; no replay or disk-slot release.
                try:
                    self.db.execute(f'UPDATE {table} SET audio_pending=0 WHERE owner=? AND id=?',
                                    (row['owner'], row['id']))
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    raise  # ACK loss may only retry a missing-file unlink, never inference.
        return len(expired)

    def _live_row(self, table, owner, ident):
        self.cleanup()
        row = self.db.execute(f'SELECT * FROM {table} WHERE owner=? AND id=?',
                              (owner, ident)).fetchone()
        # Large legacy namespaces may exceed one bounded sweep. Expire the
        # addressed claim before disclosing payload, even beyond that batch.
        if (row is not None and row['status'] != 'expired'
                and row['expires_at'] <= self._now() and (table, owner, ident) not in self._active):
            try:
                text = ',text=NULL' if table == 'drafts' else ''
                self.db.execute(f"UPDATE {table} SET status='expired'{text} WHERE owner=? AND id=?",
                                (owner, ident))
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            raise VoiceExpired('Voice payload expired; use a new ID')
        if row is not None and row['status'] == 'expired':
            raise VoiceExpired('Voice payload expired; use a new ID')
        return row

    async def drain_audio_reads(self):
        while self._audio_reads:
            await asyncio.gather(*(asyncio.shield(task) for task in self._audio_reads), return_exceptions=True)

    def close(self):
        if self._active or self._thread_running.is_set() or self._audio_reads:
            raise VoiceBusy('Voice inference still running')
        if not self._closed:
            self.db.close()
            os.close(self._lease)
            self._lease = None
            self._closed = True

    def _check_paths(self):
        _guard_path(self.root)
        for name in ('inbox.lock', 'voice-inbox.sqlite3', 'voice-inbox.sqlite3-journal',
                     'voice-inbox.sqlite3-wal', 'voice-inbox.sqlite3-shm'):
            _guard_path(self.root / name)

    def _write_audio(self, lane, owner, ident, audio):
        self._check_paths()
        target = self.root / (_digest(lane, owner, ident) + '.bin')
        _guard_path(target)
        temporary = self.root / (uuid.uuid4().hex + '.bin')
        try:
            with temporary.open('xb') as output:
                output.write(self.codec(audio))
                output.flush()
                os.fsync(output.fileno())
            _guard_path(target)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _accepts_kwarg(function, name: str) -> bool:
        import inspect
        try:
            return name in inspect.signature(function).parameters
        except (TypeError, ValueError):
            return False

    def _thread_call(self, function, data, device_id=None, expected_provider=None):
        try:
            kwargs = {}
            if device_id is not None and self._accepts_kwarg(function, 'device_id'):
                kwargs['device_id'] = device_id
            if expected_provider is not None and self._accepts_kwarg(function, 'expected_provider'):
                kwargs['expected_provider'] = expected_provider
            return function(data, **kwargs)
        finally:
            self._thread_running.clear()

    def _validated_transcribe(self, audio, *, device_id=None, expected_provider=None):
        self.processor.validate_audio(audio)
        kwargs = {}
        if device_id is not None and self._accepts_kwarg(self.processor.transcribe, 'device_id'):
            kwargs['device_id'] = device_id
        if expected_provider is not None and self._accepts_kwarg(self.processor.transcribe, 'expected_provider'):
            kwargs['expected_provider'] = expected_provider
        return self.processor.transcribe(audio, **kwargs)

    def purge_device(self, device_id: str) -> int:
        """Expire and unlink all STT/TTS records belonging to a logged-out device, including active tasks on completion."""
        if not device_id or self._closed:
            return 0
        self._check_paths()
        purged = 0
        for table, lane in (('drafts', 'stt'), ('tts', 'tts')):
            rows = self.db.execute(
                f"SELECT owner, id FROM {table} WHERE device_id=? AND status!='expired'",
                (device_id,),
            ).fetchall()
            active_targets = [r for r in rows if (table, r['owner'], r['id']) in self._active]
            targets = [r for r in rows if (table, r['owner'], r['id']) not in self._active]
            if active_targets:
                try:
                    for r in active_targets:
                        self._purged_active.add((table, r['owner'], r['id']))
                        self.db.execute(
                            f'UPDATE {table} SET expires_at=0 WHERE owner=? AND id=?',
                            (r['owner'], r['id']),
                        )
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    raise
                purged += len(active_targets)
            if not targets:
                continue
            text_clear = ',text=NULL' if table == 'drafts' else ''
            try:
                for r in targets:
                    self.db.execute(
                        f"UPDATE {table} SET status='expired'{text_clear} WHERE owner=? AND id=?",
                        (r['owner'], r['id']),
                    )
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            for r in targets:
                target = self.root / (_digest(lane, r['owner'], r['id']) + '.bin')
                try:
                    _guard_path(target)
                    target.unlink(missing_ok=True)
                    self.db.execute(
                        f'UPDATE {table} SET audio_pending=0 WHERE owner=? AND id=?',
                        (r['owner'], r['id']),
                    )
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                purged += 1
        return purged

    def _keys(self, scope, voice_id):
        if self._closed:
            raise RuntimeError('Voice inbox closed')
        self._check_paths()
        if not isinstance(scope, VoiceScope):
            raise ValueError('VoiceScope required')
        if not isinstance(voice_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', voice_id):
            raise ValueError('Invalid voice ID')
        return _digest(scope.profile_id, scope.device_id), voice_id

    def _row(self, scope, voice_id):
        owner, ident = self._keys(scope, voice_id)
        row = self.db.execute('SELECT * FROM drafts WHERE owner=? AND id=?',
                              (owner, ident)).fetchone()
        if row is None or row['session'] != _digest(scope.session_id):
            raise KeyError('Voice draft not found')
        return self._live_row('drafts', owner, ident)

    def _dto(self, scope, row):
        res = {'id': row['id'], 'session_id': scope.session_id,
               'status': 'transcribing' if row['status'] == 'in_progress' else row['status'],
               'revision': row['revision'],
               'audio_sha256': row['audio_hash'],
               'text': self.codec(row['text'], decrypt=True).decode()
               if row['text'] is not None else None,
               'needs_review': row['status'] != 'reviewed',
               'ready_as_text': row['status'] == 'reviewed',
               'submission_id': 'voice-' + _digest(row['owner'], row['id']),
               'never_sent_to_Hermes': True}
        if 'provider' in set(row.keys()) and row['provider']:
            res['provider'] = row['provider']
        return res

    def _occupied(self):
        return (bool(self._active) or self._thread_running.is_set()
                or self.db.execute("SELECT 1 FROM drafts WHERE status IN "
                                   "('queued','in_progress') LIMIT 1").fetchone() is not None
                or self.db.execute("SELECT 1 FROM tts WHERE status IN "
                                   "('queued','in_progress') LIMIT 1").fetchone() is not None)

    def _live_payload_count(self) -> int:
        return sum(self.db.execute(f'SELECT COUNT(*) FROM {table} '
                                   f'WHERE status IN {_LIVE_STATUSES}').fetchone()[0]
                   + self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE status='expired' "
                                     'AND audio_pending=1').fetchone()[0]
                   for table in ('drafts', 'tts'))

    def _evict_oldest_completed_slots(self, needed: int = 1) -> None:
        if needed <= 0:
            return
        completed_statuses = "('draft','reviewed','ready','failed_unknown')"
        candidates: list[tuple[float, str, str, str, str]] = []
        for table, lane in (('drafts', 'stt'), ('tts', 'tts')):
            rows = self.db.execute(
                f'SELECT owner, id, created_at FROM {table} WHERE status IN {completed_statuses} '
                'ORDER BY created_at ASC LIMIT ?',
                (max(needed * 2, 16),),
            ).fetchall()
            for r in rows:
                if (table, r['owner'], r['id']) not in self._active:
                    candidates.append((float(r['created_at'] or 0.0), table, lane, r['owner'], r['id']))
        candidates.sort(key=lambda item: item[0])
        freed = 0
        for _ts, table, lane, owner, ident in candidates:
            if freed >= needed:
                break
            text_sql = ',text=NULL' if table == 'drafts' else ''
            try:
                self.db.execute(
                    f"UPDATE {table} SET status='expired'{text_sql} WHERE owner=? AND id=?",
                    (owner, ident),
                )
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            target = self.root / (_digest(lane, owner, ident) + '.bin')
            _guard_path(target)
            if target.exists() and not stat.S_ISREG(target.lstat().st_mode):
                raise ValueError('Owned voice audio must be a regular file')
            try:
                target.unlink(missing_ok=True)
            except OSError:
                continue
            self.db.execute(
                f"UPDATE {table} SET audio_pending=0 WHERE owner=? AND id=? AND status='expired'",
                (owner, ident),
            )
            self.db.commit()
            freed += 1

    def _check_budget(self):
        count = self._live_payload_count()
        if count >= self.max_payloads and self.evict_oldest_completed:
            self._evict_oldest_completed_slots(needed=(count - self.max_payloads) + 1)
            count = self._live_payload_count()
        if count >= self.max_payloads:
            raise VoiceBusy('Encrypted voice payload budget full')

    def reserve_upload(self, scope: VoiceScope, voice_id: str, audio: bytes, *, provider: str | None = None) -> dict:
        """Sync local validation + durable encrypted reservation; NO inference.

        Parent returns HTTP 202, tracks process_upload with fresh access checks.
        Only one unresolved reservation/inference is accepted (bounded backlog).
        Reopened queued/in_progress records fail unknown, NEVER auto-resume.
        """
        owner, ident = self._keys(scope, voice_id)
        if not isinstance(audio, bytes) or len(audio) > 12 * 1024 * 1024:
            raise ValueError('Audio bytes up to 12 MiB required')
        audio_hash = hashlib.sha256(audio).hexdigest()
        row = self.db.execute('SELECT * FROM drafts WHERE owner=? AND id=?',
                              (owner, ident)).fetchone()
        if row is not None:
            if row['session'] != _digest(scope.session_id):
                raise VoiceConflict('Voice ID conflict')
            row = self._live_row('drafts', owner, ident)
            if row['audio_hash'] != audio_hash:
                raise VoiceConflict('Voice ID conflict')
            return self._dto(scope, row)
        self.cleanup()
        if self.processor is None:
            raise RuntimeError('Local VoiceStudio unavailable')
        _validate_pcm16(audio)
        if self._occupied():
            raise VoiceBusy('Local voice queue full')
        self._check_budget()
        now = self._now()
        self.db.execute('INSERT INTO drafts '
                        '(owner,id,session,audio_hash,status,revision,text,created_at,expires_at,provider,device_id) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        (owner, ident, _digest(scope.session_id), audio_hash,
                         'queued', 0, None, now, now + self.retention_seconds, provider, scope.device_id))
        try:
            # Durable ownership precedes any payload file: failed reservation
            # ACK cannot leave encrypted audio orphaned outside bounded GC.
            self.db.commit()
            self._write_audio('stt', owner, ident, audio)
        except BaseException:
            self.db.rollback()
            self.fail_pending(scope, voice_id)
            raise
        return self._dto(scope, self._row(scope, voice_id))

    async def process_upload(self, scope: VoiceScope, voice_id: str) -> dict:
        """Run a reservation explicitly; never auto-submit or auto-authorize.

        HTTP owns fresh access before scheduling AND before publication. Caller
        disconnects do not cancel durable work. Processor owns the 150 s/200 s
        watchdog timeout; this layer never retries an unknown inference outcome.
        """
        row = self._row(scope, voice_id)
        owner, ident = row['owner'], row['id']
        key = ('drafts', owner, ident)
        task = self._active.get(key)
        if task is not None:
            await asyncio.shield(task)
            return self._dto(scope, self._row(scope, voice_id))
        if row['status'] != 'queued':
            return self._dto(scope, row)
        if self.processor is None:
            raise RuntimeError('Local VoiceStudio unavailable')
        if self._active or self._thread_running.is_set():
            raise VoiceBusy('Local voice queue full')
        self.db.execute("UPDATE drafts SET status='in_progress' WHERE owner=? AND id=?",
                        (owner, ident))
        self.db.commit()
        try:
            target = self.root / (_digest('stt', owner, ident) + '.bin')
            _guard_path(target)
            audio = self.codec(target.read_bytes(), decrypt=True)
            _validate_pcm16(audio)
            if hashlib.sha256(audio).hexdigest() != row['audio_hash']:
                raise ValueError('Audio integrity mismatch')
        except Exception:
            self.db.execute("UPDATE drafts SET status='failed_unknown',text=NULL "
                            'WHERE owner=? AND id=?', (owner, ident))
            self.db.commit()
            return self._dto(scope, self._row(scope, voice_id))
        pinned_provider = row['provider'] if 'provider' in set(row.keys()) else None
        task = asyncio.create_task(
            self._transcribe(key, audio, device_id=scope.device_id, expected_provider=pinned_provider)
        )
        self._active[key] = task
        await asyncio.shield(task)
        return self._dto(scope, self._row(scope, voice_id))

    async def upload(self, scope: VoiceScope, voice_id: str, audio: bytes) -> dict:
        """Local convenience; HTTP should use reserve/process plus polling/202."""
        self.reserve_upload(scope, voice_id, audio)
        return await self.process_upload(scope, voice_id)

    async def _transcribe(self, key, audio, *, device_id=None, expected_provider=None):
        _, owner, ident = key
        try:
            self._thread_running.set()
            text = await asyncio.to_thread(
                self._thread_call,
                self._validated_transcribe,
                audio,
                device_id,
                expected_provider,
            )
            if not isinstance(text, str) or len(text) > 65536:
                raise ValueError('Invalid transcript')
            self._check_paths()
            cur_row = self.db.execute(
                'SELECT expires_at FROM drafts WHERE owner=? AND id=?', (owner, ident),
            ).fetchone()
            if key in self._purged_active or (cur_row is not None and cur_row['expires_at'] == 0):
                self.db.execute("UPDATE drafts SET status='expired',text=NULL WHERE owner=? AND id=?",
                                (owner, ident))
                self.db.commit()
                target = self.root / (_digest('stt', owner, ident) + '.bin')
                try:
                    _guard_path(target)
                    target.unlink(missing_ok=True)
                    self.db.execute('UPDATE drafts SET audio_pending=0 WHERE owner=? AND id=?', (owner, ident))
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                return
            self.db.execute('UPDATE drafts SET status=?,revision=1,text=? WHERE owner=? AND id=?',
                            ('draft', self.codec(text.encode()), owner, ident))
            self.db.commit()
        except (Exception, asyncio.CancelledError):
            self.db.rollback()
            if key in self._purged_active:
                self.db.execute("UPDATE drafts SET status='expired',text=NULL WHERE owner=? AND id=?",
                                (owner, ident))
                self.db.commit()
                target = self.root / (_digest('stt', owner, ident) + '.bin')
                try:
                    _guard_path(target)
                    target.unlink(missing_ok=True)
                    self.db.execute('UPDATE drafts SET audio_pending=0 WHERE owner=? AND id=?', (owner, ident))
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
            else:
                self.db.execute("UPDATE drafts SET status='failed_unknown',text=NULL "
                                'WHERE owner=? AND id=?', (owner, ident))
                self.db.commit()
        finally:
            self._purged_active.discard(key)
            self._active.pop(key, None)

    async def get(self, scope: VoiceScope, voice_id: str) -> dict:
        return self._dto(scope, self._row(scope, voice_id))

    async def get_recording(self, scope: VoiceScope, voice_id: str) -> tuple[bytes, str]:
        """Read this exact draft's encrypted recording; never initiate inference."""
        row = self._row(scope, voice_id)
        target = self.root / (_digest('stt', row['owner'], row['id']) + '.bin')
        _guard_path(target)
        audio = self.codec(target.read_bytes(), decrypt=True)
        _validate_pcm16(audio)
        if hashlib.sha256(audio).hexdigest() != row['audio_hash']:
            raise VoiceConflict('Voice recording integrity mismatch')
        return audio, row['audio_hash']

    def fail_pending(self, scope: VoiceScope, ident: str, *, speech=False):
        """Abandon an undispatched reservation after HTTP authority loss, no retry."""
        owner, ident = self._keys(scope, ident)
        table = 'tts' if speech else 'drafts'
        self.db.execute(f"UPDATE {table} SET status='failed_unknown' "
                        "WHERE owner=? AND id=? AND session=? AND status='queued'",
                        (owner, ident, _digest(scope.session_id)))
        self.db.commit()

    async def review(self, scope: VoiceScope, voice_id: str,
                     expected_revision: int, text: str) -> dict:
        """Only edit/approve a draft. Never send, authorize or identify anybody."""
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError('Positive integer revision required')
        if not isinstance(text, str) or not text.strip() or len(text) > 65536:
            raise ValueError('Review requires nonempty text up to 65536 characters')
        row = self._row(scope, voice_id)
        if row['status'] not in ('draft', 'reviewed'):
            raise VoiceConflict('Draft cannot be reviewed')
        if row['revision'] != expected_revision:
            if (row['status'] == 'reviewed' and row['revision'] == expected_revision + 1
                    and self.codec(row['text'], decrypt=True).decode() == text):
                return self._dto(scope, row)
            raise VoiceConflict('Review revision conflict')
        self.db.execute('UPDATE drafts SET status=?,revision=revision+1,text=? '
                        'WHERE owner=? AND id=?',
                        ('reviewed', self.codec(text.encode()), row['owner'], row['id']))
        self.db.commit()
        return self._dto(scope, self._row(scope, voice_id))

    def _tts_row(self, scope, request_id):
        owner, ident = self._keys(scope, request_id)
        row = self.db.execute('SELECT * FROM tts WHERE owner=? AND id=?',
                              (owner, ident)).fetchone()
        if row is None or row['session'] != _digest(scope.session_id):
            raise KeyError('Voice artifact not found')
        return self._live_row('tts', owner, ident)

    def _tts_dto(self, scope, row):
        res = {'id': row['id'], 'session_id': scope.session_id,
               'message_id': json.loads(row['message_id']), 'status': row['status'],
               'audio_sha256': row['audio_hash'], 'audio_size': row['audio_size'],
               'never_sent_to_Hermes': True}
        if 'provider' in set(row.keys()) and row['provider']:
            res['provider'] = row['provider']
        return res

    def reserve_speech(self, scope: VoiceScope, request_id: str,
                       message_id: int | str, canonical_text: str, *, provider: str | None = None) -> dict:
        """Durably reserve scoped TTS without inference or storing plaintext text."""
        owner, ident = self._keys(scope, request_id)
        if type(message_id) not in (int, str) or (isinstance(message_id, str)
                and (not message_id or len(message_id) > 4096)):
            raise ValueError('Literal integer/string message ID required')
        if (not isinstance(canonical_text, str) or not canonical_text.strip()
                or len(canonical_text) > 32000):
            raise ValueError('TTS requires nonempty text up to 32000 characters')
        message_json, text_hash = json.dumps(message_id, ensure_ascii=True), _digest(canonical_text)
        row = self.db.execute('SELECT * FROM tts WHERE owner=? AND id=?',
                              (owner, ident)).fetchone()
        if row is not None:
            if row['session'] != _digest(scope.session_id):
                raise VoiceConflict('TTS ID conflict')
            row = self._live_row('tts', owner, ident)
            if row['message_id'] != message_json or row['text_hash'] != text_hash:
                raise VoiceConflict('TTS ID conflict')
            return self._tts_dto(scope, row)
        self.cleanup()
        if self.processor is None:
            raise RuntimeError('Local VoiceStudio unavailable')
        if self._occupied():
            raise VoiceBusy('Local voice queue full')
        self._check_budget()
        now = self._now()
        self.db.execute('INSERT INTO tts '
                        '(owner,id,session,message_id,text_hash,status,audio_hash,created_at,expires_at,provider,device_id) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        (owner, ident, _digest(scope.session_id), message_json,
                         text_hash, 'queued', None, now, now + self.retention_seconds, provider, scope.device_id))
        self.db.commit()
        return self._tts_dto(scope, self._tts_row(scope, request_id))

    async def get_speech(self, scope: VoiceScope, request_id: str) -> dict:
        """Status only; polling never starts or retries synthesis."""
        return self._tts_dto(scope, self._tts_row(scope, request_id))

    async def process_speech(self, scope: VoiceScope, request_id: str,
                             canonical_text: str) -> dict:
        """Explicitly dispatch a queued reservation, preserving unknown outcomes."""
        row = self._tts_row(scope, request_id)
        key = ('tts', row['owner'], row['id'])
        if row['text_hash'] != _digest(canonical_text):
            raise VoiceConflict('TTS text conflict')
        task = self._active.get(key)
        if task is not None:
            await asyncio.shield(task)
        elif row['status'] == 'queued':
            if self.processor is None:
                raise RuntimeError('Local VoiceStudio unavailable')
            if self._active or self._thread_running.is_set():
                raise VoiceBusy('Local voice queue full')
            self.db.execute("UPDATE tts SET status='in_progress' WHERE owner=? AND id=?",
                            (row['owner'], row['id']))
            self.db.commit()
            pinned_provider = row['provider'] if 'provider' in set(row.keys()) else None
            task = asyncio.create_task(
                self._synthesize(key, canonical_text, device_id=scope.device_id, expected_provider=pinned_provider)
            )
            self._active[key] = task
            await asyncio.shield(task)
        return self._tts_dto(scope, self._tts_row(scope, request_id))

    async def synthesize(self, scope: VoiceScope, request_id: str,
                         message_id: int | str, canonical_text: str) -> dict:
        """Await scoped TTS. Parent MUST resolve real assistant text and access.

        No arbitrary HTTP userText route belongs on top of this method. The
        literal int/string message ID and complete text hash bind stable retries.
        Text over 2000 characters is refused, never truncated or split silently.
        """
        self.reserve_speech(scope, request_id, message_id, canonical_text)
        return await self.process_speech(scope, request_id, canonical_text)

    async def _synthesize(self, key, text, *, device_id=None, expected_provider=None):
        _, owner, ident = key
        try:
            self._thread_running.set()
            audio = await asyncio.to_thread(
                self._thread_call,
                self.processor.synthesize,
                text,
                device_id,
                expected_provider,
            )
            _validate_tts_pcm16(audio)
            cur_row = self.db.execute(
                'SELECT expires_at FROM tts WHERE owner=? AND id=?', (owner, ident),
            ).fetchone()
            if key in self._purged_active or (cur_row is not None and cur_row['expires_at'] == 0):
                self.db.execute("UPDATE tts SET status='expired',audio_hash=NULL,audio_pending=0 WHERE owner=? AND id=?",
                                (owner, ident))
                self.db.commit()
                target = self.root / (_digest('tts', owner, ident) + '.bin')
                try:
                    _guard_path(target)
                    target.unlink(missing_ok=True)
                except BaseException:
                    pass
                return
            self._write_audio('tts', owner, ident, audio)
            self.db.execute('UPDATE tts SET status=?,audio_hash=?,audio_size=? WHERE owner=? AND id=?',
                            ('ready', hashlib.sha256(audio).hexdigest(), len(audio), owner, ident))
            self.db.commit()
        except (Exception, asyncio.CancelledError):
            self.db.rollback()
            if key in self._purged_active:
                self.db.execute("UPDATE tts SET status='expired',audio_hash=NULL,audio_pending=0 WHERE owner=? AND id=?",
                                (owner, ident))
                self.db.commit()
                target = self.root / (_digest('tts', owner, ident) + '.bin')
                try:
                    _guard_path(target)
                    target.unlink(missing_ok=True)
                except BaseException:
                    pass
            else:
                self.db.execute("UPDATE tts SET status='failed_unknown',audio_hash=NULL "
                                'WHERE owner=? AND id=?', (owner, ident))
                self.db.commit()
        finally:
            self._purged_active.discard(key)
            self._active.pop(key, None)

    async def get_audio(self, scope: VoiceScope, request_id: str) -> tuple[bytes, str]:
        """Return (PCM16 WAV bytes, sha256 hex) for this scope's READY TTS only.

        Does not trigger inference or fetch STT recordings; paths never escape.
        HTTP must reauthorize the original scope/bearer after this await.
        """
        row = self._tts_row(scope, request_id)
        if row['status'] != 'ready':
            raise VoiceConflict('Voice artifact unavailable')
        # Cap work before submitting to the executor. A cancelled request must
        # not release its slot while a worker still holds a large WAV.
        if len(self._audio_reads) >= 2:
            raise VoiceBusy('Voice download queue full')
        target = self.root / (_digest('tts', row['owner'], row['id']) + '.bin')
        task = asyncio.create_task(asyncio.to_thread(self._read_tts_audio, target, row['audio_hash']))
        self._audio_reads.add(task)
        task.add_done_callback(self._audio_read_finished)
        try:
            audio = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:
            # SQLite stays on the inbox thread. Purge and expiry win over worker I/O errors caused by concurrent unlink.
            self._tts_row(scope, request_id)
            raise
        current = self._tts_row(scope, request_id)
        if current['status'] != 'ready' or current['audio_hash'] != row['audio_hash']:
            raise VoiceConflict('Voice artifact unavailable')
        if current['audio_size'] is None:
            with self.db:
                self.db.execute('UPDATE tts SET audio_size=? WHERE owner=? AND id=?',
                                (len(audio), row['owner'], row['id']))
        elif current['audio_size'] != len(audio):
            raise VoiceConflict('Voice artifact integrity mismatch')
        return audio, row['audio_hash']

    def _audio_read_finished(self, task):
        self._audio_reads.discard(task)
        if not task.cancelled():
            task.exception()  # Observe errors even after an HTTP client disconnects.

    def _read_tts_audio(self, target, expected_hash):
        _guard_path(target)
        audio = self.codec(target.read_bytes(), decrypt=True)
        _validate_tts_pcm16(audio)
        if hashlib.sha256(audio).hexdigest() != expected_hash:
            raise VoiceConflict('Voice artifact integrity mismatch')
        return audio
