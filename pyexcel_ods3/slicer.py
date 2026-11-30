"""
pyexcel_ods3.slicer
~~~~~~~~~~~~~~~~~~~

Build a new ODS report by slicing explicit local cells and ranges out of an
existing ODS workbook.

The caller supplies a point-to-point coordinate mapping plus the policies
that govern formula dependencies:

* which extra cells may travel along as formula dependencies, and
* which references to external (unmapped) cells are allowed to remain as
  blocking references instead of failing the publication.

Only explicit local cell and range references are handled in this first
version.  Formulas are never evaluated: the cached display value already
stored in each formula cell is carried over untouched, while the formula
text itself is rewritten so that every reference points at the new position
of the same source cell.

Absolute and relative anchoring (the ``$`` signs) are preserved per
reference token.  Remapping is therefore driven by the actual coordinates
of the referenced source cell, never by a uniform row/column offset derived
from the formula cell itself.

:copyright: (c) 2015-2022 by Onni Software Ltd. & its contributors
:license: New BSD License
"""

import copy
import csv
import re

import ezodf
from ezodf.tableutils import address_to_index
from ezodf.xmlns import CN

# One OpenFormula cell or range reference.  The four anchoring flags are
# captured individually so the business intent of every ``$`` survives the
# rewrite and is auditable afterwards.
_SHEET_FORBIDDEN = r"^.$'=;()\s~!:*+/\\<>&^%@?#|-"
_SHEET_PREFIX = (
    r"(?:(?P<sheet>(?:\$?(?:'(?:[^']|'')*'"
    r"|[^"
    + _SHEET_FORBIDDEN
    + r"][^.;()~!:*+/\\<>&^%@?#|\-]*)))\."
    r"|(?P<dotprefix>\.))?"
)
_SHEET_PREFIX_2 = (
    r"(?:(?P<sheet2>(?:\$?(?:'(?:[^']|'')*'"
    r"|[^"
    + _SHEET_FORBIDDEN
    + r"][^.;()~!:*+/\\<>&^%@?#|\-]*)))\."
    r"|(?P<dotprefix2>\.))?"
)

_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    + _SHEET_PREFIX
    + r"(?P<col_abs>\$?)(?P<col>[A-Za-z]{1,3})"
    r"(?P<row_abs>\$?)(?P<row>[0-9]+)"
    r"(?::"
    + _SHEET_PREFIX_2
    + r"(?P<col2_abs>\$?)(?P<col2>[A-Za-z]{1,3})"
    r"(?P<row2_abs>\$?)(?P<row2>[0-9]+))?"
    r"(?![A-Za-z0-9_(])"
)

# Functions that accept an explicit set of cells.  A fragmented source range
# may be published through these as an explicit union, provided every mapped
# source cell is included.
_SET_CAPABLE_FUNCTIONS = frozenset(("SUM",))

_STYLE_TAGS = frozenset(
    (
        CN("style:style"),
        CN("number:number-style"),
        CN("number:currency-style"),
        CN("number:percentage-style"),
        CN("number:date-style"),
        CN("number:time-style"),
        CN("number:boolean-style"),
        CN("number:text-style"),
    )
)

_REPEAT_ATTRIBS = (
    CN("table:number-columns-repeated"),
    CN("table:number-rows-repeated"),
)


class SlicingError(Exception):
    """Base class for every slicing failure."""


class MappingError(SlicingError):
    """The coordinate mapping is inconsistent or incomplete."""


class FragmentedRangeError(SlicingError):
    """A continuous-range function cannot follow a fragmented mapping."""


class BlockingReferenceError(SlicingError):
    """A formula points at a cell the mapping does not publish."""


class UnsupportedReferenceError(SlicingError):
    """The formula uses a reference form this version cannot remap."""


