""" Unit tests for ebmlite.quarantine, the retention/quarantine planner. """

import json
import os
import tempfile
import unittest

from ebmlite import encoding
from ebmlite.core import parseSchema
from ebmlite import quarantine
from ebmlite.tools import quarantine_ebml


SCHEMA_XML = """
<Schema>
    <MasterElement name="DeviceSegment" id="0x81" multiple="1">
        <UIntegerElement name="DeviceID" id="0x82" mandatory="1" multiple="0"/>
        <MasterElement name="CalibrationList" id="0x83" multiple="0">
            <MasterElement name="TempCalibration" id="0x84" multiple="0">
                <UIntegerElement name="CalID" id="0x85" mandatory="1"
                                 multiple="0"/>
                <StringElement name="Units" id="0x86" mandatory="1"
                               multiple="0"/>
            </MasterElement>
            <MasterElement name="PressureCalibration" id="0x87"
                           multiple="0">
                <UIntegerElement name="CalID" id="0x85" mandatory="1"
                                 multiple="0"/>
                <StringElement name="Units" id="0x86" mandatory="1"
                               multiple="0"/>
            </MasterElement>
        </MasterElement>
        <MasterElement name="Reading" id="0x88" multiple="1">
            <UIntegerElement name="ReadingID" id="0x89" mandatory="1"
                             multiple="0"/>
            <UIntegerElement name="TempCalibrationIDRef" id="0x8A"
                             multiple="1"/>
            <UIntegerElement name="PressureCalibrationIDRef" id="0x8B"
                             multiple="1"/>
        </MasterElement>
    </MasterElement>
</Schema>
"""


def leaf(name, value):
    """ A fixture leaf node: (kind, element name, scalar value). """
    return ('L', name, value)


def master(name, *children):
    """ A fixture master node: (kind, element name, child node list). """
    return ('M', name, list(children))


def encodeNode(schema, node):
    """ Encode one fixture node to raw EBML, bypassing the library's
        multiplicity checks so fixtures can deliberately contain duplicated
        single-occurrence elements (as a real malformed-but-readable volume
        would).
    """
    kind, name, body = node
    cls = schema[name]
    if kind == 'L':
        return cls.encode(body)
    payload = b''.join(encodeNode(schema, child) for child in body)
    return (encoding.encodeId(cls.id)
            + encoding.encodeSize(len(payload)) + payload)


def encodeDocument(schema, *roots):
    return b''.join(encodeNode(schema, node) for node in roots)


def tempCalibration(calId, units="degC"):
    children = [leaf('CalID', calId)]
    if units is not None:
        children.append(leaf('Units', units))
    return master('TempCalibration', *children)


def pressureCalibration(calId, units="Pa"):
    children = [leaf('CalID', calId)]
    if units is not None:
        children.append(leaf('Units', units))
    return master('PressureCalibration', *children)


def reading(readingId, tempRefs=(), pressureRefs=()):
    children = [leaf('ReadingID', readingId)]
    children.extend(leaf('TempCalibrationIDRef', ref) for ref in tempRefs)
    children.extend(leaf('PressureCalibrationIDRef', ref)
                    for ref in pressureRefs)
    return master('Reading', *children)


def device(deviceId, calibrations, readings):
    return master('DeviceSegment',
                  leaf('DeviceID', deviceId),
                  master('CalibrationList', *calibrations),
                  *readings)


class QuarantineTestBase(unittest.TestCase):

    def setUp(self):
        self.schema = parseSchema(SCHEMA_XML,
                                  name='test_quarantine_schema',
                                  reload=True)

    def load(self, *devices):
        return self.schema.loads(encodeDocument(self.schema, *devices))

    def allByName(self, doc, name):
        return [el for el in quarantine._walk(doc) if el.name == name]

    def firstByName(self, doc, name):
        return self.allByName(doc, name)[0]

    def readingOffset(self, doc, readingId):
        for element in self.allByName(doc, 'Reading'):
            for child in element:
                if child.name == 'ReadingID' and child.value == readingId:
                    return element.offset
        raise KeyError(readingId)

    def calibrationOffset(self, doc, className, calId):
        for element in self.allByName(doc, className):
            for child in element:
                if child.name == 'CalID' and child.value == calId:
                    return element.offset
        raise KeyError((className, calId))

    def tableEntry(self, deviceId, readings=(), calibrations=(), children=()):
        entry = {'id': deviceId}
        if readings:
            entry['readings'] = list(readings)
        if calibrations:
            entry['calibrations'] = list(calibrations)
        if children:
            entry['children'] = list(children)
        return entry

    def deviceSegment(self, doc, deviceId):
        for segment in self.allByName(doc, 'DeviceSegment'):
            for child in segment:
                if child.name == 'DeviceID' and child.value == deviceId:
                    return segment
        raise KeyError(deviceId)


