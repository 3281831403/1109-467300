"""Manifest-driven, bounded box reading for rawutil.

A manifest describes a box interval and an ordered list of cells.  Each cell
may declare a format, a verified start, an expected value, possible external
counts, or alternative routes.  Named choice groups are selected once and the
same selection is used by every cell in the group.

Only bytes inside the declared box interval are ever read.  A box that does
not fit its interval is reported as ``no-solution`` with the real boundary or
value conflicts; bytes from the next box are never borrowed.

The public entry points are :func:`read_box` and :func:`replay_box`.  They are
also re-exported by :mod:`rawutil`.
"""

import base64
import hashlib
import itertools
import json
import numbers
import os


_MISSING = object()

_FORMAT_KEYS = ("format", "fmt", "structure", "struct", "pattern", "layout", "subformat")
_START_KEYS = ("start", "offset", "begin", "position", "at", "from",
               "checked_start", "verified_start", "anchor", "cell_start")
_END_KEYS = ("end", "stop", "finish", "to", "checked_end",
             "verified_end", "cell_end")
_LENGTH_KEYS = ("length", "size", "width", "span")
_EXPECTED_KEYS = ("expected", "expect", "actual", "actual_value",
                  "expected_value", "signed_value", "result", "checked_value")
_EXPECTED_LIST_KEYS = ("values", "expected_values", "actual_values")

_REFDATA_KEYS = ("refdata", "external", "externals", "external_data",
                 "external_counts")
_CANDIDATE_KEYS = ("refdata_options", "refdata_candidates", "external_options",
                   "external_candidates", "count_options", "count_candidates",
                   "possible_counts", "possible_externals", "counts",
                   "candidates")
_REF_INDEX_KEYS = ("ref_index", "ref_indices", "external_index",
                   "external_indices", "choice_index", "choice_indices")
_GROUP_KEYS = ("choice", "group", "choice_group", "choice_name",
               "named_choice", "shared_choice", "shared_count", "ref_group",
               "count_group")
_GROUP_OPTION_KEYS = ("options", "values", "choices", "counts", "candidates",
                      "possible", "possible_counts", "choice_options",
                      "count_options")
_CELL_GROUP_OPTION_KEYS = ("group_options", "choice_options", "group_values",
                           "count_options", "shared_counts", "member_options")
_ALTERNATIVE_KEYS = ("alternatives", "branches", "variants", "routes",
                     "paths", "readings", "options", "ways")
_OPTIONAL_KEYS = ("optional", "may_be_empty", "allow_empty", "maybe_empty",
                  "empty_allowed")
_LABEL_KEYS = ("label", "id", "name", "title", "cell_id", "key")
_SEGMENT_KEYS = ("cells", "slots", "fields", "columns", "regions", "items",
                 "grid", "segments", "cell_list", "layout_cells")
_GROUPS_KEYS = ("groups", "choices", "choice_groups", "count_groups",
                "named_choices", "shared_choices", "group_options")
_BOX_KEYS = ("box", "bounds", "extent", "window", "region", "box_bounds",
             "interval")
_BOXES_KEYS = ("boxes", "manifests", "layouts", "shipments", "crates",
               "slips", "sheets")
_BOX_START_KEYS = ("box_start", "start", "begin", "left", "lower", "from",
                   "start_offset", "box_from")
_BOX_END_KEYS = ("box_end", "end", "stop", "right", "upper", "to",
                 "end_offset", "box_to")
_BOX_LENGTH_KEYS = ("box_length", "length", "size", "span")
_STATUS_OK = "ok"
_STATUS_AMBIGUOUS = "ambiguous"
_STATUS_NO_SOLUTION = "no-solution"


class BoxManifestError (ValueError):
	"""Raised when a manifest is structurally invalid."""


class BoxResult (dict):
	"""Result of :func:`read_box`.

	It is a mapping and also exposes its keys as attributes.  ``status`` is
	``"ok"``, ``"ambiguous"`` or ``"no-solution"``.
	"""

	_OWN = frozenset(("to_dict", "to_json", "replay", "cell", "as_dict", "dumps",
	                  "keys", "items", "get", "copy", "update", "setdefault",
	                  "pop", "popitem", "clear", "fromkeys", "by_label", "by_index"))

	def __getattribute__(self, name):
		# Attribute access prefers real keys so that field names such as
		# "values" or "status" work naturally.  Container methods remain
		# available under their normal names via ``_OWN``.
		if not name.startswith("_") and name not in BoxResult._OWN:
			try:
				return dict.__getitem__(self, name)
			except KeyError:
				pass
		return dict.__getattribute__(self, name)

	def values(self):
		"""Return the per-cell value lists (same as the ``values`` key)."""
		return dict.__getitem__(self, "values")

	keys = dict.keys
	items = dict.items
	get = dict.get

	def cell(self, label):
		"""Return the cell report with the given label or index."""
		by_label = dict.__getitem__(self, "by_label")
		by_index = dict.__getitem__(self, "by_index")
		if label in by_label:
			return by_label[label]
		if label in by_index:
			return by_index[label]
		raise KeyError("no cell labelled %r" % (label, ))

	def to_dict(self):
		"""Return the result as plain JSON-safe data (bytes become $bytes objects)."""
		return _freeze(dict(self))

	def to_json(self, **kwargs):
		"""Serialise the result as JSON."""
		return json.dumps(self.to_dict(), **kwargs)

	def replay(self, data=None, reading=None):
		"""Replay this result's receipt against optional replacement data."""
		return replay_box(dict.__getitem__(self, "receipt"), data=data, reading=reading)

	as_dict = to_dict
	dumps = to_json


def _as_nodes(value):
	"""Recursively give mapping nodes attribute access without losing data."""
	if isinstance(value, BoxResult):
		for key in list(value):
			value[key] = _as_nodes(value[key])
		return value
	if _is_mapping(value):
		node = BoxResult(value)
		for key in list(node):
			node[key] = _as_nodes(node[key])
		return node
	if isinstance(value, list):
		return [_as_nodes(item) for item in value]
	return value


class BoxReceipt (dict):
	"""Replayable whole-box combination receipt."""

	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError as exc:
			raise AttributeError(name) from exc

	def to_dict(self):
		return dict(self)

	def to_json(self, **kwargs):
		return json.dumps(dict(self), **kwargs)

	def replay(self, data=None, reading=None):
		return replay_box(self, data=data, reading=reading)

	def verify(self, data=None, reading=None):
		return replay_box(self, data=data, reading=reading)


def _rawutil():
	import rawutil
	return rawutil


def _is_mapping(value):
	return hasattr(value, "keys") and hasattr(value, "__getitem__")


