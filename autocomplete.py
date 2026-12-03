"""Root-level entry point for the goods-name autocomplete index.

The canonical implementation is :mod:`pyuca.autocomplete`; this module
re-exports its public API so callers can use ``import autocomplete`` from the
repository root, and also supports ``python -m autocomplete`` on a roster
index directory through :func:`main`.
"""

from pyuca.autocomplete import (
    CompletionItem,
    CompletionResult,
    GoodsNameIndex,
    IndexRecord,
    autocomplete_goods_names,
    build_index_from_file,
    main,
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
    "main",
]

if __name__ == "__main__":
    raise SystemExit(main())
