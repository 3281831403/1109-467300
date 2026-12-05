#  Copyright 2020 Tom Caruso & individual contributors
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.

import copy as _copy
import math as _math
import struct as _struct

from geomet.util import (
    as_bin_str as _as_bin_str,
    take as _take,
    endian_token as _endian_token
)
from geomet import wkb as _wkb


def dump(obj, dest_file, big_endian=True):
    """
    Dump GeoJSON-like `dict` to GeoPackage binary
    and write it to the `dest_file`.

    :param dict obj:
        A GeoJSON-like dictionary. It must at least the keys 'type' and
        'coordinates'.
    :param dest_file:
        Open and writable file-like object.
    :param bool big_endian:
        Specifies the endianess of the dumped object.

    :return:
    """
    dest_file.write(dumps(obj, big_endian))


def load(source_file):
    """
    Load a GeoJSON `dict` object from a ``source_file`` containing
    GeoPackage (as a byte string).

    :param source_file:
        Open and readable file-like object.

    :return:
        A GeoJSON `dict` representing the geometry read from the file.
    """
    return loads(source_file.read())


def dumps(obj, big_endian=True):
    """
    Dump a GeoJSON-like dict to a GeoPackage bytestring.


    If the dict contains a top-level 'meta' key like so:

    ```
    'meta': {'srid': 4326}
    ```
    then the srid will be added to the geopackage header, but *not*
    to the WKB geometry header.


    If the dict contains a top-level 'bbox' key like so:

    ```
    'bbox': [0, 0, 3, 3]
    ```

    Then an envelope will be added to the geopackage header
    with this information.


    If the geometry's coordinates are empty (an empty list)
    then the geopackage header's "empty" flag will be set,
    denoting that this geometry has no coordinates.

    Please note that while this library can parse geopackages
    with mixed byte orders in the header, it will only generate
    blobs with a consistent byte order (which will be correctly
    indicated). For example, it is not possible to produce a
    geopackage with a little-endian header and a big-endian WKB
    geometry

    :param dict obj:
        The geojson geometry to dump
    :param bool big_endian:
        if True, the geopackage binary will use big-endian
        byte order, little-endian otherwise.

    :return bytes:
        bytestring representing the geometry in geopackage
        format.
    """
    header = _build_geopackage_header(obj, not big_endian)
    result = _wkb._dumps(obj, big_endian, include_meta=False)
    return header + result


def loads(string):
    """
    Construct a GeoJSON `dict` from geopackage (string).

    This function strips the geopackage header from the
    string and passes the remaining WKB geometry to the
    `geomet.wkb.loads` function.

    The envelope, if present, is added to the GeoJSON as
    a key called 'bbox' as per the GeoJSON spec, [1].

    If an SRID is specified in the geopackage header
    AND the wkb header, the SRID in the geopackage header
    will take precedence and will replace that SRID
    in the returned dict.

    [1] https://tools.ietf.org/html/rfc7946#section-5

    :param bytes string:
        geopackage byte string.
    :return dict:
        GeoJSON represented the parsed geopackage binary.
    """
    blob = _decode_blob(string)
    result = _wkb.loads(iter(blob['wkb']))

    if blob['gpkg_srid']:
        result['meta'] = {'srid': int(blob['gpkg_srid'])}
        result['crs'] = _crs_for_srid(blob['gpkg_srid'])

    if blob['envelope'] is not None:
        result['bbox'] = blob['envelope']

    return result


def _crs_for_srid(srid):
    return {
        'type': 'name',
        'properties': {'name': 'EPSG%s' % srid},
    }


def _decode_blob(string):
    """
    Decode a GeoPackage blob into its constituent parts without applying any
    component-level correction.

    Both the declared GeoPackage header SRID and the SRID independently
    declared in the WKB geometry (if any) are retained so callers can audit
    the two declarations separately.

    :param bytes string: geopackage byte string.

    :return dict:
        keys ``gpkg_srid``, ``wkb_srid``, ``envelope`` (including the header
        ``envelope_indicator``), ``wkb`` (the untouched geometry bytes),
        ``empty`` and ``is_little_endian``.
    """
    string = iter(string)

    header = _as_bin_str(_take(_GeoPackage.HEADER_LEN, string))

    _check_is_valid(header)
    g, p, version, empty, envelope_indicator, is_little_endian, srid = (
        _parse_header(header)
    )

    wkb_offset = _get_wkb_offset(envelope_indicator)
    left_to_take = (wkb_offset - _GeoPackage.HEADER_LEN)
    envelope_data = _as_bin_str(_take(left_to_take, string))

    envelope = None
    if envelope_data:
        envelope = _parse_envelope(
            envelope_indicator, envelope_data, is_little_endian
        )

    wkb_data = _as_bin_str(list(string))
    wkb_srid = _parse_wkb_srid(wkb_data)

    return {
        'gpkg_srid': int(srid),
        'wkb_srid': wkb_srid,
        'envelope': envelope,
        'envelope_indicator': envelope_indicator,
        'wkb': wkb_data,
        'empty': empty,
        'is_little_endian': is_little_endian,
    }


# GeoPackage envelope indicators mapped to the names we report for them.
# 2 is "3D XYZ"; 3 also has 6 doubles but is "3D XYM", so the two cannot be
# distinguished by length alone.
_INDICATOR_TO_ENVELOPE_TYPE = {
    0: None,
    1: '2D',
    2: '3D',
    3: '3DM',
    4: '4D',
}


