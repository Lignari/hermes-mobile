"""Locally approved installation keys and short-lived access to the mobile API."""
import base64
import binascii
import hashlib
import hmac
import re
import secrets
import time
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


MODE = 'device-key-v1'
INVITE_PREFIX = 'td1_'
UUID_PATTERN = r'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
PROFILE_PATTERN = r'^[A-Za-z0-9._-]{1,96}$'
CHALLENGE_TTL = 60
ACCESS_TTL = 900
EXTENDED_ACCESS_TTL = 3600
TOKEN_ROTATION_GRACE_SECONDS = 60
MAX_CHALLENGES = 2048
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS device_key_invites(
        hash TEXT PRIMARY KEY, profile TEXT NOT NULL, target TEXT, expires REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS device_key_enrollments(
        id TEXT PRIMARY KEY, profile TEXT NOT NULL, device TEXT NOT NULL, name TEXT NOT NULL,
        invite_hash TEXT NOT NULL UNIQUE, expires REAL NOT NULL, public_key BLOB NOT NULL,
        fingerprint TEXT NOT NULL, origin TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS device_keys(
        profile TEXT NOT NULL, device TEXT NOT NULL, enrollment TEXT NOT NULL,
        public_key BLOB NOT NULL, fingerprint TEXT NOT NULL, origin TEXT NOT NULL,
        last_exchange INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(profile,device),
        FOREIGN KEY(device) REFERENCES devices(id))""",
    """CREATE TABLE IF NOT EXISTS device_key_challenges(
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, nonce TEXT NOT NULL UNIQUE,
        profile TEXT NOT NULL, device TEXT NOT NULL, enrollment TEXT NOT NULL,
        origin TEXT NOT NULL, expires REAL NOT NULL)""",
)

# Bootstrap is deliberately method-specific. Pairing routes also carry legacy clients.
_BOOTSTRAP = {
    ('GET', '/mobile/v1/health'), ('POST', '/mobile/v1/tokens/refresh'),
    ('POST', '/mobile/v1/pairings'), ('POST', '/mobile/v1/device-auth/challenges'),
    ('POST', '/mobile/v1/device-auth/exchanges'), ('GET', '/mobile/v1/bootstrap-apk'),
}


def is_mobile_bootstrap(method, path):
    return (method, path) in _BOOTSTRAP or (
        method == 'GET' and re.fullmatch(r'/mobile/v1/pairings/[^/]+', path) is not None)


def check_layout(db):
    names = [ddl.split('(')[0].split()[-1] for ddl in SCHEMA]
    marks = ','.join('?' for _ in names)
    actual = {row[0]: ' '.join(row[1].split()) for row in db.execute(
        f'SELECT name,sql FROM sqlite_master WHERE type="table" AND lower(name) IN ({marks})', names)}
    expected = {name: ' '.join(ddl.replace(' IF NOT EXISTS', '').split()) for name, ddl in zip(names, SCHEMA)}
    if actual and actual != expected:
        raise RuntimeError('unsupported device key metadata schema; restore or migrate explicitly')


class DeviceRevoked(PermissionError):
    """The requester proved possession of a previously approved key."""


class ChallengeLimit(Exception):
    pass


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _decode(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise PermissionError('invalid device proof')
    try:
        decoded = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
    except binascii.Error:
        raise PermissionError('invalid device proof') from None
    if base64.urlsafe_b64encode(decoded).rstrip(b'=').decode('ascii') != value:
        raise PermissionError('invalid device proof')
    return decoded


def _public_key(der):
    try:
        key = serialization.load_der_public_key(der)
    except (ValueError, TypeError):
        raise PermissionError('invalid device proof') from None
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise PermissionError('invalid device proof')
    if key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != der:
        raise PermissionError('noncanonical device key')
    return key


def _verify(der, proof, *fields):
    message = '\n'.join(fields).encode('utf-8')
    try:
        _public_key(der).verify(_decode(proof), message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise PermissionError('invalid device proof') from None


def _pairing(row):
    return {'mode': MODE, 'pairing_id': row['id'], 'device_id': row['device'],
            'profile': row['profile'], 'fingerprint': row['fingerprint'],
            'status': 'approved' if row['approved'] else 'pending'}


class DeviceKeys:
    def __init__(self, store):
        self.store = store

    def _migration_target(self, db, identity):
        return db.execute("""SELECT id FROM devices WHERE id=? AND profile=? AND status='approved'
            AND NOT EXISTS (SELECT 1 FROM device_keys WHERE profile=devices.profile AND device=devices.id)""",
                          (identity, self.store.profile)).fetchone()

    def invite(self, target):
        token = INVITE_PREFIX + secrets.token_urlsafe(32)
        with self.store.transaction() as db:
            if target is not None and self._migration_target(db, target) is None:
                raise PermissionError('migration requires a specific approved legacy device')
            now = time.time()
            db.execute('DELETE FROM device_key_invites WHERE expires<=?', (now,))
            db.execute('DELETE FROM device_key_enrollments WHERE expires<=?', (now,))
            db.execute('INSERT INTO device_key_invites VALUES(?,?,?,?)',
                       (_digest(token), self.store.profile, target, now + 120))
        return token

    def enroll(self, token, name, encoded_key, signature, origin):
        der = _decode(encoded_key)
        fingerprint = hashlib.sha256(der).hexdigest()
        hashed = _digest(token)
        _verify(der, signature, 'hermes-mobile:enroll:v1', origin, hashed, fingerprint)
        profile = self.store.profile
        if not re.fullmatch(PROFILE_PATTERN, profile):
            raise PermissionError('device key profile unavailable')
        with self.store.transaction() as db:
            now = time.time()
            invite = db.execute('SELECT * FROM device_key_invites WHERE hash=? AND profile=? AND expires>?',
                                (hashed, profile, now)).fetchone()
            if invite is None:
                raise PermissionError('invalid pairing invitation')
            identity = str(uuid.uuid4())
            target = invite['target']
            if target is not None and self._migration_target(db, target) is None:
                raise PermissionError('migration target unavailable')
            db.execute('DELETE FROM device_key_invites WHERE hash=?', (hashed,))
            db.execute("""INSERT INTO device_key_enrollments
                (id,profile,device,name,invite_hash,expires,public_key,fingerprint,origin)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                       (identity, profile, target or identity, name, hashed, now+120, der, fingerprint, origin))
            return _pairing(db.execute('SELECT * FROM device_key_enrollments WHERE id=?', (identity,)).fetchone())

    def approve(self, db, identity, fingerprint):
        profile = self.store.profile
        row = db.execute('SELECT * FROM device_key_enrollments WHERE id=? AND profile=?',
                         (identity, profile)).fetchone()
        if row is None:
            if fingerprint is not None:
                raise PermissionError('device key enrollment unavailable')
            return False
        if (row['approved'] or row['expires'] <= time.time() or fingerprint is None
                or not hmac.compare_digest(fingerprint, row['fingerprint'])):
            raise PermissionError('compare and approve the pending installation fingerprint on this PC')
        device = row['device']
        if device == identity:
            db.execute("""INSERT INTO devices(id,profile,name,invite_hash,expires,status)
                VALUES(?,?,?,?,?, 'approved')""", (device, profile, row['name'], row['invite_hash'], row['expires']))
        else:
            if self._migration_target(db, device) is None:
                raise PermissionError('migration target unavailable')
            db.execute("""UPDATE devices SET token_hash=NULL,token_expires=0,protected_token=NULL,
                refresh_hash=NULL,refresh_expires=0 WHERE id=? AND profile=?""", (device, profile))
        db.execute("""INSERT INTO device_keys(profile,device,enrollment,public_key,fingerprint,origin)
            VALUES(?,?,?,?,?,?)""", (profile, device, identity, row['public_key'], row['fingerprint'], row['origin']))
        db.execute('UPDATE device_key_enrollments SET approved=1 WHERE id=?', (identity,))
        return True

    def poll(self, db, identity, token):
        row = db.execute('SELECT * FROM device_key_enrollments WHERE id=? AND profile=?',
                         (identity, self.store.profile)).fetchone()
        if row is None:
            return None
        if row['expires'] <= time.time() or not hmac.compare_digest(row['invite_hash'], _digest(token)):
            raise PermissionError('invalid pairing')
        return _pairing(row)

    def management_status(self):
        with self.store.lock:
            return [dict(row) for row in self.store.db.execute("""SELECT id AS pairing_id,name,
                device AS device_id,fingerprint FROM device_key_enrollments
                WHERE profile=? AND approved=0 AND expires>?""", (self.store.profile, time.time()))]

    def challenge(self, device, pairing, profile, origin):
        # Keep the pre-proof response uniform, including for removed or unknown devices.
        nonce = secrets.token_urlsafe(32)
        with self.store.transaction() as db:
            now = time.time()
            db.execute('DELETE FROM device_key_challenges WHERE expires<=?', (now,))
            if db.execute('SELECT COUNT(*) FROM device_key_challenges').fetchone()[0] >= MAX_CHALLENGES:
                raise ChallengeLimit()
            db.execute("""INSERT INTO device_key_challenges(nonce,profile,device,enrollment,origin,expires)
                VALUES(?,?,?,?,?,?)""", (nonce, profile, device, pairing, origin, now+CHALLENGE_TTL))
        return {'mode': MODE, 'purpose': 'access', 'challenge': nonce, 'origin': origin,
                'profile': profile, 'device_id': device, 'pairing_id': pairing}

    def exchange(self, device, pairing, profile, origin, nonce, signature, *, ttl: int | None = None):
        if profile != self.store.profile:
            raise PermissionError('invalid device proof')
        effective_ttl = EXTENDED_ACCESS_TTL if ttl == EXTENDED_ACCESS_TTL else ACCESS_TTL
        with self.store.transaction() as db:
            now = time.time()
            proof = db.execute("""SELECT sequence FROM device_key_challenges WHERE nonce=?
                AND profile=? AND device=? AND enrollment=? AND origin=? AND expires>?""",
                               (nonce, profile, device, pairing, origin, now)).fetchone()
            key = db.execute("""SELECT k.*,d.status,d.token_hash AS cur_token_hash,d.token_expires AS cur_token_expires
                FROM device_keys k JOIN devices d
                ON d.id=k.device AND d.profile=k.profile
                WHERE k.profile=? AND k.device=? AND k.enrollment=? AND k.origin=?""",
                             (profile, device, pairing, origin)).fetchone()
            if proof is None or key is None or proof['sequence'] <= key['last_exchange']:
                raise PermissionError('invalid or stale device proof')
            _verify(key['public_key'], signature, 'hermes-mobile:access:v1', origin, profile, device, pairing, nonce)
            db.execute('DELETE FROM device_key_challenges WHERE nonce=?', (nonce,))
            revoked = key['status'] != 'approved'
            if not revoked:
                access = secrets.token_urlsafe(48)
                old_hash = key['cur_token_hash']
                old_exp = float(key['cur_token_expires'] or 0)
                if old_hash and old_exp > now:
                    prev_hash = old_hash
                    prev_exp = min(old_exp, now + TOKEN_ROTATION_GRACE_SECONDS)
                else:
                    prev_hash = None
                    prev_exp = 0.0
                db.execute(
                    'UPDATE devices SET token_hash=?,token_expires=?,prev_token_hash=?,prev_token_expires=? '
                    'WHERE id=? AND profile=?',
                    (_digest(access), now + effective_ttl, prev_hash, prev_exp, device, profile),
                )
                db.execute('UPDATE device_keys SET last_exchange=? WHERE profile=? AND device=?',
                           (proof['sequence'], profile, device))
        if revoked:
            raise DeviceRevoked()
        return {'mode': MODE, 'device_id': device, 'pairing_id': pairing, 'profile': profile,
                'fingerprint': key['fingerprint'], 'token_type': 'Bearer',
                'access_token': access, 'expires_in': effective_ttl}
