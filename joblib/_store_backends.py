"""Storage providers backends for Memory caching."""

import collections
import datetime
import json
import operator
import os
import os.path
import re
import shutil
import threading
import time
import types
import uuid
import warnings
from abc import ABCMeta, abstractmethod
from pickle import PicklingError

from . import numpy_pickle
from .backports import concurrency_safe_rename
from .disk import memstr_to_bytes, mkdirp, rm_subdirs
from .generations import (
    CleanupReport,
    Dependency,
    Generation,
    HandoverReport,
    Lease,
    Manifest,
    ManifestEntry,
    ReadHandle,
    _lock,
    build_lease_owner,
    is_valid_manifest_id,
    lease_is_live,
    lease_name,
    make_manifest_id,
)
from .logger import format_time

CacheItemInfo = collections.namedtuple("CacheItemInfo", "path size last_access")
_EvictionUnit = collections.namedtuple(
    "_EvictionUnit",
    "generation func_id args_id path size last_access pinned current",
)

_GENERATION_RE = re.compile(r"^v([0-9]{6,})$")
_MANIFEST_SUFFIX = ".manifest.json"


class CacheWarning(Warning):
    """Warning to capture dump failures except for PicklingError."""

    pass


class StoreBackendBase(metaclass=ABCMeta):
    """Helper Abstract Base Class which defines all methods that
    a StorageBackend must implement."""

    location = None

    @abstractmethod
    def _open_item(self, f, mode):
        """Opens an item on the store and return a file-like object.

        This method is private and only used by the StoreBackendMixin object.

        Parameters
        ----------
        f: a file-like object
            The file-like object where an item is stored and retrieved
        mode: string, optional
            the mode in which the file-like object is opened allowed valued are
            'rb', 'wb'

        Returns
        -------
        a file-like object
        """

    @abstractmethod
    def _item_exists(self, location):
        """Checks if an item location exists in the store.

        This method is private and only used by the StoreBackendMixin object.

        Parameters
        ----------
        location: string
            The location of an item. On a filesystem, this corresponds to the
            absolute path, including the filename, of a file.

        Returns
        -------
        True if the item exists, False otherwise
        """

    @abstractmethod
    def _unlink_item(self, location):
        """Unlink an item from the store.

        This method is private and only used by the StoreBackendMixin object.

        Parameters
        ----------
        location: string
            The location of an item. On a filesystem, this corresponds to the
            absolute path, including the filename, of a file.
        """

    @abstractmethod
    def _move_item(self, src, dst):
        """Moves an item from src to dst in the store.

        This method is private and only used by the StoreBackendMixin object.

        Parameters
        ----------
        src: string
            The source location of an item
        dst: string
            The destination location of an item
        """

    @abstractmethod
    def create_location(self, location):
        """Creates a location on the store.

        Parameters
        ----------
        location: string
            The location in the store. On a filesystem, this corresponds to a
            directory.
        """

    @abstractmethod
    def clear_location(self, location):
        """Clears a location on the store.

        Parameters
        ----------
        location: string
            The location in the store. On a filesystem, this corresponds to a
            directory or a filename absolute path
        """

    @abstractmethod
    def get_items(self):
        """Returns the whole list of items available in the store.

        Returns
        -------
        The list of items identified by their ids (e.g filename in a
        filesystem).
        """

    @abstractmethod
    def configure(self, location, verbose=0, backend_options=dict()):
        """Configures the store.

        Parameters
        ----------
        location: string
            The base location used by the store. On a filesystem, this
            corresponds to a directory.
        verbose: int
            The level of verbosity of the store
        backend_options: dict
            Contains a dictionary of named parameters used to configure the
            store backend.
        """