class TestSealedReadingKeepsCalibration(QuarantineTestBase):
    """ Two complete, single-occurrence temperature calibrations v1/v2; the
        first reading is sealed and references v1, the second is removable and
        references v2. v1 and the sealed reading must be retained; v2 and the
        second reading are quarantined.
    """

    def setUp(self):
        super().setUp()
        self.doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        self.v1Off = self.calibrationOffset(self.doc, 'TempCalibration', 1)
        self.v2Off = self.calibrationOffset(self.doc, 'TempCalibration', 2)
        self.r1Off = self.readingOffset(self.doc, 101)
        self.r2Off = self.readingOffset(self.doc, 102)

    def testPlan(self):
        entry = self.tableEntry(
            1,
            readings=[
                {'offset': self.r1Off, 'weight': 10, 'quarantinable': False},
                {'offset': self.r2Off, 'weight': 20},
            ],
            calibrations=[{'offset': self.v1Off}, {'offset': self.v2Off}])

        plan = quarantine.planRetention(self.doc, [entry])[0]

        self.assertEqual(plan.weight, 10)
        self.assertIn(self.r1Off, plan.retained)
        self.assertIn(self.v1Off, plan.retained)
        self.assertNotIn(self.r2Off, plan.retained)
        self.assertNotIn(self.v2Off, plan.retained)
        self.assertIn(self.v2Off, plan.receipt.quarantinedOffsets())
        self.assertIn(self.r2Off, plan.receipt.quarantinedOffsets())
        self.assertNotIn(self.v1Off, plan.receipt.quarantinedOffsets())

    def testOnlyListedSubtreesRemoved(self):
        entry = self.tableEntry(
            1,
            readings=[
                {'offset': self.r1Off, 'weight': 10, 'quarantinable': False},
                {'offset': self.r2Off, 'weight': 20},
            ],
            calibrations=[{'offset': self.v1Off}, {'offset': self.v2Off}])
        plan = quarantine.planRetention(self.doc, [entry])[0]

        allOffsets = {el.offset for el in quarantine._walk(self.doc)}
        removedSubtrees = set()
        for root in plan.quarantinedRoots:
            removedSubtrees.update(el.offset for el in quarantine._walk(root))
        self.assertEqual(allOffsets - plan.retained, removedSubtrees)
        self.assertEqual(plan.retained | removedSubtrees, allOffsets)

    def testOriginalVolumeStillVerifies(self):
        # The source volume is readable with the old check even though it
        # carries two single-occurrence calibration boxes.
        raw = encodeDocument(
            self.schema,
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        self.assertTrue(self.schema.verify(raw))


class TestHigherWeightSwitch(QuarantineTestBase):
    """ Both readings are removable; the higher-weight reading also uses a
        pressure calibration. The plan switches to it only when the pressure
        calibration can be kept.
    """

    def build(self, pressureUnits="Pa"):
        return self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2),
                    pressureCalibration(10, pressureUnits)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,), pressureRefs=(10,))]))

    def testHigherWeightWinsWhenPressureKept(self):
        doc = self.build()
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        p1 = self.calibrationOffset(doc, 'PressureCalibration', 10)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)

        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 10},
                      {'offset': r2, 'weight': 20}],
            calibrations=[{'offset': v1}, {'offset': v2},
                          {'offset': p1}])
        plan = quarantine.planRetention(doc, [entry])[0]

        self.assertEqual(plan.weight, 20)
        self.assertIn(r2, plan.retained)
        self.assertIn(v2, plan.retained)
        self.assertIn(p1, plan.retained)
        self.assertNotIn(r1, plan.retained)
        self.assertNotIn(v1, plan.retained)

    def testFallsBackWhenPressureCannotBeKept(self):
        # The pressure calibration lacks its mandatory Units, so it can never
        # be retained; the high-weight reading is therefore impossible.
        doc = self.build(pressureUnits=None)
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        p1 = self.calibrationOffset(doc, 'PressureCalibration', 10)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)

        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 10},
                      {'offset': r2, 'weight': 20}],
            calibrations=[{'offset': v1}, {'offset': v2},
                          {'offset': p1}])
        plan = quarantine.planRetention(doc, [entry])[0]

        self.assertEqual(plan.weight, 10)
        self.assertIn(r1, plan.retained)
        self.assertIn(v1, plan.retained)
        self.assertNotIn(r2, plan.retained)


