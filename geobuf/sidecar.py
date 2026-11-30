# -*- coding: utf-8 -*-

"""Height sidecars for lossless delivery of mixed 2D/3D GeoJSON.

The main Geobuf payload produced in sidecar mode is always an ordinary 2D
Geobuf.  It can therefore be read by older decoders that do not know anything
about this module.  Heights (and any other ordinates beyond X/Y) live in a
separate JSON document and are addressed by structural position rather than by
feature id:

    feature occurrence -> geometry child path -> ring/line/point -> vertex

Every entry also carries a signature of its 2D geometry.  The signature lets a
sidecar survive operations which change feature or ring indexes, and lets a
holder of only the old 2D payload check whether the sidecar is really paired
with it.
"""

import copy
import hashlib
import json
import os


FORMAT = 'geobuf-height-sidecar'
VERSION = 1

GEOMETRY_TYPES = ('Point', 'MultiPoint', 'LineString', 'MultiLineString',
                  'Polygon', 'MultiPolygon', 'GeometryCollection')


class GeobufSidecarError(ValueError):
    """Base class for sidecar and height-delivery errors."""


class SidecarFormatError(GeobufSidecarError):
    """The sidecar document is malformed or has an unsupported version."""


class HeightLocalizationError(GeobufSidecarError):
    """A sidecar address cannot be found in the supplied 2D geometry."""

    def __init__(self, message, feature=None, path=None, kind=None,
                 polygon=None, ring=None, line=None, position=None,
                 actual=None):
        GeobufSidecarError.__init__(self, message)
        self.feature = feature
        self.path = path
        self.kind = kind
        self.polygon = polygon
        self.ring = ring
        self.line = line
        self.position = position
        self.actual = actual


class SidecarMismatchError(HeightLocalizationError):
    """The sidecar does not belong to the supplied 2D payload."""

    def __init__(self, message, **location):
        HeightLocalizationError.__init__(self, message, **location)


class RingClosureConflictError(GeobufSidecarError):
    """A closing ring vertex disagrees with the ring's first vertex."""

    def __init__(self, message, feature=None, path=None, polygon=None,
                 ring=None, first=None, closing=None):
        GeobufSidecarError.__init__(self, message)
        self.feature = feature
        self.path = path
        self.polygon = polygon
        self.ring = ring
        self.first = first
        self.closing = closing


class SidecarPairingReport(object):
    """Result of checking a sidecar against a 2D payload."""

    def __init__(self, matched, unmatched, total):
        self.matched = matched
        self.unmatched = unmatched
        self.total = total

    @property
    def paired(self):
        return bool(self.matched)

    @property
    def fully_paired(self):
        return self.total == 0 or self.matched == self.total

    def __bool__(self):
        return self.paired

    __nonzero__ = __bool__

    def __repr__(self):
        return ('SidecarPairingReport(matched=%r, unmatched=%r, total=%r)'
                % (self.matched, self.unmatched, self.total))


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    return float(value)


def _same_number(left, right):
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
            return False
        return (len(left) == len(right)
                and all(_same_number(a, b) for a, b in zip(left, right)))
    if isinstance(left, bool) or isinstance(right, bool):
        return left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    return left == right


def _coords_2d(value):
    if isinstance(value, (list, tuple)):
        if value and not isinstance(value[0], (list, tuple)):
            return [_number(x) for x in value[:2]]
        return [_coords_2d(x) for x in value]
    return _number(value)


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False).encode('utf-8')


def _digest(obj):
    return hashlib.sha256(_canonical(obj)).hexdigest()


def _geometry_payload(geometry):
    if geometry is None:
        return None
    geometry_type = geometry.get('type')
    if geometry_type == 'GeometryCollection':
        return {
            'type': geometry_type,
            'geometries': [_geometry_payload(g)
                           for g in geometry.get('geometries') or []],
        }
    return {
        'type': geometry_type,
        'coordinates': _coords_2d(geometry.get('coordinates')),
    }


def geometry_signature(geometry):
    """Signature of the 2D shape of a geometry (including ring closure)."""
    return _digest(_geometry_payload(geometry))