def _pick(mapping, names, default=_MISSING):
	if not _is_mapping(mapping):
		return default
	for name in names:
		if name in mapping:
			return mapping[name]
	return default


def _has_any(mapping, names):
	return _is_mapping(mapping) and any(name in mapping for name in names)


def _as_int(value, what):
	if isinstance(value, bool):
		return int(value)
	if isinstance(value, numbers.Integral):
		return int(value)
	if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
		return int(value)
	raise BoxManifestError("%s must be an integer, got %r" % (what, value))


def _as_list(value):
	if value is _MISSING or value is None:
		return []
	if isinstance(value, (list, tuple)):
		return list(value)
	return [value]


def _freeze(value):
	"""Make a value JSON-safe, preserving bytes as base64."""
	if isinstance(value, bytes):
		return {"$bytes": base64.b64encode(value).decode("ascii")}
	if isinstance(value, bytearray):
		return {"$bytes": base64.b64encode(bytes(value)).decode("ascii")}
	if isinstance(value, memoryview):
		return {"$bytes": base64.b64encode(value.tobytes()).decode("ascii")}
	if isinstance(value, tuple):
		return [_freeze(item) for item in value]
	if isinstance(value, list):
		return [_freeze(item) for item in value]
	if _is_mapping(value):
		return {str(key): _freeze(item) for key, item in value.items()}
	if isinstance(value, float):
		if value != value:
			return {"$float": "nan"}
		if value == float("inf"):
			return {"$float": "inf"}
		if value == float("-inf"):
			return {"$float": "-inf"}
	return value


def _thaw(value):
	if _is_mapping(value):
		if len(value) == 1 and "$bytes" in value:
			return base64.b64decode(value["$bytes"].encode("ascii"))
		if len(value) == 1 and "$float" in value:
			return float(value["$float"])
		return {key: _thaw(item) for key, item in value.items()}
	if isinstance(value, list):
		return [_thaw(item) for item in value]
	return value


def _canonical(value):
	return json.dumps(_freeze(value), sort_keys=True, separators=(",", ":"),
	                  ensure_ascii=False)


def _sha256_bytes(value):
	return hashlib.sha256(bytes(value)).hexdigest()


def _sha256_text(value):
	return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _load_manifest(manifest):
	if isinstance(manifest, (str, bytes, os.PathLike)):
		if isinstance(manifest, bytes):
			text = manifest.decode("utf-8")
		else:
			text = manifest
		stripped = text.strip()
		if stripped.startswith("{") or stripped.startswith("["):
			return json.loads(stripped)
		if os.path.exists(text):
			with open(text, "r", encoding="utf-8") as handle:
				return json.load(handle)
		raise BoxManifestError("manifest is neither JSON text nor an existing file")
	if isinstance(manifest, (list, tuple)):
		return list(manifest)
	if _is_mapping(manifest):
		for wrapper in ("manifest", "specification", "spec", "box_spec",
		                "box_manifest", "input"):
			if wrapper in manifest and _is_mapping(manifest[wrapper]):
				return manifest[wrapper]
		# A top-level mapping of boxes (e.g. {"ship-1": {...}, "ship-2": {...}})
		# is accepted as long as every value is a box.
		if not _has_any(manifest, _SEGMENT_KEYS + _BOXES_KEYS + _BOX_KEYS) and \
				not _has_any(manifest, _BOX_START_KEYS) and \
				all(_is_mapping(value) and _has_any(value, _SEGMENT_KEYS) for value in manifest.values()):
			boxes = []
			for name, value in manifest.items():
				value = dict(value)
				value.setdefault("label", name)
				boxes.append(value)
			return {"boxes": boxes}
		return dict(manifest)
	raise BoxManifestError("manifest must be a mapping, JSON text or a file path")


def _select_box(manifest, box):
	manifest = _load_manifest(manifest)
	if isinstance(manifest, (list, tuple)):
		if len(manifest) == 0:
			return {"cells": []}
		first = manifest[0]
		if _is_mapping(first) and _has_any(first, _SEGMENT_KEYS):
			boxes = list(manifest)
		else:
			return {"cells": list(manifest)}
	else:
		boxes = _pick(manifest, _BOXES_KEYS)
		if boxes is _MISSING:
			return manifest
		boxes = list(boxes)

	if box is None:
		if len(boxes) == 1:
			return dict(boxes[0]) if _is_mapping(boxes[0]) else {"cells": list(boxes[0])}
		raise BoxManifestError("manifest contains several boxes; pass box=...")

	selected = None
	if isinstance(box, numbers.Integral) and not isinstance(box, bool):
		try:
			selected = boxes[int(box)]
		except (IndexError, TypeError) as exc:
			raise BoxManifestError("box index %r is out of range" % (box, )) from exc
	else:
		for candidate in boxes:
			if _is_mapping(candidate) and _pick(candidate, _LABEL_KEYS) == box:
				selected = candidate
				break
			if _is_mapping(candidate) and str(_pick(candidate, _LABEL_KEYS)) == str(box):
				selected = candidate
				break
		if selected is None:
			raise BoxManifestError("unknown box %r" % (box, ))
	if not _is_mapping(selected):
		selected = {"cells": list(selected)}
	selected = dict(selected)
	if _pick(selected, _LABEL_KEYS) is _MISSING:
		selected["label"] = box
	return selected


def _box_bounds(manifest):
	start = _pick(manifest, _BOX_START_KEYS)
	end = _pick(manifest, _BOX_END_KEYS)
	length = _pick(manifest, _BOX_LENGTH_KEYS)

	bounds = _pick(manifest, _BOX_KEYS)
	if _is_mapping(bounds):
		inside_start = _pick(bounds, _BOX_START_KEYS)
		inside_end = _pick(bounds, _BOX_END_KEYS)
		inside_length = _pick(bounds, _BOX_LENGTH_KEYS)
		inside_range = _pick(bounds, ("range", "span", "interval"))
		if inside_start is not _MISSING:
			start = inside_start
		if inside_end is not _MISSING:
			end = inside_end
		if inside_length is not _MISSING:
			length = inside_length
		if inside_range is not _MISSING:
			if not isinstance(inside_range, (list, tuple)) or len(inside_range) != 2:
				raise BoxManifestError("box range must have exactly start and end")
			start, end = inside_range
	elif isinstance(bounds, (list, tuple)) and len(bounds) == 2:
		start, end = bounds

	range_value = _pick(manifest, ("range", "span", "interval", "box_range"))
	if range_value is not _MISSING and start is _MISSING:
		if not isinstance(range_value, (list, tuple)) or len(range_value) != 2:
			raise BoxManifestError("box range must have exactly start and end")
		start, end = range_value

	if start is _MISSING:
		start = 0
	start = _as_int(start, "box start")
	if length is not _MISSING and end is _MISSING:
		end = start + _as_int(length, "box length")
	if end is _MISSING:
		end = None
	else:
		end = _as_int(end, "box end")
		if end < start:
			raise BoxManifestError("box end %d precedes box start %d" % (end, start))
	return start, end