class TestNoSolutionAndIndependentDevices(QuarantineTestBase):
    """ v1 is missing mandatory Units. A sealed reading references v1, so no
        legal plan exists for device A, even though v2 (and device B) carry an
        equal Units value and a same-named calibration. Device B's own table is
        still accepted.
    """

    def setUp(self):
        super().setUp()
        self.doc = self.load(
            device(1,
                   [tempCalibration(1, units=None), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]),
            device(2,
                   [tempCalibration(1)],
                   [reading(201, tempRefs=(1,))]))
        self.v1 = self.calibrationOffset(self.doc, 'TempCalibration', 1)
        self.r1 = self.readingOffset(self.doc, 101)
        self.r2 = self.readingOffset(self.doc, 102)
        self.bR1 = self.readingOffset(self.doc, 201)
        bSegment = self.deviceSegment(self.doc, 2)
        self.bV1 = next(
            el.offset for el in quarantine._walk(bSegment)
            if el.name == 'TempCalibration'
            and any(ch.name == 'CalID' and ch.value == 1 for ch in el))

    def testExplicitNoSolution(self):
        entry = self.tableEntry(
            1,
            readings=[{'offset': self.r1, 'quarantinable': False},
                      {'offset': self.r2, 'weight': 5}],
            calibrations=[{'offset': self.v1}])
        with self.assertRaises(quarantine.NoRetentionPlanError) as caught:
            quarantine.planRetention(self.doc, [entry])
        self.assertTrue(caught.exception.reasons)
        joined = ' '.join(caught.exception.reasons)
        self.assertIn('Units', joined)

    def testOtherDeviceStillAccepted(self):
        badEntry = self.tableEntry(
            1,
            readings=[{'offset': self.r1, 'quarantinable': False}],
            calibrations=[{'offset': self.v1}])
        goodEntry = self.tableEntry(
            2,
            readings=[{'offset': self.bR1, 'weight': 9}],
            calibrations=[{'offset': self.bV1}])

        with self.assertRaises(quarantine.NoRetentionPlanError):
            quarantine.planRetention(self.doc, [badEntry])

        plan = quarantine.planRetention(self.doc, [goodEntry])[0]
        self.assertEqual(plan.deviceId, 2)
        self.assertEqual(plan.weight, 9)
        self.assertIn(self.bR1, plan.retained)
        self.assertIn(self.bV1, plan.retained)

    def testExternalFieldsCannotSubstitute(self):
        # Device B's calibration is complete with identical Units; references
        # resolve only within the same device, so A still has no solution.
        entry = self.tableEntry(
            1,
            readings=[{'offset': self.r1, 'quarantinable': False},
                      {'offset': self.r2, 'weight': 5}],
            calibrations=[{'offset': self.v1}])
        with self.assertRaises(quarantine.NoRetentionPlanError):
            quarantine.planRetention(self.doc, [entry])


class TestTieBreakByOffset(QuarantineTestBase):
    """ Equal-weight alternatives keep the element at the smaller offset. """

    def testTieBreak(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)

        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 7},
                      {'offset': r2, 'weight': 7}],
            calibrations=[{'offset': v1}, {'offset': v2}])
        plan = quarantine.planRetention(doc, [entry])[0]

        self.assertEqual(plan.weight, 7)
        self.assertLess(min(r1, r2), max(r1, r2))
        self.assertIn(min(r1, r2), plan.retained)
        self.assertNotIn(max(r1, r2), plan.retained)