def _envelope_type(envelope_indicator):
    return _INDICATOR_TO_ENVELOPE_TYPE.get(envelope_indicator)


def _parse_wkb_srid(wkb_data):
    """
    Return the SRID declared inside the WKB geometry header, or ``None``.

    The GeoPackage header and the WKB geometry each carry their own optional
    SRID field; this reads only the latter.
    """
    if not wkb_data:
        return None

    endian = wkb_data[0:1]
    if endian == _wkb.BIG_ENDIAN:
        byte_order = '>'
    elif endian == _wkb.LITTLE_ENDIAN:
        byte_order = '<'
    else:
        return None

    if len(wkb_data) < _wkb_SRID_OFFSET:
        return None

    type_bytes = wkb_data[1:5]
    if byte_order == '<':
        type_bytes = type_bytes[::-1]

    _geom_type, _type_bytes, has_srid = _wkb._get_geom_type(type_bytes)
    if not has_srid or len(wkb_data) < _wkb_SRID_OFFSET + 4:
        return None

    [srid] = _struct.unpack(
        byte_order + 'i', wkb_data[_wkb_SRID_OFFSET:_wkb_SRID_OFFSET + 4]
    )
    return int(srid)


#: Byte offset of an optional WKB SRID: 1 endian byte + 4 type bytes.
_wkb_SRID_OFFSET = 5


def decode(string):
    """
    Decode a GeoPackage blob and report every declaration it carries.

    Unlike :func:`loads`, this does not collapse the two SRID declarations:
    it reports the GeoPackage header SRID, the WKB SRID (which ``loads``
    overwrites), the envelope with its stored type, and every correction
    that would change the loaded geometry.

    :param bytes string: geopackage byte string.

    :return dict:
        ``geometry`` (the same dict :func:`loads` would return),
        ``gpkg_srid``, ``wkb_srid``, ``srid_source`` (``'wkb'``,
        ``'geopackage'`` or ``None``), ``bbox``, ``envelope_type``,
        ``empty``, ``corrections`` and ``observations`` (which preserves
        the WKB SRID and whether it disagreed with the header).
    """
    blob = _decode_blob(string)
    result = _wkb.loads(iter(blob['wkb']))

    note = _audit_note(blob)
    corrections = _detect_corrections(blob, result)

    if blob['gpkg_srid']:
        result['meta'] = {'srid': int(blob['gpkg_srid'])}
        result['crs'] = _crs_for_srid(blob['gpkg_srid'])

    bbox = blob['envelope']
    if bbox is not None:
        result['bbox'] = bbox

    return {
        'geometry': result,
        'gpkg_srid': blob['gpkg_srid'],
        'wkb_srid': blob['wkb_srid'],
        'srid_source': note['srid_source'],
        'bbox': bbox,
        'envelope_type': _envelope_type(blob['envelope_indicator']),
        'empty': bool(blob['empty']),
        'corrections': corrections,
        'observations': note['observations'],
    }


def _audit_note(blob):
    """
    Describe which SRID declaration is in force and what the other one says.
    """
    gpkg_srid = blob['gpkg_srid']
    wkb_srid = blob['wkb_srid']

    if gpkg_srid:
        srid_source = 'geopackage'
    elif wkb_srid:
        srid_source = 'wkb'
    else:
        srid_source = None

    observations = {}
    if wkb_srid is not None:
        observations['wkb_srid'] = wkb_srid
        if srid_source == 'geopackage' and int(wkb_srid) != int(gpkg_srid):
            observations['wkb_srid_differs'] = True

    return {
        'srid_source': srid_source,
        'observations': observations,
    }


def _detect_corrections(blob, geometry):
    """
    Report the component-level corrections available for this blob.

    Each correction names exactly one component and a reason. Missing
    observations (for example an unobserved Z) are reported, never invented.
    """
    corrections = []
    envelope = blob['envelope']
    indicator = blob['envelope_indicator']

    # A 2D envelope cannot report Z even when every vertex carries one.
    # Check this first so a 2D envelope on a 3D geometry yields one coherent
    # XYZ correction instead of separate 2D extent complaints.
    if indicator == 1 and _has_z(geometry):
        corrections.append({
            'component': 'envelope',
            'reason': '2D envelope does not report measured Z',
            'current': envelope,
            'corrected': _measured_bounds_3d(geometry),
            'envelope_type': '3D',
            'source': 'vertices',
        })
    elif envelope is not None:
        measured = _measured_bounds(geometry, indicator)
        if measured is None:
            pass
        elif not _bounds_contain(envelope, measured):
            corrections.append({
                'component': 'envelope',
                'reason': 'declared envelope is narrower than the geometry',
                'current': envelope,
                'corrected': measured,
                'source': 'vertices',
            })
        elif _envelope_is_wider(envelope, measured):
            corrections.append({
                'component': 'envelope',
                'reason': 'declared envelope is wider than the geometry',
                'current': envelope,
                'corrected': measured,
                'source': 'vertices',
            })

    if blob['gpkg_srid'] and blob['wkb_srid'] is not None:
        if int(blob['gpkg_srid']) != int(blob['wkb_srid']):
            corrections.append({
                'component': 'crs',
                'reason': 'geometry declares a different SRID than the header',
                'current': _crs_for_srid(blob['gpkg_srid']),
                'declared_wkb_srid': int(blob['wkb_srid']),
                'source': 'wkb',
            })

    return corrections


