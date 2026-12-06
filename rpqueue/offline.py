'''
Offline accounting for rpqueue completion observations.

This module does not talk to Redis.  It consumes a JSON snapshot of the
observations that were made while a queue was running and reports how many of
the "done" entries on a handover/daily sheet can actually be confirmed.

The important rpqueue behaviours that the snapshot has to preserve:

* ``status`` uses an empty result value as a "started" sentinel.
* A status check may extend the lifetime of an existing result key, so a result
  key can outlive ``publish_time + save_results``.
* When a result key is missing entirely, the old ``status`` implementation
  reports ``done``.  That is an unknown outcome, not a completion receipt.

The analyzer therefore treats only explicit completion receipts and non-empty
result-key reads as confirmation.  An empty sentinel, a missing key, or a bare
``done`` status without a key stays unresolved and is never counted as
success; it can only widen the upper bound.

Input format (all keys are optional unless noted)::

    {
      "as_of": 1700000000,
      "daily": {"done": ["task-a", "task-b", ...]},
      "batches": [
        {"batch_id": "b1", "enqueued_at": 1699990000,
         "retention_seconds": 30, "tasks": ["task-a"]}
      ],
      "status_checks": [
        {"task_id": "task-a", "batch_id": "b1", "at": 1700000000,
         "status": "started"}
      ],
      "result_checks": [
        {"task_id": "task-a", "batch_id": "b1", "at": 1700000000,
         "state": "empty"}
      ],
      "receipts": [
        {"task_id": "task-a", "batch_id": "b1", "at": 1700000000}
      ]
    }

A claim may also be a mapping with ``task_id``, an optional ``batch_id``, an
optional ``position``, and optional ``enqueued_at``.  Generic ``observations``
with a ``kind`` of ``status``, ``result`` or ``receipt`` are accepted as well.

Command line::

    python -m rpqueue.offline snapshot.json
'''

from __future__ import print_function
import argparse
import json
import sys

_KIND_ALIASES = {
    'status': 'status',
    'status_check': 'status',
    'status_observation': 'status',
    'result': 'result',
    'result_check': 'result',
    'result_observation': 'result',
    'result_key': 'result',
    'result_key_read': 'result',
    'key': 'result',
    'receipt': 'receipt',
    'completion': 'receipt',
    'completion_receipt': 'receipt',
    'submit': 'receipt',
    'submit_receipt': 'receipt',
}

_VALUE_STATES = ('value', 'present', 'has_value', 'nonempty', 'non_empty')
_EMPTY_STATES = ('empty', 'sentinel', 'blank', 'started')
_ABSENT_STATES = ('absent', 'missing', 'none', 'expired', 'deleted', 'unset')

_INCOMPLETE_STATUSES = ('waiting', 'early', 'late', 'started')
_UNKNOWN_STATUSES = ('done', 'unknown', 'missing', 'absent', 'none')


def _number(value, default=None):
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _lower(value):
    if value is None:
        return ''
    if not isinstance(value, str):
        value = str(value)
    return value.lower()


def _task_id(record):
    for key in ('task_id', 'taskid', 'task', 'id', 'name'):
        value = record.get(key)
        if value is not None:
            return str(value)
    return None


def _batch_id(record):
    for key in ('batch_id', 'batch', 'run_id', 'run'):
        value = record.get(key)
        if value is not None:
            return str(value)
    return None


def _state(record):
    raw = record.get('state')
    if raw is None:
        raw = record.get('key_state')
    if raw is None:
        raw = record.get('key')
    if raw is not None:
        state = _lower(raw)
        if state in _VALUE_STATES:
            return 'value'
        if state in _EMPTY_STATES:
            return 'empty'
        if state in _ABSENT_STATES:
            return 'absent'
        if state == 'done':
            return 'value'
    if 'value' in record:
        if record.get('value_is_result') is True:
            return 'value'
        value = record.get('value')
        if value is None:
            return 'absent'
        if value == '':
            return 'empty'
        return 'value'
    if 'present' in record:
        return 'value' if record.get('present') else 'absent'
    status = _lower(record.get('status'))
    if status in _EMPTY_STATES:
        return 'empty'
    if status in _VALUE_STATES or status == 'done':
        return 'value'
    return 'absent'