class StoreBackendMixin(object):
    """Class providing all logic for managing the store in a generic way.

    The StoreBackend subclass has to implement 3 methods: create_location,
    clear_location and configure. The StoreBackend also has to provide
    a private _open_item, _item_exists, _unlink_item and _move_item methods.
    The _open_item method has to have the same signature as the builtin open
    and return a file-like object.
    """

    def load_item(
        self, call_id, verbose=1, timestamp=None, metadata=None, generation=None
    ):
        """Load an item from the store given its id as a list of str."""
        full_path = os.path.join(self.location, *call_id)

        if verbose > 1:
            ts_string = (
                "{: <16}".format(format_time(time.time() - timestamp))
                if timestamp is not None
                else ""
            )
            signature = os.path.basename(call_id[0])
            if metadata is not None and "input_args" in metadata:
                kwargs = ", ".join(
                    "{}={}".format(*item) for item in metadata["input_args"].items()
                )
                signature += "({})".format(kwargs)
            msg = "[Memory]{}: Loading {}".format(ts_string, signature)
            if verbose < 10:
                print("{0}...".format(msg))
            else:
                print("{0} from {1}".format(msg, full_path))

        mmap_mode = None if not hasattr(self, "mmap_mode") else self.mmap_mode

        if generation is not None and getattr(self, "supports_generations", False):
            return self._load_generation_item(call_id, generation, mmap_mode=mmap_mode)

        filename = os.path.join(full_path, "output.pkl")
        if not self._item_exists(filename):
            raise KeyError(
                "Non-existing item (may have been "
                "cleared).\nFile %s does not exist" % filename
            )

        # file-like object cannot be used when mmap_mode is set
        if mmap_mode is None:
            with self._open_item(filename, "rb") as f:
                item = numpy_pickle.load(f)
        else:
            item = numpy_pickle.load(filename, mmap_mode=mmap_mode)
        return item

    def dump_item(self, call_id, item, verbose=1):
        """Dump an item in the store at the id given as a list of str."""
        if getattr(self, "supports_generations", False):
            return self._dump_item_with_generation(call_id, item, verbose=verbose)
        try:
            item_path = os.path.join(self.location, *call_id)
            if not self._item_exists(item_path):
                self.create_location(item_path)
            filename = os.path.join(item_path, "output.pkl")
            if verbose > 10:
                print("Persisting in %s" % item_path)

            def write_func(to_write, dest_filename):
                with self._open_item(dest_filename, "wb") as f:
                    try:
                        numpy_pickle.dump(to_write, f, compress=self.compress)
                    except PicklingError as e:
                        # TODO(1.5) turn into error
                        warnings.warn(
                            "Unable to cache to disk: failed to pickle "
                            "output. In version 1.5 this will raise an "
                            f"exception. Exception: {e}.",
                            FutureWarning,
                        )

            self._concurrency_safe_write(item, filename, write_func)
        except Exception as e:  # noqa: E722
            warnings.warn(
                "Unable to cache to disk. Possibly a race condition in the "
                f"creation of the directory. Exception: {e}.",
                CacheWarning,
            )

    def clear_item(self, call_id):
        """Clear the item at the id, given as a list of str."""
        item_path = os.path.join(self.location, *call_id)
        if self._item_exists(item_path):
            self.clear_location(item_path)

    def contains_item(self, call_id):
        """Check if there is an item at the id, given as a list of str."""
        item_path = os.path.join(self.location, *call_id)
        filename = os.path.join(item_path, "output.pkl")

        return self._item_exists(filename)

    def get_item_info(self, call_id):
        """Return information about item."""
        return {"location": os.path.join(self.location, *call_id)}

    def get_metadata(self, call_id):
        """Return actual metadata of an item."""
        try:
            item_path = os.path.join(self.location, *call_id)
            filename = os.path.join(item_path, "metadata.json")
            with self._open_item(filename, "rb") as f:
                return json.loads(f.read().decode("utf-8"))
        except:  # noqa: E722
            return {}

    def store_metadata(self, call_id, metadata):
        """Store metadata of a computation."""
        try:
            item_path = os.path.join(self.location, *call_id)
            self.create_location(item_path)
            filename = os.path.join(item_path, "metadata.json")
            metadata = dict(metadata)
            if getattr(self, "supports_generations", False):
                previous = self.get_metadata(call_id)
                for key in ("generation", "generation_id"):
                    if key not in metadata and key in previous:
                        metadata[key] = previous[key]

            def write_func(to_write, dest_filename):
                with self._open_item(dest_filename, "wb") as f:
                    f.write(json.dumps(to_write).encode("utf-8"))

            self._concurrency_safe_write(metadata, filename, write_func)
        except:  # noqa: E722
            pass

    def contains_path(self, call_id):
        """Check cached function is available in store."""
        func_path = os.path.join(self.location, *call_id)
        return self._item_exists(func_path)

    def clear_path(self, call_id):
        """Clear all items with a common path in the store."""
        func_path = os.path.join(self.location, *call_id)
        if self._item_exists(func_path):
            self.clear_location(func_path)

    def store_cached_func_code(self, call_id, func_code=None):
        """Store the code of the cached function."""
        func_path = os.path.join(self.location, *call_id)
        if not self._item_exists(func_path):
            self.create_location(func_path)

        if func_code is not None:
            filename = os.path.join(func_path, "func_code.py")

            def write_func(to_write, dest_filename):
                with self._open_item(dest_filename, "wb") as f:
                    f.write(to_write.encode("utf-8"))

            # Written in place, another process could read it half-written and
            # take that for a changed function, wiping the cache (#1694)
            self._concurrency_safe_write(func_code, filename, write_func)

    def get_cached_func_code(self, call_id):
        """Store the code of the cached function."""
        filename = os.path.join(self.location, *call_id, "func_code.py")
        try:
            with self._open_item(filename, "rb") as f:
                return f.read().decode("utf-8")
        except:  # noqa: E722
            raise

    def get_cached_func_info(self, call_id):
        """Return information related to the cached function if it exists."""
        return {"location": os.path.join(self.location, *call_id)}

    def clear(self):
        """Clear the whole store content."""
        self.clear_location(self.location)

    def enforce_store_limits(self, bytes_limit, items_limit=None, age_limit=None):
        """
        Remove the store's oldest files to enforce item, byte, and age limits.
        """
        items_to_delete = self._get_items_to_delete(bytes_limit, items_limit, age_limit)

        for item in items_to_delete:
            if self.verbose > 10:
                print("Deleting item {0}".format(item))
            try:
                self.clear_location(item.path)
            except OSError:
                # Even with ignore_errors=True shutil.rmtree can raise OSError
                # with:
                # [Errno 116] Stale file handle if another process has deleted
                # the folder already.
                pass

    def _get_items_to_delete(self, bytes_limit, items_limit=None, age_limit=None):
        """
        Get items to delete to keep the store under size, file, & age limits.
        """
        if isinstance(bytes_limit, str):
            bytes_limit = memstr_to_bytes(bytes_limit)

        items = self.get_items()
        if not items:
            return []

        size = sum(item.size for item in items)

        if bytes_limit is not None:
            to_delete_size = size - bytes_limit
        else:
            to_delete_size = 0

        if items_limit is not None:
            to_delete_items = len(items) - items_limit
        else:
            to_delete_items = 0

        if age_limit is not None:
            older_item = min(item.last_access for item in items)
            if age_limit.total_seconds() < 0:
                raise ValueError("age_limit has to be a positive timedelta")
            deadline = datetime.datetime.now() - age_limit
        else:
            deadline = None

        if (
            to_delete_size <= 0
            and to_delete_items <= 0
            and (deadline is None or older_item > deadline)
        ):
            return []

        # We want to delete first the cache items that were accessed a
        # long time ago
        items.sort(key=operator.attrgetter("last_access"))

        items_to_delete = []
        size_so_far = 0
        items_so_far = 0

        for item in items:
            if (
                (size_so_far >= to_delete_size)
                and items_so_far >= to_delete_items
                and (deadline is None or deadline < item.last_access)
            ):
                break

            items_to_delete.append(item)
            size_so_far += item.size
            items_so_far += 1

        return items_to_delete

    def _concurrency_safe_write(self, to_write, filename, write_func):
        """Writes an object into a file in a concurrency-safe way."""

        # Temporary name is composed of UUID, process_id and thread_id to avoid
        # collisions due to concurrent write.
        # UUID is unique across nodes and time and help avoid collisions, even if
        # the cache folder is shared by several Python processes with the same pid and
        # thread id on different nodes of a cluster for instance.
        thread_id = id(threading.current_thread())
        temporary_filename = f"{filename}.{uuid.uuid4().hex}-{os.getpid()}-{thread_id}"

        try:
            write_func(to_write, temporary_filename)
        except BaseException:
            if self._item_exists(temporary_filename):
                self._unlink_item(temporary_filename)
            raise
        else:
            self._move_item(temporary_filename, filename)

    def __repr__(self):
        """Printable representation of the store location."""
        return '{class_name}(location="{location}")'.format(
            class_name=self.__class__.__name__, location=self.location
        )


def _check_hex(s, length):
    if len(s) != length:
        return False
    try:
        if length % 2 == 1:
            # bytes.fromhex waits for pair sequences
            s += "0"
        bytes.fromhex(s)
        return True
    except ValueError:
        return False


