"""JSON parameter archives for f90nml calibration data.

This module defines the ``f90nml-param-archive`` JSON format and the tools
used by the calibration bench to:

* pack a parsed Fortran namelist (``f90nml.Namelist``) into a plain-JSON
  archive that preserves complex numbers, derived types (including arrays of
  derived types with missing stations) and non-zero array start indices on
  every axis;
* unpack an archive back into an ``f90nml.Namelist`` (so ``Namelist.write``
  can emit native namelist text) or directly emit explicit-cell Fortran
  assignments;
* migrate the two legacy JSON product batches:

  - plain dictionaries (ordinary nested JSON objects/lists, zero-based
    positions);
  - ``Namelist.todict(complex_tuple=True)`` output, where complex scalars and
    arrays are emitted as ``[re, im]`` pairs and flagged by variable-level
    ``_complex`` markers, together with ``_start_index`` physical bases;

* quarantine pair-shaped entries such as a bare ``[1, 0]`` that have no
  ``_complex`` marker and no physical-index evidence, listing them as
  *pending evidence* while migrating every other recoverable entry.

Every value in an archive document is an ordinary JSON value (object, array,
string, number, boolean or null).  Type information that JSON cannot express
directly is carried by small tagged envelopes using the reserved ``"@arc"``
key (Fortran names cannot contain ``@``)::

    {"@arc": "complex", "re": 1.0, "im": 0.0}
    {"@arc": "array", "rank": 2, "start": [-1, 0], "extent": [3, 3],
     "cells": [{"i": [-1, 0], "v": {"@arc": "complex", "re": 1.0, "im": 2.0}}]}
    {"@arc": "derived", "fields": {"response": {"@arc": "complex", ...}}}

Array cells are keyed by their *physical* index tuple in the same axis order
as the namelist source.  Assigned cells are listed in ``cells``; physical
grid positions absent from ``cells`` are unassigned (null) cells.
"""
from __future__ import print_function

import argparse
import json
import numbers
import os
import sys
from collections import OrderedDict

from f90nml.namelist import Namelist

SCHEMA = "f90nml-param-archive"
FORMAT_VERSION = 1

ARC = "@arc"
TAG_COMPLEX = "complex"
TAG_ARRAY = "array"
TAG_DERIVED = "derived"

METADATA_KEYS = ("_complex", "_start_index", "_positional", "_sliced_attrs")

# Sentinel used while migrating an ambiguous legacy entry that is diverted
# to the pending-evidence list.
_QUARANTINED = object()


class ArchiveError(ValueError):
    """Raised when an archive document is invalid or cannot be decoded."""


# ---------------------------------------------------------------------------
# Low-level node constructors
# ---------------------------------------------------------------------------

def complex_node(re, im):
    """Build a tagged complex-scalar node (JSON-native numbers)."""
    return OrderedDict([
        (ARC, TAG_COMPLEX),
        ("re", float(re)),
        ("im", float(im)),
    ])


def derived_node(fields, positional_row=None, start_index=None,
                 positional=None, sliced_attrs=None):
    """Build a tagged derived-type node."""
    node = OrderedDict([(ARC, TAG_DERIVED), ("fields", OrderedDict(fields))])
    if positional_row is not None:
        node["positional_row"] = list(positional_row)
    if start_index:
        node["start_index"] = OrderedDict(
            (str(var), list(starts)) for var, starts in start_index.items())
    if positional:
        node["positional"] = list(positional)
    if sliced_attrs:
        node["sliced_attrs"] = OrderedDict(
            (str(var), list(fields))
            for var, fields in sliced_attrs.items())
    return node


def array_node(start, extent, cells):
    """Build a tagged array node.

    ``start`` and ``extent`` are per-axis lists in namelist source-axis order.
    ``cells`` is an iterable of ``{"i": physical_index_tuple, "v": node}``.
    Cells are sorted by physical index for deterministic output.
    """
    ordered_cells = sorted(
        ({"i": list(cell["i"]), "v": cell["v"]} for cell in cells),
        key=lambda cell: tuple(cell["i"]),
    )
    return OrderedDict([
        (ARC, TAG_ARRAY),
        ("rank", len(start)),
        ("start", list(start)),
        ("extent", list(extent)),
        ("cells", ordered_cells),
    ])


def is_envelope(node, tag=None):
    """Return True if ``node`` is a tagged archive envelope."""
    return (isinstance(node, dict) and ARC in node
            and (tag is None or node.get(ARC) == tag))


def _is_number(value):
    return isinstance(value, numbers.Number) and not isinstance(value, bool)


def is_pair(value):
    """Return True for a bare two-number list such as ``[1, 0]``."""
    return (isinstance(value, list) and len(value) == 2
            and all(_is_number(v) for v in value))


# ---------------------------------------------------------------------------
# Encoding: f90nml Namelist / plain Python data -> canonical archive document
# ---------------------------------------------------------------------------

def _to_native_scalar(value):
    """Coerce numpy/scalar-like values to JSON-native Python values."""
    # NOTE: numbers.Real is a subclass of numbers.Complex, so the Real/Integral
    # branches must be tested before the generic Complex branch (a float has
    # an imaginary part of zero but is not a complex datum).
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        return float(value)
    if isinstance(value, numbers.Complex):
        return complex_node(value.real, value.imag)
    if isinstance(value, str):
        return value
    if value is None:
        return None
    if hasattr(value, "tolist"):
        return _encode_scalar(value.tolist())
    raise ArchiveError(
        "Cannot encode value of type {0!r} as a JSON archive node".format(
            type(value).__name__))


def _encode_scalar(value):
    """Encode a leaf value (no containers) into a canonical node."""
    return _to_native_scalar(value)


