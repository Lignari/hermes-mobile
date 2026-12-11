import asyncio
import socket
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from test_api import SyntheticBackend

from hermes_mobile_bridge.api import create_app
from hermes_mobile_bridge.store import Store


def certificate(tmp_path, san_names=None):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName(san_names or [
                x509.IPAddress(ip_address('127.0.0.1')), x509.DNSName('localhost')]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    certfile, keyfile = tmp_path / 'test-cert.pem', tmp_path / 'test-key.pem'
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    return certfile, keyfile


@pytest.fixture(params=['http', 'https'])
def server(request, tmp_path):
    store = Store(tmp_path / 'metadata.db')
    backend = SyntheticBackend()
    tls = request.param == 'https'
    app = create_app(store, backend, tmp_path / 'files', allow_loopback_http=not tls)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    certfile, keyfile = certificate(tmp_path)
    config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='critical',
                            access_log=False, proxy_headers=False,
                            ssl_certfile=str(certfile) if tls else None,
                            ssl_keyfile=str(keyfile) if tls else None)
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=lambda: asyncio.run(instance.serve(sockets=[sock])), daemon=True)
    thread.start()
    deadline = time.monotonic()+10
    while not instance.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert instance.started
    context = ssl.create_default_context(cafile=str(certfile)) if tls else True
    client = httpx.Client(base_url=f'{request.param}://127.0.0.1:{port}', verify=context,
                          trust_env=False, timeout=5)
    yield client, store, backend, tmp_path, f'{request.param}://127.0.0.1:{port}'
    client.close()
    instance.should_exit = True
    thread.join(10)
    sock.close()
    store.close()
    assert not thread.is_alive()


def pair(client, store):
    invite = store.invite()
    result = client.post('/mobile/v1/pairings', json={'pair_token': invite, 'device_name': 'test'})
    assert result.status_code == 200
    identity = result.json()['pairing_id']
    path = f'/mobile/v1/pairings/{identity}'
    assert client.get(path, params={'pair_token': invite}).json()['status'] == 'pending'
    store.approve_pairing(identity)
    token = client.get(path, params={'pair_token': invite}).json()['access_token']
    client.headers['Authorization'] = 'Bearer '+token
    return identity


def test_real_socket_pair_submit_upload_integrity_revoke(server):
    client, store, backend, tmp, _ = server
    assert client.get('/mobile/v1/sessions').status_code == 401
    identity = pair(client, store)
    body = {'submission_id': 'socket1', 'text': 'real socket test', 'attachments': []}
    path = '/mobile/v1/sessions/s1/submissions'
    assert client.post(path, json=body).json()['source'] == 'hermes'
    assert client.post(path, json=body).json()['admission_id'] == 'a1'
    assert backend.calls == ['socket1']
    data = (
        b'\x89PNG\r\n\x1a\n'
        + b'\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00'
        + b'synthetic-test-file'
    )
    uploaded = client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                           files={'file': ('../../escape.png', data, 'image/png')})
    assert uploaded.status_code == 200
    ref = uploaded.json()['artifact_id']
    assert uploaded.json()['hermes_accepted'] is False
    stored = (tmp / 'files' / ref).read_bytes()
    assert b'synthetic-test-file' not in stored
    assert not stored.startswith(b'\x89PNG')
    assert client.get('/mobile/v1/artifacts/'+ref).content == data
    (tmp / 'files' / ref).write_bytes(b'tampered')
    assert client.get('/mobile/v1/artifacts/'+ref).status_code == 409
    assert client.get('/mobile/v1/artifacts/unknown').status_code == 404
    assert client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                       files={'file': ('x.png', b'executable', 'image/png')}).status_code == 415
    assert client.post('/mobile/v1/uploads', data={'session_id': 's1'},
                       files={'file': ('x.wav', b'RIFF', 'audio/wav')}).status_code == 415
    store.revoke(identity)
    assert client.get('/mobile/v1/sessions').status_code == 401


def test_socket_tls_negative_untrusted_certificate(server):
    client, _, _, _, url = server
    if url.startswith('https:'):
        with pytest.raises(httpx.ConnectError):
            httpx.get(url+'/mobile/v1/health', trust_env=False, timeout=5)
    else:
        assert client.get('/mobile/v1/health').status_code == 200


def test_production_http_and_forwarded_proto_fail_closed(tmp_path):
    from fastapi.testclient import TestClient
    store = Store(tmp_path/'metadata.db')
    with TestClient(create_app(store, SyntheticBackend(), tmp_path/'files'),
                    base_url='http://127.0.0.1') as client:
        assert client.get('/mobile/v1/health', headers={'X-Forwarded-Proto': 'https'}).status_code == 426
    store.close()