def _old_split_id(self, call_id):
    info_path = os.path.join(self.location, "store_backend_info.json")
    try:
        with open(info_path, "rb") as file:
            info = json.loads(file.read().decode("utf-8"))
        if info["cache_version"] == 2:
            self._split_id = types.MethodType(FileSystemStoreBackend._split_id, self)
            return self._split_id(call_id)
    except OSError:
        pass
    return call_id


def _reconstructStoreBackend(cls, location, verbose, compress, mmap_mode):
    obj = cls.__new__(cls)
    obj.configure(location, verbose, dict(compress=compress, mmap_mode=mmap_mode))
    return obj


def _replace_cache_dir(old_dir, new_dir):
    """
    Move an old cache directory to a newer one depending on
    the last modification time of output.pkl
    """
    old_item = os.path.join(old_dir, "output.pkl")
    try:
        old_mtime = os.path.getmtime(old_item)
    except OSError:
        # "output.pkl" does not exist, so we don't replace
        shutil.rmtree(old_dir)
        return
    new_item = os.path.join(new_dir, "output.pkl")
    try:
        new_mtime = os.path.getmtime(new_item)
    except OSError:
        new_mtime = -1
    if new_mtime < old_mtime:
        # replace
        shutil.rmtree(new_dir)
        os.replace(old_dir, new_dir)
    else:
        # don't replace
        shutil.rmtree(old_dir)


def _split_decorator(cls):
    """Helper to split call_id in all relevant class methods.

    Use a decorator as all methods are not implemented directly
    in this class.
    """

    def split_method_decorator(method):
        def split_method(self, call_id, *args, **kwargs):
            call_id = self._split_id(call_id)
            return method(self, call_id, *args, **kwargs)

        return split_method

    for method in [
        "load_item",
        "dump_item",
        "contains_item",
        "get_item_info",
        "get_metadata",
        "store_metadata",
    ]:
        setattr(cls, method, split_method_decorator(getattr(StoreBackendMixin, method)))
    return cls