class _Evidence(object):
    __slots__ = ('kind', 'task_id', 'batch_id', 'at', 'evidence_id', 'raw',
                 'status', 'state', 'value', 'snapshot_id', 'key_present')

    def __init__(self, kind, record, index, default_at):
        self.kind = kind
        self.task_id = _task_id(record)
        self.batch_id = _batch_id(record)
        at = _number(record.get('at'), None)
        if at is None:
            at = _number(record.get('time'), None)
        if at is None:
            at = _number(record.get('observed_at'), None)
        if at is None:
            at = _number(record.get('checked_at'), None)
        if at is None:
            at = default_at
        self.at = at
        self.raw = record
        self.evidence_id = str(record.get('evidence_id') or
            record.get('observation_id') or
            '%s[%s]' % (kind, index))
        snapshot = record.get('snapshot_id')
        if snapshot is None:
            snapshot = record.get('snapshot')
        self.snapshot_id = None if snapshot is None else str(snapshot)
        self.status = _lower(record.get('status') or (record.get('state')
            if kind == 'status' else None))
        self.state = _state(record) if kind == 'result' else None
        self.value = record.get('value')
        present = record.get('key_present')
        if present is None:
            present = record.get('exists')
        if present is None:
            if kind == 'result':
                present = self.state in ('value', 'empty')
            elif kind == 'status':
                present = self.status == 'started'
        self.key_present = bool(present)

    def as_dict(self):
        return {
            'evidence_id': self.evidence_id,
            'kind': self.kind,
            'task_id': self.task_id,
            'batch_id': self.batch_id,
            'at': self.at,
            'snapshot_id': self.snapshot_id,
            'status': self.status if self.kind == 'status' else None,
            'state': self.state if self.kind == 'result' else None,
            'key_present': self.key_present,
            'raw': self.raw,
        }


def _load_batches(payload):
    raw = payload.get('batches') or payload.get('runs') or []
    batches = {}
    if isinstance(raw, dict):
        raw = [dict(value, batch_id=key) if isinstance(value, dict)
               else {'batch_id': key} for key, value in raw.items()]
    for index, record in enumerate(raw):
        if not isinstance(record, dict):
            continue
        batch_id = _batch_id(record)
        if batch_id is None:
            batch_id = 'batch-%s' % (index + 1,)
        tasks = record.get('tasks')
        if tasks is None and record.get('task_id') is not None:
            tasks = [record.get('task_id')]
        if tasks is None and record.get('task') is not None:
            tasks = [record.get('task')]
        if isinstance(tasks, str):
            tasks = [tasks]
        retention = None
        for key in ('retention_seconds', 'save_results', 'retention', 'ttl'):
            if record.get(key) is not None:
                retention = _number(record.get(key), None)
                break
        enqueued = None
        for key in ('enqueued_at', 'publish_time', 'published_at', 'at'):
            if record.get(key) is not None:
                enqueued = _number(record.get(key), None)
                break
        batches[batch_id] = {
            'batch_id': batch_id,
            'enqueued_at': enqueued,
            'retention_seconds': retention,
            'tasks': [str(task) for task in tasks] if tasks else [],
            'position': record.get('position'),
            'raw': record,
        }
    return batches


def _load_claims(payload, batches):
    daily = payload.get('daily')
    if daily is None:
        claims = payload.get('claims') or []
    elif isinstance(daily, dict):
        claims = daily.get('done') or daily.get('claims') or []
    elif isinstance(daily, list) and not daily:
        claims = []
    elif isinstance(daily, list) and isinstance(daily[0], (str, bytes)):
        claims = daily
    else:
        claims = daily
    if isinstance(claims, dict):
        claims = claims.get('done') or claims.get('items') or []

    out = []
    for index, claim in enumerate(claims):
        if isinstance(claim, (str, bytes)):
            task_id = str(claim)
            batch_id = None
            record = {'task_id': task_id}
            if task_id in batches and batches[task_id].get('tasks'):
                batch_id = task_id
        elif isinstance(claim, dict):
            task_id = _task_id(claim)
            batch_id = _batch_id(claim)
            record = claim
        else:
            continue
        if task_id is None:
            continue
        if batch_id is None:
            owners = [batch for batch, meta in batches.items()
                      if task_id in meta.get('tasks', ())]
            if len(owners) == 1:
                batch_id = owners[0]
        enqueued = _number(record.get('enqueued_at'), None) if isinstance(record, dict) else None
        if enqueued is None and batch_id is not None:
            enqueued = batches[batch_id].get('enqueued_at')
        out.append({
            'position': record.get('position') if isinstance(record, dict)
                        and record.get('position') is not None else index + 1,
            'task_id': task_id,
            'batch_id': batch_id,
            'enqueued_at': enqueued,
            'raw': claim,
        })
    return out


