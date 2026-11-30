"""
EBMLite: A lightweight EBML parsing library. It is designed to crawl through
EBML files quickly and efficiently, and that's about it.
"""

from .core import *
from .core import SCHEMA_PATH, SCHEMATA, __all__

from . import faultrecord
from .faultrecord import *

name = "ebmlite"
__version__ = "3.4.1"