class TestReceipt(QuarantineTestBase):

    def testReceiptTracesReferencesAndPositions(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2),
                    pressureCalibration(10)],
                   [reading(101, tempRefs=(1,), pressureRefs=(10,)),
                    reading(102, tempRefs=(2,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        p1 = self.calibrationOffset(doc, 'PressureCalibration', 10)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)

        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 10, 'quarantinable': False},
                      {'offset': r2, 'weight': 20}],
            calibrations=[{'offset': v1}, {'offset': v2},
                          {'offset': p1}])
        plan = quarantine.planRetention(doc, [entry])[0]
        receipt = plan.receipt

        refs = receipt.referencesFor(r1)
        byName = {ref['name']: ref for ref in refs}
        self.assertEqual(byName['TempCalibrationIDRef']['resolved_offsets'],
                         [v1])
        self.assertEqual(
            byName['PressureCalibrationIDRef']['resolved_offsets'], [p1])
        self.assertEqual(byName['TempCalibrationIDRef']['calibration'],
                         'TempCalibration')
        self.assertEqual(
            byName['PressureCalibrationIDRef']['calibration'],
            'PressureCalibration')

        cals = {c['offset']: c for c in receipt.calibrations}
        self.assertTrue(cals[v1]['complete'])
        self.assertTrue(cals[v2]['complete'])
        self.assertEqual(cals[v1]['referenced_by'], [r1])
        self.assertIn(v2, receipt.quarantinedOffsets())
        self.assertIn(v1, receipt.retainedOffsets())

        serialized = json.dumps(receipt.toDict())
        self.assertIn('quarantined', serialized)
        self.assertIn('resolved_offsets', serialized)

    def testUnresolvedReferenceRecorded(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1)],
                   [reading(101, tempRefs=(99,))]))
        r1 = self.readingOffset(doc, 101)
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 10,
                       'quarantinable': False}],
            calibrations=[{'offset': v1}])

        # The sealed reading references a calibration number that does not
        # exist in this device, so no plan can satisfy it.
        with self.assertRaises(quarantine.NoRetentionPlanError):
            quarantine.planRetention(doc, [entry])

        roles = quarantine._mergeRoles(None)
        segment = self.deviceSegment(doc, 1)
        calibrations = [el for el in quarantine._walk(segment)
                        if quarantine._isCalibration(el, roles)]
        readElement = next(el for el in quarantine._walk(segment)
                           if el.offset == r1)
        records = quarantine._collectReferences(readElement, calibrations,
                                                roles)
        self.assertEqual(records[0]['resolved_offsets'], [])


class TestExtractionAndVerify(QuarantineTestBase):

    def testRetainedBytesVerifyAndRebuild(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]),
            device(2,
                   [tempCalibration(3)],
                   [reading(201, tempRefs=(3,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)

        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 10, 'quarantinable': False},
                      {'offset': r2, 'weight': 20}],
            calibrations=[{'offset': v1}, {'offset': v2}])
        plan = quarantine.planRetention(doc, [entry])[0]

        self.assertTrue(quarantine.verifyPlan(plan))

        retainedDoc = self.schema.loads(quarantine.extractRetained(plan))
        retainedCals = self.allByName(retainedDoc, 'TempCalibration')
        self.assertEqual(len(retainedCals), 1)
        self.assertEqual(retainedCals[0].value[0].value, 1)
        retainedReadings = self.allByName(retainedDoc, 'Reading')
        self.assertEqual(len(retainedReadings), 1)
        self.assertEqual(retainedReadings[0].value[0].value, 101)

        rebuilt = quarantine.extractDocument(doc, [plan])
        rebuiltDoc = self.schema.loads(rebuilt)
        self.assertEqual(len(self.allByName(rebuiltDoc, 'DeviceSegment')), 2)
        self.assertTrue(self.schema.verify(rebuilt))

    def testWriteRetainedToStream(self):
        from io import BytesIO

        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)
        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'quarantinable': False},
                      {'offset': r2, 'weight': 20}],
            calibrations=[{'offset': v1}, {'offset': v2}])
        plan = quarantine.planRetention(doc, [entry])[0]

        stream = BytesIO()
        written = quarantine.writeRetained(plan, stream)
        self.assertEqual(written, len(stream.getvalue()))
        self.assertTrue(self.schema.verify(stream.getvalue()))


