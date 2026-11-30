"""pipefunc.map: Modules that handle MapSpecs and its runs."""

from contextlib import suppress as _suppress

from ._load import load_all_outputs, load_dataframe, load_outputs, load_xarray_dataset
from ._locality import (
    DeadlockError,
    LocalIntermediate,
    LocalityConfig,
    LocalityScheduler,
    Node,
    ScheduleResult,
    SchedulingDeadlockError,
    Task,
    parse_size,
    run_local_tasks,
)
from ._locality_pipeline import LocalityPlan, run_map_locality
from ._mapspec import MapSpec
from ._run import run_map, run_map_async
from ._run_info import RunInfo
from ._storage_array._base import StorageBase, register_storage, storage_registry
from ._storage_array._dict import DictArray, SharedMemoryDictArray
from ._storage_array._file import FileArray

__all__ = [
    "DeadlockError",
    "DictArray",
    "FileArray",
    "LocalIntermediate",
    "LocalityConfig",
    "LocalityPlan",
    "LocalityScheduler",
    "MapSpec",
    "Node",
    "RunInfo",
    "ScheduleResult",
    "SharedMemoryDictArray",
    "SchedulingDeadlockError",
    "StorageBase",
    "Task",
    "load_all_outputs",
    "load_dataframe",
    "load_outputs",
    "load_xarray_dataset",
    "parse_size",
    "register_storage",
    "run_local_tasks",
    "run_map",
    "run_map_async",
    "run_map_locality",
    "storage_registry",
]

with _suppress(ImportError):
    import warnings

    # Suppress google-crc32c pure-python fallback warning (via zarr → numcodecs)
    warnings.filterwarnings("ignore", message=".*google-crc32c.*", category=RuntimeWarning)

    from ._storage_array._zarr import ZarrFileArray, ZarrMemoryArray, ZarrSharedMemoryArray

    __all__ += ["ZarrFileArray", "ZarrMemoryArray", "ZarrSharedMemoryArray"]
