# -*- coding: utf-8 -*-

"""Compatibility import for ring slicing."""

from .slicing import (  # noqa: F401
    ArchiveIndex,
    FeatureEntry,
    PolygonEntry,
    RingEntry,
    SliceError,
    SliceResult,
    slice_ring,
    slice_ring_info,
)

__all__ = [
    'ArchiveIndex',
    'FeatureEntry',
    'PolygonEntry',
    'RingEntry',
    'SliceError',
    'SliceResult',
    'slice_ring',
    'slice_ring_info',
]
