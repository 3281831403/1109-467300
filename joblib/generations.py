"""Generation-aware cache dependencies and read handles.

The classes in this module implement the low-level pieces used by
:class:`joblib.Memory` to keep several generations of a cached value
alive, to publish manifests that depend on exact generations, and to
hold explicit read handles whose liveness can be checked by the
operating system.

The actual storage logic lives in
:class:`joblib._store_backends.FileSystemStoreBackend`.
"""

import datetime
import hashlib
import json
import os
import socket
import threading
import time
from dataclasses import dataclass, field

try:  # pragma: no cover - platform dependent
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:  # pragma: no cover - platform dependent
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


_MANIFEST_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


def _format_time(timestamp):
    try:
        return datetime.datetime.fromtimestamp(
            timestamp, tz=datetime.timezone.utc
        ).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def is_valid_manifest_id(manifest_id):
    return (
        isinstance(manifest_id, str)
        and bool(manifest_id)
        and set(manifest_id) <= _MANIFEST_ID_CHARS
    )


def make_manifest_id(entries):
    """Build a deterministic id for a list of dependencies."""
    payload = [
        [str(entry.func_id), str(entry.args_id), int(entry.generation)]
        for entry in entries
    ]
    digest = hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return digest


def lease_name(func_id, args_id, generation):
    """Return a prefix used for the lease registrations of a generation."""
    payload = json.dumps(
        [str(func_id), str(args_id), int(generation)],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _lock(fd, exclusive, blocking):
    """Try to acquire an advisory lock on *fd*.

    Returns True when the lock was acquired and False when a non-blocking
    attempt found the lock busy.  ``flock`` locks belong to the open file
    description, so they are released automatically when the process exits,
    including when it is killed with SIGKILL.
    """
    if fcntl is not None:
        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if not blocking:
            flags |= fcntl.LOCK_NB
        try:
            fcntl.flock(fd, flags)
        except (BlockingIOError, InterruptedError):
            return False
        return True

    if msvcrt is not None:  # pragma: no cover - Windows
        # msvcrt does not offer shared locks.  Exclusive locks keep the
        # liveness semantics correct even if they serialize readers.
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, mode, 1)
        except OSError:
            return False
        return True

    return True  # pragma: no cover - no locking primitive available


def _unlock(fd):
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return

    if msvcrt is not None:  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


