from .encode import Encoder
from .decode import Decoder
from .sidecar import (GeobufSidecarError, HeightLocalizationError,
                      HeightSidecar, RingClosureConflictError,
                      SidecarFormatError, SidecarMismatchError,
                      SidecarPairingReport, apply_sidecar, pairing_report,
                      select_sidecar, verify_sidecar)

__version__ = '2.0.1'


def encode(data, precision=6, dim=2, sidecar=False):
    return Encoder().encode(data, precision=precision, dim=dim,
                            sidecar=sidecar)


def decode(data, sidecar=None):
    return Decoder().decode(data, sidecar=sidecar)
