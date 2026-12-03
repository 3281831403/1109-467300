"""Convenience entry point for the goods-name autocomplete index.

Re-exports the public API of :mod:`pyuca.autocomplete` for harnesses and
callers that expect a root-level ``solution`` module.
"""

from pyuca.autocomplete import (
    CompletionItem,
    CompletionResult,
    GoodsNameIndex,
    IndexRecord,
    autocomplete_goods_names,
    build_index_from_file,
    primary_weights,
)

ProductNameIndex = GoodsNameIndex
AutocompleteIndex = GoodsNameIndex

__all__ = [
    "GoodsNameIndex",
    "ProductNameIndex",
    "AutocompleteIndex",
    "CompletionItem",
    "CompletionResult",
    "IndexRecord",
    "autocomplete_goods_names",
    "build_index_from_file",
    "primary_weights",
]
