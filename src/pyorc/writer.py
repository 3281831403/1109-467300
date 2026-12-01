import copy
from collections.abc import Collection, Iterable
from typing import Any, BinaryIO, Generic, TYPE_CHECKING


from pyorc._pyorc import writer

from .converters import DEFAULT_CONVERTERS, ORCConverter
from .enums import CompressionKind, CompressionStrategy, StructRepr, TypeKind
from .typedescription import TypeDescription

import zoneinfo

if TYPE_CHECKING:
    from typing_extensions import TypeVar

    T = TypeVar("T", default=Any)
else:
    from typing import TypeVar

    T = TypeVar("T")

_ON_ERROR_RAISE = "raise"
_ON_ERROR_REJECT = "reject"
_RAISE_ALIASES = {"raise", "strict", "error"}
_REJECT_ALIASES = {"reject", "skip", "ignore", "return", "collect", "discard"}


class _Record(dict):
    """Per-row receipt/rejection that supports both item and attribute access."""

    def __call__(self) -> dict[str, Any]:
        return self

    def __getattr__(self, name: str) -> Any:
        aliases = {
            "error": "exception",
            "field": "column",
            "original_row": "row",
            "position": "orc_row",
            "row_number": "orc_row",
            "success": "accepted",
        }
        key = aliases.get(name, name)
        try:
            return self[key]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class _ResultDict(_Record):
    pass


class _ResultList(list):
    def __call__(self) -> list[Any]:
        return self

    @property
    def rejected(self) -> list[_Record]:
        return [item for item in self if not item.get("accepted", False)]

    @property
    def accepted(self) -> list[_Record]:
        return [item for item in self if item.get("accepted", False)]

    @property
    def receipts(self) -> list[_Record]:
        return self.accepted

    @property
    def orc_rows(self) -> list[int]:
        return [item["orc_row"] for item in self.accepted]

    @property
    def errors(self) -> list[_Record]:
        return self.rejected


