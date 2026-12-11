from contextlib import closing

import pytest

from hermes_mobile_bridge.store import Store


def test_pairing_requires_pc_confirmation_and_revocation(tmp_path):
    from hermes_mobile_bridge.store import Store
    s = Store(tmp_path / 'mobile.db')
    invite = s.invite()
    pair = s.request_pairing(invite, 'phone')
    assert s.poll_pairing(pair, invite)['status'] == 'pending'
    s.approve_pairing(pair)
    token = s.poll_pairing(pair, invite)['access_token']
    assert s.authenticate(token)
    assert 'access_token' not in s.poll_pairing(pair, invite)
    s.revoke(pair)
    with pytest.raises(PermissionError):
        s.authenticate(token)
    s.close()


def test_token_expiry_and_new_approval_preserves_old_phone(tmp_path):
    s = Store(tmp_path/'expiry.db')
    invitation = s.invite()
    identity = s.request_pairing(invitation, 'old phone')
    s.approve_pairing(identity)
    token = s.poll_pairing(identity, invitation)['access_token']
    with s.transaction() as db:
        db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (identity,))
    with pytest.raises(PermissionError):
        s.authenticate(token)
    with s.transaction() as db:
        db.execute('UPDATE devices SET token_expires=99999999999 WHERE id=?', (identity,))
    invitation2 = s.invite()
    identity2 = s.request_pairing(invitation2, 'replacement phone')
    s.approve_pairing(identity2)
    assert s.authenticate(token) == identity
    token2 = s.poll_pairing(identity2, invitation2)['access_token']
    assert s.authenticate(token2) == identity2
    s.revoke(identity)
    with pytest.raises(PermissionError):
        s.authenticate(token)
    assert s.authenticate(token2) == identity2
    s.close()


def test_refresh_rotates_tokens_without_reexecuting_any_task(tmp_path):
    s = Store(tmp_path / 'refresh.db')
    invite = s.invite()
    identity = s.request_pairing(invite, 'phone')
    s.approve_pairing(identity)
    initial = s.poll_pairing(identity, invite)
    old_refresh = initial['refresh_token']
    with s.transaction() as db:
        db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (identity,))
    rotated = s.refresh(old_refresh)
    assert rotated['expires_in'] == 900
    assert rotated['refresh_token'] != old_refresh
    assert s.authenticate(rotated['access_token']) == identity
    with pytest.raises(PermissionError):
        s.authenticate(initial['access_token'])
    with pytest.raises(PermissionError):
        s.refresh(old_refresh)
    s.revoke(identity)
    with pytest.raises(PermissionError):
        s.refresh(rotated['refresh_token'])
    s.close()


def test_unknown_schema_fails_closed(tmp_path):
    import sqlite3
    path = tmp_path/'unknown.db'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA user_version=99')
    with pytest.raises(RuntimeError):
        Store(path)
