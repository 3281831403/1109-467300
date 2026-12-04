import json
import pickle
import re
import subprocess
import sys
from pathlib import Path
from traceback import format_exception

import pytest

from tblib import pickling_support
from tblib.archive import ArchiveError
from tblib.archive import BatchArchive
from tblib.archive import EmptyRerunStandIn
from tblib.archive import index_graph
from tblib.archive import iter_linked
from tblib.archive import walk_chain
from tblib.archive import walk_occurrences

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason='ExceptionGroup needs Python 3.11')

DEMO = Path(__file__).with_name('batch_archive_demo.py')
CARET_LINE = re.compile(r'\n\s*\^+\s*(?=\n)')


def strip_locations(tb_text):
    return CARET_LINE.sub('', tb_text).replace('    ~~^~~\n', '')


def caught(exc_type, *args):
    try:
        raise exc_type(*args)
    except BaseException as exc:
        return exc


def make_sample_group():
    cause_e = caught(KeyError, 'cause-of-E')
    context_e = caught(RuntimeError, 'suppressed-context-of-E')
    shared_e = caught(ValueError, 'shared-E')
    shared_e.__cause__ = cause_e
    shared_e.__context__ = context_e
    shared_e.__suppress_context__ = True

    cycle_a = caught(TimeoutError, 'cycle-a')
    cycle_b = caught(TypeError, 'cycle-b')
    cycle_a.__cause__ = cycle_b
    cycle_b.__cause__ = cycle_a

    subgroup_one = ExceptionGroup('subgroup-1', [cycle_a, shared_e])  # noqa: F821
    subgroup_two = ExceptionGroup('subgroup-2', [cycle_b, shared_e])  # noqa: F821
    return ExceptionGroup('batch-root', [subgroup_one, subgroup_two])  # noqa: F821


@pytest.fixture(autouse=True)
def install_support():
    pickling_support.install()


@pytest.mark.parametrize('protocol', range(pickle.HIGHEST_PROTOCOL + 1))
def test_cause_cycle_roundtrips_without_recursing(protocol):
    first = ValueError('first')
    second = KeyError('second')
    first.__cause__ = second
    second.__cause__ = first

    restored = pickle.loads(pickle.dumps(first, protocol=protocol))

    assert restored.__cause__.__cause__ is restored
    assert restored.args == ('first',)
    assert restored.__cause__.args == ('second',)


@pytest.mark.parametrize('protocol', range(pickle.HIGHEST_PROTOCOL + 1))
def test_context_cycle_and_self_cycle(protocol):
    first = RuntimeError('first')
    second = TypeError('second')
    first.__context__ = second
    second.__context__ = first

    restored = pickle.loads(pickle.dumps(first, protocol=protocol))
    assert restored.__context__.__context__ is restored

    self_referential = ValueError('self')
    self_referential.__cause__ = self_referential
    restored_self = pickle.loads(pickle.dumps(self_referential, protocol=protocol))
    assert restored_self.__cause__ is restored_self


@pytest.mark.parametrize('protocol', range(pickle.HIGHEST_PROTOCOL + 1))
def test_shared_group_member_and_links_roundtrip(protocol):
    root = make_sample_group()
    restored = pickle.loads(pickle.dumps(root, protocol=protocol))

    first_e = restored.exceptions[0].exceptions[1]
    second_e = restored.exceptions[1].exceptions[1]
    assert first_e is second_e
    assert isinstance(first_e.__cause__, KeyError)
    assert isinstance(first_e.__context__, RuntimeError)
    assert first_e.__cause__ is not first_e.__context__
    assert first_e.__suppress_context__ is True
    assert first_e.__traceback__ is not None

    cycle_a = restored.exceptions[0].exceptions[0]
    cycle_b = restored.exceptions[1].exceptions[0]
    assert cycle_a.__cause__ is cycle_b
    assert cycle_b.__cause__ is cycle_a
    assert len(list(walk_chain(cycle_a))) == 2
    assert len(list(walk_occurrences(restored))) == 7


def test_traceback_rendering_matches_original():
    root = make_sample_group()
    original_e = root.exceptions[0].exceptions[1]
    expected = ''.join(format_exception(type(original_e), original_e, original_e.__traceback__))

    restored = pickle.loads(pickle.dumps(root))
    restored_e = restored.exceptions[0].exceptions[1]
    got = ''.join(format_exception(type(restored_e), restored_e, restored_e.__traceback__))

    assert strip_locations(got) == strip_locations(expected)


