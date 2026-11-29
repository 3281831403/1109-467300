"""
DiskCache API Reference
=======================

The :doc:`tutorial` provides a helpful walkthrough of most methods.
"""

from .core import (
    DEFAULT_SETTINGS,
    ENOVAL,
    EVICTION_POLICY,
    UNKNOWN,
    Cache,
    Disk,
    EmptyDirWarning,
    JSONDisk,
    Timeout,
    UnknownFileWarning,
)
from .fanout import FanoutCache
from .persistent import Deque, Index
from .queryindex import (
    ANY_SOURCE,
    NOT_READY,
    EventIndex,
    QueryIndex,
    QueryIndexError,
    QueryIndexIssue,
    QueryIndexIssues,
    QueryIndexNotReady,
    QueryIndexValidationError,
    QueryIndexValueError,
    SourceTimeIndex,
    backfill_query_index,
    check_query_index,
    enable_query_index,
    query_index,
)
from .recipes import (
    Averager,
    BoundedSemaphore,
    Lock,
    RLock,
    barrier,
    memoize_stampede,
    throttle,
)

__all__ = [
    'ANY_SOURCE',
    'Averager',
    'BoundedSemaphore',
    'Cache',
    'DEFAULT_SETTINGS',
    'Deque',
    'Disk',
    'ENOVAL',
    'EVICTION_POLICY',
    'EmptyDirWarning',
    'EventIndex',
    'FanoutCache',
    'Index',
    'JSONDisk',
    'Lock',
    'NOT_READY',
    'QueryIndex',
    'QueryIndexError',
    'QueryIndexIssue',
    'QueryIndexIssues',
    'QueryIndexNotReady',
    'QueryIndexValidationError',
    'QueryIndexValueError',
    'RLock',
    'SourceTimeIndex',
    'Timeout',
    'UNKNOWN',
    'UnknownFileWarning',
    'backfill_query_index',
    'barrier',
    'check_query_index',
    'enable_query_index',
    'memoize_stampede',
    'query_index',
    'throttle',
]

try:
    from .djangocache import DjangoCache  # noqa

    __all__.append('DjangoCache')
except Exception:  # pylint: disable=broad-except  # pragma: no cover
    # Django not installed or not setup so ignore.
    pass

__title__ = 'diskcache'
__version__ = '5.6.3'
__build__ = 0x050603
__author__ = 'Grant Jenks'
__license__ = 'Apache 2.0'
__copyright__ = 'Copyright 2016-2023 Grant Jenks'
