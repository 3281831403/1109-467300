# BSD 3-Clause License; see https://github.com/scikit-hep/awkward/blob/main/LICENSE

from __future__ import annotations

import awkward as ak
from awkward._dispatch import high_level_function
from awkward._buffer_patch import BufferPatch

__all__ = (
    "patch_buffers",
    "to_buffer_patch",
    "from_buffer_patch",
    "apply_buffer_patch",
    "to_buffers_patch",
    "from_buffers_patch",
)


@high_level_function()
def patch_buffers(
    form,
    length,
    container,
    edits=(),
    *,
    protect=(),
    reuse=None,
    buffer_key="{form_key}-{attribute}",
    container_out=None,
):
    """Edit selected logical positions of an archived array without re-encoding.

    The Form and the unedited buffers stay valid; when a selector can isolate
    the edited value, only that selector entry is rewritten and the new value
    is appended to its data buffer.  Other logical positions that alias the
    same buffer keep reading the original values.  When no selector can
    isolate the value, the leaf buffer is copied with only the edited element
    changed.

    Args:
        form (#ak.forms.Form or str/dict equivalent): The archived Form.
        length (int): Length of the archived array.
        container (Mapping): Buffer names to arrays, as from #ak.to_buffers.
        edits (Mapping or iterable): ``(path, value)`` pairs.  A path is a
            tuple of field names and integer positions.
        protect (iterable of paths): Positions that must keep their original
            values; the patch is rejected if any would change.
        reuse (iterable of buffer keys): Original buffers the patch may keep
            referencing.  When omitted, every unedited buffer may be reused;
            when given, a rewrite outside this set is rejected.
        buffer_key (str or callable): Buffer key format, as in
            #ak.to_buffers.
        container_out (MutableMapping or None): If given, receives the patched
            container.

    Returns:
        A #ak._buffer_patch.BufferPatch.  ``patch.retained`` lists the original
        byte ranges that survive unchanged, ``patch.appended`` the new values
        and their byte cost, and ``patch.indexes`` the selector entries
        rewritten.  ``patch.apply(container)`` reconstitutes the patched array
        with the original Form.
    """
    yield ()

    return _impl(
        form,
        length,
        container,
        edits,
        protect=protect,
        reuse=reuse,
        buffer_key=buffer_key,
        container_out=container_out,
    )


def _impl(
    form,
    length,
    container,
    edits=(),
    *,
    protect=(),
    reuse=None,
    buffer_key="{form_key}-{attribute}",
    container_out=None,
):
    if isinstance(form, str):
        form = ak.forms.from_json(form)
    elif isinstance(form, dict):
        form = ak.forms.from_dict(form)
    elif not isinstance(form, ak.forms.Form):
        raise TypeError(
            "'form' must be a Form or its Python dict/JSON string representation"
        )

    patch = ak._buffer_patch.buffer_patch(
        form,
        length,
        container,
        edits,
        protect=protect,
        reuse=reuse,
        buffer_key=buffer_key,
    )

    if container_out is not None:
        container_out.update(patch.container(container))

    return patch


@high_level_function()
def to_buffer_patch(
    array,
    *,
    edits=(),
    protect=(),
    reuse=None,
    buffer_key="{form_key}-{attribute}",
):
    """Decompose ``array`` and immediately patch it.

    This is the shortest path from an in-memory array to a #BufferPatch; the
    resulting patch applies to the ``(form, length, container)`` returned by
    #ak.to_buffers for the same ``buffer_key``.
    """
    yield (array,)

    return _to_impl(
        array,
        edits=edits,
        protect=protect,
        reuse=reuse,
        buffer_key=buffer_key,
    )


def _to_impl(
    array,
    *,
    edits=(),
    protect=(),
    reuse=None,
    buffer_key="{form_key}-{attribute}",
):
    layout = ak.operations.to_layout(
        array, allow_record=False, primitive_policy="error"
    )
    form, length, container = ak._do.to_buffers(
        layout, buffer_key=buffer_key, form_key="node{id}"
    )
    return _impl(
        form,
        length,
        container,
        edits,
        protect=protect,
        reuse=reuse,
        buffer_key=buffer_key,
    )


def from_buffer_patch(
    patch: BufferPatch,
    container=None,
    *,
    highlevel=True,
    behavior=None,
    attrs=None,
):
    """Apply a #BufferPatch with the original Form.

    ``container`` is the original buffer mapping the patch was built against;
    it may be omitted when the patch carries it.
    """
    if not isinstance(patch, BufferPatch):
        raise TypeError("'patch' must be a BufferPatch")
    return patch.apply(
        container, highlevel=highlevel, behavior=behavior, attrs=attrs
    )


def apply_buffer_patch(
    patch: BufferPatch,
    container=None,
    *,
    highlevel=True,
    behavior=None,
    attrs=None,
):
    """Alias of #ak.from_buffer_patch."""
    return from_buffer_patch(
        patch,
        container,
        highlevel=highlevel,
        behavior=behavior,
        attrs=attrs,
    )


# Descriptive aliases: a patch is produced from and consumed with buffers.
to_buffers_patch = to_buffer_patch
from_buffers_patch = from_buffer_patch