class Writer(writer[T], Generic[T]):
    def __init__(
        self,
        fileo: BinaryIO,
        schema: str | TypeDescription,
        batch_size: int = 1024,
        stripe_size: int = 67108864,
        row_index_stride: int = 10000,
        compression: CompressionKind = CompressionKind.ZLIB,
        compression_strategy: CompressionStrategy = CompressionStrategy.SPEED,
        compression_block_size: int = 65536,
        bloom_filter_columns: Collection[str | int] | None = None,
        bloom_filter_fpp: float = 0.05,
        timezone: zoneinfo.ZoneInfo = zoneinfo.ZoneInfo("UTC"),
        struct_repr: StructRepr = StructRepr.TUPLE,
        converters: dict[TypeKind, type[ORCConverter]] | None = None,
        padding_tolerance: float = 0.0,
        dict_key_size_threshold: float = 0.0,
        null_value: Any = None,
        memory_block_size: int = 65536,
        on_error: str | None = None,
        reject_bad_rows: bool | None = None,
    ) -> None:
        if isinstance(schema, str):
            schema = TypeDescription.from_string(schema)
        elif not isinstance(schema, TypeDescription):
            raise TypeError("Invalid `schema` type, must be string or TypeDescription")
        if 0.0 >= bloom_filter_fpp or bloom_filter_fpp >= 1.0:
            raise ValueError("False positive probability should be > 0.0 & < 1.0")
        if reject_bad_rows is not None:
            on_error = _ON_ERROR_REJECT if reject_bad_rows else _ON_ERROR_RAISE
        self.__on_error = self.__check_on_error(on_error)
        reject_bad_rows = self.__on_error == _ON_ERROR_REJECT
        self.__schema = schema
        self.__user_metadata: dict[str, bytes] = {}
        comp = CompressionKind(compression)
        comp_strat = CompressionStrategy(compression_strategy)
        bf_set: set[int] = set()
        if bloom_filter_columns:
            if any(not isinstance(item, (int, str)) for item in bloom_filter_columns):
                raise ValueError(
                    "All items in `bloom_filter_columns` mut be string or int"
                )
            for item in bloom_filter_columns:
                if isinstance(item, int):
                    bf_set.add(item)
                elif isinstance(item, str):
                    bf_set.add(self.__schema.find_column_id(item))
        conv = None
        if converters:
            conv = DEFAULT_CONVERTERS.copy()
            conv.update(converters)
        else:
            conv = converters
        super().__init__(
            fileo,
            self.__schema,
            batch_size,
            stripe_size,
            row_index_stride,
            comp,
            comp_strat,
            compression_block_size,
            bf_set,
            bloom_filter_fpp,
            timezone,
            struct_repr,
            conv,
            padding_tolerance,
            dict_key_size_threshold,
            null_value,
            memory_block_size,
            reject_bad_rows,
        )

    @staticmethod
    def __check_on_error(on_error: str | None) -> str:
        if on_error is None or on_error in _RAISE_ALIASES:
            return _ON_ERROR_RAISE
        if on_error in _REJECT_ALIASES:
            return _ON_ERROR_REJECT
        raise ValueError("`on_error` must be either 'raise' or 'reject'")

    def __enter__(self) -> "Writer[T]":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        for key, val in self.__user_metadata.items():
            super()._add_user_metadata(key, val)
        super().close()

    @property
    def schema(self) -> TypeDescription:
        return copy.deepcopy(self.__schema)

    @property
    def on_error(self) -> str:
        return self.__on_error

    @property
    def mode(self) -> str:
        return self.__on_error

    @property
    def reject_bad_rows(self) -> bool:
        return self.__on_error == _ON_ERROR_REJECT

    @property
    def on_error_mode(self) -> str:
        return self.__on_error

    @property
    def rejected_rows(self) -> _ResultList:
        return _ResultList(_ResultDict(row) for row in super()._rejected_rows())

    @property
    def bad_rows(self) -> _ResultList:
        return self.rejected_rows

    @property
    def receipts(self) -> _ResultList:
        return _ResultList(_ResultDict(row) for row in super()._accepted_rows())

    @property
    def accepted_rows(self) -> _ResultList:
        return self.receipts

    @property
    def last_rejected_row(self) -> _ResultDict | None:
        row = super()._last_rejected_row()
        return None if row is None else _ResultDict(row)

    def find_column(self, column: str | int) -> int:
        if isinstance(column, int):
            return column
        return self.__schema.find_column_id(column)

    def column_id(self, column: str | int) -> int:
        return self.find_column(column)

    def write(self, row: Any, on_error: str | None = None) -> dict[str, Any] | None:
        mode = self.__check_on_error(on_error) if on_error is not None else self.__on_error
        if mode == _ON_ERROR_REJECT:
            return _ResultDict(super().write_with_rejects([row])[0])
        super()._write_raise(row)
        return None

    def writerows(
        self, rows: Iterable[Any], on_error: str | None = None
    ) -> list[dict[str, Any]] | int:
        mode = self.__check_on_error(on_error) if on_error is not None else self.__on_error
        if mode == _ON_ERROR_REJECT:
            return _ResultList(
                _ResultDict(item) for item in super().write_with_rejects(rows)
            )
        return super()._writerows_raise(rows)  # type: ignore[no-any-return]

    def write_with_rejects(self, rows: Iterable[Any]) -> _ResultList:
        return _ResultList(
            _ResultDict(item) for item in super().write_with_rejects(rows)
        )

    def writerows_with_rejects(self, rows: Iterable[Any]) -> _ResultList:
        return self.write_with_rejects(rows)

    def set_user_metadata(self, **kwargs: bytes) -> None:
        for key, val in kwargs.items():
            if not isinstance(val, bytes):
                raise TypeError(
                    "All values must be bytes, key '{0}' is {1}".format(key, type(val))
                )
            self.__user_metadata[key] = val
