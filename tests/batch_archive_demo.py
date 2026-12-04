"""
Build and verify a batch-failure archive in separate processes.

Modes::

    python batch_archive_demo.py build  ARCHIVE_PATH
    python batch_archive_demo.py verify ARCHIVE_PATH EVIDENCE_PATH

The sample group is built entirely from program-generated ordinary exceptions.  ``verify`` runs in a
brand new interpreter process and fails (non-zero exit) if the archived graph does not round-trip.
"""

import json
import sys
from pathlib import Path

from tblib.archive import BatchArchive
from tblib.archive import EmptyRerunStandIn
from tblib.archive import walk_chain
from tblib.archive import walk_occurrences


def _raise(exc_type, *args):
    raise exc_type(*args)


def make_caught(exc_type, *args):
    try:
        _raise(exc_type, *args)
    except BaseException as exc:
        return exc


def build_sample_group():
    # E: an explicit cause plus a *different*, suppressed context, each with a real traceback.
    cause_e = make_caught(KeyError, 'cause-of-E')
    context_e = make_caught(RuntimeError, 'suppressed-context-of-E')
    shared_e = make_caught(ValueError, 'shared-E')
    shared_e.__cause__ = cause_e
    shared_e.__context__ = context_e
    shared_e.__suppress_context__ = True

    # Another pair whose explicit causes form a cycle.
    cycle_a = make_caught(TimeoutError, 'cycle-a')
    cycle_b = make_caught(TypeError, 'cycle-b')
    cycle_a.__cause__ = cycle_b
    cycle_b.__cause__ = cycle_a

    subgroup_one = ExceptionGroup('subgroup-1', [cycle_a, shared_e])  # noqa: F821
    subgroup_two = ExceptionGroup('subgroup-2', [cycle_b, shared_e])  # noqa: F821
    return ExceptionGroup('batch-root', [subgroup_one, subgroup_two])  # noqa: F821


def build(archive_path):
    root = build_sample_group()
    archive = BatchArchive.create(archive_path, root)
    archive.save()

    occurrence_paths = [list(path) for path, _ in walk_occurrences(root)]
    summary = {
        'archive_path': archive_path,
        'source_file': __file__,
        'occurrence_paths': occurrence_paths,
        'evidence': archive.evidence(),
        'traceback_paths': {
            str(occurrence.oid): archive.traceback_summary(occurrence.oid).splitlines()[:4]
            for occurrence in archive.occurrences()
            if archive.exception(occurrence.oid).__traceback__ is not None
        },
    }
    print(json.dumps(summary, indent=2, default=str))