def _coordinates(geometry):
    """Yield every vertex tuple for a GeoJSON geometry."""
    geom_type = geometry.get('type')
    if geom_type == 'GeometryCollection':
        for member in geometry.get('geometries', []):
            for vertex in _coordinates(member):
                yield vertex
    else:
        coordinates = geometry.get('coordinates', [])
        for vertex in _iter_vertices(coordinates):
            yield vertex


def _iter_vertices(coordinates):
    if not coordinates:
        return
    first = coordinates[0]
    if isinstance(first, (int, float)):
        yield tuple(coordinates)
        return
    for item in coordinates:
        for vertex in _iter_vertices(item):
            yield vertex


def _vertex_dims(geometry):
    dims = None
    for vertex in _coordinates(geometry):
        length = len(vertex)
        if dims is None:
            dims = length
        elif length != dims:
            raise ValueError(
                "Geometry has vertices with different dimensionalities: "
                "%d and %d" % (dims, length)
            )
    return dims


def _has_z(geometry):
    return _vertex_dims(geometry) in (3, 4)


def _measured_bounds(geometry, envelope_indicator):
    """Return measured bounds matching the envelope's declared layout."""
    if envelope_indicator in (2, 3):
        return _measured_bounds_3d(geometry)
    if envelope_indicator == 4:
        return _measured_bounds_4d(geometry)
    return _measured_bounds_2d(geometry)


def _min_max(geometry, index):
    values = [vertex[index] for vertex in _coordinates(geometry)]
    if not values:
        return None
    return min(values), max(values)


def _bounds_for_length(geometry, length, has_z, has_m):
    """
    Build an envelope of the requested length from measured vertices.

    Returns ``None`` when the requested dimension was not observed, so a
    missing Z/M is never filled with a placeholder zero.
    """
    dims = _vertex_dims(geometry)

    if length == 4:
        if dims is None or dims < 2:
            return None
        return _flatten_bounds(_bounds_pairs(geometry, 2), length)

    if length == 6:
        if not has_m and not has_z:
            return None
        if dims is None or dims < 3:
            return None
        return _flatten_bounds(_bounds_pairs(geometry, 3), length)

    if length == 8:
        if dims is None or dims < 4:
            return None
        return _flatten_bounds(_bounds_pairs(geometry, 4), length)

    return None


def _bounds_pairs(geometry, dims):
    return [_min_max(geometry, i) for i in range(dims)]


