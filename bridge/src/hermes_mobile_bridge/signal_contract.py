"""Closed C3 codecs and bounded transport candidates, not authorization/recovery.

The future operator must authenticate and fence its grant before watch/ready/take,
and before minting a reference. Nothing here joins a candidate to a submission.
No timers, storage, network, TTL renewal, or native attach.
"""
import json
import re

CAPABILITY = 'mobile-signals-v1'
STORED_VIEW_SOURCE = 'stored-chat-v1'
MAX_BYTES = 2048
MAX_SAFE = 9007199254740991
EVENTS = {'message.complete', 'approval.request', 'clarify.request', 'approval.settled', 'clarify.settled'}
HINTS = (EVENTS - {'message.complete'}) | {'admission.changed', 'view.changed', 'subscribed', 'resync_required', 'unavailable'}
REASONS = {'overflow', 'source_gap', 'replayed', 'malformed_source'}


def uint(v):
    return type(v) is int and 0 <= v <= MAX_SAFE


def identifier(v, limit=2048):
    if not isinstance(v, str) or not v or any(ord(c) < 32 or ord(c) == 127 for c in v):
        return False
    try:
        return len(v.encode('utf-8')) <= limit
    except UnicodeError:
        return False


def reference(v):
    return isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) is not None


def generation(v):
    return isinstance(v, str) and re.fullmatch('[0-9a-f]{32}', v) is not None


def unique_pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError('duplicate key')
        result[k] = v
    return result


def _constant(_):
    raise ValueError('non-JSON number')


def loads(raw):
    if not isinstance(raw, str) or len(raw.encode('utf-8')) > MAX_BYTES:
        raise ValueError('invalid frame size')
    try:
        value = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=_constant)
    except (RecursionError, UnicodeError) as exc:
        raise ValueError('invalid JSON') from exc
    if type(value) is not dict:
        raise ValueError('object required')
    return value


def _require(ok):
    if not ok:
        raise ValueError('invalid signal schema')


def parse_signal(raw):
    value = loads(raw)
    common = {'type', 'version', 'connection_generation', 'scope', 'event', 'session_id'}
    _require(value.get('type') == 'signal' and type(value.get('version')) is int and value['version'] == 1)
    _require(generation(value.get('connection_generation')) and reference(value.get('scope')) and identifier(value.get('session_id')))
    event = value.get('event')
    if event == 'resync_required':
        _require(set(value) == common | {'reason'} and isinstance(value['reason'], str) and value['reason'] in REASONS)
    elif event == 'view.changed':
        _require(set(value) == common | {'authority_epoch'} and uint(value['authority_epoch']))
    else:
        _require(isinstance(event, str) and event in EVENTS)
        keys = common | {'authority_epoch', 'execution_generation', 'replay_epoch', 'seq'}
        keys.add('admission_id' if event == 'message.complete' else 'prompt_id')
        if event.endswith('.request') and 'admission_id' in value:
            keys.add('admission_id')
        _require(set(value) == keys)
        _require(all(uint(value[k]) for k in ('authority_epoch', 'execution_generation', 'seq')) and value['seq'] > 0)
        _require(identifier(value['replay_epoch']))
        _require(all(identifier(value[k]) for k in ('prompt_id', 'admission_id') if k in value))
    return value


def parse_subscribe(raw):
    v = loads(raw)
    _require(set(v) == {'version', 'type', 'session_id', 'submission_ids'})
    _require(type(v['version']) is int and v['version'] == 1 and v['type'] == 'subscribe' and identifier(v['session_id']))
    ids = v['submission_ids']
    _require(type(ids) is list and len(ids) <= 4 and all(identifier(x,128) for x in ids))
    _require(len(set(ids)) == len(ids))
    return v


