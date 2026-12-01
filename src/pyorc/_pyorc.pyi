"""_pyorc c++ extension"""

from types import GenericAlias
from typing import TypeVar, Generic, Any

from collections.abc import Iterable

from .enums import CompressionKind, CompressionStrategy, StructRepr
from .typedescription import TypeDescription

__all__ = ["reader", "stripe", "writer"]

T = TypeVar("T")

class reader(Generic[T]):
    def __init__(
        self,
        fileo: object,
        batch_size: int = 1024,
        col_indices: list[int] | None = None,
        col_names: list[str] | None = None,
        timezone: object = None,
        struct_repr: int = StructRepr.TUPLE,
        conv: object = None,
        predicate: object = None,
        null_value: object = None,
    ) -> None: ...
    def __iter__(self) -> reader[T]: ...
    def __len__(self) -> int: ...
    def __next__(self) -> T: ...
    def __class_getitem__(cls, item: Any, /) -> GenericAlias: ...
    def _statistics(self, col_idx: int) -> tuple[dict[str, Any], ...]: ...
    def read(self, num: int = -1) -> list[T]: ...
    def seek(self, row: int, whence: int = 0) -> int: ...
    @property
    def bytes_lengths(self) -> dict[str, int]:
        """
        :type: dict
        """

    @property
    def compression(self) -> int:
        """
        :type: int
        """

    @property
    def compression_block_size(self) -> int:
        """
        :type: int
        """

    @property
    def current_row(self) -> int:
        """
        :type: int
        """

    @property
    def format_version(self) -> tuple[int, int]:
        """
        :type: tuple
        """

    @property
    def num_of_stripes(self) -> int:
        """
        :type: int
        """

    @property
    def row_index_stride(self) -> int:
        """
        :type: int
        """

    @property
    def schema(self) -> TypeDescription:
        """
        :type: TypeDescription
        """

    @property
    def selected_schema(self) -> TypeDescription:
        """
        :type: TypeDescription
        """

    @property
    def software_version(self) -> str:
        """
        :type: str
        """

    @property
    def user_metadata(self) -> dict[str, bytes]:
        """
        :type: dict
        """

    @property
    def writer_id(self) -> int:
        """
        :type: int
        """

    @property
    def writer_version(self) -> int:
        """
        :type: int
        """
    pass

class stripe(Generic[T]):
    def __init__(self, reader: reader[T], stripe_idx: int) -> None: ...
    def __iter__(self) -> stripe[T]: ...
    def __len__(self) -> int: ...
    def __next__(self) -> T: ...
    def __class_getitem__(cls, item: Any, /) -> GenericAlias: ...
    def _statistics(self, col_idx: int) -> tuple[dict[str, Any], ...]: ...
    def read(self, num: int = -1) -> list[T]: ...
    def seek(self, row: int, whence: int = 0) -> int: ...
    @property
    def bloom_filter_columns(self) -> tuple[int, ...]:
        """
        :type: tuple
        """

    @property
    def bytes_length(self) -> int:
        """
        :type: int
        """

    @property
    def bytes_offset(self) -> int:
        """
        :type: int
        """

    @property
    def current_row(self) -> int:
        """
        :type: int
        """

    @property
    def row_offset(self) -> int:
        """
        :type: int
        """

    @property
    def writer_timezone(self) -> str:
        """
        :type: str
        """
    pass

class writer(Generic[T]):
    def __init__(
        self,
        fileo: object,
        schema: object,
        batch_size: int = 1024,
        stripe_size: int = 67108864,
        row_index_stride: int = 10000,
        compression: int = CompressionKind.ZLIB,
        compression_strategy: int = CompressionStrategy.SPEED,
        compression_block_size: int = 65536,
        bloom_filter_columns: set[int] | None = None,
        bloom_filter_fpp: float = 0.05,
        timezone: object = None,
        struct_repr: int = StructRepr.TUPLE,
        conv: object = None,
        padding_tolerance: float = 0.0,
        dict_key_size_threshold: float = 0.0,
        null_value: object = None,
        memory_block_size: int = 65536,
        reject_bad_rows: bool = False,
    ) -> None: ...
    def __class_getitem__(cls, item: Any, /) -> GenericAlias: ...
    def _add_user_metadata(self, key: str, value: bytes) -> None: ...
    def close(self) -> None: ...
    def write(self, row: T) -> object: ...
    def _write_raise(self, row: T) -> None: ...
    def writerows(self, rows: Iterable[T]) -> int: ...
    def _writerows_raise(self, rows: Iterable[T]) -> int: ...
    def write_with_rejects(self, rows: Iterable[T]) -> list[dict[str, object]]: ...
    def _rejected_rows(self) -> list[dict[str, object]]: ...
    def _accepted_rows(self) -> list[dict[str, object]]: ...
    def _last_rejected_row(self) -> dict[str, object] | None: ...
    @property
    def reject_bad_rows(self) -> bool: ...
    def write_intermediate_footer(self) -> int: ...
    @property
    def current_row(self) -> int:
        """
        :type: int
        """
    pass

def _orc_version() -> str:
    pass

def _protobuf_version() -> str:
    pass

def _schema_from_string(arg0: str) -> TypeDescription:
    pass
