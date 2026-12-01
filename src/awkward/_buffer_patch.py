# BSD 3-Clause License; see https://github.com/scikit-hep/awkward/blob/main/LICENSE

"""Minimal, form-preserving patches for Awkward Array buffers.

An archived array is a #ak.forms.Form, a length, and a container of buffers.
Editing one value in such an archive must not disturb other logical positions
that alias the same buffer, and it must not re-encode the whole structure.  A
#BufferPatch records exactly that:

* which byte ranges of each original buffer survive unchanged
  (:attr:`BufferPatch.retained`),
* which values were appended and how many new bytes they add
  (:attr:`BufferPatch.appended`, :attr:`BufferPatch.appended_nbytes`),
* which selector entries were rewritten (:attr:`BufferPatch.indexes`).

The original #ak.forms.Form is reused unchanged, so a receiver that already
knows the Form can read the patched container with the same
#ak.from_buffers call.

Edits are addressed by *logical paths*: a tuple of field names (records) and
integer positions (lists, regular arrays, unions, and indexed arrays).  For
example, ``("faults", 0, 2)`` selects field ``"faults"``, list ``0``, item
``2``.

When the value is selected by an index, option-index, or union-index whose
content is the scalar itself, the new value is appended to the leaf buffer and
only that selector entry is rewritten to point at the appended slot.  The
original leaf slot is left untouched, so any other logical position that
reaches it through a different selector keeps reading the original value.
When no such selector exists, the leaf buffer is copied with only the edited
element changed (copy-on-write); the original buffer is never mutated.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import awkward as ak
from awkward._nplikes.numpy import Numpy
from awkward._nplikes.numpy_like import NumpyMetadata
from awkward.forms.form import index_to_dtype

np = NumpyMetadata.instance()

__all__ = (
    "BufferPatch",
    "AppendedBuffer",
    "IndexEdit",
    "ReplacedBuffer",
    "buffer_patch",
    "apply_buffer_patch",
)


def _numpy():
    return Numpy.instance()


def _asarray(x, dtype=None):
    return _numpy().asarray(x, dtype=dtype)


def _alias_keys(container, key):
    """Return every buffer key backed by exactly the same buffer as ``key``.

    ``ak.to_buffers`` writes one object per distinct buffer, so a layout that
    reaches the same leaf through two form nodes serializes two keys whose
    values are the same array object.  Appending to the edit's key alone would
    leave the alias reading a shorter buffer.  Keys must start at the same
    address and have the same shape and dtype: a view into the middle of
    another buffer is a different logical buffer, even though it shares
    memory.
    """
    if key not in container:
        return (key,)
    target = _asarray(container[key])
    if target is None or target.ndim != 1:
        return (key,)
    try:
        ptr = _numpy().memory_ptr(target)
    except Exception:
        return (key,)
    shape = tuple(int(item) for item in target.shape)
    dtype = target.dtype
    out = [key]
    for other, value in container.items():
        if other == key:
            continue
        try:
            array = _asarray(value)
        except Exception:
            continue
        if (
            array.ndim == 1
            and array.dtype == dtype
            and tuple(int(item) for item in array.shape) == shape
            and _numpy().memory_ptr(array) == ptr
        ):
            out.append(other)
    return tuple(out)


@dataclass(frozen=True)
class AppendedBuffer:
    """Values appended to an existing original buffer.

    ``start`` is the position of the first appended value in the patched
    buffer; the original values occupy ``[0, original_length)``.
    """

    key: str
    dtype: np.dtype
    start: int
    values: np.ndarray
    original_length: int

    @property
    def nbytes(self) -> int:
        return int(self.values.nbytes)


@dataclass(frozen=True)
class IndexEdit:
    """Selector entries rewritten by a patch.

    ``positions`` are logical positions in the selector itself, and ``values``
    are the new raw selector values.  They are never expressed in flattened
    leaf space, so an edit on one alias cannot move another.
    """

    form_key: str
    attribute: str
    positions: tuple[int, ...]
    values: tuple[int, ...]
    dtype: np.dtype

    @property
    def nbytes(self) -> int:
        return len(self.positions) * int(self.dtype.itemsize)


@dataclass(frozen=True)
class ReplacedBuffer:
    """A buffer copied because no selector could isolate the edit.

    ``changed_bytes`` lists the original byte ranges whose values differ in
    ``data``.  Every other byte of the copy is identical to the original
    buffer, so unedited content survives in both versions.
    """

    key: str
    original_nbytes: int
    data: np.ndarray
    changed_bytes: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class BufferPatch:
    """A minimal change to an array's buffers that keeps the original Form."""

    form: ak.forms.Form
    length: int
    buffer_key: str
    retained: Mapping[str, tuple[tuple[int, int], ...]]
    appended: tuple[AppendedBuffer, ...] = ()
    indexes: tuple[IndexEdit, ...] = ()
    replaced: tuple[ReplacedBuffer, ...] = ()
    base: Mapping[str, object] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def retained_nbytes(self) -> int:
        """Number of original bytes that survive unchanged."""
        return sum(
            stop - start for ranges in self.retained.values() for start, stop in ranges
        )

    @property
    def appended_nbytes(self) -> int:
        """Number of bytes appended for edited values."""
        return sum(buffer.nbytes for buffer in self.appended)

    @property
    def index_nbytes(self) -> int:
        """Number of selector bytes rewritten."""
        return sum(edit.nbytes for edit in self.indexes)

    @property
    def retained_bytes(self) -> Mapping[str, tuple[tuple[int, int], ...]]:
        return self.retained

    @property
    def changed_indexes(self) -> tuple[IndexEdit, ...]:
        return self.indexes

    @property
    def patched_form(self) -> ak.forms.Form:
        """The original Form, unchanged."""
        return self.form

    def __getitem__(self, key: str):
        """Read a patched buffer by key, for use as an ``ak.from_buffers`` container."""
        return self.container()[key]

    def __contains__(self, key: str) -> bool:
        return key in self.container()

    def __iter__(self):
        return iter(self.container())

    def __len__(self) -> int:
        return len(self.container())

    def keys(self):
        return self.container().keys()

    def values(self):
        return self.container().values()

    def items(self):
        return self.container().items()

    def __from_buffers__(self):
        """The ``(form, length)`` a receiver can pair with this container."""
        return self.form, self.length

    def container(self, original: Mapping[str, object] | None = None) -> dict:
        """Return ``original`` overlaid with this patch.

        Buffers that were not touched are reused by reference, and the
        original container is left unchanged.
        """
        if original is None:
            original = self.base
        if original is None:
            raise TypeError(
                "a container is required: this patch does not carry its base container"
            )

        out = dict(original)

        for replaced in self.replaced:
            out[replaced.key] = replaced.data

        # One appended array per original buffer, shared by every alias key
        # that views the same memory; otherwise the two aliases would no
        # longer share a buffer after patching.
        alias_groups: dict[tuple[str, ...], list[AppendedBuffer]] = {}
        for buffer in self.appended:
            alias = _alias_keys(original, buffer.key)
            group_key = tuple(
                sorted({target for target in alias if target in original})
            )
            if not group_key:
                group_key = (buffer.key,)
            alias_groups.setdefault(group_key, []).append(buffer)

        for group, buffers in alias_groups.items():
            first_key = group[0]
            array = _asarray(out[first_key]) if first_key in out else None
            if array is None:
                # The original container may omit a zero-length buffer (for
                # example, all-missing option content); appended values alone
                # define it.
                array = _numpy().zeros(0, dtype=buffers[0].dtype)
            if array.ndim != 1:
                raise TypeError(
                    f"cannot append to non-1-dimensional buffer {first_key!r}"
                )
            pieces = [array]
            next_start = int(array.size)
            unique = {buffer.start: buffer for buffer in buffers}
            for buffer in (unique[start] for start in sorted(unique)):
                if buffer.start != next_start:
                    raise ValueError(
                        f"non-contiguous append to {first_key!r}: expected start "
                        f"{next_start}, got {buffer.start}"
                    )
                pieces.append(buffer.values)
                next_start += int(buffer.values.size)
            combined = _numpy().concat(pieces) if len(pieces) > 1 else array
            for key in group:
                out[key] = combined

        for edit in self.indexes:
            key = self.buffer_key.format(
                form_key=edit.form_key, attribute=edit.attribute
            )
            if key not in out:
                raise KeyError(f"patch refers to missing buffer {key!r}")
            array = _asarray(out[key]).copy()
            if edit.positions and max(edit.positions) >= array.size:
                raise IndexError(
                    f"selector edit for {key!r} addresses position "
                    f"{max(edit.positions)} of {array.size}"
                )
            for position, value in zip(edit.positions, edit.values, strict=True):
                array[position] = value
            out[key] = array

        return out

    def apply(
        self,
        container: Mapping[str, object] | None = None,
        *,
        highlevel: bool = True,
        behavior: Mapping | None = None,
        attrs: Mapping | None = None,
    ):
        """Reconstitute the patched array using the original Form."""
        return ak.from_buffers(
            self.form,
            self.length,
            self.container(container),
            buffer_key=self.buffer_key,
            highlevel=highlevel,
            behavior=behavior,
            attrs=attrs,
        )


