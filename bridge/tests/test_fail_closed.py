import pytest
from fastapi.testclient import TestClient
from test_api import SyntheticBackend, setup  # noqa: F401

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store

# ruff: noqa: F811 -- imported pytest fixture


def test_unconfigured_release_backend_is_explicitly_unavailable(tmp_path):
    s = Store(tmp_path/'metadata.db')
    invitation = s.invite()
    identity = s.request_pairing(invitation, 'test')
    s.approve_pairing(identity)
    token = s.poll_pairing(identity, invitation)['access_token']
    with TestClient(create_app(s, files_root=tmp_path/'files', allow_loopback_http=True),
                    base_url='http://127.0.0.1', headers={'Authorization': 'Bearer '+token}) as c:
        health = c.get('/mobile/v1/health').json()
        assert health['configured'] is False
        assert health['connected'] is False
        caps = c.get('/mobile/v1/capabilities').json()
        assert caps['session_authority'] is False
        assert caps['attachments'] is False
        assert caps['push_configured'] is True and caps['push_transport'] == 'direct_ws'
        assert c.get('/mobile/v1/sessions').status_code == 503
        assert c.get('/mobile/v1/requests').status_code == 503
    s.close()


def test_request_size_and_sensitive_pending_denied(setup):
    c, _, backend, _ = setup
    response = c.post('/mobile/v1/sessions/s1/submissions', content=b'x'*65537,
                      headers={'Content-Type': 'application/json'})
    assert response.status_code == 413
    assert backend.calls == []
    async def pending(_):
        return [{'prompt_id': 'sensitive', 'execution_generation': 7,
                 'kind': 'secret', 'choices': ['once']}]
    backend.pending = pending
    response = c.post('/mobile/v1/requests/sensitive/decisions',
                      json={'session_id': 's1', 'execution_generation': 7, 'choice': 'once'})
    assert response.status_code == 403
    assert backend.calls == []


def test_oversize_and_unauthorized_uploads(setup):
    c, _, _, _ = setup
    response = c.post('/mobile/v1/uploads', data={'session_id': 's1'}, files={
        'file': ('big.png', b'\x89PNG\r\n\x1a\n' + b'x'*(10*1024*1024), 'image/png')})
    assert response.status_code == 413
    c.headers.clear()
    assert c.post('/mobile/v1/uploads', content=b'x'*100).status_code == 401


def test_upload_never_spools_plaintext_to_disk(setup, monkeypatch):
    import starlette.formparsers as parsers
    client, _, _, _ = setup
    original = parsers.SpooledTemporaryFile
    def only_memory(*args, **kwargs):
        file = original(*args, **kwargs)
        def refuse_rollover():
            raise AssertionError('plaintext multipart spill to disk')
        file.rollover = refuse_rollover
        return file
    monkeypatch.setattr(parsers, 'SpooledTemporaryFile', only_memory)
    payload = b'%PDF-1.7\n' + b'x' * (2*1024*1024)
    result = client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                         files={'file': ('memory.pdf', payload, 'application/pdf')})
    assert result.status_code == 200
    assert client.get('/mobile/v1/artifacts/' + result.json()['artifact_id']).content == payload


def test_expired_invitation_and_poll_cannot_exfiltrate(tmp_path):
    s = Store(tmp_path/'metadata.db')
    invitation = s.invite()
    identity = s.request_pairing(invitation, 'phone')
    s.approve_pairing(identity)
    with pytest.raises(PermissionError):
        s.poll_pairing(identity, 'wrong invitation')
    with s.transaction() as db:
        db.execute('UPDATE devices SET expires=0')
    with pytest.raises(PermissionError):
        s.poll_pairing(identity, invitation)
    s.close()


def test_artifact_registration_does_not_allow_cross_device(setup):
    c, s, _, _ = setup
    payload = b'%PDF-1.7 synthetic'
    r = c.post('/mobile/v1/uploads', data={'session_id': 's1'},
               files={'file': ('test.pdf', payload, 'application/pdf')})
    assert r.status_code == 200
    ref = r.json()['artifact_id']
    invitation = s.invite()
    identity = s.request_pairing(invitation, 'another phone')
    s.approve_pairing(identity)
    token = s.poll_pairing(identity, invitation)['access_token']
    c.headers['Authorization'] = 'Bearer '+token
    assert c.get('/mobile/v1/artifacts/'+ref).status_code == 404
    assert c.post('/mobile/v1/sessions/s1/submissions', json={
        'submission_id': 'cross-device', 'text': 'fixture', 'attachments': [ref]}).status_code == 404


def test_tls_validation_missing_wrong_bind_and_expired(tmp_path):
    from test_sockets import certificate

    from hermes_mobile_bridge.cli import validate_server
    cert, key = certificate(tmp_path)
    config = {'cert': str(cert), 'key': str(key)}
    for host in ('0.0.0.0', '127.0.0.1', '192.168.0.1', '::'):
        with pytest.raises(ValueError):
            validate_server(host, config)
    with pytest.raises(ValueError):
        validate_server('100.64.0.1', {'cert': '', 'key': ''})
    with pytest.raises(ValueError):
        validate_server('100.64.0.1', config)  # certificate lacks tailnet IP SAN
