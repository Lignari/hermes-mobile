# ruff: noqa: F811 -- imported pytest fixture
from test_api import setup  # noqa: F401


def test_mobile_capabilities_describe_protocol_support_not_unproven_acl(setup):
    client, _, backend, _ = setup
    async def description():
        return {'configured': True, 'connected': True, 'session_authority': True,
                'canonical_capabilities': ['durable-admission-v1'], 'attachments': False}
    async def create(title):
        raise AssertionError('Capability read must not create a session')
    backend.capabilities = description
    backend.create_session = create
    caps = client.get('/mobile/v1/capabilities').json()
    assert caps['sessions'] is True
    assert caps['submissions'] is True
    assert caps['decisions'] is True
    assert caps['files'] is False
    assert caps['permissions_verified'] is False
    assert caps['capability_semantics'] == 'implemented_protocol_methods_not_acl'


def test_disconnected_authority_never_advertises_mutating_support(setup):
    client, _, backend, _ = setup
    async def disconnected():
        return {'configured': True, 'connected': False, 'session_authority': False,
                'submissions': True, 'sessions': True, 'decisions': True}
    backend.capabilities = disconnected
    caps = client.get('/mobile/v1/capabilities').json()
    assert caps['sessions'] is False
    assert caps['submissions'] is False
    assert caps['decisions'] is False
