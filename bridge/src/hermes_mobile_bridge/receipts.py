"""Allowlisted canonical receipts; conversation results are never persistence data."""


def _final_witness(value):
    if not isinstance(value, dict):
        return None
    row = value.get("final_assistant_row_id")
    return {"final_assistant_row_id": row} if type(row) is int and 0 < row <= 9007199254740991 else None


def project_native(raw, session_id, admission_id=None):
    if not isinstance(raw, dict):
        raise ValueError('invalid receipt')
    aid = raw.get('admission_id')
    ref = raw.get('ref')
    if (not isinstance(aid, str) or not aid or (admission_id is not None and aid != admission_id)
            or not isinstance(ref, dict) or ref.get('session_id') != session_id
            or raw.get('status') not in {'queued', 'started', 'unknown', 'terminal'}):
        raise ValueError('receipt provenance mismatch')
    for key in ('execution_generation', 'authority_epoch'):
        value = raw.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError('invalid receipt generation')
    outcome = raw.get('outcome')
    if outcome is not None and not isinstance(outcome, str):
        raise ValueError('invalid receipt outcome')
    projected = {key: raw.get(key) for key in
                 ('admission_id', 'status', 'outcome', 'execution_generation', 'authority_epoch')}
    projected['session_id'] = session_id
    projected['source'] = 'canonical_prompt_receipt'
    if raw.get('documents') is not None:
        from .documents import receipt_documents
        projected['documents'] = receipt_documents(raw['documents'])
    result = raw.get('result')
    witness = _final_witness(result.get('persisted_turn')) if isinstance(result, dict) else None
    if raw['status'] == 'terminal' and outcome == 'completed' and witness is not None:
        projected['persisted_turn'] = witness
    if (raw['status'] == 'terminal' and outcome == 'completed' and isinstance(result, dict)
            and not result.get('failed') and not result.get('interrupted')
            and not result.get('error') and result.get('completed') is not False
            and isinstance(result.get('final_response'), str) and result['final_response'].strip()):
        projected['final_response'] = result['final_response']
    return projected


def mobile_metadata(raw, submission_id, session_id):
    """Never persist text, reply, raw result or arbitrary owner fields."""
    native = raw.get('status')
    outcome = raw.get('outcome')
    status = {'queued': 'accepted', 'started': 'running'}.get(native, native)
    if native == 'terminal':
        status = outcome if outcome in {'completed', 'failed', 'interrupted', 'cancelled'} else 'terminal'
    metadata = {'submission_id': submission_id, 'session_id': session_id,
            'admission_id': raw.get('admission_id'), 'status': status or 'unknown',
            'native_status': native, 'outcome': outcome,
            'execution_generation': raw.get('execution_generation'),
            'authority_epoch': raw.get('authority_epoch'), 'source': raw.get('source', 'hermes')}
    if raw.get('documents') is not None:
        from .documents import receipt_documents
        metadata['documents'] = receipt_documents(raw['documents'])
    witness = _final_witness(raw.get('persisted_turn'))
    if native == 'terminal' and outcome == 'completed' and witness is not None:
        metadata['persisted_turn'] = witness
    return metadata
