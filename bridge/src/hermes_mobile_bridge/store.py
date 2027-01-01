"""Only bridge metadata. No conversation history or Hermes database access."""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager, suppress

from .device_auth import DeviceKeys, SCHEMA as DEVICE_KEY_SCHEMA, check_layout as check_device_key_layout
from .secrets import protect


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


VALID_PUSH_SCOPES = frozenset({'all', 'pinned', 'recent_24h'})


# Preserve the exact PRE table: its writer uses an eight-value positional INSERT.
_LEGACY_DDL = """CREATE TABLE push_refs(profile TEXT NOT NULL, reference TEXT NOT NULL,
    session_id TEXT NOT NULL, prompt_id TEXT, generation INTEGER NOT NULL,
    admission_id TEXT, binding TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(profile,reference))"""
_PRIVATE_DDL = """CREATE TABLE device_push_refs(profile TEXT NOT NULL, reference TEXT NOT NULL,
    session_id TEXT NOT NULL, prompt_id TEXT, generation INTEGER NOT NULL,
    admission_id TEXT, binding TEXT NOT NULL, created REAL NOT NULL,
    device TEXT NOT NULL, submission_id TEXT, PRIMARY KEY(profile,reference))"""
# Also fence the unmodified PRE writer while the newer code is absent.
_FENCE_DDL = """CREATE TRIGGER push_refs_no_private BEFORE INSERT ON push_refs
    WHEN EXISTS (SELECT 1 FROM device_push_refs WHERE profile=NEW.profile AND reference=NEW.reference)
    BEGIN SELECT RAISE(ABORT, 'push reference collision'); END"""
_REF_LOOKUP = """SELECT session_id,prompt_id,generation,admission_id,binding,created,
    NULL AS device,NULL AS submission_id FROM push_refs WHERE profile=?1 AND reference=?2
    UNION ALL SELECT session_id,prompt_id,generation,admission_id,binding,created,device,submission_id
    FROM device_push_refs WHERE profile=?1 AND reference=?2"""


def _refs_layout(db):
    # Only known public layouts. Refuse the earlier ten-column pilot, partial
    # installs and unexpected objects before any journal/schema/data changes.
    # Compare full catalog rows; ordering is irrelevant, multiplicity is not.
    objects = sorted((kind, name, table, ' '.join(sql.split()))
                     for kind, name, table, sql in db.execute(
                         "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL AND "
                         "(lower(tbl_name) IN ('push_refs','device_push_refs') OR "
                         "lower(name) IN ('push_refs','device_push_refs','push_refs_no_private'))"))
    legacy = [('table', 'push_refs', 'push_refs', ' '.join(_LEGACY_DDL.split()))]
    if objects == legacy:
        return 'legacy'
    if objects == sorted(legacy + [
        ('table', 'device_push_refs', 'device_push_refs', ' '.join(_PRIVATE_DDL.split())),
        ('trigger', 'push_refs_no_private', 'push_refs', ' '.join(_FENCE_DDL.split())),
    ]):
        return 'split'
    if not objects and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        return 'empty'
    raise RuntimeError('unsupported push reference layout; no automatic conversion')


