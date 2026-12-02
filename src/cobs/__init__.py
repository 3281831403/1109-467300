"""Consistent Overhead Byte Stuffing (COBS)

Encoding and decoding functions for COBS and variants.

The following sub-modules are provided:

    * ``cobs.cobs`` which implements plain COBS.
    * ``cobs.cobsr`` which implements COBS/Reduced.
    * ``cobs.planning`` which measures outbound frames and rounds.

"""

__all__ = [ 'cobs', 'cobsr', 'planning', ]

#from . import cobs
#from . import cobsr

from ._version import *

from . import planning