# Reference forms outside the explicit local cell/range scope of v1.
_EXTERNAL_RE = re.compile(r"\[\d+\]|'[^']*'#")
_WHOLE_COLUMN_RE = re.compile(
    r"(?<![A-Za-z0-9_$])\$?[A-Za-z]{1,3}:\.?\$?[A-Za-z]{1,3}"
    r"(?![0-9A-Za-z_])"
)
_WHOLE_ROW_RE = re.compile(
    r"(?<![A-Za-z0-9_$])\$?[0-9]+:\.?\$?[0-9]+(?![0-9])"
)


def column_index_to_name(index):
    """Convert a zero-based column index into a spreadsheet column name."""
    index += 1
    chars = []
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        chars.append(chr(ord("A") + remainder))
    return "".join(reversed(chars))


def index_to_address(row, column):
    """Convert zero-based ``(row, column)`` indices into an ``A1`` address."""
    return "%s%d" % (column_index_to_name(column), row + 1)


def _column_to_index(name):
    return address_to_index(name.upper() + "1")[1]


def _normalize_formula(formula):
    """Remove OpenFormula bracket groups outside string literals."""

    def strip_outside_strings(text):
        pieces = []
        cursor = 0
        in_string = False
        index = 0
        while index < len(text):
            char = text[index]
            if char == '"':
                in_string = not in_string
                index += 1
                continue
            if not in_string and char == "[":
                close = text.find("]", index + 1)
                if close != -1:
                    pieces.append(text[cursor:index])
                    pieces.append(text[index + 1:close])
                    cursor = close + 1
                    index = close + 1
                    continue
            index += 1
        pieces.append(text[cursor:])
        return "".join(pieces)

    return strip_outside_strings(formula)


def _split_sheet_prefix(sheet_token):
    token = sheet_token
    if token.startswith("$"):
        token = token[1:]
    if token.startswith("'") and token.endswith("'"):
        token = token[1:-1].replace("''", "'")
    return token


def _sheet_prefix(sheet_name):
    if sheet_name and not re.search(
        r"[.$'=;()\s~!:*+/\\<>&^%@?#|\-]", sheet_name
    ):
        return sheet_name + "."
    return "'" + sheet_name.replace("'", "''") + "'."


def _format_ref(sheet_name, col_abs, col, row_abs, row):
    text = _sheet_prefix(sheet_name) if sheet_name is not None else ""
    if col_abs:
        text += "$"
    text += column_index_to_name(col)
    if row_abs:
        text += "$"
    text += str(row + 1)
    return text


class _RefToken:
    """One parsed cell or range reference inside a formula."""

    def __init__(self, match):
        groups = match.groupdict()
        self.start = match.start()
        self.end = match.end()
        self.sheet = (
            _split_sheet_prefix(groups["sheet"])
            if groups.get("sheet")
            else None
        )
        self.col_abs = bool(groups["col_abs"])
        self.row_abs = bool(groups["row_abs"])
        self.col = _column_to_index(groups["col"])
        self.row = int(groups["row"]) - 1
        self.is_range = groups["col2"] is not None
        if self.is_range:
            self.col2_abs = bool(groups["col2_abs"])
            self.row2_abs = bool(groups["row2_abs"])
            self.col2 = _column_to_index(groups["col2"])
            self.row2 = int(groups["row2"]) - 1
            end_sheet = (
                _split_sheet_prefix(groups["sheet2"])
                if groups.get("sheet2")
                else None
            )
            if end_sheet is not None and end_sheet != self.sheet:
                raise UnsupportedReferenceError(
                    "cross-sheet range %s.%s:%s.%s is outside the local "
                    "cell scope of this version"
                    % (
                        self.sheet,
                        index_to_address(self.row, self.col),
                        end_sheet,
                        index_to_address(self.row2, self.col2),
                    )
                )
        else:
            self.col2_abs = self.row2_abs = False
            self.col2 = self.col
            self.row2 = self.row

    def cells(self):
        for row in range(self.row, self.row2 + 1):
            for col in range(self.col, self.col2 + 1):
                yield (row, col)

    def source_label(self):
        head = index_to_address(self.row, self.col)
        if not self.is_range:
            return head
        return head + ":" + index_to_address(self.row2, self.col2)

    def anchoring_label(self):
        anchor = (
            ("$" if self.col_abs else "")
            + "C/"
            + ("$" if self.row_abs else "")
            + "R"
        )
        if self.is_range:
            anchor += (
                " -> ("
                + ("$" if self.col2_abs else "")
                + "C/"
                + ("$" if self.row2_abs else "")
                + "R)"
            )
        return anchor