class TestMultiClassReferences(QuarantineTestBase):

    def testOneReadingReferencesSeveralCalibrationClasses(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), pressureCalibration(10)],
                   [reading(101, tempRefs=(1,), pressureRefs=(10,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        p1 = self.calibrationOffset(doc, 'PressureCalibration', 10)
        r1 = self.readingOffset(doc, 101)

        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 3}],
            calibrations=[{'offset': v1}, {'offset': p1}])
        plan = quarantine.planRetention(doc, [entry])[0]

        self.assertIn(r1, plan.retained)
        self.assertIn(v1, plan.retained)
        self.assertIn(p1, plan.retained)

        # Even with the whole calibration list offered for removal, a sealed
        # reading that needs both classes forces the list (and reading) to stay.
        calList = self.firstByName(doc, 'CalibrationList')
        blocked = quarantine.planDevice(
            self.deviceSegment(doc, 1),
            self.tableEntry(
                1,
                readings=[{'offset': r1, 'weight': 3,
                           'quarantinable': False}],
                children=[{'offset': calList.offset}]),
            self.schema)
        self.assertIn(calList.offset, blocked.retained)
        self.assertIn(r1, blocked.retained)
        self.assertIn(v1, blocked.retained)
        self.assertIn(p1, blocked.retained)

    def testWholeSubtreeRemoval(self):
        # The list holds two single-occurrence boxes, so retaining it is
        # structurally illegal. Only the whole list is offered for quarantine
        # (the individual boxes are not listed), so the unique legal move is
        # removing the list together with the reading it leaves unsatisfied.
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,))]))
        r1 = self.readingOffset(doc, 101)
        calList = self.firstByName(doc, 'CalibrationList')

        plan = quarantine.planDevice(
            self.deviceSegment(doc, 1),
            self.tableEntry(
                1,
                readings=[{'offset': r1, 'weight': 1}],
                children=[{'offset': calList.offset}]),
            self.schema)
        self.assertNotIn(calList.offset, plan.retained)
        self.assertNotIn(r1, plan.retained)
        self.assertEqual(plan.weight, 0)

        # Only the table-listed whole subtree was removed, and the retained
        # bytes still verify.
        self.assertEqual([root.offset for root in plan.quarantinedRoots],
                         [calList.offset, r1])
        self.assertTrue(quarantine.verifyPlan(plan))

    def testSealedDescendantBlocksAncestorRemoval(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        calList = self.firstByName(doc, 'CalibrationList')

        # The whole list is offered for removal, but the sealed reading pins
        # its calibration; the legal optimum removes only the second box and
        # reading, leaving the list in place.
        plan = quarantine.planDevice(
            self.deviceSegment(doc, 1),
            self.tableEntry(
                1,
                readings=[{'offset': r1, 'quarantinable': False},
                          {'offset': r2, 'weight': 4}],
                calibrations=[{'offset': v1}, {'offset': v2}],
                children=[{'offset': calList.offset}]),
            self.schema)
        self.assertIn(calList.offset, plan.retained)
        self.assertIn(r1, plan.retained)
        self.assertIn(v1, plan.retained)
        self.assertNotIn(r2, plan.retained)
        self.assertNotIn(v2, plan.retained)
        self.assertTrue(quarantine.verifyPlan(plan))


class TestUnlistedReadingsAndTables(QuarantineTestBase):

    def testUnlistedReadingPinsItsCalibration(self):
        # r101 is not in the quarantine table at all, so it must be retained;
        # the calibration it references therefore cannot be quarantined even
        # though that calibration is listed as removable.
        doc = self.load(
            device(1,
                   [tempCalibration(1)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(1,))]))
        r2 = self.readingOffset(doc, 102)
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)

        plan = quarantine.planDevice(
            self.deviceSegment(doc, 1),
            self.tableEntry(1,
                            readings=[{'offset': r2, 'weight': 5}],
                            calibrations=[{'offset': v1}]),
            self.schema)
        self.assertIn(v1, plan.retained)
        self.assertIn(self.readingOffset(doc, 101), plan.retained)

        # Both readings appear in the receipt; the unlisted one is marked as
        # non-quarantinable and its reference chain is recorded.
        readingRows = {row['offset']: row for row in plan.receipt.readings}
        unlisted = readingRows[self.readingOffset(doc, 101)]
        self.assertFalse(unlisted['listed'])
        self.assertFalse(unlisted['quarantinable'])
        self.assertTrue(unlisted['retained'])
        self.assertEqual(
            unlisted['references'][0]['resolved_offsets'], [v1])

    def testWrappedTableAndIndependentDevices(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]),
            device(2,
                   [tempCalibration(3)],
                   [reading(201, tempRefs=(3,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)

        table = {'devices': [
            self.tableEntry(
                1,
                readings=[{'offset': r1, 'quarantinable': False},
                          {'offset': r2, 'weight': 20}],
                calibrations=[{'offset': v1}, {'offset': v2}])]}
        plans = quarantine.planRetention(doc, table)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].deviceId, 1)
        self.assertIn(v1, plans[0].retained)
        self.assertNotIn(v2, plans[0].retained)

    def testOffsetBasedDeviceLocation(self):
        doc = self.load(
            device(7,
                   [tempCalibration(1)],
                   [reading(101, tempRefs=(1,))]))
        segment = self.deviceSegment(doc, 7)
        r1 = self.readingOffset(doc, 101)
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        entry = {'offset': segment.offset,
                 'readings': [{'offset': r1, 'weight': 3}],
                 'calibrations': [{'offset': v1}]}
        plan = quarantine.planRetention(doc, [entry])[0]
        self.assertEqual(plan.deviceId, 7)
        self.assertEqual(plan.weight, 3)


class TestRepeatedPlanning(QuarantineTestBase):

    def testRepeatedPlansAreIdentical(self):
        doc = self.load(
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        v1 = self.calibrationOffset(doc, 'TempCalibration', 1)
        v2 = self.calibrationOffset(doc, 'TempCalibration', 2)
        r1 = self.readingOffset(doc, 101)
        r2 = self.readingOffset(doc, 102)
        entry = self.tableEntry(
            1,
            readings=[{'offset': r1, 'weight': 10, 'quarantinable': False},
                      {'offset': r2, 'weight': 20}],
            calibrations=[{'offset': v1}, {'offset': v2}])

        first = quarantine.planRetention(doc, [entry])[0]
        second = quarantine.planRetention(doc, [entry])[0]
        self.assertEqual(first.retained, second.retained)
        self.assertEqual(first.weight, second.weight)


CLI_SCHEMA_XML = SCHEMA_XML.replace(
    '<Schema>',
    '<Schema><MasterElement name="EBML" id="0x1A45DFA3" multiple="0">'
    '<StringElement name="DocType" id="0x4282" default="quar_cli" '
    'multiple="0" mandatory="1"/></MasterElement>', 1)


class TestQuarantineCli(QuarantineTestBase):

    def setUp(self):
        super().setUp()
        self.cliSchema = parseSchema(CLI_SCHEMA_XML,
                                     name='test_quarantine_cli_schema',
                                     reload=True)

    def runCli(self, argv):
        oldArgv = __import__('sys').argv
        __import__('sys').argv = ['quarantine-ebml'] + argv
        try:
            quarantine_ebml.main()
        finally:
            __import__('sys').argv = oldArgv

    def testCliWritesOutputAndReceipt(self):
        raw = encodeDocument(
            self.cliSchema,
            device(1,
                   [tempCalibration(1), tempCalibration(2)],
                   [reading(101, tempRefs=(1,)),
                    reading(102, tempRefs=(2,))]))
        doc = self.cliSchema.loads(raw)

        def calOffset(calId):
            return self.calibrationOffset(doc, 'TempCalibration', calId)

        table = [{
            'id': 1,
            'readings': [
                {'offset': self.readingOffset(doc, 101), 'weight': 10,
                 'quarantinable': False},
                {'offset': self.readingOffset(doc, 102), 'weight': 20}],
            'calibrations': [{'offset': calOffset(1)},
                             {'offset': calOffset(2)}]}]

        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, 'source.ebml')
            schemaFile = os.path.join(tmp, 'schema.xml')
            tableFile = os.path.join(tmp, 'table.json')
            output = os.path.join(tmp, 'retained.ebml')
            receiptFile = os.path.join(tmp, 'receipt.json')
            with open(source, 'wb') as handle:
                handle.write(raw)
            with open(schemaFile, 'w', encoding='utf-8') as handle:
                handle.write(CLI_SCHEMA_XML)
            with open(tableFile, 'w', encoding='utf-8') as handle:
                json.dump(table, handle)

            self.runCli([source, schemaFile, tableFile,
                         '-o', output, '-r', receiptFile, '-c'])

            retained = open(output, 'rb').read()
            self.assertTrue(self.cliSchema.verify(retained))
            retainedDoc = self.cliSchema.loads(retained)
            self.assertEqual(
                len(self.allByName(retainedDoc, 'TempCalibration')), 1)
            receipt = json.load(open(receiptFile, encoding='utf-8'))
            self.assertEqual(receipt[0]['device']['id'], 1)
            self.assertTrue(
                any(row['name'] == 'Reading' for row in receipt[0]['readings']))


if __name__ == "__main__":
    unittest.main()