def feature_signature(feature):
    """Signature of a feature's 2D geometry, independent of its id."""
    if feature is None:
        return None
    if feature.get('type') == 'Feature':
        geometry = feature.get('geometry')
    else:
        geometry = feature
    return geometry_signature(geometry)


def part_signature(kind, coordinates):
    return _digest({'kind': kind, 'coordinates': _coords_2d(coordinates)})


def _tail(coord):
    if not isinstance(coord, (list, tuple)):
        raise SidecarFormatError('coordinate is not an array: %r' % (coord,))
    if len(coord) < 2:
        raise SidecarFormatError('coordinate has fewer than two ordinates: %r'
                                 % (coord,))
    return list(coord[2:]) if len(coord) > 2 else None


def _describe_path(path):
    if not path:
        return 'root'
    return ' > '.join('child %d' % p for p in path)


def _ring_label(polygon, ring):
    if polygon is None:
        return 'ring %d' % ring
    return 'polygon %d ring %d' % (polygon, ring)


def _part_label(part):
    kind = part.get('kind')
    if kind == 'ring':
        return _ring_label(part.get('polygon'), part.get('ring'))
    if kind == 'line':
        return 'line %d' % part.get('line', 0)
    if kind == 'multipoint':
        return 'multipoint'
    if kind == 'point':
        return 'point'
    return str(kind)


def _validate_ring_closure(ring, feature, path, polygon, ring_index):
    if len(ring) < 2:
        return
    first = ring[0]
    closing = ring[-1]
    if not _same_number(list(first[:2]), list(closing[:2])):
        raise RingClosureConflictError(
            'ring closure conflict at feature %s, geometry child %s, %s: '
            'closing point %r does not match first point %r'
            % (feature, _describe_path(path),
               _ring_label(polygon, ring_index), closing, first),
            feature=feature, path=list(path), polygon=polygon,
            ring=ring_index, first=first, closing=closing)

    first_tail = _tail(first)
    closing_tail = _tail(closing)
    if not _same_number(first_tail, closing_tail):
        raise RingClosureConflictError(
            'ring closure conflict at feature %s, geometry child %s, %s: '
            'closing point %r has height/tail %r but first point %r has %r'
            % (feature, _describe_path(path),
               _ring_label(polygon, ring_index), closing, closing_tail,
               first, first_tail),
            feature=feature, path=list(path), polygon=polygon,
            ring=ring_index, first=first, closing=closing)


def _part(kind, coordinates, signature_coordinates, **location):
    heights = [_tail(coord) for coord in coordinates]
    if not any(h is not None for h in heights):
        return None
    part = {
        'kind': kind,
        'signature': part_signature(kind, signature_coordinates),
        'heights': heights,
        'dimensions': [len(coord) for coord in coordinates],
    }
    part.update(location)
    return part


def _collect_geometry(original, decoded, path, feature, entries):
    if original is None or decoded is None:
        return

    original_type = original.get('type')
    decoded_type = decoded.get('type')
    if original_type != decoded_type:
        raise SidecarFormatError(
            'geometry type changed between input and 2D payload at feature %s, '
            'geometry child %s: %r != %r'
            % (feature, _describe_path(path), original_type, decoded_type))

    if original_type == 'GeometryCollection':
        original_children = original.get('geometries') or []
        decoded_children = decoded.get('geometries') or []
        if len(original_children) != len(decoded_children):
            raise SidecarFormatError(
                'GeometryCollection child count changed at feature %s, '
                'geometry child %s: %d != %d'
                % (feature, _describe_path(path), len(original_children),
                   len(decoded_children)))
        for index, (original_child, decoded_child) in enumerate(
                zip(original_children, decoded_children)):
            _collect_geometry(original_child, decoded_child,
                              path + [index], feature, entries)
        return

    original_coords = original.get('coordinates')
    decoded_coords = decoded.get('coordinates')
    parts = []

    if original_type == 'Point':
        item = _part('point', [original_coords], [decoded_coords],
                     position=0)
        if item is not None:
            parts.append(item)

    elif original_type == 'MultiPoint':
        item = _part('multipoint', original_coords, decoded_coords, position=0)
        if item is not None:
            parts.append(item)

    elif original_type == 'LineString':
        item = _part('line', original_coords, decoded_coords, line=0)
        if item is not None:
            parts.append(item)

    elif original_type == 'MultiLineString':
        for line_index, (original_line, decoded_line) in enumerate(
                zip(original_coords, decoded_coords)):
            item = _part('line', original_line, decoded_line,
                         line=line_index)
            if item is not None:
                parts.append(item)

    elif original_type == 'Polygon':
        for ring_index, (original_ring, decoded_ring) in enumerate(
                zip(original_coords, decoded_coords)):
            _validate_ring_closure(original_ring, feature, path, None,
                                   ring_index)
            item = _part('ring', original_ring, decoded_ring, ring=ring_index)
            if item is not None:
                parts.append(item)

    elif original_type == 'MultiPolygon':
        for polygon_index, (original_rings, decoded_rings) in enumerate(
                zip(original_coords, decoded_coords)):
            for ring_index, (original_ring, decoded_ring) in enumerate(
                    zip(original_rings, decoded_rings)):
                _validate_ring_closure(original_ring, feature, path,
                                       polygon_index, ring_index)
                item = _part('ring', original_ring, decoded_ring,
                             polygon=polygon_index, ring=ring_index)
                if item is not None:
                    parts.append(item)

    if parts:
        entries.append({
            'path': list(path),
            'type': decoded_type,
            'signature': geometry_signature(decoded),
            'parts': parts,
        })


