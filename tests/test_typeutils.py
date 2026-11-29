import copy
import json
import pickle

import pytest

from boltons.typeutils import (make_sentinel, get_all_subclasses,
                               SentinelRegistry, SentinelFormat,
                               HandoffConvention, HandoffRecord,
                               HandoffError, UnknownFormatError,
                               UnknownMarkerError, MergeConflictError,
                               MergeBaseError)

NOT_SET = make_sentinel('not_set', var_name='NOT_SET')

def test_sentinel_falsiness():
    assert not NOT_SET


def test_sentinel_pickle():
    assert pickle.dumps(NOT_SET)

def test_sentinel_copy():
    test = make_sentinel('test')
    assert test is copy.copy(test)
    assert test is copy.deepcopy(test)


def test_get_all_subclasses_metaclass():
    class Meta(type):
        pass

    class SubMeta(Meta):
        pass

    assert get_all_subclasses(Meta) == [SubMeta]
    assert get_all_subclasses(SubMeta) == []


def _make_convention(registry):
    supplier = SentinelFormat('supplier',
                              markers={'HOLD': 'KEEP', 'LEGACY-HOLD': 'KEEP',
                                       'CHECK': 'RESAMPLE'},
                              new_markers={'KEEP': 'HOLD', 'RESAMPLE': 'CHECK'})
    archive = SentinelFormat('archive',
                             markers={'SKIP': 'KEEP', 'HOLD': 'RESAMPLE'},
                             new_markers={'KEEP': 'SKIP', 'RESAMPLE': 'HOLD'})
    return HandoffConvention(registry, [supplier, archive],
                             sentinel_fields={'stock', 'cost'})


def test_make_sentinel_registry():
    registry = SentinelRegistry('corrections')
    keep = make_sentinel('KEEP', registry=registry)
    assert keep is make_sentinel('KEEP', registry=registry)
    assert keep is registry.get('KEEP')
    assert keep is not make_sentinel('KEEP', registry=SentinelRegistry('corrections'))
    # unregistered sentinels still never produce equivalent objects
    assert make_sentinel('KEEP') != make_sentinel('KEEP')
    assert not keep
    assert keep is copy.copy(keep)
    assert keep is copy.deepcopy(keep)
    with pytest.raises(ValueError):
        make_sentinel('X', var_name='X', registry=registry)


def test_handoff_supplier_workflow():
    registry = SentinelRegistry('corrections')
    convention = _make_convention(registry)
    KEEP = make_sentinel('KEEP', registry=registry)
    RESAMPLE = make_sentinel('RESAMPLE', registry=registry)

    R = HandoffRecord.receive('R',
                              {'stock': 'LEGACY-HOLD', 'cost': 'LEGACY-HOLD',
                               'note': 'HOLD'},
                              'supplier', convention)
    assert R['stock'] is KEEP
    assert R['cost'] is KEEP
    assert R['note'] == 'HOLD'  # plain text is not interpreted

    A, B, C = R.split(), R.split(), R.split()
    A['stock'] = RESAMPLE
    A['stock'] = KEEP  # changed away and back: still counts as written
    B['cost'] = None   # explicit empty
    C['stock'] = RESAMPLE

    # export is non-destructive: received notation and modified flags survive
    assert R.export('supplier') == {'stock': 'LEGACY-HOLD', 'cost': 'LEGACY-HOLD',
                                    'note': 'HOLD'}
    assert A.export('archive') == {'stock': 'SKIP', 'cost': 'LEGACY-HOLD',
                                   'note': 'HOLD'}
    assert A.modified_fields == frozenset({'stock'})

    M = A.merge(B)
    assert M['stock'] is KEEP
    assert M['cost'] is None
    assert M.export('supplier') == {'stock': 'HOLD', 'cost': None, 'note': 'HOLD'}
    assert M.export('archive') == {'stock': 'SKIP', 'cost': None, 'note': 'HOLD'}
    # R itself is still returned with the notation it was received in
    assert R.export('supplier') == {'stock': 'LEGACY-HOLD', 'cost': 'LEGACY-HOLD',
                                    'note': 'HOLD'}

    # A continues editing its own copy after M was produced
    A['stock'] = RESAMPLE

    # checkpoints cross processes as plain data (no module-path resolution)
    payloads = {name: json.loads(json.dumps(record.checkpoint()))
                for name, record in [('M', M), ('A', A), ('C', C)]}

    registry2 = SentinelRegistry('corrections')
    convention2 = _make_convention(registry2)
    restored = {}
    for name in ['C', 'M', 'A']:  # restore in any order
        restored[name] = HandoffRecord.restore(payloads[name], convention2)

    # the plugin declares its sentinels only after the restore
    KEEP2 = make_sentinel('KEEP', registry=registry2)
    RESAMPLE2 = make_sentinel('RESAMPLE', registry=registry2)
    assert restored['M']['stock'] is KEEP2
    assert restored['A']['stock'] is RESAMPLE2

    M2 = restored['M']
    snapshot = (M2.fields, M2.modified_fields,
                json.dumps(M2.checkpoint(), sort_keys=True))

    merged = M2.merge(restored['A'])
    assert merged['stock'] is RESAMPLE2
    assert merged['cost'] is None
    assert merged.export('supplier')['stock'] == 'CHECK'
    assert merged.export('archive')['stock'] == 'HOLD'

    # a merged record can be distributed and merged again
    D = merged.split()
    D['note'] = 'reviewed'
    assert merged.merge(D)['note'] == 'reviewed'

    # A and C now hold identical business values, but merging C conflicts
    assert restored['A'].fields == restored['C'].fields
    with pytest.raises(MergeConflictError) as excinfo:
        M2.merge(restored['C'])
    assert "'R'" in str(excinfo.value) and "'stock'" in str(excinfo.value)

    # neither merge attempt modified the restored M
    assert (M2.fields, M2.modified_fields,
            json.dumps(M2.checkpoint(), sort_keys=True)) == snapshot