class Store:
    def __init__(self, path, profile='default'):
        self._profile = profile
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        tables = self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if version not in (0, 3, 4, 5, 6) or (version == 0 and tables):
            self.db.close()
            raise RuntimeError('unsupported bridge metadata schema; restore or migrate explicitly')
        try:
            layout = _refs_layout(self.db)
            check_device_key_layout(self.db)
            if layout == 'empty' and version != 0:
                raise RuntimeError('unsupported empty metadata schema')
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('PRAGMA journal_size_limit=16777216')
            with self.transaction() as db:
                layout = _refs_layout(db)
                if layout == 'empty':
                    db.execute(_LEGACY_DDL)
                if layout != 'split':
                    db.execute(_PRIVATE_DDL)
                    db.execute(_FENCE_DDL)
                # Keep initialization atomic; executescript would commit BEGIN.
                for statement in '''
        CREATE TABLE IF NOT EXISTS invites(hash TEXT PRIMARY KEY, profile TEXT, expires REAL, used INTEGER);
        CREATE TABLE IF NOT EXISTS push_events(profile TEXT, device TEXT, identity TEXT,
          event TEXT, created_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(profile,device,identity,event));
        CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, profile TEXT NOT NULL,
          name TEXT, invite_hash TEXT, expires REAL, status TEXT, token_hash TEXT,
          protected_token BLOB, push BLOB, token_expires REAL NOT NULL DEFAULT 0,
          refresh_hash TEXT, refresh_expires REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS local_profile_grants(
          profile TEXT NOT NULL, device TEXT NOT NULL, pc TEXT NOT NULL, enrollment TEXT,
          revision TEXT NOT NULL, PRIMARY KEY(profile,device));
        CREATE TABLE IF NOT EXISTS receipts(profile TEXT, id TEXT, device TEXT, session TEXT,
          digest TEXT, result TEXT, PRIMARY KEY(profile,id));
        CREATE TABLE IF NOT EXISTS decisions(profile TEXT, session TEXT, generation INTEGER,
          prompt TEXT, PRIMARY KEY(profile,session,generation,prompt));
        CREATE TABLE IF NOT EXISTS artifacts(id TEXT PRIMARY KEY, profile TEXT, device TEXT,
          session TEXT, sha256 TEXT, size INTEGER, mime TEXT,
          created_at REAL NOT NULL, lifecycle TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS metadata_intents(
          profile TEXT NOT NULL, caller TEXT NOT NULL, session TEXT NOT NULL,
          request_id TEXT NOT NULL, binding TEXT NOT NULL, fingerprint TEXT NOT NULL,
          result TEXT NOT NULL, PRIMARY KEY(profile,caller,session,request_id));
        CREATE TABLE IF NOT EXISTS device_push_preferences(
          device TEXT PRIMARY KEY, profile TEXT NOT NULL,
          enabled INTEGER NOT NULL DEFAULT 1, scope TEXT NOT NULL DEFAULT 'all',
          allowed_profiles TEXT, allowed_projects TEXT, updated_at REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS device_wake_tokens(
          profile TEXT NOT NULL, device TEXT NOT NULL, token_hash TEXT NOT NULL,
          expires REAL NOT NULL, PRIMARY KEY(profile,device),
          FOREIGN KEY(device) REFERENCES devices(id));
        CREATE TABLE IF NOT EXISTS device_sealed_profiles(
          profile TEXT NOT NULL, device TEXT NOT NULL, sealed_refs TEXT NOT NULL,
          updated_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(profile,device),
          FOREIGN KEY(device) REFERENCES devices(id));
        CREATE TABLE IF NOT EXISTS apk_bootstrap_tokens(
          token_hash TEXT PRIMARY KEY, expires REAL NOT NULL, uses_left INTEGER NOT NULL,
          expected_sha256 TEXT);
        PRAGMA user_version=6;
                '''.split(';'):
                    if statement.strip():
                        db.execute(statement)
                cols = {row['name'] for row in db.execute('PRAGMA table_info(apk_bootstrap_tokens)')}
                if 'expected_sha256' not in cols:
                    db.execute('ALTER TABLE apk_bootstrap_tokens ADD COLUMN expected_sha256 TEXT')
                pe_cols = {row['name'] for row in db.execute('PRAGMA table_info(push_events)')}
                if 'created_at' not in pe_cols:
                    db.execute('ALTER TABLE push_events ADD COLUMN created_at REAL NOT NULL DEFAULT 0')
                db.execute('UPDATE push_events SET created_at = ? WHERE created_at <= 0', (time.time(),))
                db.execute('CREATE INDEX IF NOT EXISTS push_events_created_at ON push_events(created_at)')
                dev_cols = {row['name'] for row in db.execute('PRAGMA table_info(devices)')}
                if 'prev_token_hash' not in dev_cols:
                    db.execute('ALTER TABLE devices ADD COLUMN prev_token_hash TEXT')
                if 'prev_token_expires' not in dev_cols:
                    db.execute('ALTER TABLE devices ADD COLUMN prev_token_expires REAL NOT NULL DEFAULT 0')
                for statement in DEVICE_KEY_SCHEMA:
                    db.execute(statement)
        except BaseException:
            self.db.close()
            raise
        self._last_push_events_prune = 0.0
        self._last_wal_maintenance = 0.0
        self.device_keys = DeviceKeys(self)

    def prune_maintenance(self, *, push_ref_ttl_seconds: float = 7 * 86400.0, min_interval: float = 1800.0) -> int:
        """Prune expired invites and stale push_refs, and run a passive WAL checkpoint."""
        with self.lock:
            now_ts = time.time()
            if min_interval > 0 and now_ts - self._last_wal_maintenance < min_interval:
                return 0
            cutoff = now_ts - push_ref_ttl_seconds
            removed = 0
            with self.transaction() as db:
                removed += db.execute('DELETE FROM invites WHERE expires <= ?', (now_ts,)).rowcount
                with suppress(sqlite3.OperationalError):
                    removed += db.execute('DELETE FROM push_refs WHERE created < ?', (cutoff,)).rowcount
                with suppress(sqlite3.OperationalError):
                    removed += db.execute('DELETE FROM device_push_refs WHERE created < ?', (cutoff,)).rowcount
            with suppress(sqlite3.Error):
                self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')
            self._last_wal_maintenance = now_ts
            return removed

    def prune_push_events(self, *, ttl_seconds: float = 14 * 86400.0, min_interval: float = 3600.0) -> int:
        with self.lock:
            now_ts = time.time()
            if min_interval > 0 and now_ts - self._last_push_events_prune < min_interval:
                return 0
            cutoff = now_ts - ttl_seconds
            with self.transaction() as db:
                removed = db.execute(
                    'DELETE FROM push_events WHERE created_at <= 0 OR created_at < ?',
                    (cutoff,),
                ).rowcount
            self._last_push_events_prune = now_ts
            return removed

    @property
    def profile(self):
        return self._profile

    @contextmanager
    def transaction(self):
        with self.lock:
            try:
                self.db.execute('BEGIN IMMEDIATE')
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def metadata_intent(self, caller, session, request_id, fingerprint, *,
                        binding=None, unknown=None, authorize=None, operation=None, payload=None):
        """Read or atomically reserve an exact intent; never evict replay fences.

        Identity deliberately excludes runtime binding: a new owner cannot turn an
        old unknown request into a fresh write. No credential or transcript is kept.
        """
        if not isinstance(caller, str) or not caller:
            raise ValueError('metadata caller required')
        if binding is not None:
            from .feature_contracts import validate_intent
            if operation is None:
                decoded = json.loads(fingerprint)
                if not isinstance(decoded, list) or len(decoded) != 3:
                    raise ValueError('invalid metadata intent')
                operation, payload, _ = decoded
            validate_intent(operation, payload)
        with self.transaction() as db:
            if authorize is not None:
                authorize()
            row = db.execute('SELECT binding,fingerprint,result FROM metadata_intents '
                'WHERE profile=? AND caller=? AND session=? AND request_id=?',
                (self.profile, caller, session, request_id)).fetchone()
            if row:
                if row['fingerprint'] != fingerprint:
                    raise ValueError('metadata request payload conflict')
                return {'binding': tuple(json.loads(row['binding'])),
                        'result': json.loads(row['result'])}
            if binding is None:
                return None
            if (len(binding) != 4 or binding[0] != self.profile or
                    not all(isinstance(v, str) and v for v in binding[:3]) or
                    type(binding[3]) is not int or binding[3] < 0):
                raise ValueError('metadata authority binding required')
            if db.execute('SELECT COUNT(*) FROM metadata_intents WHERE profile=?',
                          (self.profile,)).fetchone()[0] >= 2048:
                # Prune oldest settled intents while preserving unsettled ('unknown') replay fences.
                db.execute('''DELETE FROM metadata_intents WHERE rowid IN (
                    SELECT rowid FROM metadata_intents
                    WHERE profile=? AND result NOT LIKE '%"status": "unknown"%'
                      AND result NOT LIKE '%"status":"unknown"%'
                    ORDER BY rowid ASC LIMIT 512
                )''', (self.profile,))
                if db.execute('SELECT COUNT(*) FROM metadata_intents WHERE profile=?',
                              (self.profile,)).fetchone()[0] >= 2048:
                    raise RuntimeError('metadata ledger full; explicit archival required')
            db.execute('INSERT INTO metadata_intents VALUES(?,?,?,?,?,?,?)',
                (self.profile, caller, session, request_id, json.dumps(binding),
                 fingerprint, json.dumps(unknown, ensure_ascii=False)))
        # A None return means *this* caller committed the reservation and may send.
        return None

    def read_session_create_receipt(self, caller, request_id, *, authorize):
        """SELECT-only projection of one caller's historical create intent.

        No fingerprint guess/reservation, owner preflight, RPC or routing grant.
        An absent row/ID cannot establish that creation did not happen.
        """
        from .feature_contracts import literal_id
        authorize()
        literal_id(request_id)
        if len(request_id) > 128 or not isinstance(caller, str) or not caller:
            raise ValueError('invalid original create request')
        result = {'operation': 'session_create', 'request_id': request_id,
                  'status': 'not_found', 'known_created_session_id': None,
                  'historical': True, 'authority_verified': False,
                  'source': 'bridge_metadata_intent'}
        with self.lock:
            authorize()
            try:
                row = self.db.execute('SELECT result FROM metadata_intents '
                    'WHERE profile=? AND caller=? AND session=? AND request_id=?',
                    (self.profile, caller, '@mobile-profile-session-create', request_id)).fetchone()
                if row is not None:
                    proof = json.loads(row['result'])
                    result['status'] = 'unknown'
                    if (isinstance(proof, dict) and proof.get('operation') == 'session_create'
                            and proof.get('request_id') == request_id):
                        sid = proof.get('known_created_session_id')
                        try:
                            literal_id(sid)
                        except ValueError:
                            sid = None
                        result['known_created_session_id'] = sid
                        # Only a positive literal ID can carry a historical applied status.
                        if sid is not None and proof.get('status') == 'applied':
                            result['status'] = 'applied'
                return result
            finally:
                # Even malformed/failed reads cannot outlive revocation.
                authorize()

    def finish_metadata_intent(self, caller, session, request_id, fingerprint, binding, result):
        # Persist only bounded metadata proof, never the session transcript/cache.
        from .feature_contracts import CONTROL_OPERATIONS, METADATA_OPERATIONS, PROFILE_OPERATIONS
        if (not isinstance(result, dict) or result.get('operation') not in
                METADATA_OPERATIONS | PROFILE_OPERATIONS | CONTROL_OPERATIONS
                or result.get('status') not in {'applied', 'rejected', 'unknown'}
                or result.get('request_id') != request_id):
            raise ValueError('invalid durable outcome')
        safe = {key: result[key] for key in ('session_id', 'operation', 'request_id',
                'status', 'revision', 'source', 'intent_binding', 'authority_verified',
                'branched_session_id', 'project', 'order', 'storage_scopes', 'prompt_id',
                'known_created_session_id', 'creation_binding', 'naming_status',
                'naming_request_id', 'naming_expected_revision', 'requested_ids',
                'resolved_ids', 'reconcile_may_drop_unloaded_recents', 'admission_id',
                'queued_only', 'native_status', 'outcome', 'execution_generation', 'authority_epoch')
                if key in result}
        if len(json.dumps(safe, ensure_ascii=False).encode('utf-8')) > 262144:
            raise ValueError('metadata outcome exceeds bound')
        with self.transaction() as db:
            changed = db.execute('UPDATE metadata_intents SET result=? WHERE profile=? '
                'AND caller=? AND session=? AND request_id=? AND fingerprint=? AND binding=?',
                (json.dumps(safe, ensure_ascii=False), self.profile, caller, session,
                 request_id, fingerprint, json.dumps(binding))).rowcount
            if changed != 1:
                raise RuntimeError('metadata reservation lost')

    def push_reference(self, reference, session_id, generation, *, binding, prompt_id=None, admission_id=None,
                       device=None, submission_id=None):
        from .feature_contracts import literal_id
        literal_id(session_id)
        if (not isinstance(reference, str) or not re.fullmatch('[0-9a-f]{64}', reference)
                or type(generation) is not int or generation < 0):
            raise ValueError('invalid push reference')
        if prompt_id is not None:
            literal_id(prompt_id)
        if admission_id is not None:
            literal_id(admission_id)
        if (not isinstance(binding, (list, tuple)) or len(binding) != 4 or binding[0] != self.profile
                or not isinstance(binding[1], str) or not binding[1] or not isinstance(binding[2], str)
                or not binding[2] or type(binding[3]) is not int or binding[3] < 0):
            raise ValueError('invalid reference owner binding')
        if device is not None:
            literal_id(device)
            if (admission_id is None) == (prompt_id is None):
                raise ValueError("one reference category required")
            if admission_id is not None:
                literal_id(submission_id)
            elif submission_id is not None:
                raise ValueError("prompt is not admission")
        elif submission_id is not None:
            raise ValueError("device required")
        encoded_binding = json.dumps(binding)
        identity = (session_id, prompt_id, generation, admission_id)
        with self.transaction() as db:
            old = self._reference_row(db, reference)
            if old:
                if (tuple(old[k] for k in ('session_id', 'prompt_id', 'generation', 'admission_id')) != identity
                        or old['binding'] != encoded_binding
                        or old['device'] != device or old['submission_id'] != submission_id):
                    raise ValueError('push reference collision')
                return
            values = (self.profile, reference, *identity, encoded_binding, time.time())
            if device is None:
                db.execute('INSERT INTO push_refs VALUES(?,?,?,?,?,?,?,?)', values)
            else:
                db.execute('INSERT INTO device_push_refs VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (*values, device, submission_id))

    def _reference_row(self, db, reference):
        rows = db.execute(_REF_LOOKUP, (self.profile, reference)).fetchall()
        if len(rows) > 1:
            raise ValueError('push reference collision')
        return rows[0] if rows else None

    def resolve_push_reference(self, reference):
        if not isinstance(reference, str) or not re.fullmatch('[0-9a-f]{64}', reference):
            raise ValueError('invalid push reference')
        with self.lock:
            row = self._reference_row(self.db, reference)
        return {**dict(row), 'binding': tuple(json.loads(row['binding']))} if row else None

    def invite(self, *, trusted=False, target_device=None):
        if trusted or target_device is not None:
            return self.device_keys.invite(target_device)
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            db.execute('INSERT INTO invites VALUES(?,?,?,0)',
                       (digest(token), self.profile, time.time()+120))
        return token

    def request_pairing(self, token, name):
        with self.transaction() as db:
            row = db.execute('SELECT * FROM invites WHERE hash=? AND profile=?',
                             (digest(token), self.profile)).fetchone()
            if not row or row['expires'] < time.time() or row['used']:
                raise PermissionError('invalid pairing invitation')
            db.execute('UPDATE invites SET used=1 WHERE hash=?', (digest(token),))
            identity = str(uuid.uuid4())
            db.execute('INSERT INTO devices(id,profile,name,invite_hash,expires,status) '
                       'VALUES(?,?,?,?,?,?)',
                       (identity, self.profile, name, digest(token), time.time()+120, 'pending'))
        return identity

    def approve_pairing(self, identity, fingerprint=None):
        token = secrets.token_urlsafe(48)
        refresh = secrets.token_urlsafe(48)
        bundle = {'access_token': token, 'refresh_token': refresh,
                  'expires_in': 900, 'token_type': 'Bearer'}
        with self.transaction() as db:
            if self.device_keys.approve(db, identity, fingerprint):
                return
            changed = db.execute('UPDATE devices SET status=?,token_hash=?,protected_token=?, '
                                 'token_expires=?,refresh_hash=?,refresh_expires=? '
                                 'WHERE id=? AND profile=? AND status=? AND expires>?',
                                 ('approved', digest(token), protect(json.dumps(bundle).encode()),
                                  time.time()+900, digest(refresh), time.time()+30*86400, identity,
                                  self.profile, 'pending', time.time())).rowcount
            if not changed:
                raise PermissionError('pairing not pending')

    def poll_pairing(self, identity, token):
        with self.transaction() as db:
            enrolled = self.device_keys.poll(db, identity, token)
            if enrolled is not None:
                return enrolled
            row = db.execute('SELECT * FROM devices WHERE id=? AND profile=?',
                             (identity, self.profile)).fetchone()
            if (not row or not hmac.compare_digest(row['invite_hash'], digest(token))
                    or row['expires'] < time.time()):
                raise PermissionError('invalid pairing')
            result = {'pairing_id': identity, 'status': row['status']}
            if row['status'] == 'approved' and row['protected_token']:
                result.update(json.loads(protect(row['protected_token'], decrypt=True).decode()))
                db.execute('UPDATE devices SET protected_token=NULL WHERE id=?', (identity,))
            return result

    def authenticate(self, token):
        hashed = digest(token)
        now = time.time()
        with self.lock:
            rows = self.db.execute(
                'SELECT id,token_hash,token_expires,prev_token_hash,prev_token_expires '
                'FROM devices WHERE profile=? AND status=? AND (token_expires>? OR prev_token_expires>?)',
                (self.profile, 'approved', now, now),
            ).fetchall()
        for row in rows:
            if row['token_hash'] and float(row['token_expires'] or 0) > now and hmac.compare_digest(row['token_hash'], hashed):
                return row['id']
            if row['prev_token_hash'] and float(row['prev_token_expires'] or 0) > now and hmac.compare_digest(row['prev_token_hash'], hashed):
                return row['id']
        raise PermissionError('unauthorized')

    def refresh(self, refresh_token):
        hashed = digest(refresh_token)
        with self.transaction() as db:
            now = time.time()
            rows = db.execute('SELECT id,token_hash,token_expires,refresh_hash,refresh_expires FROM devices '
                              'WHERE profile=? AND status=?',
                              (self.profile, 'approved')).fetchall()
            row = next((r for r in rows if r['refresh_hash'] and
                        hmac.compare_digest(r['refresh_hash'], hashed)), None)
            if not row or row['refresh_expires'] <= now:
                raise PermissionError('invalid refresh token')
            access = secrets.token_urlsafe(48)
            refresh = secrets.token_urlsafe(48)
            db.execute(
                'UPDATE devices SET token_hash=?,token_expires=?,prev_token_hash=NULL,prev_token_expires=0,refresh_hash=? '
                'WHERE id=? AND profile=?',
                (digest(access), now + 900, digest(refresh), row['id'], self.profile),
            )
            return {'access_token': access, 'refresh_token': refresh,
                    'expires_in': 900, 'token_type': 'Bearer'}

    def clear_device_tokens(self, device_id):
        """Invalidate active bearer, refresh & wake-only tokens for one device (best-effort logout)."""
        with self.transaction() as db:
            db.execute(
                'UPDATE devices SET protected_token=NULL,refresh_hash=NULL,'
                'token_hash=NULL,token_expires=0,prev_token_hash=NULL,prev_token_expires=0,refresh_expires=0 '
                'WHERE id=? AND profile=?',
                (device_id, self.profile),
            )
            db.execute(
                'DELETE FROM device_wake_tokens WHERE profile=? AND device=?',
                (self.profile, device_id),
            )

    def lock_device_session(self, device_id):
        """Bank Mode lock: immediately revoke ephemeral session access/refresh tokens while keeping pairing & wake_only stream."""
        with self.transaction() as db:
            db.execute(
                'UPDATE devices SET token_hash=NULL,token_expires=0,'
                'prev_token_hash=NULL,prev_token_expires=0,'
                'refresh_hash=NULL,refresh_expires=0 '
                'WHERE id=? AND profile=?',
                (device_id, self.profile),
            )

    def issue_wake_token(self, device_id, *, ttl=30 * 86400):
        """Issue a strictly wake-only token (wk1_*) valid ONLY for WS /notifications/stream."""
        with self.transaction() as db:
            row = db.execute(
                'SELECT id FROM devices WHERE id=? AND profile=? AND status=?',
                (device_id, self.profile, 'approved'),
            ).fetchone()
            if row is None:
                raise PermissionError('approved device required')
            wake_token = 'wk1_' + secrets.token_urlsafe(48)
            db.execute(
                'INSERT INTO device_wake_tokens(profile,device,token_hash,expires) '
                'VALUES(?,?,?,?) ON CONFLICT(profile,device) DO UPDATE SET '
                'token_hash=excluded.token_hash,expires=excluded.expires',
                (self.profile, device_id, digest(wake_token), time.time() + ttl),
            )
            return {'wake_token': wake_token, 'scope': 'wake_only', 'expires_in': int(ttl)}

    def revoke_wake_token(self, device_id):
        with self.transaction() as db:
            db.execute(
                'DELETE FROM device_wake_tokens WHERE profile=? AND device=?',
                (self.profile, device_id),
            )

    def authenticate_wake(self, token):
        if not isinstance(token, str) or not token.startswith('wk1_'):
            raise PermissionError('unauthorized')
        hashed = digest(token)
        with self.lock:
            rows = self.db.execute(
                'SELECT w.device,w.token_hash FROM device_wake_tokens w '
                'JOIN devices d ON d.id=w.device AND d.profile=w.profile '
                'WHERE w.profile=? AND d.status=? AND w.expires>?',
                (self.profile, 'approved', time.time()),
            ).fetchall()
        for row in rows:
            if row['token_hash'] and hmac.compare_digest(row['token_hash'], hashed):
                return row['device']
        raise PermissionError('unauthorized')

    def authenticate_stream(self, token):
        """Authenticate WS /notifications/stream with either wake_only (wk1_*) or full session bearer."""
        if isinstance(token, str) and token.startswith('wk1_'):
            return self.authenticate_wake(token), 'wake_only'
        return self.authenticate(token), 'full'

    def revoke(self, identity):
        with self.transaction() as db:
            target = None
            row = db.execute(
                'SELECT id FROM devices WHERE id=? AND profile=?',
                (identity, self.profile),
            ).fetchone()
            if row is not None:
                target = row['id']
            else:
                key_row = db.execute(
                    'SELECT device FROM device_keys WHERE enrollment=? AND profile=?',
                    (identity, self.profile),
                ).fetchone()
                if key_row is not None:
                    target = key_row['device']
                else:
                    enr_row = db.execute(
                        'SELECT device FROM device_key_enrollments WHERE id=? AND profile=?',
                        (identity, self.profile),
                    ).fetchone()
                    if enr_row is not None:
                        target = enr_row['device']
            if target is None:
                raise KeyError(f'device or pairing not found: {identity}')
            cur = db.execute(
                'UPDATE devices SET status=?,protected_token=NULL,push=NULL,refresh_hash=NULL,'
                'token_hash=NULL,token_expires=0,prev_token_hash=NULL,prev_token_expires=0,refresh_expires=0 '
                'WHERE id=? AND profile=?',
                ('revoked', target, self.profile),
            )
            if cur.rowcount == 0:
                raise KeyError(f'device not found: {target}')
            db.execute(
                'DELETE FROM local_profile_grants WHERE profile=? AND device=?',
                (self.profile, target),
            )
            db.execute(
                'DELETE FROM device_wake_tokens WHERE profile=? AND device=?',
                (self.profile, target),
            )
            db.execute(
                'DELETE FROM device_sealed_profiles WHERE profile=? AND device=?',
                (self.profile, target),
            )
            db.execute(
                'DELETE FROM push_events WHERE profile=? AND device=?',
                (self.profile, target),
            )
            return target

    def get_sealed_profiles(self, device_id: str) -> set[str]:
        """Return profile refs marked Sealed (Tryb Zamkniety) for this device (server-side notification redaction)."""
        with self.lock:
            row = self.db.execute(
                'SELECT sealed_refs FROM device_sealed_profiles WHERE profile=? AND device=?',
                (self.profile, device_id),
            ).fetchone()
        if row is None:
            return set()
        items = self._decode_pref_list(row['sealed_refs']) or []
        return {item for item in items if isinstance(item, str) and 1 <= len(item) <= 128}

    def set_sealed_profiles(self, device_id: str, refs: list[str]) -> list[str]:
        """Persist profile refs marked Sealed for this device."""
        cleaned = self._clean_pref_list(refs) or []
        with self.transaction() as db:
            db.execute(
                'INSERT INTO device_sealed_profiles(profile,device,sealed_refs,updated_at) VALUES(?,?,?,?) '
                'ON CONFLICT(profile,device) DO UPDATE SET sealed_refs=excluded.sealed_refs,updated_at=excluded.updated_at',
                (self.profile, device_id, json.dumps(cleaned), time.time()),
            )
        return cleaned

    def issue_apk_bootstrap_token(
        self,
        ttl_seconds: int = 120,
        max_uses: int = 1,
        expected_sha256: str | None = None,
    ) -> dict:
        """Mint a short-lived one-time APK bootstrap download token (apk1_*) bound to an optional SHA-256."""
        ttl = max(30, min(int(ttl_seconds), 600))
        uses = max(1, min(int(max_uses), 5))
        bound_sha = None
        if isinstance(expected_sha256, str) and expected_sha256.strip():
            cand = expected_sha256.strip().lower()
            if not re.fullmatch('[a-f0-9]{64}', cand):
                raise ValueError('expected_sha256 must be 64-hex')
            bound_sha = cand
        token = 'apk1_' + secrets.token_urlsafe(32)
        now = time.time()
        with self.transaction() as db:
            db.execute('DELETE FROM apk_bootstrap_tokens WHERE expires<=?', (now,))
            db.execute(
                'INSERT INTO apk_bootstrap_tokens(token_hash,expires,uses_left,expected_sha256) VALUES(?,?,?,?)',
                (digest(token), now + ttl, uses, bound_sha),
            )
        return {'token': token, 'expires_in': ttl, 'max_uses': uses, 'expected_sha256': bound_sha}

    def consume_apk_bootstrap_token(self, token: str) -> tuple[bool, str | None]:
        """Atomically verify and consume one use of a local APK bootstrap token, returning (ok, expected_sha256)."""
        if not isinstance(token, str) or not token.startswith('apk1_') or len(token) > 128:
            return False, None
        now = time.time()
        h = digest(token)
        with self.transaction() as db:
            db.execute('DELETE FROM apk_bootstrap_tokens WHERE expires<=?', (now,))
            row = db.execute(
                'SELECT uses_left, expected_sha256 FROM apk_bootstrap_tokens WHERE token_hash=? AND expires>?',
                (h, now),
            ).fetchone()
            if row is None or int(row['uses_left']) <= 0:
                return False, None
            bound_sha = row['expected_sha256']
            remaining = int(row['uses_left']) - 1
            if remaining <= 0:
                db.execute('DELETE FROM apk_bootstrap_tokens WHERE token_hash=?', (h,))
            else:
                db.execute('UPDATE apk_bootstrap_tokens SET uses_left=? WHERE token_hash=?', (remaining, h))
            return True, (str(bound_sha) if isinstance(bound_sha, str) and bound_sha else None)

    def migrate_pc_identity(self, old_pc: str | None, new_pc: str) -> int:
        """Migrate existing local_profile_grants from legacy deterministic pc_id to random pc_id."""
        if not old_pc or old_pc == new_pc:
            return 0
        if not re.fullmatch('[a-f0-9]{64}', old_pc) or not re.fullmatch('[a-f0-9]{64}', new_pc):
            return 0
        with self.transaction() as db:
            cur = db.execute(
                'UPDATE local_profile_grants SET pc=? WHERE profile=? AND pc=?',
                (new_pc, self.profile, old_pc),
            )
            return cur.rowcount

    def set_local_profiles(self, device, *, pc=None):
        """PC admin only. ``None`` revokes; an explicit grant starts a fresh revision."""
        if self.profile != 'default' or (pc is not None and not re.fullmatch('[a-f0-9]{64}', pc)):
            raise ValueError('local profile consent requires this PC default pairing store')
        with self.transaction() as db:
            if pc is None:
                db.execute('DELETE FROM local_profile_grants WHERE profile=? AND device=?',
                           (self.profile, device))
                return
            approved = db.execute('''SELECT k.enrollment FROM devices d LEFT JOIN device_keys k
                ON k.device=d.id AND k.profile=d.profile
                WHERE d.id=? AND d.profile=? AND d.status='approved' ''',
                (device, self.profile)).fetchone()
            if approved is None:
                raise PermissionError('approved device required')
            db.execute('''INSERT INTO local_profile_grants(profile,device,pc,enrollment,revision)
                VALUES(?,?,?,?,?) ON CONFLICT(profile,device) DO UPDATE SET pc=excluded.pc,
                enrollment=excluded.enrollment,revision=excluded.revision''',
                (self.profile, device, pc, approved['enrollment'], secrets.token_hex(32)))

    def local_profiles_revision(self, device, pc):
        if self.profile != 'default' or pc is None:
            return None
        with self.lock:
            row = self.db.execute('''SELECT g.revision FROM local_profile_grants g
                JOIN devices d ON d.id=g.device AND d.profile=g.profile
                LEFT JOIN device_keys k ON k.device=d.id AND k.profile=d.profile
                WHERE g.device=? AND g.profile=? AND g.pc=? AND d.status='approved'
                AND g.enrollment IS k.enrollment''', (device, self.profile, pc)).fetchone()
        return row['revision'] if row is not None else None

    # --- Per-device push filtering preferences (FR-053) -------------------------------------
    @staticmethod
    def _decode_pref_list(raw):
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, list) else None

    def get_push_preferences(self, device_id):
        with self.lock:
            row = self.db.execute(
                'SELECT enabled,scope,allowed_profiles,allowed_projects FROM device_push_preferences '
                'WHERE device=? AND profile=?', (device_id, self.profile)).fetchone()
        if row is None:
            return {'enabled': True, 'scope': 'all', 'allowed_profiles': None, 'allowed_projects': None}
        return {'enabled': bool(row['enabled']),
                'scope': row['scope'] if row['scope'] in VALID_PUSH_SCOPES else 'all',
                'allowed_profiles': self._decode_pref_list(row['allowed_profiles']),
                'allowed_projects': self._decode_pref_list(row['allowed_projects'])}

    @staticmethod
    def _clean_pref_list(values):
        if values is None:
            return None
        if not isinstance(values, (list, tuple)):
            raise ValueError('preference list required')
        cleaned = []
        for item in values:
            if not isinstance(item, str) or not 1 <= len(item) <= 128:
                raise ValueError('invalid preference item')
            if item not in cleaned:
                cleaned.append(item)
        if len(cleaned) > 256:
            raise ValueError('too many preference items')
        return cleaned

    def set_push_preferences(self, device_id, *, enabled, scope, allowed_profiles, allowed_projects):
        if scope not in VALID_PUSH_SCOPES:
            raise ValueError('invalid push scope')
        profiles = self._clean_pref_list(allowed_profiles)
        projects = self._clean_pref_list(allowed_projects)
        with self.transaction() as db:
            db.execute(
                'INSERT INTO device_push_preferences(device,profile,enabled,scope,allowed_profiles,'
                'allowed_projects,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(device) DO UPDATE SET '
                'profile=excluded.profile,enabled=excluded.enabled,scope=excluded.scope,'
                'allowed_profiles=excluded.allowed_profiles,allowed_projects=excluded.allowed_projects,'
                'updated_at=excluded.updated_at',
                (device_id, self.profile, 1 if enabled else 0, scope,
                 None if profiles is None else json.dumps(profiles),
                 None if projects is None else json.dumps(projects), time.time()))
        return {'enabled': bool(enabled), 'scope': scope,
                'allowed_profiles': profiles, 'allowed_projects': projects}

    @staticmethod
    def _event_epoch(raw):
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            return float(raw) if raw > 0 else None
        if isinstance(raw, str) and raw.strip():
            text = raw.strip()
            try:
                return float(text)
            except ValueError:
                pass
            try:
                from datetime import UTC, datetime
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return parsed.timestamp()
            except ValueError:
                return None
        return None

    def allows_push(self, device_id, event, *, now=None):
        prefs = self.get_push_preferences(device_id)
        if not prefs['enabled']:
            return False
        if event.get('metadata_unknown') and (
            prefs['scope'] in ('pinned', 'recent_24h') or prefs['allowed_projects'] is not None
        ):
            return False
        if prefs['scope'] == 'pinned' and not bool(event.get('pinned')):
            return False
        if prefs['scope'] == 'recent_24h':
            ts = self._event_epoch(event.get('last_active'))
            current = time.time() if now is None else now
            if ts is None or current - ts > 86400:
                return False
        allowed_profiles = prefs['allowed_profiles']
        if allowed_profiles is not None:
            candidates = {event.get('profile_name'), event.get('profile_ref')}
            session_id = event.get('session_id')
            if (not (candidates - {None}) and isinstance(session_id, str) and ':' in session_id):
                candidates.add(session_id.split(':', 1)[0])
            if not (candidates & set(allowed_profiles)):
                return False
        allowed_projects = prefs['allowed_projects']
        if allowed_projects is not None:
            if not allowed_projects:
                return False
            project_candidates = {event.get('project_name'), event.get('project_id')} - {None}
            if not (project_candidates & set(allowed_projects)):
                return False
        return True

    @staticmethod
    def backup_file(source_path, dest_path):
        """Create a verified consistent SQLite backup WITHOUT opening Store or running schema migrations."""
        import os as _os
        from pathlib import Path as _Path
        import urllib.parse as _urlparse
        src = _Path(source_path)
        dst = _Path(dest_path)
        if dst.exists():
            raise FileExistsError('backup destination already exists')
        if not src.is_file():
            raise FileNotFoundError(f'source database not found: {src}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f'.{dst.name}.{secrets.token_hex(4)}.tmp')
        src_uri = f'file:{_urlparse.quote(str(src.resolve()))}?mode=ro'
        try:
            with closing(sqlite3.connect(src_uri, uri=True, timeout=10)) as ro_src:
                with closing(sqlite3.connect(tmp)) as target, target:
                    ro_src.backup(target)
                    check = target.execute('PRAGMA integrity_check').fetchone()
                    if not check or check[0] != 'ok':
                        raise RuntimeError('backup integrity check failed')
            _os.replace(tmp, dst)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def backup(self, path):
        with self.lock, closing(sqlite3.connect(path)) as target, target:
            self.db.backup(target)

    def close(self):
        with self.lock:
            self.db.close()