def encode_hint(kind, ref):
    _require(isinstance(kind, str) and kind in HINTS and (reference(ref) or kind == 'unavailable' and ref is None))
    wire = json.dumps({'version':1,'type':kind,'ref':ref}, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    _require(len(wire.encode('utf-8')) <= MAX_BYTES)
    return wire


def watch_params(params):
    _require(type(params) is dict and set(params) == {'scope', 'session_id'})
    _require(reference(params['scope']) and identifier(params['session_id']))
    return params


class SignalBuffers:
    """One device/scope, 31 candidate/tombstone slots + reserved control slot.

    Delivered identities retain their slot until explicit removal. Overflow clears
    unconfirmed candidates, emits one resync, and never reopens the budget itself.
    ready means local watch ACK only, NOT authorization or native attach.
    """
    def __init__(self, cg, *, stored_view=False):
        _require(generation(cg))
        self.generation = cg
        self.stored_view = stored_view
        self.scopes = {}

    @property
    def count(self):
        return sum(1 + len(s['entries']) for s in self.scopes.values())

    def add(self, scope, sid, device, owner, *, stored_view=False):
        watch_params({'scope':scope,'session_id':sid})
        _require(identifier(device) and type(owner) is tuple and len(owner) == 3
                 and all(identifier(x) for x in owner[:2]) and uint(owner[2]))
        _require(scope not in self.scopes and self.count < 128)
        _require(not any(s['device'] == device for s in self.scopes.values()))
        _require(not stored_view or self.stored_view)
        self.scopes[scope] = dict(sid=sid, device=device, owner=owner, entries={}, ready=False,
                                  control=None, control_sent=False, halted=False, epoch=None,
                                  stored_view=stored_view, view_dirty=False)

    def ready(self, scope):
        self.scopes[scope]['ready'] = True

    def accept(self, frame):
        # Validate callers too; ASGI already parsed the exact incoming bytes.
        frame = parse_signal(json.dumps(frame, separators=(',', ':'), ensure_ascii=False, allow_nan=False))
        _require(frame['connection_generation'] == self.generation and frame['scope'] in self.scopes)
        s = self.scopes[frame['scope']]
        _require(frame['session_id'] == s['sid'])
        if frame['event'] != 'resync_required':
            _require(frame['authority_epoch'] == s['owner'][2])
        if frame['event'] == 'view.changed':
            _require(s['stored_view'])
            if not s['halted']:
                s['view_dirty'] = True
            return
        if s['halted']:
            return
        reason = frame.get('reason')
        if frame['event'] != 'resync_required':
            if s['epoch'] is not None and s['epoch'] != frame['replay_epoch']:
                reason = 'source_gap'
            s['epoch'] = frame['replay_epoch']
            # Both semantic and transport keys are kept in the SAME bounded entry.
            semantic = (frame['event'], frame.get('admission_id') if frame['event']=='message.complete' else frame['prompt_id'], frame['execution_generation'])
            transport = (frame['replay_epoch'], frame['seq'], frame['event'])
            closed = (frame['event'].replace('.request', '.settled'), frame.get('prompt_id'), frame['execution_generation'])
            if reason is None and (any(k == semantic or v[0] == transport for k,v in s['entries'].items())
                    or frame['event'].endswith('.request') and closed in s['entries']):
                return
            if len(s['entries']) >= 31 or self.count >= 128:
                reason = 'overflow'
        if reason is not None:
            s['entries'].clear()
            s['halted'] = True
            s['control'] = {k:frame[k] for k in ('type','version','connection_generation','scope','session_id')}
            s['control'].update(event='resync_required',reason=reason)
            return
        s['entries'][semantic] = [transport, frame, False]

    def take(self, scope):
        s = self.scopes[scope]
        if not s['ready']:
            return []
        if s['control'] is not None and not s['control_sent']:
            s['control_sent'] = True
            return [dict(s['control'])]
        result = []
        for v in s['entries'].values():
            if not v[2]:
                result.append(dict(v[1])); v[2] = True
        return result

    def remove(self, scope):
        self.scopes.pop(scope, None)

    def clear(self):
        self.scopes.clear()
