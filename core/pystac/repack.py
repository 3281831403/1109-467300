"""Manifest-driven repacking of band assets and Render cards.

A supplier manifest describes Items whose original band assets are replaced by
composite-band assets.  Every delivered band is an affine combination of the
bands that exist *before* the repack, plus a constant.  Bands are identified by
asset key and a one-based band number.

Render extension cards are rewritten so that the page still uses the same card
name, title, and display settings, but references the newly delivered bands.
Cards are selected exactly as the page selects them: an Item card of a given
name wins; otherwise the Item's Collection card of that name is used.

The rewrite is exact.  Coefficients are :class:`fractions.Fraction` values and
each old affine expression is solved against the new bands using rational
Gaussian elimination.  A card is accepted only when its numerator and
denominator can both be expressed exactly in the new bands, which preserves
rendered values and the set of pixels whose denominator is zero.

If any affected card cannot be preserved, :class:`~pystac.errors.RepackError`
is raised with the failing ``(item_id, render_name)`` pairs and the source
catalog is left untouched, so the same input catalog can be retried directly.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from pystac.errors import RepackError

__all__ = [
    "Affine",
    "BandRef",
    "RenderExpr",
    "RepackError",
    "parse_expression",
    "repack_assets",
    "repack_catalog",
]

#: ``(asset key, one-based band index)``
BandRef = tuple[str, int]


# ---------------------------------------------------------------------------
# Symbolic expressions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Affine:
    """``sum(coeff * band) + const`` over exact rationals."""

    terms: tuple[tuple[BandRef, Fraction], ...]
    const: Fraction = Fraction(0)

    def __post_init__(self) -> None:
        merged: dict[BandRef, Fraction] = {}
        for ref, coeff in self.terms:
            if coeff:
                merged[ref] = merged.get(ref, Fraction(0)) + coeff
        object.__setattr__(
            self,
            "terms",
            tuple(sorted((ref, coeff) for ref, coeff in merged.items() if coeff)),
        )

    @classmethod
    def constant(cls, value: Fraction | int | float | str) -> Affine:
        return cls((), _fraction(value))

    @classmethod
    def band(cls, ref: BandRef, coeff: Fraction | int | str = 1) -> Affine:
        return cls(((ref, _fraction(coeff)),))

    def is_constant(self) -> bool:
        return not self.terms

    def refs(self) -> set[BandRef]:
        return {ref for ref, _ in self.terms}

    def substitute(self, mapping: Mapping[BandRef, Affine]) -> Affine:
        result = Affine.constant(self.const)
        for ref, coeff in self.terms:
            replacement = mapping.get(ref)
            result += (
                Affine.band(ref) * coeff if replacement is None else replacement * coeff
            )
        return result

    def __add__(self, other: Affine) -> Affine:
        return Affine(self.terms + other.terms, self.const + other.const)

    def __sub__(self, other: Affine) -> Affine:
        return Affine(
            self.terms + tuple((ref, -coeff) for ref, coeff in other.terms),
            self.const - other.const,
        )

    def __neg__(self) -> Affine:
        return Affine(tuple((ref, -coeff) for ref, coeff in self.terms), -self.const)

    def __mul__(self, scalar: Fraction | int | str) -> Affine:
        scalar = _fraction(scalar)
        return Affine(
            tuple((ref, coeff * scalar) for ref, coeff in self.terms),
            self.const * scalar,
        )

    __rmul__ = __mul__


@dataclass(frozen=True)
class RenderExpr:
    """Either an affine expression or a ratio of two affine expressions."""

    numerator: Affine
    denominator: Affine | None = None

    def refs(self) -> set[BandRef]:
        result = self.numerator.refs()
        if self.denominator is not None:
            result |= self.denominator.refs()
        return result


def _fraction(value: Fraction | int | float | str) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(str(value))
    text = str(value).strip()
    if text.startswith("+"):
        text = text[1:]
    return Fraction(text)


def _scale(value: Affine, factor: Affine) -> Affine:
    """Multiply ``value`` by a constant ``factor``."""
    if value.is_constant():
        return factor * value.const
    if factor.is_constant():
        return value * factor.const
    raise ValueError("products of band-dependent expressions are not supported")


def _combine(left: RenderExpr, right: RenderExpr, op: str) -> RenderExpr:
    if op == "/":
        if right.denominator is None and right.numerator.is_constant():
            if right.numerator.const == 0:
                raise ZeroDivisionError("division by zero in expression")
            return RenderExpr(
                left.numerator * (Fraction(1) / right.numerator.const),
                left.denominator,
            )
        numerator = _scale(
            left.numerator,
            Affine.constant(1) if right.denominator is None else right.denominator,
        )
        denominator = _scale(
            Affine.constant(1) if left.denominator is None else left.denominator,
            right.numerator,
        )
        return RenderExpr(numerator, denominator)

    if op == "*":
        if left.denominator is None and right.denominator is None:
            if left.numerator.is_constant():
                return RenderExpr(right.numerator * left.numerator.const)
            if right.numerator.is_constant():
                return RenderExpr(left.numerator * right.numerator.const)
            raise ValueError(
                "only linear combinations are supported, not products of bands"
            )
        if left.denominator is None:
            return RenderExpr(
                _scale(right.numerator, left.numerator), right.denominator
            )
        if right.denominator is None:
            return RenderExpr(_scale(left.numerator, right.numerator), left.denominator)
        raise ValueError("products of two ratios are not supported")

    if left.denominator is None and right.denominator is None:
        return RenderExpr(
            left.numerator + right.numerator
            if op == "+"
            else left.numerator - right.numerator
        )
    if left.denominator is None:
        assert right.denominator is not None
        return RenderExpr(
            left.numerator * right.denominator.const
            + (right.numerator if op == "+" else -right.numerator),
            right.denominator,
        )
    if right.denominator is None:
        return RenderExpr(
            left.numerator
            + (right.numerator if op == "+" else -right.numerator)
            * left.denominator.const,
            left.denominator,
        )
    raise ValueError("sums of two ratios are not supported")


_TOKEN_RE = re.compile(
    r"\s*(?:(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>[-+*/()]))"
)


class _ExprParser:
    """Recursive-descent parser for render expressions.

    Grammar: ``expr := term (('+' | '-') term)*``; ``term := unary (('*' |
    '/') unary)*``; ``unary := ('+' | '-') unary | primary``; ``primary :=
    number | identifier | '(' expr ')'``.
    """

    def __init__(self, text: str) -> None:
        self.tokens = self._tokenize(text)
        self.pos = 0

    @staticmethod
    def _tokenize(text: str) -> list[tuple[str, str]]:
        tokens: list[tuple[str, str]] = []
        pos = 0
        while pos < len(text):
            match = _TOKEN_RE.match(text, pos)
            if not match:
                raise ValueError(f"invalid character in expression: {text[pos]!r}")
            pos = match.end()
            kind = match.lastgroup
            assert kind is not None
            tokens.append((kind, match.group(kind)))
        return tokens

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise ValueError("unexpected end of expression")
        self.pos += 1
        return token

    def parse(self, resolve: Any) -> RenderExpr:
        if not self.tokens:
            raise ValueError("empty expression")
        result = self._add(resolve)
        remaining = self._peek()
        if remaining is not None:
            raise ValueError(f"unexpected token {remaining[1]!r}")
        return result

    def _add(self, resolve: Any) -> RenderExpr:
        result = self._mul(resolve)
        while True:
            token = self._peek()
            if token is None or token[0] != "op" or token[1] not in ("+", "-"):
                return result
            self._take()
            result = _combine(result, self._mul(resolve), token[1])

    def _mul(self, resolve: Any) -> RenderExpr:
        result = self._unary(resolve)
        while True:
            token = self._peek()
            if token is None or token[0] != "op" or token[1] not in ("*", "/"):
                return result
            self._take()
            result = _combine(result, self._unary(resolve), token[1])

    def _unary(self, resolve: Any) -> RenderExpr:
        token = self._peek()
        if token is not None and token[0] == "op" and token[1] in ("+", "-"):
            self._take()
            operand = self._unary(resolve)
            if token[1] == "+":
                return operand
            return RenderExpr(-operand.numerator, operand.denominator)
        return self._primary(resolve)

    def _primary(self, resolve: Any) -> RenderExpr:
        kind, value = self._take()
        if kind == "number":
            return RenderExpr(Affine.constant(value))
        if kind == "ident":
            return RenderExpr(Affine.band(resolve(value)))
        if kind == "op" and value == "(":
            result = self._add(resolve)
            if self._take() != ("op", ")"):
                raise ValueError("expected ')'")
            return result
        raise ValueError(f"unexpected token {value!r}")


def parse_expression(text: str, resolve: Any) -> RenderExpr:
    """Parse ``text``; ``resolve(name)`` maps identifiers to band refs."""
    normalized = (
        text.replace("×", "*")
        .replace("·", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .replace("–", "-")
    )
    return _ExprParser(normalized).parse(resolve)


def _format_fraction(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"({value.numerator}/{value.denominator})"


def _format_affine(affine: Affine, index_of: Mapping[BandRef, int]) -> str:
    parts: list[str] = []
    for ref, coeff in affine.terms:
        symbol = f"b{index_of[ref]}"
        if coeff == 1:
            term = symbol
        elif coeff == -1:
            term = f"-{symbol}"
        else:
            term = f"{_format_fraction(coeff)}*{symbol}"
        if not parts:
            parts.append(term)
        elif term.startswith("-"):
            parts.append(term)
        else:
            parts.append(f"+{term}")
    if affine.const != 0 or not parts:
        constant = _format_fraction(affine.const)
        if not parts:
            parts.append(constant)
        elif constant.startswith("-"):
            parts.append(constant)
        else:
            parts.append(f"+{constant}")
    return "".join(parts)


def _is_atomic(affine: Affine) -> bool:
    """True for a bare ``bN`` symbol, which needs no parentheses."""
    return len(affine.terms) == 1 and affine.terms[0][1] == 1 and affine.const == 0


def _format_expr(expr: RenderExpr, index_of: Mapping[BandRef, int]) -> str:
    if expr.denominator is None:
        return _format_affine(expr.numerator, index_of)
    numerator = _format_affine(expr.numerator, index_of)
    denominator = _format_affine(expr.denominator, index_of)
    if not _is_atomic(expr.numerator):
        numerator = f"({numerator})"
    if not _is_atomic(expr.denominator):
        denominator = f"({denominator})"
    return f"{numerator}/{denominator}"


# ---------------------------------------------------------------------------
# Exact linear algebra
# ---------------------------------------------------------------------------


def _solve(
    target: Affine,
    basis: Sequence[tuple[Any, Affine]],
) -> tuple[Affine, bool]:
    """Express ``target`` as a combination of ``basis``.

    Returns ``(result, ok)``.  The result's terms use the basis labels (the
    first tuple element); a label of ``None`` contributes to the constant.
    """
    universe = set(target.refs())
    for _, vector in basis:
        universe |= vector.refs()
    refs = sorted(universe)
    rows = len(refs) + 1
    columns = len(basis) + 1
    matrix = [[Fraction(0) for _ in range(columns)] for _ in range(rows)]
    index = {ref: i for i, ref in enumerate(refs)}
    for col, (_, vector) in enumerate(basis):
        for ref, coeff in vector.terms:
            matrix[index[ref]][col] = coeff
        matrix[rows - 1][col] = vector.const
    for ref, coeff in target.terms:
        matrix[index[ref]][columns - 1] = coeff
    matrix[rows - 1][columns - 1] = target.const

    pivot_row = 0
    pivots: list[int] = []
    for col in range(columns - 1):
        pivot = next((r for r in range(pivot_row, rows) if matrix[r][col] != 0), None)
        if pivot is None:
            continue
        matrix[pivot_row], matrix[pivot] = matrix[pivot], matrix[pivot_row]
        scale = matrix[pivot_row][col]
        matrix[pivot_row] = [value / scale for value in matrix[pivot_row]]
        for row in range(rows):
            if row != pivot_row and matrix[row][col] != 0:
                factor = matrix[row][col]
                matrix[row] = [
                    value - factor * pivot_value
                    for value, pivot_value in zip(matrix[row], matrix[pivot_row])
                ]
        pivots.append(col)
        pivot_row += 1
        if pivot_row == rows:
            break

    for row in range(pivot_row, rows):
        if all(matrix[row][col] == 0 for col in range(columns - 1)) and (
            matrix[row][columns - 1] != 0
        ):
            return Affine.constant(0), False

    coefficients = [Fraction(0) for _ in range(len(basis))]
    for row, col in enumerate(pivots):
        if col < len(basis):
            coefficients[col] = matrix[row][columns - 1]

    terms: list[tuple[BandRef, Fraction]] = []
    constant = Fraction(0)
    for (label, _), coeff in zip(basis, coefficients):
        if not coeff:
            continue
        if label is None:
            constant += coeff
        else:
            terms.append((label, coeff))
    return Affine(tuple(terms), constant), True


# ---------------------------------------------------------------------------
# Manifest normalization
# ---------------------------------------------------------------------------


@dataclass
class BandSpec:
    index: int
    name: str | None
    formula: str | None
    coefficients: Any = None
    constant: Any = 0


@dataclass
class AssetSpec:
    key: str
    href: str | None = None
    media_type: str | None = None
    title: str | None = None
    description: str | None = None
    roles: list[str] | None = None
    extra_fields: dict[str, Any] = field(default_factory=dict)
    bands: list[BandSpec] = field(default_factory=list)


@dataclass
class ItemSpec:
    item_id: str
    assets: list[AssetSpec]
    replace: set[str] | None = None
    sources: dict[str, BandRef] = field(default_factory=dict)


def _as_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    # Also accept dataclass- or attribute-style manifest entries.
    attributes = getattr(value, "__dict__", None)
    if isinstance(attributes, Mapping):
        return {
            key: item for key, item in attributes.items() if not key.startswith("_")
        }
    raise RepackError("manifest entry must be an object")


def _items_from_manifest(manifest: Any) -> list[tuple[str | None, dict[str, Any]]]:
    if isinstance(manifest, (str, Path)):
        if isinstance(manifest, str) and manifest.lstrip().startswith(("{", "[")):
            return _items_from_manifest(json.loads(manifest))
        with open(manifest) as f:
            return _items_from_manifest(json.load(f))
    if isinstance(manifest, list):
        return [(None, _as_mapping(entry)) for entry in manifest]
    if not isinstance(manifest, Mapping):
        raise RepackError("manifest must be a mapping, list, or path")
    for wrapper in ("manifest", "supplier_manifest", "repack", "batch", "data"):
        inner = manifest.get(wrapper)
        if isinstance(inner, (Mapping, list)):
            if isinstance(inner, Mapping) and any(
                key in inner for key in ("items", "assets", "bands", "manifest")
            ):
                return _items_from_manifest(inner)
    if "items" in manifest:
        items = manifest["items"]
        if isinstance(items, Mapping):
            result: list[tuple[str | None, dict[str, Any]]] = []
            for item_id, entry in items.items():
                entry_mapping = _as_mapping(entry)
                entry_mapping.setdefault("id", item_id)
                result.append((str(item_id), entry_mapping))
            return result
        if isinstance(items, list):
            return [(None, _as_mapping(entry)) for entry in items]
    if any(
        key in manifest
        for key in ("id", "item", "item_id", "assets", "new_assets", "bands")
    ):
        return [(None, dict(manifest))]
    return [(str(item_id), _as_mapping(entry)) for item_id, entry in manifest.items()]


_REF_RE = re.compile(
    r"^\s*(?P<asset>[^\[\]:#.]+?)\s*(?:[\[\]#:]\s*(?P<band>\d+)\s*\]?)?\s*$"
)


def _parse_ref(value: Any) -> BandRef:
    if isinstance(value, tuple) and len(value) == 2:
        return (str(value[0]), int(value[1]))
    if isinstance(value, list) and len(value) == 2:
        return (str(value[0]), int(value[1]))
    if isinstance(value, str):
        match = _REF_RE.match(value)
        if match:
            return (match.group("asset"), int(match.group("band") or 1))
    if isinstance(value, Mapping):
        asset = value.get("asset", value.get("key", value.get("asset_key")))
        band = value.get(
            "band", value.get("index", value.get("band_index", value.get("bidx", 1)))
        )
        if asset is not None:
            return (str(asset), int(band))
    raise RepackError(f"invalid band reference: {value!r}")


def _normalize_terms(value: Any) -> list[tuple[Any, Fraction]]:
    """Normalize a coefficient collection to ``(source, coefficient)``."""
    terms: list[tuple[Any, Fraction]] = []
    if value is None:
        return terms
    if isinstance(value, str):
        return [(value, Fraction(1))]
    if isinstance(value, Mapping):
        for source, coeff in value.items():
            if isinstance(coeff, Mapping):
                band = coeff.get("band", coeff.get("index", coeff.get("band_index")))
                ref: Any = (source, int(band)) if band is not None else source
                actual = coeff.get(
                    "coefficient",
                    coeff.get("coeff", coeff.get("weight", coeff.get("scale", 1))),
                )
                terms.append((ref, _fraction(actual)))
            elif isinstance(coeff, (list, tuple)):
                for index, actual in enumerate(coeff, start=1):
                    terms.append(((source, index), _fraction(actual)))
            else:
                terms.append((source, _fraction(coeff)))
        return terms
    if isinstance(value, (list, tuple)):
        if (
            value
            and all(isinstance(item, (int, float)) for item in value)
            and len(value) > 2
        ):
            # Numeric coefficient vector: one coefficient per original band.
            return [
                (("__index__", index), _fraction(item))
                for index, item in enumerate(value, start=1)
            ]
        for term in value:
            if (
                isinstance(term, (list, tuple))
                and len(term) == 2
                and not isinstance(term[0], (Mapping, list, tuple))
                and isinstance(term[1], (int, float, str))
            ):
                # Pair form: (source, coefficient) or (coefficient, source).
                first, second = term
                if isinstance(first, (int, float)) and not isinstance(
                    second, (int, float)
                ):
                    terms.append((second, _fraction(first)))
                else:
                    terms.append((first, _fraction(second)))
                continue
            if isinstance(term, Mapping):
                source = term.get(
                    "source",
                    term.get("ref", term.get("band", term.get("band_name"))),
                )
                if isinstance(source, Mapping):
                    source = _parse_ref(source)
                asset = term.get("asset", term.get("asset_key", term.get("key")))
                band = term.get(
                    "band",
                    term.get("index", term.get("band_index", term.get("bidx", 1))),
                )
                if asset is not None:
                    # ``band`` may itself be an int or a band name; names are
                    # resolved later, so only pair numeric bands here.
                    source = (
                        (str(asset), int(band))
                        if isinstance(band, (int, float, str)) and str(band).isdigit()
                        else asset
                    )
                coeff = term.get(
                    "coefficient",
                    term.get("coeff", term.get("weight", term.get("scale", 1))),
                )
                terms.append((source, _fraction(coeff)))
            elif isinstance(term, str):
                match = re.match(
                    r"^(?P<sign>[+-]?)\s*(?P<coeff>\d+(?:\.\d+)?)?\s*\*?\s*"
                    r"(?P<ref>.+)$",
                    term.strip(),
                )
                if not match:
                    raise RepackError(f"invalid term: {term!r}")
                coeff = _fraction(match.group("coeff") or 1)
                if match.group("sign") == "-":
                    coeff = -coeff
                terms.append((match.group("ref").strip(), coeff))
            else:
                raise RepackError(f"invalid term: {term!r}")
        return terms
    raise RepackError(f"invalid coefficients: {value!r}")


def _band_spec(band: Any, position: int, name_hint: str | None = None) -> BandSpec:
    if isinstance(band, str):
        return BandSpec(index=position, name=name_hint, formula=band)
    if isinstance(band, (int, float)):
        return BandSpec(index=position, name=name_hint, formula=str(band))
    spec = _as_mapping(band)
    index = spec.get(
        "index",
        spec.get("band", spec.get("band_index", spec.get("bidx", spec.get("number")))),
    )
    name = spec.get("name", spec.get("band_name", name_hint))
    formula = spec.get(
        "formula",
        spec.get(
            "expression",
            spec.get(
                "value",
                spec.get(
                    "combination",
                    spec.get("linear_combination", spec.get("math")),
                ),
            ),
        ),
    )
    coefficients = spec.get(
        "coefficients",
        spec.get(
            "terms",
            spec.get(
                "inputs",
                spec.get("weighted_bands", spec.get("linear", spec.get("coeffs"))),
            ),
        ),
    )
    constant = spec.get(
        "constant", spec.get("offset", spec.get("const", spec.get("c", 0)))
    )
    extra_terms = spec.get("extra_terms", spec.get("additional_terms"))
    if extra_terms is not None:
        if coefficients is None:
            coefficients = extra_terms
        elif isinstance(coefficients, Mapping) and isinstance(extra_terms, Mapping):
            coefficients = {**coefficients, **extra_terms}
        elif isinstance(coefficients, (list, tuple)) and isinstance(
            extra_terms, (list, tuple)
        ):
            coefficients = list(coefficients) + list(extra_terms)
    return BandSpec(
        index=int(index) if index is not None else position,
        name=str(name) if name is not None else None,
        formula=str(formula) if formula is not None else None,
        coefficients=coefficients,
        constant=constant,
    )


def _asset_spec(key: str, value: Any) -> AssetSpec:
    if isinstance(value, list):
        spec: dict[str, Any] = {"bands": value}
    else:
        spec = _as_mapping(value)
    bands_value = spec.get("bands", spec.get("components", spec.get("band_math")))
    bands: list[BandSpec] = []
    if isinstance(bands_value, Mapping):
        for position, (band_key, band_value) in enumerate(bands_value.items(), start=1):
            if isinstance(band_value, Mapping):
                band_mapping = dict(band_value)
            elif isinstance(band_value, (str, int, float)):
                band_mapping = {"formula": str(band_value)}
            else:
                band_mapping = {"formula": band_value}
            numeric_key: int | None = None
            if str(band_key).isdigit():
                numeric_key = int(band_key)
            if numeric_key is not None:
                band_mapping.setdefault("index", numeric_key)
            elif "name" not in band_mapping and "band_name" not in band_mapping:
                band_mapping["name"] = str(band_key)
            bands.append(_band_spec(band_mapping, position))
    elif isinstance(bands_value, list):
        for position, band in enumerate(bands_value, start=1):
            bands.append(_band_spec(band, position))
    elif bands_value is not None:
        bands.append(_band_spec(bands_value, 1))

    known = {
        "bands",
        "components",
        "band_math",
        "href",
        "key",
        "id",
        "asset",
        "asset_key",
        "type",
        "media_type",
        "title",
        "description",
        "roles",
        "extra_fields",
        "properties",
    }
    extra_fields: dict[str, Any] = {}
    if isinstance(spec.get("extra_fields"), Mapping):
        extra_fields.update(spec["extra_fields"])
    if isinstance(spec.get("properties"), Mapping):
        extra_fields.update(spec["properties"])
    for key_name, value_item in spec.items():
        if key_name not in known:
            extra_fields[key_name] = value_item
    return AssetSpec(
        key=str(spec.get("key", spec.get("id", spec.get("asset", key)))),
        href=spec.get("href"),
        media_type=spec.get("media_type", spec.get("type")),
        title=spec.get("title"),
        description=spec.get("description"),
        roles=spec.get("roles"),
        extra_fields=extra_fields,
        bands=bands,
    )


def _normalize_manifest(manifest: Any) -> list[ItemSpec]:
    specs: list[ItemSpec] = []
    for mapping_key, entry in _items_from_manifest(manifest):
        item = entry.get("item")
        if isinstance(item, Mapping):
            merged = dict(item)
            merged.update({k: v for k, v in entry.items() if k != "item"})
            entry = merged
        item_id = entry.get("id", entry.get("item_id", mapping_key))
        if item_id is None:
            raise RepackError("manifest item is missing an id")

        replace_value = entry.get(
            "replace",
            entry.get(
                "remove",
                entry.get(
                    "remove_assets",
                    entry.get("replaced_assets", entry.get("replace_assets")),
                ),
            ),
        )
        if replace_value is None:
            replace = None
        elif isinstance(replace_value, str):
            replace = {"*"} if replace_value == "*" else {replace_value}
        else:
            replace = {str(value) for value in replace_value}

        sources: dict[str, BandRef] = {}
        sources_value = entry.get(
            "sources", entry.get("inputs", entry.get("source_bands"))
        )
        if isinstance(sources_value, Mapping):
            for name, ref in sources_value.items():
                sources[str(name)] = _parse_ref(ref)
        elif isinstance(sources_value, list):
            for position, ref in enumerate(sources_value, start=1):
                sources[f"b{position}"] = _parse_ref(ref)

        assets_value = entry.get(
            "assets",
            entry.get(
                "new_assets",
                entry.get(
                    "deliverables",
                    entry.get("delivered_assets", entry.get("pack")),
                ),
            ),
        )
        assets: list[AssetSpec] = []
        if isinstance(assets_value, Mapping):
            assets = [
                _asset_spec(str(key), value) for key, value in assets_value.items()
            ]
        elif isinstance(assets_value, list):
            for value in assets_value:
                mapping = _as_mapping(value)
                key = mapping.get(
                    "key", mapping.get("id", mapping.get("asset", "pack"))
                )
                assets.append(_asset_spec(str(key), mapping))
        elif assets_value is not None:
            assets.append(_asset_spec("pack", assets_value))

        specs.append(
            ItemSpec(
                item_id=str(item_id),
                assets=assets,
                replace=replace,
                sources=sources,
            )
        )
    return specs


# ---------------------------------------------------------------------------
# Item / card helpers
# ---------------------------------------------------------------------------


def _render_dict(owner: Any) -> dict[str, Any] | None:
    properties = getattr(owner, "properties", None)
    if isinstance(properties, Mapping):
        renders = properties.get("renders")
        if isinstance(renders, dict):
            return renders
    extra = getattr(owner, "extra_fields", None)
    if isinstance(extra, Mapping):
        renders = extra.get("renders")
        if isinstance(renders, dict):
            return renders
    return None


def _find_collection(catalog: Any, item: Any) -> Any | None:
    try:
        collection = item.get_collection()
    except Exception:
        collection = None
    if collection is not None:
        return collection
    collection_id = getattr(item, "collection_id", None)
    if collection_id:
        for candidate in catalog.get_all_collections():
            if candidate.id == collection_id:
                return candidate
    return None


def _band_entries(asset: Any) -> list[Any] | None:
    extra = getattr(asset, "extra_fields", None) or {}
    for key in ("repack:bands", "bands", "eo:bands", "raster:bands"):
        value = extra.get(key)
        if isinstance(value, list) and value:
            return value
    return None


def _entry_name(entry: Any) -> str | None:
    if isinstance(entry, Mapping):
        value = entry.get("name", entry.get("band_name"))
        return str(value) if value is not None else None
    if isinstance(entry, str):
        return entry
    return None


def _band_names(asset: Any) -> list[str | None]:
    entries = _band_entries(asset)
    return [] if entries is None else [_entry_name(entry) for entry in entries]


def _band_count(asset: Any) -> int:
    entries = _band_entries(asset)
    return 1 if entries is None else max(1, len(entries))


def _name_map(item: Any) -> dict[str, BandRef]:
    result: dict[str, BandRef] = {}
    for asset_key, asset in item.assets.items():
        names = _band_names(asset)
        for index, name in enumerate(names, start=1):
            if name:
                result.setdefault(name, (asset_key, index))
                result.setdefault(name.lower(), (asset_key, index))
        result.setdefault(asset_key, (asset_key, 1))
        result.setdefault(asset_key.lower(), (asset_key, 1))
    return result


def _current_band_refs(item: Any) -> list[BandRef]:
    refs: list[BandRef] = []
    for asset_key, asset in item.assets.items():
        for index in range(1, _band_count(asset) + 1):
            refs.append((asset_key, index))
    return refs


def _card_refs(card: Mapping[str, Any]) -> list[BandRef]:
    assets_value = card.get("assets")
    if assets_value is None:
        return []
    assets = (
        [str(assets_value)]
        if isinstance(assets_value, str)
        else [str(value) for value in assets_value]
    )
    bidx_value = card.get("bidx")
    if bidx_value is None:
        bidx: list[int] = []
    elif isinstance(bidx_value, (int, str)):
        bidx = [int(bidx_value)]
    else:
        bidx = [int(value) for value in bidx_value]
    count = max(len(assets), len(bidx))
    refs: list[BandRef] = []
    for index in range(count):
        asset = assets[index] if index < len(assets) else assets[-1]
        band = bidx[index] if index < len(bidx) else 1
        refs.append((asset, band))
    return refs


def _card_expression(
    card: Mapping[str, Any],
    refs: Sequence[BandRef],
) -> RenderExpr | None:
    text = card.get("expression")
    if text is None:
        return None
    if not isinstance(text, str):
        raise RepackError(f"unsupported expression value {text!r}")

    def resolve(name: str) -> BandRef:
        match = re.fullmatch(r"[bB](\d+)", name)
        if match:
            position = int(match.group(1))
            if not 1 <= position <= len(refs):
                raise RepackError(
                    f"expression references {name}, but the card has {len(refs)} inputs"
                )
            return refs[position - 1]
        raise RepackError(f"cannot resolve expression input {name!r}")

    return parse_expression(text, resolve)


_RENDER_URI = "https://stac-extensions.github.io/render/v2.0.0/schema.json"


def _ensure_render_extension(item: Any, collection: Any | None) -> None:
    if any("/render/" in uri for uri in getattr(item, "stac_extensions", []) or []):
        return
    if collection is not None:
        for uri in getattr(collection, "stac_extensions", []) or []:
            if "/render/" in uri:
                item.stac_extensions.append(uri)
                return
    item.stac_extensions.append(_RENDER_URI)


def _format_card(
    card: Mapping[str, Any],
    expr: RenderExpr,
    physical_of: Mapping[Any, BandRef],
) -> dict[str, Any]:
    ordered = sorted(
        {physical_of[ref] for ref in expr.refs()}, key=lambda ref: (ref[0], ref[1])
    )
    index_of = {ref: index for index, ref in enumerate(ordered, start=1)}
    label_index = {
        label: index_of[physical]
        for label, physical in physical_of.items()
        if physical in index_of
    }

    new_card = deepcopy(dict(card))
    new_card["expression"] = _format_expr(expr, label_index)
    if ordered:
        asset_keys = [ref[0] for ref in ordered]
        new_card["assets"] = (
            [asset_keys[0]] if len(set(asset_keys)) == 1 else asset_keys
        )
        new_card["bidx"] = [ref[1] for ref in ordered]
    return new_card


# ---------------------------------------------------------------------------
# Band expression parsing
# ---------------------------------------------------------------------------


def _band_affine(
    band: BandSpec,
    item: Any,
    sources: Mapping[str, BandRef],
    special: Mapping[str, BandRef],
) -> Affine:
    names = _name_map(item)
    names.update(special)
    names.update(sources)
    sequence = list(sources.values()) or _current_band_refs(item)

    def resolve(name: str) -> BandRef:
        if name in names:
            return names[name]
        match = re.fullmatch(r"[bB](\d+)", name)
        if match:
            position = int(match.group(1))
            if 1 <= position <= len(sequence):
                return sequence[position - 1]
        # Also accept direct ``asset:band`` references in formulas.
        try:
            return _parse_ref(name)
        except RepackError:
            pass
        if name.lower().startswith("band") and name[4:].isdigit():
            position = int(name[4:])
            if 1 <= position <= len(sequence):
                return sequence[position - 1]
        raise RepackError(f"cannot resolve band input {name!r} for item {item.id}")

    def parse(text: str) -> Affine:
        try:
            expr = parse_expression(text, resolve)
        except ValueError:
            raise RepackError(f"invalid formula {text!r} for item {item.id}") from None
        if expr.denominator is not None:
            if not expr.denominator.is_constant() or expr.denominator.const == 0:
                raise RepackError(
                    "delivered bands must be linear combinations plus a constant"
                )
            return expr.numerator * (Fraction(1) / expr.denominator.const)
        return expr.numerator

    if band.formula is not None:
        try:
            affine = parse(band.formula)
        except RepackError:
            if band.coefficients is None:
                raise
            affine = _coefficient_affine(band, sequence, resolve)
    else:
        affine = _coefficient_affine(band, sequence, resolve)
    return affine + Affine.constant(band.constant)


def _coefficient_affine(
    band: BandSpec,
    sequence: Sequence[BandRef],
    resolve: Any,
) -> Affine:
    terms: list[tuple[BandRef, Fraction]] = []
    for source, coeff in _normalize_terms(band.coefficients):
        if isinstance(source, tuple) and source[0] == "__index__":
            index = int(source[1])
            if not 1 <= index <= len(sequence):
                raise RepackError(
                    f"coefficient vector has {index} entries, but the item "
                    f"has {len(sequence)} original bands"
                )
            terms.append((sequence[index - 1], coeff))
            continue
        if isinstance(source, str):
            try:
                ref = resolve(source)
            except RepackError:
                ref = _parse_ref(source)
        else:
            ref = _parse_ref(source)
        terms.append((ref, coeff))
    return Affine(tuple(terms))


# ---------------------------------------------------------------------------
# Repack implementation
# ---------------------------------------------------------------------------


def _asset_from_spec(
    spec: AssetSpec,
    template: Any | None,
    item: Any,
) -> Any:
    import pystac

    href = spec.href
    if href is None and template is not None:
        href = template.href
    if href is None:
        href = f"{spec.key}.tif"
    media_type = spec.media_type or (
        template.media_type if template is not None else None
    )
    if media_type is None:
        media_type = "image/tiff; application=geotiff"
    roles = spec.roles
    if roles is None:
        roles = template.roles if template is not None else ["data"]
    title = (
        spec.title
        if spec.title is not None
        else (template.title if template is not None else None)
    )
    description = (
        spec.description
        if spec.description is not None
        else (template.description if template is not None else None)
    )

    extra_fields: dict[str, Any] = {}
    if template is not None:
        for key, value in template.extra_fields.items():
            if key not in {
                "bands",
                "eo:bands",
                "raster:bands",
                "repack:bands",
                "repack:definitions",
            }:
                extra_fields[key] = deepcopy(value)
    extra_fields.update(deepcopy(spec.extra_fields))
    if any(band.name for band in spec.bands):
        extra_fields["repack:bands"] = [
            {"name": band.name, "index": band.index} for band in spec.bands if band.name
        ]
    return pystac.Asset(
        href=str(href),
        title=title,
        description=description,
        media_type=media_type,
        roles=list(roles) if roles is not None else None,
        extra_fields=extra_fields,
    )


def _prepare_item(
    catalog: Any,
    item: Any,
    spec: ItemSpec,
) -> tuple[
    set[str],
    dict[str, dict[str, Any]],
    dict[BandRef, BandRef],
    list[tuple[BandRef, Affine]],
    list[str],
]:
    internal_of: dict[BandRef, BandRef] = {}
    definitions: list[tuple[BandRef, Affine]] = []
    source_keys: set[str] = set()
    for asset in spec.assets:
        for band in asset.bands:
            key = (asset.key, band.index)
            internal = internal_of.setdefault(key, ("__new__", len(internal_of)))
            affine = _band_affine(band, item, spec.sources, {})
            definitions.append((internal, affine))
            source_keys |= {ref[0] for ref in affine.refs()}

    if spec.replace is not None:
        removed = set(item.assets) if "*" in spec.replace else set(spec.replace)
        removed |= set(source_keys)
    else:
        removed = set(source_keys)
    removed |= {asset.key for asset in spec.assets if asset.key in item.assets}

    basis: list[tuple[Any, Affine]] = list(definitions)
    rendered: dict[str, Any] = _render_dict(item) or {}
    collection = _find_collection(catalog, item)
    collection_rendered: dict[str, Any] = (
        _render_dict(collection) or {} if collection is not None else {}
    )
    for card in list(rendered.values()) + list(collection_rendered.values()):
        if not isinstance(card, Mapping):
            continue
        for ref in _card_refs(card):
            if ref[0] not in removed and all(label != ref for label, _ in basis):
                basis.append((ref, Affine.band(ref)))
    basis.append((None, Affine.constant(1)))

    physical_of: dict[Any, BandRef] = {
        internal: physical for physical, internal in internal_of.items()
    }
    for label, _ in basis:
        if label is not None and label not in physical_of:
            physical_of[label] = label
    rewritten: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    names = list(dict.fromkeys([*rendered, *collection_rendered]))
    fallback_physical = min(internal_of.values()) if internal_of else ("pack", 1)
    for name in names:
        own = name in rendered
        card = rendered[name] if own else collection_rendered[name]
        if not isinstance(card, Mapping):
            continue
        refs = _card_refs(card)
        if not any(ref[0] in removed for ref in refs):
            continue
        try:
            expr = _card_expression(card, refs)
            if expr is None:
                rewritten[name] = _identity_card(card, refs, definitions)
                continue
            numerator, ok = _solve(expr.numerator, basis)
            if not ok:
                failures.append(name)
                continue
            denominator = None
            if expr.denominator is not None:
                denominator, ok = _solve(expr.denominator, basis)
                if not ok:
                    failures.append(name)
                    continue
                if denominator.is_constant() and denominator.const == 0:
                    failures.append(name)
                    continue
            new_expr = RenderExpr(numerator, denominator)
            if new_expr.denominator is not None and new_expr.denominator.is_constant():
                new_expr = RenderExpr(
                    new_expr.numerator * (Fraction(1) / new_expr.denominator.const)
                )
            if new_expr.refs():
                _verify_rewrite(expr, new_expr, definitions)
            if not new_expr.refs():
                # A constant result still needs a non-empty assets list.
                new_card = deepcopy(dict(card))
                new_card["expression"] = _format_expr(new_expr, {})
                new_card["assets"] = [fallback_physical[0]]
                new_card["bidx"] = [fallback_physical[1]]
                rewritten[name] = new_card
            else:
                rewritten[name] = _format_card(card, new_expr, physical_of)
        except (RepackError, KeyError, ValueError, ZeroDivisionError):
            failures.append(name)
    return removed, rewritten, internal_of, definitions, failures


def _poly_affine(affine: Affine) -> dict[tuple[BandRef, ...], Fraction]:
    result: dict[tuple[BandRef, ...], Fraction] = {}
    if affine.const:
        result[()] = affine.const
    for ref, coeff in affine.terms:
        result[(ref,)] = result.get((ref,), Fraction(0)) + coeff
    return result


def _poly_mul(
    left: dict[tuple[BandRef, ...], Fraction],
    right: dict[tuple[BandRef, ...], Fraction],
) -> dict[tuple[BandRef, ...], Fraction]:
    result: dict[tuple[BandRef, ...], Fraction] = {}
    for left_key, left_coeff in left.items():
        for right_key, right_coeff in right.items():
            key = tuple(sorted(left_key + right_key))
            result[key] = result.get(key, Fraction(0)) + left_coeff * right_coeff
    return {key: coeff for key, coeff in result.items() if coeff}


def _verify_rewrite(
    original: RenderExpr,
    rewritten: RenderExpr,
    definitions: Sequence[tuple[BandRef, Affine]],
) -> None:
    """Prove ``rewritten`` equals ``original`` after substituting delivered bands."""
    mapping = dict(definitions)
    check_numerator = rewritten.numerator.substitute(mapping)
    check_denominator = (
        Affine.constant(1)
        if rewritten.denominator is None
        else rewritten.denominator.substitute(mapping)
    )
    original_denominator = (
        Affine.constant(1) if original.denominator is None else original.denominator
    )
    left = _poly_mul(_poly_affine(check_numerator), _poly_affine(original_denominator))
    right = _poly_mul(_poly_affine(original.numerator), _poly_affine(check_denominator))
    if left != right:
        raise RepackError("rewritten render expression does not match the original")


def _identity_card(
    card: Mapping[str, Any],
    refs: Sequence[BandRef],
    definitions: Sequence[tuple[BandRef, Affine]],
) -> dict[str, Any]:
    """Handle a touched card without an ``expression`` by matching bands."""
    by_definition = {affine: label for label, affine in definitions}
    physical: list[BandRef] = []
    for ref in refs:
        label = by_definition.get(Affine.band(ref))
        if label is None:
            raise RepackError("card without expression cannot be preserved")
        physical.append(label)
    new_card = deepcopy(dict(card))
    new_card["assets"] = [ref[0] for ref in physical]
    new_card["bidx"] = [ref[1] for ref in physical]
    return new_card


def repack_catalog(catalog: Any, manifest: Any) -> Any:
    """Return a repacked full copy of ``catalog``.

    The source catalog is never modified.  If any Item/card cannot be
    preserved, :class:`~pystac.errors.RepackError` is raised and no copy is
    returned.
    """
    item_specs = _normalize_manifest(manifest)
    new_catalog = catalog.full_copy()
    items_by_id = {item.id: item for item in new_catalog.get_items(recursive=True)}

    failures: list[tuple[str, str]] = []
    preparations = []
    for spec in item_specs:
        item = items_by_id.get(spec.item_id)
        if item is None:
            failures.append((spec.item_id, "<item>"))
            continue
        if not spec.assets:
            failures.append((spec.item_id, "<assets>"))
            continue
        prepared = _prepare_item(new_catalog, item, spec)
        removed, rewritten, internal_of, definitions, card_failures = prepared
        failures.extend((spec.item_id, name) for name in card_failures)
        preparations.append((item, spec, removed, rewritten, internal_of))

    if failures:
        details = ", ".join(f"{item_id}: {card}" for item_id, card in failures)
        raise RepackError(
            f"repack cannot preserve these Item/Render cards: {details}",
            failures,
        )

    for item, spec, removed, rewritten, _ in preparations:
        existing = dict(item.assets)
        for key in removed:
            existing.pop(key, None)
        item.assets = {}
        for key, asset in existing.items():
            item.add_asset(key, asset)
        for asset in spec.assets:
            item.add_asset(
                asset.key,
                _asset_from_spec(asset, existing.get(asset.key), item),
            )
        if rewritten:
            collection = _find_collection(new_catalog, item)
            renders = _render_dict(item)
            if renders is None:
                item.properties["renders"] = {}
                renders = item.properties["renders"]
            _ensure_render_extension(item, collection)
            renders.update(rewritten)

    return new_catalog


def repack_assets(catalog: Any, manifest: Any) -> Any:
    """Alias for :func:`repack_catalog`."""
    return repack_catalog(catalog, manifest)
