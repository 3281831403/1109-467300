# -*- coding: utf-8 -*-

"""Slice original polygon rings out of a sealed Geobuf archive.

The archive is never rewritten.  :class:`ArchiveIndex` reads it once and
records where each feature, polygon ring and packed coordinate run lives in
the serialized protobuf.  Each ring also keeps a sparse set of checkpoints
(absolute integer coordinate plus a resume position in the byte stream), so a
slice near the end of a large ring resumes from the closest checkpoint instead
of replaying every delta from vertex zero.

The result is a standalone Geobuf ``Data`` message holding one ``LineString``.
It keeps the archive's dimensions and precision and re-encodes the decoded
integer vertices as fresh deltas, so an old, single-package decoder can read
it without the archive.
"""

import bisect
import os
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from . import geobuf_pb2


class SliceError(ValueError):
    """Raised when a ring reference or slice argument cannot be honoured."""


# Geometry type values in the Geobuf schema.
TYPE_POINT = 0
TYPE_MULTIPOINT = 1
TYPE_LINESTRING = 2
TYPE_MULTILINESTRING = 3
TYPE_POLYGON = 4
TYPE_MULTIPOLYGON = 5
TYPE_GEOMETRYCOLLECTION = 6

_TYPE_NAMES = (
    'Point', 'MultiPoint', 'LineString', 'MultiLineString',
    'Polygon', 'MultiPolygon', 'GeometryCollection',
)


def _read_varint(buf, pos, end):
    value = 0
    shift = 0
    while pos < end:
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 70:
            raise SliceError('invalid varint')
    raise SliceError('truncated varint')


def _zigzag(value):
    return (value >> 1) ^ -(value & 1)


def _iter_fields(buf, start, end):
    """Yield decoded top-level protobuf fields with their byte positions.

    Each item is ``(number, wire, tag_start, value_start, value_end,
    payload_start, payload_end, scalar_value)``.  ``payload_*`` is only set
    for length-delimited fields and ``scalar_value`` only for varint fields.
    """
    pos = start
    while pos < end:
        tag_start = pos
        tag, pos = _read_varint(buf, pos, end)
        number = tag >> 3
        wire = tag & 0x07
        if number == 0:
            raise SliceError('invalid protobuf field number 0')
        if wire == 0:
            value_start = pos
            value, pos = _read_varint(buf, pos, end)
            yield number, wire, tag_start, value_start, pos, None, None, value
        elif wire == 1:
            value_start = pos
            pos += 8
            if pos > end:
                raise SliceError('truncated fixed64 field')
            yield number, wire, tag_start, value_start, pos, None, None, None
        elif wire == 2:
            value_start = tag_start
            length, pos = _read_varint(buf, pos, end)
            payload_start = pos
            payload_end = pos + length
            if payload_end > end:
                raise SliceError('truncated length-delimited field')
            pos = payload_end
            yield number, wire, tag_start, value_start, payload_start, payload_start, payload_end, None
        elif wire == 5:
            value_start = pos
            pos += 4
            if pos > end:
                raise SliceError('truncated fixed32 field')
            yield number, wire, tag_start, value_start, pos, None, None, None
        else:
            raise SliceError('unsupported protobuf wire type %d' % wire)


@dataclass(frozen=True)
class SourceRange:
    """A byte span and scalar span touched while resuming ring decoding."""

    start_byte: int
    end_byte: int
    start_scalar: int
    end_scalar: int

    @property
    def byte_length(self):
        return self.end_byte - self.start_byte


@dataclass(frozen=True)
class CoordSegment:
    """One wire occurrence of a geometry's repeated ``coords`` field."""

    start: int
    data_start: int
    data_end: int
    end: int
    packed: bool
    first_scalar: int
    scalar_count: int


@dataclass(frozen=True)
class Checkpoint:
    """An absolute vertex and the byte position where its scalar run begins."""

    vertex: int
    coord: Tuple[int, ...]
    scalar: int
    segment_index: int
    position: int


@dataclass(frozen=True)
class RingEntry:
    feature_index: int
    feature_id: object
    polygon_index: int
    ring_index: int
    vertex_count: int
    first_coord: Optional[Tuple[int, ...]]
    scalar_start: int
    scalar_end: int
    byte_start: int
    byte_end: int
    checkpoints: Tuple[Checkpoint, ...]
    checkpoint_interval: int = 64

    def checkpoint_for(self, vertex):
        if not self.checkpoints:
            raise SliceError('ring has no coordinate checkpoints')
        vertices = [checkpoint.vertex for checkpoint in self.checkpoints]
        index = bisect.bisect_right(vertices, vertex) - 1
        if index < 0:
            index = 0
        return self.checkpoints[index]