def _load_evidence(payload):
    sections = {
        'status': ('status_checks', 'statuses', 'status_observations'),
        'result': ('result_checks', 'result_observations', 'results',
                   'cold_results'),
        'receipt': ('receipts', 'completion_receipts', 'submit_receipts'),
    }
    events = []
    for kind, keys in sections.items():
        for section in keys:
            records = payload.get(section) or []
            if isinstance(records, dict):
                records = records.get('items') or records.get('checks') or []
            for index, record in enumerate(records):
                if isinstance(record, dict):
                    events.append(_Evidence(kind, record, index, None))

    generic = payload.get('observations') or []
    if isinstance(generic, dict):
        generic = generic.get('items') or []
    for index, record in enumerate(generic):
        if not isinstance(record, dict):
            continue
        kind = _lower(record.get('kind') or record.get('type'))
        kind = _KIND_ALIASES.get(kind, kind)
        if kind in ('status', 'result', 'receipt'):
            events.append(_Evidence(kind, record, index, None))

    events = [event for event in events if event.task_id is not None]
    events.sort(key=lambda event: (
        event.at if event.at is not None else float('-inf'),
        event.evidence_id))
    return events


def _value_episodes(task_id, events):
    '''
    Collapse result-key reads and explicit receipts into completion episodes.

    A reset (an empty sentinel or a missing key) closes the current episode.
    A second receipt opens a new episode: two receipts are two submissions even
    when no reset was observed between them.  A receipt and a nearby non-empty
    result read describe the same completion only when neither a reset nor an
    earlier receipt separates them, which keeps one late result ticket from
    explaining more than one claim.
    '''
    episodes = []
    current = None
    previous_state = None
    for event in events:
        if event.kind == 'receipt':
            if current is not None and 'receipt' not in current['sources']:
                current['sources'].append('receipt')
                current['evidence_ids'].append(event.evidence_id)
                current['events'].append(event)
                current['last_at'] = event.at
            else:
                current = {
                    'task_id': task_id,
                    'batch_id': event.batch_id,
                    'first_at': event.at,
                    'last_at': event.at,
                    'sources': ['receipt'],
                    'evidence_ids': [event.evidence_id],
                    'events': [event],
                }
                episodes.append(current)
            previous_state = 'receipt'
            continue
        if event.kind != 'result':
            continue
        if event.state == 'value':
            if current is not None:
                compatible = (
                    (current.get('batch_id') is None or
                     event.batch_id is None or
                     current.get('batch_id') == event.batch_id)
                )
                if compatible:
                    current['evidence_ids'].append(event.evidence_id)
                    current['events'].append(event)
                    current['last_at'] = event.at
                    previous_state = 'value'
                    continue
            current = {
                'task_id': task_id,
                'batch_id': event.batch_id,
                'first_at': event.at,
                'last_at': event.at,
                'sources': ['result'],
                'evidence_ids': [event.evidence_id],
                'events': [event],
            }
            episodes.append(current)
            previous_state = 'value'
        else:
            current = None
            previous_state = event.state
    return episodes


def _edge(claim, episode, batches):
    if episode['task_id'] != claim['task_id']:
        return False
    if episode.get('batch_id') is not None:
        if claim['batch_id'] is not None:
            return episode['batch_id'] == claim['batch_id']
        return True

    enqueued = claim.get('enqueued_at')
    if enqueued is None and claim['batch_id'] is not None:
        enqueued = batches.get(claim['batch_id'], {}).get('enqueued_at')
    if enqueued is not None and episode['first_at'] is not None:
        if episode['first_at'] < enqueued:
            return False
        # An untagged result read is a read of the key for this task id.  Where
        # two batches reused the same task id, a later read normally belongs to
        # the newer registration; the older claim needs its own value-only
        # ticket from before the newer batch was enqueued.
        newer = []
        for meta in batches.values():
            if claim['task_id'] not in meta.get('tasks', ()):
                continue
            other = meta.get('enqueued_at')
            if other is not None and other <= episode['first_at']:
                newer.append(other)
        if newer and enqueued < max(newer):
            return False
        return True
    return True


