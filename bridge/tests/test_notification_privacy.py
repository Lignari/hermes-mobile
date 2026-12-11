"""Direct Tailscale notification contract; synthetic values, no third-party services."""
import json

import pytest
from starlette.websockets import WebSocketDisconnect
from test_api import setup  # noqa: F401

from hermes_mobile_bridge.notifications import (
    DirectNotificationHub,
    dispatch_events,
    make_wake_payload,
)

STREAM = 'wss://testserver/mobile/v1/notifications/stream'


def _auth(client):
    return {'Authorization': client.headers['Authorization']}


@pytest.mark.parametrize('event', ['approval', 'input', 'completed', 'failed', 'unknown'])
@pytest.mark.parametrize('request_ref', [None, 'a' * 64])
def test_wake_payload_allows_only_constant_marker_and_optional_opaque_reference(event, request_ref):
    data = make_wake_payload(event, request_ref=request_ref)
    assert data == ({'wake': '1'} if request_ref is None else {'wake': '1', 'request_ref': request_ref})
    # Allowlist rather than a denylist of known content fields: future fields fail closed.
    assert not ({'event', 'notification', 'title', 'body', 'text', 'content', 'session_id',
                 'prompt_id', 'execution_generation', 'actions'} & set(data))


@pytest.mark.parametrize('event', ['', 'Approval', 'wake', 'SYNTHETIC_PRIVATE_TEXT', None])
def test_wake_keeps_local_event_enum_validation(event):
    with pytest.raises(ValueError, match='unsupported push event'):
        make_wake_payload(event)


@pytest.mark.parametrize('request_ref', [
    '', 'a' * 63, 'a' * 65, 'A' * 64, 'g' * 64, 'a' * 64 + '\n', 'SYNTHETIC_PRIVATE_TEXT', 1, [], {},
])
def test_wake_rejects_nonopaque_request_reference(request_ref):
    with pytest.raises(ValueError, match='invalid opaque request reference'):
        make_wake_payload('approval', request_ref=request_ref)


@pytest.mark.parametrize('event', ['approval', 'input', 'completed', 'failed', 'unknown'])
@pytest.mark.parametrize('request_ref', [None, 'b' * 64])
def test_dispatch_dedups_locally_and_never_exports_content(setup, event, request_ref):  # noqa: F811
    client, store, _, _ = setup

    class RecordingHub(DirectNotificationHub):
        def __init__(self):
            super().__init__()
            self.calls = []

        def publish(self, device_id, event, request_ref=None, *, kind=None):
            self.calls.append((event, request_ref, kind))
            return super().publish(device_id, event, request_ref, kind=kind)

    hub = RecordingHub()
    pending = {'session_id': 's1', 'identity': 'synthetic-identity', 'event': event,
               'content': 'SYNTHETIC_PRIVATE_TEXT', 'title': 'SYNTHETIC_PRIVATE_TITLE',
               'actions': ['once', 'deny']}
    if request_ref is not None:
        pending['request_ref'] = request_ref
    assert dispatch_events(store, hub, [pending, pending]) == 1
    assert dispatch_events(store, hub, [pending]) == 0
    assert hub.calls == [(event, request_ref, event)]
    assert 'SYNTHETIC_PRIVATE' not in json.dumps(hub.calls)
    rows = store.db.execute('SELECT * FROM push_events').fetchall()
    assert len(rows) == 1 and rows[0]['event'] == event


def test_stream_replays_backlog_then_delivers_live(setup):  # noqa: F811
    client, _store, _, device = setup
    hub = client.app.state.notification_hub
    first = hub.publish(device, 'approval', 'a' * 64, kind='approval')
    with client.websocket_connect(STREAM + '?since=0', headers=_auth(client)) as ws:
        assert json.loads(ws.receive_text()) == {
            'wake': '1', 'request_ref': 'a' * 64, 'kind': 'approval', 'seq': first['seq']}
        second = hub.publish(device, 'completed', kind='completed')
        live = json.loads(ws.receive_text())
        assert live == {'wake': '1', 'kind': 'completed', 'seq': second['seq']}
    # The cursor skips what the phone already showed.
    with client.websocket_connect(STREAM + f"?since={second['seq']}", headers=_auth(client)) as ws:
        hub.publish(device, 'failed', kind='failed')
        assert json.loads(ws.receive_text())['kind'] == 'failed'


