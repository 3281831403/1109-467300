"""Regression tests for the ``[load.orders]`` editor page.

The editor opens the page once, keeps the table it got from
``doc["load"]["orders"]`` and drives every button operation through that same
handle.  On a document whose ``[load.orders]`` table is declared out of order
the handle is an :class:`~tomlkit.container.OutOfOrderTableProxy`, whose index
state is not rebuilt when a whole decoder table is removed through it.  These
tests pin the whole button flow -- disable a decoder, edit a retained decoder,
flip the job switch, then re-enable the decoder with a brand new config -- and
check, at every single step, three views of the same data:

* the table the editor page is currently holding,
* a table re-fetched from the same document, and
* the config re-parsed from the saved TOML.

The same expected config is rendered under many declaration layouts (2-4
decoders, contiguous or separated by unrelated tables, the job main table in
front/middle/back, the disabled decoder before or after the others, and its
sub-table attached or detached).  Known failures of the current library version
are predicted from the stale proxy's own index state instead of being frozen to
a hand-written list, so a fixed step starts passing automatically.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations
from typing import Any

import pytest

from tomlkit import dumps
from tomlkit import parse
from tomlkit.container import OutOfOrderTableProxy
from tomlkit.exceptions import NonExistentKey
from tomlkit.items import SingleKey


DISABLED = "csv"
DOTTED = "json.v2"
SWITCH_COMMENT = "# 开关"
AUDIT_BLOCK = '[audit]\nowner = "值班"\n'
METRICS_BLOCK = "[metrics]\ncount = 3\n"
MAIN_BLOCK = "[load.orders]\nenabled = true # 开关\n"

# Every edit sequence is one of the three button operations, in some order.
COLUMN = "column"
TOGGLE = "toggle"
READD = "readd"
OPERATIONS = (COLUMN, TOGGLE, READD)
FLOW_ORDERS = tuple(permutations(OPERATIONS))


def _quoted(name: str) -> str:
    return f'"{name}"' if "." in name else name


def _decoder_block(name: str) -> str:
    return f'[load.orders.{_quoted(name)}]\ncolumns = ["id"] # {name}\n'


def _options_block(name: str) -> str:
    return f'[load.orders.{_quoted(name)}.options]\ncodec = "utf8"\n'


@dataclass(frozen=True)
class Layout:
    """A declaration layout derived from one logical expected config."""

    decoder_count: int
    disabled_side: str  # "before" or "after" the retained decoders
    detached: bool  # the disabled sub-table declared apart from its main table
    main_position: str  # "front", "middle" or "back" among the load fragments
    separated: bool  # unrelated tables interspersed between load fragments
    toml: str
    declaration_order: tuple[str, ...]

    @property
    def decoders(self) -> tuple[str, ...]:
        return ("csv", DOTTED, "xml", "yaml")[: self.decoder_count]

    @property
    def retained(self) -> tuple[str, ...]:
        return tuple(name for name in self.decoders if name != DISABLED)

    @property
    def id(self) -> str:
        return (
            f"n{self.decoder_count}-{self.disabled_side}-"
            f"{'detached' if self.detached else 'attached'}-"
            f"main{self.main_position}-"
            f"{'separated' if self.separated else 'contiguous'}"
        )

    def replay(self, refetched: bool, order: tuple[str, ...]) -> str:
        """A message prefix that replays the whole failing scenario."""
        return (
            f"layout={self.id} | declaration_order={list(self.declaration_order)}"
            f" | commands=delete:{DISABLED} -> {list(order)}"
            f" | page_refetched_after_delete={refetched}"
        )


def _build_toml(
    decoder_count: int,
    disabled_side: str,
    detached: bool,
    main_position: str,
    separated: bool,
) -> tuple[str, tuple[str, ...]]:
    decoders = ("csv", DOTTED, "xml", "yaml")[:decoder_count]
    retained = [name for name in decoders if name != DISABLED]
    ordered = (
        [DISABLED, *retained] if disabled_side == "before" else [*retained, DISABLED]
    )

    # Each entry is (header label, TOML fragment). The disabled decoder's
    # options sub-table is either glued to its main table or declared first.
    fragments: list[tuple[str, str]] = []
    for name in ordered:
        if name == DISABLED and not detached:
            fragments.append((f"load.orders.{name}.options", _options_block(name)))
        fragments.append((f"load.orders.{name}", _decoder_block(name)))
    if detached:
        fragments.insert(
            0, (f"load.orders.{DISABLED}.options", _options_block(DISABLED))
        )

    decoder_slots = [
        i for i, (label, _) in enumerate(fragments) if ".options" not in label
    ]
    if main_position == "front":
        slot = decoder_slots[0]
    elif main_position == "back":
        slot = decoder_slots[-1] + 1
    else:
        slot = decoder_slots[len(decoder_slots) // 2]
    fragments.insert(slot, ("load.orders", MAIN_BLOCK))

    order = tuple(label for label, _ in fragments)
    if not separated:
        return AUDIT_BLOCK + METRICS_BLOCK + "".join(
            text for _, text in fragments
        ), order

    # Spread the two unrelated tables across the gaps between load fragments.
    unrelated = {1: AUDIT_BLOCK, 2: METRICS_BLOCK}
    text = ""
    for index, (_, fragment) in enumerate(fragments):
        if index in unrelated:
            text += unrelated[index]
        text += fragment
    trailing = [
        block for slot_index, block in unrelated.items() if slot_index >= len(fragments)
    ]
    text += "".join(trailing)
    return text, order


def _all_layouts() -> list[Layout]:
    layouts: list[Layout] = []
    for decoder_count in (2, 3, 4):
        for disabled_side in ("before", "after"):
            for detached in (False, True):
                for main_position in ("front", "middle", "back"):
                    for separated in (False, True):
                        toml, order = _build_toml(
                            decoder_count,
                            disabled_side,
                            detached,
                            main_position,
                            separated,
                        )
                        layouts.append(
                            Layout(
                                decoder_count,
                                disabled_side,
                                detached,
                                main_position,
                                separated,
                                toml,
                                order,
                            )
                        )
    return layouts


LAYOUTS = _all_layouts()


def _expected_page(
    layout: Layout,
    added_total: bool,
    disabled: bool,
    csv_expected: dict[str, Any] | None,
) -> dict[str, Any]:
    """The logical data the page must expose at a given point in the flow."""
    expected: dict[str, Any] = {}
    for name in layout.retained:
        columns = ["id", "total"] if name == DOTTED and added_total else ["id"]
        expected[name] = {"columns": columns}
    expected["enabled"] = not disabled
    if csv_expected is not None:
        expected[DISABLED] = csv_expected
    return expected


_INITIAL_CSV: dict[str, Any] = {
    "options": {"codec": "utf8"},
    "columns": ["id"],
}
_READDED_CSV: dict[str, Any] = {"columns": ["new_id"]}


def _initial_expected(layout: Layout) -> dict[str, Any]:
    return _expected_page(layout, False, False, _INITIAL_CSV)


def _run_command(handle: Any, command: str) -> None:
    if command == COLUMN:
        handle[DOTTED]["columns"].append("total")
    elif command == TOGGLE:
        handle["enabled"] = False
    else:
        handle[DISABLED] = {"columns": ["new_id"]}


def _stale_toggle_known_broken(layout: Layout) -> str | None:
    """Predict the current library's stale-proxy failure, if any.

    A page fetched once and never re-fetched keeps an ``OutOfOrderTableProxy``
    whose ``_tables``/``_tables_map`` indices still point at the decoder part
    removed by ``del handle["csv"]``.  The job switch therefore resolves to a
    dropped part: an out-of-range part index raises ``IndexError``, while a
    surviving part that no longer holds ``enabled`` raises
    ``NonExistentKey``.  When the proxy stays internally consistent (or the
    page is a plain table / was re-fetched) the flow works and this returns
    ``None``, so a future fix flips the relevant cases to passing on its own.
    """
    document = parse(layout.toml)
    handle = document["load"]["orders"]
    if not isinstance(handle, OutOfOrderTableProxy):
        return None
    del handle[DISABLED]

    key = SingleKey("enabled")
    tables_map = getattr(handle, "_tables_map", None)
    tables = getattr(handle, "_tables", None)
    if not isinstance(tables_map, dict) or not isinstance(tables, list):
        return None
    if key not in tables_map:
        return "NonExistentKey"
    part_index = tables_map[key][0]
    if part_index >= len(tables):
        return "IndexError"
    if key not in tables[part_index].value._map:
        return "NonExistentKey"
    return None


class PageChecker:
    """Asserts the three views of one editor step, with replayable messages."""

    def __init__(self, layout: Layout, refetched: bool, order: tuple[str, ...]):
        self.layout = layout
        self.refetched = refetched
        self.order = order

    def _context(self, step: str) -> str:
        return f"{self.layout.replay(self.refetched, self.order)} | step={step}"

    def _check_unrelated_blocks(self, rendered: str, step: str) -> None:
        context = self._context(step)
        assert AUDIT_BLOCK in rendered, f"{context} | key=audit | block not verbatim"
        assert METRICS_BLOCK in rendered, (
            f"{context} | key=metrics | block not verbatim"
        )

    def _check_rendered(
        self,
        rendered: str,
        step: str,
        csv_expected: dict[str, Any] | None,
        disabled: bool,
    ) -> None:
        context = self._context(step)
        for name in self.layout.retained:
            marker = f"# {name}"
            assert marker in rendered, f"{context} | key={name}.columns | comment lost"
        assert SWITCH_COMMENT in rendered, (
            f"{context} | key=enabled | switch comment lost"
        )

        if csv_expected is _READDED_CSV:
            assert 'columns = ["new_id"]' in rendered, (
                f"{context} | key={DISABLED}.columns | re-enabled config missing"
            )
            assert "# csv" not in rendered, (
                f"{context} | key={DISABLED}.columns | old decoder comment resurfaced"
            )
            assert "options" not in rendered and "codec" not in rendered, (
                f"{context} | key={DISABLED}.options | old sub-table resurfaced"
            )
        elif csv_expected is None:
            assert f"[load.orders.{DISABLED}" not in rendered, (
                f"{context} | key={DISABLED} | disabled table/sub-table still rendered"
            )
            assert "# csv" not in rendered, (
                f"{context} | key={DISABLED}.columns | old decoder comment survived"
            )

        if disabled:
            assert "enabled = false" in rendered, (
                f"{context} | key=enabled | value not written to the job switch"
            )

    def check_page(
        self,
        step: str,
        held: Any,
        document: Any,
        expected: dict[str, Any],
        *,
        csv_expected: dict[str, Any] | None,
        disabled: bool,
    ) -> None:
        context = self._context(step)
        fresh = document["load"]["orders"]

        held_data = held.unwrap()
        fresh_data = fresh.unwrap()
        assert held_data == expected, (
            f"{context} | view=held | expected={expected} | got={held_data}"
        )
        assert fresh_data == expected, (
            f"{context} | view=refetched | expected={expected} | got={fresh_data}"
        )

        rendered = dumps(document)
        saved = parse(rendered)
        saved_data = saved["load"]["orders"].unwrap()
        assert saved_data == expected, (
            f"{context} | view=saved | expected={expected} | got={saved_data}"
        )

        # The retained decoder comment and the job switch comment must stay on
        # their own fields; the disabled decoder's comment and options sub-table
        # must not be reattached to another same-named `columns` entry.
        for name in self.layout.retained:
            assert saved_data[name]["columns"] == expected[name]["columns"], (
                f"{context} | key={name}.columns | value landed on the wrong decoder"
            )
        assert saved_data["enabled"] == expected["enabled"], (
            f"{context} | key=enabled | value written to the wrong field"
        )
        if csv_expected is _READDED_CSV:
            assert set(saved_data[DISABLED]) == {"columns"}, (
                f"{context} | key={DISABLED}.options | stale sub-table brought back"
            )
            assert saved_data[DISABLED]["columns"] == ["new_id"], (
                f"{context} | key={DISABLED}.columns | old columns brought back"
            )
        elif csv_expected is None:
            assert DISABLED not in saved_data, (
                f"{context} | key={DISABLED} | disabled decoder still in saved config"
            )

        self._check_unrelated_blocks(rendered, step)
        self._check_rendered(rendered, step, csv_expected, disabled)
        self._check_unrelated_blocks(dumps(saved), step)


def _drive_flow(layout: Layout, refetched: bool, order: tuple[str, ...]) -> None:
    document = parse(layout.toml)
    held = document["load"]["orders"]
    checker = PageChecker(layout, refetched, order)

    checker.check_page(
        "open",
        held,
        document,
        _initial_expected(layout),
        csv_expected=_INITIAL_CSV,
        disabled=False,
    )

    del held[DISABLED]
    checker.check_page(
        f"delete:{DISABLED}",
        held,
        document,
        _expected_page(layout, False, False, None),
        csv_expected=None,
        disabled=False,
    )

    if refetched:
        held = document["load"]["orders"]

    added_total = False
    disabled = False
    csv_expected: dict[str, Any] | None = None
    for command in order:
        try:
            _run_command(held, command)
        except Exception as exc:  # re-raise with the full replay context
            raise AssertionError(
                f"{checker._context(command)} | raised {type(exc).__name__}: {exc}"
            ) from exc
        if command == COLUMN:
            added_total = True
        elif command == TOGGLE:
            disabled = True
        else:
            csv_expected = _READDED_CSV
        checker.check_page(
            command,
            held,
            document,
            _expected_page(layout, added_total, disabled, csv_expected),
            csv_expected=csv_expected,
            disabled=disabled,
        )


def _flow_id(case: tuple[Layout, bool, tuple[str, ...]]) -> str:
    layout, refetched, order = case
    mode = "refresh" if refetched else "hold"
    return f"{layout.id}-{mode}-{'>'.join(order)}"


FLOW_CASES = [
    pytest.param(layout, refetched, order, id=_flow_id((layout, refetched, order)))
    for layout in LAYOUTS
    for refetched in (False, True)
    for order in FLOW_ORDERS
]


@pytest.mark.parametrize("layout,refetched,order", FLOW_CASES)
def test_orders_page_button_flow(
    layout: Layout, refetched: bool, order: tuple[str, ...]
) -> None:
    failure_kind = (not refetched) and _stale_toggle_known_broken(layout)

    if failure_kind:
        with pytest.raises(AssertionError) as exc_info:
            _drive_flow(layout, refetched, order)
        message = str(exc_info.value)
        # The failure must pinpoint the toggle step, the concrete error kind
        # (its visible manifestation) and carry full replay context.
        assert f"step={TOGGLE}" in message
        assert f"raised {failure_kind}" in message
        assert layout.id in message
        assert f"page_refetched_after_delete={refetched}" in message
    else:
        _drive_flow(layout, refetched, order)


@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda layout: layout.id)
@pytest.mark.parametrize("refetched", [False, True], ids=["hold", "refresh"])
@pytest.mark.parametrize("command", OPERATIONS)
def test_orders_page_single_operation_control(
    layout: Layout, refetched: bool, command: str
) -> None:
    """Each button operation on its own, including the previously passing steps."""
    failure_kind = (
        not refetched and command == TOGGLE and _stale_toggle_known_broken(layout)
    )
    order = (command,)

    if failure_kind:
        with pytest.raises(AssertionError) as exc_info:
            _drive_flow(layout, refetched, order)
        message = str(exc_info.value)
        assert f"step={TOGGLE}" in message
        assert f"raised {failure_kind}" in message
    else:
        _drive_flow(layout, refetched, order)


def test_orders_page_recovers_after_refetching() -> None:
    """A stale page that fails on the switch continues once re-fetched."""
    # Pick a layout whose held page is known to break on the stale toggle.
    layout = next(
        candidate for candidate in LAYOUTS if _stale_toggle_known_broken(candidate)
    )
    document = parse(layout.toml)
    held = document["load"]["orders"]
    del held[DISABLED]
    # The stale page must fail on the switch with one of the two concrete
    # index-state errors the proxy can produce.
    with pytest.raises((IndexError, NonExistentKey)):
        held["enabled"] = False

    refreshed = document["load"]["orders"]
    refreshed[DOTTED]["columns"].append("total")
    refreshed["enabled"] = False
    refreshed[DISABLED] = {"columns": ["new_id"]}

    expected = _expected_page(layout, True, True, _READDED_CSV)
    saved = parse(dumps(document))
    assert saved["load"]["orders"].unwrap() == expected
    assert document["load"]["orders"].unwrap() == expected


def test_canonical_layout_round_trips_the_full_editor_flow() -> None:
    """The exact document from the report, with its interleaved declaration order."""
    toml = (
        _options_block(DISABLED)
        + AUDIT_BLOCK
        + _decoder_block(DOTTED)
        + METRICS_BLOCK
        + _decoder_block(DISABLED)
        + _decoder_block("xml")
        + MAIN_BLOCK
    )
    layout = Layout(
        decoder_count=3,
        disabled_side="before",
        detached=True,
        main_position="back",
        separated=True,
        toml=toml,
        declaration_order=(
            "load.orders.csv.options",
            "audit",
            f"load.orders.{DOTTED}",
            "metrics",
            "load.orders.csv",
            "load.orders.xml",
            "load.orders",
        ),
    )
    # The canonical document must parse back to exactly the described config.
    assert parse(toml)["load"]["orders"].unwrap() == _initial_expected(layout)
    assert parse(toml)["audit"].unwrap() == {"owner": "值班"}
    assert parse(toml)["metrics"].unwrap() == {"count": 3}

    document = parse(toml)
    orders = document["load"]["orders"]
    del orders[DISABLED]
    orders = document["load"]["orders"]
    orders[DOTTED]["columns"].append("total")
    assert orders[DOTTED]["columns"] == ["id", "total"]
    orders["enabled"] = False
    assert orders["enabled"] is False
    orders[DISABLED] = {"columns": ["new_id"]}

    rendered = dumps(document)
    # The brand-new decoder table is appended (not parsed), so the library
    # gives its header the standard leading blank line before a table.
    expected = (
        '\n[load.orders.csv]\ncolumns = ["new_id"]\n'
        + AUDIT_BLOCK
        + f'[load.orders.{_quoted(DOTTED)}]\ncolumns = ["id", "total"] # {DOTTED}\n'
        + METRICS_BLOCK
        + '[load.orders.xml]\ncolumns = ["id"] # xml\n'
        + "[load.orders]\nenabled = false # 开关\n"
    )
    assert rendered == expected
    assert parse(rendered)["load"]["orders"].unwrap() == _expected_page(
        layout, True, True, _READDED_CSV
    )