@_split_decorator
class FileSystemStoreBackend(StoreBackendBase, StoreBackendMixin):
    """A StoreBackend used with local or network file systems."""

    _open_item = staticmethod(open)
    _item_exists = staticmethod(os.path.exists)
    _unlink_item = staticmethod(os.unlink)
    _move_item = staticmethod(concurrency_safe_rename)

    supports_generations = True

    # ------------------------------------------------------------------
    # Generation and manifest helpers
    # ------------------------------------------------------------------

    def _item_path(self, call_id):
        call_id = self._split_id(tuple(call_id))
        return os.path.join(self.location, *call_id)

    def _generations_dir(self, item_path):
        return os.path.join(item_path, "gens")

    def _generation_dir(self, item_path, generation):
        return os.path.join(item_path, "gens", "v{:06d}".format(int(generation)))

    def _leases_dir(self):
        return os.path.join(self.location, "_leases")

    def _manifests_dir(self):
        return os.path.join(self.location, "_manifests")

    def _lease_paths(self, func_id, args_id, generation):
        directory = self._leases_dir()
        if not os.path.isdir(directory):
            return []
        prefix = lease_name(func_id, args_id, generation) + "."
        return [
            os.path.join(directory, name)
            for name in os.listdir(directory)
            if name.startswith(prefix)
        ]

    def _generation_is_pinned(self, func_id, args_id, generation):
        return any(
            lease_is_live(path)
            for path in self._lease_paths(func_id, args_id, generation)
        )

    def _read_generation(self, item_path):
        """Return the generation currently stored as ``output.pkl``.

        Returns 0 when the call directory no longer holds a current
        generation but may still contain archived generations.
        """
        metadata_path = os.path.join(item_path, "metadata.json")
        try:
            with open(metadata_path, "rb") as f:
                metadata = json.loads(f.read().decode("utf-8"))
            generation = int(metadata.get("generation", 1))
            return max(1, generation)
        except (OSError, ValueError, TypeError, KeyError):
            if os.path.exists(os.path.join(item_path, "output.pkl")):
                return 1
            return 0

    def _archived_generations(self, item_path):
        generations = []
        gens_dir = self._generations_dir(item_path)
        if not os.path.isdir(gens_dir):
            return generations
        for name in os.listdir(gens_dir):
            match = _GENERATION_RE.match(name)
            if not match:
                continue
            if not os.path.exists(os.path.join(gens_dir, name, "output.pkl")):
                continue
            generations.append(int(match.group(1)))
        return sorted(generations)

    def _latest_generation(self, item_path):
        generations = self._archived_generations(item_path)
        current = self._read_generation(item_path)
        if current:
            generations.append(current)
        return max(generations) if generations else 0

    def _reference_generation(self, call_id):
        """Return the generation a plain shelved reference should pin.

        This is the newest generation still on disk, which is usually the
        current one.  If the current generation was already evicted, an
        older archive that is still present is used instead.
        """
        item_path = self._item_path(call_id)
        current = self._read_generation(item_path)
        if current and os.path.exists(os.path.join(item_path, "output.pkl")):
            return current
        archived = self._archived_generations(item_path)
        if archived:
            return archived[-1]
        return current or 1

    def newest_generation(self, func_id, args_id):
        """Return the newest generation present for a call, current first."""
        return self._reference_generation((func_id, args_id))

    def get_generation(self, call_id):
        item_path = self._item_path(call_id)
        return self._read_generation(item_path)

    def _generation_output(self, item_path, generation):
        generation = int(generation)
        current = self._read_generation(item_path)
        if generation == current:
            current_path = os.path.join(item_path, "output.pkl")
            if os.path.exists(current_path):
                return current_path
        return os.path.join(self._generation_dir(item_path, generation), "output.pkl")

    @staticmethod
    def _archive_generation(item_path, generation):
        archive = os.path.join(item_path, "gens", "v{:06d}".format(int(generation)))
        if os.path.exists(archive):
            return archive
        mkdirp(archive)
        for name in ("output.pkl", "metadata.json"):
            src = os.path.join(item_path, name)
            if os.path.exists(src):
                try:
                    concurrency_safe_rename(src, os.path.join(archive, name))
                except OSError:
                    # Another process archived this generation concurrently.
                    pass
        return archive

    def clear_generation(self, call_id, generation):
        call_id = tuple(call_id)
        item_path = self._item_path(call_id)
        func_id, args_id = call_id[0], call_id[1]
        generation = int(generation)
        if self._generation_is_pinned(func_id, args_id, generation):
            return False
        if self._read_generation(item_path) == generation:
            self._remove_current_generation(item_path)
            return True
        path = self._generation_dir(item_path, generation)
        if not os.path.isdir(path):
            return False
        shutil.rmtree(path, ignore_errors=True)
        return True

    @staticmethod
    def _remove_current_generation(item_path):
        for name in ("output.pkl", "metadata.json"):
            try:
                os.unlink(os.path.join(item_path, name))
            except FileNotFoundError:
                pass

    def clear_item(self, call_id, generation=None):
        """Clear the current generation without discarding archives.

        Older generations may still be referenced by published manifests or
        by live read handles; only an explicit cleanup decision may remove
        them.
        """
        call_id = tuple(call_id)
        item_path = self._item_path(call_id)
        if generation is None:
            generation = self._read_generation(item_path)
        if generation:
            return self.clear_generation(call_id, generation)
        return False

    def _dump_item_with_generation(self, call_id, item, verbose=1):
        try:
            item_path = self._item_path(call_id)
            call_id = self._split_id(tuple(call_id))
            if not self._item_exists(item_path):
                self.create_location(item_path)
            filename = os.path.join(item_path, "output.pkl")
            previous = self._read_generation(item_path)
            if previous == 0:
                previous = self._latest_generation(item_path)
            if os.path.exists(filename):
                self._archive_generation(item_path, previous)
                generation = previous + 1
            elif previous:
                generation = previous + 1
            else:
                generation = 1

            if verbose > 10:
                print("Persisting generation {} in {}".format(generation, item_path))

            def write_func(to_write, dest_filename):
                with self._open_item(dest_filename, "wb") as f:
                    try:
                        numpy_pickle.dump(to_write, f, compress=self.compress)
                    except PicklingError as e:
                        warnings.warn(
                            "Unable to cache to disk: failed to pickle "
                            "output. In version 1.5 this will raise an "
                            f"exception. Exception: {e}.",
                            FutureWarning,
                        )

            self._concurrency_safe_write(item, filename, write_func)
            metadata_path = os.path.join(item_path, "metadata.json")
            try:
                with open(metadata_path, "rb") as f:
                    metadata = json.loads(f.read().decode("utf-8"))
                if not isinstance(metadata, dict):
                    metadata = {}
            except (OSError, ValueError):
                metadata = {}
            metadata["generation"] = generation
            metadata["generation_id"] = generation

            def write_metadata(to_write, dest_filename):
                with self._open_item(dest_filename, "wb") as f:
                    f.write(json.dumps(to_write).encode("utf-8"))

            self._concurrency_safe_write(metadata, metadata_path, write_metadata)
            return generation
        except Exception as e:  # noqa: E722
            warnings.warn(
                "Unable to cache to disk. Possibly a race condition in the "
                f"creation of the directory. Exception: {e}.",
                CacheWarning,
            )
            return None

    def _load_generation_item(self, call_id, generation, mmap_mode=None):
        item_path = self._item_path(call_id)
        filename = self._generation_output(item_path, generation)
        if not self._item_exists(filename):
            raise KeyError(
                "Non-existing item (may have been cleared).\nFile %s does not exist"
                % filename
            )
        if mmap_mode is None:
            with self._open_item(filename, "rb") as f:
                return numpy_pickle.load(f)
        return numpy_pickle.load(filename, mmap_mode=mmap_mode)

    def _load_generation(self, entry, mmap_mode=None):
        return self._load_generation_item(
            entry.call_id, entry.generation, mmap_mode=mmap_mode
        )

    def _acquire_lease(self, entry):
        if not entry.exists:
            raise KeyError(
                "Non-existing generation (may have been cleared): "
                f"{entry.call_id} generation {entry.generation}"
            )
        leases_dir = self._leases_dir()
        mkdirp(leases_dir)
        prefix = lease_name(entry.func_id, entry.args_id, entry.generation)
        unique = "{}.{}.{}".format(prefix, os.getpid(), uuid.uuid4().hex)
        temporary = os.path.join(leases_dir, unique + ".tmp")
        path = os.path.join(leases_dir, unique + ".lease")
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o666)
        owner = build_lease_owner()
        owner.update(
            {
                "func_id": entry.func_id,
                "args_id": entry.args_id,
                "call_id": list(entry.call_id),
                "generation": int(entry.generation),
            }
        )
        try:
            # Take the lock before the registration becomes visible, so a
            # concurrent cleanup can never observe an unlocked lease file
            # and mistake this live reader for a dead holder.
            _lock(fd, exclusive=False, blocking=True)
            try:
                os.write(fd, json.dumps(owner).encode("utf-8"))
            except OSError:
                pass
            concurrency_safe_rename(temporary, path)
        except BaseException:
            try:
                os.close(fd)
            finally:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            raise
        return Lease(self, entry, fd, path, owner)

    def generation_size(self, func_id, args_id, generation):
        item_path = self._item_path((func_id, args_id))
        filename = self._generation_output(item_path, generation)
        try:
            size = os.path.getsize(filename)
        except OSError:
            return 0
        metadata_path = os.path.join(os.path.dirname(filename), "metadata.json")
        try:
            size += os.path.getsize(metadata_path)
        except OSError:
            pass
        return size

    def get_generations(self, call_id=None, include_missing=False):
        """List generations of one call (or the whole store)."""
        if call_id is not None:
            item_paths = [self._item_path(call_id)]
        else:
            item_paths = []
            seen = set()
            for path in self._call_item_paths():
                if path in seen:
                    continue
                seen.add(path)
                item_paths.append(path)

        generations = []
        for item_path in item_paths:
            if not os.path.isdir(item_path):
                continue
            func_id, args_id = self._call_id_from_path(item_path)
            current = self._read_generation(item_path)
            candidates = list(range(1, current + 1))
            for generation in self._archived_generations(item_path):
                if generation not in candidates:
                    candidates.append(generation)
            for generation in sorted(candidates):
                filename = self._generation_output(item_path, generation)
                exists = os.path.exists(filename)
                if not exists and not include_missing:
                    continue
                try:
                    last_access = datetime.datetime.fromtimestamp(
                        os.path.getatime(filename)
                    )
                except OSError:
                    try:
                        last_access = datetime.datetime.fromtimestamp(
                            os.path.getatime(item_path)
                        )
                    except OSError:
                        last_access = datetime.datetime.fromtimestamp(0)
                size = self.generation_size(func_id, args_id, generation)
                generations.append(
                    Generation(
                        func_id=func_id,
                        args_id=args_id,
                        generation=generation,
                        size=size,
                        last_access=last_access,
                        path=filename,
                        current=(generation == current),
                        pinned=self._generation_is_pinned(func_id, args_id, generation),
                        exists=exists,
                    )
                )
        self._attach_manifest_references(generations)
        return generations

    def _call_id_from_path(self, item_path):
        relative = os.path.relpath(item_path, self.location)
        pieces = relative.split(os.sep)
        if (
            len(pieces) >= 3
            and _check_hex(pieces[-2], 3)
            and _check_hex(pieces[-1], 29)
        ):
            func_id = os.path.join(*pieces[:-2])
            args_id = pieces[-2] + pieces[-1]
            return func_id, args_id
        if len(pieces) >= 2 and _check_hex(pieces[-1], 32):
            return os.path.join(*pieces[:-1]), pieces[-1]
        return pieces[0] if pieces else "", os.path.basename(item_path)

    def _iter_leases(self):
        leases_dir = self._leases_dir()
        if not os.path.isdir(leases_dir):
            return []
        leases = []
        for name in os.listdir(leases_dir):
            if not name.endswith(".lease"):
                continue
            path = os.path.join(leases_dir, name)
            live = lease_is_live(path)
            payload = {}
            entry = None
            try:
                with open(path, "rb") as f:
                    payload = json.loads(f.read().decode("utf-8")) or {}
                call_id = payload.get("call_id", [None, None])
                if len(call_id) == 2:
                    entry = ManifestEntry(
                        call_id[0], call_id[1], int(payload.get("generation", 1)), 0
                    )
            except (OSError, ValueError, TypeError):
                entry = None
            leases.append(
                {"path": path, "live": live, "owner": payload, "entry": entry}
            )
        return leases

    def _attach_manifest_references(self, generations):
        references = {}
        for manifest in self.list_manifests():
            for entry in manifest.entries:
                references.setdefault(
                    (entry.func_id, entry.args_id, int(entry.generation)), []
                ).append(manifest.manifest_id)
        for index, generation in enumerate(generations):
            key = (generation.func_id, generation.args_id, generation.generation)
            generations[index] = Generation(
                func_id=generation.func_id,
                args_id=generation.args_id,
                generation=generation.generation,
                size=generation.size,
                last_access=generation.last_access,
                path=generation.path,
                current=generation.current,
                pinned=generation.pinned,
                referenced_by=tuple(references.get(key, ())),
                exists=generation.exists,
            )

    # ------------------------------------------------------------------
    # Manifest storage
    # ------------------------------------------------------------------

    def publish_manifest(self, dependencies, manifest_id=None):
        entries = []
        for dependency in dependencies:
            if isinstance(dependency, ManifestEntry):
                entry = dependency
            elif isinstance(dependency, Dependency):
                entry = ManifestEntry(
                    dependency.func_id,
                    dependency.args_id,
                    dependency.generation,
                    dependency.size,
                )
            elif isinstance(dependency, dict):
                call_id = tuple(dependency.get("call_id", ()))
                func_id = dependency.get("func_id", call_id[0] if call_id else None)
                args_id = dependency.get(
                    "args_id", call_id[1] if len(call_id) > 1 else None
                )
                generation = dependency.get(
                    "generation", dependency.get("generation_id")
                )
                if generation is None:
                    generation = self.get_generation((func_id, args_id))
                entry = ManifestEntry(func_id, args_id, int(generation), 0)
            else:
                func_id, args_id = dependency[0], dependency[1]
                generation = dependency[2] if len(dependency) > 2 else None
                if generation is None:
                    generation = self.get_generation((func_id, args_id))
                entry = ManifestEntry(func_id, args_id, int(generation), 0)
            size = self.generation_size(entry.func_id, entry.args_id, entry.generation)
            entries.append(
                ManifestEntry(
                    entry.func_id,
                    entry.args_id,
                    entry.generation,
                    size,
                    exists=self._generation_exists(entry),
                )
            )

        if manifest_id is None:
            manifest_id = make_manifest_id(entries)
        if not is_valid_manifest_id(manifest_id):
            raise ValueError(f"Invalid manifest id: {manifest_id!r}")

        manifest = Manifest(
            manifest_id=manifest_id,
            entries=entries,
            backend=self,
        )
        mkdirp(self._manifests_dir())
        path = os.path.join(self._manifests_dir(), manifest_id + _MANIFEST_SUFFIX)
        manifest.path = path
        payload = manifest.as_dict()
        payload["entries"] = [entry.as_dict() for entry in entries]
        payload["dependencies"] = payload["entries"]
        payload["chunks"] = payload["entries"]
        payload["openable"] = None

        def write_func(to_write, dest_filename):
            with self._open_item(dest_filename, "wb") as f:
                f.write(json.dumps(to_write).encode("utf-8"))

        self._concurrency_safe_write(payload, path, write_func)
        return manifest

    # A short alias used by callers that think of a manifest as a
    # published computation result.
    publish = publish_manifest

    def load_manifest(self, manifest_id):
        if not is_valid_manifest_id(manifest_id):
            raise ValueError(f"Invalid manifest id: {manifest_id!r}")
        path = os.path.join(self._manifests_dir(), manifest_id + _MANIFEST_SUFFIX)
        with self._open_item(path, "rb") as f:
            payload = json.loads(f.read().decode("utf-8"))
        return self._manifest_from_payload(payload, path)

    def _manifest_from_payload(self, payload, path=None):
        entries = []
        raw_entries = payload.get("dependencies", payload.get("entries", []))
        for raw in raw_entries:
            call_id = raw.get("call_id", [raw.get("func_id"), raw.get("args_id")])
            entries.append(
                ManifestEntry(
                    raw.get("func_id", call_id[0]),
                    raw.get("args_id", call_id[1]),
                    int(raw.get("generation", raw.get("generation_id", 1))),
                    int(raw.get("bytes", raw.get("size", 0))),
                    exists=bool(raw.get("exists", True)),
                )
            )
        return Manifest(
            manifest_id=payload.get("manifest_id", payload.get("id")),
            entries=entries,
            created_at=payload.get("created_at", 0),
            path=path,
            backend=self,
        )

    def list_manifests(self):
        manifests_dir = self._manifests_dir()
        if not os.path.isdir(manifests_dir):
            return []
        manifests = []
        for name in sorted(os.listdir(manifests_dir)):
            if not name.endswith(_MANIFEST_SUFFIX):
                continue
            manifest_id = name[: -len(_MANIFEST_SUFFIX)]
            try:
                manifests.append(self.load_manifest(manifest_id))
            except (OSError, ValueError):
                continue
        return manifests

    def clear_manifest(self, manifest):
        manifest_id = manifest if isinstance(manifest, str) else manifest.manifest_id
        if not is_valid_manifest_id(manifest_id):
            raise ValueError(f"Invalid manifest id: {manifest_id!r}")
        path = os.path.join(self._manifests_dir(), manifest_id + _MANIFEST_SUFFIX)
        try:
            os.unlink(path)
            return True
        except FileNotFoundError:
            return False

    def manifest_is_openable(self, manifest):
        for entry in manifest.entries:
            item_path = self._item_path(entry.call_id)
            if not os.path.exists(self._generation_output(item_path, entry.generation)):
                return False
        return True

    def open_manifest(self, manifest, mmap_mode=None):
        return self.read_handle(
            manifest.entries, mmap_mode=mmap_mode, manifest=manifest
        )

    def read_handle(self, dependencies, mmap_mode=None, manifest=None):
        if isinstance(dependencies, Manifest):
            manifest = dependencies
            dependencies = dependencies.entries
        if isinstance(dependencies, (Dependency, ManifestEntry)):
            dependencies = [dependencies]
        entries = list(dependencies)
        if manifest is None:
            # A read handle is explicit: it pins exactly what the caller
            # asked for, even when no manifest was published.
            resolved = []
            for dependency in entries:
                if isinstance(dependency, (Dependency, ManifestEntry)):
                    resolved.append(dependency)
                else:
                    func_id, args_id = dependency[0], dependency[1]
                    generation = dependency[2] if len(dependency) > 2 else None
                    if generation is None:
                        generation = self.get_generation((func_id, args_id))
                    resolved.append(ManifestEntry(func_id, args_id, int(generation), 0))
            entries = resolved
        entries = [
            ManifestEntry(
                entry.func_id,
                entry.args_id,
                entry.generation,
                entry.size,
                exists=entry.exists or self._generation_exists(entry),
            )
            for entry in entries
        ]
        missing = [entry for entry in entries if not entry.exists]
        if missing:
            entry = missing[0]
            raise KeyError(
                "Non-existing generation (may have been cleared): "
                f"{entry.call_id} generation {entry.generation}"
            )
        return ReadHandle(self, entries, mmap_mode=mmap_mode, manifest=manifest)

    def _generation_exists(self, entry):
        item_path = self._item_path(entry.call_id)
        return os.path.exists(self._generation_output(item_path, entry.generation))

    # ------------------------------------------------------------------
    # Reporting and cleanup
    # ------------------------------------------------------------------

    def space_report(self):
        generations = self.get_generations()
        unique = {}
        for generation in generations:
            unique[(generation.func_id, generation.args_id, generation.generation)] = (
                generation
            )
        manifests = self.list_manifests()
        openable = [
            manifest for manifest in manifests if self.manifest_is_openable(manifest)
        ]
        pinned = [generation for generation in unique.values() if generation.pinned]
        return HandoverReport(
            total_bytes=sum(generation.size for generation in unique.values()),
            bytes=sum(generation.size for generation in unique.values()),
            generations=list(unique.values()),
            pinned=pinned,
            pinned_bytes=sum(generation.size for generation in pinned),
            manifests=manifests,
            openable_manifests=openable,
            leases=self._iter_leases(),
            chunks=[
                {
                    "manifest_id": manifest.manifest_id,
                    "call_id": list(entry.call_id),
                    "generation": entry.generation,
                    "bytes": entry.size,
                }
                for manifest in openable
                for entry in manifest.entries
            ],
        )

    handover_report = space_report

    def _path_generation(self, path):
        item_path = os.path.dirname(path)
        basename = os.path.basename(item_path)
        match = _GENERATION_RE.match(basename)
        if match and os.path.basename(os.path.dirname(item_path)) == "gens":
            item_path = os.path.dirname(os.path.dirname(item_path))
            return item_path, int(match.group(1))
        return item_path, self._read_generation(item_path)

    def _call_item_paths(self):
        """Return every call directory, even if its current item is gone."""
        paths = []
        for dirpath, dirnames, filenames in os.walk(self.location):
            basename = os.path.basename(dirpath)
            parent = os.path.basename(os.path.dirname(dirpath))
            is_call = (
                _check_hex(basename, 29) and _check_hex(parent, 3)
            ) or _check_hex(basename, 32)
            if is_call:
                if "output.pkl" in filenames or "gens" in dirnames:
                    paths.append(dirpath)
                # Do not descend below a call directory except into gens.
                dirnames[:] = [name for name in dirnames if name == "gens"]
            elif basename == "gens" or _GENERATION_RE.match(basename):
                dirnames[:] = []
        return paths

    def _call_item_path(self, path):
        # ``path`` is an item directory as returned by ``get_items``.
        basename = os.path.basename(path)
        if (
            _GENERATION_RE.match(basename)
            and basename != "gens"
            and os.path.basename(os.path.dirname(path)) == "gens"
        ):
            return os.path.dirname(os.path.dirname(path))
        return path

    def _item_is_pinned(self, item):
        item_path, generation = self._path_generation(item.path)
        func_id, args_id = self._call_id_from_path(item_path)
        return self._generation_is_pinned(func_id, args_id, generation)

    def _eviction_units(self):
        """Return the units that ``reduce_size`` can evict.

        A unit describes one real generation.  The current generation of a
        call is represented by its call directory; archived generations are
        represented by their ``gens/vNNNNNN`` directory.  Units that are
        held by a live read lease are flagged as pinned and are never
        chosen for deletion.
        """
        units = []
        for item_path in self._call_item_paths():
            func_id, args_id = self._call_id_from_path(item_path)
            current = self._read_generation(item_path)
            current_output = os.path.join(item_path, "output.pkl")
            if current and os.path.exists(current_output):
                units.append(
                    _EvictionUnit(
                        generation=current,
                        func_id=func_id,
                        args_id=args_id,
                        path=item_path,
                        size=self._directory_size(item_path),
                        last_access=datetime.datetime.fromtimestamp(
                            os.path.getatime(current_output)
                        ),
                        pinned=self._generation_is_pinned(func_id, args_id, current),
                        current=True,
                    )
                )

            generations_dir = self._generations_dir(item_path)
            for generation in self._archived_generations(item_path):
                path = os.path.join(generations_dir, "v{:06d}".format(generation))
                output = os.path.join(path, "output.pkl")
                units.append(
                    _EvictionUnit(
                        generation=generation,
                        func_id=func_id,
                        args_id=args_id,
                        path=path,
                        size=self._directory_size(path),
                        last_access=datetime.datetime.fromtimestamp(
                            os.path.getatime(output)
                        ),
                        pinned=self._generation_is_pinned(func_id, args_id, generation),
                        current=False,
                    )
                )
        return units

    @staticmethod
    def _directory_size(path):
        size = 0
        for dirpath, _, filenames in os.walk(path):
            for name in filenames:
                try:
                    size += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    pass
        return size

    def _evict_unit(self, unit):
        if unit.current:
            # Remove only the files that make up the current generation so
            # that archived generations (some of them possibly pinned by a
            # reader) are preserved.
            self._remove_current_generation(unit.path)
        else:
            self.clear_location(unit.path)

    def _cleanup_report(self, **kwargs):
        report = {
            "reclaimed_bytes": 0,
            "reclaimed": 0,
            "deleted": [],
            "deleted_generations": [],
            "retained": [],
            "pinned": [],
            "pinned_generations": [],
            "pinned_bytes": 0,
            "generations": [],
            "manifests": [],
            "openable_manifests": [],
            "total_bytes": 0,
            "bytes": 0,
        }
        report.update(kwargs)
        return CleanupReport(**report)

    def enforce_store_limits(self, bytes_limit, items_limit=None, age_limit=None):
        if not self._eviction_units():
            manifests = self.list_manifests()
            return self._cleanup_report(
                manifests=manifests,
                openable_manifests=[
                    manifest
                    for manifest in manifests
                    if self.manifest_is_openable(manifest)
                ],
            )

        if isinstance(bytes_limit, str):
            bytes_limit = memstr_to_bytes(bytes_limit)
        if age_limit is not None and age_limit.total_seconds() < 0:
            raise ValueError("age_limit has to be a positive timedelta")

        units = self._eviction_units()
        size = sum(unit.size for unit in units)
        if bytes_limit is not None:
            to_delete_size = size - bytes_limit
        else:
            to_delete_size = 0
        if items_limit is not None:
            to_delete_items = len(units) - items_limit
        else:
            to_delete_items = 0
        deadline = None
        if age_limit is not None:
            deadline = datetime.datetime.now() - age_limit

        evictable = [unit for unit in units if not unit.pinned]
        evictable.sort(key=operator.attrgetter("last_access"))
        units_to_delete = []
        size_so_far = 0
        units_so_far = 0
        for unit in evictable:
            enough = (
                (size_so_far >= to_delete_size)
                and units_so_far >= to_delete_items
                and (deadline is None or deadline < unit.last_access)
            )
            if enough:
                break
            units_to_delete.append(unit)
            size_so_far += unit.size
            units_so_far += 1

        deleted = []
        reclaimed_bytes = 0
        for unit in units_to_delete:
            func_id, args_id = unit.func_id, unit.args_id
            if self._generation_is_pinned(func_id, args_id, unit.generation):
                # A reader may have opened a handle after the selection.
                continue
            if self.verbose > 10:
                print("Deleting generation {0}".format(unit.generation))
            try:
                self._evict_unit(unit)
                deleted.append(unit)
                reclaimed_bytes += unit.size
            except OSError:
                pass

        # Registrations whose owner is gone are stale: leave no ledger entry
        # behind for them so a later round is not blocked by a dead owner.
        for lease in self._iter_leases():
            if not lease["live"]:
                try:
                    os.unlink(lease["path"])
                except OSError:
                    pass

        generations = self.get_generations()
        pinned = [generation for generation in generations if generation.pinned]
        remaining = self._eviction_units()
        retained = [unit for unit in remaining if unit not in deleted]
        total_bytes = sum(generation.size for generation in generations)
        manifests = self.list_manifests()
        return self._cleanup_report(
            reclaimed_bytes=reclaimed_bytes,
            reclaimed=reclaimed_bytes,
            deleted=deleted,
            deleted_generations=[unit.generation for unit in deleted],
            retained=retained,
            pinned=pinned,
            pinned_generations=pinned,
            pinned_bytes=sum(generation.size for generation in pinned),
            generations=generations,
            manifests=manifests,
            openable_manifests=[
                manifest
                for manifest in manifests
                if self.manifest_is_openable(manifest)
            ],
            total_bytes=total_bytes,
            bytes=total_bytes,
        )

    def _get_items_to_delete(self, bytes_limit, items_limit=None, age_limit=None):
        if isinstance(bytes_limit, str):
            bytes_limit = memstr_to_bytes(bytes_limit)

        items = self.get_items()
        if not items:
            return []

        items = [item for item in items if not self._item_is_pinned(item)]

        size = sum(item.size for item in items)
        if bytes_limit is not None:
            to_delete_size = size - bytes_limit
        else:
            to_delete_size = 0
        if items_limit is not None:
            to_delete_items = len(items) - items_limit
        else:
            to_delete_items = 0
        if age_limit is not None:
            older_item = min(item.last_access for item in items) if items else None
            if age_limit.total_seconds() < 0:
                raise ValueError("age_limit has to be a positive timedelta")
            deadline = datetime.datetime.now() - age_limit
        else:
            older_item = None
            deadline = None

        if (
            to_delete_size <= 0
            and to_delete_items <= 0
            and (deadline is None or older_item is None or older_item > deadline)
        ):
            return []

        items.sort(key=operator.attrgetter("last_access"))
        items_to_delete = []
        size_so_far = 0
        items_so_far = 0
        for item in items:
            if (
                (size_so_far >= to_delete_size)
                and items_so_far >= to_delete_items
                and (deadline is None or deadline < item.last_access)
            ):
                break
            items_to_delete.append(item)
            size_so_far += item.size
            items_so_far += 1
        return items_to_delete

    def clear_location(self, location):
        """Delete location on store."""
        if location == self.location:
            rm_subdirs(location)
        else:
            shutil.rmtree(location, ignore_errors=True)

    def create_location(self, location):
        """Create object location on store"""
        mkdirp(location)

    def get_items(self, include_generations=False):
        """Returns the whole list of items available in the store.

        By default the item of a cached call is the call directory itself,
        which preserves the historical meaning of ``get_items``.  When
        ``include_generations`` is true, every archived generation under
        ``gens/vNNNNNN`` is returned as an independent item as well so that
        byte and age limits can select them.
        """
        items = []

        for dirpath, dirnames, filenames in os.walk(self.location):
            parent, basename = os.path.split(dirpath)
            is_generation_dir = (
                basename != "gens"
                and _GENERATION_RE.match(basename) is not None
                and os.path.basename(parent) == "gens"
            )
            if basename == "gens":
                continue
            if _GENERATION_RE.match(basename) and not is_generation_dir:
                dirnames[:] = []
                continue
            if is_generation_dir:
                dirnames[:] = []
                if not include_generations:
                    continue
            else:
                dirnames[:] = [
                    name for name in dirnames if include_generations or name != "gens"
                ]
                if not (
                    _check_hex(basename, 32)
                    or (
                        _check_hex(basename, 29)
                        and _check_hex(os.path.basename(parent), 3)
                    )
                ):
                    continue

            output_filename = os.path.join(dirpath, "output.pkl")
            if not os.path.exists(output_filename):
                # The current generation may have been evicted while older
                # archived generations are still in ``gens/``.  The call
                # directory itself no longer holds an item.
                if not is_generation_dir:
                    continue
            try:
                last_access = os.path.getatime(output_filename)
            except OSError:
                try:
                    last_access = os.path.getatime(dirpath)
                except OSError:
                    # The directory has already been deleted
                    continue

            last_access = datetime.datetime.fromtimestamp(last_access)
            try:
                full_filenames = [os.path.join(dirpath, fn) for fn in filenames]
                dirsize = sum(os.path.getsize(fn) for fn in full_filenames)
            except OSError:
                # Either output_filename or one of the files in
                # dirpath does not exist any more. We assume this
                # directory is being cleaned by another process already
                continue

            items.append(CacheItemInfo(dirpath, dirsize, last_access))

        return items

    def configure(self, location, verbose=1, backend_options=None):
        """Configure the store backend.

        For this backend, valid store options are 'compress' and 'mmap_mode'
        """
        if backend_options is None:
            backend_options = {}

        # setup location directory
        self.location = location
        info = None
        if not os.path.exists(self.location):
            mkdirp(self.location)
            info = {"cache_version": 2, "require_update": False}

        # Get info
        info_path = os.path.join(self.location, "store_backend_info.json")
        if os.path.exists(info_path):
            with open(info_path, "rb") as file:
                info = json.loads(file.read().decode("utf-8"))
        else:
            if info is None:
                # Cache directory without info.
                # As long as it has subdirectories,
                # we consider it uses an old cache tree
                with os.scandir(self.location) as entries:
                    for entry in entries:
                        if entry.is_dir():
                            info = {"cache_version": 1, "require_update": True}
                            break
                if info is None:
                    info = {"cache_version": 2, "require_update": False}
            with open(info_path, "wb") as file:
                file.write(json.dumps(info).encode("utf-8"))

        # Warn if an update is required
        if info["require_update"]:
            true_location = (
                f"'{os.path.dirname(location)}'"
                if os.path.basename(location) == "joblib"
                else f"pathlib.Path('{location}')"
            )
            warnings.warn(
                f"The FileSystemStoreBackend at '{self.location}' may contains "
                "items using old cache storage tree.\n"
                "The joblib cache tree has recently been updated "
                "for efficiency reasons.\n"
                "Starting with joblib 1.9, the old cache tree "
                "will no longer be supported.\n"
                f"Please run `joblib.Memory({true_location}).update_cache_tree()` "
                "to update your cache tree."
            )

        # Using old split method for older cache version
        if info["cache_version"] == 1:
            self._split_id = types.MethodType(_old_split_id, self)

        # Automatically add `.gitignore` file to the cache folder.
        # XXX: the condition is necessary because in `Memory.__init__`, the user
        # passed `location` param is modified to be either `{location}` or
        # `{location}/joblib` depending on input type (`pathlib.Path` vs `str`).
        # The proper resolution of this inconsistency is tracked in:
        # https://github.com/joblib/joblib/issues/1684
        cache_directory = (
            os.path.dirname(location)
            if os.path.dirname(location) and os.path.basename(location) == "joblib"
            else location
        )
        gitignore = os.path.join(cache_directory, ".gitignore")
        if not os.path.exists(gitignore):
            try:
                with open(gitignore, "w") as file:
                    file.write("# Created by joblib automatically.\n")
                    file.write("*\n")
            except OSError as e:
                warnings.warn(f"Unable to write {gitignore}. Exception: {e}.")

        # item can be stored compressed for faster I/O
        self.compress = backend_options.get("compress", False)

        # FileSystemStoreBackend can be used with mmap_mode options under
        # certain conditions.
        mmap_mode = backend_options.get("mmap_mode")
        if self.compress and mmap_mode is not None:
            warnings.warn(
                "Compressed items cannot be memmapped in a "
                "filesystem store. Option will be ignored.",
                stacklevel=2,
            )

        self.mmap_mode = mmap_mode
        self.verbose = verbose

    def _split_id(self, call_id):
        if len(call_id) == 0 or not _check_hex(call_id[-1], 32):
            return call_id
        return (*call_id[:-1], call_id[-1][:3], call_id[-1][3:])

    # XXX: To remove in joblib 1.9
    def update_cache_tree(self):
        # First info update
        info_path = os.path.join(self.location, "store_backend_info.json")
        info = {"cache_version": 2, "require_update": True}
        with open(info_path, "wb") as file:
            file.write(json.dumps(info).encode("utf-8"))

        # Find old cache directories
        old_cache = []
        for dirpath, _, files in os.walk(self.location):
            if not _check_hex(os.path.basename(dirpath), 32):
                continue
            if not (("output.pkl" in files) or ("metadata.json" in files)):
                continue
            old_cache.append(dirpath)

        # Replace old cache directories
        for dirpath in old_cache:
            parent, basename = os.path.split(dirpath)
            newdir_parent = os.path.join(parent, basename[:3])
            newdir = os.path.join(newdir_parent, basename[3:])
            if os.path.exists(newdir):
                # If the new cache directory already exists,
                # it is replaced depending on the last modification time
                # of 'output.pkl'
                _replace_cache_dir(dirpath, newdir)
            else:
                os.makedirs(newdir_parent, exist_ok=True)
                os.replace(dirpath, newdir)

        # Second info update
        info["require_update"] = False
        with open(info_path, "wb") as file:
            file.write(json.dumps(info).encode("utf-8"))

    def __reduce__(self):
        return (
            _reconstructStoreBackend,
            (
                self.__class__,
                self.location,
                self.verbose,
                self.compress,
                self.mmap_mode,
            ),
        )