@dataclass(frozen=True)
class PolygonEntry:
    polygon_index: int
    rings: Tuple[RingEntry, ...]


@dataclass(frozen=True)
class FeatureEntry:
    feature_index: int
    id: object
    geometry_type: int
    geometry_name: str
    polygons: Tuple[PolygonEntry, ...]

    def ring(self, polygon_index, ring_index):
        if polygon_index < 0 or polygon_index >= len(self.polygons):
            raise SliceError('polygon index out of range for feature %d' % self.feature_index)
        polygon = self.polygons[polygon_index]
        if ring_index < 0 or ring_index >= len(polygon.rings):
            raise SliceError('ring index out of range for polygon %d' % polygon_index)
        return polygon.rings[ring_index]


@dataclass(frozen=True)
class SliceResult:
    """A standalone LineString Geobuf and details of how it was produced."""

    data: bytes
    coordinates: Tuple[Tuple[int, ...], ...]
    vertex_indices: Tuple[int, ...]
    first_vertex: Tuple[int, ...]
    last_vertex: Tuple[int, ...]
    ring: RingEntry
    source_ranges: Tuple[SourceRange, ...]
    checkpoint_vertices: Tuple[int, ...]
    checkpoint_positions: Tuple[int, ...]
    decoded_vertices: int
    precision: int
    dimensions: int
    checkpoint_interval: int

    @property
    def bytes_read(self):
        return sum(span.byte_length for span in self.source_ranges)

    @property
    def read_start_byte(self):
        if not self.source_ranges:
            return self.checkpoint_positions[0] if self.checkpoint_positions else 0
        return min(span.start_byte for span in self.source_ranges)

    @property
    def read_end_byte(self):
        if not self.source_ranges:
            return self.read_start_byte
        return max(span.end_byte for span in self.source_ranges)

    @property
    def wrapped(self):
        return any(a != (b - 1) % self.ring.vertex_count
                   for a, b in zip(self.vertex_indices, self.vertex_indices[1:]))

    def geojson(self):
        scale = float(pow(10, self.precision))
        return {
            'type': 'LineString',
            'coordinates': [
                [value / scale for value in coord] for coord in self.coordinates
            ],
        }


class _ScalarReader:
    """Read sint64 deltas sequentially from a resume position."""

    def __init__(self, buf, segments, segment_index, position):
        self.buf = buf
        self.segments = segments
        self.segment_index = segment_index
        self.position = position
        self.first_position = None
        self.last_position = None
        self.values_read = 0
        self._advance_empty_segments()

    def _advance_empty_segments(self):
        while (self.segment_index < len(self.segments)
               and self.position >= self.segments[self.segment_index].end):
            self.segment_index += 1
            if self.segment_index < len(self.segments):
                self.position = self.segments[self.segment_index].start

    def read(self):
        while self.segment_index < len(self.segments):
            segment = self.segments[self.segment_index]
            self._advance_empty_segments()
            if self.segment_index >= len(self.segments):
                break
            segment = self.segments[self.segment_index]

            if not segment.packed:
                if self.position == segment.start:
                    tag, self.position = _read_varint(self.buf, self.position, segment.end)
                    if (tag >> 3) != 3 or (tag & 0x07) != 0:
                        raise SliceError('unexpected field inside coords')
                if self.position >= segment.data_end:
                    self.segment_index += 1
                    self._advance_empty_segments()
                    continue

            read_start = self.position
            raw, self.position = _read_varint(self.buf, self.position, segment.data_end)
            if self.first_position is None:
                self.first_position = read_start
            self.last_position = self.position
            self.values_read += 1
            return _zigzag(raw)

        raise SliceError('ring coordinate data ended early')

    def source_range(self):
        if self.first_position is None:
            return None
        return SourceRange(self.first_position, self.last_position,
                           self.values_read, self.values_read)