def _build_feature_entry(original, decoded, occurrence):
    if original is None:
        return None

    if original.get('type') == 'Feature':
        original_geometry = original.get('geometry')
    else:
        original_geometry = original

    if decoded.get('type') == 'Feature':
        decoded_geometry = decoded.get('geometry')
    else:
        decoded_geometry = decoded

    entries = []
    _collect_geometry(original_geometry, decoded_geometry, [], occurrence,
                      entries)

    if not entries:
        return None

    entry = {
        'occurrence': occurrence,
        'signature': feature_signature(decoded),
        'geometries': entries,
    }
    if original.get('type') == 'Feature' and original.get('id') is not None:
        entry['id'] = original.get('id')
    return entry


def build_sidecar(original, decoded, precision=6):
    """Build a height sidecar for ``original`` against its decoded 2D form."""
    if not isinstance(original, dict):
        raise SidecarFormatError('GeoJSON input must be an object')
    root = original.get('type')
    if root == 'FeatureCollection':
        root_kind = 'feature_collection'
        original_items = original.get('features') or []
        decoded_items = decoded.get('features') or []
    elif root == 'Feature':
        root_kind = 'feature'
        original_items = [original]
        decoded_items = [decoded]
    elif root in GEOMETRY_TYPES:
        root_kind = 'geometry'
        original_items = [original]
        decoded_items = [decoded]
    else:
        raise SidecarFormatError('unsupported GeoJSON type: %r' % (root,))

    if len(original_items) != len(decoded_items):
        raise SidecarFormatError(
            'feature count changed while building sidecar: %d != %d'
            % (len(original_items), len(decoded_items)))

    features = []
    max_dimensions = 2
    for occurrence, (original_item, decoded_item) in enumerate(
            zip(original_items, decoded_items)):
        entry = _build_feature_entry(original_item, decoded_item, occurrence)
        if entry is not None:
            features.append(entry)
        max_dimensions = max(max_dimensions,
                             _max_dimensions(original_item))

    return HeightSidecar(features=features, precision=precision,
                         max_dimensions=max_dimensions, root=root_kind)


def _max_dimensions(value):
    maximum = 0
    if isinstance(value, dict):
        geometry_type = value.get('type')
        if geometry_type == 'GeometryCollection':
            for child in value.get('geometries') or []:
                maximum = max(maximum, _max_dimensions(child))
        elif geometry_type == 'Feature':
            maximum = max(maximum, _max_dimensions(value.get('geometry')))
        elif geometry_type in GEOMETRY_TYPES:
            maximum = max(maximum, _coordinates_dimensions(
                value.get('coordinates')))
        return maximum
    return maximum


def _coordinates_dimensions(value):
    maximum = 0
    if isinstance(value, (list, tuple)):
        if value and not isinstance(value[0], (list, tuple)):
            return len(value)
        for item in value:
            maximum = max(maximum, _coordinates_dimensions(item))
    return maximum