def _cell_label(cell, index):
	label = _pick(cell, _LABEL_KEYS)
	if label is _MISSING:
		label = index
	return label


def _normalise_cell(raw, index):
	if isinstance(raw, str):
		raw = {"format": raw}
	elif isinstance(raw, bytes):
		raw = {"format": raw.decode("utf-8")}
	elif isinstance(raw, numbers.Integral) and not isinstance(raw, bool):
		raw = {"format": "%dx" % int(raw)}
	elif isinstance(raw, (list, tuple)) and len(raw) == 2 and isinstance(raw[0], str) and _is_mapping(raw[1]):
		raw = dict(raw[1])
		raw.setdefault("format", raw[0])
	elif not _is_mapping(raw):
		raise BoxManifestError("cell %d must be a mapping or format string" % index)

	cell = dict(raw)
	label = _cell_label(cell, index)
	cell["_index"] = index
	cell["_ordinal"] = index
	cell["_label"] = label
	cell["index"] = index
	cell["label"] = label

	fmt = _pick(cell, _FORMAT_KEYS)
	cell["format"] = None if fmt is _MISSING else fmt

	start = _pick(cell, _START_KEYS)
	cell["start"] = _MISSING if start is _MISSING else _as_int(start, "cell %d start" % index)

	declared_end = _pick(cell, _END_KEYS)
	declared_length = _pick(cell, _LENGTH_KEYS)
	if declared_end is not _MISSING and declared_length is not _MISSING:
		raise BoxManifestError("cell %d declares both end and length" % index)
	if declared_end is not _MISSING:
		cell["end"] = _as_int(declared_end, "cell %d end" % index)
	elif declared_length is not _MISSING:
		if start is _MISSING:
			raise BoxManifestError("cell %d has a length but no start" % index)
		cell["end"] = _as_int(start, "cell %d start" % index) + _as_int(declared_length, "cell %d length" % index)
	else:
		cell["end"] = _MISSING

	expected = _pick(cell, _EXPECTED_KEYS)
	if expected is _MISSING:
		expected = _pick(cell, _EXPECTED_LIST_KEYS)
	if expected is not _MISSING and isinstance(expected, tuple):
		expected = list(expected)
	cell["expected"] = expected

	group = _pick(cell, _GROUP_KEYS)
	if _is_mapping(group):
		options = _pick(group, _GROUP_OPTION_KEYS)
		group = _pick(group, _LABEL_KEYS)
	else:
		options = _pick(cell, _CELL_GROUP_OPTION_KEYS)
	cell["_group"] = group
	cell["_group_options"] = options

	cell["alternatives"] = _pick(cell, _ALTERNATIVE_KEYS)
	cell["optional"] = bool(_pick(cell, _OPTIONAL_KEYS, False))
	cell["refdata"] = _pick(cell, _REFDATA_KEYS)
	cell["candidates"] = _pick(cell, _CANDIDATE_KEYS)
	cell["ref_indices"] = _pick(cell, _REF_INDEX_KEYS)
	return cell


def _normalise_cells(manifest):
	raw_cells = _pick(manifest, _SEGMENT_KEYS)
	if raw_cells is _MISSING:
		if "cell" in manifest:
			raw_cells = [manifest["cell"]]
		else:
			raise BoxManifestError("manifest has no cell list")
	if _is_mapping(raw_cells):
		items = []
		for key, value in raw_cells.items():
			if _is_mapping(value):
				value = dict(value)
				if _pick(value, _LABEL_KEYS) is _MISSING:
					value["label"] = key
			items.append(value)
		raw_cells = items
	if not isinstance(raw_cells, (list, tuple)):
		raise BoxManifestError("cell list must be a sequence")
	return [_normalise_cell(raw, index) for index, raw in enumerate(raw_cells)]


def _group_option_list(value):
	if value is _MISSING:
		return None
	if isinstance(value, (list, tuple)):
		return list(value)
	if _is_mapping(value):
		# A mapping of option name -> option is a natural way to write
		# alternatives.  A single option mapping has an explicit option field.
		if _has_any(value, _GROUP_OPTION_KEYS):
			return _as_list(_pick(value, _GROUP_OPTION_KEYS))
		if "label" in value and _has_any(value, _REFDATA_KEYS + ("counts", "count")):
			return [value]
		options = []
		for name, option in value.items():
			if _is_mapping(option):
				option = dict(option)
				option.setdefault("label", name)
			elif isinstance(option, numbers.Integral) and not isinstance(option, bool):
				option = {"counts": (int(option), ), "label": name}
			else:
				option = {"counts": option, "label": name}
			options.append(option)
		return options
	return [value]


def _normalise_groups(manifest, cells):
	groups = {}

	def register(name, options, source):
		if name is _MISSING or name is None:
			return
		name = str(name)
		options = _group_option_list(options)
		if options is None:
			return
		if name in groups:
			if _canonical(groups[name]["options"]) != _canonical(options):
				raise BoxManifestError("choice group %r is declared with different options" % name)
		else:
			groups[name] = {"name": name, "options": options, "sources": [source]}

	declared = _pick(manifest, _GROUPS_KEYS)
	if declared is not _MISSING:
		if _is_mapping(declared):
			for name, options in declared.items():
				register(name, options, "manifest")
		elif isinstance(declared, (list, tuple)):
			for entry in declared:
				if not _is_mapping(entry):
					raise BoxManifestError("group declarations in a list must be mappings")
				name = _pick(entry, _LABEL_KEYS)
				options = _pick(entry, _GROUP_OPTION_KEYS)
				register(name, options, "manifest")
		else:
			raise BoxManifestError("group declarations must be a mapping or a list")

	for cell in cells:
		group = cell.get("_group")
		if group is not _MISSING and group is not None:
			register(group, cell.get("_group_options"), "cell %d" % cell["index"])
	return groups


