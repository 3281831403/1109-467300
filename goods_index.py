"""Top-level entry point for the pyuca goods-name autocomplete index.

The implementation lives in :mod:`pyuca.autocomplete`; this module re-exports
the public query entry points so callers can import the index directly from
the repository root::

    from goods_index import GoodsNameIndex

    index = GoodsNameIndex.build(
        [("R1", "chips"), ("R2", "cedar"), ("R3", "ßock")],
        table_path="custom-allkeys.txt",
        page_size=64,
    )
    result = index.query("c")
    for item in result.items:
        print(item.record_id, item.name, item.prefix,
              [hex(weight) for weight in item.primary_weights])

    index.save("goods-index")
    reopened = GoodsNameIndex.open("goods-index")
"""

from pyuca.autocomplete import (
    CompletionItem,
    CompletionResult,
    GoodsNameIndex,
    IndexRecord,
    autocomplete_goods_names,
    build_index_from_file,
    coerce_roster,
    primary_weights,
    resolve_collator,
)

ProductNameIndex = GoodsNameIndex
AutocompleteIndex = GoodsNameIndex
build_goods_index = GoodsNameIndex.build
query_goods_names = autocomplete_goods_names

__all__ = [
    "GoodsNameIndex",
    "ProductNameIndex",
    "AutocompleteIndex",
    "CompletionItem",
    "CompletionResult",
    "IndexRecord",
    "autocomplete_goods_names",
    "build_goods_index",
    "query_goods_names",
    "build_index_from_file",
    "coerce_roster",
    "primary_weights",
    "resolve_collator",
]