def _maximum_matching(claims, episodes, batches):
    '''Return (size, matched claim index -> episode index).'''
    edges = []
    for claim_index, claim in enumerate(claims):
        row = []
        for episode_index, episode in enumerate(episodes):
            if _edge(claim, episode, batches):
                row.append(episode_index)
        edges.append(row)

    match_claim = {}
    match_episode = {}

    def augment(claim_index, seen):
        for episode_index in edges[claim_index]:
            if episode_index in seen:
                continue
            seen.add(episode_index)
            if episode_index not in match_episode:
                match_claim[claim_index] = episode_index
                match_episode[episode_index] = claim_index
                return True
            other = match_episode[episode_index]
            if augment(other, seen):
                match_claim[claim_index] = episode_index
                match_episode[episode_index] = claim_index
                return True
        return False

    for claim_index in range(len(claims)):
        augment(claim_index, set())
    return len(match_claim), match_claim


def _compatible_statuses(claim, events, batches):
    task_events = [event for event in events
                   if event.kind == 'status' and event.task_id == claim['task_id']]
    owners = [batch for batch, meta in batches.items()
              if claim['task_id'] in meta.get('tasks', ())]
    batch = claim['batch_id']
    specific = [event for event in task_events
                if event.batch_id is not None and event.batch_id == batch]
    if specific:
        return specific
    if batch is None or len(owners) <= 1:
        return [event for event in task_events if event.batch_id is None]
    return []


def _non_completion_proof(claim, events, batches, as_of, final_snapshot=None):
    statuses = _compatible_statuses(claim, events, batches)
    statuses = [event for event in statuses
                if event.at is not None and
                (as_of is None or event.at <= as_of)]
    if not statuses:
        return None
    latest = max(statuses, key=lambda event: event.at)
    if latest.status not in _INCOMPLETE_STATUSES:
        return None
    # Only the state at the snapshot time can prove a claim had not completed.
    # A 'started' reading from an earlier snapshot may have progressed to done
    # before the end of the ledger.
    if final_snapshot is not None:
        if latest.snapshot_id != final_snapshot:
            return None
    elif latest.snapshot_id is not None:
        return None
    elif as_of is not None and latest.at != as_of:
        return None
    return latest


def _retention_windows(payload, batches, events):
    windows = []
    grouped = {}
    for event in events:
        if event.task_id is None:
            continue
        grouped.setdefault((event.task_id, event.batch_id), []).append(event)

    for (task_id, batch_id), group in grouped.items():
        meta = batches.get(batch_id)
        if meta is None:
            meta = {}
        retention = meta.get('retention_seconds')
        if retention is None:
            continue
        completions = [event for event in group
                       if event.kind in ('receipt', 'result') and
                       (event.kind == 'receipt' or event.state == 'value') and
                       event.at is not None]
        refreshes = [event for event in group
                     if event.kind == 'status' and event.key_present and
                     event.at is not None]
        if not completions and not refreshes:
            continue
        publish = meta.get('enqueued_at')
        last_refresh = max(refreshes, key=lambda event: event.at) if refreshes else None
        last_completion = (max(completions, key=lambda event: event.at)
                           if completions else None)
        if last_refresh is not None:
            base = last_refresh
            basis_kind = 'status_refresh'
        else:
            base = last_completion
            basis_kind = 'completion'
        if base is None and publish is not None:
            base = publish
            basis_kind = 'publish'
        if base is None:
            continue
        windows.append({
            'task_id': task_id,
            'batch_id': batch_id,
            'retention_seconds': retention,
            'publish_time': publish,
            'last_refresh_at': last_refresh.at if last_refresh is not None else None,
            'last_completion_at': last_completion.at if last_completion is not None else None,
            'retention_base_at': base.at if hasattr(base, 'at') else base,
            'retention_basis_kind': basis_kind,
            'retention_until': (base.at if hasattr(base, 'at') else base) + retention,
            'basis': base.as_dict() if hasattr(base, 'as_dict') else None,
            'expires_by_publish': (publish + retention) if publish is not None else None,
        })
    return windows


