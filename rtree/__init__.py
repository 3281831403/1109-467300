"""
# rtree

Rtree provides Python bindings to libspatialindex for quick
hyperrectangular intersection queries.
"""

from __future__ import annotations

__version__ = "1.4.1"

from .index import Index, Rtree  # noqa

__all__ = [
    "Index",
    "Rtree",
    "withdraw_batch",
    "batch_withdraw",
    "CadastralCatalog",
    "WithdrawalOrder",
    "WithdrawalItem",
    "BatchResult",
]

_CADASTRAL_EXPORTS = {
    "withdraw_batch",
    "batch_withdraw",
    "apply_withdrawal_order",
    "withdraw_order",
    "CadastralCatalog",
    "WithdrawalOrder",
    "WithdrawalItem",
    "BatchResult",
    "BatchTransaction",
}


def __getattr__(name: str):
    if name in _CADASTRAL_EXPORTS:
        from . import cadastral

        return getattr(cadastral, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