class HeightSidecar(object):
    """A bound collection of height blocks for a 2D Geobuf payload."""

    def __init__(self, features=None, precision=6, max_dimensions=2,
                 root='feature_collection', version=VERSION, digest=None,
                 digest_valid=None):
        self.features = features or []
        self.precision = precision
        self.max_dimensions = max_dimensions
        self.root = root
        self.version = version
        self.digest = digest
        self.digest_valid = digest_valid

    def __len__(self):
        return len(self.features)

    def __bool__(self):
        return bool(self.features)

    __nonzero__ = __bool__

    def to_dict(self):
        document = {
            'format': FORMAT,
            'version': self.version,
            'root': self.root,
            'precision': self.precision,
            'dimensions': 2,
            'max_dimensions': self.max_dimensions,
            'features': self.features,
        }
        document['digest'] = _digest(document)
        return document

    def dumps(self):
        return _canonical(self.to_dict())

    to_bytes = dumps

    @classmethod
    def from_dict(cls, document):
        if not isinstance(document, dict):
            raise SidecarFormatError('sidecar must be a JSON object')
        if document.get('format') != FORMAT:
            raise SidecarFormatError(
                'not a %s document (format=%r)'
                % (FORMAT, document.get('format')))
        version = document.get('version', VERSION)
        if version != VERSION:
            raise SidecarFormatError('unsupported sidecar version: %r'
                                     % (version,))
        features = document.get('features')
        if not isinstance(features, list):
            raise SidecarFormatError('sidecar features must be an array')
        digest = document.get('digest')
        digest_valid = None
        if digest is not None:
            body = dict(document)
            body.pop('digest', None)
            digest_valid = _digest(body) == digest
        return cls(features=features,
                   precision=document.get('precision', 6),
                   max_dimensions=document.get('max_dimensions', 2),
                   root=document.get('root', 'feature_collection'),
                   version=version, digest=digest,
                   digest_valid=digest_valid)

    @classmethod
    def loads(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, dict):
            return cls.from_dict(value)
        if isinstance(value, bytes):
            try:
                value = value.decode('utf-8')
            except UnicodeDecodeError:
                raise SidecarFormatError('sidecar is not UTF-8 JSON')
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as error:
                raise SidecarFormatError('invalid sidecar JSON: %s' % error)
            return cls.from_dict(value)
        raise SidecarFormatError('unsupported sidecar value: %r' % (value,))

    from_bytes = loads

    def save(self, destination):
        """Write the sidecar JSON to a path or a binary/text file object."""
        payload = self.dumps()
        if hasattr(destination, 'write'):
            try:
                destination.write(payload)
            except TypeError:
                destination.write(payload.decode('utf-8'))
            return destination
        with open(os.fspath(destination), 'wb') as stream:
            stream.write(payload)
        return destination

    @classmethod
    def load(cls, source):
        """Read a sidecar from a path, a file object, bytes, str, or dict."""
        if hasattr(source, 'read'):
            return cls.loads(source.read())
        if isinstance(source, os.PathLike):
            with open(source, 'rb') as stream:
                return cls.loads(stream.read())
        if isinstance(source, str) and not source.lstrip().startswith('{'):
            try:
                with open(source, 'rb') as stream:
                    return cls.loads(stream.read())
            except (IOError, OSError):
                pass
        return cls.loads(source)

    def select(self, feature_indexes=None, features=None, ids=None,
               signatures=None, occurrences=None, feature_ids=None,
               feature_signatures=None):
        """Return a sidecar containing only the requested bound blocks.

        ``feature_indexes``/``features`` select by the recorded occurrence,
        ``ids`` by recorded feature id, and ``signatures`` by the feature's 2D
        geometry signature.  The selection predicates are combined with OR.
        """
        if occurrences is not None:
            feature_indexes = occurrences
        if feature_ids is not None:
            ids = feature_ids
        if feature_signatures is not None:
            signatures = feature_signatures

        indexes = feature_indexes if feature_indexes is not None else features
        if indexes is None and ids is None and signatures is None:
            return self

        index_set = set(indexes or [])
        id_set = set(ids or [])
        signature_set = set(signatures or [])
        selected = []
        for entry in self.features:
            if (entry.get('occurrence') in index_set
                    or ('id' in entry and entry.get('id') in id_set)
                    or entry.get('signature') in signature_set):
                selected.append(copy.deepcopy(entry))
        return HeightSidecar(features=selected, precision=self.precision,
                             max_dimensions=self.max_dimensions,
                             root=self.root, version=self.version)

    def verify(self, data):
        return verify_sidecar(data, self)

    def matches(self, data):
        return verify_sidecar(data, self)

    def bound_features(self, data):
        """Occurrence indexes in ``data`` that this sidecar binds to."""
        if isinstance(data, bytes):
            from .decode import Decoder
            data = Decoder().decode(data)
        features = _decoded_features(data, self.root)
        signatures = _feature_signatures(features)
        used = set()
        bound = []
        for entry in self.features:
            index = _bind_feature(entry, signatures, features, used)
            if index is None:
                continue
            used.add(index)
            bound.append(index)
        return bound