def _cell_formats(cell):
	raw = cell.get("alternatives")
	if raw is _MISSING or raw is None:
		return [cell]
	entries = []
	if isinstance(raw, str):
		entries = [{"format": raw}]
	elif _is_mapping(raw):
		entries = [raw]
	elif isinstance(raw, (list, tuple)):
		entries = list(raw)
	else:
		raise BoxManifestError("cell %d has invalid alternatives" % cell["index"])

	branches = []
	for entry in entries:
		if entry is None:
			entry = {"format": ""}
		if isinstance(entry, str):
			branch = dict(cell)
			branch["format"] = entry
		elif isinstance(entry, bytes):
			branch = dict(cell)
			branch["format"] = entry.decode("utf-8")
		elif isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[0], str):
			branch = dict(cell)
			branch["format"] = entry[0]
			if _is_mapping(entry[1]):
				branch.update(entry[1])
		elif _is_mapping(entry):
			branch = dict(cell)
			branch.update(entry)
		else:
			raise BoxManifestError("cell %d alternative %r is invalid" % (cell["index"], entry))
		branches.append(branch)
	return branches


def _option_descriptor(option):
	"""Describe a group option as counts and/or a format."""
	if _is_mapping(option):
		counts = _pick(option, _REFDATA_KEYS + ("counts", "count", "values", "option"))
		fmt = _pick(option, _FORMAT_KEYS)
		label = _pick(option, _LABEL_KEYS, _MISSING)
		members = _pick(option, ("members", "cells", "formats", "cell_formats", "per_cell"))
		if counts is _MISSING:
			values = None
		else:
			values = tuple(counts) if isinstance(counts, (list, tuple)) else (_as_int(counts, "choice count"), )
		return {
			"counts": values,
			"format": None if fmt is _MISSING else fmt,
			"label": option if label is _MISSING else label,
			"members": None if members is _MISSING else members,
			"raw": option,
		}
	if isinstance(option, bool):
		return {"counts": (int(option), ), "format": None, "label": int(option), "members": None, "raw": option}
	if isinstance(option, numbers.Integral):
		return {"counts": (int(option), ), "format": None, "label": int(option), "members": None, "raw": option}
	if isinstance(option, str):
		if option.strip().lstrip("+-").isdigit():
			return {"counts": (int(option), ), "format": None, "label": int(option), "members": None, "raw": option}
		# A plain string in a choice list is a label, not a format.  Format
		# options must be written as mappings with an explicit "format" key.
		return {"counts": None, "format": None, "label": option, "members": None, "raw": option}
	if isinstance(option, (list, tuple)):
		if all(isinstance(item, numbers.Integral) and not isinstance(item, bool) for item in option):
			return {"counts": tuple(int(item) for item in option), "format": None, "label": list(option), "members": None, "raw": option}
		return {"counts": None, "format": None, "label": list(option), "members": None, "raw": option}
	return {"counts": None, "format": None, "label": option, "members": None, "raw": option}


def _external_indices(fmt):
	if fmt is None or fmt == "":
		return []
	rawutil = _rawutil()
	structure = rawutil.Struct(fmt)
	indices = []

	def walk(tokens):
		for token in tokens:
			if isinstance(token.count, rawutil._Reference) and token.count.type == rawutil._Reference.External:
				if token.count.value not in indices:
					indices.append(token.count.value)
			if token.content is not None:
				walk(token.content)

	walk(structure.tokens)
	return indices


def _dedup(values):
	unique = []
	for value in values:
		if value not in unique:
			unique.append(value)
	return unique


def _candidate_options(cell, branch, group_option, option_index=None):
	"""Return candidate count descriptors for a branch, or [None] for a fixed branch.

	A plain ``refdata`` value is always a fixed vector, preserving rawutil's
	existing external-reference semantics.  Only an explicit ``candidates`` /
	``refdata_options`` declaration (or a group option) introduces several
	possible counts.

	When the cell belongs to a choice group, the group assignment is
	authoritative: only counts attached to the selected option are used.
	"""
	candidates = branch.get("candidates", _MISSING)
	if candidates is _MISSING or candidates is None:
		candidates = _pick(branch, _CANDIDATE_KEYS, _MISSING)

	if group_option is not None:
		counts = group_option.get("counts")
		if counts is not None:
			fmt = branch.get("format")
			indices = _external_indices(fmt) if fmt else []
			targets = _ref_targets(branch, indices)
			if len(counts) == 1:
				return [counts[0]]
			if len(counts) == len(targets):
				return [list(counts)]
			raise BoxManifestError(
				"choice for cell %d supplies %d counts for %d external references"
				% (cell["index"], len(counts), len(targets)))
		if candidates is not _MISSING and candidates is not None and option_index is not None:
			values = _as_list(candidates)
			if option_index < len(values):
				return [values[option_index]]
			label = _option_label(group_option)
			if label is not _MISSING:
				for value in values:
					if value == label:
						return [value]
			raise BoxManifestError("cell %d has no candidate for choice %r" % (cell["index"], option_index))

	if candidates is _MISSING or candidates is None:
		return [None]
	if isinstance(candidates, (list, tuple)):
		return list(candidates)
	return [candidates]


def _ref_targets(branch, indices):
	targets = branch.get("ref_indices", _MISSING)
	if targets is _MISSING or targets is None:
		return list(indices)
	if isinstance(targets, numbers.Integral):
		return [int(targets)]
	return list(targets)


def _branch_refdata(branch, candidate, group_option):
	explicit = branch.get("refdata", _MISSING)
	if explicit is _MISSING or explicit is None:
		explicit_values = None
	elif isinstance(explicit, (list, tuple)):
		explicit_values = list(explicit)
	else:
		explicit_values = [explicit]

	fmt = branch.get("format")
	indices = _external_indices(fmt) if fmt else []
	if not indices:
		if candidate is None:
			return explicit_values or []
		if isinstance(candidate, (list, tuple)):
			return list(candidate)
		return [candidate]

	if candidate is not None:
		if isinstance(candidate, (list, tuple)):
			values = list(candidate)
		else:
			values = [candidate]
		targets = branch.get("ref_indices", _MISSING)
		if targets is _MISSING or targets is None:
			targets = indices
		elif isinstance(targets, numbers.Integral):
			targets = [int(targets)]
		else:
			targets = list(targets)
		if len(values) == 1:
			values = values * len(targets)
		if len(values) != len(targets):
			raise BoxManifestError("choice provides %d counts for %d external references" % (len(values), len(targets)))
		refdata = explicit_values or []
		while len(refdata) <= max(targets):
			refdata.append(_MISSING)
		for target, value in zip(targets, values):
			refdata[int(target)] = value
		if any(value is _MISSING for value in refdata):
			raise BoxManifestError("not all external references have a count")
		return refdata

	if explicit_values is None:
		raise BoxManifestError("cell %d has external references but no counts" % branch["_index"])
	if len(explicit_values) <= max(indices):
		raise BoxManifestError("cell %d external counts do not cover index %d" % (branch["_index"], max(indices)))
	return explicit_values


