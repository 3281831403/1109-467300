"""rdata: Read R datasets from Python."""
from __future__ import annotations

from importlib.resources import files
from typing import TYPE_CHECKING, Final

from . import conversion as conversion, parser as parser, testing as testing
from ._number_check import (
    NumberColumn as NumberColumn,
    NumberSeries as NumberSeries,
    RowCheckResult as RowCheckResult,
    RowQuery as RowQuery,
    RowSample as RowSample,
    check_row_numbers as check_row_numbers,
    label_text as label_text,
    number_column as number_column,
    read_number_column as read_number_column,
)
from ._read import read_rda as read_rda, read_rds as read_rds
from ._write import write_rda as write_rda, write_rds as write_rds

if TYPE_CHECKING:
    from .parser._parser import Traversable


def _get_test_data_path() -> Traversable:
    return files(__name__) / "tests" / "data"


TESTDATA_PATH: Final[Traversable] = _get_test_data_path()
"""
Path of the test data.

"""

__version__ = "1.1.1.dev0"