@pytest.mark.parametrize('extra, code', [
    ({'Origin': 'https://evil.example'}, 4403),
    ({'X-Hermes-Profile-Ref': 'prof_other'}, 4403),
])
def test_stream_refuses_browser_origin_and_profile_header(setup, extra, code):  # noqa: F811
    client, *_ = setup
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(STREAM, headers={**_auth(client), **extra}):
            pass
    assert exc.value.code == code


@pytest.mark.parametrize('headers', [None, {'Authorization': 'Bearer ' + 'x' * 40}, {'Authorization': 'Basic abc'}])
def test_stream_requires_a_valid_bearer(setup, headers):  # noqa: F811
    client, *_ = setup
    if headers is None:  # the test client would otherwise inherit its default bearer
        client.headers.pop('Authorization', None)
        headers = {}
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(STREAM, headers=headers):
            pass
    assert exc.value.code == 4401


@pytest.mark.parametrize('since', ['-1', 'abc', '1' * 17, '9999999999999999'])
def test_stream_rejects_bad_cursor(setup, since):  # noqa: F811
    client, *_ = setup
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(STREAM + '?since=' + since, headers=_auth(client)):
            pass
    assert exc.value.code == 4400


def test_stream_isolates_devices(setup):  # noqa: F811
    client, store, _, device_a = setup
    invite = store.invite()
    device_b = store.request_pairing(invite, 'other phone')
    store.approve_pairing(device_b)
    token_b = store.poll_pairing(device_b, invite)['access_token']
    hub = client.app.state.notification_hub
    hub.publish(device_a, 'approval', 'a' * 64, kind='approval')
    hub.publish(device_b, 'failed', kind='failed')
    with client.websocket_connect(STREAM, headers={'Authorization': 'Bearer ' + token_b}) as ws:
        frame = json.loads(ws.receive_text())
        assert frame['kind'] == 'failed' and 'request_ref' not in frame


def test_stream_closes_after_revocation(setup):  # noqa: F811
    client, store, _, device = setup
    hub = client.app.state.notification_hub
    with client.websocket_connect(STREAM, headers=_auth(client)) as ws:
        store.revoke(device)
        hub.publish(device, 'test', kind='test')
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 4401


def test_stream_keeps_at_most_two_connections_per_device(setup):  # noqa: F811
    client, _store, _, _ = setup
    with client.websocket_connect(STREAM, headers=_auth(client)) as first:
        with client.websocket_connect(STREAM, headers=_auth(client)):
            with client.websocket_connect(STREAM, headers=_auth(client)):
                with pytest.raises(WebSocketDisconnect) as exc:
                    first.receive_text()
                assert exc.value.code == 4409


def test_push_test_delivers_live_over_the_stream(setup):  # noqa: F811
    client, *_ = setup
    quiet = client.post('/mobile/v1/push-test')
    assert quiet.status_code == 200 and quiet.json()['delivered_live'] is False
    with client.websocket_connect(STREAM + '?since=999999999999999', headers=_auth(client)) as ws:
        sent = client.post('/mobile/v1/push-test')
        assert sent.status_code == 200 and sent.json() == {
            'sent': True, 'transport': 'direct_ws', 'delivered_live': True}
        assert json.loads(ws.receive_text())['kind'] == 'test'


def test_capabilities_report_direct_transport(setup):  # noqa: F811
    client, *_ = setup
    caps = client.get('/mobile/v1/capabilities').json()
    assert caps['push_configured'] is True and caps['push_transport'] == 'direct_ws'