def _flatten_bounds(pairs, length):
    """
    Flatten per-dimension ``(min, max)`` pairs into the GeoPackage envelope
    ordering: ``minx, maxx, miny, maxy, [minz, maxz,] [minm, maxm]``.
    """
    values = []
    for pair in pairs[:length // 2]:
        values.extend(pair)
    return tuple(values)


def _measured_bounds_2d(geometry):
    return _bounds_for_length(geometry, 4, False, False)


def _measured_bounds_3d(geometry):
    return _bounds_for_length(geometry, 6, True, False)


def _measured_bounds_4d(geometry):
    return _bounds_for_length(geometry, 8, True, True)


def _bounds_contain(declared, measured):
    """True when ``declared`` contains ``measured`` on every shared axis."""
    shared = min(len(declared), len(measured))
    pairs = shared // 2
    for i in range(pairs):
        if declared[2 * i] > measured[2 * i]:
            return False
        if declared[2 * i + 1] < measured[2 * i + 1]:
            return False
    return True


def _envelope_is_wider(declared, measured):
    """True when ``declared`` exceeds ``measured`` on any shared axis."""
    shared = min(len(declared), len(measured))
    pairs = shared // 2
    for i in range(pairs):
        if declared[2 * i] < measured[2 * i] or \
                declared[2 * i + 1] > measured[2 * i + 1]:
            return True
    return False


#: Components a correction is allowed to change. Each one is applied in
#: isolation; the permissions of one component never pass down to a nested
#: field that happens to share the same name.
CORRECTION_COMPONENTS = ('envelope', 'crs', 'geometry')


def _to_web_mercator(vertex):
    """
    Convert a WGS 84 ``(x, y[, z])`` vertex to EPSG:3857 metres.

    Z is carried through unchanged when present; it is never synthesized.
    """
    x, y = vertex[0], vertex[1]
    radius = 6378137.0
    mx = _math.radians(x) * radius
    my = radius * _math.log(
        _math.tan(_math.pi / 4 + _math.radians(y) / 2)
    )
    if len(vertex) > 2:
        return (mx, my) + tuple(vertex[2:])
    return (mx, my)


#: Coordinate conversions that may be applied as part of a document.
COORDINATE_CONVERSIONS = {
    # WGS 84 longitude/latitude (degrees) -> Web Mercator (metres).
    'EPSG:4326->EPSG:3857': _to_web_mercator,
}


def _get_conversion(name):
    conversion = COORDINATE_CONVERSIONS.get(name)
    if conversion is None:
        raise ValueError("Unknown coordinate conversion '%s'" % name)
    return conversion


def build_correction(document, approved):
    """
    Turn an approved correction document into a validated plan.

    ``document`` is either :func:`decode` output or a sequence of correction
    records like the ones it reports. An approved plan must name each
    component explicitly; a bare ``{'component': 'geometry'}`` does not
    implicitly authorize its ``bbox``, ``meta`` or ``crs`` neighbours:

    >>> plan = [{'component': 'envelope',
    ...          'applied': True}]

    :param dict document:
        decoded blob metadata (see :func:`decode`).
    :param list approved:
        approved correction records.

    :return list:
        normalized plan entries with ``component``, ``fields``, ``applied``.
    """
    if isinstance(document, dict):
        available = document.get('corrections', [])
    elif document is None:
        available = []
    else:
        available = list(document)

    approved = _approved_as_list(approved)
    plan = []
    for record in approved:
        component = record.get('component')
        if component not in CORRECTION_COMPONENTS:
            raise ValueError(
                "Correction component must be one of %s, got %r"
                % (CORRECTION_COMPONENTS, component)
            )
        fields = _fields_for_component(component, record)
        entry = dict(record)
        entry.update({
            'component': component,
            'fields': fields,
            'applied': bool(record.get('applied', True)),
        })
        plan.append(entry)
    return plan


def _approved_as_list(approved):
    if isinstance(approved, dict):
        if 'approved' in approved:
            approved = approved['approved']
        else:
            approved = [approved]
    return list(approved or [])


def _fields_for_component(component, record):
    """
    Return the exact fields a component correction may touch.

    ``crs`` may change only the top-level ``meta``/``crs``; it may not reach
    into ``geometry``. ``geometry`` may change vertices only; it may not
    reach into a nested ``bbox`` or ``crs``.
    """
    if component == 'envelope':
        return ['bbox']
    if component == 'crs':
        return ['crs', 'meta']
    if component == 'geometry':
        return ['coordinates', 'geometries']
    # Unreachable given validation above.
    raise ValueError("Unknown component '%s'" % component)


def apply_correction(document, plan, conversion=None):
    """
    Apply an approved correction plan without ever crossing components.

    Returns ``(geometry, readback)`` where ``readback`` is
    ``{'origin': {...}, 'applied': {...}, 'warnings': [...]}``. The
    ``readback`` is also written into the geometry as ``'correction'`` so a
    rebuilt blob can be read back later.

    Only fields the plan lists are touched. In particular an ``crs``
    correction will not rewrite a WKB SRID inside ``geometry``, and a
    ``geometry`` conversion will not rewrite the reported envelope.

    :param dict document: :func:`decode` output.
    :param list plan: approved records or :func:`build_correction` output.
    :param str conversion: optional key in :data:`COORDINATE_CONVERSIONS`.
    """
    document = _require_decoded(document)
    records = _normalize_plan(plan, document)

    geometry = _deep_copy(document['geometry'])
    readback = {
        'origin': {
            'gpkg_srid': document['gpkg_srid'],
            'wkb_srid': document['wkb_srid'],
            'bbox': document['bbox'],
            'envelope_type': document['envelope_type'],
        },
        'header_srid': document['gpkg_srid'],
        'applied': [],
        'warnings': [],
    }

    for record in records:
        if not record.get('applied', True):
            continue
        component = record['component']

        if component == 'envelope':
            envelope_type = _apply_envelope(geometry, document, record)
            readback['applied'].append({
                'component': 'envelope',
                'fields': ['bbox'],
                'bbox': geometry['bbox'],
                'envelope_type': envelope_type,
            })

        elif component == 'geometry':
            applied = _apply_geometry(geometry, record, conversion)
            if applied:
                readback['applied'].append(applied)

        elif component == 'crs':
            _apply_crs(geometry, readback, record)
            readback['applied'].append({
                'component': 'crs',
                'fields': ['crs', 'meta'],
                'srid': readback['header_srid'],
            })

    _warn_stale_envelope(geometry, readback)
    geometry['correction'] = readback
    return geometry, readback


def _apply_geometry(geometry, record, conversion):
    """
    Apply an approved geometry change: explicit coordinates or a conversion.

    ``None`` is returned when the record carried no geometry change at all.
    An approved ``coordinates`` payload replaces vertices; it is never used
    to synthesize an unobserved dimension.
    """
    if record.get('coordinates') is not None:
        geometry['coordinates'] = _copy.deepcopy(record['coordinates'])
        if record.get('type'):
            geometry['type'] = record['type']
        return {
            'component': 'geometry',
            'fields': ['coordinates'],
            'dimensions': _vertex_dims(geometry),
        }

    if record.get('geometries') is not None:
        geometry['geometries'] = _copy.deepcopy(record['geometries'])
        return {
            'component': 'geometry',
            'fields': ['geometries'],
            'dimensions': _vertex_dims(geometry),
        }

    if conversion is None:
        return None

    converter = _get_conversion(conversion)
    if not _convert_coordinates(geometry, converter):
        return None
    return {
        'component': 'geometry',
        'fields': ['coordinates', 'geometries'],
        'conversion': conversion,
        'dimensions': _vertex_dims(geometry),
    }


def _warn_stale_envelope(geometry, readback):
    """
    Flag an envelope that a coordinate or CRS change has invalidated.

    The envelope is not silently recomputed: its component was not approved.
    A CRS change leaves the numbers untouched but relocates the geometry,
    so the same envelope no longer describes the same place.
    """
    if 'bbox' not in geometry or geometry.get('bbox') is None:
        return
    applied = {entry['component'] for entry in readback['applied']}

    if 'crs' in applied:
        if 'envelope' not in applied:
            readback['warnings'].append(
                'envelope remains in the prior CRS; re-index before reuse'
            )
        return

    if 'geometry' not in applied:
        return
    measured = _measured_bounds_2d(geometry)
    if measured is not None and not _bounds_contain(
            geometry['bbox'], measured):
        readback['warnings'].append(
            'envelope was not approved for change and no longer matches '
            'the corrected geometry'
        )


def _require_decoded(document):
    if not isinstance(document, dict) or 'geometry' not in document:
        raise ValueError(
            "apply_correction requires decode() output with a 'geometry' "
            "entry; use decode() first"
        )
    return document


def _normalize_plan(plan, document):
    if isinstance(plan, dict):
        plan = [plan]
    records = []
    for record in plan:
        if 'fields' not in record:
            record = build_correction(document, [record])[0]
        records.append(record)
    return records


def _deep_copy(value):
    return _copy.deepcopy(value)


def _apply_envelope(geometry, document, record):
    """Apply an approved envelope and return the resulting envelope type."""
    target = record.get('to')
    if target is None:
        target = record.get('corrected')
    if target is None:
        target = _measured_envelope_for(geometry, document, record)
    if target is None:
        raise ValueError(
            "Envelope correction has no approved envelope and none could "
            "be measured from the geometry"
        )
    geometry['bbox'] = tuple(target)
    envelope_type = record.get('envelope_type')
    if envelope_type is None:
        envelope_type = _envelope_type_for_length(len(target))
    return envelope_type or document.get('envelope_type')


def _envelope_type_for_length(length):
    """Map a stored envelope length (4/6/8) to the reportable type name."""
    if length == 4:
        return '2D'
    if length == 6:
        return '3D'
    if length == 8:
        return '4D'
    return None


def _measured_envelope_for(geometry, document, record):
    indicator = record.get('envelope_indicator')
    if indicator is None:
        envelope_type = record.get('envelope_type')
        indicator = _indicator_for_type(
            envelope_type or document.get('envelope_type')
        )
    if indicator is None:
        return None
    return _measured_bounds(geometry, indicator)


def _indicator_for_type(envelope_type):
    for indicator, name in _INDICATOR_TO_ENVELOPE_TYPE.items():
        if name == envelope_type:
            return indicator
    return None


def _convert_coordinates(geometry, converter):
    """Apply ``converter`` to every vertex, in place."""
    geom_type = geometry.get('type')

    def convert(vertex):
        return tuple(converter(tuple(vertex)))

    if geom_type == 'GeometryCollection':
        for member in geometry.get('geometries', []):
            _convert_coordinates(member, converter)
        return True

    coordinates = geometry.get('coordinates')
    if coordinates is None:
        return False

    first = coordinates[0] if coordinates else None
    if isinstance(first, (int, float)):
        geometry['coordinates'] = list(convert(coordinates))
        return True

    for i, item in enumerate(coordinates):
        coordinates[i] = _convert_nested(item, convert)
    return True


def _convert_nested(item, convert):
    if not item:
        return item
    first = item[0]
    if isinstance(first, (int, float)):
        return list(convert(item))
    return [_convert_nested(child, convert) for child in item]


def _apply_crs(geometry, readback, record):
    srid = record.get('to')
    if srid is None:
        srid = record.get('srid')
    if srid is None:
        raise ValueError("CRS correction must name a target SRID in 'to'")

    numeric_srid = _srid_number(srid)
    geometry['meta'] = {'srid': numeric_srid}
    geometry['crs'] = _crs_for_srid(numeric_srid)
    readback['header_srid'] = numeric_srid


def _srid_number(value):
    """Normalize ``4326``, ``'EPSG4326'`` or ``'EPSG:4326'`` to an integer."""
    if isinstance(value, int):
        return value
    text = str(value).replace('EPSG:', '').replace('EPSG', '')
    return int(text)


def dumps_corrected(geometry, big_endian=True):
    """
    Serialize a corrected geometry to a GeoPackage blob.

    Unlike :func:`dumps` this never copies the WKB geometry's SRID from the
    top-level ``meta``: a corrected document's outer CRS must not silently
    become a WKB SRID. The WKB keeps the SRID its own metadata declared in
    the original blob, and the ``correction`` readback is never serialized.
    """
    readback = geometry.get('correction') or {}
    origin_srid = readback.get('origin', {}).get('wkb_srid')
    header_srid = readback.get('header_srid')
    if header_srid is None:
        header_srid = (geometry.get('meta') or {}).get('srid')

    header_obj = {
        'coordinates': geometry.get('coordinates', geometry.get('geometries')),
        'type': geometry.get('type'),
    }
    if geometry.get('bbox'):
        header_obj['bbox'] = geometry['bbox']
    if header_srid:
        header_obj['meta'] = {'srid': int(header_srid)}

    header = _build_geopackage_header(header_obj, not big_endian)

    wkb_obj = dict(geometry)
    # The outer interpretation lives in the header, not in the WKB.
    wkb_obj.pop('crs', None)
    wkb_obj.pop('correction', None)
    wkb_obj.pop('meta', None)
    wkb_obj.pop('bbox', None)
    if origin_srid is not None:
        wkb_obj['meta'] = {'srid': int(origin_srid)}

    result = _wkb._dumps(wkb_obj, big_endian, include_meta=True)
    return header + result


def _crs_name(value):
    """Extract a normalized EPSG label from a ``crs``-style value."""
    if value is None:
        return None
    if isinstance(value, int):
        return 'EPSG%s' % value
    value = str(value)
    if value.startswith('EPSG:'):
        return 'EPSG' + value[5:]
    return value


def plan_reindex(windows, source_crs, target_crs, seen_crs=None,
                 conversion=None):
    """
    Decide which registered query windows must be re-indexed for a correction.

    Spatial index candidates are registered against the CRS each endpoint
    accepts. A window only stays signed off when its registered CRS equals
    the corrected CRS and no coordinate conversion is in play. A change of
    outer CRS relocates the whole geometry, and windows in the old CRS must
    not be reused or subtracted from windows in the new CRS.

    Each window may carry its own ``crs``; absent that, it is assumed to be
    registered under ``source_crs``.

    :param windows: sequence of records with ``label`` and ``bbox`` (plus
        optional ``crs``).
    :param source_crs: CRS the windows were registered under.
    :param target_crs: CRS the corrected data declares.
    :param seen_crs: CRS a candidate was actually selected under, when known.
    :param conversion: optional conversion name; any conversion forces a
        full re-index.

    :return dict:
        ``deferred`` (windows still covered by the prior sign-off),
        ``reindex`` (windows that must be rebuilt), ``crs_changed``,
        ``crs_before`` and ``crs_after``.
    """
    source = _crs_name(source_crs)
    target = _crs_name(target_crs)
    seen = _crs_name(seen_crs) if seen_crs is not None else source

    crs_changed = target is not None and target != source

    reindex = []
    deferred = []
    for window in windows:
        window_crs = _crs_name(window.get('crs')) if window.get('crs') \
            is not None else source
        record = {
            'label': window.get('label'),
            'bbox': window.get('bbox'),
            'crs_before': window_crs,
            'crs_after': target,
        }
        reason = _reindex_reason(window_crs, source, target, seen, conversion)
        if reason is None:
            record['reason'] = 'window unchanged under signed-off CRS'
            deferred.append(record)
        else:
            record['reason'] = reason
            reindex.append(record)

    return {
        'crs_changed': crs_changed,
        'conversion': conversion,
        'crs_before': source,
        'crs_after': target,
        'deferred': deferred,
        'reindex': reindex,
    }


def _reindex_reason(window_crs, source, target, seen, conversion):
    """Return why a window must be rebuilt, or ``None`` if it may stand."""
    if window_crs != source or seen != source:
        return 'window or candidate was selected under a different CRS'
    if target is None:
        return None
    if target != window_crs:
        return 'outer CRS changed; old numeric window cannot be reused'
    if conversion is not None:
        return 'coordinate conversion changes the stored coordinates'
    return None


def query_window(geometry, window, window_crs=None, geometry_crs=None):
    """
    Select a geometry by its actual vertices within a closed query window.

    The area of interest is ``[minx, miny, maxx, maxy]``. When the geometry's
    declared CRS differs from the window's registered CRS the two numeric
    spaces must not be compared directly; a ``ValueError`` is raised instead
    of returning a misleading ``False``.

    :return bool: whether any vertex lies inside the window.
    """
    if geometry_crs is not None and window_crs is not None:
        if _crs_name(geometry_crs) != _crs_name(window_crs):
            raise ValueError(
                "Cannot test a %s geometry in a %s query window; convert "
                "coordinates or re-index first"
                % (_crs_name(geometry_crs), _crs_name(window_crs))
            )

    minx, miny, maxx, maxy = window[0], window[1], window[2], window[3]
    for vertex in _coordinates(geometry):
        if minx <= vertex[0] <= maxx and miny <= vertex[1] <= maxy:
            return True
    return False


def select_and_query(blobs, window, window_crs=None, approved_srid=None,
                     conversion=None, big_endian=True, two_step=True):
    """
    Run the original two-step fetch: envelope first, then actual vertices.

    The header envelope is only a candidate filter. A blob whose header
    envelope intersects the window is confirmed by :func:`query_window`
    against its actual vertices, so a too-wide envelope cannot produce a
    false positive. Every blob that is handed back is re-read and its
    envelope and vertices are checked against the window again, so selection
    and delivery can be compared.

    ``approved_srid`` is the CRS the data was approved under. A blob whose
    header or WKB declares another SRID is reported in ``mismatched``; its
    numeric envelope is never trusted against the window.

    When an approved ``conversion`` is given, each blob's envelope and
    vertices are converted to the target CRS and ``window`` is interpreted
    in that CRS. The delivered readback carries the corrected geometry and
    records the conversion in ``correction``.

    :param blobs: sequence of GeoPackage byte strings.
    :param window: ``[minx, miny, maxx, maxy]`` in ``window_crs`` (or in the
        conversion target CRS when ``conversion`` is given).
    :param window_crs: CRS the window is registered under.
    :param approved_srid: CRS the data was approved under.
    :param conversion: optional key in :data:`COORDINATE_CONVERSIONS`.
    :param bool two_step: when ``False``, skip the envelope pre-filter (the
        actual-vertex step alone runs).

    :return dict:
        ``candidates`` (labels kept by the envelope pre-filter), ``selected``
        (labels confirmed by actual vertices), ``delivered`` (labels whose
        rebuilt readback still matches), ``mismatched`` and ``readbacks``.
    """
    window_crs = window_crs or approved_srid
    approved = _crs_name(approved_srid) if approved_srid is not None else None
    target_crs = _crs_name(
        _conversion_target(conversion) or window_crs)
    candidates = []
    selected = []
    delivered = []
    mismatched = []
    readbacks = {}

    for label, blob in enumerate(blobs):
        decoded = decode(blob)
        declared = decoded['gpkg_srid'] or decoded['wkb_srid']
        geom_crs = _crs_name(declared) if declared is not None else None

        geometry, readback = _prepare_geometry(decoded, conversion)
        envelope = _candidate_envelope(
            decoded['bbox'], geometry, conversion)

        if two_step:
            if not _window_intersects_envelope(window, envelope):
                continue
            candidates.append(label)

        if approved is not None and geom_crs not in (None, approved):
            mismatched.append(label)
            continue
        if conversion is None and target_crs is not None \
                and geom_crs not in (None, target_crs):
            mismatched.append(label)
            continue

        if not query_window(geometry, window, target_crs, target_crs):
            continue
        selected.append(label)

        rebuilt = dumps_corrected(geometry, big_endian)
        reread = decode(rebuilt)
        if not query_window(
                reread['geometry'], window, target_crs, target_crs):
            mismatched.append(label)
        else:
            delivered.append(label)
        readbacks[label] = rebuilt

    return {
        'candidates': candidates,
        'selected': selected,
        'delivered': delivered,
        'mismatched': sorted(set(mismatched)),
        'readbacks': readbacks,
    }


def _prepare_geometry(decoded, conversion):
    """
    Return the geometry to test and the readback that describes it.

    With an approved conversion both the ``geometry`` and ``crs``
    components are approved together: the vertices are converted and the
    outer CRS is updated to the conversion target, so the rebuilt blob is
    internally consistent and can be read back. Without a conversion the
    decoded geometry is used as-is.
    """
    if conversion is not None:
        target = _conversion_target(conversion)
        envelope = _converted_envelope(decoded['bbox'], conversion)
        envelope_record = {'component': 'envelope', 'applied': False}
        if envelope is not None:
            envelope_record = {
                'component': 'envelope', 'to': envelope,
                'envelope_type': _envelope_type_for_length(len(envelope)),
            }
        return apply_correction(
            decoded,
            [{'component': 'geometry'}, envelope_record,
             {'component': 'crs', 'to': target}],
            conversion=conversion)
    geometry = dict(decoded['geometry'])
    geometry['correction'] = {'origin': {}, 'applied': [], 'warnings': []}
    return geometry, geometry['correction']


def _conversion_target(conversion):
    if conversion is None:
        return None
    return _crs_name(conversion.split('->')[-1])


def _candidate_envelope(envelope, geometry, conversion):
    """
    Envelope used by the pre-filter, in the same CRS as the query window.

    With a conversion the prepared geometry's envelope is already expressed
    in the target CRS; otherwise the stored envelope is used unchanged.
    """
    if conversion is None:
        return envelope
    return geometry.get('bbox', envelope)


def _converted_envelope(envelope, conversion):
    if envelope is None or conversion is None or len(envelope) < 4:
        return envelope
    converter = _get_conversion(conversion)
    minx, miny = converter((envelope[0], envelope[2]))
    maxx, maxy = converter((envelope[1], envelope[3]))
    # Z/M bounds are carried through untouched; they are not observed in
    # the coordinate conversion and must not be recomputed here.
    return (minx, maxx, miny, maxy) + tuple(envelope[4:])


def _window_intersects_envelope(window, envelope):
    if envelope is None:
        return False
    return (envelope[0] <= window[2] and envelope[1] >= window[0]
            and envelope[2] <= window[3] and envelope[3] >= window[1])


class _GeoPackage:
    """
    Much more information on geopackage structure
    can be found here: http://www.geopackage.org/spec/#gpb_format
    """
    # The ascii letter 'G'
    MAGIC1 = 0x47
    # The ascii letter 'P'
    MAGIC2 = 0x50
    VERSION1 = 0x00
    HEADER_LEN = 8
    HEADER_PACK_FMT = "BBBBI"
    ENVELOPE_2D_LEN = 32
    ENVELOPE_3D_LEN = 48
    ENVELOPE_4D_LEN = 64
    ENVELOPE_MASK = 0b00001111
    EMPTY_GEOM_MASK = 0b00011111
    ENDIANNESS_MASK = 0b00000001


# map the "envelope indicator" integer we get out of the geopackage header
# to the dimensionality of the envelope.
# more info here: http://www.geopackage.org/spec/#gpb_format
# in the "flags" section, bits 3, 2, 1.
_indicator_to_dim = {
    0: 0,
    1: 4,
    2: 6,
    3: 6,
    4: 8,
}

# Map the dimensionality of our envelope to the indicator
# integer we will use in the geopackage binary header.
# because we have no way to tell between Z and M values,
# if the geometry has 3 dimensions we default to assume Z.
_dim_to_indicator = {
    0: 0,
    4: 1,
    6: 2,
    8: 4
}


def is_valid(data):
    """
    Check if the data represents a valid geopackage
    geometry. Input can be either the full geometry or
    just the header.

    :param bytes data:
        bytes representing the geopackage binary.

    :return (bool, str):
        Is the geopackage valid, if not, string describing why
    """
    g, p, version, _, envelope_indicator, _, _ = _parse_header(data[:8])
    if (g != _GeoPackage.MAGIC1) or (p != _GeoPackage.MAGIC2):
        return False, "Missing Geopackage header magic bytes"
    if version != _GeoPackage.VERSION1:
        return False, "Geopackage version must be 0"
    if (envelope_indicator < 0) or (envelope_indicator > 4):
        return False, "Envelope indicator must be between 0-4"
    return True, ""


def _header_is_little_endian(header):
    """
    Check to see if the header is encoded
    as little endian or big endian.

    Either the entire binary blob or
    just the header can be passed in.

    :param bytes header:
        geopackage header or binary blob

    :return bool: is the header little endian
    """
    (flags,) = _struct.unpack("B", header[3:4])
    return flags & _GeoPackage.ENDIANNESS_MASK


def _parse_header(header):
    """
    Extracts all information from the GeoPackage header,
    including the "magic" GP bytes. Returns the fields
    to allow validation of the GeoPackage's structure.
    Also accepts the full binary blob as input.

    :param header:
        the header or the full geometry.

    :return 7-tuple:
        all attributes stored in the binary header.
    """
    is_little_endian = _header_is_little_endian(header)
    fmt = _endian_token(is_little_endian) + _GeoPackage.HEADER_PACK_FMT

    g, p, version, flags, srid = _struct.unpack(
        fmt, header[:_GeoPackage.HEADER_LEN]
    )
    empty, envelope_indicator, endianness = _parse_flags(flags)
    return g, p, version, empty, envelope_indicator, endianness, srid


def _parse_flags(flags):
    """
    Parse the bits in the "flags" byte
    of the geopackage header to retrieve
    useful information. We specifically parse
    the endianness, the envelope indicator,
    and the "empty" flag.

    Much more info can be found in
    the documentation [1].

    [1] http://www.geopackage.org/spec/#gpb_format
    :param byte flags:
        The "flags" byte of a geopackage header.

    :return tuple:
    """
    endianness = flags & _GeoPackage.ENDIANNESS_MASK
    envelope_indicator = (flags & _GeoPackage.ENVELOPE_MASK) >> 1
    empty = (flags & _GeoPackage.EMPTY_GEOM_MASK) >> 4
    return empty, envelope_indicator, endianness


def _build_flags(empty, envelope_indicator, is_little_endian=1):
    """
    Create the "flags" byte which goes into
    the geopackage header. Much more info
    can be found in the documentation [1].

    [1] http://www.geopackage.org/spec/#gpb_format

    :param int empty:
        0 or 1 indicating whether the geometry is empty.
        True and False also work as expected.
    :param int envelope_indicator:
        indicates the dimensionality of the envelope.
    :param int is_little_endian:
        0 or 1 (or False / True) indicating
        whether the header should be
        little-endian encoded.

    :return byte:
        geopackage header flags
    """
    flags = 0b0
    if empty:
        flags = (flags | 1) << 3
    if envelope_indicator:
        flags = flags | envelope_indicator

    return (flags << 1) | is_little_endian


def _build_geopackage_header(obj, is_little_endian):
    """
    Create the geopackage header for the input object.
    Looks for a 'bbox' key on the geometry to use
    for an envelope, and a 'meta' key with an
    SRID to encode into the header.

    :param dict obj:
        a geojson object
    :param bool is_little_endian:
        which endianness to use when
        encoding the data.

    :return bytes: geopackage header.
    """
    # Collect geometry metadata.
    empty = 1 if len(obj['coordinates']) == 0 else 0
    envelope = obj.get('bbox', [])
    srid = obj.get('meta', {}).get('srid', 0)

    try:
        envelope_indicator = _dim_to_indicator[len(envelope)]
    except KeyError:
        raise ValueError("Bounding box must be of length 2*n where "
                         "n is the number of dimensions represented "
                         "in the contained geometries.")

    pack_args = [
        _GeoPackage.MAGIC1,
        _GeoPackage.MAGIC2,
        _GeoPackage.VERSION1,
        # This looks funny, but _build_flags wants a 1 or 0 for
        # "little endian" because it uses it to `or` with the bits.
        # Conveniently, in Python, False == 0 and True == 1, so
        # we can pass the boolean right in and it works as expected.
        _build_flags(empty, envelope_indicator, is_little_endian),
        srid
    ]

    pack_fmt = _endian_token(is_little_endian) + _GeoPackage.HEADER_PACK_FMT

    # This has no effect if we have a 0 envelope indicator.
    pack_fmt += ('d' * _indicator_to_dim[envelope_indicator])
    pack_args.extend(envelope)

    return _struct.pack(pack_fmt, *pack_args)


def _check_is_valid(data):
    """
    Raise if the header is not valid geopackage.

    :param bytes data: Geopackage data or header.

    :return None:
    """
    valid, reason = is_valid(data)
    if not valid:
        raise ValueError("Could not read Geopackage geometry "
                         "because of errors: " + reason)


def _get_wkb_offset(envelope_indicator):
    """
    Get the full byte offset at which the WKB geometry lies
    in the geopackage geometry.

    :param int envelope_indicator:
        indicates the dimensionality of the envelope.

    :return int:
        number of bytes until the beginning of the
        WKB geometry.

    """
    base_len = _GeoPackage.HEADER_LEN
    return (base_len * _indicator_to_dim[envelope_indicator]) + base_len


def _parse_envelope(envelope_indicator, envelope, is_little_endian):
    """
    Parse a geopackage envelope bytestring into an n-tuple
    of floats.

    :param int envelope_indicator:
        indicates the dimensionality of the envelope.
    :param bytes envelope:
        Bytestring of the envelope values.
    :param bool is_little_endian:
        how to pack the bytes in the envelope.

    :return tuple[float]: Geometry envelope.
    """
    pack_fmt = _endian_token(is_little_endian)
    pack_fmt += ('d' * _indicator_to_dim[envelope_indicator])
    return _struct.unpack(pack_fmt, envelope)
