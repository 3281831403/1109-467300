from .encode import Encoder
from .decode import Decoder
from .slicing import (ArchiveIndex, SliceError, SliceResult, index_info,
                      slice_ring, slice_ring_info)

__version__ = '2.0.1'


def encode(*args):
    return Encoder().encode(*args)


def decode(*args):
    return Decoder().decode(*args)