def _member_option(branch, group_name, option, option_index, group_size):
	"""Resolve a group option as a per-member branch index."""
	if option.get("members") is not None:
		members = option["members"]
		if _is_mapping(members):
			for key in (branch.get("_label"), branch.get("_index"), str(branch.get("_label")), str(branch.get("_index"))):
				if key in members:
					return members[key]
			return _MISSING
		if isinstance(members, (list, tuple)):
			index = branch.get("_index")
			if isinstance(index, numbers.Integral) and 0 <= index < len(members):
				return members[index]
		return _MISSING
	return option_index


def _trim_alternatives(branch, group_name, groups, assignment):
	"""Apply a group choice to a cell's alternatives.

	Alternatives can be tied to the group in three equivalent ways:

	- a list whose order matches the group's options (one entry per option);
	- a mapping keyed by option index or option label;
	- an option mapping whose ``members`` list/mapping gives a per-cell index
	  or per-cell value.

	Anything else leaves the alternatives untouched, so a cell can carry a
	choice merely to receive the group's external counts.
	"""
	if group_name is _MISSING or group_name is None:
		return None
	group = groups.get(str(group_name))
	if group is None:
		raise BoxManifestError("cell %d refers to unknown choice group %r" % (branch["_index"], group_name))
	option_index = assignment[str(group_name)]
	option = _option_descriptor(group["options"][option_index])

	raw = branch.get("alternatives")
	if raw is _MISSING or raw is None:
		return None

	if _is_mapping(raw):
		label = _option_label(option)
		for key in (label, option_index, str(label), str(option_index)):
			if key in raw:
				return raw[key]
		return _MISSING

	if isinstance(raw, (list, tuple)):
		member_index = _member_option(branch, group_name, option, option_index, len(group["options"]))
		if member_index is not _MISSING and isinstance(member_index, numbers.Integral):
			if 0 <= int(member_index) < len(raw):
				return raw[int(member_index)]
			raise BoxManifestError("cell %d has no alternative for choice %r" % (branch["_index"], option_index))
		if len(raw) == len(group["options"]):
			return raw[option_index]
		if len(raw) == 2 and option.get("counts") is not None:
			# Common shorthand: two routes (one value, several values) paired
			# with the two group options in declaration order.
			return raw[option_index] if option_index < len(raw) else None
	return None


def _option_label(option):
	label = option.get("label")
	if label is _MISSING or label is None:
		return _MISSING
	return label


def _expand_cell(cell, groups, assignment):
	"""Return the concrete branches of a cell under one group assignment."""
	group_name = cell.get("_group", _MISSING)
	group_option = None
	if group_name is not _MISSING and group_name is not None:
		group = groups.get(str(group_name))
		if group is None:
			raise BoxManifestError("cell %d refers to unknown choice group %r" % (cell["index"], group_name))
		group_option = _option_descriptor(group["options"][assignment[str(group_name)]])

	base = _cell_formats(cell)
	raw = cell.get("alternatives")
	trimmed = _trim_alternatives(cell, group_name, groups, assignment)

	if trimmed is _MISSING:
		branches = []
	elif trimmed is not None:
		branches = [trimmed]
	else:
		branches = base
		if group_option is not None and group_option.get("format") is not None:
			for branch in branches:
				if branch.get("format") in (None, ""):
					branch["format"] = group_option["format"]

	concrete = []
	for entry in branches:
		if entry is None:
			entry = {"format": ""}
		if isinstance(entry, str):
			branch = dict(cell)
			branch["format"] = entry
		elif isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[0], str):
			branch = dict(cell)
			branch["format"] = entry[0]
			if _is_mapping(entry[1]):
				branch.update(entry[1])
		elif _is_mapping(entry):
			branch = dict(cell)
			branch.update(entry)
		else:
			raise BoxManifestError("cell %d has invalid alternative %r" % (cell["index"], entry))

		if group_option is not None and _pick(branch, _FORMAT_KEYS) in (None, ""):
			if group_option.get("format") is not None:
				branch["format"] = group_option["format"]
		for candidate in _candidate_options(branch, branch, group_option, assignment.get(str(group_name))):
			concrete_branch = dict(branch)
			concrete_branch["_refdata"] = _branch_refdata(branch, candidate, group_option)
			concrete_branch["_candidate"] = candidate
			concrete_branch["_option_label"] = None if group_option is None else _option_label(group_option)
			concrete.append(concrete_branch)

	if cell.get("optional") and not any(branch.get("format") == "" for branch in concrete):
		empty = dict(cell)
		empty["format"] = ""
		empty["_refdata"] = []
		empty["_candidate"] = None
		empty["_option_label"] = None if group_option is None else _option_label(group_option)
		concrete.append(empty)
	return concrete


def _expected_values(branch):
	expected = branch.get("expected", _MISSING)
	if expected is _MISSING:
		expected = _pick(branch, _EXPECTED_LIST_KEYS)
	return expected


def _compare_expected(branch, values):
	expected = _expected_values(branch)
	if expected is _MISSING:
		return True, _MISSING
	if isinstance(expected, (list, tuple)):
		if len(expected) == len(values) and all(actual == wanted for actual, wanted in zip(values, expected)):
			return True, list(expected)
		return False, list(expected)
	if len(values) == 1 and values[0] == expected:
		return True, expected
	return False, expected


def _slice_box(data, start, end):
	if end is None:
		if hasattr(data, "read") and hasattr(data, "seek") and hasattr(data, "tell"):
			position = data.tell()
			data.seek(0, 2)
			end = data.tell()
			data.seek(position)
		else:
			end = len(data)
	if end < start:
		return b"", end, False
	if hasattr(data, "read") and hasattr(data, "seek") and hasattr(data, "tell"):
		position = data.tell()
		data.seek(0, 2)
		available_end = data.tell()
		data.seek(start)
		sliced = data.read(end - start)
		data.seek(position)
		if available_end < end:
			return sliced, available_end, False
		return sliced, end, True
	sliced = bytes(data[start:end])
	return sliced, min(end, len(data)), len(sliced) == end - start


def _conflict(conflicts, kind, cell, **fields):
	entry = {"type": kind}
	if cell is not None:
		entry["cell"] = cell
	entry.update(fields)
	key = _canonical(entry)
	for existing in conflicts:
		if _canonical(existing) == key:
			return
	conflicts.append(entry)