def _decoded_features(decoded, root):
    if root == 'feature_collection':
        if not isinstance(decoded, dict) or decoded.get('type') != 'FeatureCollection':
            raise SidecarMismatchError(
                'sidecar expects a FeatureCollection payload but received %r'
                % (decoded.get('type') if isinstance(decoded, dict) else
                   type(decoded).__name__,))
        return decoded.get('features') or []
    if root == 'feature':
        if not isinstance(decoded, dict) or decoded.get('type') != 'Feature':
            raise SidecarMismatchError(
                'sidecar expects a Feature payload but received %r'
                % (decoded.get('type') if isinstance(decoded, dict) else
                   type(decoded).__name__,))
        return [decoded]
    if (isinstance(decoded, dict)
            and decoded.get('type') == 'FeatureCollection'):
        raise SidecarMismatchError(
            'sidecar expects a Geometry payload but received a '
            'FeatureCollection')
    if not isinstance(decoded, dict):
        raise SidecarMismatchError('sidecar expects a Geometry payload')
    return [{
        'type': 'Feature',
        'geometry': decoded,
    }]


def _iter_leaves(geometry, path=()):
    if geometry is None:
        return
    if geometry.get('type') == 'GeometryCollection':
        for index, child in enumerate(geometry.get('geometries') or []):
            for leaf in _iter_leaves(child, path + (index,)):
                yield leaf
        return
    yield path, geometry


def _current_parts(geometry):
    geometry_type = geometry.get('type')
    coordinates = geometry.get('coordinates')
    parts = []
    if geometry_type == 'Point':
        parts.append({'kind': 'point', 'position': 0,
                      'coordinates': [coordinates]})
    elif geometry_type == 'MultiPoint':
        parts.append({'kind': 'multipoint', 'position': 0,
                      'coordinates': list(coordinates)})
    elif geometry_type == 'LineString':
        parts.append({'kind': 'line', 'line': 0,
                      'coordinates': list(coordinates)})
    elif geometry_type == 'MultiLineString':
        for line_index, line in enumerate(coordinates):
            parts.append({'kind': 'line', 'line': line_index,
                          'coordinates': list(line)})
    elif geometry_type == 'Polygon':
        for ring_index, ring in enumerate(coordinates):
            parts.append({'kind': 'ring', 'ring': ring_index,
                          'coordinates': list(ring)})
    elif geometry_type == 'MultiPolygon':
        for polygon_index, rings in enumerate(coordinates):
            for ring_index, ring in enumerate(rings):
                parts.append({'kind': 'ring', 'polygon': polygon_index,
                              'ring': ring_index,
                              'coordinates': list(ring)})
    for part in parts:
        part['signature'] = part_signature(part['kind'],
                                           part['coordinates'])
    return parts


def _part_key(part):
    if part['kind'] == 'line':
        return ('line', part.get('line', 0))
    if part['kind'] == 'ring':
        return ('ring', part.get('polygon'), part.get('ring'))
    return (part['kind'], part.get('position', 0))


def _same_part_location(left, right):
    return _part_key(left) == _part_key(right)


