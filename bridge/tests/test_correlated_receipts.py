import pytest
from test_hermes_adapter import owner, run


def native(**changes):
    return {'admission_id': 'a:exact', 'ref': {'session_id': 's:original'},
            'status': 'terminal', 'outcome': 'completed', 'execution_generation': 7,
            'authority_epoch': 9, 'result': {'final_response': 'Final answer'}, **changes}


def test_exact_receipt_real_socket_projects_no_history():
    async def case():
        async with owner(overrides={'prompt.receipt': native(messages=['private'])}) as (b, calls):
            result = await b.receipt('s:original', 'a:exact')
            assert result['final_response'] == 'Final answer'
            assert 'messages' not in result and 'result' not in result
            req = next(c for c in calls if c['method'] == 'prompt.receipt')
            assert req['params'] == {'session_id': 's:original', 'admission_id': 'a:exact',
                                     'include_result': True, 'profile': 'my-profile'}
            assert not any(c['method'] == 'prompt.submit' for c in calls)
    run(case())


@pytest.mark.parametrize('changes', [
    {'admission_id': 'other'}, {'ref': {'session_id': 'other'}}, {'status': 'accepted'},
    {'execution_generation': False}, {'authority_epoch': False},
])
def test_receipt_rejects_mismatched_or_malformed_native(changes):
    from hermes_mobile_bridge.hermes_adapter import BackendUnavailable
    async def case():
        async with owner(overrides={'prompt.receipt': native(**changes)}) as (b, _):
            with pytest.raises(BackendUnavailable):
                await b.receipt('s:original', 'a:exact')
    run(case())


@pytest.mark.parametrize('changes', [
    {'status': 'queued'}, {'status': 'started'}, {'status': 'unknown'},
    {'outcome': 'failed'}, {'outcome': 'interrupted'}, {'outcome': None},
    {'result': {'final_response': ' '}}, {'result': {'final_response': 3}},
    *[{'result': {'final_response': 'unsafe', key: value}}
      for key, value in [('failed', True), ('interrupted', True), ('error', 'failure'),
                         ('completed', False)]],
])
def test_receipt_never_projects_unproven_final(changes):
    async def case():
        async with owner(overrides={'prompt.receipt': native(**changes)}) as (b, _):
            result = await b.receipt('s:original', 'a:exact')
            assert 'final_response' not in result
    run(case())