def verify(archive_path, evidence_path):
    archive = BatchArchive.load(archive_path)
    report = {'archive_path': archive_path, 'checks': []}

    def check(name, condition, detail=None):
        report['checks'].append({'name': name, 'ok': bool(condition), 'detail': detail})
        if not condition:
            raise AssertionError(name)

    root = archive.root
    check('root has two subgroups', len(root.exceptions) == 2)
    check('each subgroup has two members', all(len(group.exceptions) == 2 for group in root.exceptions))

    oid_e_first = archive.oid_of((0, 1))
    oid_e_second = archive.oid_of((1, 1))
    check('receipt index sees one shared oid for both E positions', oid_e_first == oid_e_second, oid_e_first)
    shared_first = root.exceptions[0].exceptions[1]
    shared_second = root.exceptions[1].exceptions[1]
    check('the two E positions are the same restored object', shared_first is shared_second)
    check('archive object cache returns that same object', archive.exception(oid_e_first) is shared_first)
    check('E is marked shared', archive.is_shared(oid_e_first), archive.paths_of(oid_e_first))

    check('E keeps explicit cause type', isinstance(shared_first.__cause__, KeyError))
    check('E keeps a different suppressed context', isinstance(shared_first.__context__, RuntimeError))
    check('suppressed context is a distinct object from cause', shared_first.__cause__ is not shared_first.__context__)
    check('E keeps suppress marker', shared_first.__suppress_context__ is True)
    check('E keeps a traceback', shared_first.__traceback__ is not None)
    cause_oid = archive.oid_for(shared_first.__cause__)
    context_oid = archive.oid_for(shared_first.__context__)
    check('cause and context are distinct indexed material', cause_oid != context_oid)
    check('cause material keeps one id wherever referenced', archive.references_of(cause_oid))

    cycle_a = root.exceptions[0].exceptions[0]
    cycle_b = root.exceptions[1].exceptions[0]
    check('cycle pair keep explicit causes', cycle_a.__cause__ is cycle_b and cycle_b.__cause__ is cycle_a)
    chain = list(walk_chain(cycle_a))
    check('cause cycle traversal is finite', len(chain) == 2 and chain[0] is cycle_a and chain[1] is cycle_b)
    check('cycle members keep one oid each', archive.oid_for(cycle_a) != archive.oid_for(cycle_b))
    # Loading must not recurse forever: reaching here is itself evidence; also exercise a deep chain walk.
    check('walk_occurrences is finite', len(list(walk_occurrences(root))) == 7)

    rendered = archive.traceback_summary(oid_e_first)
    check('traceback summary keeps original source path', __file__ in rendered, rendered.splitlines()[:4])

    stand_in = EmptyRerunStandIn()
    receipt_e = archive.approve((0, 1))
    receipt_cycle = archive.approve((0, 0))
    ticket_e = archive.request_rerun(receipt_e.receipt_id, stand_in)
    ticket_cycle = archive.request_rerun(receipt_cycle.receipt_id, stand_in)
    first_phase_counts = dict(stand_in.counts)
    check('each underlying object ran exactly once', first_phase_counts == {oid_e_first: 1, archive.oid_of((0, 0)): 1}, first_phase_counts)
    check('second subgroup shared occurrence is not claimed', all(receipt.path != (1, 1) for receipt in archive._receipts.values()))
    check('tickets start pending', archive.ticket(ticket_e).state == 'pending' and archive.ticket(ticket_cycle).state == 'pending')

    # A later approval for the other E occurrence.  The first, late result must only settle the first ticket.
    receipt_e_second = archive.approve((1, 1))
    ticket_e_second = archive.request_rerun(receipt_e_second.receipt_id, stand_in)
    check('later ticket starts pending', archive.ticket(ticket_e_second).state == 'pending')
    check('first-phase one-shot counts stay visible', dict(first_phase_counts) == {oid_e_first: 1, archive.oid_of((0, 0)): 1})

    # The first rerun's result arrives only now (after the second ticket exists): it settles ticket 1 only.
    stand_in.deferreds[0].resolve(result='late-first-result')
    check('late first result settles first ticket', archive.ticket(ticket_e).state == 'settled')
    check('first ticket keeps its own payload', archive.ticket(ticket_e).result == 'late-first-result')
    check('later ticket is untouched', archive.ticket(ticket_e_second).state == 'pending')
    check('cycle ticket is untouched', archive.ticket(ticket_cycle).state == 'pending')
    stand_in.deferreds[2].resolve(result='second-result')
    check('second result settles second ticket', archive.ticket(ticket_e_second).state == 'settled')
    check('first ticket still holds the first payload', archive.ticket(ticket_e).result == 'late-first-result')

    report['evidence'] = archive.evidence()
    report['first_phase_stand_in_counts'] = first_phase_counts
    report['final_stand_in_counts'] = stand_in.counts
    report['traceback_summary_head'] = rendered.splitlines()[:6]
    with Path(evidence_path).open('w', encoding='utf-8') as handle:
        json.dump(report, handle, indent=2, default=str)
    print(json.dumps(report, indent=2, default=str))


def main(argv):
    if sys.version_info < (3, 11):
        print('ExceptionGroup archives require Python 3.11 or newer')
        return 2
    if len(argv) == 3 and argv[1] == 'build':
        build(argv[2])
    elif len(argv) == 4 and argv[1] == 'verify':
        verify(argv[2], argv[3])
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
