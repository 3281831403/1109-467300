# -*- coding: utf-8 -*-
"""
Opt-in ``#:namespace{...}`` map-namespace shorthand dumping.

The implementation lives with the rest of the writer in
:mod:`edn_format.edn_dump`; this module re-exports the public surface so
callers can import the candidate table and selection helpers by name.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from .edn_dump import (
    NamespaceShorthand,
    NamespaceShorthandTable,
    ShorthandCandidate,
    ShorthandTable,
    choose_shortest,
    coerce_shorthand_table,
    dump_with_namespace_shorthand,
    dumps_with_shorthand,
    select_shortest_rendering,
    utf8_byte_length,
)

__all__ = (
    'NamespaceShorthand',
    'NamespaceShorthandTable',
    'ShorthandCandidate',
    'ShorthandTable',
    'choose_shortest',
    'coerce_shorthand_table',
    'dump_with_namespace_shorthand',
    'dumps_with_shorthand',
    'select_shortest_rendering',
    'utf8_byte_length',
)