def _absence_checks(windows, events):
    checks = []
    by_key = {}
    for window in windows:
        by_key.setdefault((window['task_id'], window['batch_id']), window)
    for event in events:
        if event.kind != 'result' or event.state != 'absent' or event.at is None:
            continue
        window = by_key.get((event.task_id, event.batch_id))
        if window is None:
            continue
        within = event.at <= window['retention_until']
        checks.append({
            'task_id': event.task_id,
            'batch_id': event.batch_id,
            'at': event.at,
            'retention_until': window['retention_until'],
            'before_expected_expiry': within,
            'normal_expiry': not within,
            'basis': event.as_dict(),
        })
    return checks


def _expired_after_receipt(episodes, events):
    '''
    Find result-key reads that had a real completion value and later were
    absent.  These are distinct from a key that was only ever an empty start
    sentinel, and from a key that never existed at all.
    '''
    out = []
    for episode in episodes:
        values = [event for event in episode['events']
                  if (event.kind == 'result' and event.state == 'value') or
                     event.kind == 'receipt']
        if not values:
            continue
        last_value = max(values, key=lambda event: event.at)
        later = [event for event in events
                 if event.kind == 'result' and
                 event.state == 'absent' and
                 event.task_id == episode['task_id'] and
                 (episode.get('batch_id') is None or
                  event.batch_id in (None, episode['batch_id'])) and
                 event.at is not None and event.at > last_value.at]
        if not later:
            continue
        out.append({
            'task_id': episode['task_id'],
            'batch_id': episode['batch_id'],
            'completed_at': last_value.at,
            'expired_at': min(later, key=lambda event: event.at).at,
            'completion_evidence': last_value.as_dict(),
            'expiry_evidence': min(later, key=lambda event: event.at).as_dict(),
        })
    return out


