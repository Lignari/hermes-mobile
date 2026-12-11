"""Backup resources are released deterministically, not by cyclic GC."""
import sqlite3
from contextlib import closing

import pytest

from hermes_mobile_bridge.store import Store


@pytest.mark.parametrize('copy_fails', [False, True], ids=['success', 'copy-error'])
def test_backup_closes_destination_on_every_exit(tmp_path, monkeypatch, copy_fails):
    real_connect = sqlite3.connect
    destinations = []

    class ObservedSource(sqlite3.Connection):
        def backup(self, target, *args, **kwargs):
            destinations.append(target)
            if copy_fails:
                raise sqlite3.OperationalError('synthetic backup failure')
            return super().backup(target, *args, **kwargs)

    def connect(*args, **kwargs):
        return real_connect(*args, factory=ObservedSource, **kwargs)

    source = None
    destination_path = tmp_path / 'backup.db'
    try:
        with monkeypatch.context() as patch:
            patch.setattr('hermes_mobile_bridge.store.sqlite3.connect', connect)
            source = Store(tmp_path / 'source.db')
            source.invite()
            if copy_fails:
                with pytest.raises(sqlite3.OperationalError, match='synthetic backup failure'):
                    source.backup(destination_path)
            else:
                source.backup(destination_path)
        assert len(destinations) == 1
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            destinations[0].execute('SELECT 1')
        # Releasing the destination must not also close the canonical source.
        assert source.db.execute('SELECT COUNT(*) FROM invites').fetchone()[0] == 1
        if not copy_fails:
            with closing(real_connect(destination_path)) as restored:
                assert restored.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
                assert restored.execute('SELECT COUNT(*) FROM invites').fetchone()[0] == 1
    finally:
        for destination in destinations:
            destination.close()
        if source is not None:
            source.close()


def test_r14_10_cli_backup_does_not_migrate_v5_database(tmp_path):
    """R14-10: CLI backup must copy a v5 database read-only without upgrading user_version to 6."""
    from hermes_mobile_bridge import cli

    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    db_path = data_dir / 'metadata.sqlite3'
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute('CREATE TABLE legacy_marker(id INTEGER PRIMARY KEY)')
        conn.execute('INSERT INTO legacy_marker VALUES (42)')
        conn.execute('PRAGMA user_version = 5')
        conn.commit()

    # Refusing an existing destination must not migrate the source DB either
    existing_dest = tmp_path / 'already.db'
    existing_dest.write_bytes(b'x')
    with pytest.raises(SystemExit):
        cli.main(['--data-dir', str(data_dir), 'backup', str(existing_dest)])
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 5

    # Valid destination gets an exact v5 backup while source remains v5
    dest = tmp_path / 'backup-v5.db'
    assert cli.main(['--data-dir', str(data_dir), 'backup', str(dest)]) == 0
    with closing(sqlite3.connect(db_path)) as src_conn:
        assert src_conn.execute('PRAGMA user_version').fetchone()[0] == 5
    with closing(sqlite3.connect(dest)) as dst_conn:
        assert dst_conn.execute('PRAGMA user_version').fetchone()[0] == 5
        assert dst_conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert dst_conn.execute('SELECT id FROM legacy_marker').fetchone()[0] == 42
