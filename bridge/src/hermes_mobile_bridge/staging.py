"""Bounded, encrypted bridge staging; canonical/submitted material is never TTL-purged."""
import hashlib
import math
import re
import time
import uuid
from contextlib import suppress

from fastapi import HTTPException

from .secrets import protect

UUID_NAME = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')


class Staging:
    def __init__(self, store, root, *, quota_bytes, quota_files, ttl_seconds, protected_ids_provider=None):
        if min(quota_bytes, quota_files, ttl_seconds) <= 0:
            raise ValueError('staging limits must be positive')
        self.store, self.root = store, root
        self.quota_bytes, self.quota_files, self.ttl = quota_bytes, quota_files, ttl_seconds
        self.protected_ids_provider = protected_ids_provider

    def cleanup(self):
        """Delete expired/revoked unsubmitted blobs and old own-format orphan writes."""
        now, removed = time.time(), 0
        with self.store.transaction() as db:
            rows = db.execute('SELECT a.id FROM artifacts a LEFT JOIN devices d '
                'ON a.device=d.id AND a.profile=d.profile WHERE a.profile=? '
                'AND a.lifecycle=? AND (a.created_at<=? OR d.id IS NULL OR d.status<>?)',
                (self.store.profile, 'staged', now-self.ttl, 'approved')).fetchall()
            for row in rows:
                if not UUID_NAME.fullmatch(row['id']):
                    continue
                try:
                    (self.root / row['id']).unlink(missing_ok=True)
                except OSError:
                    continue  # Keep metadata/quota reserved until an unlink actually succeeds.
                db.execute('DELETE FROM artifacts WHERE id=? AND profile=?',
                           (row['id'], self.store.profile))
                removed += 1
            # All profiles protect their known blobs; another profile's metadata is not altered.
            known = {r[0] for r in db.execute('SELECT id FROM artifacts')}
            if self.root.is_dir():
                for path in self.root.iterdir():
                    if not UUID_NAME.fullmatch(path.name) or path.name in known:
                        continue
                    try:
                        if path.lstat().st_mtime <= now-self.ttl:
                            path.unlink()
                            removed += 1
                    except OSError:
                        continue
        return removed

    def purge_device(self, device: str) -> int:
        """Delete all encrypted blobs (staged and submitted) belonging to an explicitly logged-out device."""
        removed = 0
        with self.store.transaction() as db:
            rows = db.execute(
                'SELECT id FROM artifacts WHERE profile=? AND device=?',
                (self.store.profile, device),
            ).fetchall()
            for row in rows:
                if not UUID_NAME.fullmatch(row['id']):
                    continue
                try:
                    (self.root / row['id']).unlink(missing_ok=True)
                except OSError:
                    continue  # Keep metadata/quota reserved until unlink actually succeeds.
                db.execute(
                    'DELETE FROM artifacts WHERE id=? AND profile=? AND device=?',
                    (row['id'], self.store.profile, device),
                )
                removed += 1
        return removed

    def _delete_submitted_rows_in_tx(self, db, rows, protected_ids: set[str] | None = None) -> tuple[int, int]:
        """Delete submitted artifact blobs + metadata rows inside an active transaction."""
        protected = protected_ids or set()
        evicted_ids: list[str] = []
        freed_bytes = 0
        has_uploads = bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='addressed_uploads_v1'"
        ).fetchone())
        has_mat = bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='materialized_attachments_v1'"
        ).fetchone())
        for row in rows:
            aid = row['id']
            if aid in protected or not UUID_NAME.fullmatch(aid):
                continue
            db.execute(
                'DELETE FROM artifacts WHERE id=? AND profile=? AND lifecycle=?',
                (aid, self.store.profile, 'submitted'),
            )
            if has_uploads:
                db.execute('DELETE FROM addressed_uploads_v1 WHERE artifact_id=?', (aid,))
            if has_mat:
                db.execute('DELETE FROM materialized_attachments_v1 WHERE artifact_id=?', (aid,))
            evicted_ids.append(aid)
            freed_bytes += int(row['size'] or 0)
        return evicted_ids, freed_bytes

    def _unlink_evicted_ids(self, evicted_ids: list[str]) -> None:
        for aid in evicted_ids:
            if UUID_NAME.fullmatch(aid):
                with suppress(OSError):
                    (self.root / aid).unlink(missing_ok=True)

    def _plan_quota_evictions(
        self,
        db,
        count: int,
        size: int,
        incoming_bytes: int,
        protected: set[str],
    ) -> tuple[list, int, int]:
        if count < self.quota_files and size + incoming_bytes <= self.quota_bytes:
            return [], count, size
        if self.protected_ids_provider is None:
            return [], count, size
        cand_rows = db.execute(
            'SELECT id, size FROM artifacts WHERE profile=? AND lifecycle=? ORDER BY created_at ASC',
            (self.store.profile, 'submitted'),
        ).fetchall()
        planned: list = []
        cur_count, cur_size = count, size
        for row in cand_rows:
            if cur_count < self.quota_files and cur_size + incoming_bytes <= self.quota_bytes:
                break
            aid = row['id']
            if aid in protected or not UUID_NAME.fullmatch(aid):
                continue
            planned.append(row)
            cur_count -= 1
            cur_size -= int(row['size'] or 0)
        return planned, cur_count, cur_size

    def prune_submitted(self, *, older_than_seconds: float = 0.0, protected_ids: set[str] | None = None) -> int:
        """Explicit operator retention: delete submitted blobs older than the given age."""
        if (
            isinstance(older_than_seconds, bool)
            or not isinstance(older_than_seconds, (int, float))
            or not math.isfinite(older_than_seconds)
            or older_than_seconds < 0
        ):
            raise ValueError('older_than_seconds must be a finite number >= 0')
        cutoff = time.time() - float(older_than_seconds)
        with self.store.transaction() as db:
            rows = db.execute(
                'SELECT id, size FROM artifacts WHERE profile=? AND lifecycle=? AND created_at<=? ORDER BY created_at ASC',
                (self.store.profile, 'submitted', cutoff),
            ).fetchall()
            evicted_ids, _ = self._delete_submitted_rows_in_tx(db, rows, protected_ids=protected_ids)
        self._unlink_evicted_ids(evicted_ids)
        return len(evicted_ids)

    def prune_terminal_submitted(
        self,
        *,
        older_than_seconds: float = 14 * 86400.0,
        protected_ids: set[str] | None = None,
        evict_to_fit_bytes: int | None = None,
        evict_to_fit_files: int | None = None,
    ) -> int:
        """Prune unprotected terminal submitted artifacts by age (default 14d) or to relieve quota pressure."""
        protected = protected_ids
        if protected is None and self.protected_ids_provider is not None:
            protected = set(self.protected_ids_provider())
        protected = protected or set()
        cutoff = time.time() - float(older_than_seconds)
        evicted_all: list[str] = []
        with self.store.transaction() as db:
            old_rows = db.execute(
                'SELECT id, size FROM artifacts WHERE profile=? AND lifecycle=? AND created_at<=? ORDER BY created_at ASC',
                (self.store.profile, 'submitted', cutoff),
            ).fetchall()
            old_evicted, _ = self._delete_submitted_rows_in_tx(db, old_rows, protected_ids=protected)
            evicted_all.extend(old_evicted)
            if evict_to_fit_bytes is not None or evict_to_fit_files is not None:
                count, size = db.execute('SELECT COUNT(*),COALESCE(SUM(size),0) FROM artifacts').fetchone()
                need_files = (evict_to_fit_files is not None and count + evict_to_fit_files > self.quota_files)
                need_bytes = (evict_to_fit_bytes is not None and size + evict_to_fit_bytes > self.quota_bytes)
                if need_files or need_bytes:
                    cand_rows = db.execute(
                        'SELECT id, size FROM artifacts WHERE profile=? AND lifecycle=? ORDER BY created_at ASC',
                        (self.store.profile, 'submitted'),
                    ).fetchall()
                    for row in cand_rows:
                        if (evict_to_fit_files is None or count + evict_to_fit_files <= self.quota_files) and (
                            evict_to_fit_bytes is None or size + evict_to_fit_bytes <= self.quota_bytes
                        ):
                            break
                        ev_ids, ev_bytes = self._delete_submitted_rows_in_tx(db, [row], protected_ids=protected)
                        if ev_ids:
                            evicted_all.extend(ev_ids)
                            count -= len(ev_ids)
                            size -= ev_bytes
        self._unlink_evicted_ids(evicted_all)
        return len(evicted_all)

    def put(self, device, session, mime, data, authorize):
        self.cleanup()
        identity = str(uuid.uuid4())
        path = self.root / identity
        sha, now = hashlib.sha256(data).hexdigest(), time.time()
        # 1. Verify authorization and plan quota BEFORE any disk write or file deletion.
        authorize()
        protected_pre = set(self.protected_ids_provider()) if self.protected_ids_provider is not None else set()
        with self.store.lock:
            pre_count, pre_size = self.store.db.execute(
                'SELECT COUNT(*),COALESCE(SUM(size),0) FROM artifacts'
            ).fetchone()
            _planned, post_count, post_size = self._plan_quota_evictions(
                self.store.db, pre_count, pre_size, len(data), protected_pre,
            )
        if post_count >= self.quota_files or post_size + len(data) > self.quota_bytes:
            raise HTTPException(507, 'bridge staging quota exceeded')

        # 2. Write and fsync the new blob first; existing blobs remain untouched if this fails.
        evicted_ids: list[str] = []
        try:
            with path.open('xb') as stream:
                stream.write(b'HMB1' + protect(data))
                stream.flush()
                import os
                os.fsync(stream.fileno())
            # 3. Atomically re-check authorization, evict DB rows if needed, and insert new artifact.
            with self.store.transaction() as db:
                authorize()
                count, size = db.execute('SELECT COUNT(*),COALESCE(SUM(size),0) '
                                        'FROM artifacts').fetchone()
                if count >= self.quota_files or size + len(data) > self.quota_bytes:
                    protected = set(self.protected_ids_provider()) if self.protected_ids_provider is not None else set()
                    planned_rows, final_count, final_size = self._plan_quota_evictions(
                        db, count, size, len(data), protected,
                    )
                    if final_count >= self.quota_files or final_size + len(data) > self.quota_bytes:
                        raise HTTPException(507, 'bridge staging quota exceeded')
                    if planned_rows:
                        evicted_ids, _ = self._delete_submitted_rows_in_tx(db, planned_rows, protected_ids=protected)
                db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?,?)',
                    (identity, self.store.profile, device, session, sha, len(data), mime,
                     now, 'staged'))
        except BaseException:
            with suppress(OSError):
                path.unlink(missing_ok=True)
            raise
        # 4. Unlink evicted blobs ONLY after SQLite transaction committed.
        self._unlink_evicted_ids(evicted_ids)
        return {'artifact_id': identity, 'sha256': sha, 'size': len(data), 'mime': mime,
                'status': 'staged', 'hermes_accepted': False, 'expires_at': now+self.ttl}

    def row(self, identity, device):
        with self.store.lock:
            row = self.store.db.execute('SELECT * FROM artifacts WHERE id=? AND profile=? '
                'AND device=?', (identity, self.store.profile, device)).fetchone()
        if not row or (row['lifecycle'] == 'staged' and row['created_at']+self.ttl <= time.time()):
            raise HTTPException(404, 'artifact unavailable')
        if not UUID_NAME.fullmatch(identity):
            raise HTTPException(404, 'artifact unavailable')
        return row

    def read(self, identity, device):
        row = self.row(identity, device)
        path = self.root / identity
        if path.is_symlink() or path.resolve().parent != self.root:
            raise HTTPException(409, 'artifact integrity failure')
        try:
            if path.stat().st_size > 10*1024*1024+65536:
                raise HTTPException(409, 'artifact integrity failure')
            encrypted = path.read_bytes()
            if not encrypted.startswith(b'HMB1'):
                raise HTTPException(409, 'artifact integrity failure')
            data = protect(encrypted[4:], decrypt=True)
        except OSError:
            raise HTTPException(409, 'artifact integrity failure') from None
        if len(data) != row['size'] or hashlib.sha256(data).hexdigest() != row['sha256']:
            raise HTTPException(409, 'artifact integrity failure')
        return row, data

    def delete(self, identity, device, authorize):
        with self.store.transaction() as db:
            authorize()
            row = self.row(identity, device)
            if row['lifecycle'] != 'staged':
                raise HTTPException(409, 'submitted material requires canonical retention review')
            (self.root / identity).unlink(missing_ok=True)
            db.execute('DELETE FROM artifacts WHERE id=? AND profile=? AND device=?',
                       (identity, self.store.profile, device))
        return {'deleted': identity}