def test_legacy_unpickle_readers_still_work():
    # Archives written by tblib <= 3.2.x call these functions directly.
    legacy = pickling_support.unpickle_exception(ValueError, ('legacy',), KeyError('k'), None, RuntimeError('c'), True, ['note'])
    assert legacy.args == ('legacy',)
    assert isinstance(legacy.__cause__, KeyError)
    assert isinstance(legacy.__context__, RuntimeError)
    assert legacy.__suppress_context__ is True
    assert legacy.__notes__ == ['note']

    with_attrs = pickling_support.unpickle_exception_with_attrs(
        ValueError, {'__dict__': {'marker': 7}, 'args': ('x',)}, None, None, None, False, None
    )
    assert with_attrs.args == ('x',)
    assert with_attrs.marker == 7


def test_index_assigns_one_oid_per_object_even_when_referenced_twice():
    root = make_sample_group()
    index = index_graph(root)

    assert index['occurrences'][(0, 1)] == index['occurrences'][(1, 1)]
    cause_oid = index['id_to_oid'][id(root.exceptions[0].exceptions[1].__cause__)]
    # The cause is reachable from both positions of E but keeps a single id.
    cause_references = index['references'][cause_oid]
    assert len(cause_references) == 2
    assert all(descriptor[0] == 'cause' for descriptor in cause_references)
    # E's context is a different object with its own id.
    context_oid = index['id_to_oid'][id(root.exceptions[0].exceptions[1].__context__)]
    assert cause_oid != context_oid


def test_archive_roundtrip_preserves_graph_and_evidence(tmp_path):
    archive_path = tmp_path / 'batch.pkl'
    archive = BatchArchive.create(str(archive_path), make_sample_group())
    archive.save()

    reopened = BatchArchive.load(str(archive_path))
    e_oid = reopened.oid_of((0, 1))
    assert e_oid == reopened.oid_of((1, 1))
    assert reopened.exception(e_oid) is reopened.root.exceptions[1].exceptions[1]
    assert reopened.is_shared(e_oid)
    assert reopened.paths_of(e_oid) == [(0, 1), (1, 1)]

    exc = reopened.exception(e_oid)
    assert isinstance(exc.__cause__, KeyError)
    assert isinstance(exc.__context__, RuntimeError)
    assert exc.__suppress_context__ is True
    assert exc.__traceback__ is not None
    # The rendered traceback still points at the original source path of the sample.
    assert __file__ in reopened.traceback_summary(e_oid)

    evidence = reopened.evidence()
    objects = {item['oid']: item for item in evidence['objects']}
    assert objects[e_oid]['shared'] is True
    assert objects[e_oid]['cause_oid'] == reopened.oid_for(exc.__cause__)
    assert objects[e_oid]['context_oid'] == reopened.oid_for(exc.__context__)
    # Cause material stays one piece even though E is seen twice.
    assert len(objects[reopened.oid_for(exc.__cause__)]['references']) == 2
    # Cycle is described finitely.
    cycle_oid = reopened.oid_of((0, 0))
    assert objects[cycle_oid]['chain_oids'] == [cycle_oid, reopened.oid_of((1, 0))]


def test_receipts_claim_occurrences_and_standin_counts_actual_objects(tmp_path):
    archive = BatchArchive.create(str(tmp_path / 'batch.pkl'), make_sample_group())
    stand_in = EmptyRerunStandIn()

    receipt_e = archive.approve((0, 1))
    receipt_cycle = archive.approve((0, 0))
    ticket_e = archive.request_rerun(receipt_e.receipt_id, stand_in)
    ticket_cycle = archive.request_rerun(receipt_cycle.receipt_id, stand_in)

    e_oid = archive.oid_of((0, 1))
    cycle_oid = archive.oid_of((0, 0))
    assert stand_in.counts == {e_oid: 1, cycle_oid: 1}
    # The shared occurrence in the second subgroup was never claimed.
    assert all(receipt.path != (1, 1) for receipt in archive._receipts.values())

    with pytest.raises(ArchiveError):
        archive.approve((0, 1))
    with pytest.raises(ArchiveError):
        archive.request_rerun(receipt_e.receipt_id, stand_in)
    assert archive.ticket(ticket_e).state == 'pending'
    assert archive.ticket(ticket_cycle).state == 'pending'


