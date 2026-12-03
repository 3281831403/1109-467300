"""Axis-view layout checker for NPY archives.

The device archive stores data in C order with axis order
``(time, station, component)``.  Reports want to reinterpret the *same*
bytes through a different axis permutation and/or Fortran marker without
rewriting the payload.  This package checks, using the same growth-axis
contract as ``npy-append-array`` (C order grows axis 0, Fortran order
grows the last axis), whether such a view header is a stable alias across
append batches.

Public entry points
-------------------
- :func:`read_npy_header` -- parse a real ``.npy`` header without loading
  the payload.
- :func:`run_manifest` -- verify a JSON checklist of moments/batches and
  candidate views.
- Command line: ``python -m axisview_check.cli header FILE`` /
  ``python -m axisview_check.cli verify MANIFEST``.
"""

from .npy_header import NpyHeader, read_npy_header
from .layout import (
    ViewSpec,
    ViewVerdict,
    AddressWitness,
    StageShape,
    evaluate_view,
    canonical_element_index,
    view_element_index,
    view_layout,
    growth_axis_for_order,
    canonical_slab_elements,
)
from .manifest import ManifestResult, run_manifest, load_manifest

__all__ = [
    "NpyHeader",
    "read_npy_header",
    "ViewSpec",
    "ViewVerdict",
    "AddressWitness",
    "StageShape",
    "evaluate_view",
    "canonical_element_index",
    "view_element_index",
    "view_layout",
    "growth_axis_for_order",
    "canonical_slab_elements",
    "ManifestResult",
    "run_manifest",
    "load_manifest",
]

__version__ = "1.0.0"
