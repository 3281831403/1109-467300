# -*- coding: utf-8 -*-
"""Thin re-export of the bundled ``edn_format`` reader primitives."""
from __future__ import absolute_import, division, print_function, unicode_literals

from edn_format import loads, dumps, add_tag, remove_tag
from edn_format import Keyword, Symbol, Char, TaggedElement
from edn_format import ImmutableDict, ImmutableList
from edn_format.edn_lex import lex

__all__ = (
    "loads", "dumps", "add_tag", "remove_tag", "Keyword", "Symbol",
    "Char", "TaggedElement", "ImmutableDict", "ImmutableList", "lex",
)
