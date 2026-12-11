"""Two approved devices, real SQLite Store and Windows DPAPI; no live state."""
import pytest

from hermes_mobile_bridge.secrets import protect
from hermes_mobile_bridge.store import Store, digest


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / 'devices.db')
    try:
        yield instance
    finally:
        instance.close()


def pair(store, name):
    invitation = store.invite()
    identity = store.request_pairing(invitation, name)
    store.approve_pairing(identity)
    return identity, store.poll_pairing(identity, invitation)


def row(store, identity):
    return dict(store.db.execute('SELECT * FROM devices WHERE id=?', (identity,)).fetchone())


def unchanged(before, after):
    # Keep credential material out of assertion diagnostics, even on failure.
    return all(before[key] == after[key] for key in before)


def test_new_approval_keeps_existing_device_and_distinct_credentials(store):
    phone, first = pair(store, 'synthetic-Phone-1')
    with store.transaction() as db:
        db.execute('UPDATE devices SET push=? WHERE id=?',
                   (protect(b'synthetic-phone-push'), phone))
    before = row(store, phone)
    emulator, second = pair(store, 'synthetic-new-emulator')
    assert store.authenticate(first['access_token']) == phone
    assert store.authenticate(second['access_token']) == emulator
    assert all(first[key] != second[key] for key in ('access_token', 'refresh_token'))
    assert phone != emulator
    assert unchanged(before, row(store, phone))


def test_new_approval_preserves_other_unpolled_bundle(store):
    invitation = store.invite()
    phone = store.request_pairing(invitation, 'synthetic-Phone-1')
    store.approve_pairing(phone)
    before = row(store, phone)
    emulator, second = pair(store, 'synthetic-new-emulator')
    assert unchanged(before, row(store, phone))
    first = store.poll_pairing(phone, invitation)
    assert all(key in first for key in ('access_token', 'refresh_token'))
    assert store.authenticate(first['access_token']) == phone
    assert store.authenticate(second['access_token']) == emulator
    assert 'access_token' not in store.poll_pairing(phone, invitation)
    assert 'refresh_token' not in store.poll_pairing(phone, invitation)


@pytest.mark.parametrize('selected', [0, 1], ids=['phone', 'emulator'])
def test_refresh_rotates_only_selected_device(store, selected):
    devices = [pair(store, 'synthetic-Phone-1'), pair(store, 'synthetic-new-emulator')]
    identity, initial = devices[selected]
    peer, peer_bundle = devices[1 - selected]
    before = row(store, peer)
    with store.transaction() as db:
        db.execute('UPDATE devices SET token_expires=0 WHERE id=?', (identity,))
    rotated = store.refresh(initial['refresh_token'])
    assert store.authenticate(rotated['access_token']) == identity
    assert all(rotated[key] != initial[key] for key in ('access_token', 'refresh_token'))
    with pytest.raises(PermissionError):
        store.authenticate(initial['access_token'])
    with pytest.raises(PermissionError):
        store.refresh(initial['refresh_token'])
    assert unchanged(before, row(store, peer))
    assert store.authenticate(peer_bundle['access_token']) == peer
    peer_rotated = store.refresh(peer_bundle['refresh_token'])
    assert store.authenticate(peer_rotated['access_token']) == peer


@pytest.mark.parametrize('selected', [0, 1], ids=['phone', 'emulator'])
def test_revoke_only_selected_device_and_never_reapprove_revoked(store, selected):
    devices = [pair(store, 'synthetic-Phone-1'), pair(store, 'synthetic-new-emulator')]
    identity, initial = devices[selected]
    peer, peer_bundle = devices[1 - selected]
    before = row(store, peer)
    store.revoke(identity)
    with pytest.raises(PermissionError):
        store.authenticate(initial['access_token'])
    with pytest.raises(PermissionError):
        store.refresh(initial['refresh_token'])
    with pytest.raises(PermissionError):
        store.approve_pairing(identity)
    revoked = row(store, identity)
    assert revoked['status'] == 'revoked'
    assert all(revoked[key] is None for key in ('protected_token', 'push', 'refresh_hash'))
    assert unchanged(before, row(store, peer))
    assert store.authenticate(peer_bundle['access_token']) == peer
    assert store.authenticate(store.refresh(peer_bundle['refresh_token'])['access_token']) == peer


