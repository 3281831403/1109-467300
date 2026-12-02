# Copyright (c) 2023, Freja Nordsiek
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:
#
# 1. Redistributions of source code must retain the above copyright
# notice, this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright
# notice, this list of conditions and the following disclaimer in the
# documentation and/or other materials provided with the distribution.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""Version aware read verification of archived Python types.

Archived variables may share the same ``Python.Type`` attribute while
being stored in different, versioned on-disk formats. A marshaller that
only understands one format version may still return *a* value for
another version (for example through ``read_approximate``) while being
unable to perform the fine-grained acceptance checks the format calls
for. The functions in this module identify the format version of each
variable individually and only use marshallers that explicitly declare
support for that version and the requested read mode.

Two read modes are supported.

``'exact'``
    Accurate reading and acceptance through ``TypeMarshaller.read``. A
    variable whose exact reader is unavailable (for instance because its
    required modules are missing) is left unverified instead of being
    silently downgraded.

``'browse'``
    Browse-only reading. Approximate values may be returned through
    ``TypeMarshaller.read_approximate``, but nothing read in this mode is
    ever marked as verified.

Every read is reported with a :class:`ReadReceipt` describing the
discerned format version, the marshaller and read method actually used,
and whichever verification capability was missing when the variable
could not be verified.

