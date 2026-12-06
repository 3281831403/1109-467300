"""
Written by Brandon Owen, May 2016, brandon.owen@hotmail.com
Adapted from original work by Mark Adler - orginal copyright notice below
-#
Copyright (C) 2014, 2015 Mark Adler
This software is provided 'as-is', without any express or implied
warranty.  In no event will the authors be held liable for any damages
arising from the use of this software.
Permission is granted to anyone to use this software for any purpose,
including commercial applications, and to alter it and redistribute it
freely, subject to the following restrictions:
1. The origin of this software must not be misrepresented; you must not
claim that you wrote the original software. If you use this software
in a product, an acknowledgment in the product documentation would be
appreciated but is not required.
2. Altered source versions must be plainly marked as such, and must not be
misrepresented as being the original software.
3. This notice may not be removed or altered from any source distribution.
Mark Adler
madler@alumni.caltech.edu
"""

import importlib

from .unlzw import unlzw


__all__ = [
    "unlzw",
    "verify",
    "verify_intervals",
    "review_workorder",
    "verify_workorder",
    "analyze_bytes",
    "crc32_combine",
    "parse_interval",
    "Interval",
    "CodeCoordinate",
    "BoundaryCode",
    "TicketReport",
    "VolumeReport",
    "VerifyError",
    "InvalidZHeader",
    "main",
]


__version__ = "0.2.3"


_VERIFY_EXPORTS = {
    "verify_intervals": "verify_intervals",
    "review_workorder": "review_workorder",
    "verify_workorder": "verify_workorder",
    "analyze_bytes": "analyze_bytes",
    "crc32_combine": "crc32_combine",
    "parse_interval": "parse_interval",
    "Interval": "Interval",
    "CodeCoordinate": "CodeCoordinate",
    "BoundaryCode": "BoundaryCode",
    "TicketReport": "TicketReport",
    "VolumeReport": "VolumeReport",
    "VerifyError": "VerifyError",
    "InvalidZHeader": "InvalidZHeader",
    "main": "main",
}


def __getattr__(name: str):
    if name == "verify":
        return importlib.import_module(".verify", __name__)
    if name in _VERIFY_EXPORTS:
        verify_module = importlib.import_module(".verify", __name__)
        return getattr(verify_module, _VERIFY_EXPORTS[name])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
