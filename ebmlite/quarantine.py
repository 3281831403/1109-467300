"""
Tools for planning the quarantine (removal) of whole EBML sub-elements from
independent "device" segments while guaranteeing that what remains is both
structurally legal (per the schema's ``mandatory``/``multiple`` declarations)
and referentially intact (every retained reading can resolve every one of its
calibration references to a retained calibration of the same device).

The original document is parsed exactly once; all planning operates on the
resulting element tree, so alternative retention choices never re-read the
source stream. Retention decisions apply only to whole sub-elements explicitly
listed in a quarantine table; elements not listed are always retained.
"""

__all__ = ['QuarantineError', 'NoRetentionPlanError', 'QuarantinePlan',
           'RetentionReceipt', 'planRetention', 'planDevice',
           'extractRetained', 'writeRetained', 'extractDocument',
           'verifyPlan', 'DEFAULT_ROLES']

from typing import Any, Dict, List, Optional, Tuple

from . import encoding
from .core import Document, MasterElement, Schema
from .decoding import decodeIDLength, decodeIntLength


# Default element-name conventions used when no explicit role mapping is given.
DEFAULT_ROLES = {
    # Leaf elements whose value identifies the device a segment belongs to.
    'device_id': ('DeviceID', 'RecorderSerial'),
    # Leaf elements holding a calibration's identifying number.
    'calibration_id': ('CalID',),
    # Explicit mapping of reference element name to calibration master name.
    'references': {},
}

# Suffixes, in order, stripped from a reference element name to derive the
# calibration class it points at.
_REF_SUFFIXES = ('CalibrationIDRef', 'CalibrationRef', 'IDRef', 'Ref')


class QuarantineError(Exception):
    """ Base class for errors raised while planning element quarantine. """


class NoRetentionPlanError(QuarantineError):
    """ Raised when no legal retention plan exists for a device segment, i.e.
        every candidate leaves the structure invalid or strands a reference
        from a reading that must be retained.
    """
    def __init__(self, message: str, reasons: Optional[List[str]] = None):
        super().__init__(message)
        self.reasons = list(reasons or [])


class RetentionReceipt:
    """ The receipt ("回条") accompanying a retention plan. It records, using
        offsets into the original stream:

        * every reading, all of its calibration references and where each
          reference genuinely resolves;
        * every calibration, its identifying number and completeness;
        * every quarantined element's original location;
        * every retained element's original location.

        Receipts are plain data built from one read of the source and can be
        serialized via :meth:`toDict`.
    """

    def __init__(self, deviceId: Any, deviceName: Optional[str],
                 deviceOffset: int):
        self.deviceId = deviceId
        self.deviceName = deviceName
        self.deviceOffset = deviceOffset
        self.retained = []        # type: List[Dict[str, Any]]
        self.quarantined = []     # type: List[Dict[str, Any]]
        self.readings = []        # type: List[Dict[str, Any]]
        self.calibrations = []    # type: List[Dict[str, Any]]
        self.unresolved = []      # type: List[Dict[str, Any]]

    def referencesFor(self, readingOffset: int) -> List[Dict[str, Any]]:
        """ Return all reference records made by the reading at `readingOffset`.
        """
        for reading in self.readings:
            if reading['offset'] == readingOffset:
                return reading['references']
        raise KeyError("No reading at offset %r" % readingOffset)

    def quarantinedOffsets(self) -> List[int]:
        """ Original offsets of every quarantined element. """
        return [item['offset'] for item in self.quarantined]

    def retainedOffsets(self) -> List[int]:
        """ Original offsets of every retained element. """
        return [item['offset'] for item in self.retained]

    def toDict(self) -> Dict[str, Any]:
        """ Return a JSON-serializable representation of the receipt. """
        return {
            'device': {'id': self.deviceId,
                       'name': self.deviceName,
                       'offset': self.deviceOffset},
            'retained': list(self.retained),
            'quarantined': list(self.quarantined),
            'readings': list(self.readings),
            'calibrations': list(self.calibrations),
            'unresolved': list(self.unresolved),
        }