def buffer_patch(
    form: ak.forms.Form,
    length: int,
    container: Mapping[str, object],
    edits: Mapping[Sequence, object] | Iterable[tuple[Sequence, object]] = (),
    *,
    protect: Iterable[Sequence] = (),
    reuse: Iterable[str] | None = None,
    buffer_key: str = "{form_key}-{attribute}",
) -> BufferPatch:
    """Build a minimal buffer patch for ``edits``.

    Args:
        form: The original #ak.forms.Form; it is reused unchanged.
        length: Length of the original array.
        container: Mapping of buffer key to array (as from #ak.to_buffers).
        edits: Mapping or iterable of ``(logical_path, new_value)`` pairs.
            A path is a tuple of field names and integer positions.
        protect: Logical paths that must keep their original values.  A patch
            that would change any of them is rejected.
        reuse: Optional collection of original buffer keys that the patch may
            continue to reference.  When omitted, every unedited buffer may be
            reused.  A selector whose edited value needs a buffer outside this
            set raises ``ValueError`` instead of silently reusing it.
        buffer_key: Buffer key format, as in #ak.to_buffers.

    Returns:
        A #BufferPatch whose :attr:`~BufferPatch.retained` mapping records the
        original byte ranges that survive unchanged, whose ``appended``
        buffers hold new values, and whose ``indexes`` list the rewritten
        selector entries.
    """
    if isinstance(edits, Mapping):
        edit_items = list(edits.items())
    else:
        edit_items = list(edits)

    builder = _PatchBuilder(
        form, length, container, buffer_key, reuse=reuse
    )
    for path, value in edit_items:
        builder.edit(tuple(path), value)

    for path in protect:
        builder.protect(tuple(path))

    return builder.finish()