def test_late_result_settles_only_its_own_ticket(tmp_path):
    archive = BatchArchive.create(str(tmp_path / 'batch.pkl'), make_sample_group())
    stand_in = EmptyRerunStandIn()

    first_receipt = archive.approve((0, 1))
    first_ticket = archive.request_rerun(first_receipt.receipt_id, stand_in)

    second_receipt = archive.approve((1, 1))
    second_ticket = archive.request_rerun(second_receipt.receipt_id, stand_in)

    stand_in.deferreds[0].resolve(result='first')
    assert archive.ticket(first_ticket).state == 'settled'
    assert archive.ticket(first_ticket).result == 'first'
    assert archive.ticket(second_ticket).state == 'pending'

    stand_in.deferreds[1].resolve(result='second')
    assert archive.ticket(second_ticket).state == 'settled'
    assert archive.ticket(second_ticket).result == 'second'
    assert archive.ticket(first_ticket).result == 'first'

    with pytest.raises(ArchiveError):
        stand_in.deferreds[0].resolve(result='again')


def test_failed_rerun_marks_ticket_failed(tmp_path):
    archive = BatchArchive.create(str(tmp_path / 'batch.pkl'), make_sample_group())
    stand_in = EmptyRerunStandIn()
    receipt = archive.approve((0, 0))
    ticket_id = archive.request_rerun(receipt.receipt_id, stand_in)

    failure = RuntimeError('rerun blew up')
    stand_in.deferreds[0].fail(failure)
    ticket = archive.ticket(ticket_id)
    assert ticket.state == 'failed'
    assert ticket.error is failure


def test_receipts_and_tickets_persist_across_reopen(tmp_path):
    archive_path = tmp_path / 'persist.pkl'
    archive = BatchArchive.create(str(archive_path), make_sample_group())
    stand_in = EmptyRerunStandIn()
    receipt = archive.approve((0, 1))
    ticket_id = archive.request_rerun(receipt.receipt_id, stand_in)
    stand_in.deferreds[0].resolve(result='done')
    archive.save()

    reopened = BatchArchive.load(str(archive_path))
    with pytest.raises(ArchiveError):
        reopened.approve((0, 1))
    persisted_receipt = reopened.receipt(receipt.receipt_id)
    assert persisted_receipt.state == 'redeemed'
    assert persisted_receipt.ticket_ids == [ticket_id]
    persisted_ticket = reopened.ticket(ticket_id)
    assert persisted_ticket.state == 'settled'
    assert persisted_ticket.result == 'done'
    # Ticket numbering continues after the persisted ones instead of colliding.
    next_receipt = reopened.approve((0, 0))
    next_ticket = reopened.request_rerun(next_receipt.receipt_id, EmptyRerunStandIn())
    assert next_ticket > ticket_id


def test_unknown_positions_and_ids_are_rejected(tmp_path):
    archive = BatchArchive.create(str(tmp_path / 'batch.pkl'), make_sample_group())
    with pytest.raises(ArchiveError):
        archive.oid_of((9, 9))
    with pytest.raises(ArchiveError):
        archive.exception(123456)
    with pytest.raises(ArchiveError):
        archive.receipt(999)


def test_iter_linked_terminates_on_cycles():
    root = make_sample_group()
    cycle_a = root.exceptions[0].exceptions[0]
    seen = list(iter_linked(cycle_a))
    assert len(seen) == len({id(item) for item in seen})
    assert cycle_a in seen


def test_archive_rejects_foreign_file(tmp_path):
    foreign = tmp_path / 'foreign.pkl'
    foreign.write_bytes(pickle.dumps({'magic': 'something-else'}))
    with pytest.raises(ArchiveError):
        BatchArchive.load(str(foreign))


def test_cross_process_build_and_reopen(tmp_path):
    archive_path = tmp_path / 'cross.pkl'
    evidence_path = tmp_path / 'evidence.json'

    build = subprocess.run(
        [sys.executable, str(DEMO), 'build', str(archive_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    build_summary = json.loads(build.stdout)
    assert build_summary['occurrence_paths'] == [[], [0], [0, 0], [0, 1], [1], [1, 0], [1, 1]]
    assert archive_path.exists()

    verify = subprocess.run(
        [sys.executable, str(DEMO), 'verify', str(archive_path), str(evidence_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    report = json.loads(verify.stdout)
    assert all(check['ok'] for check in report['checks'])
    assert report['first_phase_stand_in_counts'] == {
        str(BatchArchive.load(str(archive_path)).oid_of((0, 1))): 1,
        str(BatchArchive.load(str(archive_path)).oid_of((0, 0))): 1,
    }
    saved = json.loads(evidence_path.read_text())
    assert saved['checks'] == report['checks']