def _tree_coords(tree, coord=()):
    """Yield ``(outer_to_inner_offset_tuple, leaf)`` for a nested list tree."""
    if isinstance(tree, list):
        for offset, item in enumerate(tree):
            for result in _tree_coords(item, coord + (offset,)):
                yield result
    else:
        yield coord, tree


def _tree_rank_and_shape(tree):
    """Return ``(rank, outer_to_inner dimensions)`` of a nested list tree."""
    coords = list(_tree_coords(tree))
    if not coords:
        return 0, ()
    rank = max(len(coord) for coord, _ in coords)
    dims = []
    for level in range(rank):
        dim = 0
        for coord, _ in coords:
            if len(coord) > level:
                dim = max(dim, coord[level] + 1)
        dims.append(dim)
    return rank, tuple(dims)


def _physical_index(start_components, source_offset):
    """Map zero-based source-order offsets to physical indices.

    A concrete integer start is added to the offset; a ``None`` start (unknown
    lower bound) leaves the offset as the index component.
    """
    index = []
    for base, offset in zip(start_components, source_offset):
        if isinstance(base, int) and not isinstance(base, bool):
            index.append(base + offset)
        else:
            index.append(offset)
    return index


def _encode_derived(value):
    """Encode a Namelist (or plain dict) as a derived-type node."""
    fields = OrderedDict()
    positional_row = None

    items = value.items() if hasattr(value, "items") else value
    for field_name, field_value in items:
        name = str(field_name)
        if name == "_positional_row":
            positional_row = [_encode_scalar(v) for v in field_value]
            continue
        fields[name] = _encode_variable(name, field_value, value)

    start_index = {}
    for var, starts in getattr(value, "start_index", {}).items():
        start_index[str(var)] = [
            None if axis is None else int(axis) for axis in starts]
    positional = sorted(getattr(value, "positional", set()) or ())
    sliced_attrs = {
        str(var): sorted(fields)
        for var, fields in getattr(value, "sliced_attrs", {}).items()
    }

    return derived_node(
        fields, positional_row=positional_row, start_index=start_index,
        positional=positional, sliced_attrs=sliced_attrs)


def _start_map(scope):
    """Return the ``{var: [axis starts]}`` metadata of a scope."""
    start_index = getattr(scope, "start_index", None)
    if start_index:
        return dict(start_index)
    if isinstance(scope, dict):
        meta = scope.get("_start_index")
        if isinstance(meta, dict):
            return meta
    return {}


def _encode_list(var_name, value, scope):
    """Encode a list, distinguishing derived-type arrays from numeric trees."""
    start_map = _start_map(scope)
    recorded_start = start_map.get(var_name)

    # Array of derived types (possibly with None holes, e.g. stations 0/2).
    has_derived = any(isinstance(item, (Namelist, dict)) for item in value)
    all_derived_or_null = all(
        isinstance(item, (Namelist, dict)) or item is None for item in value)
    if has_derived and all_derived_or_null:
        base = 0
        if isinstance(recorded_start, (list, tuple)) and recorded_start:
            first = recorded_start[0]
            if isinstance(first, int) and not isinstance(first, bool):
                base = first
        cells = []
        for offset, element in enumerate(value):
            if element is None:
                continue
            cells.append({
                "i": [base + offset if isinstance(base, int) else offset],
                "v": _encode_derived(element),
            })
        start = [base] if isinstance(base, int) else [None]
        return array_node(start, [len(value)], cells)

    # Primitive (numeric/logical/string/complex/null) nested array.
    rank, tree_dims = _tree_rank_and_shape(value)
    if rank == 0:
        # Empty list: represent as a rank-1 array with zero extent.
        return array_node([0], [0], [])

    start_components = []
    for axis in range(rank):
        if isinstance(recorded_start, (list, tuple)) and axis < len(recorded_start):
            start_components.append(recorded_start[axis])
        else:
            start_components.append(None)

    cells = []
    for tree_coord, leaf in _tree_coords(value):
        if leaf is None:
            # Unassigned padded cell; its grid position is implied by extent.
            continue
        source_offset = tuple(reversed(tree_coord))
        physical = _physical_index(start_components, source_offset)
        cells.append({"i": physical, "v": _encode_scalar(leaf)})

    # Tree dimensions are outer->inner (last source axis -> first source axis);
    # reverse them back to namelist source-axis order.
    extent_source = [tree_dims[rank - 1 - axis] for axis in range(rank)]
    return array_node(list(start_components), extent_source, cells)


def _encode_variable(name, value, scope):
    """Encode one named variable of a namelist group/derived scope."""
    if isinstance(value, Namelist) or (isinstance(value, dict)
                                        and not is_envelope(value)):
        return _encode_derived(value)
    if isinstance(value, list):
        return _encode_list(name, value, scope)
    return _encode_scalar(value)


def encode_group(group):
    """Encode one namelist group (a ``Namelist``) as a group archive doc."""
    entries = OrderedDict()
    for key, value in group.items():
        name = str(key)
        if name.startswith("_"):
            # Metadata lives in the group attributes, not the data tree.
            continue
        entries[name] = _encode_variable(name, value, group)

    start_index = {}
    for var, starts in getattr(group, "start_index", {}).items():
        start_index[str(var)] = [
            None if axis is None else int(axis) for axis in starts
        ]

    positional = sorted(getattr(group, "positional", set()) or ())
    sliced_attrs = {
        str(var): sorted(fields)
        for var, fields in getattr(group, "sliced_attrs", {}).items()
    }

    return OrderedDict([
        ("start_index", start_index),
        ("positional", positional),
        ("sliced_attrs", sliced_attrs),
        ("entries", entries),
    ])