class QuarantinePlan:
    """ The highest-weight legal retention plan for one independent device
        segment.

        :ivar deviceElement: the segment's root master element.
        :ivar retained: offsets of every retained element.
        :ivar quarantinedRoots: table-listed elements removed as whole subtrees.
        :ivar weight: summed weight of the retained readings.
        :ivar receipt: the :class:`RetentionReceipt`.
        :ivar schema: the schema used for structural checks.
    """

    def __init__(self, deviceElement: MasterElement, retained: set,
                 quarantinedRoots: List[Any], weight: int,
                 receipt: RetentionReceipt, schema: Schema):
        self.deviceElement = deviceElement
        self.retained = set(retained)
        self.quarantinedRoots = list(quarantinedRoots)
        self.weight = weight
        self.receipt = receipt
        self.schema = schema

    @property
    def deviceId(self) -> Any:
        return self.receipt.deviceId

    def isRetained(self, element) -> bool:
        """ Is the given element part of the retained output? """
        return element.offset in self.retained

    def toDict(self) -> Dict[str, Any]:
        return {'weight': self.weight, 'receipt': self.receipt.toDict()}

    def __repr__(self) -> str:
        return ("<QuarantinePlan device=%r weight=%d retained=%d "
                "quarantined=%d>" %
                (self.deviceId, self.weight, len(self.retained),
                 len(self.quarantinedRoots)))


# ==============================================================================
# Element tree helpers
# ==============================================================================


def _walk(element):
    """ Yield the element itself followed by every descendant, depth-first.
        Works on a `Document` as well as any master element.
    """
    yield element
    if isinstance(element, MasterElement):
        for child in element:
            for descendant in _walk(child):
                yield descendant


def _indexElements(root) -> Dict[int, Any]:
    """ Map every element offset in a subtree (root included) to its element.
    """
    return {el.offset: el for el in _walk(root)}


def _named(element, names: Tuple[str, ...]) -> bool:
    return getattr(element, 'name', None) in names


def _findDeviceId(element: MasterElement,
                  idNames: Tuple[str, ...]) -> Optional[Any]:
    """ Return the value of the first device-ID leaf within a segment. """
    for child in _walk(element):
        if _named(child, idNames):
            return child.value
    return None


def _locateDevice(document: Document, entry: Dict[str, Any],
                  roles: Dict[str, Any], offsetIndex: Dict[int, Any]):
    """ Find the device segment described by one quarantine-table entry. """
    if entry.get('offset') is not None:
        element = offsetIndex.get(entry['offset'])
        if element is None:
            raise QuarantineError(
                "Quarantine table names unknown element offset %d"
                % entry['offset'])
        return element

    targetId = entry.get('id')
    if targetId is None:
        raise QuarantineError(
            "Quarantine table entry has neither 'id' nor 'offset': %r" % entry)

    idNames = tuple(roles['device_id'])
    for root in document:
        if not isinstance(root, MasterElement):
            continue
        foundId = _findDeviceId(root, idNames)
        if foundId is not None and foundId == targetId:
            return root

    raise QuarantineError(
        "No device segment found for quarantine table entry %r" % entry)


# ==============================================================================
# Calibration references
# ==============================================================================


def _isCalibration(element, roles: Dict[str, Any]) -> bool:
    """ A calibration is a master element whose own direct children include a
        calibration-ID leaf (so container masters such as a calibration list
        are not themselves mistaken for calibrations).
    """
    if not isinstance(element, MasterElement):
        return False
    return any(_named(child, tuple(roles['calibration_id']))
               for child in element)


def _calibrationId(element: MasterElement,
                   roles: Dict[str, Any]) -> Optional[Any]:
    for child in element:
        if _named(child, tuple(roles['calibration_id'])):
            return child.value
    return None


def _isReference(element, roles: Dict[str, Any]) -> bool:
    name = getattr(element, 'name', None)
    if name in roles['references']:
        return True
    return isinstance(name, str) and name.endswith('CalibrationIDRef')