@dataclass
class _RingSpec:
    feature_index: int
    feature_id: object
    polygon_index: int
    ring_index: int
    vertex_count: Optional[int]
    scalar_start: int
    scalar_end: Optional[int]
    first_coord: Optional[Tuple[int, ...]] = None
    checkpoints: List[Checkpoint] = field(default_factory=list)
    byte_start: Optional[int] = None
    byte_end: Optional[int] = None
    checkpoint_interval: int = 64

    def freeze(self, dimension):
        if self.scalar_end is None:
            raise SliceError('ring scalar range was not resolved')
        if (self.scalar_end - self.scalar_start) % dimension:
            raise SliceError('ring coordinate count is not divisible by dimensions')
        if self.vertex_count is None:
            self.vertex_count = (self.scalar_end - self.scalar_start) // dimension
        if self.first_coord is None and self.checkpoints:
            self.first_coord = self.checkpoints[0].coord
        return RingEntry(
            feature_index=self.feature_index,
            feature_id=self.feature_id,
            polygon_index=self.polygon_index,
            ring_index=self.ring_index,
            vertex_count=self.vertex_count,
            first_coord=self.first_coord,
            scalar_start=self.scalar_start,
            scalar_end=self.scalar_end,
            byte_start=self.byte_start if self.byte_start is not None else 0,
            byte_end=self.byte_end if self.byte_end is not None else 0,
            checkpoints=tuple(self.checkpoints),
            checkpoint_interval=self.checkpoint_interval,
        )


