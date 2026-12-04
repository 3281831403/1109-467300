"""Tests for versioned, transactional lazy include expansion.

These tests model a collector machine that parses a main document with
``autoload=False`` (so child files stay unread :class:`.Data` placeholders) and
expands the lazy graph later against one pinned directory version via
:meth:`Constructor.expand`.

A local file stand-in (:class:`StandinLocalFileSystem`) reads real files but can
replace an included file after its first reference has been consumed, so a
single expansion observes two revisions and must fail atomically.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from textwrap import dedent
from typing import Any

import fsspec  # type: ignore[import-untyped]
import pytest
import yaml

from yaml_include import (
    Constructor,
    Data,
    IncludeCycleError,
    IncludeSnapshotError,
    expand,
)

YAML_INCLUDE_TAG = "!inc"


def make_loader(ctor: Constructor) -> type[yaml.SafeLoader]:
    """Build an isolated SafeLoader subclass with the !inc constructor."""

    class SnapshotLoader(yaml.SafeLoader):
        pass

    yaml.add_constructor(YAML_INCLUDE_TAG, ctor, SnapshotLoader)
    return SnapshotLoader


class StandinLocalFileSystem:
    """Local-fs stand-in that swaps a file's revision during one expansion.

    It delegates real reads to the local file-system. A watched file is swapped
    once, either:

    * ``swap_on="close"``: right after its first open context closes (the
      post-read re-check detects it);
    * ``swap_on="second_reference"``: at the first revision query of the second
      include site, after the first read's pin check and re-check have passed
      (the cached-document re-check at that site detects it; the file is opened
      only once).
    """

    def __init__(self, swap_on: str = "close") -> None:
        self._local = fsspec.filesystem("file")
        self.revisions: dict[str, str] = {}
        self.open_counts: dict[str, int] = defaultdict(int)
        self.check_counts: dict[str, int] = defaultdict(int)
        self.swap_on = swap_on
        self._watched: dict[str, Any] = {}
        self._swapped: set[str] = set()

    def watch(self, path: str, revision: str, swap: Any) -> None:
        self.revisions[path] = revision
        self._watched[path] = swap

    def revision_of(self, fs: Any, path: str) -> str:
        self.check_counts[path] += 1
        # The first read performs two queries (pin + re-check); the third query
        # is the cached-document check at another include site.
        if (
            self.swap_on == "second_reference"
            and path in self._watched
            and path not in self._swapped
            and self.check_counts[path] == 3
        ):
            self._swapped.add(path)
            self._watched[path]()
        return self.revisions[path]

    def info(self, path: str, *args: Any, **kwargs: Any) -> Any:
        return self._local.info(path, *args, **kwargs)

    def glob(self, path: str, *args: Any, **kwargs: Any) -> Any:
        return self._local.glob(path, *args, **kwargs)

    def open(self, path: str, *args: Any, **kwargs: Any) -> "_SwapOnClose":
        return _SwapOnClose(self, path, self._local.open(path, *args, **kwargs))

    def _on_close(self, path: str) -> None:
        self.open_counts[path] += 1
        if self.swap_on == "close" and path in self._watched and path not in self._swapped:
            self._swapped.add(path)
            self._watched[path]()


class _SwapOnClose:
    def __init__(self, fs: StandinLocalFileSystem, path: str, raw: Any) -> None:
        self._fs = fs
        self._path = path
        self._raw = raw

    def __enter__(self) -> Any:
        return self._raw.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        result = self._raw.__exit__(exc_type, exc, tb)
        self._fs._on_close(self._path)
        return result


MAIN_YAML = dedent(
    """
    west: &shared
      name: west-machine
      profile: !inc child/child.yaml
    west_backup: *shared
    self:
      points_to: *shared
    east:
      detail: !inc child/child.yaml
    """
).strip()

CHILD_V1 = dedent(
    """
    revision: r1
    grand: !inc child/grand.yaml
    """
).strip()

GRAND_V1 = "kind: old-grand\nvalue: 1\n"

CHILD_V2 = dedent(
    """
    revision: r2
    grand: !inc child/grand.yaml
    """
).strip()

GRAND_V2 = "kind: new-grand\nvalue: 2\n"


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    (tmp_path / "main.yaml").write_text(MAIN_YAML)
    (child_dir / "child.yaml").write_text(CHILD_V1)
    (child_dir / "grand.yaml").write_text(GRAND_V1)
    return tmp_path


def _lazy_graph(ctor: Constructor, text: str) -> tuple[Any, type[yaml.SafeLoader]]:
    loader = make_loader(ctor)
    return yaml.load(text, loader), loader


def _make_swap(config_dir: Path, fs: StandinLocalFileSystem) -> Any:
    child = config_dir / "child" / "child.yaml"
    grand = config_dir / "child" / "grand.yaml"

    def swap() -> None:
        child.write_text(CHILD_V2)
        grand.write_text(GRAND_V2)
        fs.revisions[str(child)] = "r2"
        fs.revisions[str(grand)] = "r2"

    return swap


def test_lazy_graph_keeps_placeholders_and_anchors(config_dir: Path) -> None:
    """autoload=False never opens children; anchors stay shared in memory."""
    ctor = Constructor(base_dir=str(config_dir), autoload=False)
    lazy, _ = _lazy_graph(ctor, MAIN_YAML)

    assert isinstance(lazy["west"]["profile"], Data)
    assert isinstance(lazy["east"]["detail"], Data)
    # YAML anchor sharing is an in-memory identity, not a file include.
    assert lazy["west"] is lazy["west_backup"]
    assert lazy["self"]["points_to"] is lazy["west"]


def test_successful_expansion_pins_one_version(config_dir: Path) -> None:
    fs = StandinLocalFileSystem()
    child = str(config_dir / "child" / "child.yaml")
    grand = str(config_dir / "child" / "grand.yaml")
    fs.revisions = {child: "r1", grand: "r1"}
    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    lazy, loader = _lazy_graph(ctor, MAIN_YAML)

    expanded = ctor.expand(lazy, loader, source="main.yaml")

    assert expanded["west"]["profile"]["revision"] == "r1"
    assert expanded["east"]["detail"]["revision"] == "r1"
    assert expanded["west"]["profile"]["grand"] == {"kind": "old-grand", "value": 1}
    # The child file is parsed once and deep-copied per include site.
    assert fs.open_counts[child] == 1
    # The two west entries still point at one shared graph (anchor preserved).
    assert expanded["west"] is expanded["west_backup"]
    assert expanded["self"]["points_to"] is expanded["west"]
    # east is an independent include site with its own editable sub-graph.
    assert expanded["east"]["detail"] is not expanded["west"]["profile"]
    expanded["east"]["detail"]["revision"] = "locally-edited"
    assert expanded["west"]["profile"]["revision"] == "r1"
    # The original lazy graph is untouched.
    assert isinstance(lazy["west"]["profile"], Data)
    assert isinstance(lazy["east"]["detail"], Data)


def test_swap_after_first_read_fails_atomically(config_dir: Path) -> None:
    """A swap right after the first child read is caught by the post-read re-check."""
    fs = StandinLocalFileSystem(swap_on="close")
    child = config_dir / "child" / "child.yaml"
    grand = config_dir / "child" / "grand.yaml"
    fs.watch(str(child), "r1", _make_swap(config_dir, fs))
    fs.revisions[str(grand)] = "r1"

    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    lazy, loader = _lazy_graph(ctor, MAIN_YAML)

    with pytest.raises(IncludeSnapshotError) as exc_info:
        ctor.expand(lazy, loader, source="main.yaml")
    error = exc_info.value

    assert error.path == str(child)
    assert error.expected_revision == "r1"
    assert error.actual_revision == "r2"
    # The error still carries the include chain starting at the main document.
    assert [Path(p).name for p in error.include_chain] == ["main.yaml"]
    _assert_lazy_graph_intact(lazy)


def test_swap_after_solo_read_rejects_stale_mix(config_dir: Path) -> None:
    """With one include site, only the post-read re-check can stop a stale mix.

    The r1 child is read into memory and replaced on close; without the
    post-read re-check the expansion would silently keep r1 child content while
    the grandchild is then read from the new revision.
    """
    fs = StandinLocalFileSystem(swap_on="close")
    child = config_dir / "child" / "child.yaml"
    grand = config_dir / "child" / "grand.yaml"
    fs.watch(str(child), "r1", _make_swap(config_dir, fs))
    fs.revisions[str(grand)] = "r1"

    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    solo = "only:\n  profile: !inc child/child.yaml\n"
    lazy, loader = _lazy_graph(ctor, solo)

    with pytest.raises(IncludeSnapshotError) as exc_info:
        ctor.expand(lazy, loader, source="main.yaml")
    assert exc_info.value.path == str(child)
    assert isinstance(lazy["only"]["profile"], Data)


def test_swap_before_second_reference_fails_atomically(config_dir: Path) -> None:
    """A swap before the second include is caught at the cached-document check."""
    fs = StandinLocalFileSystem(swap_on="second_reference")
    child = config_dir / "child" / "child.yaml"
    grand = config_dir / "child" / "grand.yaml"
    fs.watch(str(child), "r1", _make_swap(config_dir, fs))
    fs.revisions[str(grand)] = "r1"

    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    lazy, loader = _lazy_graph(ctor, MAIN_YAML)

    with pytest.raises(IncludeSnapshotError) as exc_info:
        ctor.expand(lazy, loader, source="main.yaml")
    error = exc_info.value

    assert error.path == str(child)
    assert error.expected_revision == "r1"
    assert error.actual_revision == "r2"
    # The chain reaches the failing file through the main document.
    assert [Path(p).name for p in error.include_chain] == ["main.yaml"]
    # The first read had already completed and cached the document, so the
    # second include never re-opens the child file.
    assert fs.open_counts[str(child)] == 1
    _assert_lazy_graph_intact(lazy)


def test_retry_after_failure_uses_new_version(config_dir: Path) -> None:
    """The same unexpanded main document expands again at the new version."""
    fs = StandinLocalFileSystem(swap_on="close")
    child = config_dir / "child" / "child.yaml"
    fs.watch(str(child), "r1", _make_swap(config_dir, fs))
    fs.revisions[str(config_dir / "child" / "grand.yaml")] = "r1"
    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    lazy, loader = _lazy_graph(ctor, MAIN_YAML)

    with pytest.raises(IncludeSnapshotError):
        ctor.expand(lazy, loader, source="main.yaml")

    expanded = ctor.expand(lazy, loader, source="main.yaml")
    assert expanded["west"]["profile"]["revision"] == "r2"
    assert expanded["east"]["detail"]["revision"] == "r2"
    assert expanded["west"]["profile"]["grand"] == {"kind": "new-grand", "value": 2}
    assert expanded["west"] is expanded["west_backup"]
    assert expanded["self"]["points_to"] is expanded["west"]
    assert expanded["east"]["detail"] is not expanded["west"]["profile"]
    _assert_lazy_graph_intact(lazy)


def test_file_include_cycle_is_distinct_from_anchor_cycle(config_dir: Path) -> None:
    """An alias path of child pointing back at the main doc is a real file cycle."""
    fs = StandinLocalFileSystem()
    loopback = config_dir / "child" / "loopback.yaml"
    main_doc = config_dir / "main.yaml"
    cycle_entry = "entry: !inc child/loopback.yaml\n"
    main_doc.write_text(cycle_entry)
    loopback.write_text("back: !inc main.yaml\n")
    for path in (loopback, main_doc):
        fs.revisions[str(path)] = "r1"

    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    lazy, loader = _lazy_graph(ctor, cycle_entry)

    with pytest.raises(IncludeCycleError) as exc_info:
        ctor.expand(lazy, loader, source="main.yaml")
    chain_names = [Path(p).name for p in exc_info.value.include_chain]
    assert chain_names == ["main.yaml", "loopback.yaml", "main.yaml"]
    assert isinstance(lazy["entry"], Data)

    # A pure YAML anchor/alias cycle is legal and remains a shared object.
    anchor_lazy, anchor_loader = _lazy_graph(ctor, "a: &x\n  name: x\nb: *x\n")
    expanded = ctor.expand(anchor_lazy, anchor_loader)
    assert expanded["a"] is expanded["b"]


def test_nested_file_cycle_reports_real_chain(config_dir: Path) -> None:
    fs = StandinLocalFileSystem()
    (config_dir / "a.yaml").write_text("next: !inc b.yaml\n")
    (config_dir / "b.yaml").write_text("back: !inc a.yaml\n")
    for name in ("a.yaml", "b.yaml"):
        fs.revisions[str(config_dir / name)] = "r1"
    ctor = Constructor(base_dir=str(config_dir), autoload=False, fs=fs, revision_of=fs.revision_of)
    lazy, loader = _lazy_graph(ctor, "root: !inc a.yaml\n")

    with pytest.raises(IncludeCycleError) as exc_info:
        ctor.expand(lazy, loader)
    assert [Path(p).name for p in exc_info.value.include_chain] == ["a.yaml", "b.yaml", "a.yaml"]


def test_plain_yaml_without_includes_expands_unchanged(config_dir: Path) -> None:
    ctor = Constructor(base_dir=str(config_dir), autoload=False)
    lazy, loader = _lazy_graph(ctor, "plain: 1\nlist: [1, 2]\n")
    assert ctor.expand(lazy, loader) == {"plain": 1, "list": [1, 2]}


def test_default_revision_token_works_without_callback(config_dir: Path) -> None:
    """Without revision_of the local fs info-based token still pins a version."""
    ctor = Constructor(base_dir=str(config_dir), autoload=False)
    lazy, loader = _lazy_graph(ctor, MAIN_YAML)
    expanded = ctor.expand(lazy, loader, source="main.yaml")
    assert expanded["west"]["profile"]["revision"] == "r1"
    assert expanded["west"]["profile"]["grand"] == {"kind": "old-grand", "value": 1}
    assert expanded["west"] is expanded["west_backup"]


def test_autoload_true_entry_still_eager_loads(config_dir: Path) -> None:
    """The ordinary autoload=True entry point keeps its original behaviour."""
    ctor = Constructor(base_dir=str(config_dir))
    loader = make_loader(ctor)
    loaded = yaml.load("profile: !inc child/child.yaml\n", loader)
    assert loaded["profile"]["revision"] == "r1"
    assert not isinstance(loaded["profile"], Data)


def test_module_level_expand_matches_constructor_method(config_dir: Path) -> None:
    """The package-level expand() drives the same versioned snapshot."""
    ctor = Constructor(base_dir=str(config_dir), autoload=False)
    lazy, loader = _lazy_graph(ctor, MAIN_YAML)
    expanded = expand(lazy, loader, ctor, source="main.yaml")
    assert expanded["west"]["profile"]["revision"] == "r1"
    assert expanded["west"] is expanded["west_backup"]
    assert isinstance(lazy["west"]["profile"], Data)


def test_wildcard_include_expands_each_match(config_dir: Path) -> None:
    parts_dir = config_dir / "parts"
    parts_dir.mkdir()
    (parts_dir / "one.yaml").write_text("name: one\n")
    (parts_dir / "two.yaml").write_text("name: two\n")
    ctor = Constructor(base_dir=str(config_dir), autoload=False)
    lazy, loader = _lazy_graph(ctor, "items: !inc parts/*.yaml\n")
    expanded = ctor.expand(lazy, loader)
    names = sorted(item["name"] for item in expanded["items"])
    assert names == ["one", "two"]
    assert isinstance(lazy["items"], Data)


def test_wildcard_flatten_include(config_dir: Path) -> None:
    parts_dir = config_dir / "seq"
    parts_dir.mkdir()
    (parts_dir / "a.yaml").write_text("- a1\n- a2\n")
    (parts_dir / "b.yaml").write_text("- b1\n")
    ctor = Constructor(base_dir=str(config_dir), autoload=False)
    text = "items: !inc {urlpath: seq/*.yaml, flatten: true}\n"
    lazy, loader = _lazy_graph(ctor, text)
    expanded = ctor.expand(lazy, loader)
    assert sorted(expanded["items"]) == ["a1", "a2", "b1"]


def _assert_lazy_graph_intact(lazy: dict[str, Any]) -> None:
    # No shallow replacement was written into the retained original graph.
    assert isinstance(lazy["west"]["profile"], Data)
    assert isinstance(lazy["east"]["detail"], Data)
    assert lazy["west"] is lazy["west_backup"]
    assert lazy["self"]["points_to"] is lazy["west"]