def test_invalid_consumed_invitation_and_wrong_poll_secret_are_rejected(store):
    with pytest.raises(PermissionError):
        store.request_pairing('invalid-invitation', 'synthetic')
    invitation = store.invite()
    identity = store.request_pairing(invitation, 'synthetic-Phone-1')
    with pytest.raises(PermissionError):
        store.request_pairing(invitation, 'invite-replay')
    store.approve_pairing(identity)
    with pytest.raises(PermissionError):
        store.poll_pairing(identity, 'incorrect-invitation')
    bundle = store.poll_pairing(identity, invitation)
    assert store.authenticate(bundle['access_token']) == identity
    before = row(store, identity)
    with pytest.raises(PermissionError):
        store.approve_pairing(identity)
    with pytest.raises(PermissionError):
        store.approve_pairing('unknown-device')
    assert unchanged(before, row(store, identity))


@pytest.mark.parametrize('stage', ['invitation', 'approval', 'poll', 'refresh'])
def test_expiry_checks_remain_fail_closed_without_affecting_peer(store, stage):
    peer, peer_bundle = pair(store, 'synthetic-Phone-1')
    before = row(store, peer)
    invitation = store.invite()
    if stage == 'invitation':
        with store.transaction() as db:
            db.execute('UPDATE invites SET expires=0 WHERE hash=?', (digest(invitation),))
        with pytest.raises(PermissionError):
            store.request_pairing(invitation, 'expired-invitation')
    else:
        identity = store.request_pairing(invitation, 'synthetic-new-emulator')
        if stage in {'poll', 'refresh'}:
            store.approve_pairing(identity)
        bundle = store.poll_pairing(identity, invitation) if stage == 'refresh' else None
        with store.transaction() as db:
            field = 'refresh_expires' if stage == 'refresh' else 'expires'
            db.execute(f'UPDATE devices SET {field}=0 WHERE id=?', (identity,))
        with pytest.raises(PermissionError):
            if stage == 'approval':
                store.approve_pairing(identity)
            elif stage == 'poll':
                store.poll_pairing(identity, invitation)
            else:
                store.refresh(bundle['refresh_token'])
    assert unchanged(before, row(store, peer))
    assert store.authenticate(peer_bundle['access_token']) == peer


def test_pairing_operations_are_profile_scoped(store, tmp_path):
    peer, peer_bundle = pair(store, 'synthetic-Phone-1')
    invitation = store.invite()
    pending = store.request_pairing(invitation, 'synthetic-new-emulator')
    before = row(store, peer)
    other = Store(tmp_path / 'devices.db', profile='other')
    try:
        with pytest.raises(PermissionError):
            other.request_pairing(store.invite(), 'foreign-invitation')
        with pytest.raises(PermissionError):
            other.approve_pairing(pending)
        with pytest.raises(PermissionError):
            other.poll_pairing(pending, invitation)
        with pytest.raises(PermissionError):
            other.authenticate(peer_bundle['access_token'])
        with pytest.raises(PermissionError):
            other.refresh(peer_bundle['refresh_token'])
        with pytest.raises(KeyError):
            other.revoke(peer)
        assert unchanged(before, row(store, peer))
        assert store.authenticate(peer_bundle['access_token']) == peer
        store.approve_pairing(pending)
        emulator = store.poll_pairing(pending, invitation)
        assert store.authenticate(emulator['access_token']) == pending
        assert store.authenticate(peer_bundle['access_token']) == peer
    finally:
        other.close()