class ArchiveIndex:
    """A one-scan structural index over a sealed integer-coordinate Geobuf archive.

    Coordinate values are only retained at sparse checkpoints (every
    ``checkpoint_interval`` vertices); the full ring is never materialised.
    """

    def __init__(self, data, checkpoint_interval=64):
        if checkpoint_interval < 1:
            raise SliceError('checkpoint_interval must be at least 1')
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError('archive data must be bytes-like')
        self._data = bytes(data)
        self.checkpoint_interval = checkpoint_interval
        self.dimensions = 2
        self.precision = 0
        self.features = ()
        self.rings = ()
        self.segments = ()
        self.coordinate_values_scanned = 0
        self.coordinate_values_stored = 0
        self._built_segments = []
        self._parse()

    @classmethod
    def from_path(cls, path, checkpoint_interval=64):
        with open(path, 'rb') as stream:
            return cls(stream.read(), checkpoint_interval=checkpoint_interval)

    @property
    def data(self):
        return self._data

    @property
    def checkpoint_count(self):
        return sum(len(ring.checkpoints) for ring in self.rings)

    def _parse(self):
        feature_entries = []
        for number, wire, _, _, _, payload_start, payload_end, value in _iter_fields(self._data, 0, len(self._data)):
            if number == 2 and wire == 0:
                self.dimensions = value or 2
            elif number == 3 and wire == 0:
                self.precision = value
            elif number == 4 and wire == 2:
                self._parse_feature_collection(payload_start, payload_end, feature_entries)
            elif number == 5 and wire == 2:
                feature_entries.append(self._parse_feature(payload_start, payload_end, 0))
            elif number == 6 and wire == 2:
                geometry_type, polygons = self._parse_geometry(payload_start, payload_end, 0, None)
                feature_entries.append(FeatureEntry(0, None, geometry_type,
                                                    _type_name(geometry_type), polygons))
        self.features = tuple(feature_entries)
        self.rings = tuple(ring for feature in self.features
                           for polygon in feature.polygons
                           for ring in polygon.rings)
        self.coordinate_values_stored = sum(len(ring.checkpoints) for ring in self.rings) * self.dimensions

    def _parse_feature_collection(self, start, end, destination):
        index = 0
        for number, wire, _, _, _, payload_start, payload_end, _ in _iter_fields(self._data, start, end):
            if number == 1 and wire == 2:
                destination.append(self._parse_feature(payload_start, payload_end, index))
                index += 1

    def _parse_feature(self, start, end, feature_index):
        feature_id = None
        geometry_start = geometry_end = None
        for number, wire, _, _, _, payload_start, payload_end, value in _iter_fields(self._data, start, end):
            if number == 11 and wire == 2:
                feature_id = self._data[payload_start:payload_end].decode('utf-8')
            elif number == 12 and wire == 0:
                feature_id = _zigzag(value)
            elif number == 1 and wire == 2:
                geometry_start, geometry_end = payload_start, payload_end
        if geometry_start is None:
            return FeatureEntry(feature_index, feature_id, TYPE_POINT, 'Point', ())
        geometry_type, polygons = self._parse_geometry(geometry_start, geometry_end,
                                                       feature_index, feature_id)
        return FeatureEntry(feature_index, feature_id, geometry_type,
                            _type_name(geometry_type), polygons)

    def _parse_geometry(self, start, end, feature_index, feature_id):
        type_code = TYPE_POINT
        lengths = []
        occurrences = []
        fields = _iter_fields(self._data, start, end)
        for number, wire, tag_start, _, _, payload_start, payload_end, value in fields:
            if number == 1 and wire == 0:
                type_code = value
            elif number == 2:
                if wire == 2:
                    pos = payload_start
                    while pos < payload_end:
                        item, pos = _read_varint(self._data, pos, payload_end)
                        lengths.append(item)
                elif wire == 0:
                    lengths.append(value)
            elif number == 3:
                if wire == 2:
                    occurrences.append(('packed', tag_start, payload_start, payload_end))
                elif wire == 0:
                    occurrences.append(('varint', tag_start, value_start, value_end))

        dimension = self.dimensions or 2
        total_scalars = 0
        segments = []
        for kind, tag_start, payload_start, payload_end in occurrences:
            first_scalar = total_scalars
            if kind == 'packed':
                pos = payload_start
                count = 0
                while pos < payload_end:
                    _, pos = _read_varint(self._data, pos, payload_end)
                    count += 1
                segments.append(CoordSegment(
                    start=payload_start, data_start=payload_start,
                    data_end=payload_end, end=payload_end, packed=True,
                    first_scalar=first_scalar, scalar_count=count))
                total_scalars += count
            else:
                segments.append(CoordSegment(
                    start=tag_start, data_start=payload_start,
                    data_end=payload_end, end=payload_end, packed=False,
                    first_scalar=first_scalar, scalar_count=1))
                total_scalars += 1
        global_offset = len(self._built_segments)

        specs = self._ring_specs(type_code, lengths, total_scalars, dimension,
                                 feature_index, feature_id,
                                 self.checkpoint_interval)
        if specs and total_scalars:
            self._scan_coordinates(segments, global_offset, specs, dimension)
            self._built_segments.extend(segments)
            self.coordinate_values_scanned += total_scalars
        elif total_scalars:
            self._built_segments.extend(segments)
            self.coordinate_values_scanned += total_scalars

        polygons = []
        for polygon_index in sorted({spec.polygon_index for spec in specs}):
            rings = tuple(spec.freeze(dimension) for spec in specs
                          if spec.polygon_index == polygon_index)
            polygons.append(PolygonEntry(polygon_index, rings))
        self.segments = tuple(self._built_segments)
        return type_code, tuple(polygons)

    @staticmethod
    def _ring_specs(type_code, lengths, total_scalars, dimension, feature_index,
                    feature_id, checkpoint_interval):
        if type_code == TYPE_POLYGON:
            if lengths:
                counts = list(lengths)
            else:
                if total_scalars % dimension:
                    raise SliceError('coordinate count is not divisible by dimensions')
                counts = [total_scalars // dimension]
            return ArchiveIndex._ordered_specs([counts], feature_index, feature_id,
                                               dimension, checkpoint_interval)

        if type_code == TYPE_MULTIPOLYGON:
            if not lengths:
                if total_scalars % dimension:
                    raise SliceError('coordinate count is not divisible by dimensions')
                return ArchiveIndex._ordered_specs(
                    [[total_scalars // dimension]], feature_index, feature_id,
                    dimension, checkpoint_interval)
            polygon_count = lengths[0]
            index = 1
            polygon_counts = []
            for _ in range(polygon_count):
                if index >= len(lengths):
                    raise SliceError('truncated MultiPolygon lengths')
                ring_count = lengths[index]
                index += 1
                if index + ring_count > len(lengths):
                    raise SliceError('truncated MultiPolygon ring lengths')
                polygon_counts.append(list(lengths[index:index + ring_count]))
                index += ring_count
            if index != len(lengths):
                raise SliceError('unexpected extra MultiPolygon lengths')
            return ArchiveIndex._ordered_specs(polygon_counts, feature_index,
                                               feature_id, dimension,
                                               checkpoint_interval)

        return []

    @staticmethod
    def _ordered_specs(polygon_counts, feature_index, feature_id, dimension,
                       checkpoint_interval):
        specs = []
        scalar = 0
        for polygon_index, ring_counts in enumerate(polygon_counts):
            for ring_index, vertex_count in enumerate(ring_counts):
                specs.append(_RingSpec(
                    feature_index=feature_index,
                    feature_id=feature_id,
                    polygon_index=polygon_index,
                    ring_index=ring_index,
                    vertex_count=vertex_count,
                    scalar_start=scalar,
                    scalar_end=scalar + vertex_count * dimension,
                    checkpoint_interval=checkpoint_interval,
                ))
                scalar += vertex_count * dimension
        return specs

    def _scan_coordinates(self, segments, global_offset, specs, dimension):
        data = self._data
        total = sum(segment.scalar_count for segment in segments)
        if len(specs) == 1 and specs[0].scalar_end is None:
            specs[0].scalar_end = total
            specs[0].vertex_count = total // dimension if total % dimension == 0 else None

        global_scalar = 0
        spec_index = 0
        sum_coord = [0] * dimension
        vertex = 0
        pending = None
        for segment_index, segment in enumerate(segments):
            position = segment.data_start if segment.packed else segment.start
            while position < segment.end:
                if not segment.packed:
                    if position == segment.start:
                        tag, position = _read_varint(data, position, segment.end)
                        if (tag >> 3) != 3 or (tag & 0x07) != 0:
                            raise SliceError('unexpected field inside coords')
                    if position >= segment.data_end:
                        break
                value_start = position
                raw, position = _read_varint(data, position, segment.data_end)

                while spec_index < len(specs) and global_scalar >= specs[spec_index].scalar_end:
                    spec_index += 1
                    sum_coord = [0] * dimension
                    vertex = 0
                    pending = None
                if spec_index >= len(specs):
                    raise SliceError('more coordinate values than ring lengths')
                spec = specs[spec_index]
                if global_scalar < spec.scalar_start:
                    raise SliceError('ring lengths leave a coordinate gap')
                if global_scalar == spec.scalar_start:
                    sum_coord = [0] * dimension
                    vertex = 0
                    if spec.byte_start is None:
                        spec.byte_start = value_start

                axis = (global_scalar - spec.scalar_start) % dimension
                if axis == 0 and vertex % self.checkpoint_interval == 0:
                    pending = [vertex, tuple(sum_coord), global_scalar,
                               global_offset + segment_index, None]

                sum_coord[axis] += _zigzag(raw)
                if pending is not None:
                    pending[4] = position
                global_scalar += 1
                if global_scalar == spec.scalar_end:
                    spec.byte_end = position
                if axis == dimension - 1:
                    if pending is not None:
                        spec.checkpoints.append(Checkpoint(
                            vertex=pending[0], coord=tuple(sum_coord),
                            scalar=pending[2], segment_index=pending[3],
                            position=pending[4]))
                        pending = None
                    if spec.first_coord is None and vertex == 0:
                        spec.first_coord = tuple(sum_coord)
                    vertex += 1
                    if vertex == spec.vertex_count:
                        sum_coord = [0] * dimension
                        vertex = 0

        if spec_index < len(specs) and global_scalar < specs[-1].scalar_end:
            raise SliceError('not enough coordinate values for ring lengths')
        if global_scalar < total:
            raise SliceError('coordinate scan did not consume every value')
        for spec in specs:
            spec.freeze(dimension)

    def resolve(self, feature=0, feature_id=None, occurrence=0, polygon=0, ring=0):
        """Find one original ring structurally (never by coordinate values)."""
        if feature_id is not None:
            matches = [entry for entry in self.features if entry.id == feature_id]
            if not matches and not isinstance(feature_id, (int, str)):
                raise SliceError('feature id must be a string or integer')
            if not matches:
                if isinstance(feature_id, str):
                    try:
                        numeric = int(feature_id)
                    except ValueError:
                        numeric = None
                    if numeric is not None:
                        matches = [entry for entry in self.features if entry.id == numeric]
                elif isinstance(feature_id, int):
                    matches = [entry for entry in self.features if entry.id == str(feature_id)]
            if occurrence < 0 or occurrence >= len(matches):
                raise SliceError('feature id %r occurrence %d not found'
                                 % (feature_id, occurrence))
            entry = matches[occurrence]
        elif isinstance(feature, str):
            matches = [entry for entry in self.features if entry.id == feature]
            if occurrence < 0 or occurrence >= len(matches):
                raise SliceError('feature id %r occurrence %d not found'
                                 % (feature, occurrence))
            entry = matches[occurrence]
        else:
            try:
                entry = self.features[feature]
            except (IndexError, TypeError):
                raise SliceError('feature index %r not found' % (feature,))
            if occurrence:
                raise SliceError('occurrence is only valid with a feature id')
        if entry.geometry_type not in (TYPE_POLYGON, TYPE_MULTIPOLYGON):
            raise SliceError('feature %d geometry is %s, not Polygon or MultiPolygon'
                             % (entry.feature_index, entry.geometry_name))
        if entry.geometry_type == TYPE_POLYGON and polygon != 0:
            raise SliceError('a Polygon has only polygon index 0')
        return entry.ring(polygon, ring)

    def slice(self, feature=0, feature_id=None, occurrence=0, polygon=0, ring=0,
              start=0, direction=1, edges=1, return_result=False):
        ring_entry = self.resolve(feature=feature, feature_id=feature_id,
                                  occurrence=occurrence, polygon=polygon, ring=ring)
        if not ring_entry.vertex_count:
            raise SliceError('ring has no stored vertices')
        if not isinstance(start, int) or start < 0 or start >= ring_entry.vertex_count:
            raise SliceError('start vertex %d is outside ring of %d vertices'
                             % (start, ring_entry.vertex_count))
        if not isinstance(edges, int) or edges < 0:
            raise SliceError('edges must be a non-negative integer')

        if isinstance(direction, str):
            if direction.lower() in ('forward', '+', 'positive', 'cw', 'clockwise'):
                direction = 1
            elif direction.lower() in ('reverse', 'backward', '-', 'negative', 'ccw', 'counterclockwise'):
                direction = -1
            else:
                raise SliceError('direction must be forward or reverse')
        if direction not in (1, -1, True, False):
            raise SliceError('direction must be +1/-1 or forward/reverse')
        step = 1 if direction in (1, True) else -1

        positions = [start]
        current = start
        for _ in range(edges):
            current = (current + step) % ring_entry.vertex_count
            positions.append(current)

        required = sorted(set(positions))
        runs = []
        for index in required:
            if runs and index == runs[-1][1] + 1:
                runs[-1][1] = index
            else:
                runs.append([index, index])

        coordinates_by_vertex = {}
        source_ranges = []
        decoded_vertices = 0
        checkpoint_vertices = []
        checkpoint_positions = []
        for low, high in runs:
            coordinates, span, decoded, checkpoint = self._decode_run(ring_entry, low, high)
            coordinates_by_vertex.update(coordinates)
            decoded_vertices += decoded
            checkpoint_vertices.append(checkpoint.vertex)
            checkpoint_positions.append(checkpoint.position)
            if span is not None:
                source_ranges.append(span)

        missing = [index for index in required if index not in coordinates_by_vertex]
        if missing:
            raise SliceError('could not decode ring vertices %r' % (missing,))
        output = tuple(coordinates_by_vertex[index] for index in positions)

        pbf = self._encode_linestring(output)
        result = SliceResult(
            data=pbf,
            coordinates=output,
            vertex_indices=tuple(positions),
            first_vertex=output[0],
            last_vertex=output[-1],
            ring=ring_entry,
            source_ranges=tuple(source_ranges),
            checkpoint_vertices=tuple(checkpoint_vertices),
            checkpoint_positions=tuple(checkpoint_positions),
            decoded_vertices=decoded_vertices,
            precision=self.precision,
            dimensions=self.dimensions or 2,
            checkpoint_interval=self.checkpoint_interval,
        )
        return result if return_result else pbf

    def _decode_run(self, ring, low, high):
        checkpoint = ring.checkpoint_for(low)
        coordinates = {}
        vertex = checkpoint.vertex
        coord = checkpoint.coord
        if low <= vertex <= high:
            coordinates[vertex] = coord
        if vertex >= high:
            return coordinates, None, 0, checkpoint

        dimension = self.dimensions or 2
        cursor = _ScalarReader(self._data, self.segments,
                               checkpoint.segment_index, checkpoint.position)
        decoded = 0
        while vertex < high:
            deltas = [cursor.read() for _ in range(dimension)]
            coord = tuple(coord[axis] + deltas[axis] for axis in range(dimension))
            vertex += 1
            decoded += 1
            if low <= vertex <= high:
                coordinates[vertex] = coord
        span = cursor.source_range()
        if span is not None:
            start_scalar = checkpoint.scalar + dimension
            end_scalar = min(ring.scalar_end, start_scalar + decoded * dimension)
            span = SourceRange(span.start_byte, span.end_byte,
                               start_scalar, end_scalar)
        return coordinates, span, decoded, checkpoint

    def _encode_linestring(self, coordinates):
        dimension = self.dimensions or 2
        data = geobuf_pb2.Data()
        data.dimensions = dimension
        data.precision = self.precision
        data.geometry.type = TYPE_LINESTRING
        sums = [0] * dimension
        for coord in coordinates:
            for axis in range(dimension):
                data.geometry.coords.append(coord[axis] - sums[axis])
                sums[axis] = coord[axis]
        return data.SerializeToString()


def _type_name(type_code):
    if 0 <= type_code < len(_TYPE_NAMES):
        return _TYPE_NAMES[type_code]
    return 'Unknown'


def _archive_data(archive):
    if isinstance(archive, (bytes, bytearray, memoryview)):
        return bytes(archive)
    if isinstance(archive, (str, os.PathLike)):
        with open(archive, 'rb') as stream:
            return stream.read()
    if hasattr(archive, 'read'):
        return archive.read()
    raise TypeError('archive must be bytes, a path, or a binary stream')


def slice_ring(archive, feature=0, feature_id=None, occurrence=0, polygon=0,
               ring=0, start=0, direction=1, edges=1, checkpoint_interval=64):
    """Slice one original polygon ring into a standalone LineString Geobuf.

    ``feature`` is a zero-based feature index.  If ``feature_id`` is given,
    ``occurrence`` chooses among features sharing that id (the first is 0).
    ``polygon`` and ``ring`` choose the original ring structurally, never by
    searching coordinate values.  ``start`` is a zero-based stored vertex
    index, ``direction`` is ``forward``/``1`` or ``reverse``/``-1``, and
    ``edges`` is how many ring edges to walk.  The return value is the new
    Geobuf byte string.
    """
    archive = _archive_data(archive)
    if isinstance(archive, ArchiveIndex):
        index = archive
    else:
        if not isinstance(archive, (bytes, bytearray, memoryview)):
            archive = _archive_data(archive)
        index = ArchiveIndex(archive, checkpoint_interval=checkpoint_interval)
    return index.slice(feature=feature, feature_id=feature_id,
                       occurrence=occurrence, polygon=polygon, ring=ring,
                       start=start, direction=direction, edges=edges)


def index_info(archive, checkpoint_interval=64):
    """Return a JSON-safe structural index of the sealed archive."""
    if isinstance(archive, ArchiveIndex):
        index = archive
    else:
        if not isinstance(archive, (bytes, bytearray, memoryview)):
            archive = _archive_data(archive)
        index = ArchiveIndex(archive, checkpoint_interval=checkpoint_interval)
    result = {
        'dimensions': index.dimensions,
        'precision': index.precision,
        'coordinate_values_scanned': index.coordinate_values_scanned,
        'coordinate_values_stored': index.coordinate_values_stored,
        'features': [
            {
                'index': entry.feature_index,
                'id': entry.id,
                'geometry': entry.geometry_name,
                'polygons': [
                    {
                        'polygon': polygon.polygon_index,
                        'rings': [
                            {
                                'ring': ring.ring_index,
                                'vertices': ring.vertex_count,
                                'first': list(ring.first_coord) if ring.first_coord else None,
                                'checkpoints': len(ring.checkpoints),
                                'checkpoint_positions': [cp.position for cp in ring.checkpoints],
                                'byte_start': ring.byte_start,
                                'byte_end': ring.byte_end,
                                'scalar_start': ring.scalar_start,
                                'scalar_end': ring.scalar_end,
                            }
                            for ring in polygon.rings
                        ],
                    }
                    for polygon in entry.polygons
                ],
            }
            for entry in index.features
        ],
    }
    return result


def slice_ring_info(archive, feature=0, feature_id=None, occurrence=0, polygon=0,
                    ring=0, start=0, direction=1, edges=1,
                    checkpoint_interval=64):
    """Like :func:`slice_ring`, but return a :class:`SliceResult`."""
    if isinstance(archive, ArchiveIndex):
        index = archive
    else:
        if not isinstance(archive, (bytes, bytearray, memoryview)):
            archive = _archive_data(archive)
        index = ArchiveIndex(archive, checkpoint_interval=checkpoint_interval)
    return index.slice(feature=feature, feature_id=feature_id,
                       occurrence=occurrence, polygon=polygon, ring=ring,
                       start=start, direction=direction, edges=edges,
                       return_result=True)