def nml_to_archive(nml, source=None):
    """Convert an ``f90nml.Namelist`` (or plain group dict) to an archive doc.

    The returned document contains only JSON-native values and tagged
    envelopes; ``json.dumps`` works directly on it.
    """
    if isinstance(nml, Namelist):
        root = nml
    elif isinstance(nml, dict):
        root = Namelist(nml)
    else:
        raise TypeError("nml_to_archive expects an f90nml.Namelist or dict")

    groups = OrderedDict()
    for key, group in root.items():
        groups[str(key)] = encode_group(group)

    doc = OrderedDict([
        ("schema", SCHEMA),
        ("format_version", FORMAT_VERSION),
        ("source", source if source is not None else {"kind": "f90nml"}),
        ("groups", groups),
        ("pending", []),
    ])
    return doc


def build_archive(nml, source=None):
    """Alias for :func:`nml_to_archive`."""
    return nml_to_archive(nml, source=source)


# ---------------------------------------------------------------------------
# Decoding: archive document -> f90nml Namelist
# ---------------------------------------------------------------------------

def _build_tree(dimensions):
    """Build a dense nested list with ``None`` leaves from outer->inner dims."""
    if len(dimensions) == 1:
        return [None for _ in range(dimensions[0])]
    return [_build_tree(dimensions[1:]) for _ in range(dimensions[0])]


def decode_node(node):
    """Decode a canonical node back into Python/f90nml objects.

    Complex envelopes become ``complex``; derived envelopes become
    ``Namelist``; array envelopes become the f90nml-style nested list tree
    (outermost list = last namelist axis).
    """
    if is_envelope(node, TAG_COMPLEX):
        return complex(node["re"], node["im"])

    if is_envelope(node, TAG_DERIVED):
        derived = Namelist()
        for field_name, field_node in node.get("fields", {}).items():
            derived[field_name] = decode_node(field_node)
        if "positional_row" in node:
            derived["_positional_row"] = [
                decode_node(item) for item in node["positional_row"]
            ]
        if "start_index" in node:
            derived.start_index = {
                str(var): list(starts)
                for var, starts in node["start_index"].items()
            }
        if "positional" in node:
            derived._positional = set(node["positional"])
        if "sliced_attrs" in node:
            derived._sliced_attrs = {
                str(var): set(fields)
                for var, fields in node["sliced_attrs"].items()
            }
        return derived

    if is_envelope(node, TAG_ARRAY):
        rank = int(node["rank"])
        start = node.get("start", [None] * rank)
        extent = node["extent"]
        if rank == 0 or not extent:
            return []

        # Tree axes are reversed relative to the source-axis index order.
        tree_dims = [extent[rank - 1 - level] for level in range(rank)]
        tree = _build_tree(tree_dims)

        for cell in node.get("cells", []):
            physical = cell["i"]
            source_offsets = []
            for axis in range(rank):
                base = start[axis] if axis < len(start) else None
                if isinstance(base, int) and not isinstance(base, bool):
                    source_offsets.append(physical[axis] - base)
                else:
                    # Unknown base: the stored component is the offset.
                    source_offsets.append(physical[axis])
            tree_coord = tuple(reversed(source_offsets))

            target = tree
            for level in range(rank - 1):
                target = target[tree_coord[level]]
            target[tree_coord[-1]] = decode_node(cell["v"])

        return tree

    # Ordinary JSON scalar (or a plain container in a hand-written doc).
    if isinstance(node, dict):
        return Namelist(node)
    if isinstance(node, list):
        return [decode_node(item) for item in node]
    return node