def analyze(payload):
    '''
    Analyze one observation snapshot and return a JSON-compatible report.
    '''
    as_of = _number(payload.get('as_of'), None)
    batches = _load_batches(payload)
    claims = _load_claims(payload, batches)
    events = _load_evidence(payload)

    times = [event.at for event in events if event.at is not None]
    if as_of is None and times:
        as_of = max(times)
    final_snapshot = payload.get('final_snapshot')
    if final_snapshot is None:
        final_snapshot = payload.get('snapshot_id')
    if final_snapshot is not None:
        final_snapshot = str(final_snapshot)

    by_task = {}
    for event in events:
        by_task.setdefault(event.task_id, []).append(event)

    episodes = []
    for task_id, task_events in by_task.items():
        episodes.extend(_value_episodes(task_id, task_events))

    lower, matched = _maximum_matching(claims, episodes, batches)

    excluded = []
    confirmed = set()
    for claim_index, episode_index in matched.items():
        confirmed.add(claim_index)
        episode = episodes[episode_index]
        excluded.append({
            'claim_position': claims[claim_index]['position'],
            'task_id': claims[claim_index]['task_id'],
            'batch_id': claims[claim_index]['batch_id'],
            'confirmed_by': [event.as_dict() for event in episode['events']],
        })

    non_completion = []
    for claim_index, claim in enumerate(claims):
        if claim_index in confirmed:
            continue
        if claim.get('enqueued_at') is not None and as_of is not None \
                and claim['enqueued_at'] > as_of:
            non_completion.append({
                'claim_position': claim['position'],
                'task_id': claim['task_id'],
                'batch_id': claim['batch_id'],
                'reason': 'enqueued after snapshot',
                'observations': [],
            })
            continue
        proof = _non_completion_proof(claim, events, batches, as_of,
                                      final_snapshot)
        if proof is not None:
            non_completion.append({
                'claim_position': claim['position'],
                'task_id': claim['task_id'],
                'batch_id': claim['batch_id'],
                'reason': 'last observed status is %s' % (proof.status,),
                'observations': [proof.as_dict()],
            })

    unresolved = []
    for claim_index, claim in enumerate(claims):
        if claim_index in confirmed:
            continue
        if any(item['claim_position'] == claim['position'] and
               item['task_id'] == claim['task_id'] for item in non_completion):
            continue
        statuses = _compatible_statuses(claim, events, batches)
        statuses = [event for event in statuses
                    if event.at is not None and
                    (as_of is None or event.at <= as_of)]
        latest = max(statuses, key=lambda event: event.at) if statuses else None
        if latest is not None and latest.status == 'done':
            reason = 'done status without a result key or receipt'
        elif latest is not None and latest.status in ('unknown', 'missing'):
            reason = 'result key missing; could have expired or never been written'
        elif latest is not None:
            reason = 'last observed status is %s' % (latest.status,)
        else:
            reason = 'no start or completion record'
        observations = [latest.as_dict()] if latest is not None else []
        result_events = [event for event in events
                         if event.kind == 'result' and
                         event.task_id == claim['task_id'] and
                         (claim['batch_id'] is None or
                          event.batch_id in (None, claim['batch_id']))]
        observations.extend(event.as_dict() for event in result_events
                            if event.state != 'value')
        unresolved.append({
            'claim_position': claim['position'],
            'task_id': claim['task_id'],
            'batch_id': claim['batch_id'],
            'enqueued_at': claim['enqueued_at'],
            'reason': reason,
            'observations': observations,
        })

    unresolved.sort(key=lambda item: (
        item['enqueued_at'] if item['enqueued_at'] is not None else float('inf'),
        item['claim_position']))

    unconfirmed = []
    for claim_index, claim in enumerate(claims):
        if claim_index in confirmed:
            continue
        unconfirmed.append({
            'claim_position': claim['position'],
            'task_id': claim['task_id'],
            'batch_id': claim['batch_id'],
            'enqueued_at': claim['enqueued_at'],
        })
    unconfirmed.sort(key=lambda item: (
        item['enqueued_at'] if item['enqueued_at'] is not None else float('inf'),
        item['claim_position']))
    earliest = unconfirmed[0] if unconfirmed else None

    retention = _retention_windows(payload, batches, events)
    absences = _absence_checks(retention, events)
    expired = _expired_after_receipt(episodes, events)

    upper = len(claims) - len(non_completion)
    if upper < lower:
        upper = lower

    return {
        'as_of': as_of,
        'final_snapshot': final_snapshot,
        'claims_total': len(claims),
        'completed_lower_bound': lower,
        'completed_upper_bound': upper,
        'not_completed': non_completion,
        'unresolved': unresolved,
        'earliest_receipt_position': earliest,
        'unconfirmed': unconfirmed,
        'lower_bound_support': excluded,
        'upper_bound_support': {
            'total_claims': len(claims),
            'excluded_as_not_completed': non_completion,
            'explanation': 'upper bound = total claims - claims with a status '
                           'proving they had not completed as of the snapshot',
        },
        'retention_windows': retention,
        'absence_checks': absences,
        'expired_after_completion': expired,
        'episodes': [{
            'task_id': episode['task_id'],
            'batch_id': episode['batch_id'],
            'first_at': episode['first_at'],
            'last_at': episode['last_at'],
            'sources': episode['sources'],
            'evidence_ids': episode['evidence_ids'],
        } for episode in episodes],
    }


def format_report(report):
    '''Render a short text report suitable for a handover note.'''
    lines = []
    lines.append('completion bounds: %s..%s of %s daily done entries' % (
        report['completed_lower_bound'],
        report['completed_upper_bound'],
        report['claims_total']))
    if report['unresolved']:
        lines.append('unresolved: %s' % (len(report['unresolved']),))
        for item in report['unresolved']:
            lines.append('  #%s %s/%s: %s' % (
                item['claim_position'], item['task_id'],
                item['batch_id'] or '-', item['reason']))
    else:
        lines.append('unresolved: 0')
    if report['earliest_receipt_position'] is not None:
        item = report['earliest_receipt_position']
        lines.append('earliest original receipt still needed: #%s %s/%s at %s' % (
            item['claim_position'], item['task_id'],
            item['batch_id'] or '-', item['enqueued_at']))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Offline rpqueue completion accounting')
    parser.add_argument('snapshot', nargs='?', default='-',
        help='JSON snapshot path, or - for stdin')
    parser.add_argument('--pretty', action='store_true',
        help='indent the JSON report')
    parser.add_argument('--text', action='store_true',
        help='print the short text report')
    options = parser.parse_args(argv)

    if options.snapshot == '-':
        payload = json.load(sys.stdin)
    else:
        with open(options.snapshot) as handle:
            payload = json.load(handle)

    report = analyze(payload)
    if options.text:
        print(format_report(report))
    else:
        print(json.dumps(report, indent=2 if options.pretty else None,
            sort_keys=True, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