def _enclosing_function(formula, token_start):
    """Name of the innermost function whose argument list holds a token."""
    depth = 0
    index = token_start - 1
    while index >= 0:
        char = formula[index]
        if char == ")":
            depth += 1
        elif char == "(":
            if depth == 0:
                head = formula[:index].rstrip()
                match = re.search(r"([A-Za-z_.][A-Za-z0-9_.]*)\s*$", head)
                return match.group(1).upper() if match else None
            depth -= 1
        index -= 1
    return None


def _blank_out_strings(formula):
    """Replace quoted string contents with spaces for structural scans."""

    def blank(char_stream):
        result = []
        in_string = False
        for char in char_stream:
            if char == '"':
                in_string = not in_string
                result.append(char)
            elif in_string:
                result.append(" ")
            else:
                result.append(char)
        return "".join(result)

    return blank(formula)


def _iter_refs(formula):
    """Yield reference tokens only outside double-quoted string literals."""
    normalized = _normalize_formula(formula)
    for match in _REF_RE.finditer(normalized):
        preceding_quote_count = normalized.count('"', 0, match.start())
        if preceding_quote_count % 2 == 1:
            continue
        yield match


class CellMap:
    """Validated point-to-point mapping of source cells to target slots."""

    def __init__(self, cell_mapping, sheet_renames, default_sheet):
        # (source_sheet, row, col) -> (target_sheet, row, col)
        self.points = {}
        self.sheet_renames = dict(sheet_renames or {})
        for source, target in cell_mapping.items():
            source_key = self.as_key(source, default_sheet)
            target_key = self.as_key(target, default_sheet)
            if source_key in self.points:
                raise MappingError(
                    "duplicate source cell in mapping: %s"
                    % self.label(source_key)
                )
            if target_key in self.points.values():
                raise MappingError(
                    "two source cells map onto %s" % self.label(target_key)
                )
            self.points[source_key] = target_key

    @staticmethod
    def as_key(value, default_sheet):
        if isinstance(value, str):
            return (default_sheet,) + address_to_index(value)
        sheet, address = value
        return (sheet,) + address_to_index(address)

    @staticmethod
    def label(key):
        sheet, row, col = key
        address = index_to_address(row, col)
        return address if sheet is None else "%s.%s" % (sheet, address)

    def rename(self, sheet_name):
        return self.sheet_renames.get(sheet_name, sheet_name)