def archive_to_nml(doc):
    """Decode an archive document into an :class:`f90nml.Namelist`."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ArchiveError(
            "Not a {0} document (missing schema marker)".format(SCHEMA))

    root = Namelist()
    for group_name, group_doc in doc.get("groups", {}).items():
        group = Namelist()

        start_index = {}
        for var, starts in (group_doc.get("start_index") or {}).items():
            start_index[var] = list(starts)
        group.start_index = start_index
        group._positional = set(group_doc.get("positional") or [])
        group._sliced_attrs = {
            var: set(fields)
            for var, fields in (group_doc.get("sliced_attrs") or {}).items()
        }

        for var, node in (group_doc.get("entries") or {}).items():
            group[var] = decode_node(node)

        root[group_name] = group

    return root


# ---------------------------------------------------------------------------
# File / JSON IO and the queryable ParamArchive wrapper
# ---------------------------------------------------------------------------

def loads_archive(text):
    """Parse archive JSON text into a document dict."""
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ArchiveError("Invalid archive JSON: {0}".format(exc))
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ArchiveError("JSON is not a {0} archive".format(SCHEMA))
    return doc


def load_archive(path):
    """Load an archive document from a JSON file."""
    with open(path, "r", encoding="utf-8") as handle:
        return loads_archive(handle.read())


def dump_archive(doc, path):
    """Write an archive document as pretty ordinary JSON."""
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return path


def archive_to_json(doc):
    """Return the archive document as pretty JSON text."""
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


class ParamArchive(object):
    """Queryable wrapper around an archive document.

    Typical use::

        arc = ParamArchive.load("calib_archive.json")
        arc.groups                       # ["calib"]
        arc.cell("calib", "station", 2)  # decoded derived-type at station 2
        arc.cells("calib", "cube")       # [(index_tuple, value), ...]
        arc.pending                      # pending-evidence records
        arc.write_nml("calib.nml")       # explicit-cell Fortran export
    """

    def __init__(self, doc):
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            raise ArchiveError("Not a {0} archive".format(SCHEMA))
        self.doc = doc

    @classmethod
    def load(cls, path):
        return cls(load_archive(path))

    @classmethod
    def loads(cls, text):
        return cls(loads_archive(text))

    def dump(self, path):
        return dump_archive(self.doc, path)

    def to_json(self):
        return archive_to_json(self.doc)

    @property
    def groups(self):
        return list(self.doc.get("groups", {}).keys())

    @property
    def pending(self):
        return list(self.doc.get("pending", []))

    def group_doc(self, group):
        try:
            return self.doc["groups"][group]
        except KeyError:
            raise KeyError("Unknown archive group: {0!r}".format(group))

    def entry_node(self, group, var):
        return self.group_doc(group)["entries"][var]

    def has_entry(self, group, var):
        return var in self.group_doc(group).get("entries", {})

    def value(self, group, var):
        """Decode and return the full variable value."""
        return decode_node(self.entry_node(group, var))

    def cells(self, group, var):
        """Return ``[(physical_index_tuple, decoded_cell_value), ...]``."""
        node = self.entry_node(group, var)
        if not is_envelope(node, TAG_ARRAY):
            raise ArchiveError(
                "{0}.{1} is not an array node".format(group, var))
        result = []
        for cell in node.get("cells", []):
            result.append((tuple(cell["i"]), decode_node(cell["v"])))
        return result

    def cell(self, group, var, index):
        """Return the decoded value at one physical array index.

        ``index`` may be an int (rank 1) or an iterable of ints.  Raises
        ``KeyError`` for an unassigned/absent physical cell.
        """
        index_tuple = (index,) if isinstance(index, numbers.Integral) else tuple(index)
        node = self.entry_node(group, var)
        if not is_envelope(node, TAG_ARRAY):
            raise ArchiveError(
                "{0}.{1} is not an array node".format(group, var))
        for cell in node.get("cells", []):
            if tuple(cell["i"]) == index_tuple:
                return decode_node(cell["v"])
        raise KeyError(
            "Unassigned physical cell {0}.{1}{2}".format(
                group, var, index_tuple))

    def start_index(self, group, var=None):
        starts = self.group_doc(group).get("start_index", {})
        if var is None:
            return dict(starts)
        if var in starts:
            return list(starts[var])
        # Fall back to the per-array start carried by the envelope (e.g. an
        # entry promoted from pending evidence).
        node = self.group_doc(group).get("entries", {}).get(var)
        if is_envelope(node, TAG_ARRAY):
            return list(node.get("start", []))
        return []

    def to_nml(self):
        """Return an ``f90nml.Namelist`` reconstructed from the archive."""
        return archive_to_nml(self.doc)

    def to_namelist_text(self):
        """Render explicit-cell native Fortran namelist text."""
        return emit_namelist(self.doc)

    def write_nml(self, path):
        """Write native namelist text (explicit physical-cell assignments)."""
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(self.to_namelist_text())
        return path

    def summary(self):
        group_summaries = OrderedDict()
        for group, gdoc in self.doc.get("groups", {}).items():
            entries = gdoc.get("entries", {})
            arrays = sum(1 for node in entries.values()
                         if is_envelope(node, TAG_ARRAY))
            derived = sum(1 for node in entries.values()
                          if is_envelope(node, TAG_DERIVED))
            complexes = sum(1 for node in entries.values()
                            if is_envelope(node, TAG_COMPLEX))
            group_summaries[group] = OrderedDict([
                ("variables", len(entries)),
                ("arrays", arrays),
                ("derived_types", derived),
                ("complex_scalars", complexes),
                ("start_index", gdoc.get("start_index", {})),
            ])
        return OrderedDict([
            ("schema", self.doc.get("schema")),
            ("format_version", self.doc.get("format_version")),
            ("groups", group_summaries),
            ("pending_evidence", len(self.pending)),
        ])


# ---------------------------------------------------------------------------
# Native Fortran namelist emission (explicit physical cells)
# ---------------------------------------------------------------------------

def _f90_number(value):
    if isinstance(value, bool):
        return ".true." if value else ".false."
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _f90_scalar(node):
    """Render a canonical scalar/complex node as a Fortran value token."""
    if is_envelope(node, TAG_COMPLEX):
        return "({0}, {1})".format(_f90_number(node["re"]),
                                   _f90_number(node["im"]))
    if node is None:
        return ""
    if isinstance(node, bool):
        return ".true." if node else ".false."
    if isinstance(node, str):
        return "'{0}'".format(node.replace("'", "''"))
    if isinstance(node, (int, float)):
        return _f90_number(node)
    raise ArchiveError("Cannot render node as Fortran scalar: {0!r}".format(node))


def _emit_derived_fields(prefix, derived_node, lines, indent):
    """Emit ``prefix%field = ...`` lines for a derived-type node."""
    for field_name, field_node in derived_node.get("fields", {}).items():
        path = "{0}%{1}".format(prefix, field_name)
        if is_envelope(field_node, TAG_DERIVED):
            _emit_derived_fields(path, field_node, lines, indent)
        elif is_envelope(field_node, TAG_ARRAY):
            _emit_array_assignments(path, field_node, lines, indent)
        else:
            lines.append("{0}{1} = {2}".format(indent, path,
                                               _f90_scalar(field_node)))

    if "positional_row" in derived_node:
        values = ", ".join(_f90_scalar(item)
                           for item in derived_node["positional_row"])
        lines.append("{0}{1} = {2}".format(indent, prefix, values))


def _index_suffix(index):
    return "({0})".format(",".join(str(component) for component in index))


def _emit_array_assignments(name, array_node, lines, indent):
    """Emit Fortran assignments for an array node.

    Dense rank-1 scalar arrays are emitted as a single assignment (plain
    list when the lower bound is unknown, otherwise an explicit
    ``lo:hi`` range), which is also the form f90nml handles most robustly
    for fields inside derived-type arrays.  Sparse or multidimensional
    arrays fall back to one explicit indexed assignment per assigned cell.
    """
    cells = array_node.get("cells", [])
    rank = int(array_node.get("rank", 1))
    start = array_node.get("start", [])

    if rank == 1 and cells:
        ordered = sorted(cells, key=lambda cell: tuple(cell["i"]))
        indices = [tuple(cell["i"])[0] for cell in ordered]
        lo, hi = min(indices), max(indices)
        contiguous = indices == list(range(lo, hi + 1))
        scalar_cells = all(
            not is_envelope(cell["v"], TAG_DERIVED)
            and not is_envelope(cell["v"], TAG_ARRAY)
            for cell in ordered)
        if contiguous and scalar_cells:
            values = ", ".join(_f90_scalar(cell["v"]) for cell in ordered)
            if start and isinstance(start[0], int) and not isinstance(
                    start[0], bool):
                suffix = _index_suffix([lo]) if lo == hi \
                    else "({0}:{1})".format(lo, hi)
            else:
                # Unknown/zero-convention base: use the plain list form,
                # exactly like the original unindexed namelist assignment.
                suffix = ""
            lines.append("{0}{1}{2} = {3}".format(indent, name, suffix,
                                                  values))
            return

    for cell in cells:
        target = name + _index_suffix(cell["i"])
        cell_node = cell["v"]
        if is_envelope(cell_node, TAG_DERIVED):
            _emit_derived_fields(target, cell_node, lines, indent)
        elif is_envelope(cell_node, TAG_ARRAY):
            # Nested array cell (e.g. array of arrays): flatten one more index.
            _emit_array_assignments(target, cell_node, lines, indent)
        else:
            lines.append("{0}{1} = {2}".format(
                indent, target, _f90_scalar(cell_node)))


def emit_namelist(doc):
    """Render an archive document as a native Fortran 90 namelist string.

    Every assigned cell is emitted as an explicit indexed assignment, so the
    physical index bases, complex parts and sparse unassigned grid positions
    survive a round trip through any conforming namelist reader (including
    f90nml).
    """
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ArchiveError("Not a {0} archive".format(SCHEMA))

    lines = []
    indent = "    "
    for group_name, group_doc in doc.get("groups", {}).items():
        lines.append("&{0}".format(group_name))
        for var_name, node in group_doc.get("entries", {}).items():
            if is_envelope(node, TAG_DERIVED):
                _emit_derived_fields(var_name, node, lines, indent)
            elif is_envelope(node, TAG_ARRAY):
                _emit_array_assignments(var_name, node, lines, indent)
            else:
                lines.append("{0}{1} = {2}".format(
                    indent, var_name, _f90_scalar(node)))
        lines.append("/")
    return "\n".join(lines) + "\n"


def export_namelist(doc_or_archive, path):
    """Write an archive (doc or :class:`ParamArchive`) as a namelist file."""
    doc = doc_or_archive.doc if isinstance(doc_or_archive, ParamArchive) \
        else doc_or_archive
    text = emit_namelist(doc)
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


# ---------------------------------------------------------------------------
# Legacy archive migration
# ---------------------------------------------------------------------------

def detect_dialect(obj):
    """Identify the dialect of a parsed legacy JSON document.

    Returns ``"archive"`` for a new-style archive, ``"marked"`` for a
    ``todict(complex_tuple=True)`` product (``_complex`` / ``_start_index``
    metadata), and ``"plain"`` for an ordinary dictionary batch.
    """
    if isinstance(obj, dict) and obj.get("schema") == SCHEMA:
        return "archive"

    def has_metadata(value):
        if isinstance(value, dict):
            if any(key in value for key in METADATA_KEYS):
                return True
            return any(has_metadata(item) for item in value.values())
        if isinstance(value, list):
            return any(has_metadata(item) for item in value)
        return False

    return "marked" if has_metadata(obj) else "plain"


def _scalar_node(raw):
    """Convert a legacy JSON scalar to a canonical leaf node."""
    if isinstance(raw, complex):  # pragma: no cover - JSON never yields complex
        return complex_node(raw.real, raw.imag)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float, str)) or raw is None:
        return raw
    raise ArchiveError("Unsupported legacy scalar type: {0!r}".format(type(raw)))


def _tree_array_node(raw, start=None, complex_pairs=False):
    """Build an array envelope from a legacy nested list tree.

    With ``complex_pairs=True``, bare two-number lists at leaf position are
    interpreted as ``[re, im]`` complex values (the ``todict`` encoding).
    """
    def is_leaf(item):
        if not isinstance(item, list):
            return True
        return complex_pairs and is_pair(item)

    # Walk coordinates while treating complex pairs as leaves.
    coords = []

    def walk(tree, coord=()):
        if is_leaf(tree):
            coords.append((coord, tree))
            return
        for offset, item in enumerate(tree):
            walk(item, coord + (offset,))

    walk(raw)

    if not coords:
        return array_node([0], [0], [])

    rank = max(len(coord) for coord, _ in coords)
    dims_outer = []
    for level in range(rank):
        dim = 0
        for coord, _ in coords:
            if len(coord) > level:
                dim = max(dim, coord[level] + 1)
        dims_outer.append(dim)

    start_components = []
    for axis in range(rank):
        if isinstance(start, (list, tuple)) and axis < len(start):
            start_components.append(start[axis])
        else:
            start_components.append(None)

    cells = []
    for tree_coord, leaf in coords:
        if leaf is None:
            continue
        if complex_pairs and is_pair(leaf):
            node = complex_node(leaf[0], leaf[1])
        elif isinstance(leaf, list):
            # Nested container that was not a complex pair (should not occur
            # for well-formed trees); encode recursively as a scalar tree.
            rank_leaf, _ = _tree_rank_and_shape(leaf)
            node = _tree_array_node(leaf, start=None,
                                    complex_pairs=complex_pairs)
            del rank_leaf
        else:
            node = _scalar_node(leaf)
        source_offset = tuple(reversed(tree_coord))
        physical = _physical_index(start_components, source_offset)
        cells.append({"i": physical, "v": node})

    extent_source = [dims_outer[rank - 1 - axis] for axis in range(rank)]
    return array_node(list(start_components), extent_source, cells)


def _migrate_scope(scope, path, pending, decisions, dialect):
    """Migrate one legacy Namelist-shaped dict into a group/derived doc."""
    if not isinstance(scope, dict):
        raise ArchiveError(
            "Legacy scope at {0} is not an object: {1!r}".format(
                ".".join(path), type(scope).__name__))

    raw_markers = scope.get("_complex", [])
    if isinstance(raw_markers, str):
        markers = {raw_markers}
    else:
        markers = set(raw_markers or [])

    start_meta = scope.get("_start_index")
    if not isinstance(start_meta, dict):
        start_meta = {}

    positional = scope.get("_positional") or []
    sliced = scope.get("_sliced_attrs") or {}
    positional_row = scope.get("_positional_row")
    if positional_row is not None:
        positional_row = [_scalar_node(item) for item in positional_row]

    entries = OrderedDict()
    for var, raw in scope.items():
        if str(var).startswith("_"):
            continue
        var_path = path + [str(var)]
        dotted = ".".join(var_path)

        node = _migrate_variable(
            str(var), raw, markers, start_meta, var_path, dotted,
            pending, decisions, dialect)
        if node is _QUARANTINED:
            continue
        entries[str(var)] = node

    return OrderedDict([
        ("start_index", {str(k): list(v) for k, v in start_meta.items()}),
        ("positional", list(positional)),
        ("sliced_attrs", {str(k): list(v) for k, v in sliced.items()}),
        ("positional_row", positional_row),
        ("entries", entries),
    ])


def _decision_for(dotted, decisions):
    if not decisions:
        return None
    if dotted in decisions:
        return decisions[dotted]
    # Also allow matching the final variable name for top-level entries.
    tail = dotted.split(".")[-1]
    return decisions.get(tail)


def _migrate_variable(var, raw, markers, start_meta, path, dotted,
                      pending, decisions, dialect):
    """Migrate a single legacy variable value."""
    marked_complex = var in markers
    start = start_meta.get(var)
    has_concrete_start = (
        isinstance(start, (list, tuple))
        and any(isinstance(axis, int) and not isinstance(axis, bool)
                for axis in start)
    )

    # Derived-type scope (dict of fields, possibly with its own markers).
    if isinstance(raw, dict):
        scope_doc = _migrate_scope(raw, path, pending, decisions, dialect)
        return derived_node(
            scope_doc["entries"],
            positional_row=scope_doc["positional_row"],
            start_index=scope_doc["start_index"],
            positional=scope_doc["positional"],
            sliced_attrs=scope_doc["sliced_attrs"])

    # Array of derived types: list of field-dicts with None holes.
    if isinstance(raw, list) and raw and all(
            isinstance(item, dict) or item is None for item in raw) \
            and any(isinstance(item, dict) for item in raw):
        base = 0
        if isinstance(start, (list, tuple)) and start and \
                isinstance(start[0], int) and not isinstance(start[0], bool):
            base = start[0]
        cells = []
        for offset, element in enumerate(raw):
            if element is None:
                continue
            child = _migrate_scope(
                element, path + [str(offset)], pending, decisions, dialect)
            cells.append({
                "i": [base + offset],
                "v": derived_node(
                    child["entries"],
                    positional_row=child["positional_row"],
                    start_index=child["start_index"],
                    positional=child["positional"],
                    sliced_attrs=child["sliced_attrs"]),
            })
        return array_node([base], [len(raw)], cells)

    # Marked complex scalar: bare [re, im] pair with a _complex marker.
    if marked_complex and is_pair(raw):
        return complex_node(raw[0], raw[1])

    # Marked complex array/tree: pair leaves are complex values.
    if marked_complex and isinstance(raw, list):
        return _tree_array_node(raw, start=start, complex_pairs=True)

    # Unmarked bare pair: the sole ambiguous shape in the pair dialect.
    if is_pair(raw) and not has_concrete_start and markers:
        decision = _decision_for(dotted, decisions)
        if decision == "complex":
            return complex_node(raw[0], raw[1])
        if decision == "real_array":
            return array_node(
                [0], [2],
                [{"i": [0], "v": _scalar_node(raw[0])},
                 {"i": [1], "v": _scalar_node(raw[1])}])
        if decision is not None:
            raise ArchiveError(
                "Unknown decision {0!r} for {1}; expected 'complex' or "
                "'real_array'".format(decision, dotted))

        record = OrderedDict([
            ("id", "P{0:03d}".format(len(pending) + 1)),
            ("path", list(path)),
            ("dotted_path", dotted),
            ("raw", raw),
            ("dialect", dialect),
            ("reason",
             "Pair-shaped numeric value [a, b] in the todict complex-pair "
             "dialect without a '_complex' marker for this variable and "
             "without concrete physical-index (_start_index) evidence; it "
             "cannot be proven to be either a complex scalar (re, im) or a "
             "real 2-cell array."),
            ("candidates", ["complex_scalar", "real_array"]),
            ("scope_complex_markers", sorted(markers)),
        ])
        pending.append(record)
        return _QUARANTINED

    # Plain scalar.
    if not isinstance(raw, list):
        return _scalar_node(raw)

    # Ordinary numeric/logical/string tree (lists are arrays).  A flat pair
    # inside a scope that does not use _complex markers is a real 2-array.
    return _tree_array_node(raw, start=start, complex_pairs=False)


def migrate_legacy(obj, decisions=None, source=None):
    """Migrate a legacy archive document (plain or marked) to a new archive.

    Parameters
    ----------
    obj : dict
        Parsed legacy JSON document.
    decisions : dict, optional
        Mapping of dotted path (e.g. ``"bench_q.mystery"``) or variable name
        to ``"complex"`` or ``"real_array"``, used to resolve ambiguous
        pair-shaped entries during migration (the 补证 workflow).
    source : dict, optional
        Provenance attached to the produced archive.

    Returns
    -------
    dict
        A new-style archive document.  Entries that could not be proven are
        omitted from ``groups`` and listed in ``pending``.
    """
    dialect = detect_dialect(obj)
    if dialect == "archive":
        return obj

    pending = []
    decisions = decisions or {}

    if dialect == "plain":
        if obj and all(isinstance(value, dict) for value in obj.values()):
            legacy_groups = obj
        else:
            legacy_groups = OrderedDict([("params", obj)])

        groups = OrderedDict()
        for group_name, group_dict in legacy_groups.items():
            entries = OrderedDict()
            for var, raw in group_dict.items():
                if str(var).startswith("_"):
                    continue
                if isinstance(raw, dict):
                    scope_doc = _migrate_scope(
                        raw, [str(group_name), str(var)], pending,
                        decisions, dialect)
                    entries[str(var)] = derived_node(
                        scope_doc["entries"],
                        positional_row=scope_doc["positional_row"],
                        start_index=scope_doc["start_index"],
                        positional=scope_doc["positional"],
                        sliced_attrs=scope_doc["sliced_attrs"])
                elif isinstance(raw, list):
                    entries[str(var)] = _tree_array_node(
                        raw, start=[0] * _rank_of(raw), complex_pairs=False)
                else:
                    entries[str(var)] = _scalar_node(raw)
            groups[str(group_name)] = OrderedDict([
                ("start_index", {}),
                ("positional", []),
                ("sliced_attrs", {}),
                ("entries", entries),
            ])
    else:
        groups = OrderedDict()
        for group_name, group_dict in obj.items():
            if not isinstance(group_dict, dict):
                continue
            group_doc = _migrate_scope(
                group_dict, [str(group_name)], pending, decisions, dialect)
            groups[str(group_name)] = group_doc

    archive = OrderedDict([
        ("schema", SCHEMA),
        ("format_version", FORMAT_VERSION),
        ("source", source if source is not None else OrderedDict([
            ("kind", "legacy-" + dialect),
        ])),
        ("groups", groups),
        ("pending", pending),
        ("migration", OrderedDict([
            ("legacy_dialect", dialect),
            ("pending_evidence", len(pending)),
            ("decisions", dict(decisions)),
        ])),
    ])
    return archive


def _rank_of(tree):
    if not isinstance(tree, list):
        return 0
    _, dims = _tree_rank_and_shape(tree)
    return len(dims)


def migrate_legacy_file(input_path, output_path=None, pending_path=None,
                        decisions=None):
    """Load a legacy JSON file, migrate it, and optionally write outputs."""
    with open(input_path, "r", encoding="utf-8") as handle:
        legacy = json.load(handle)

    archive = migrate_legacy(
        legacy, decisions=decisions,
        source={"kind": "legacy-migration", "path": os.path.abspath(input_path)})

    if output_path:
        dump_archive(archive, output_path)
    if pending_path:
        os.makedirs(os.path.dirname(os.path.abspath(pending_path)) or ".",
                    exist_ok=True)
        with open(pending_path, "w", encoding="utf-8") as handle:
            json.dump(archive["pending"], handle, indent=2,
                      ensure_ascii=False)
            handle.write("\n")
    return archive


def resolve_pending(doc, pending_id, decision):
    """Promote a pending-evidence entry after evidence is supplied.

    ``decision`` is ``"complex"`` or ``"real_array"``.  The pending record's
    stored ``raw`` pair is encoded at its recorded path and the record is
    removed from ``doc["pending"]``.  Returns the mutated document.
    """
    if decision not in ("complex", "real_array"):
        raise ArchiveError("decision must be 'complex' or 'real_array'")

    records = doc.get("pending", [])
    match = next((rec for rec in records if rec.get("id") == pending_id), None)
    if match is None:
        raise KeyError("No pending evidence record {0!r}".format(pending_id))

    path = match["path"]
    raw = match["raw"]
    if decision == "complex":
        node = complex_node(raw[0], raw[1])
    else:
        node = array_node(
            [0], [2],
            [{"i": [0], "v": _scalar_node(raw[0])},
             {"i": [1], "v": _scalar_node(raw[1])}])

    if len(path) < 2 or path[0] not in doc.get("groups", {}):
        raise ArchiveError("Pending record {0} has an unsupported path".format(
            pending_id))

    target_container = doc["groups"][path[0]]["entries"]
    for segment in path[1:-1]:
        current = target_container[segment]
        if is_envelope(current, TAG_DERIVED):
            target_container = current["fields"]
        else:
            raise ArchiveError(
                "Cannot traverse pending path at segment {0!r}".format(segment))
    target_container[path[-1]] = node

    doc["pending"] = [rec for rec in records if rec.get("id") != pending_id]
    doc.setdefault("resolutions", []).append(OrderedDict([
        ("id", pending_id),
        ("path", path),
        ("decision", decision),
    ]))
    return doc


# ---------------------------------------------------------------------------
# Convenience file workflows
# ---------------------------------------------------------------------------

def pack_nml(nml_path, json_path, source_label=None):
    """Parse a namelist file and write its new-style JSON archive."""
    import f90nml
    nml = f90nml.read(nml_path)
    source = {"kind": "f90nml-file", "path": os.path.abspath(nml_path)}
    if source_label:
        source["label"] = source_label
    doc = nml_to_archive(nml, source=source)
    dump_archive(doc, json_path)
    return doc


def unpack_archive(json_path, nml_path):
    """Read an archive JSON and write native namelist text."""
    arc = ParamArchive.load(json_path)
    arc.write_nml(nml_path)
    return arc


# ---------------------------------------------------------------------------
# Command line interface
# ---------------------------------------------------------------------------

def _cmd_pack(args):
    pack_nml(args.input, args.output, source_label=args.label)
    print("Packed {0} -> {1}".format(args.input, args.output))
    return 0


def _cmd_unpack(args):
    arc = unpack_archive(args.input, args.output)
    print("Unpacked {0} -> {1} ({2} group(s), {3} pending)"
          .format(args.input, args.output, len(arc.groups), len(arc.pending)))
    return 0


def _cmd_migrate(args):
    decisions = {}
    for item in args.decision or []:
        if "=" not in item:
            raise ArchiveError("--decision must be PATH=complex|real_array")
        key, value = item.split("=", 1)
        decisions[key] = value
    archive = migrate_legacy_file(
        args.input, args.output, args.pending, decisions=decisions)
    print("Migrated {0} -> {1}: dialect={2}, pending={3}"
          .format(args.input, args.output,
                  archive.get("migration", {}).get("legacy_dialect", "?"),
                  len(archive["pending"])))
    for record in archive["pending"]:
        print("  PENDING {0}: {1} = {2!r} ({3})".format(
            record["id"], record["dotted_path"], record["raw"],
            record["reason"].split(";")[0]))
    return 0


def _cmd_info(args):
    arc = ParamArchive.load(args.archive)
    if not args.group:
        print(json.dumps(arc.summary(), indent=2, ensure_ascii=False))
        for record in arc.pending:
            print("PENDING {0}: {1} = {2!r}".format(
                record["id"], record["dotted_path"], record["raw"]),
                file=sys.stderr)
        return 0

    if args.var:
        node = arc.entry_node(args.group, args.var)
        if args.index is not None:
            index = tuple(int(part) for part in args.index.split(","))
            array_node_doc = node
            if not is_envelope(array_node_doc, TAG_ARRAY):
                raise ArchiveError(
                    "{0}.{1} is not an array node".format(args.group, args.var))
            match = next((cell for cell in array_node_doc.get("cells", [])
                          if tuple(cell["i"]) == index), None)
            if match is None:
                raise KeyError(
                    "Unassigned physical cell {0}.{1}{2}".format(
                        args.group, args.var, index))
            print(json.dumps(match["v"], indent=2, ensure_ascii=False))
        else:
            print(json.dumps(node, indent=2, ensure_ascii=False))
        return 0

    print(json.dumps(arc.group_doc(args.group), indent=2,
                     ensure_ascii=False))
    return 0


def _cmd_pending(args):
    arc = ParamArchive.load(args.archive)
    print(json.dumps(arc.pending, indent=2, ensure_ascii=False))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m f90nml.jsonarchive",
        description="JSON parameter archive tools for f90nml calibration data")
    sub = parser.add_subparsers(dest="command")

    p_pack = sub.add_parser("pack", help="Pack a namelist file into a JSON archive")
    p_pack.add_argument("input", help="Input .nml file")
    p_pack.add_argument("output", help="Output archive .json file")
    p_pack.add_argument("--label", help="Optional source label")
    p_pack.set_defaults(func=_cmd_pack)

    p_unpack = sub.add_parser("unpack", help="Export an archive to namelist text")
    p_unpack.add_argument("input", help="Input archive .json file")
    p_unpack.add_argument("output", help="Output .nml file")
    p_unpack.set_defaults(func=_cmd_unpack)

    p_migrate = sub.add_parser("migrate",
                               help="Migrate a legacy plain/marked JSON archive")
    p_migrate.add_argument("input", help="Legacy .json file")
    p_migrate.add_argument("output", help="Output new-style archive .json")
    p_migrate.add_argument("--pending", help="Write pending-evidence report JSON")
    p_migrate.add_argument("--decision", action="append",
                           help="Resolve an ambiguous pair as PATH=complex|"
                                "real_array (repeatable)")
    p_migrate.set_defaults(func=_cmd_migrate)

    p_info = sub.add_parser("info", help="Query an archive (summary by default)")
    p_info.add_argument("archive", help="Archive .json file")
    p_info.add_argument("--group", "-g", help="Group name")
    p_info.add_argument("--var", "-v", help="Variable name")
    p_info.add_argument("--index", "-i",
                         help="Physical index tuple, e.g. '-1,0'")
    p_info.set_defaults(func=_cmd_info)

    p_pending = sub.add_parser("pending", help="List pending-evidence records")
    p_pending.add_argument("archive", help="Archive .json file")
    p_pending.set_defaults(func=_cmd_pending)

    return parser


def _looks_like_index_tuple(value):
    """True for physical index tuples such as ``-1`` or ``-1,0``."""
    if not isinstance(value, str):
        return False
    parts = value.split(",")
    try:
        for part in parts:
            int(part)
    except ValueError:
        return False
    return bool(parts)


def _normalize_argv(argv):
    """Rewrite ``--index -1,0`` into ``--index=-1,0``.

    Argparse treats a following token beginning with ``-`` as an option unless
    it matches its narrow negative-number pattern, so a multi-axis index like
    ``-1,0`` needs the equals form (or this normalization).
    """
    normalized = []
    index_options = ("--index", "-i")
    i = 0
    while i < len(argv):
        token = argv[i]
        if (token in index_options and i + 1 < len(argv)
                and argv[i + 1].startswith("-")
                and _looks_like_index_tuple(argv[i + 1])):
            normalized.append("{0}={1}".format(token, argv[i + 1]))
            i += 2
            continue
        normalized.append(token)
        i += 1
    return normalized


def main(argv=None):
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    args = parser.parse_args(_normalize_argv(argv))
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