def _referenceClass(element, roles: Dict[str, Any],
                    calibrationNames: Tuple[str, ...]) -> Optional[str]:
    """ Derive the calibration master name a reference points at. """
    name = element.name
    explicit = roles['references'].get(name)
    if explicit is not None:
        return explicit

    key = name
    for suffix in _REF_SUFFIXES:
        if key.endswith(suffix):
            key = key[:-len(suffix)]
            break

    matches = [cname for cname in calibrationNames
               if key and (cname == key or cname.startswith(key)
                           or key in cname)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise QuarantineError(
            "Reference %r (value %r) ambiguously matches calibration "
            "classes %r; add an explicit 'references' role mapping"
            % (name, element.value, matches))
    return None


def _collectReferences(reading: MasterElement,
                       calibrations: List[Any],
                       roles: Dict[str, Any]) -> List[Dict[str, Any]]:
    """ Record every calibration reference made within a reading, along with
        every same-device calibration it genuinely resolves to.
    """
    calNames = tuple(dict.fromkeys(cal.name for cal in calibrations))
    records = []
    for leaf in _walk(reading):
        if not _isReference(leaf, roles):
            continue
        className = _referenceClass(leaf, roles, calNames)
        if className is None:
            raise QuarantineError(
                "Cannot determine the calibration class for reference %r "
                "(value %r); supply an explicit 'references' role mapping"
                % (leaf.name, leaf.value))
        targets = []
        for cal in calibrations:
            if cal.name != className:
                continue
            if _calibrationId(cal, roles) == leaf.value:
                targets.append(cal.offset)
        records.append({
            'name': leaf.name,
            'value': leaf.value,
            'calibration': className,
            'reference_offset': leaf.offset,
            'resolved_offsets': targets,
        })
    return records


def _allReadings(deviceElement: MasterElement,
                 roles: Dict[str, Any]) -> List[Any]:
    """ Every master in the segment whose own children include a calibration
        reference, i.e. every reading. Readings not named in the quarantine
        table are implicitly retained and still constrain calibration removal.
    """
    readings = []
    for element in _walk(deviceElement):
        if not isinstance(element, MasterElement):
            continue
        if any(_isReference(child, roles) for child in element):
            readings.append(element)
    return readings


# ==============================================================================
# Structural validation
# ==============================================================================


def _elementSelfValid(element, retainedOffsets: set, schema: Schema,
                      reasons: List[str]) -> None:
    """ Validate one retained element's subtree against the schema's
        direct-child ``mandatory``/``multiple`` declarations. Only retained
        children are considered; fields from elsewhere can never substitute
        for a missing mandatory child.
    """
    if not isinstance(element, MasterElement):
        return

    children = [child for child in element
                if child.offset in retainedOffsets]
    counts = {}
    for child in children:
        counts[child.id] = counts.get(child.id, 0) + 1

    for childId, count in counts.items():
        cls = schema.elements.get(childId)
        if cls is None:
            continue
        if not cls.multiple and count > 1:
            reasons.append(
                "Element %r (ID 0x%X) occurs %d times under %r but is not "
                "permitted to repeat"
                % (cls.name, childId, count, element.name))

    for childId in (element.children or set()):
        cls = schema.elements.get(childId)
        if cls is None:
            continue
        if cls.mandatory and childId not in counts:
            reasons.append(
                "Mandatory element %r (ID 0x%X) is missing under %r"
                % (cls.name, childId, element.name))

    for child in children:
        _elementSelfValid(child, retainedOffsets, schema, reasons)


def _readingSatisfied(referenceRecords: List[Dict[str, Any]],
                      retainedOffsets: set) -> bool:
    """ A retained reading is valid only if every reference resolves to at
        least one retained calibration. A reference that never resolved in the
        original can never be satisfied.
    """
    for record in referenceRecords:
        if not any(offset in retainedOffsets
                   for offset in record['resolved_offsets']):
            return False
    return True


# ==============================================================================
# Planning
# ==============================================================================


def _asNodeList(value: List[Any], kind: str) -> List[Dict[str, Any]]:
    """ Normalize a table section (readings/calibrations/children) into
        offset/weight/quarantinable records.
    """
    nodes = []
    for item in value or []:
        if isinstance(item, int):
            nodes.append({'offset': item, 'kind': kind, 'weight': 0,
                          'quarantinable': True})
        elif isinstance(item, dict):
            nodes.append({
                'offset': item['offset'],
                'kind': kind,
                'weight': int(item.get('weight', 0)),
                'quarantinable': bool(item.get('quarantinable',
                                        not item.get('sealed', False))),
            })
        else:
            raise QuarantineError(
                "Unsupported quarantine table item: %r" % (item,))
    return nodes


def _mergeRoles(roles: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = {key: (dict(value) if isinstance(value, dict) else tuple(value))
              for key, value in DEFAULT_ROLES.items()}
    if roles:
        for key, value in roles.items():
            merged[key] = dict(value) if isinstance(value, dict) \
                else tuple(value)
    return merged


def planDevice(deviceElement: MasterElement,
               tableEntry: Dict[str, Any],
               schema: Schema,
               roles: Optional[Dict[str, Any]] = None) -> QuarantinePlan:
    """ Compute the highest-weight legal retention plan for one device segment.

        :param deviceElement: the segment's root master element, as read from
            the original document (the tree is not modified).
        :param tableEntry: the quarantine-table section applying to this
            device. Its ``readings`` carry integer retention weights; any item
            with ``quarantinable: false`` (or ``sealed: true``) must be kept.
        :param schema: the schema supplying structural declarations.
        :param roles: optional overrides for element-name role conventions.
        :raises NoRetentionPlanError: if no legal retention plan exists.
    """
    roles = _mergeRoles(roles)
    offsetIndex = _indexElements(deviceElement)

    tableNodes = (_asNodeList(tableEntry.get('readings'), 'reading')
                  + _asNodeList(tableEntry.get('calibrations'), 'calibration')
                  + _asNodeList(tableEntry.get('children'), 'child'))

    if not tableNodes:
        raise QuarantineError(
            "Quarantine table for device %r lists no removable sub-elements"
            % tableEntry.get('id'))

    nodes = []
    for record in tableNodes:
        element = offsetIndex.get(record['offset'])
        if element is None:
            raise QuarantineError(
                "Quarantine table offset %d is not inside device segment %r"
                % (record['offset'], tableEntry.get('id')))
        record['element'] = element
        nodes.append(record)

    # Deterministic search order: original header offset.
    nodes.sort(key=lambda item: item['offset'])

    # Every calibration master in the segment, keyed by offset.
    calibrations = [el for el in _walk(deviceElement)
                    if _isCalibration(el, roles)]
    calByOffset = {cal.offset: cal for cal in calibrations}

    for node in nodes:
        if node['kind'] == 'calibration' and node['offset'] not in calByOffset:
            raise QuarantineError(
                "Element at offset %d is listed as a calibration but has no "
                "direct calibration ID" % node['offset'])

    # All readings constrain retention, not just those named in the table:
    # any reading left behind must still resolve every calibration reference.
    allReadings = _allReadings(deviceElement, roles)
    references = {reading.offset:
                  _collectReferences(reading, calibrations, roles)
                  for reading in allReadings}

    subtreeOffsets = {node['offset']:
                      set(el.offset for el in _walk(node['element']))
                      for node in nodes}
    allOffsets = set(offsetIndex)

    def retainableSet(removedRoots: set) -> set:
        retained = set(allOffsets)
        for offset in removedRoots:
            retained.difference_update(subtreeOffsets[offset])
        return retained

    def feasible(removedRoots: set, reasons: List[str]) -> bool:
        retained = retainableSet(removedRoots)

        structuralReasons = []
        _elementSelfValid(deviceElement, retained, schema,
                          structuralReasons)
        if structuralReasons:
            reasons.extend(structuralReasons)
            return False

        for reading in allReadings:
            if reading.offset not in retained:
                # The reading itself was removed (possibly as a descendant of a
                # quarantined whole subtree), so it makes no demand.
                continue
            if not _readingSatisfied(references[reading.offset], retained):
                reasons.append(
                    "Retained reading at offset %d has a calibration "
                    "reference with no retained target" % reading.offset)
                return False
        return True

    # Branch-and-bound enumeration. A node is either retained or removed as a
    # whole subtree; removing an ancestor removes its listed descendants too.
    best = None  # type: Optional[Tuple[Tuple, set]]
    failureReasons = []

    def search(index: int, removedRoots: set, retainedWeight: int):
        nonlocal best, failureReasons

        if best is not None:
            upperBound = retainedWeight + sum(
                node['weight'] for node in nodes[index:]
                if node['kind'] == 'reading'
                and node['offset'] not in removedRoots)
            if upperBound < best[0][0]:
                return

        if index == len(nodes):
            reasons = []
            if feasible(removedRoots, reasons):
                removeVector = tuple(
                    1 if node['offset'] in removedRoots else 0
                    for node in nodes)
                key = (retainedWeight, removeVector)
                if best is None or _better(key, best[0]):
                    best = (key, set(removedRoots))
            elif not failureReasons:
                failureReasons = reasons
            return

        node = nodes[index]

        if any(node['offset'] in subtreeOffsets[ancestor['offset']]
               for ancestor in nodes[:index]
               if ancestor['offset'] in removedRoots):
            # An ancestor subtree was removed; this node goes with it.
            search(index + 1, removedRoots, retainedWeight)
            return

        # Retain first; equal-weight ties therefore favor retention.
        addedWeight = node['weight'] if node['kind'] == 'reading' else 0
        search(index + 1, removedRoots, retainedWeight + addedWeight)

        if node['quarantinable'] and not any(
                not other['quarantinable']
                and other['offset'] in subtreeOffsets[node['offset']]
                for other in nodes):
            search(index + 1, removedRoots | {node['offset']},
                   retainedWeight)

    search(0, set(), 0)

    if best is None:
        deviceId = tableEntry.get('id', _findDeviceId(
            deviceElement, tuple(roles['device_id'])))
        raise NoRetentionPlanError(
            "No legal retention plan exists for device segment %r"
            % deviceId, reasons=failureReasons or ['unsatisfied constraints'])

    removedRoots = best[1]
    retained = retainableSet(removedRoots)
    weight = best[0][0]

    receipt = _buildReceipt(deviceElement, tableEntry, roles,
                            {node['offset']: node for node in nodes},
                            allReadings, calibrations, references, retained)

    return QuarantinePlan(deviceElement, retained,
                          [offsetIndex[off] for off in sorted(removedRoots)],
                          weight, receipt, schema)


def _better(candidate: Tuple, incumbent: Tuple) -> bool:
    """ Compare plan keys: higher retained weight wins; ties favor keeping the
        element at the smallest original header offset (the earliest removal
        vector entry set to 1 loses).
    """
    if candidate[0] != incumbent[0]:
        return candidate[0] > incumbent[0]
    return candidate[1] < incumbent[1]


def _buildReceipt(deviceElement, tableEntry, roles, nodeByOffset,
                  allReadings, calibrations, references, retained
                  ) -> RetentionReceipt:
    deviceId = tableEntry.get('id', _findDeviceId(
        deviceElement, tuple(roles['device_id'])))
    receipt = RetentionReceipt(deviceId, tableEntry.get('name'),
                               deviceElement.offset)

    for element in _walk(deviceElement):
        record = {'name': element.name,
                  'id': '0x%X' % element.id if element.id is not None else None,
                  'offset': element.offset,
                  'size': element.size}
        if element.offset in retained:
            receipt.retained.append(record)
        else:
            receipt.quarantined.append(record)

    readingOffsets = set()
    for reading in allReadings:
        readingOffsets.add(reading.offset)
        node = nodeByOffset.get(reading.offset)
        readingRecord = {
            'offset': reading.offset,
            'name': reading.name,
            'weight': node['weight'] if node else 0,
            'retained': reading.offset in retained,
            'quarantinable': node['quarantinable'] if node else False,
            'listed': node is not None,
            'references': references[reading.offset],
        }
        receipt.readings.append(readingRecord)
        for ref in references[reading.offset]:
            if not ref['resolved_offsets']:
                receipt.unresolved.append({
                    'reading_offset': reading.offset,
                    'reference': ref['name'],
                    'value': ref['value'],
                })

    for cal in calibrations:
        reasons = []
        _elementSelfValid(cal, set(_indexElements(cal)),
                          deviceElement.schema, reasons)
        referencedBy = sorted(
            offset for offset in readingOffsets
            for ref in references[offset]
            if cal.offset in ref['resolved_offsets'])
        receipt.calibrations.append({
            'offset': cal.offset,
            'name': cal.name,
            'cal_id': _calibrationId(cal, roles),
            'complete': not reasons,
            'missing': reasons,
            'retained': cal.offset in retained,
            'referenced_by': referencedBy,
        })

    return receipt


def planRetention(document: Document,
                  quarantineTable: Any,
                  roles: Optional[Dict[str, Any]] = None
                  ) -> List[QuarantinePlan]:
    """ Plan retention independently for every device segment named in the
        quarantine table and return one :class:`QuarantinePlan` per segment,
        ordered by segment header offset. A failure in one segment never blocks
        the others, but an unresolvable segment raises
        :class:`NoRetentionPlanError` when its own turn is planned.

        Device segments are root master elements (located by ``id``/``offset``
        in the table); every other root element is left untouched.

        The table is either ``{"devices": [entry, ...]}`` or a plain list of
        device entries.
    """
    roles = _mergeRoles(roles)
    if isinstance(quarantineTable, dict):
        entries = quarantineTable.get('devices', [])
    else:
        entries = quarantineTable

    offsetIndex = _indexElements(document)
    plans = []
    for entry in entries:
        deviceElement = _locateDevice(document, entry, roles, offsetIndex)
        plans.append(planDevice(deviceElement, entry, document.schema, roles))

    plans.sort(key=lambda plan: plan.deviceElement.offset)
    return plans


# ==============================================================================
# Retained-byte extraction
# ==============================================================================


def _headerLengths(element) -> Tuple[bytes, int]:
    """ Read the element's original encoded ID bytes and the byte length of
        its size descriptor directly from the source stream.
    """
    stream = element.stream
    stream.seek(element.offset)
    firstByte = stream.read(1)
    idLength, _ = decodeIDLength(ord(firstByte))
    idBytes = firstByte + stream.read(idLength - 1)
    sizeLength, _ = decodeIntLength(ord(stream.read(1)))
    return idBytes, sizeLength


def _emitElement(element, retainedOffsets: set) -> bytes:
    """ Re-encode one retained element. Non-master elements keep their exact
        original bytes; retained masters keep their original ID/size-descriptor
        widths but get a recomputed payload of retained children.
    """
    if element.offset not in retainedOffsets:
        return b''

    if not isinstance(element, MasterElement):
        return element.getRaw()

    payload = bytearray()
    for child in element:
        payload.extend(_emitElement(child, retainedOffsets))

    idBytes, sizeLength = _headerLengths(element)
    try:
        sizeDescriptor = encoding.encodeSize(len(payload), length=sizeLength)
    except ValueError:
        # Defensive: fall back to the shortest legal descriptor. Retention
        # only shrinks payloads, so the original width normally still fits.
        sizeDescriptor = encoding.encodeSize(len(payload))
    return idBytes + sizeDescriptor + bytes(payload)


def extractRetained(plan: QuarantinePlan) -> bytes:
    """ Return the EBML bytes of the plan's retained device segment. """
    return _emitElement(plan.deviceElement, plan.retained)


def writeRetained(plan: QuarantinePlan, stream) -> int:
    """ Write the plan's retained device segment to a binary stream. """
    data = extractRetained(plan)
    stream.write(data)
    return len(data)


def extractDocument(document: Document,
                    plans: List[QuarantinePlan]) -> bytes:
    """ Rebuild a whole document, replacing each planned device segment with
        its retained subtree and leaving every other root element untouched.
    """
    plannedOffsets = {plan.deviceElement.offset: plan for plan in plans}
    output = bytearray()
    for root in document:
        plan = plannedOffsets.get(root.offset)
        if plan is None:
            output.extend(root.getRaw())
        else:
            output.extend(extractRetained(plan))
    return bytes(output)


def verifyPlan(plan: QuarantinePlan) -> bool:
    """ Confirm the retained bytes still parse cleanly under the schema,
        reusing the existing `Schema.verify` readability check.
    """
    return plan.schema.verify(extractRetained(plan))