def apply_buffer_patch(
    patch: BufferPatch,
    container: Mapping[str, object] | None = None,
    *,
    highlevel: bool = True,
    behavior: Mapping | None = None,
    attrs: Mapping | None = None,
):
    """Apply ``patch`` to ``container`` with the original Form."""
    return patch.apply(container, highlevel=highlevel, behavior=behavior, attrs=attrs)


class _Leaf:
    __slots__ = ("form_key", "key", "dtype", "position", "itemsize", "missing")

    def __init__(self, form_key, key, dtype, position, itemsize, missing=False):
        self.form_key = form_key
        self.key = key
        self.dtype = dtype
        self.position = position
        self.itemsize = itemsize
        self.missing = missing


class _Point:
    """A selector entry on the path from the root to an edited leaf."""

    __slots__ = ("kind", "form", "position", "attribute", "child_form", "branch")

    def __init__(self, kind, form, position, attribute, child_form=None, branch=None):
        self.kind = kind
        self.form = form
        self.position = position
        self.attribute = attribute
        self.child_form = child_form
        self.branch = branch


class _Resolution:
    __slots__ = ("points", "leaf", "path")

    def __init__(self, points, leaf, path):
        self.points = points
        self.leaf = leaf
        self.path = path


def _is_scalar_chain(form):
    """True if positions addressing ``form`` address its scalar leaf directly."""
    while isinstance(
        form, (ak.forms.UnmaskedForm, ak.forms.ByteMaskedForm, ak.forms.BitMaskedForm)
    ):
        form = form.content
    return isinstance(form, ak.forms.NumpyForm) and form.inner_shape == ()