def _find_part(parts, wanted, used):
    wanted_key = _part_key(wanted)
    for index, part in enumerate(parts):
        if index in used:
            continue
        if _same_part_location(part, wanted):
            if (wanted.get('signature') is None
                    or part.get('signature') == wanted.get('signature')):
                return index
    if wanted.get('signature') is not None:
        for index, part in enumerate(parts):
            if index in used:
                continue
            if (part['kind'] == wanted['kind']
                    and part.get('signature') == wanted.get('signature')):
                return index
    return None


def _actual_parts(parts):
    labels = []
    for part in parts:
        labels.append(_part_label(part))
    return labels


def _apply_part(part, current, feature, path):
    heights = part.get('heights')
    coordinates = current['coordinates']
    if not isinstance(heights, list):
        raise SidecarFormatError('sidecar part heights must be an array')
    if len(heights) != len(coordinates):
        raise HeightLocalizationError(
            'vertex count mismatch at feature %s, geometry child %s, %s: '
            'sidecar has %d vertex positions but the 2D payload has %d'
            % (feature, _describe_path(path), _part_label(current),
               len(heights), len(coordinates)),
            feature=feature, path=list(path), kind=current['kind'],
            polygon=current.get('polygon'), ring=current.get('ring'),
            line=current.get('line'), position=current.get('position'),
            actual=len(coordinates))

    if current['kind'] == 'ring' and heights:
        if not _same_number(heights[0], heights[-1]):
            raise RingClosureConflictError(
                'ring closure conflict at feature %s, geometry child %s, %s: '
                'sidecar first height %r and closing height %r disagree'
                % (feature, _describe_path(path), _part_label(current),
                   heights[0], heights[-1]),
                feature=feature, path=list(path),
                polygon=current.get('polygon'), ring=current.get('ring'),
                first=heights[0], closing=heights[-1])

    for vertex, tail in enumerate(heights):
        if tail is None:
            continue
        if not isinstance(tail, list):
            raise SidecarFormatError(
                'height at feature %s, geometry child %s, %s, vertex %d '
                'must be an array or null'
                % (feature, _describe_path(path), _part_label(current), vertex))
        coordinate = coordinates[vertex]
        if not isinstance(coordinate, list):
            raise SidecarFormatError('coordinate must be an array to restore')
        if len(coordinate) > 2:
            if not _same_number(list(coordinate[2:]), tail):
                raise HeightLocalizationError(
                    'existing height at feature %s, geometry child %s, %s, '
                    'vertex %d conflicts with sidecar: %r != %r'
                    % (feature, _describe_path(path), _part_label(current),
                       vertex, list(coordinate[2:]), tail),
                    feature=feature, path=list(path), kind=current['kind'],
                    polygon=current.get('polygon'), ring=current.get('ring'),
                    line=current.get('line'),
                    position=current.get('position'), actual=vertex)
        else:
            coordinate.extend(tail)


def _apply_geometry_entry(entry, geometry, feature):
    entry_path = tuple(entry.get('path') or [])
    entry_signature = entry.get('signature')
    entry_type = entry.get('type')

    leaves = list(_iter_leaves(geometry))
    all_paths = [path for path, _ in leaves]

    chosen = None

    # A unique 2D-shape match wins over the structural path: this is what keeps
    # heights correct when geometry children, rings or lines have been
    # reordered.  Duplicate shapes fall back to the recorded path below.
    if entry_signature is not None:
        candidates = [(path, leaf) for path, leaf in leaves
                      if entry_type in (None, leaf.get('type'))
                      and geometry_signature(leaf) == entry_signature]
        if len(candidates) == 1:
            chosen = candidates[0]

    if chosen is None:
        for path, leaf in leaves:
            if path == entry_path and entry_type in (None, leaf.get('type')):
                chosen = (path, leaf)
                break

    if chosen is None:
        actual = ', '.join(_describe_path(p) for p in all_paths) or 'none'
        raise HeightLocalizationError(
            'cannot locate feature %s geometry child %s of type %r; '
            'actual child paths: %s'
            % (feature, _describe_path(entry_path), entry_type, actual),
            feature=feature, path=list(entry_path), actual=actual)

    _, leaf = chosen
    current_parts = _current_parts(leaf)
    used = set()
    for wanted in entry.get('parts') or []:
        index = _find_part(current_parts, wanted, used)
        if index is None:
            raise HeightLocalizationError(
                'cannot locate feature %s geometry child %s, %s; '
                'actual parts: %s; expected 2D shape signature %s'
                % (feature, _describe_path(chosen[0]),
                   _part_label(wanted), _actual_parts(current_parts),
                   wanted.get('signature')),
                feature=feature, path=list(chosen[0]), kind=wanted.get('kind'),
                polygon=wanted.get('polygon'), ring=wanted.get('ring'),
                line=wanted.get('line'), position=wanted.get('position'),
                actual=_actual_parts(current_parts))
        used.add(index)
        _apply_part(wanted, current_parts[index], feature, chosen[0])


