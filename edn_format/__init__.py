# -*- coding: utf-8 -*-
from __future__ import absolute_import, division, print_function, unicode_literals

from .edn_lex import Keyword, MetadataValue, Symbol
from .edn_parse import parse as loads, parse_all as loads_all
from .edn_parse import add_tag, remove_tag, tag, TaggedElement
from .edn_dump import dump as dumps
from .edn_dump import (
    NamespaceShorthand,
    NamespaceShorthandTable,
    ShorthandCandidate,
    ShorthandTable,
    choose_shortest,
    dumps_with_shorthand,
    dump_with_namespace_shorthand,
)
from .exceptions import EDNDecodeError
from .immutable_dict import ImmutableDict
from .immutable_list import ImmutableList
from .char import Char

__all__ = (
    'ImmutableList',
    'ImmutableDict',
    'Keyword',
    'MetadataValue',
    'Symbol',
    'Char',
    'TaggedElement',
    'EDNDecodeError',
    'add_tag',
    'dumps',
    'loads',
    'loads_all',
    'remove_tag',
    'tag',
    'NamespaceShorthand',
    'NamespaceShorthandTable',
    'ShorthandCandidate',
    'ShorthandTable',
    'choose_shortest',
    'dumps_with_shorthand',
    'dump_with_namespace_shorthand',
)