class Slicer:
    """Publish a mapped slice of a workbook into a brand new ODS document."""

    def __init__(
        self,
        source_path,
        cell_mapping,
        extra_dependencies=None,
        blocking_externals=None,
        sheet_renames=None,
        default_sheet=None,
        report_sheet_name="Reference Audit",
    ):
        self.source_doc = ezodf.opendoc(source_path)
        sheet_names = list(self.source_doc.sheets.names())
        if not sheet_names:
            raise MappingError("source workbook contains no sheet")
        self.default_sheet = default_sheet or sheet_names[0]
        self.cell_map = CellMap(
            cell_mapping, sheet_renames, self.default_sheet
        )
        self.blocking_externals = self._normalize_refs(blocking_externals)
        self.report_sheet_name = report_sheet_name
        self.source_sheets = {
            sheet.name: sheet for sheet in self.source_doc.sheets
        }
        self._validate_sheet_names()
        # Cells copied in addition to the primary outputs, each with an
        # explicit target slot.
        self.plan = dict(self.cell_map.points)
        self._add_extra_dependencies(extra_dependencies)
        self._validate_source_cells()
        self.audit_rows = []
        self.blocked_rows = []
        self.style_ids = set()
        self.target_sheets = {}

    def _normalize_refs(self, values):
        result = set()
        for value in values or ():
            result.add(CellMap.as_key(value, self.default_sheet))
        return result

    def _add_extra_dependencies(self, extra_dependencies):
        for entry in extra_dependencies or ():
            if isinstance(entry, dict):
                for source, target in entry.items():
                    self._add_one_dependency(source, target)
            else:
                source_key = CellMap.as_key(entry, self.default_sheet)
                # An extra cell without an explicit slot keeps its original
                # coordinates on the (possibly renamed) target sheet.
                target_key = (
                    self.cell_map.rename(source_key[0]),
                    source_key[1],
                    source_key[2],
                )
                self._add_one_dependency(source_key, target_key, raw=False)

    def _add_one_dependency(self, source, target, raw=True):
        source_key = (
            CellMap.as_key(source, self.default_sheet) if raw else source
        )
        target_key = (
            CellMap.as_key(target, self.default_sheet) if raw else target
        )
        existing = self.plan.get(source_key)
        if existing is not None and existing != target_key:
            raise MappingError(
                "extra dependency %s targets two slots: %s and %s"
                % (
                    CellMap.label(source_key),
                    CellMap.label(existing),
                    CellMap.label(target_key),
                )
            )
        if target_key in self.plan.values() and existing != target_key:
            raise MappingError(
                "extra dependency lands on occupied slot %s"
                % CellMap.label(target_key)
            )
        self.plan[source_key] = target_key

    def _validate_sheet_names(self):
        known = set(self.source_sheets)
        referenced = {key[0] for key in self.cell_map.points}
        referenced |= {key[0] for key in self.blocking_externals}
        unknown = referenced - known
        if unknown:
            raise MappingError(
                "mapping references unknown sheet(s): %s"
                % ", ".join(sorted(unknown))
            )
        for old_name, new_name in self.cell_map.sheet_renames.items():
            if old_name not in known:
                raise MappingError(
                    "sheet rename refers to unknown sheet: %s" % old_name
                )
            if not new_name:
                raise MappingError(
                    "sheet %s cannot be renamed to an empty name" % old_name
                )

    def _validate_source_cells(self):
        for source_sheet_name, row, col in self.plan:
            sheet = self.source_sheets.get(source_sheet_name)
            if sheet is None:
                raise MappingError(
                    "unknown source sheet: %s" % source_sheet_name
                )
            if row >= sheet.nrows() or col >= sheet.ncols():
                raise MappingError(
                    "source cell %s is outside sheet %s"
                    % (
                        index_to_address(row, col),
                        source_sheet_name,
                    )
                )
            if sheet.get_cell((row, col)).covered:
                raise MappingError(
                    "source cell %s.%s is covered by a merged cell and "
                    "cannot be sliced on its own"
                    % (source_sheet_name, index_to_address(row, col))
                )

    def publish(self, target_path):
        target_doc = ezodf.newdoc(doctype="ods", filename=target_path)
        target_doc.backup = False
        self._build_target_sheets(target_doc)
        self._copy_cells(target_doc)
        self._append_audit_sheet(target_doc)
        target_doc.save()
        return Report(
            target_path=target_path,
            audit_rows=self.audit_rows,
            blocked_rows=self.blocked_rows,
        )

    def _build_target_sheets(self, target_doc):
        extents = {}
        for target_sheet, row, col in self.plan.values():
            bottom, right = extents.get(target_sheet, (0, 0))
            extents[target_sheet] = (
                max(bottom, row + 1),
                max(right, col + 1),
            )
        for sheet_name in sorted(extents):
            rows, cols = extents[sheet_name]
            sheet = ezodf.Sheet(sheet_name, size=(rows, cols))
            target_doc.sheets += sheet
            self.target_sheets[sheet_name] = sheet

    def _copy_cells(self, target_doc):
        automatic_styles = target_doc.content.automatic_styles.xmlnode
        for source_key, target_key in sorted(
            self.plan.items(), key=lambda item: item[1]
        ):
            source_sheet_name, row, col = source_key
            source_cell = self.source_sheets[source_sheet_name].get_cell(
                (row, col)
            )
            new_node = copy.deepcopy(source_cell.xmlnode)
            for attribute in _REPEAT_ATTRIBS:
                new_node.attrib.pop(attribute, None)
            if source_cell.formula is not None:
                audit_before = len(self.audit_rows)
                rewritten = self._rewrite_formula(
                    source_cell.formula, source_sheet_name, source_key
                )
                new_node.set(CN("table:formula"), rewritten)
                cached_value = self._cached_display(source_cell)
                for entry in self.audit_rows[audit_before:]:
                    entry["cached_value"] = cached_value
            target_sheet, target_row, target_col = target_key
            self.target_sheets[target_sheet].set_cell(
                (target_row, target_col),
                ezodf.Cell(xmlnode=new_node),
            )
            self._collect_styles(
                source_cell.xmlnode, automatic_styles
            )

    def _reject_unsupported_reference(self, formula, formula_source_key):
        location = CellMap.label(formula_source_key)
        if _EXTERNAL_RE.search(formula):
            raise UnsupportedReferenceError(
                "formula at %s uses an external file reference, which is "
                "outside the explicit local cell scope of this version"
                % location
            )
        normalized = _blank_out_strings(_normalize_formula(formula))
        if _WHOLE_COLUMN_RE.search(normalized) or _WHOLE_ROW_RE.search(
            normalized
        ):
            raise UnsupportedReferenceError(
                "formula at %s uses a whole-row or whole-column reference; "
                "only explicit cell and range references are supported"
                % location
            )

    def _rewrite_formula(self, formula, default_sheet, formula_source_key):
        self._reject_unsupported_reference(
            formula, formula_source_key
        )
        normalized = _normalize_formula(formula)
        pieces = []
        cursor = 0
        for match in _iter_refs(formula):
            pieces.append(normalized[cursor:match.start()])
            pieces.append(
                self._rewrite_token(
                    _RefToken(match),
                    normalized,
                    match.start(),
                    default_sheet,
                    formula_source_key,
                )
            )
            cursor = match.end()
        pieces.append(normalized[cursor:])
        return "".join(pieces)

    def _rewrite_token(
        self,
        token,
        formula,
        token_start,
        default_sheet,
        formula_source_key,
    ):
        source_sheet = (
            token.sheet if token.sheet is not None else default_sheet
        )
        function_name = _enclosing_function(formula, token_start)
        target_cells = self._map_token_cells(token, source_sheet)
        if target_cells is None:
            return self._keep_blocking_reference(token, source_sheet)

        formula_target_sheet = self.cell_map.rename(
            self.plan[formula_source_key][0]
        )
        if not token.is_range:
            target_sheet, target_row, target_col = target_cells[0]
            self.audit_rows.append(
                self._audit_entry(
                    formula_source_key,
                    source_sheet,
                    token.source_label(),
                    target_sheet,
                    index_to_address(target_row, target_col),
                    token.anchoring_label(),
                    "cell",
                )
            )
            return _format_ref(
                target_sheet
                if target_sheet != formula_target_sheet
                else None,
                token.col_abs,
                target_col,
                token.row_abs,
                target_row,
            )

        return self._rewrite_range(
            token,
            source_sheet,
            target_cells,
            function_name,
            formula_source_key,
            formula_target_sheet,
        )

    def _map_token_cells(self, token, source_sheet):
        mapped = []
        for row, col in token.cells():
            key = (source_sheet, row, col)
            target = self.plan.get(key)
            if target is not None:
                mapped.append(target)
                continue
            if key in self.blocking_externals:
                return None
            raise BlockingReferenceError(
                "formula references unpublished cell %s; declare it "
                "as an extra dependency or a blocking external"
                % CellMap.label(key)
            )
        return mapped

    def _keep_blocking_reference(self, token, source_sheet):
        target_sheet = self.cell_map.rename(source_sheet)
        label = token.source_label()
        self.blocked_rows.append(
            {
                "source_sheet": source_sheet,
                "source_ref": label,
                "target_sheet": target_sheet,
                "target_ref": label,
                "anchoring": token.anchoring_label(),
                "kind": "blocking-external",
                "cached_value": "",
            }
        )
        head = _format_ref(
            target_sheet,
            token.col_abs,
            token.col,
            token.row_abs,
            token.row,
        )
        if not token.is_range:
            return head
        tail = _format_ref(
            target_sheet,
            token.col2_abs,
            token.col2,
            token.row2_abs,
            token.row2,
        )
        return head + ":" + tail

    def _rewrite_range(
        self,
        token,
        source_sheet,
        target_cells,
        function_name,
        formula_source_key,
        formula_target_sheet,
    ):
        contiguous = self._as_contiguous_range(target_cells)
        if contiguous is not None:
            target_sheet, (top, left), (bottom, right) = contiguous
            target_label = (
                index_to_address(top, left)
                + ":"
                + index_to_address(bottom, right)
            )
            self.audit_rows.append(
                self._audit_entry(
                    formula_source_key,
                    source_sheet,
                    token.source_label(),
                    target_sheet,
                    target_label,
                    token.anchoring_label(),
                    "range",
                )
            )
            return self._format_range_ref(
                target_sheet,
                formula_target_sheet,
                token,
                left,
                top,
                right,
                bottom,
            )

        if function_name not in _SET_CAPABLE_FUNCTIONS:
            target = function_name or "the bare range operator"
            raise FragmentedRangeError(
                "%s requires a continuous range, but %s.%s maps "
                "to %d disconnected target cells; this slice cannot be "
                "published without pulling in unrelated cells"
                % (
                    target,
                    source_sheet,
                    token.source_label(),
                    len(target_cells),
                )
            )

        # Set-capable functions survive fragmentation as an explicit union.
        # Every mapped source cell is included and no foreign cell is
        # interpolated.
        parts = []
        target_labels = []
        for target_sheet, target_row, target_col in target_cells:
            target_labels.append(
                index_to_address(target_row, target_col)
            )
            parts.append(
                _format_ref(
                    target_sheet
                    if target_sheet != formula_target_sheet
                    else None,
                    token.col_abs,
                    target_col,
                    token.row_abs,
                    target_row,
                )
            )
        self.audit_rows.append(
            self._audit_entry(
                formula_source_key,
                source_sheet,
                token.source_label(),
                target_cells[0][0],
                "~".join(target_labels),
                token.anchoring_label(),
                "fragmented-union",
            )
        )
        return "(" + "~".join(parts) + ")"

    @staticmethod
    def _format_range_ref(
        target_sheet,
        formula_target_sheet,
        token,
        left,
        top,
        right,
        bottom,
    ):
        sheet_name = (
            target_sheet
            if target_sheet != formula_target_sheet
            else None
        )
        head = _format_ref(
            sheet_name, token.col_abs, left, token.row_abs, top
        )
        tail = _format_ref(
            None, token.col2_abs, right, token.row2_abs, bottom
        )
        return head + ":" + tail

    @staticmethod
    def _as_contiguous_range(target_cells):
        sheets = {item[0] for item in target_cells}
        if len(sheets) != 1:
            return None
        sheet_name = sheets.pop()
        rows = sorted({item[1] for item in target_cells})
        cols = sorted({item[2] for item in target_cells})
        expected = {
            (sheet_name, row, col)
            for row in range(rows[0], rows[-1] + 1)
            for col in range(cols[0], cols[-1] + 1)
        }
        if expected != set(target_cells):
            return None
        return sheet_name, (rows[0], cols[0]), (rows[-1], cols[-1])

    @staticmethod
    def _cached_display(cell):
        display = cell.plaintext()
        if display:
            return display
        value = cell.value
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    @staticmethod
    def _audit_entry(
        formula_source_key,
        source_sheet,
        source_ref,
        target_sheet,
        target_ref,
        anchoring,
        kind,
    ):
        return {
            "formula_sheet": formula_source_key[0],
            "formula_cell": index_to_address(
                formula_source_key[1], formula_source_key[2]
            ),
            "source_sheet": source_sheet,
            "source_ref": source_ref,
            "target_sheet": target_sheet,
            "target_ref": target_ref,
            "anchoring": anchoring,
            "kind": kind,
            "cached_value": "",
        }

    def _collect_styles(self, source_cell_node, target_automatic_styles):
        style_name = source_cell_node.get(CN("table:style-name"))
        if not style_name or style_name in self.style_ids:
            return
        self.style_ids.add(style_name)
        for style_root in (
            self.source_doc.content.automatic_styles.xmlnode,
            self.source_doc.styles.styles.xmlnode,
        ):
            self._copy_style_tree(
                style_root, target_automatic_styles, style_name, set()
            )

    def _copy_style_tree(
        self, source_root, target_root, style_name, seen
    ):
        if style_name in seen:
            return
        seen.add(style_name)
        for node in source_root:
            if node.tag not in _STYLE_TAGS:
                continue
            if node.get(CN("style:name")) != style_name:
                continue
            target_root.append(copy.deepcopy(node))
            data_name = node.get(CN("style:data-style-name"))
            if data_name:
                self._copy_style_tree(
                    source_root, target_root, data_name, seen
                )
            return

    def _append_audit_sheet(self, target_doc):
        rows = [
            [
                "Formula Sheet",
                "Formula Cell",
                "Source Sheet",
                "Source Reference",
                "Target Sheet",
                "Target Reference",
                "Anchoring",
                "Kind",
                "Cached Value",
            ]
        ]
        for row in self.audit_rows:
            rows.append(
                [
                    row["formula_sheet"],
                    row["formula_cell"],
                    row["source_sheet"],
                    row["source_ref"],
                    row["target_sheet"],
                    row["target_ref"],
                    row["anchoring"],
                    row["kind"],
                    row["cached_value"],
                ]
            )
        for row in self.blocked_rows:
            rows.append(
                [
                    "",
                    "",
                    row["source_sheet"],
                    row["source_ref"],
                    row["target_sheet"],
                    row["target_ref"],
                    row["anchoring"],
                    row["kind"],
                    row["cached_value"],
                ]
            )
        sheet = ezodf.Sheet(
            self.report_sheet_name, size=(len(rows), 9)
        )
        target_doc.sheets += sheet
        for row_index, values in enumerate(rows):
            for col_index, value in enumerate(values):
                sheet[row_index, col_index].set_value(value)


class Report:
    """Receipt describing a published slice and its rewritten references."""

    def __init__(self, target_path, audit_rows, blocked_rows):
        self.target_path = target_path
        self.audit_rows = list(audit_rows)
        self.blocked_rows = list(blocked_rows)

    def write_csv(self, csv_path):
        fieldnames = [
            "formula_sheet",
            "formula_cell",
            "source_sheet",
            "source_ref",
            "target_sheet",
            "target_ref",
            "anchoring",
            "kind",
            "cached_value",
        ]
        with open(csv_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in self.audit_rows + self.blocked_rows:
                writer.writerow(row)


def slice_workbook(
    source_path,
    target_path,
    cell_mapping,
    extra_dependencies=None,
    blocking_externals=None,
    sheet_renames=None,
    default_sheet=None,
    audit_csv_path=None,
):
    """Convenience wrapper around :class:`Slicer`."""
    slicer = Slicer(
        source_path,
        cell_mapping,
        extra_dependencies=extra_dependencies,
        blocking_externals=blocking_externals,
        sheet_renames=sheet_renames,
        default_sheet=default_sheet,
    )
    report = slicer.publish(target_path)
    if audit_csv_path is not None:
        report.write_csv(audit_csv_path)
    return report