def _exact_feature_match(entry, feature_signatures, used):
    occurrence = entry.get('occurrence')
    signature = entry.get('signature')

    if (isinstance(occurrence, int) and 0 <= occurrence < len(feature_signatures)
            and occurrence not in used
            and (signature is None
                 or feature_signatures[occurrence] == signature)):
        return occurrence

    if signature is not None:
        candidates = [index for index, candidate in enumerate(feature_signatures)
                      if index not in used and candidate == signature]
        if len(candidates) == 1:
            return candidates[0]
        if candidates and isinstance(occurrence, int):
            return min(candidates, key=lambda item: abs(item - occurrence))

    return None


def _bind_feature(entry, feature_signatures, features, used):
    """Find the payload feature a sidecar block structurally binds to."""
    index = _exact_feature_match(entry, feature_signatures, used)
    if index is not None:
        return index

    scored = []
    occurrence = entry.get('occurrence')
    distance_origin = occurrence if isinstance(occurrence, int) else 0
    for candidate, feature in enumerate(features):
        if candidate in used:
            continue
        score = _feature_match_score(entry, feature)
        if score:
            scored.append((score, -abs(candidate - distance_origin), candidate))
    if not scored:
        return None
    scored.sort(reverse=True)
    if len(scored) == 1 or scored[0][0] > scored[1][0]:
        return scored[0][2]
    return None


def _feature_signatures(features):
    signatures = []
    for feature in features:
        if feature.get('type') == 'Feature':
            signatures.append(feature_signature(feature))
        else:
            signatures.append(geometry_signature(feature))
    return signatures


def apply_sidecar(decoded, sidecar, allow_unmatched=False):
    """Return a copy of ``decoded`` with heights from ``sidecar`` restored.

    All blocks in the supplied sidecar must bind to the payload unless
    ``allow_unmatched`` is true.  A sidecar may contain only a selected subset
    of a larger original payload; it is the number of sidecar blocks, not the
    number of payload features, that matters.
    """
    sidecar = HeightSidecar.load(sidecar)
    result = copy.deepcopy(decoded)
    features = _decoded_features(result, sidecar.root)

    feature_signatures = _feature_signatures(features)

    used = set()
    matched = 0
    unmatched = []
    for entry in sidecar.features:
        index = _bind_feature(entry, feature_signatures, features, used)
        if index is None:
            unmatched.append(entry)
            continue
        used.add(index)
        matched += 1
        _apply_feature_entry(entry, features[index], index)

    if not sidecar.features:
        return result

    if unmatched and not allow_unmatched:
        details, location = _mismatch_details(unmatched, features)
        message = ('sidecar does not match this 2D payload: %d of %d bound '
                   'features were found'
                   % (matched, len(sidecar.features)))
        if details:
            message += '; ' + details
        raise SidecarMismatchError(message, **location)

    return result