def _place_cell(cell, branch, boxdata, box_start, box_end, position, conflicts):
	"""Try one concrete branch at position. Return a placement or None."""
	fmt = branch.get("format") or ""
	wanted_start = branch.get("start", _MISSING)
	if wanted_start is not _MISSING and int(wanted_start) != position:
		_conflict(conflicts, "boundary", cell["index"], scope="cell_start",
		          expected_start=int(wanted_start), actual_start=position)
		return None

	cell_start = position
	refdata = list(branch.get("_refdata") or [])
	try:
		if fmt == "":
			values = []
			end = cell_start
		else:
			structure = _rawutil().Struct(fmt)
			local_start = cell_start - box_start
			values, local_end = structure.unpack_from(boxdata, local_start,
			                                          refdata=refdata,
			                                          getptr=True)
			end = box_start + local_end
	except Exception as exc:
		available = max(0, len(boxdata) - (cell_start - box_start))
		data_error = isinstance(exc, _rawutil().DataError)
		required = None
		if fmt:
			try:
				required = _rawutil().Struct(fmt).calcsize(refdata=refdata)
			except Exception:
				required = None
		if data_error and required is not None and required > available:
			_conflict(conflicts, "boundary", cell["index"], scope="cell_extent",
			          start=cell_start, required=required, available=available,
			          overflow=required - available, box_end=box_end,
			          format=fmt)
		else:
			_conflict(conflicts, "boundary" if data_error else "read", cell["index"],
			          scope="read", format=fmt, start=cell_start, end=None,
			          available=available, required=required, box_end=box_end,
			          error=type(exc).__name__, message=str(exc).splitlines()[0])
		return None

	if end < cell_start or end > box_end:
		_conflict(conflicts, "boundary", cell["index"], scope="cell_extent",
		          start=cell_start, actual_end=end, box_end=box_end,
		          overflow=max(0, end - box_end))
		return None

	wanted_end = branch.get("end", _MISSING)
	if wanted_end is not _MISSING and int(wanted_end) != end:
		_conflict(conflicts, "boundary", cell["index"], scope="cell_end",
		          start=cell_start, expected_end=int(wanted_end), actual_end=end)
		return None

	expected_ok, expected = _compare_expected(branch, values)
	if not expected_ok:
		_conflict(conflicts, "value", cell["index"], start=cell_start, end=end,
		          format=fmt, expected=expected, actual=values)
		return None

	return {
		"index": cell["index"],
		"ordinal": cell["_ordinal"],
		"label": cell["_label"],
		"start": cell_start,
		"end": end,
		"format": fmt,
		"refdata": refdata,
		"values": values,
		"group": None if cell.get("_group") is _MISSING else cell.get("_group"),
		"selected_option": branch.get("_option_label"),
	}


def _read_one(branches, boxdata, box_start, box_end, conflicts):
	position = box_start
	placements = []
	for cell, branch in branches:
		placement = _place_cell(cell, branch, boxdata, box_start, box_end, position, conflicts)
		if placement is None:
			return None
		placements.append(placement)
		position = placement["end"]
	if position != box_end:
		_conflict(conflicts, "boundary", None, scope="box_end",
		          expected_end=box_end, actual_end=position,
		          overrun=max(0, position - box_end),
		          remaining=max(0, box_end - position))
		return None
	return placements


def _physical_signature(reading):
	"""Signature of the actual cells read, independent of unused choices."""
	return _canonical([
		{"index": item["index"], "start": item["start"], "end": item["end"],
		 "format": item["format"], "values": item["values"]}
		for item in reading
	])


def _cell_report(cell, readings):
	placements = []
	missing = 0
	for reading in readings:
		found = None
		for placement in reading:
			if placement["index"] == cell["index"]:
				found = placement
				break
		if found is None:
			missing += 1
		else:
			placements.append(found)

	ranges = _dedup([[item["start"], item["end"]] for item in placements])
	values = _dedup([item["values"] for item in placements])
	formats = _dedup([item["format"] for item in placements])
	options = _dedup([item["selected_option"] for item in placements])

	ranges_same = len(ranges) == 1 and missing == 0
	values_same = len(values) == 1 and missing == 0

	common_values = values[0] if values_same else []
	common_prefix = []
	max_common = min((len(item) for item in values), default=0)
	for position in range(max_common):
		candidates = [item[position] for item in values]
		if all(candidate == candidates[0] for candidate in candidates):
			common_prefix.append(candidates[0])
		else:
			break

	label = cell["_label"]
	declared_start = cell.get("start", _MISSING)
	declared_end = cell.get("end", _MISSING)
	if not ranges:
		# No legal reading reached this cell.  Report its declared extent when
		# there is one, and mark it unresolved instead of inventing a range.
		fallback_start = None if declared_start is _MISSING else int(declared_start)
		fallback_end = None if declared_end is _MISSING else int(declared_end)
		report = {
			"index": cell["index"],
			"ordinal": cell["_ordinal"],
			"cell_id": label,
			"label": label,
			"start": fallback_start,
			"end": fallback_end,
			"range": [fallback_start, fallback_end] if fallback_start is not None and fallback_end is not None else None,
			"byte_range": [fallback_start, fallback_end] if fallback_start is not None and fallback_end is not None else None,
			"ranges": [],
			"candidate_ranges": [],
			"pending_range": None,
			"values": [],
			"common_values": [],
			"common_prefix": [],
			"candidate_values": [],
			"formats": _dedup([branch.get("format") for branch in _cell_formats(cell) if branch.get("format") is not None]),
			"format": None,
			"selected_options": [],
			"status": "unresolved",
			"pending": True,
		}
		expected = _expected_values(cell)
		if expected is not _MISSING:
			report["expected"] = expected
		return report

	report = {
		"index": cell["index"],
		"ordinal": cell["_ordinal"],
		"cell_id": label,
		"label": label,
		"start": ranges[0][0] if ranges_same else min(item[0] for item in ranges),
		"end": ranges[0][1] if ranges_same else max(item[1] for item in ranges),
		"range": list(ranges[0]) if ranges_same else [min(item[0] for item in ranges), max(item[1] for item in ranges)],
		"byte_range": list(ranges[0]) if ranges_same else [min(item[0] for item in ranges), max(item[1] for item in ranges)],
		"ranges": ranges,
		"candidate_ranges": [] if ranges_same else ranges,
		"pending_range": None if ranges_same else [min(item[0] for item in ranges), max(item[1] for item in ranges)],
		"values": common_values,
		"common_values": common_values,
		"common_prefix": common_prefix,
		"candidate_values": values,
		"formats": formats,
		"format": formats[0] if len(formats) == 1 else None,
		"selected_options": options,
		"status": "resolved" if ranges_same and values_same else "ambiguous",
		"pending": not (ranges_same and values_same),
	}
	expected = _expected_values(cell)
	if expected is not _MISSING:
		report["expected"] = expected
	return report


