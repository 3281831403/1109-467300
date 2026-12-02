#
# Copyright 2017-2021 European Centre for Medium-Range Weather Forecasts (ECMWF).
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Provenance-aware GRIB parameter definitions.

The receiving side of an operational feed may only merge fields that the approved
parameter definition table declares to be the same observation.  The table is keyed
by the complete GRIB provenance tuple ``(centre, subCentre, tablesVersion,
localTablesVersion, paramId)``.  Looking a field up by ``paramId`` or ``shortName``
alone is deliberately not supported: local tables reuse both.
"""

import json
import os
import typing as T
from collections.abc import Mapping, Sequence

import attr
import eccodes  # type: ignore

STATUS_CANONICAL = "canonical"
STATUS_LEGACY = "legacy"
STATUS_PENDING_REVIEW = "pending_review"
STATUS_PROBLEM = "problem"

_MISSING = object()
_MISSING_VALUES = ("", "undef", "unknown", "none", "null")
_SIMPLE_CONVERSIONS = {
    "percent_to_ratio": 0.01,
    "ratio_to_percent": 100.0,
}


def _clean(value: T.Any) -> T.Any:
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in _MISSING_VALUES:
        return None
    return value


def _to_int(value: T.Any) -> T.Optional[int]:
    value = _clean(value)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _get_field(field: T.Mapping[str, T.Any], *keys: str) -> T.Any:
    for key in keys:
        try:
            value = field[key]
        except (KeyError, ValueError, eccodes.KeyValueNotFoundError):
            continue
        value = _clean(value)
        if value is not None:
            return value
    return None


def _first(mapping: T.Mapping[str, T.Any], *names: str, default: T.Any = _MISSING) -> T.Any:
    for name in names:
        if name in mapping:
            return mapping[name]
    return default


_CENTRE_NAMES = {
    98: "ecmf",
    74: "egrr",
    7: "kwbc",
    84: "mf",
    78: "dwd",
    54: "cwao",
}


def _centre_aliases(value: T.Any) -> T.Set[str]:
    value = _clean(value)
    if value is None:
        return set()
    text = str(value).strip().lower()
    try:
        code = int(value)
    except (TypeError, ValueError):
        code = None
    names = {name for code, name in _CENTRE_NAMES.items() if str(code) == text or name == text}
    aliases = {text}
    if code is not None:
        aliases.add(str(code))
        if code in _CENTRE_NAMES:
            names.add(_CENTRE_NAMES[code])
    aliases |= names
    for name in names:
        for known_code, known_name in _CENTRE_NAMES.items():
            if known_name == name:
                aliases.add(str(known_code))
    return aliases


def _centre_equal(left: T.Any, right: T.Any) -> bool:
    left_aliases = _centre_aliases(left)
    right_aliases = _centre_aliases(right)
    return bool(left_aliases & right_aliases)


def _parse_bool(value: T.Any, default: T.Optional[bool] = None) -> T.Optional[bool]:
    value = _clean(value)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "no", "0", "off", "disabled")
    return bool(value)


@attr.attrs(auto_attribs=True)
class ParameterDefinition:
    """One approved row of the parameter definition table."""

    centre: T.Any
    subCentre: T.Any
    tablesVersion: T.Any
    localTablesVersion: T.Any
    paramId: T.Any
    units: str
    quantity: T.Optional[str] = None
    name: T.Optional[str] = None
    canonical_units: T.Optional[str] = None
    description: T.Optional[str] = None
    cf_name: T.Optional[str] = None
    cf_var_name: T.Optional[str] = None
    conversion_factor: T.Optional[float] = None
    conversion_from: T.Optional[str] = None
    conversion_to: T.Optional[str] = None
    verified_conversions: T.Dict[str, T.Tuple[str, float]] = attr.attrib(factory=dict)
    merge_with: T.Optional[T.Tuple[str, ...]] = None
    allow_merge: T.Optional[bool] = None
    legacy: bool = False

    def __attrs_post_init__(self):
        if self.quantity is None:
            self.quantity = self.name
        if self.name is None:
            self.name = self.quantity
        if self.canonical_units is None:
            self.canonical_units = self.units

    @property
    def key(self) -> T.Tuple[T.Any, T.Any, T.Any, T.Any, T.Any]:
        return (
            self.centre,
            _to_int(self.subCentre),
            _to_int(self.tablesVersion),
            _to_int(self.localTablesVersion),
            _to_int(self.paramId),
        )

    def matches(
        self, key: T.Tuple[T.Any, T.Any, T.Any, T.Any, T.Any], centre_int: T.Any = None
    ) -> bool:
        centre_matches = _centre_equal(self.centre, key[0])
        if not centre_matches:
            try:
                centre_matches = int(self.centre) == int(centre_int)
            except (TypeError, ValueError):
                centre_matches = False
        return (
            centre_matches
            and _to_int(self.subCentre) == key[1]
            and _to_int(self.tablesVersion) == key[2]
            and _to_int(self.localTablesVersion) == key[3]
            and _to_int(self.paramId) == key[4]
        )

    def allows_merge_with(self, other: "ParameterDefinition") -> bool:
        if self.allow_merge is False or other.allow_merge is False:
            return False
        if self.quantity is None or other.quantity is None:
            return False
        if self.quantity != other.quantity:
            return False
        if (self.canonical_units or self.units) != (other.canonical_units or other.units):
            return False
        if self.merge_with is None and other.merge_with is None:
            return self.allow_merge is True or other.allow_merge is True
        if not self.merge_with or not other.merge_with:
            return False
        if "*" in self.merge_with or "*" in other.merge_with:
            return True
        left = set(self.merge_with)
        right = set(other.merge_with)
        if left & right:
            return True
        if other.quantity in left or other.name in left or str(other.paramId) in left:
            return True
        if self.quantity in right or self.name in right or str(self.paramId) in right:
            return True
        return False

    def conversion_for(self, source_units: T.Optional[str]) -> T.Optional[T.Tuple[str, float]]:
        if source_units is None:
            return None
        target_units = self.canonical_units or self.units
        if source_units == target_units:
            return target_units, 1.0
        conversion = self.verified_conversions.get(source_units)
        if conversion is not None:
            conversion_target, factor = conversion
            if conversion_target == target_units:
                return target_units, factor
            return None
        if (
            self.conversion_factor is not None
            and source_units == (self.conversion_from or self.units)
            and target_units == (self.conversion_to or self.canonical_units)
        ):
            return target_units, self.conversion_factor
        return None


def _parse_verified_conversions(value: T.Any) -> T.Dict[str, T.Tuple[str, float]]:
    value = _clean(value)
    if not value:
        return {}
    if not isinstance(value, Mapping):
        return {}
    parsed = {}
    for source_units, conversion in value.items():
        if isinstance(conversion, Mapping):
            target_units = _first(
                conversion, "to", "target", "targetUnits", "canonicalUnits", default=_MISSING
            )
            factor = _first(
                conversion, "factor", "scale", "conversionFactor", "multiplier", default=_MISSING
            )
            if target_units is _MISSING or factor is _MISSING:
                continue
            parsed[str(source_units)] = (str(target_units), float(factor))
        elif isinstance(conversion, str) and conversion in _SIMPLE_CONVERSIONS:
            parsed[str(source_units)] = (None, _SIMPLE_CONVERSIONS[conversion])
        elif isinstance(conversion, (int, float)):
            parsed[str(source_units)] = (None, float(conversion))
    # A target of None means "the table's canonical unit".
    return parsed


def _parse_merge_with(value: T.Any) -> T.Optional[T.Tuple[str, ...]]:
    if value is _MISSING:
        return None
    value = _clean(value)
    if value is None:
        return ()
    if isinstance(value, bool):
        return ("*",) if value else ()
    if isinstance(value, str):
        return tuple(part for part in (p.strip() for p in value.split(",")) if part)
    if isinstance(value, Sequence):
        return tuple(str(item) for item in value if _clean(item) is not None)
    return None


def _parse_definition(mapping: T.Mapping[str, T.Any]) -> ParameterDefinition:
    centre = _first(mapping, "centre", "centreId", "originatingCentre", "originating_centre")
    sub_centre = _first(mapping, "subCentre", "subcentre", "sub_centre", default=0)
    tables_version = _first(mapping, "tablesVersion", "tableVersion", "table2Version")
    local_tables_version = _first(
        mapping, "localTablesVersion", "localTableVersion", "local_tables_version", default=0
    )
    param_id = _first(mapping, "paramId", "paramID", "parameterId", "parameter_id")
    units = _first(mapping, "units", "unit", default="unknown")
    quantity = _first(
        mapping,
        "physicalQuantity",
        "physical_quantity",
        "quantity",
        "quantityName",
        "physical",
        "parameter",
        default=None,
    )
    name = _first(
        mapping, "variableName", "variable_name", "canonicalName", "canonical_name", "name",
        default=None,
    )
    canonical_units = _first(
        mapping, "canonicalUnits", "canonical_units", "targetUnits", "target_units", default=None
    )
    description = _first(mapping, "description", "longName", "long_name", default=None)
    cf_name = _first(mapping, "cfName", "cf_name", "standardName", "standard_name", default=None)
    cf_var_name = _first(mapping, "cfVarName", "cf_var_name", "cfVariableName", default=None)
    legacy = _parse_bool(
        _first(mapping, "legacy", "standard", "useLegacy", "use_legacy", default=False),
        default=False,
    )
    allow_merge = _parse_bool(
        _first(mapping, "merge", "mergeable", "allowMerge", "allow_merge", default=None)
    )

    conversion = _first(
        mapping,
        "conversion",
        "conversionFactor",
        "conversion_factor",
        "factor",
        "scale",
        default=_MISSING,
    )
    conversion_from = _first(mapping, "conversionFrom", "fromUnits", "sourceUnits", default=None)
    conversion_to = _first(mapping, "conversionTo", "toUnits", default=None)
    conversion_factor = None
    if isinstance(conversion, (int, float)):
        conversion_factor = float(conversion)
    elif isinstance(conversion, str):
        conversion_factor = _SIMPLE_CONVERSIONS.get(conversion)
    elif isinstance(conversion, Mapping):
        conversion_from = _first(
            conversion, "from", "source", "sourceUnits", default=conversion_from
        )
        conversion_to = _first(conversion, "to", "target", "targetUnits", default=conversion_to)
        factor = _first(conversion, "factor", "scale", "multiplier", default=_MISSING)
        if factor is not _MISSING:
            conversion_factor = float(factor)

    verified = _parse_verified_conversions(
        _first(
            mapping,
            "verifiedConversions",
            "verified_conversions",
            "verifiedUnitConversions",
            "unitConversions",
            "conversions",
            default=None,
        )
    )
    # Normalise unspecified conversion targets to the definition's canonical unit.
    canonical_units_text = str(canonical_units) if canonical_units is not None else None
    normalised_verified = {}
    for source, (target, factor) in verified.items():
        normalised_verified[source] = (
            target if target is not None else canonical_units_text,
            factor,
        )
    definition = ParameterDefinition(
        centre=centre,
        subCentre=sub_centre,
        tablesVersion=tables_version,
        localTablesVersion=local_tables_version,
        paramId=param_id,
        units=str(units),
        quantity=quantity,
        name=name,
        canonical_units=canonical_units_text,
        description=description,
        cf_name=cf_name,
        cf_var_name=cf_var_name,
        conversion_factor=conversion_factor,
        conversion_from=conversion_from,
        conversion_to=conversion_to,
        verified_conversions=normalised_verified,
        merge_with=_parse_merge_with(
            _first(
                mapping,
                "mergeWith",
                "merge_with",
                "mergeableWith",
                "canMergeWith",
                "can_merge_with",
                "allowedMergeWith",
                "formalFields",
                default=_MISSING,
            )
        ),
        allow_merge=allow_merge,
        legacy=legacy,
    )
    return definition


@attr.attrs(auto_attribs=True)
class ParameterResolution:
    """The decision the table makes for one actual GRIB message."""

    status: str
    original: T.Dict[str, T.Any] = attr.attrib(factory=dict)
    definition: T.Optional[ParameterDefinition] = None
    quantity: T.Optional[str] = None
    name: T.Optional[str] = None
    source_units: T.Optional[str] = None
    canonical_units: T.Optional[str] = None
    scale_factor: T.Optional[float] = None
    reason: T.Optional[str] = None

    @property
    def is_canonical(self) -> bool:
        return self.status == STATUS_CANONICAL

    @property
    def is_legacy(self) -> bool:
        return self.status == STATUS_LEGACY

    @property
    def is_pending(self) -> bool:
        return self.status == STATUS_PENDING_REVIEW

    @property
    def is_problem(self) -> bool:
        return self.status == STATUS_PROBLEM

    @property
    def source_signature(self) -> T.Tuple[T.Any, ...]:
        return (
            self.original.get("centre"),
            self.original.get("subCentre"),
            self.original.get("tablesVersion"),
            self.original.get("localTablesVersion"),
            self.original.get("paramId"),
            self.original.get("shortName"),
            self.original.get("name"),
            self.original.get("units"),
        )


def _read_original(field: T.Mapping[str, T.Any]) -> T.Dict[str, T.Any]:
    edition = _to_int(_get_field(field, "edition"))
    centre = _get_field(field, "centre")
    centre_int = None
    try:
        centre_int = field["centre:int"]
    except (KeyError, ValueError, eccodes.KeyValueNotFoundError):
        pass
    sub_centre = _to_int(_get_field(field, "subCentre"))
    tables_version = _to_int(_get_field(field, "tablesVersion", "table2Version"))
    local_tables_version = _to_int(_get_field(field, "localTablesVersion"))
    if edition == 1 and local_tables_version is None:
        local_tables_version = 0
    return {
        "edition": edition,
        "centre": centre,
        "centre_int": centre_int,
        "subCentre": sub_centre,
        "tablesVersion": tables_version,
        "localTablesVersion": local_tables_version,
        "paramId": _to_int(_get_field(field, "paramId")),
        "shortName": _clean(_get_field(field, "shortName")),
        "name": _clean(_get_field(field, "name")),
        "units": _clean(_get_field(field, "units")),
        "cfName": _clean(_get_field(field, "cfName")),
        "cfVarName": _clean(_get_field(field, "cfVarName")),
    }


def _complete_key(original: T.Mapping[str, T.Any]) -> bool:
    return all(
        original.get(key) is not None
        for key in ("centre", "subCentre", "tablesVersion", "localTablesVersion", "paramId")
    )


def _is_standard_known(original: T.Mapping[str, T.Any]) -> bool:
    short_name = original.get("shortName")
    name = original.get("name")
    units = original.get("units")
    if short_name is None or units is None:
        return False
    if name is not None and str(name).lower() not in _MISSING_VALUES:
        return True
    return str(short_name).lower() not in _MISSING_VALUES


@attr.attrs(auto_attribs=True)
class ParameterTable:
    """An approved, immutable parameter definition table."""

    definitions: T.Tuple[ParameterDefinition, ...] = ()

    @classmethod
    def from_mapping(cls, mapping: T.Any) -> "ParameterTable":
        if isinstance(mapping, Mapping):
            if "definitions" in mapping:
                rows = mapping["definitions"]
            elif "parameters" in mapping:
                rows = mapping["parameters"]
            elif "centre" in mapping and ("paramId" in mapping or "param_id" in mapping):
                rows = [mapping]
            elif mapping and all(
                isinstance(key, (tuple, list)) and len(key) >= 5 for key in mapping
            ):
                rows = []
                for key, row in mapping.items():
                    if not isinstance(row, Mapping):
                        continue
                    enriched = dict(row)
                    names = (
                        "centre",
                        "subCentre",
                        "tablesVersion",
                        "localTablesVersion",
                        "paramId",
                    )
                    for name, value in zip(names, key):
                        enriched.setdefault(name, value)
                    rows.append(enriched)
            else:
                rows = list(mapping.values())
        else:
            rows = mapping
        if isinstance(rows, Mapping):
            rows = list(rows.values())
        if isinstance(rows, Mapping) or not isinstance(rows, Sequence):
            rows = [rows]
        definitions = tuple(_parse_definition(row) for row in rows if isinstance(row, Mapping))
        return cls(definitions=definitions)

    @classmethod
    def from_json(cls, value: T.Union[str, T.Mapping[str, T.Any]]) -> "ParameterTable":
        if isinstance(value, Mapping):
            return cls.from_mapping(value)
        try:
            with open(os.fspath(value), "r") as file:
                mapping = json.load(file)
        except (OSError, TypeError):
            mapping = json.loads(value)
        return cls.from_mapping(mapping)

    @classmethod
    def from_json_file(cls, path: T.Union[str, "os.PathLike[str]"]) -> "ParameterTable":
        with open(os.fspath(path), "r") as file:
            return cls.from_mapping(json.load(file))

    def __len__(self) -> int:
        return len(self.definitions)

    def __iter__(self) -> T.Iterator[ParameterDefinition]:
        return iter(self.definitions)

    def find(
        self, original: T.Mapping[str, T.Any], centre_int: T.Any = None
    ) -> T.Optional[ParameterDefinition]:
        key = (
            original.get("centre"),
            _to_int(original.get("subCentre")),
            _to_int(original.get("tablesVersion")),
            _to_int(original.get("localTablesVersion")),
            _to_int(original.get("paramId")),
        )
        for definition in self.definitions:
            if definition.matches(key, centre_int=centre_int):
                return definition
        return None

    def resolve(self, field: T.Mapping[str, T.Any]) -> ParameterResolution:
        original = _read_original(field)
        if not _complete_key(original):
            return ParameterResolution(
                status=STATUS_PENDING_REVIEW,
                original=original,
                reason="incomplete provenance: the full parameter table key is not declared",
            )

        local_version = original.get("localTablesVersion")
        if local_version == 0 and _is_standard_known(original):
            # Existing standard-table messages keep the historical library behaviour.
            return ParameterResolution(
                status=STATUS_LEGACY,
                original=original,
                source_units=original.get("units"),
                reason="standard parameter table field",
            )

        definition = self.find(original, centre_int=original.get("centre_int"))
        if definition is not None and definition.legacy:
            return ParameterResolution(
                status=STATUS_LEGACY,
                original=original,
                definition=definition,
                source_units=original.get("units") or definition.units,
                reason="declared as a standard-table field",
            )

        if definition is None:
            return ParameterResolution(
                status=STATUS_PENDING_REVIEW,
                original=original,
                reason="no approved definition for the declared provenance tuple",
            )

        if definition.quantity is None or definition.units is None:
            return ParameterResolution(
                status=STATUS_PENDING_REVIEW,
                original=original,
                definition=definition,
                reason="approved definition is incomplete",
            )

        source_units = original.get("units")
        conversion = definition.conversion_for(source_units)
        if conversion is None:
            return ParameterResolution(
                status=STATUS_PROBLEM,
                original=original,
                definition=definition,
                quantity=definition.quantity,
                name=definition.name,
                source_units=source_units,
                canonical_units=definition.canonical_units,
                reason=(
                    "no explicitly verified conversion from source units %r to canonical "
                    "units %r" % (source_units, definition.canonical_units)
                ),
            )
        canonical_units, factor = conversion
        return ParameterResolution(
            status=STATUS_CANONICAL,
            original=original,
            definition=definition,
            quantity=definition.quantity,
            name=definition.name,
            source_units=source_units,
            canonical_units=canonical_units,
            scale_factor=factor,
        )


def coerce_parameter_table(value: T.Any) -> T.Optional[ParameterTable]:
    """Accept a ``ParameterTable``, a table mapping, or a JSON string/path."""
    if value is None:
        return None
    if isinstance(value, ParameterTable):
        return value
    if isinstance(value, (Mapping, Sequence)) and not isinstance(value, (str, bytes)):
        return ParameterTable.from_mapping(value)
    if isinstance(value, (str, os.PathLike)):
        return ParameterTable.from_json(value)
    raise TypeError("unsupported parameter table: %r" % (value,))
