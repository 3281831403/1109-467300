# -*- coding: utf-8 -*-
"""sensor_registry: boundary-safe re-registration of old sensor BER entries.

Public entry points:

* :func:`sensor_registry.builder.build_cabinet_bytes` - canonical fixture roll;
* :func:`sensor_registry.manifest.load_package` - load a handover package;
* :func:`sensor_registry.analyzer.analyze_roll` / ``analyze_package`` -
  adjudicate boxes, versions, object numbers and registration entries;
* :func:`sensor_registry.report.render_markdown` - Chinese Markdown 出件.

The reader consumes the original roll once from the first byte using
python-asn1's original tag/length boundaries and never rewrites the BER.
"""

from __future__ import absolute_import

__version__ = "1.0.0"

from .boundary import BoundaryWalker, ByteRange, TLVNode, walk_roll  # noqa: E402
from .manifest import Package, load_package  # noqa: E402
from .analyzer import CabinetReport, analyze_package, analyze_roll  # noqa: E402
from .builder import build_cabinet_bytes, write_example_package  # noqa: E402
from .report import render_markdown, write_json_report  # noqa: E402

__all__ = [
    "__version__",
    "BoundaryWalker",
    "ByteRange",
    "TLVNode",
    "walk_roll",
    "Package",
    "load_package",
    "CabinetReport",
    "analyze_package",
    "analyze_roll",
    "build_cabinet_bytes",
    "write_example_package",
    "render_markdown",
    "write_json_report",
]