def _cells_report(cells, readings):
	reports = []
	pending = []
	values = []
	for cell in cells:
		report = _cell_report(cell, readings)
		reports.append(report)
		if report["pending"]:
			pending.append({
				"cell": report["index"],
				"label": report["label"],
				"start": report["start"],
				"end": report["end"],
				"range": report["pending_range"],
				"candidate_ranges": report["candidate_ranges"],
				"candidate_values": report["candidate_values"],
				"common_values": report["common_values"],
				"common_prefix": report["common_prefix"],
			})
		values.append(report["common_values"])
	return reports, pending, values


def _receipt(box_start, box_end, boxdata, readings, assignments, groups, status):
	readings_payload = []
	for reading, assignment in zip(readings, assignments):
		choices = {}
		for name, index in assignment.items():
			option = _option_descriptor(groups[name]["options"][index])
			label = _option_label(option)
			choices[name] = {"index": index,
			                 "label": None if label is _MISSING else label}
		cells_payload = []
		for placement in reading:
			cells_payload.append({
				"index": placement["index"],
				"ordinal": placement["ordinal"],
				"label": _freeze(placement["label"]),
				"start": placement["start"],
				"end": placement["end"],
				"format": placement["format"],
				"refdata": list(placement["refdata"]),
				"values": _freeze(placement["values"]),
				"selected_option": _freeze(placement["selected_option"]),
			})
		payload = {"choices": choices, "cells": cells_payload}
		payload["digest"] = _sha256_text(_canonical(payload))
		readings_payload.append(payload)
	receipt = {
		"version": 1,
		"kind": "rawutil.box-receipt",
		"status": status,
		"box": {"start": box_start, "end": box_end},
		"box_length": box_end - box_start,
		"box_bytes": base64.b64encode(bytes(boxdata)).decode("ascii"),
		"box_sha256": _sha256_bytes(boxdata),
		"readings": readings_payload,
	}
	receipt["digest"] = _sha256_text(_canonical(receipt))
	receipt = _as_nodes(receipt)
	return BoxReceipt(receipt)


def _result(box_start, box_end, status, cells, values, conflicts,
            readings=None, assignments=None, groups=None, receipt=None,
            pending=None, rejected=None):
	result = _as_nodes({
		"ok": status == _STATUS_OK,
		"status": status,
		"box": {"start": box_start, "end": box_end},
		"bounds": [box_start, box_end],
		"cells": cells,
		"values": values,
		"conflicts": conflicts,
		"rejected": rejected or [],
		"ambiguous": status == _STATUS_AMBIGUOUS,
		"unsolved": status == _STATUS_NO_SOLUTION,
		"pending": pending or [],
		"readings": readings or [],
		"receipt": receipt,
	})
	result["by_label"] = BoxResult({})
	for cell in result.get("cells") or []:
		result["by_label"][cell["label"]] = cell
		result["by_label"][cell["index"]] = cell
	result["by_index"] = BoxResult({cell["index"]: cell for cell in result.get("cells") or []})
	return result


def _enumerate_assignments(groups):
	if not groups:
		return [{}]
	names = list(groups.keys())
	return [dict(zip(names, values)) for values in
	        itertools.product(*[range(len(groups[name]["options"])) for name in names])]


def _enumerate_reading_candidates(cells, groups, assignment):
	"""Yield one branch per cell."""
	expanded = []
	for cell in cells:
		branches = _expand_cell(cell, groups, assignment)
		if not branches:
			return
		expanded.append(branches)
	for combination in itertools.product(*expanded):
		yield list(zip(cells, combination))


def read_box(manifest, data, box=None, *, include_receipt=True):
	"""Read one box from ``data`` according to ``manifest``.

	- ``manifest`` is a mapping, JSON text, or path to a JSON manifest.
	- ``data`` is bytes-like or a binary file-like object.
	- ``box`` selects a box by label or index when the manifest holds several.
	- ``include_receipt`` controls whether the replayable receipt is built.

	The whole box is read strictly inside ``manifest``'s box interval.  Every
	cell must fit its verified start/end when declared and match its expected
	value when declared.  Named choice groups are chosen once and applied to
	every member cell.

	Returns a :class:`BoxResult`.  When several legal readings remain, its
	status is ``"ambiguous"``; each cell then exposes its common result and
	the range/candidates still pending.  When nothing fits, status is
	``"no-solution"`` and ``conflicts`` lists the real boundary/value clashes.
	"""
	selected = _select_box(manifest, box)
	box_start, box_end = _box_bounds(selected)
	if box_end is None:
		boxdata, _, complete = _slice_box(data, box_start, None)
		box_end = box_start + len(boxdata)
		if not complete:
			box_end = box_start + len(boxdata)
	cells = _normalise_cells(selected)
	groups = _normalise_groups(selected, cells)

	boxdata, data_end, complete = _slice_box(data, box_start, box_end)
	conflicts = []
	if not complete:
		_conflict(conflicts, "boundary", None, scope="box_bounds",
		          box_start=box_start, box_end=box_end,
		          actual_end=data_end, missing=box_end - data_end)
		return _result(box_start, box_end, _STATUS_NO_SOLUTION, [], [], conflicts)

	readings = []
	assignments = []
	physical = {}
	attempted = 0
	for assignment in _enumerate_assignments(groups):
		for branches in _enumerate_reading_candidates(cells, groups, assignment):
			attempted += 1
			if attempted > 100000:
				raise BoxManifestError("too many legal reading combinations to enumerate")
			try:
				reading = _read_one(branches, boxdata, box_start, box_end, conflicts)
			except BoxManifestError as exc:
				_conflict(conflicts, "manifest", branches[0][0]["index"] if branches else None,
				          scope="expansion", message=str(exc))
				continue
			if reading is None:
				continue
			physical_key = _physical_signature(reading)
			if physical_key in physical:
				# The same bytes admit another named choice.  Keep both
				# assignments as legal possibilities in the receipt, but the
				# physical reading is one candidate.
				physical[physical_key]["assignments"].append(dict(assignment))
				continue
			physical[physical_key] = {
				"reading": reading,
				"assignments": [dict(assignment)],
			}
			readings.append(reading)
			assignments.append(dict(assignment))

	if not readings:
		cells_report, pending, values = _cells_report(cells, [])
		receipt = None
		return _result(box_start, box_end, _STATUS_NO_SOLUTION, cells_report,
		               values, conflicts, readings=[], assignments=[],
		               groups=groups, receipt=receipt, pending=pending)

	status = _STATUS_OK if len(readings) == 1 else _STATUS_AMBIGUOUS
	cells_report, pending, values = _cells_report(cells, readings)
	receipt = _receipt(box_start, box_end, boxdata, readings, assignments,
	                   groups, status) if include_receipt else None
	return _result(box_start, box_end, status, cells_report, values, [],
	               readings=readings, assignments=assignments, groups=groups,
	               receipt=receipt, pending=pending, rejected=conflicts)