def lease_is_live(path):
    """Return whether a process currently holds an advisory lease lock.

    The file modification time is deliberately ignored: a registration can
    be old while its owner is still reading a memmap, and it can be recent
    after its owner was killed.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False

    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, InterruptedError):
                return True
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        if msvcrt is not None:  # pragma: no cover - Windows
            # Windows can only lock existing bytes; the owner writes the
            # owner description first.
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            return False
        return True  # pragma: no cover - no locking primitive available
    finally:
        os.close(fd)


def lease_owner(fd):
    """Return the owner description stored in a lease file."""
    try:
        with os.fdopen(os.dup(fd), "rb") as f:
            payload = f.read()
        if not payload:
            return {}
        owner = json.loads(payload.decode("utf-8"))
        return owner if isinstance(owner, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


@dataclass(frozen=True)
class Dependency:
    """An exact generation of a cached value."""

    func_id: str
    args_id: str
    generation: int = 1
    size: int = 0
    exists: bool = True

    @property
    def call_id(self):
        return (self.func_id, self.args_id)

    @property
    def key(self):
        return (self.func_id, self.args_id, int(self.generation))

    def as_dict(self):
        return {
            "func_id": self.func_id,
            "args_id": self.args_id,
            "call_id": list(self.call_id),
            "generation": int(self.generation),
            "generation_id": int(self.generation),
            "bytes": int(self.size),
            "size": int(self.size),
            "exists": bool(self.exists),
        }


class ManifestEntry(Dependency):
    """A dependency recorded in a published manifest."""

    pass


@dataclass
class Generation:
    """A generation of a cached value as found on disk."""

    func_id: str
    args_id: str
    generation: int
    size: int
    last_access: datetime.datetime
    path: str = None
    current: bool = False
    pinned: bool = False
    referenced_by: tuple = ()
    exists: bool = True

    @property
    def call_id(self):
        return (self.func_id, self.args_id)

    @property
    def key(self):
        return (self.func_id, self.args_id, int(self.generation))

    def as_dict(self):
        try:
            last_access = self.last_access.isoformat()
        except AttributeError:
            last_access = str(self.last_access)
        return {
            "func_id": self.func_id,
            "args_id": self.args_id,
            "call_id": list(self.call_id),
            "generation": int(self.generation),
            "generation_id": int(self.generation),
            "bytes": int(self.size),
            "size": int(self.size),
            "path": self.path,
            "current": bool(self.current),
            "pinned": bool(self.pinned),
            "referenced_by": list(self.referenced_by),
            "last_access": last_access,
            "exists": bool(self.exists),
        }


@dataclass
class Manifest:
    """A published list of exact cache generations."""

    manifest_id: str
    entries: list
    created_at: float = field(default_factory=time.time)
    path: str = None
    backend: object = field(default=None, repr=False, compare=False)

    @property
    def id(self):
        return self.manifest_id

    @property
    def dependencies(self):
        return tuple(self.entries)

    @property
    def chunks(self):
        return tuple(self.entries)

    def openable(self):
        if self.backend is None:
            return False
        return self.backend.manifest_is_openable(self)

    def open(self, mmap_mode=None):
        if self.backend is None:
            raise RuntimeError("This manifest is not attached to a store backend")
        return self.backend.open_manifest(self, mmap_mode=mmap_mode)

    def read_handle(self, mmap_mode=None):
        return self.open(mmap_mode=mmap_mode)

    def clear(self):
        if self.backend is None:
            raise RuntimeError("This manifest is not attached to a store backend")
        return self.backend.clear_manifest(self)

    def as_dict(self):
        return {
            "manifest_id": self.manifest_id,
            "id": self.manifest_id,
            "created_at": self.created_at,
            "dependencies": [entry.as_dict() for entry in self.entries],
            "chunks": [entry.as_dict() for entry in self.entries],
            "openable": self.openable(),
        }

    def __str__(self):
        return self.manifest_id


class Lease:
    """A read lease backed by an advisory file lock.

    Each lease has its own registration file so that releasing it never
    races with a concurrent reader of the same generation.  The file name
    is derived from the generation but made unique with the process id and
    a random suffix.
    """

    def __init__(self, backend, entry, fd, path, owner):
        self.store_backend = backend
        self.entry = entry
        self.func_id = entry.func_id
        self.args_id = entry.args_id
        self.generation = int(entry.generation)
        self.path = path
        self.fd = fd
        self.owner = owner
        self._released = False

    @property
    def call_id(self):
        return (self.func_id, self.args_id)

    @property
    def live(self):
        return lease_is_live(self.path)

    def release(self):
        if self._released:
            return
        self._released = True
        fd, self.fd = self.fd, None
        if fd is not None:
            _unlock(fd)
            os.close(fd)
        try:
            os.unlink(self.path)
        except OSError:
            pass

    close = release

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()

    def __del__(self):
        try:
            self.release()
        except Exception:
            pass


class ReadHandle:
    """An explicit handle pinning one or more cache generations.

    The handle holds a shared advisory lock for every generation it reads.
    The lock is released when the handle is closed or when the owning
    process exits, which makes stale registrations distinguishable from
    slow readers: the operating system, not a file timestamp, decides.
    """

    def __init__(self, backend, entries, mmap_mode=None, manifest=None):
        self.store_backend = backend
        self.entries = list(entries)
        self.mmap_mode = mmap_mode
        self.manifest = manifest
        self._leases = []
        self.closed = False
        try:
            self._acquire()
        except BaseException:
            self.release()
            raise

    @property
    def dependencies(self):
        return tuple(self.entries)

    @property
    def generations(self):
        return tuple(entry.generation for entry in self.entries)

    @property
    def keys(self):
        return tuple(entry.call_id for entry in self.entries)

    @property
    def leases(self):
        return tuple(self._leases)

    def _acquire(self):
        for entry in self.entries:
            lease = self.store_backend._acquire_lease(entry)
            self._leases.append(lease)

    def __len__(self):
        return len(self.entries)

    def __iter__(self):
        for value in self.values():
            yield value

    def _find(self, key):
        if isinstance(key, int):
            try:
                return self.entries[key]
            except IndexError as exc:
                raise KeyError(key) from exc
        if isinstance(key, (str, bytes)):
            key = (key,)
        key = tuple(key)
        for entry in self.entries:
            if entry.call_id == key or entry.key == key:
                return entry
        raise KeyError(key)

    def get(self, key=None, default=None):
        """Load a value pinned by this handle.

        With a single dependency, ``handle.get()`` returns its value.  With
        several dependencies, pass an index, a ``(func_id, args_id)`` pair,
        or a full ``(func_id, args_id, generation)`` triple.
        """
        if key is None:
            if len(self.entries) != 1:
                raise TypeError(
                    "A key is required when a read handle pins several generations"
                )
            entry = self.entries[0]
        else:
            try:
                entry = self._find(key)
            except KeyError:
                if default is not None:
                    return default
                raise
        if self.closed:
            raise RuntimeError("The read handle has been closed")
        return self.store_backend._load_generation(entry, self.mmap_mode)

    def values(self):
        return [self.get(index) for index in range(len(self.entries))]

    def __getitem__(self, key):
        return self.get(key)

    def release(self):
        if self.closed:
            return
        self.closed = True
        leases, self._leases = self._leases, []
        for lease in leases:
            lease.release()

    close = release

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()

    def __del__(self):
        try:
            self.release()
        except Exception:
            pass


class Report(dict):
    """A mapping with convenient attribute access."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class CleanupReport(Report):
    """Result of :meth:`Memory.reduce_size`."""


class HandoverReport(Report):
    """Snapshot returned by :meth:`Memory.handover_report`."""


def build_lease_owner():
    return {
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "thread": threading.get_ident(),
        "acquired_at": _format_time(time.time()),
    }
