from functools import lru_cache
from typing import Optional, Tuple, Union

# A signed 32 bit header can hold counts up to 2**31 - 1.  Lengths of
# at least 2**31 are split into an X231 header (whose count is the
# negative quotient) and the ordinary keyword header (whose count is
# the remainder, i.e. the low count).  In particular n == 2**31 is
# encoded as high count -1 and low count 0.
X231_SCALE = 1 << 31


def split_x231_length(length: int) -> Optional[Tuple[int, int]]:
    """
    Split an element count into the two signed header counts used by
    the X231 extension.

    :param length: The total number of elements.
    :returns: ``(high_count, low_count)`` for lengths that need the
        X231 two-header layout (``length >= 2**31``), otherwise
        ``None`` meaning a single signed 32 bit header is sufficient.
        The high count is ``-(length // 2**31)`` and the low count is
        ``length % 2**31``.  Negative inputs are passed through as
        ordinary signed counts (this is how the X231 high word itself
        is written).
    """
    if length < X231_SCALE:
        return None
    return -(length // X231_SCALE), length % X231_SCALE


def join_x231_length(high_count: int, low_count: int) -> int:
    """
    Recombine the counts of an X231 header pair.

    The X231 header carries ``-(length // 2**31)`` as a signed count,
    so multiplying it by ``-2**31`` recovers the high part which is
    then added to the low count of the following same-keyword header.
    """
    return high_count * (-X231_SCALE) + low_count


def group_len(type_keyword: bytes) -> int:
    """
    The length of element groups in unformatted arrays.
    """
    if type_keyword[0:1] == b"C":
        return 105
    else:
        return 1000


# The number of bytes for each
# res type except C0nn which varies
static_item_sizes = {
    b"INTE": 4,
    b"REAL": 4,
    b"LOGI": 4,
    b"DOUB": 8,
    b"CHAR": 8,
    b"MESS": 0,
    b"X231": 0,
}


@lru_cache
def item_size(type_keyword: bytes) -> Union[int, None]:
    """
    :returns: The number of bytes for each element in an
        res array of the given res type.
    """
    if type_keyword[0:2] == b"C0":
        return int(type_keyword[2:4].decode("ascii"))
    return static_item_sizes.get(type_keyword)


@lru_cache
def bytes_in_array(array_length: int, item_type: bytes) -> Union[int, None]:
    """
    :param array_length: Number of items in the array
    :param item_type: Type of items in the array
    :returns: Number of bytes used to store an array of
        given type and length
    """
    g_len = group_len(item_type)
    full_groups = array_length // g_len

    size = item_size(item_type)
    if size is None:
        return None

    if array_length % g_len:
        return (full_groups + 1) * 8 + array_length * size
    else:
        return full_groups * 8 + array_length * size
