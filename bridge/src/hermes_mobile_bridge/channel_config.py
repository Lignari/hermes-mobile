"""Explicit public SDK channel configuration; no discovery or live activation."""
import json
from pathlib import Path

CHANNEL_NAMES = frozenset({
    'metadata', 'presentation', 'projects', 'branch', 'workspace',
    'export', 'layout', 'appearance', 'clarify', 'inventory', 'history', 'documents', 'cancel',
})
MAX_CHANNEL_CONFIG_BYTES = 4096


def validate_channel_gates(value=None):
    """Omitted channels stay closed; JSON booleans are never coerced."""
    supplied = {} if value is None else value
    if (not isinstance(supplied, dict) or set(supplied) - CHANNEL_NAMES
            or any(type(flag) is not bool for flag in supplied.values())):
        raise ValueError('invalid public SDK channel gates')
    return {name: supplied.get(name) is True for name in sorted(CHANNEL_NAMES)}


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate public SDK channel gate')
        result[key] = value
    return result


def load_channel_gates(path):
    """Read only an explicitly supplied bounded PUBLIC boolean-map file."""
    if path is None:
        return validate_channel_gates()
    with Path(path).open('rb') as source:
        content = source.read(MAX_CHANNEL_CONFIG_BYTES + 1)
    if len(content) > MAX_CHANNEL_CONFIG_BYTES:
        raise ValueError('public SDK channel configuration exceeds limit')
    try:
        value = json.loads(content.decode('utf-8'), object_pairs_hook=_unique_keys)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError('invalid public SDK channel configuration') from None
    if not isinstance(value, dict):
        raise ValueError('public SDK channel configuration must be an object')
    return validate_channel_gates(value)