"""

from __future__ import annotations

import collections
import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

import h5py

import hdf5storage

from .Marshallers import (
    FORMAT_VERSION_ATTRIBUTE,
    METHOD_READ,
    METHOD_READ_APPROXIMATE,
    READ_MODE_BROWSE,
    READ_MODE_EXACT,
    STATE_UNVERIFIED,
    STATE_VERIFIED,
)
from .utilities import (
    LowLevelFile,
    convert_attribute_to_string,
    read_all_attributes_into,
)

if TYPE_CHECKING:
    from . import MarshallerCollection, Options
    from .Marshallers import TypeMarshaller


@dataclass
class ReadReceipt:
    """Outcome of a version aware read of one variable.

    Attributes
    ----------
    path : str
        The location the variable was read from. It is always retained,
        even when the variable cannot be read or verified.
    type_string : str or None
        The value of the ``Python.Type`` Attribute, or ``None`` if it was
        absent.
    format_version : str or None
        The discernible format version from the
        ``Python.FormatVersion`` Attribute, or ``None`` if no version
        could be discerned.
    read_mode : str
        The read mode that was effectively used, one of ``'exact'`` and
        ``'browse'``.
    verification_state : str
        One of ``'verified'`` and ``'unverified'``.
    read_method : str or None
        The marshaller method that produced :attr:`data`
        (``'read'`` or ``'read_approximate'``), or ``None`` when no read
        was performed.
    marshaller : str or None
        Class name of the marshaller that was selected, or ``None`` if no
        suitable marshaller was found.
    data : object
        The value that was read, or ``None`` when reading was stopped.
    missing_capability : str or None
        Description of the verification capability that was missing when
        the variable is unverified, or ``None`` when it was verified.

    """

    path: str
    type_string: Optional[str]
    format_version: Optional[str]
    read_mode: str
    verification_state: str
    read_method: Optional[str] = None
    marshaller: Optional[str] = None
    data: Any = None
    missing_capability: Optional[str] = None


def _missing_modules(marshaller: "TypeMarshaller") -> str:
    modules = tuple(marshaller.required_parent_modules) + tuple(
        marshaller.required_modules,
    )
    # Preserve order while dropping modules listed as both a parent and
    # a required module.
    modules = tuple(dict.fromkeys(modules))
    if len(modules) == 0:
        return "required modules"
    return "required module(s): " + ", ".join(modules)


def _receipt(
    dsetgrp: h5py.HLObject,
    attributes: collections.defaultdict,
    read_mode: str,
    verification_state: str,
    *,
    read_method: Optional[str] = None,
    marshaller: Optional["TypeMarshaller"] = None,
    data: Any = None,
    missing_capability: Optional[str] = None,
) -> ReadReceipt:
    return ReadReceipt(
        path=dsetgrp.name,
        type_string=convert_attribute_to_string(attributes["Python.Type"]),
        format_version=convert_attribute_to_string(
            attributes[FORMAT_VERSION_ATTRIBUTE],
        ),
        read_mode=read_mode,
        verification_state=verification_state,
        read_method=read_method,
        marshaller=None if marshaller is None else type(marshaller).__name__,
        data=data,
        missing_capability=missing_capability,
    )


def _read_with_marshaller(
    lowfile: LowLevelFile,
    dsetgrp: h5py.HLObject,
    attributes: collections.defaultdict,
    marshaller: "TypeMarshaller",
    has_modules: bool,
    declared_mode: str,
    read_mode: str,
) -> ReadReceipt:
    """Perform the actual read once a marshaller has been selected."""
    if read_mode == READ_MODE_EXACT:
        if not has_modules:
            return _receipt(
                dsetgrp,
                attributes,
                read_mode,
                STATE_UNVERIFIED,
                marshaller=marshaller,
                missing_capability=(
                    "exact reader unavailable; missing "
                    + _missing_modules(marshaller)
                ),
            )
        data = marshaller.read(lowfile, dsetgrp, attributes)
        return _receipt(
            dsetgrp,
            attributes,
            read_mode,
            STATE_VERIFIED,
            read_method=METHOD_READ,
            marshaller=marshaller,
            data=data,
        )

    # Browse mode. An exact-capable marshaller with its modules present
    # may be read accurately, while a browse-only marshaller or one with
    # missing modules goes through the approximate port. Nothing read in
    # this mode is ever verified.
    if has_modules and declared_mode == READ_MODE_EXACT:
        data = marshaller.read(lowfile, dsetgrp, attributes)
        method = METHOD_READ
    else:
        try:
            data = marshaller.read_approximate(lowfile, dsetgrp, attributes)
        except NotImplementedError:
            return _receipt(
                dsetgrp,
                attributes,
                read_mode,
                STATE_UNVERIFIED,
                marshaller=marshaller,
                missing_capability=(
                    "browse reader unavailable; marshaller provides no "
                    "read_approximate implementation and is missing "
                    + _missing_modules(marshaller)
                ),
            )
        method = METHOD_READ_APPROXIMATE
    return _receipt(
        dsetgrp,
        attributes,
        read_mode,
        STATE_UNVERIFIED,
        read_method=method,
        marshaller=marshaller,
        data=data,
        missing_capability="browse-only reads are never accepted as verified",
    )


def verify_read(
    filename: str,
    path: str = "/",
    options: Optional["Options"] = None,
    marshaller_collection: Optional["MarshallerCollection"] = None,
    browse_only: bool = False,
) -> ReadReceipt:
    """Read one variable with format-version aware verification.

    The format version of the variable at `path` is read from the
    ``Python.FormatVersion`` Attribute and a marshaller is selected only
    if it explicitly declares support for that version and the requested
    read mode. In exact mode, a variable is left unverified rather than
    silently downgraded when its accurate reader is unavailable. In
    browse mode, approximate values may be returned but the result is
    never marked as verified.

    Parameters
    ----------
    filename : str
        Path to the HDF5 file.
    path : str, optional
        Location of the variable inside the file. The default is ``'/'``.
    options : hdf5storage.Options or None, optional
        Options supplying the :class:`~hdf5storage.MarshallerCollection`
        and the browse-only switch. If ``None``, default options are
        constructed from `marshaller_collection` and `browse_only`.
    marshaller_collection : hdf5storage.MarshallerCollection or None, optional
        Collection of approved readers. Ignored when `options` is given.
        The default collection is used when ``None``.
    browse_only : bool, optional
        When ``True``, force browse-only reading. Defaults to ``False``,
        in which case the ``browse_only_reads`` flag of `options` (if
        given) decides. Passing an `options` object is never modified by
        this argument.

    Returns
    -------
    receipt : ReadReceipt
        The read outcome, including the discerned format version, the
        selected marshaller and read method, and any missing
        verification capability.

    Raises
    ------
    KeyError
        If `path` cannot be found in the file.
    TypeError
        If an argument has an invalid type.
    ValueError
        If an invalid read mode is configured.

    See Also
    --------
    ReadReceipt
    hdf5storage.Marshallers.TypeMarshaller.format_version_readers

    """
    if options is None:
        options = hdf5storage.Options(
            matlab_compatible=False,
            marshaller_collection=marshaller_collection,
            browse_only_reads=browse_only,
        )
    elif browse_only and not options.browse_only_reads:
        # Use a shallow copy so the caller's Options are never mutated.
        options = copy.copy(options)
        options.browse_only_reads = True

    read_mode = READ_MODE_BROWSE if options.browse_only_reads else READ_MODE_EXACT

    with h5py.File(filename, mode="r") as f:
        dsetgrp = f.get(path)
        if dsetgrp is None:
            raise KeyError("Could not find " + path)

        attributes: collections.defaultdict = collections.defaultdict(type(None))
        read_all_attributes_into(dsetgrp.attrs, attributes)
        type_string = convert_attribute_to_string(attributes["Python.Type"])
        format_version = convert_attribute_to_string(
            attributes[FORMAT_VERSION_ATTRIBUTE],
        )

        if type_string is None:
            return ReadReceipt(
                path=dsetgrp.name,
                type_string=None,
                format_version=format_version,
                read_mode=read_mode,
                verification_state=STATE_UNVERIFIED,
                missing_capability=(
                    "Python.Type attribute is absent; no type could be identified"
                ),
            )

        if format_version is None:
            # Keep the original location and the unverified state, but do
            # not attempt a read.
            return ReadReceipt(
                path=dsetgrp.name,
                type_string=type_string,
                format_version=None,
                read_mode=read_mode,
                verification_state=STATE_UNVERIFIED,
                missing_capability=(
                    "no discernible "
                    + FORMAT_VERSION_ATTRIBUTE
                    + " attribute; format version cannot be identified"
                ),
            )

        lowfile = LowLevelFile(f, options)
        marshaller, has_modules, declared_mode = options.marshaller_collection.\
            query_versioned_marshaller(type_string, format_version, read_mode)
        if marshaller is None:
            return _receipt(
                dsetgrp,
                attributes,
                read_mode,
                STATE_UNVERIFIED,
                missing_capability=(
                    "no approved "
                    + read_mode
                    + " reader declaring "
                    + FORMAT_VERSION_ATTRIBUTE
                    + " "
                    + format_version
                ),
            )

        return _read_with_marshaller(
            lowfile,
            dsetgrp,
            attributes,
            marshaller,
            has_modules,
            declared_mode,
            read_mode,
        )