def _mismatch_details(pending, features):
    details = []
    location = {}
    for entry in pending:
        occurrence = entry.get('occurrence')
        if not location and isinstance(occurrence, int):
            location['feature'] = occurrence
        if not (isinstance(occurrence, int)
                and 0 <= occurrence < len(features)):
            continue
        geometry = (features[occurrence].get('geometry')
                    if features[occurrence].get('type') == 'Feature'
                    else features[occurrence])
        if geometry is None:
            details.append('feature %d has no geometry' % occurrence)
            continue
        leaves = list(_iter_leaves(geometry))
        descriptions = []
        leaf_paths = dict(leaves)
        for path, leaf in leaves:
            descriptions.append('%s (%s; parts: %s)'
                                % (_describe_path(path), leaf.get('type'),
                                   _actual_parts(_current_parts(leaf))))
        details.append('feature %d actual geometry children: %s'
                       % (occurrence, '; '.join(descriptions) or 'none'))
        if 'ring' not in location:
            for geometry_entry in entry.get('geometries') or []:
                path = tuple(geometry_entry.get('path') or [])
                if path in leaf_paths:
                    for part in geometry_entry.get('parts') or []:
                        if part.get('kind') == 'ring':
                            location['ring'] = part.get('ring')
                            if part.get('polygon') is not None:
                                location['polygon'] = part.get('polygon')
                            break
                if 'ring' in location:
                    break
    return '; '.join(details), location


def _apply_feature_entry(entry, feature, index):
    geometry = (feature.get('geometry')
                if feature.get('type') == 'Feature' else feature)
    if geometry is None:
        raise HeightLocalizationError(
            'feature %s has no geometry for sidecar data' % index,
            feature=index, path=[])
    for geometry_entry in entry.get('geometries') or []:
        _apply_geometry_entry(geometry_entry, geometry, index)


def _feature_match_score(entry, feature):
    """How much structural evidence ties a sidecar block to a feature."""
    geometry = (feature.get('geometry')
                if feature.get('type') == 'Feature' else feature)
    if geometry is None:
        return 0

    signature = entry.get('signature')
    if signature is not None and feature_signature(feature) == signature:
        return 1000

    leaves = list(_iter_leaves(geometry))
    score = 0
    for geometry_entry in entry.get('geometries') or []:
        entry_path = tuple(geometry_entry.get('path') or [])
        entry_signature = geometry_entry.get('signature')
        matches = [(path, leaf) for path, leaf in leaves
                   if path == entry_path
                   and geometry_entry.get('type') in (None, leaf.get('type'))]
        if matches and entry_signature is not None:
            if geometry_signature(matches[0][1]) == entry_signature:
                score += 100
                continue
        candidates = [(path, leaf) for path, leaf in leaves
                      if geometry_entry.get('type') in (None, leaf.get('type'))
                      and entry_signature is not None
                      and geometry_signature(leaf) == entry_signature]
        if candidates:
            score += 80
            continue
        if entry_signature is not None:
            # The geometry was edited since the sidecar was produced.  The
            # recorded structural path is still evidence, provided the child
            # type agrees; the part-level check below decides whether the
            # heights genuinely localize.
            structural = [(path, leaf) for path, leaf in leaves
                          if path == entry_path
                          and geometry_entry.get('type')
                          in (None, leaf.get('type'))]
            if structural:
                score += 50
                matches = structural
        for part in geometry_entry.get('parts') or []:
            current = _current_parts(matches[0][1]) if matches else []
            if matches and _find_part(current, part, set()) is not None:
                score += 10
    return score


def pairing_report(data, sidecar):
    """Check how many sidecar feature blocks bind to a 2D payload."""
    sidecar = HeightSidecar.load(sidecar)
    if isinstance(data, bytes):
        from .decode import Decoder
        data = Decoder().decode(data)
    elif isinstance(data, str):
        from .decode import Decoder
        data = Decoder().decode(data.encode('latin1'))

    features = _decoded_features(data, sidecar.root)
    signatures = _feature_signatures(features)

    used = set()
    matched = 0
    for entry in sidecar.features:
        index = _bind_feature(entry, signatures, features, used)
        if index is not None:
            used.add(index)
            matched += 1
    return SidecarPairingReport(matched, len(sidecar.features) - matched,
                                len(sidecar.features))


def verify_sidecar(data, sidecar):
    """True when every block in the sidecar binds to the payload."""
    return pairing_report(data, sidecar).fully_paired


def select_sidecar(sidecar, **selection):
    """Convenience wrapper around :meth:`HeightSidecar.select`."""
    return HeightSidecar.load(sidecar).select(**selection)


# Friendly aliases for callers that describe the operation as attaching or
# restoring an accompanying height sheet.
restore_heights = apply_sidecar
attach_heights = apply_sidecar
