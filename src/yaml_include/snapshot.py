"""Versioned, transactional expansion of lazy include graphs.

A :class:`Snapshot` pins one fixed "directory version" (a set of file revision
tokens) for a single expansion pass. Every included file is checked against the
pinned revision before it is read:

* the first read of a file pins its revision for the whole snapshot;
* later reads of the same file must carry the same revision, otherwise
  :class:`.IncludeSnapshotError` is raised and the whole temporary expansion is
  discarded, leaving the caller's lazy object graph untouched;
* each file is parsed at most once; every ``!inc`` site then receives its own
  deep copy of that parsed document, so independently included sub-graphs can
  be edited separately while YAML anchor/alias identity inside one document is
  preserved.

File-include cycles (a file reached again through a chain of ``!inc``
statements) raise :class:`.IncludeCycleError`. YAML anchor/alias sharing lives
entirely inside one parsed document and opens no files, so it is never confused
with a file-include cycle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from itertools import chain
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from .constructor import WILDCARDS_PATTERN, load_open_file
from .data import Data
from .errors import IncludeCycleError, IncludeSnapshotError

if TYPE_CHECKING:  # pragma: no cover
    import fsspec  # type: ignore[import-untyped]
    from yaml.cyaml import _CLoader
    from yaml.loader import _Loader

__all__ = ["Snapshot", "expand"]


@dataclass
class Snapshot:
    """One pinned directory version used to expand a lazy include graph.

    Args:
        fs: The :mod:`fsspec` file-system the includes are read from.
        loader_type: PyYAML Loader class used to parse included YAML files.
        base_dir: Base directory for relative include paths, or a callable
            returning one. ``None`` lets the file-system resolve paths itself.
        custom_loader: Optional loader replacing the ordinary YAML parser.
        revision_of: Callable mapping ``(fs, resolved_path)`` to an opaque
            revision token. It must raise :class:`FileNotFoundError` for missing
            files. Defaults to an :meth:`fsspec.spec.AbstractFileSystem.info`
            based implementation suitable for the local file-system.
    """

    fs: fsspec.AbstractFileSystem
    loader_type: type[_Loader | _CLoader]
    base_dir: str | PathLike[str] | Callable[[], str | PathLike[str]] | None = None
    custom_loader: Callable[..., Any] | None = None
    revision_of: Callable[[fsspec.AbstractFileSystem, str], object] | None = None
    _revisions: dict[str, object] = field(default_factory=dict, init=False, repr=False)
    _documents: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    # Maps ``id(source)`` to ``(source, expanded)``. Keeping the source alive
    # prevents Python from reusing an id while an entry still exists.
    _memo: dict[int, tuple[Any, Any]] = field(default_factory=dict, init=False, repr=False)

    def _resolve_base_dir(self) -> Path | None:
        if self.base_dir is None:
            return None
        base_dir = self.base_dir() if callable(self.base_dir) else self.base_dir
        return Path(base_dir)

    def resolve(self, urlpath: str) -> str:
        """Resolve an include statement's ``urlpath`` against the base directory."""
        url_sr = urlsplit(urlpath)
        base_dir = self._resolve_base_dir()
        if base_dir is not None:
            if url_sr.scheme:
                return urlunsplit(chain(url_sr[:2], (base_dir.joinpath(url_sr[2]).as_posix(),), url_sr[3:]))
            return base_dir.joinpath(urlpath).as_posix()
        return urlpath

    def _default_revision(self, path: str) -> object:
        info = self.fs.info(path)
        for key in ("ETag", "checksum"):
            if key in info:
                return info[key]
        if "mtime" in info:
            return info["mtime"], info.get("size")
        return tuple(sorted(info.items()))

    def _check_revision(self, path: str, include_chain: Sequence[str]) -> None:
        revision_fn = self.revision_of or (lambda fs, p: self._default_revision(p))
        revision = revision_fn(self.fs, path)
        pinned = self._revisions.get(path)
        if pinned is None:
            self._revisions[path] = revision
        elif pinned != revision:
            raise IncludeSnapshotError(path, pinned, revision, include_chain)

    def _read_document(self, path: str, data: Data, include_chain: tuple[str, ...]) -> Any:
        self._check_revision(path, include_chain)
        with self.fs.open(path, *data.sequence_params, **data.mapping_params) as of_:
            document = load_open_file(of_, self.loader_type, path, self.custom_loader)
        # The file may have been replaced while it was open: re-check so a
        # concurrent revision change never silently mixes two versions.
        self._check_revision(path, include_chain)
        return document

    def _open(self, data: Data, include_chain: tuple[str, ...]) -> Any:
        url_sr = urlsplit(data.urlpath)
        resolved = self.resolve(data.urlpath)

        if WILDCARDS_PATTERN.match(data.urlpath):
            if url_sr.scheme:
                import fsspec

                with fsspec.open_files(resolved, *data.sequence_params, **data.mapping_params) as ofs:
                    return [load_open_file(of_, self.loader_type, resolved, self.custom_loader) for of_ in ofs]
            result = []
            for path in (Path(p).as_posix() for p in self.fs.glob(resolved)):
                single = Data(
                    path,
                    flatten=False,
                    sequence_params=data.sequence_params,
                    mapping_params=data.mapping_params,
                )
                result.append(self._open_single(single, (*include_chain, path)))
            if data.flatten:
                return [child for item in result for child in item]
            return result

        single = Data(
            resolved,
            flatten=data.flatten,
            sequence_params=data.sequence_params,
            mapping_params=data.mapping_params,
        )
        return self._open_single(single, (*include_chain, resolved))

    def _open_single(self, data: Data, include_chain: tuple[str, ...]) -> Any:
        path = data.urlpath
        if path in include_chain[:-1]:
            start = include_chain.index(path)
            # The chain starts and ends with the repeated file, e.g. a -> b -> a
            raise IncludeCycleError(list(include_chain[start:]))
        cached = self._documents.get(path)
        if cached is not None:
            # A cached document still comes from a file that must carry the
            # same revision as every other file of this snapshot.
            self._check_revision(path, include_chain[:-1])
            document = deepcopy(cached)
        else:
            document = self._read_document(path, data, include_chain[:-1])
            self._documents[path] = document
        return self._expand(document, include_chain)

    def _expand(self, obj: Any, include_chain: tuple[str, ...]) -> Any:
        if isinstance(obj, Data):
            return self._open(obj, include_chain)
        if isinstance(obj, Mapping):
            return self._memoize(obj, lambda: {key: self._expand(value, include_chain) for key, value in obj.items()})
        if isinstance(obj, Sequence) and not isinstance(obj, (bytearray, bytes, memoryview, str)):
            return self._memoize(obj, lambda: [self._expand(item, include_chain) for item in obj])
        return obj

    def _memoize(self, source: Any, build: Callable[[], Any]) -> Any:
        key = id(source)
        entry = self._memo.get(key)
        # Register an empty placeholder before filling it so YAML aliases -
        # including self-anchored structures - resolve to one shared object.
        if entry is not None and entry[0] is source:
            return entry[1]
        if isinstance(source, Mapping):
            placeholder: Any = {}
        else:
            placeholder = []
        self._memo[key] = (source, placeholder)
        built = build()
        if isinstance(placeholder, dict):
            placeholder.update(built)
        else:
            placeholder.extend(built)
        return placeholder

    @contextmanager
    def _bound(self):
        try:
            yield self
        finally:
            self._revisions.clear()
            self._documents.clear()
            self._memo.clear()

    def expand(self, obj: Any, source: str | None = None) -> Any:
        """Expand every :class:`.Data` placeholder in ``obj`` against this snapshot.

        Args:
            obj: The lazy object graph to expand. It is never modified; a deep
                copy is expanded and returned. On any failure the copy is
                discarded and the original lazy graph remains intact, still
                holding its :class:`.Data` placeholders and YAML anchor/alias
                structure.
            source: Optional path of the document that owns ``obj``. It is only
                used as the first entry of error include chains, so a failure
                reports e.g. ``main.yaml -> child/child.yaml`` instead of an
                anonymous chain.
        """
        working = deepcopy(obj)
        # Resolve the owning document like any include path so a re-entry into
        # it matches the include chain and is recognised as a file cycle.
        initial_chain = (self.resolve(source),) if source else ()
        with self._bound():
            return self._expand(working, initial_chain)


def expand(
    obj: Any,
    loader_type: type[_Loader | _CLoader],
    constructor: Any,
    source: str | None = None,
) -> Any:
    """Expand a lazy object graph in one pinned directory version.

    Args:
        obj: Object graph containing :class:`.Data` placeholders, typically the
            result of ``yaml.load`` with a constructor configured with
            ``autoload=False``.
        loader_type: PyYAML Loader class used to parse included files.
        constructor: The :class:`.Constructor` that owns the file-system, base
            directory and optional custom loader.
        source: Optional owning-document path used only to label error chains.

    Returns:
        A new object graph in which every include is replaced by the included
        file's content, all read from one directory version.

    Raises:
        IncludeSnapshotError: if a file's revision changes during the expansion.
        IncludeCycleError: if ``!inc`` statements form a file cycle.
    """
    snapshot = Snapshot(
        fs=constructor.fs,
        loader_type=loader_type,
        base_dir=constructor.base_dir,
        custom_loader=constructor.custom_loader,
        revision_of=getattr(constructor, "revision_of", None),
    )
    return snapshot.expand(obj, source)