def read_boxes(manifest, data, **kwargs):
	"""Read every box in a multi-box manifest."""
	loaded = _load_manifest(manifest)
	boxes = _pick(loaded, _BOXES_KEYS) if _is_mapping(loaded) else loaded
	if boxes is _MISSING or not isinstance(boxes, (list, tuple)):
		return [read_box(loaded, data, **kwargs)]
	return [read_box(loaded, data, box=index, **kwargs) for index in range(len(boxes))]


def _receipt_value(receipt_or_result):
	if isinstance(receipt_or_result, (BoxResult, BoxReceipt)) or _is_mapping(receipt_or_result):
		if "receipt" in receipt_or_result:
			return receipt_or_result["receipt"]
	return receipt_or_result


def replay_box(receipt, data=None, reading=None):
	"""Replay and verify a receipt produced by :func:`read_box`.

	If ``data`` is given, the box's declared interval is sliced from it and
	both the interval and its digest are checked.  Otherwise the receipt's
	embedded box bytes are re-read.  ``reading`` selects one reading of an
	ambiguous receipt; by default all recorded readings are verified.

	Returns a :class:`BoxResult`.  It is ``"ok"`` when the selected reading
	reproduces, ``"ambiguous"`` when several readings reproduce, and
	``"no-solution"`` when the box bytes or any cell disagrees.
	"""
	receipt = _receipt_value(receipt)
	if not _is_mapping(receipt) or "box" not in receipt or "readings" not in receipt:
		return BoxResult({"ok": False, "status": _STATUS_NO_SOLUTION,
		                  "cells": [], "values": [],
		                  "conflicts": [{"type": "receipt", "scope": "structure"}],
		                  "receipt": receipt})

	box_start = _as_int(receipt["box"]["start"], "receipt box start")
	box_end = _as_int(receipt["box"]["end"], "receipt box end")
	embedded = base64.b64decode(receipt.get("box_bytes", "").encode("ascii"))
	conflicts = []

	if data is None:
		boxdata = embedded
	else:
		boxdata, data_end, complete = _slice_box(data, box_start, box_end)
		if not complete:
			_conflict(conflicts, "boundary", None, scope="box_bounds",
			          box_start=box_start, box_end=box_end,
			          actual_end=data_end, missing=box_end - data_end)

	if not conflicts and _sha256_bytes(boxdata) != receipt.get("box_sha256"):
		_conflict(conflicts, "boundary", None, scope="box_digest",
		          expected=receipt.get("box_sha256"),
		          actual=_sha256_bytes(boxdata))
	if conflicts:
		return BoxResult({"ok": False, "status": _STATUS_NO_SOLUTION,
		                  "cells": [], "values": [], "conflicts": conflicts,
		                  "receipt": receipt})

	recorded = list(receipt.get("readings") or [])
	if reading is not None:
		try:
			recorded = [recorded[int(reading)]]
		except (IndexError, TypeError, ValueError):
			return BoxResult({"ok": False, "status": _STATUS_NO_SOLUTION,
			                  "cells": [], "values": [],
			                  "conflicts": [{"type": "receipt", "scope": "reading_index",
			                                 "reading": reading}],
			                  "receipt": receipt})

	verified = []
	for reading_spec in recorded:
		placements = []
		for cell_spec in reading_spec.get("cells", []):
			start = _as_int(cell_spec["start"], "receipt cell start")
			end_wanted = _as_int(cell_spec["end"], "receipt cell end")
			fmt = cell_spec.get("format") or ""
			refdata = list(cell_spec.get("refdata") or [])
			try:
				if fmt == "":
					values, actual_end = [], start
				else:
					structure = _rawutil().Struct(fmt)
					values, local_end = structure.unpack_from(boxdata,
					                                          start - box_start,
					                                          refdata=refdata,
					                                          getptr=True)
					actual_end = box_start + local_end
			except Exception as exc:
				_conflict(conflicts, "boundary", cell_spec.get("index"),
				          scope="replay_read", start=start,
				          error=type(exc).__name__,
				          message=str(exc).splitlines()[0])
				continue
			if actual_end != end_wanted:
				_conflict(conflicts, "boundary", cell_spec.get("index"),
				          scope="replay_end", start=start,
				          expected_end=end_wanted, actual_end=actual_end)
			expected_values = _thaw(cell_spec.get("values", []))
			if values != expected_values:
				_conflict(conflicts, "value", cell_spec.get("index"),
				          start=start, end=actual_end,
				          expected=expected_values, actual=values)
			placements.append({
				"index": cell_spec.get("index"),
				"ordinal": cell_spec.get("ordinal"),
				"label": _thaw(cell_spec.get("label")),
				"start": start,
				"end": actual_end,
				"format": fmt,
				"refdata": refdata,
				"values": values,
				"selected_option": _thaw(cell_spec.get("selected_option")),
			})
		if not conflicts:
			verified.append({"choices": reading_spec.get("choices", {}),
			                 "cells": placements})

	if conflicts:
		return BoxResult({"ok": False, "status": _STATUS_NO_SOLUTION,
		                  "cells": [], "values": [], "conflicts": conflicts,
		                  "receipt": receipt})

	status = _STATUS_OK if len(verified) == 1 else _STATUS_AMBIGUOUS
	cells = []
	if len(verified) == 1:
		for placement in verified[0]["cells"]:
			cells.append(dict(placement, range=[placement["start"], placement["end"]],
			                  byte_range=[placement["start"], placement["end"]],
			                  status="resolved", pending=False,
			                  values=placement["values"], common_values=placement["values"]))
	return BoxResult({"ok": status == _STATUS_OK, "status": status,
	                  "box": {"start": box_start, "end": box_end},
	                  "bounds": [box_start, box_end],
	                  "cells": cells, "values": [cell.get("values", []) for cell in cells],
	                  "conflicts": [], "ambiguous": status == _STATUS_AMBIGUOUS,
	                  "unsolved": False, "pending": [], "readings": verified,
	                  "receipt": receipt})


# Conventional spellings, so the manifest entry point is easy to discover.
unpack_box = read_box
read_layout = read_box
unpack_layout = read_box
decode_box = read_box
read_manifest = read_box
unpack_manifest = read_box
read_box_manifest = read_box
replay_receipt = replay_box
verify_receipt = replay_box