class _PatchBuilder:
    def __init__(self, form, length, container, buffer_key, *, reuse=None):
        self.form = form
        self.length = int(length)
        self.original = dict(container)
        self.buffer_key = buffer_key
        self.reuse = None if reuse is None else frozenset(reuse)

        self._appends: dict[str, list[AppendedBuffer]] = {}
        self._append_pool: dict[tuple, int] = {}
        self._index_edits: dict[tuple[str, str], dict[int, int]] = {}
        self._replaced: dict[str, ReplacedBuffer] = {}
        self._protect_paths: list[tuple] = []

    # -- keys and buffers -------------------------------------------------

    def _key(self, form, attribute):
        return self.buffer_key.format(form_key=form.form_key, attribute=attribute)

    def _buffer(self, form, attribute, container=None):
        container = self.original if container is None else container
        return _asarray(container[self._key(form, attribute)])

    def _index_dtype(self, form, attribute):
        if attribute == "index":
            return index_to_dtype[getattr(form, "index")]
        if attribute == "offsets":
            return index_to_dtype[form.offsets]
        if attribute == "starts":
            return index_to_dtype[form.starts]
        if attribute == "stops":
            return index_to_dtype[form.stops]
        if attribute == "tags":
            return index_to_dtype[form.tags]
        if attribute == "mask":
            return index_to_dtype[form.mask]
        raise AssertionError(f"unexpected selector attribute {attribute!r}")

    # -- logical-path resolution -----------------------------------------

    def resolve(self, path, container=None):
        path = tuple(path)
        if not path:
            raise ValueError("a logical path must select a value")
        container = self.original if container is None else container
        points = []
        leaf = self._walk(
            self.form, 0, self.length, path, points, container, selected=False
        )
        return _Resolution(points, leaf, path)

    def _walk(self, form, base, length, path, points, container, *, selected):
        """Resolve ``path`` from one form node.

        ``base`` is this node's starting offset in its own selector space and
        ``length`` is how many positions it spans.  With ``selected=False``,
        the next component indexes into that collection.  With
        ``selected=True``, the node is one already-selected element, so the
        next component addresses inside it (for a list, its items; for a
        fixed inner shape, its coordinates).
        """

        if not path:
            return self._resolve_selected(form, base, points, container)

        head, rest = path[0], path[1:]

        if isinstance(form, ak.forms.RecordForm):
            if selected:
                raise ValueError(
                    "the selected record has multiple fields; name the field to edit"
                )
            if not isinstance(head, (str, int)):
                raise TypeError(
                    "record path components must be field names or integers, "
                    f"got {head!r}"
                )
            index = form.field_to_index(head) if isinstance(head, str) else head
            return self._walk(
                form.contents[index],
                base,
                length,
                rest,
                points,
                container,
                selected=False,
            )

        if isinstance(form, ak.forms.NumpyForm):
            if selected:
                if not rest:
                    if form.inner_shape != ():
                        raise ValueError("the selected value is not a scalar")
                    return self._leaf(form, base)
                return self._leaf_with_inner_shape(form, base, rest, allow_rest=True)
            position = self._offset(head, base, length, "NumpyArray")
            if rest:
                return self._leaf_with_inner_shape(form, position, rest)
            if form.inner_shape != ():
                raise ValueError("the selected value is not a scalar")
            return self._leaf(form, position)

        if isinstance(form, ak.forms.EmptyForm):
            raise IndexError("cannot address a value of an EmptyArray")

        if isinstance(form, ak.forms.UnmaskedForm):
            return self._walk(
                form.content, base, length, path, points, container, selected=selected
            )

        if isinstance(form, (ak.forms.ByteMaskedForm, ak.forms.BitMaskedForm)):
            position = (
                base
                if selected
                else self._offset(head, base, length, type(form).__name__)
            )
            mask = self._buffer(form, "mask", container)
            if isinstance(form, ak.forms.ByteMaskedForm):
                valid = int(mask[position]) == int(form.valid_when)
            else:
                byte = int(mask[position // 8])
                if form.lsb_order:
                    bit = bool(byte & (1 << (position % 8)))
                else:
                    bit = bool(byte & (128 >> (position % 8)))
                valid = bit == bool(form.valid_when)
            if not valid:
                raise ValueError(
                    f"position {position} is masked out; a mask-only patch cannot "
                    "make it valid without changing position existence"
                )
            points.append(
                _Point(
                    "mask" if isinstance(form, ak.forms.ByteMaskedForm) else "bitmask",
                    form,
                    position,
                    "mask",
                )
            )
            return self._walk(
                form.content, position, 1, rest, points, container, selected=True
            )

        if isinstance(form, ak.forms.IndexedForm):
            position = (
                base if selected else self._offset(head, base, length, "IndexedArray")
            )
            index = self._buffer(form, "index", container)
            child = int(index[position])
            points.append(
                _Point("index", form, position, "index", child_form=form.content)
            )
            return self._walk(
                form.content, child, 1, rest, points, container, selected=True
            )

        if isinstance(form, ak.forms.IndexedOptionForm):
            position = (
                base
                if selected
                else self._offset(head, base, length, "IndexedOptionArray")
            )
            index = self._buffer(form, "index", container)
            child = int(index[position])
            points.append(
                _Point("option", form, position, "index", child_form=form.content)
            )
            if child < 0:
                if rest:
                    raise ValueError(
                        f"position {position} is missing; cannot descend into it"
                    )
                leaf = self._scalar_leaf_desc(form.content, container)
                return _Leaf(
                    leaf.form_key,
                    leaf.key,
                    leaf.dtype,
                    0,
                    leaf.itemsize,
                    missing=True,
                )
            return self._walk(
                form.content, child, 1, rest, points, container, selected=True
            )

        if isinstance(form, ak.forms.UnionForm):
            position = (
                base if selected else self._offset(head, base, length, "UnionArray")
            )
            tags = self._buffer(form, "tags", container)
            index = self._buffer(form, "index", container)
            branch = int(tags[position])
            child = int(index[position])
            points.append(_Point("union_tags", form, position, "tags"))
            points.append(
                _Point(
                    "union_index",
                    form,
                    position,
                    "index",
                    child_form=form.contents[branch],
                    branch=branch,
                )
            )
            return self._walk(
                form.contents[branch], child, 1, rest, points, container, selected=True
            )

        if isinstance(form, ak.forms.RegularForm):
            size = int(form.size)
            if selected:
                item = self._offset(head, base * size, size, "RegularArray")
                return self._walk(
                    form.content, item, 1, rest, points, container, selected=True
                )
            position = self._offset(head, base, length, "RegularArray")
            return self._walk(
                form.content,
                position * size,
                size,
                rest,
                points,
                container,
                selected=False,
            )

        if isinstance(form, ak.forms.ListOffsetForm):
            offsets = self._buffer(form, "offsets", container)
            if selected:
                start = int(offsets[base])
                stop = int(offsets[base + 1])
                item = self._offset(head, start, stop - start, "ListOffsetArray")
                return self._walk(
                    form.content, item, 1, rest, points, container, selected=True
                )
            position = self._offset(head, base, length, "ListOffsetArray")
            points.append(_Point("listoffset", form, position, "offsets"))
            start = int(offsets[position])
            stop = int(offsets[position + 1])
            return self._walk(
                form.content, start, stop - start, rest, points, container,
                selected=False,
            )

        if isinstance(form, ak.forms.ListForm):
            starts = self._buffer(form, "starts", container)
            stops = self._buffer(form, "stops", container)
            if selected:
                start = int(starts[base])
                stop = int(stops[base])
                item = self._offset(head, start, stop - start, "ListArray")
                return self._walk(
                    form.content, item, 1, rest, points, container, selected=True
                )
            position = self._offset(head, base, length, "ListArray")
            points.append(_Point("list", form, position, "starts"))
            start = int(starts[position])
            stop = int(stops[position])
            return self._walk(
                form.content, start, stop - start, rest, points, container,
                selected=False,
            )

        raise AssertionError(f"unexpected form node type {type(form)!r}")

    def _resolve_selected(self, form, base, points, container):
        """Resolve an already-selected element at ``base`` to its scalar leaf."""

        if isinstance(form, ak.forms.NumpyForm):
            if form.inner_shape != ():
                raise ValueError("the selected value is not a scalar")
            return self._leaf(form, base)

        if isinstance(form, ak.forms.UnmaskedForm):
            return self._resolve_selected(form.content, base, points, container)

        if isinstance(form, (ak.forms.ByteMaskedForm, ak.forms.BitMaskedForm)):
            points.append(
                _Point(
                    "mask" if isinstance(form, ak.forms.ByteMaskedForm) else "bitmask",
                    form,
                    base,
                    "mask",
                )
            )
            return self._resolve_selected(form.content, base, points, container)

        if isinstance(form, (ak.forms.IndexedForm, ak.forms.IndexedOptionForm)):
            index = self._buffer(form, "index", container)
            child = int(index[base])
            kind = "option" if isinstance(form, ak.forms.IndexedOptionForm) else "index"
            points.append(
                _Point(kind, form, base, "index", child_form=form.content)
            )
            if kind == "option" and child < 0:
                leaf = self._scalar_leaf_desc(form.content, container)
                return _Leaf(
                    leaf.form_key,
                    leaf.key,
                    leaf.dtype,
                    0,
                    leaf.itemsize,
                    missing=True,
                )
            return self._resolve_selected(form.content, child, points, container)

        if isinstance(form, ak.forms.UnionForm):
            tags = self._buffer(form, "tags", container)
            index = self._buffer(form, "index", container)
            branch = int(tags[base])
            child = int(index[base])
            points.append(_Point("union_tags", form, base, "tags"))
            points.append(
                _Point(
                    "union_index",
                    form,
                    base,
                    "index",
                    child_form=form.contents[branch],
                    branch=branch,
                )
            )
            return self._resolve_selected(
                form.contents[branch], child, points, container
            )

        if isinstance(form, ak.forms.EmptyForm):
            raise IndexError("cannot address a value of an EmptyArray")

        raise ValueError(
            "the path ends at a structural node; extend it to a scalar value"
        )

    def _offset(self, head, base, length, node):
        if not isinstance(head, int):
            raise TypeError(f"{node} path components must be integers, got {head!r}")
        if not (0 <= head < length):
            raise IndexError(
                f"position {head} is out of range for a {node} of length {length}"
            )
        return base + head

    def _leaf_with_inner_shape(self, form, position, coordinates, allow_rest=False):
        inner_shape = tuple(int(item) for item in form.inner_shape)
        if not inner_shape:
            if allow_rest:
                raise ValueError(
                    f"cannot descend past a scalar NumpyArray with {coordinates!r}"
                )
            raise ValueError("the selected value is not a scalar")
        if len(coordinates) != len(inner_shape):
            raise ValueError(
                f"a fixed inner shape {inner_shape} needs "
                f"{len(inner_shape)} integer coordinates, got {coordinates!r}"
            )
        offset = 0
        for coordinate, extent in zip(coordinates, inner_shape, strict=True):
            if not isinstance(coordinate, int) or not (0 <= coordinate < extent):
                raise IndexError(
                    f"coordinate {coordinate!r} is out of range for inner size {extent}"
                )
            offset = offset * extent + coordinate
        return self._leaf(form, position * _prod(inner_shape) + offset)

    def _leaf(self, form, position):
        dtype = ak.types.numpytype.primitive_to_dtype(form.primitive)
        return _Leaf(
            form.form_key,
            self._key(form, "data"),
            dtype,
            position,
            int(dtype.itemsize),
        )

    def _scalar_leaf_desc(self, form, container):
        while isinstance(
            form,
            (
                ak.forms.UnmaskedForm,
                ak.forms.ByteMaskedForm,
                ak.forms.BitMaskedForm,
            ),
        ):
            form = form.content
        if isinstance(form, ak.forms.NumpyForm) and form.inner_shape == ():
            return self._leaf(form, 0)
        raise ValueError(
            "the selected option has non-scalar content; only scalar options can be "
            "filled with a single value"
        )

    # -- edit strategy ----------------------------------------------------

    def edit(self, path, value):
        resolution = self.resolve(path)
        if resolution.leaf is None:
            raise ValueError(f"path {path!r} does not select a value")

        selector = self._redirect_point(resolution)
        if selector is not None:
            self._edit_by_selector(resolution, selector, value)
        else:
            self._edit_by_copy(resolution, value)

    @staticmethod
    def _redirect_point(resolution):
        """The deepest selector whose content is the scalar leaf itself."""
        for point in reversed(resolution.points):
            if point.kind in ("index", "option", "union_index"):
                if point.child_form is not None and _is_scalar_chain(point.child_form):
                    return point
                return None
        return None

    @staticmethod
    def _branch_chain(resolution):
        return tuple(
            (point.form.form_key, point.branch)
            for point in resolution.points
            if point.kind == "union_index"
        )

    def _edit_by_selector(self, resolution, point, value):
        leaf = resolution.leaf
        if point.kind == "option" and value is None:
            self._set_selector(point.form, "index", point.position, -1)
            return

        identity = (leaf.key, leaf.dtype.str, self._branch_chain(resolution))
        new_position = self._append_value(
            leaf.key, leaf.dtype, value, identity, branch_chain=identity[2]
        )
        self._set_selector(point.form, "index", point.position, new_position)

    def _edit_by_copy(self, resolution, value):
        leaf = resolution.leaf
        key = leaf.key
        array = _asarray(self.original[key])
        if key in self._replaced:
            copy = self._replaced[key].data.copy()
            changed = list(self._replaced[key].changed_bytes)
        else:
            copy = array.copy()
            changed = []
        reshaped = _numpy().reshape(copy, (-1,))
        reshaped[leaf.position] = value
        start = int(leaf.position) * int(leaf.itemsize)
        stop = start + int(leaf.itemsize)
        changed.append((start, stop))
        self._replaced[key] = ReplacedBuffer(
            key=key,
            original_nbytes=int(array.size) * int(array.dtype.itemsize),
            data=copy,
            changed_bytes=tuple(_merge_ranges(changed)),
        )

    # -- selector and append bookkeeping ---------------------------------

    def _set_selector(self, form, attribute, position, value):
        key = (form.form_key, attribute)
        self._index_edits.setdefault(key, {})[int(position)] = int(value)

    def _append_value(self, key, dtype, value, identity, *, branch_chain=()):
        dtype = np.dtype(dtype)
        array = _asarray([value], dtype=dtype)

        alias = _alias_keys(self.original, key)
        canonical = min(alias)

        # Identical new values on the same underlying buffer and Union branch
        # may share one appended slot.  A value from another Union branch may
        # not: it must be filled from its own branch's data.
        pool_key = (
            canonical,
            dtype.str,
            bytes(array.tobytes()),
            tuple(branch_chain),
        )
        if pool_key in self._append_pool:
            return self._append_pool[pool_key]

        buffers = self._appends.setdefault(canonical, [])
        if canonical in self.original:
            original_length = int(_asarray(self.original[canonical]).size)
        else:
            # An all-missing option has no content buffer yet; the appended
            # values are the first contents.  The Form still describes it.
            original_length = 0
        start = original_length + sum(item.values.size for item in buffers)
        buffers.append(
            AppendedBuffer(
                key=canonical,
                dtype=dtype,
                start=start,
                values=array,
                original_length=original_length,
            )
        )
        self._append_pool[pool_key] = start
        return start

    # -- protection -------------------------------------------------------

    def protect(self, path):
        self._protect_paths.append(tuple(path))

    # -- finish -----------------------------------------------------------

    def finish(self):
        patch = BufferPatch(
            form=self.form,
            length=self.length,
            buffer_key=self.buffer_key,
            retained={},
            appended=tuple(
                buffer for buffers in self._appends.values() for buffer in buffers
            ),
            indexes=tuple(
                IndexEdit(
                    form_key=form_key,
                    attribute=attribute,
                    positions=tuple(sorted(positions)),
                    values=tuple(positions[value] for value in sorted(positions)),
                    dtype=self._edit_dtype(form_key, attribute),
                )
                for (form_key, attribute), positions in self._index_edits.items()
            ),
            replaced=tuple(self._replaced.values()),
            base=self.original,
        )

        patched_container = patch.container(self.original)

        for path in self._protect_paths:
            before = self._selector_identity(path, self.original)
            after = self._selector_identity(path, patched_container)
            if before != after:
                raise ValueError(
                    f"patch would change protected logical position {path!r}"
                )

        retained = self._retained_bytes(patched_container)
        if self.reuse is not None:
            retained = {
                key: ranges
                for key, ranges in retained.items()
                if key in self.reuse
            }
            allowed = self.reuse | {buffer.key for buffer in patch.appended}
            for edit in patch.indexes:
                key = self.buffer_key.format(
                    form_key=edit.form_key, attribute=edit.attribute
                )
                if key not in allowed:
                    raise ValueError(
                        f"patch must rewrite {key!r}, which is not in the reuse set"
                    )
            for replaced in patch.replaced:
                if replaced.key not in allowed:
                    raise ValueError(
                        f"patch must replace {replaced.key!r}, "
                        "which is not in the reuse set"
                    )

        return BufferPatch(
            form=self.form,
            length=self.length,
            buffer_key=self.buffer_key,
            retained=retained,
            appended=patch.appended,
            indexes=patch.indexes,
            replaced=patch.replaced,
            base=self.original,
        )

    def _selector_identity(self, path, container):
        """Identity of the slot a protected path reads.

        Two paths that see the same value through different selectors are
        still distinct positions: writing one must not silently rewrite the
        other's selector.
        """
        resolution = self.resolve(path, container=container)
        leaf = resolution.leaf
        if leaf is None or leaf.missing:
            return (None, None, None)
        signature = []
        for point in resolution.points:
            if point.kind in ("index", "option", "union_index"):
                selector = self._buffer(point.form, "index", container)
                signature.append(
                    (point.kind, point.form.form_key, int(selector[point.position]))
                )
            elif point.kind == "union_tags":
                tags = self._buffer(point.form, "tags", container)
                signature.append(
                    ("tags", point.form.form_key, int(tags[point.position]))
                )
        return (leaf.key, int(leaf.position), tuple(signature))

    def _edit_dtype(self, form_key, attribute):
        stack = [self.form]
        while stack:
            form = stack.pop()
            if form.form_key == form_key:
                return self._index_dtype(form, attribute)
            stack.extend(_children(form))
        raise KeyError(f"no form node with form_key {form_key!r}")

    # -- reachability -----------------------------------------------------

    def _retained_bytes(self, container):
        used: dict[str, list[tuple[int, int]]] = {}
        self._mark(self.form, [(0, self.length)], container, used)

        # Selector bytes whose values were rewritten are not retained.
        edited: dict[str, list[tuple[int, int]]] = {}
        for (form_key, attribute), positions in self._index_edits.items():
            key = self.buffer_key.format(form_key=form_key, attribute=attribute)
            itemsize = int(self._edit_dtype(form_key, attribute).itemsize)
            edited.setdefault(key, []).extend(
                (position * itemsize, (position + 1) * itemsize)
                for position in positions
            )

        # Copy-on-write buffers retain everything except the edited bytes.
        replaced = {item.key: item for item in self._replaced.values()}

        # Aliased keys share one original buffer.  If any view retains a byte
        # range, the underlying bytes are common to both versions.
        by_ptr: dict[int, list[tuple[int, int]]] = {}
        for key, ranges in used.items():
            if key not in self.original:
                continue
            array = _asarray(self.original[key])
            original_nbytes = int(array.nbytes)
            remove = list(edited.get(key, ()))
            if key in replaced:
                remove.extend(replaced[key].changed_bytes)
            ranges = _subtract_ranges(_clip_ranges(ranges, original_nbytes), remove)
            try:
                ptr = _numpy().memory_ptr(array)
            except Exception:
                ptr = id(array)
            by_ptr.setdefault(ptr, []).extend(ranges)

        out = {}
        for key in used:
            if key not in self.original:
                continue
            array = _asarray(self.original[key])
            try:
                ptr = _numpy().memory_ptr(array)
            except Exception:
                ptr = id(array)
            out[key] = tuple(_merge_ranges(by_ptr[ptr]))
        return out

    def _mark(self, form, segments, container, used):
        segments = [(int(start), int(stop)) for start, stop in segments if stop > start]
        if not segments:
            return

        if isinstance(form, ak.forms.EmptyForm):
            return

        if isinstance(form, ak.forms.NumpyForm):
            key = self._key(form, "data")
            dtype = ak.types.numpytype.primitive_to_dtype(form.primitive)
            per_item = int(dtype.itemsize) * _prod(form.inner_shape)
            used.setdefault(key, []).extend(
                (start * per_item, stop * per_item) for start, stop in segments
            )
            return

        if isinstance(form, ak.forms.UnmaskedForm):
            self._mark(form.content, segments, container, used)
            return

        if isinstance(form, ak.forms.ByteMaskedForm):
            key = self._key(form, "mask")
            itemsize = int(self._index_dtype(form, "mask").itemsize)
            used.setdefault(key, []).extend(
                (start * itemsize, stop * itemsize) for start, stop in segments
            )
            self._mark(form.content, segments, container, used)
            return

        if isinstance(form, ak.forms.BitMaskedForm):
            key = self._key(form, "mask")
            used.setdefault(key, []).extend(
                (start // 8, (stop + 7) // 8) for start, stop in segments
            )
            self._mark(form.content, segments, container, used)
            return

        if isinstance(form, ak.forms.IndexedForm):
            key = self._key(form, "index")
            itemsize = int(self._index_dtype(form, "index").itemsize)
            used.setdefault(key, []).extend(
                (start * itemsize, stop * itemsize) for start, stop in segments
            )
            index = _asarray(container[key])
            children = _selector_values(index, segments)
            self._mark(form.content, children, container, used)
            return

        if isinstance(form, ak.forms.IndexedOptionForm):
            key = self._key(form, "index")
            itemsize = int(self._index_dtype(form, "index").itemsize)
            used.setdefault(key, []).extend(
                (start * itemsize, stop * itemsize) for start, stop in segments
            )
            index = _asarray(container[key])
            children = _selector_values(index, segments, non_negative=True)
            self._mark(form.content, children, container, used)
            return

        if isinstance(form, ak.forms.ListOffsetForm):
            key = self._key(form, "offsets")
            itemsize = int(self._index_dtype(form, "offsets").itemsize)
            offsets = _asarray(container[key])
            used.setdefault(key, []).extend(
                (start * itemsize, (stop + 1) * itemsize) for start, stop in segments
            )
            children = []
            for start, stop in segments:
                children.extend(
                    (int(offsets[position]), int(offsets[position + 1]))
                    for position in range(start, stop)
                )
            self._mark(form.content, children, container, used)
            return

        if isinstance(form, ak.forms.ListForm):
            starts_key = self._key(form, "starts")
            stops_key = self._key(form, "stops")
            itemsize = int(self._index_dtype(form, "starts").itemsize)
            starts = _asarray(container[starts_key])
            stops = _asarray(container[stops_key])
            used.setdefault(starts_key, []).extend(
                (start * itemsize, stop * itemsize) for start, stop in segments
            )
            used.setdefault(stops_key, []).extend(
                (start * itemsize, stop * itemsize) for start, stop in segments
            )
            children = []
            for start, stop in segments:
                children.extend(
                    (int(starts[position]), int(stops[position]))
                    for position in range(start, stop)
                )
            self._mark(form.content, children, container, used)
            return

        if isinstance(form, ak.forms.RegularForm):
            size = int(form.size)
            self._mark(
                form.content,
                [(start * size, stop * size) for start, stop in segments],
                container,
                used,
            )
            return

        if isinstance(form, ak.forms.RecordForm):
            for content in form.contents:
                self._mark(content, segments, container, used)
            return

        if isinstance(form, ak.forms.UnionForm):
            tags_key = self._key(form, "tags")
            index_key = self._key(form, "index")
            tags_itemsize = int(self._index_dtype(form, "tags").itemsize)
            index_itemsize = int(self._index_dtype(form, "index").itemsize)
            tags = _asarray(container[tags_key])
            index = _asarray(container[index_key])
            used.setdefault(tags_key, []).extend(
                (start * tags_itemsize, stop * tags_itemsize)
                for start, stop in segments
            )
            used.setdefault(index_key, []).extend(
                (start * index_itemsize, stop * index_itemsize)
                for start, stop in segments
            )
            for branch, content in enumerate(form.contents):
                children = []
                for start, stop in segments:
                    for position in range(start, stop):
                        if int(tags[position]) == branch:
                            value = int(index[position])
                            children.append((value, value + 1))
                self._mark(content, children, container, used)
            return

        raise AssertionError(f"unexpected form node type {type(form)!r}")


def _children(form):
    if isinstance(form, (ak.forms.RecordForm, ak.forms.UnionForm)):
        return list(form.contents)
    content = getattr(form, "content", None)
    return [content] if content is not None else []


def _prod(shape):
    out = 1
    for item in shape:
        out *= int(item)
    return out


def _selector_values(index, segments, *, non_negative=False):
    values = []
    for start, stop in segments:
        for position in range(start, stop):
            value = int(index[position])
            if non_negative and value < 0:
                continue
            values.append(value)
    return _compress(values)


def _compress(values):
    values = sorted(set(values))
    out = []
    for value in values:
        if out and value == out[-1][1]:
            out[-1] = (out[-1][0], value + 1)
        else:
            out.append((value, value + 1))
    return out


def _clip_ranges(ranges, nbytes):
    out = []
    for start, stop in ranges:
        start = max(0, min(int(start), nbytes))
        stop = max(0, min(int(stop), nbytes))
        if stop > start:
            out.append((start, stop))
    return out


def _merge_ranges(ranges):
    ranges = sorted(ranges)
    out = []
    for start, stop in ranges:
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], stop))
        else:
            out.append((start, stop))
    return out


def _subtract_ranges(ranges, remove):
    merged = _merge_ranges(_clip_ranges(ranges, max((s for _, s in ranges), default=0)))
    remove = _merge_ranges(remove)
    out = []
    for start, stop in merged:
        pieces = [(start, stop)]
        for rstart, rstop in remove:
            next_pieces = []
            for pstart, pstop in pieces:
                if rstop <= pstart or rstart >= pstop:
                    next_pieces.append((pstart, pstop))
                else:
                    if pstart < rstart:
                        next_pieces.append((pstart, rstart))
                    if rstop < pstop:
                        next_pieces.append((rstop, pstop))
            pieces = next_pieces
        out.extend(pieces)
    return tuple(_merge_ranges(out))