def test_handoff_archive_receive_roundtrip():
    registry = SentinelRegistry('corrections')
    convention = _make_convention(registry)
    KEEP = make_sentinel('KEEP', registry=registry)
    RESAMPLE = make_sentinel('RESAMPLE', registry=registry)

    rec = HandoffRecord.receive('ARC', {'stock': 'SKIP', 'cost': 'HOLD'},
                                'archive', convention)
    assert rec['stock'] is KEEP
    assert rec['cost'] is RESAMPLE
    # unmodified fields keep the received notation in any export
    assert rec.export('archive') == {'stock': 'SKIP', 'cost': 'HOLD'}
    assert rec.export('supplier') == {'stock': 'SKIP', 'cost': 'HOLD'}
    # modified fields use the target format's new notation
    rec['stock'] = RESAMPLE
    assert rec.export('archive')['stock'] == 'HOLD'
    assert rec.export('supplier')['stock'] == 'CHECK'


def test_handoff_merge_base_errors():
    registry = SentinelRegistry('corrections')
    convention = _make_convention(registry)

    # two independently received records share no version history
    R1 = HandoffRecord.receive('R1', {'stock': 'HOLD'}, 'supplier', convention)
    R2 = HandoffRecord.receive('R2', {'stock': 'HOLD'}, 'supplier', convention)
    with pytest.raises(MergeBaseError):
        R1.merge(R2)

    # criss-cross: two independent merges of the same tips have no unique base
    base = HandoffRecord.receive('R3', {'stock': 'HOLD', 'cost': 'HOLD'},
                                 'supplier', convention)
    P, Q = base.split(), base.split()
    P['stock'] = None
    Q['cost'] = None
    M1 = P.merge(Q)
    M2 = P.merge(Q)
    with pytest.raises(MergeBaseError):
        M1.merge(M2)


def test_handoff_unknown_format_and_marker():
    registry = SentinelRegistry('corrections')
    convention = _make_convention(registry)

    with pytest.raises(UnknownFormatError) as excinfo:
        HandoffRecord.receive('R', {'stock': 'HOLD'}, 'suppler', convention)
    assert "'R'" in str(excinfo.value) and "'stock'" in str(excinfo.value)

    with pytest.raises(UnknownMarkerError) as excinfo:
        HandoffRecord.receive('R', {'stock': 'PAUSE'}, 'supplier', convention)
    assert "'R'" in str(excinfo.value) and "'stock'" in str(excinfo.value)

    R = HandoffRecord.receive('R', {'stock': 'HOLD'}, 'supplier', convention)
    with pytest.raises(UnknownFormatError):
        R.export('suppler')

    # a registered sentinel that the format has no new-notation for
    OTHER = make_sentinel('OTHER', registry=registry)
    R['stock'] = OTHER
    with pytest.raises(UnknownMarkerError) as excinfo:
        R.export('supplier')
    assert "'R'" in str(excinfo.value) and "'stock'" in str(excinfo.value)

    # the same applies when restoring a checkpoint with an unknown marker
    with pytest.raises(UnknownMarkerError) as excinfo:
        HandoffRecord.restore(R.checkpoint(), convention)
    assert "'R'" in str(excinfo.value) and "'stock'" in str(excinfo.value)


def test_handoff_set_validation():
    registry = SentinelRegistry('corrections')
    convention = _make_convention(registry)
    R = HandoffRecord.receive('R', {'stock': 'HOLD', 'cost': 'HOLD', 'note': 'HOLD'},
                              'supplier', convention)

    with pytest.raises(HandoffError):
        R['stock'] = 'HOLD'  # raw markers are wire notation, not values
    with pytest.raises(HandoffError):
        R['stock'] = make_sentinel('KEEP')  # not from the handoff registry
    with pytest.raises(KeyError):
        R['unknown'] = None

    R['cost'] = None
    assert R['cost'] is None
    R['note'] = 'HOLD'  # plain text fields accept anything
    assert R['note'] == 'HOLD'
