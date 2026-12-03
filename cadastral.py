"""Top-level compatibility shim for ``import cadastral``.

The cadastral batch-withdrawal implementation lives in :mod:`rtree.cadastral`.
This module re-exports its public API so callers can use either import path.
"""

from rtree.cadastral import (  # noqa: F401
    BatchResult,
    BatchTransaction,
    CadastralCatalog,
    CadastralWithdrawal,
    LineOutcome,
    UnconfirmedItem,
    WithdrawalError,
    WithdrawalItem,
    WithdrawalOrder,
    apply_withdrawal_order,
    assign_record_number,
    batch_withdraw,
    batch_withdraw_records,
    inspect_catalog,
    load_order,
    main,
    withdraw_batch,
    withdraw_order,
    withdraw_records,
)
