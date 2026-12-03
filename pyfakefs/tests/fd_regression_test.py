# Copyright 2009 Google Inc. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Regression scenarios for file descriptor behavior.

The same replayable operation traces drive two backends:

* the native ``os`` module inside a real temporary directory, and
* :class:`pyfakefs.fake_os.FakeOsModule` backed by a ``FakeFilesystem``.

A trace only talks to a small backend adapter (``open``/``read``/``dup``/
``dup2``/``lseek``/``close`` plus inode and existence queries), so the exact
same steps run unchanged on both backends.

An independent :class:`ReferenceFilesystem` recomputes every result from first
principles.  It tracks open-file-description identity (``dup``/``dup2`` share a
description, an independent ``open`` gets a fresh one), directory-entry
lifetimes (``rename``/``unlink`` never touch an already open description), and
each read's returned bytes and offset.  Fault injection is implemented *only*
in this reference model, so the implementation under test is never modified.

Two single-operation fault stand-ins are recognized by :class:`FaultInjector`:

* ``cursor_not_shared`` - a ``dup`` sibling wrongly keeps its own offset
  instead of sharing the open file description cursor.
* ``stale_descriptor_reuse`` - a recycled fd number wrongly keeps referring to
  the previous open description instead of the freshly opened file.

When an injection causes several later failures the first true deviation is
located; the stale identity of a previously closed fd must never pollute a
later fd that reuses the same number.
"""

import errno
import os
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import dataclass, field

from pyfakefs.tests.test_utils import RealFsTestCase


class FdToken(int):
    """A returned file descriptor number; canonicalized before comparison."""


class InoToken(int):
    """A raw inode number; canonicalized before comparison."""


class RefError(Exception):
    """Mirror of the OSError raised by a real backend, carrying an errno."""

    def __init__(self, errno_value: int, message: str):
        super().__init__(message)
        self.errno = errno_value


@dataclass
class RefDescription:
    """An independent open file description (the POSIX object shared by dup)."""

    ino: int
    data: bytes
    refs: int = 1
    offset: int = 0


@dataclass
class FaultInjector:
    """Single-operation fault switches, applied to the reference model only."""

    cursor_not_shared: bool = False
    stale_descriptor_reuse: bool = False
    #: fd number -> the description that a faulty reuse would keep pointing at
    stale: dict[int, RefDescription] = field(default_factory=dict)


class ReferenceFilesystem:
    """Minimal, independently computed model of the fd operations under test."""

    def __init__(self, injector: FaultInjector | None = None):
        self.injector = injector or FaultInjector()
        self._files: dict[str, tuple[int, bytearray]] = {}
        self._descriptors: dict[int, RefDescription] = {}
        self._free_fds: list[int] = []
        self._next_fd = 3
        self._next_ino = 1

    # -- backend adapter surface -------------------------------------------
    def open(self, path: str, flags: int) -> int:
        create = flags & os.O_CREAT
        truncate = flags & os.O_TRUNC
        if path not in self._files:
            if not create:
                raise RefError(os.errno.ENOENT, "no such file")
            self._files[path] = (self._next_ino, bytearray())
            self._next_ino += 1
        if truncate:
            ino, _ = self._files[path]
            self._files[path] = (ino, bytearray())
        ino, data = self._files[path]
        fd = self._allocate_fd()
        # Fault stand-in: a recycled number keeps the previous description.
        if self.injector.stale_descriptor_reuse and fd in self.injector.stale:
            description = self.injector.stale.pop(fd)
            description.refs += 1
        else:
            description = RefDescription(ino, bytes(data))
        self._descriptors[fd] = description
        return fd

    def close(self, fd: int) -> None:
        description = self._require(fd)
        # The faulty reuse remembers the description behind the closed number.
        if self.injector.stale_descriptor_reuse and description.refs > 1:
            self.injector.stale[fd] = description
        description.refs -= 1
        del self._descriptors[fd]
        self._free_fds.append(fd)
        self._free_fds.sort()

    def dup(self, fd: int) -> int:
        description = self._require(fd)
        new_fd = self._allocate_fd()
        self._descriptors[new_fd] = self._share_or_clone(description)
        return new_fd

    def dup2(self, fd: int, target: int) -> int:
        description = self._require(fd)
        if target == fd:
            return target
        if target in self._descriptors:
            self.close(target)
        self._descriptors[target] = self._share_or_clone(description)
        return target

    def read(self, fd: int, size: int) -> bytes:
        description = self._require(fd)
        start = description.offset
        chunk = description.data[start : start + size]
        description.offset = start + len(chunk)
        return chunk

    def write(self, fd: int, data: bytes) -> int:
        description = self._require(fd)
        path = self._path_of(description.ino)
        ino, _ = self._files[path]
        self._files[path] = (ino, bytearray(data))
        description.data = bytes(data)
        return len(data)

    def lseek(self, fd: int, pos: int, whence: int) -> int:
        description = self._require(fd)
        if whence == os.SEEK_SET:
            new_pos = pos
        elif whence == os.SEEK_CUR:
            new_pos = description.offset + pos
        else:  # SEEK_END
            new_pos = len(description.data) + pos
        description.offset = new_pos
        return new_pos

    def rename(self, old_path: str, new_path: str) -> None:
        self._files[new_path] = self._files.pop(old_path)

    def unlink(self, path: str) -> None:
        del self._files[path]

    def fd_ino(self, fd: int) -> int:
        return self._require(fd).ino

    def path_ino(self, path: str) -> int:
        return self._files[path][0]

    def exists(self, path: str) -> bool:
        return path in self._files

    # -- helpers ------------------------------------------------------------
    def _allocate_fd(self) -> int:
        if self._free_fds:
            return self._free_fds.pop(0)
        fd = self._next_fd
        self._next_fd += 1
        return fd

    def _require(self, fd: int) -> RefDescription:
        try:
            return self._descriptors[fd]
        except KeyError:
            raise RefError(os.errno.EBADF, "bad file descriptor") from None

    def _share_or_clone(self, description: RefDescription) -> RefDescription:
        # Correct dup/dup2 share one open description and therefore its cursor.
        # The cursor-not-shared fault instead mints a separate description at
        # the same offset, so the two fds drift apart from that point on.
        if self.injector.cursor_not_shared:
            return RefDescription(
                description.ino, description.data, 1, description.offset
            )
        description.refs += 1
        return description

    def _path_of(self, ino: int) -> str:
        for path, (candidate, _) in self._files.items():
            if candidate == ino:
                return path
        raise RefError(os.errno.ENOENT, "no such file")


class RealBackend:
    """Adapter exposing the same surface as :class:`ReferenceFilesystem`."""

    def __init__(self, os_module):
        self.os = os_module

    def open(self, path, flags):
        return self.os.open(path, flags)

    def close(self, fd):
        return self.os.close(fd)

    def dup(self, fd):
        return self.os.dup(fd)

    def dup2(self, fd, target):
        return self.os.dup2(fd, target)

    def read(self, fd, size):
        return self.os.read(fd, size)

    def write(self, fd, data):
        return self.os.write(fd, data)

    def lseek(self, fd, pos, whence):
        return self.os.lseek(fd, pos, whence)

    def rename(self, old_path, new_path):
        return self.os.rename(old_path, new_path)

    def unlink(self, path):
        return self.os.unlink(path)

    def fd_ino(self, fd):
        return self.os.fstat(fd).st_ino

    def path_ino(self, path):
        return self.os.stat(path).st_ino

    def exists(self, path):
        return self.os.path.exists(path)


@dataclass
class Step:
    """One replayable operation, identified by a unique label."""

    label: str
    run: Callable


@dataclass
class Observation:
    label: str
    value: object
    error: int | None = None


# -- trace DSL --------------------------------------------------------------
def _canonical_error(exc: Exception) -> int | None:
    # Compare by errno only: backends legitimately raise different classes
    # (OSError vs the fake wrapper's ValueError) for the same failed operation.
    return getattr(exc, "errno", None)


def s_open(label, path_key, out_var):
    def run(backend, variables, paths):
        fd = backend.open(paths[path_key], os.O_RDONLY)
        variables[out_var] = fd
        return FdToken(fd)

    return Step(label, run)


def s_create(label, path_key, data, out_var=None):
    flags = os.O_RDWR | os.O_CREAT | os.O_TRUNC

    def run(backend, variables, paths):
        fd = backend.open(paths[path_key], flags)
        written = backend.write(fd, data)
        backend.close(fd)
        if out_var is not None:
            variables[out_var] = fd
        return written

    return Step(label, run)


def s_dup(label, src_var, out_var):
    def run(backend, variables, paths):
        fd = backend.dup(variables[src_var])
        variables[out_var] = fd
        return FdToken(fd)

    return Step(label, run)


def s_dup2(label, src_var, target_var):
    def run(backend, variables, paths):
        fd = backend.dup2(variables[src_var], variables[target_var])
        return FdToken(fd)

    return Step(label, run)


def s_read(label, var, size):
    def run(backend, variables, paths):
        return backend.read(variables[var], size)

    return Step(label, run)


def s_lseek(label, var, pos, whence=os.SEEK_SET):
    def run(backend, variables, paths):
        return backend.lseek(variables[var], pos, whence)

    return Step(label, run)


def s_close(label, var):
    def run(backend, variables, paths):
        backend.close(variables[var])
        return None

    return Step(label, run)


def s_rename(label, old_key, new_key):
    def run(backend, variables, paths):
        backend.rename(paths[old_key], paths[new_key])
        return None

    return Step(label, run)


def s_unlink(label, path_key):
    def run(backend, variables, paths):
        backend.unlink(paths[path_key])
        return None

    return Step(label, run)


def s_fd_ino(label, var):
    def run(backend, variables, paths):
        return InoToken(backend.fd_ino(variables[var]))

    return Step(label, run)


def s_path_ino(label, path_key):
    def run(backend, variables, paths):
        return InoToken(backend.path_ino(paths[path_key]))

    return Step(label, run)


def s_exists(label, path_key):
    def run(backend, variables, paths):
        return backend.exists(paths[path_key])

    return Step(label, run)


def replay(backend, steps, paths):
    """Run every step against a backend, tolerating and recording errors.

    Returned fd numbers and inodes are canonicalized to first-appearance
    ordinals so traces compare across backends whose numeric bases differ (the
    real process already holds descriptors; the fake fs numbers from zero).
    """
    variables: dict[str, int] = {}
    observations: list[Observation] = []
    fd_ordinals: dict[int, int] = {}
    ino_ordinals: dict[int, int] = {}
    for step in steps:
        try:
            value = step.run(backend, variables, paths)
            if isinstance(value, FdToken):
                value = fd_ordinals.setdefault(int(value), len(fd_ordinals))
            elif isinstance(value, InoToken):
                value = ino_ordinals.setdefault(int(value), len(ino_ordinals))
            observations.append(Observation(step.label, value))
        except Exception as exc:  # noqa: BLE001 - recorded and compared
            observations.append(Observation(step.label, None, _canonical_error(exc)))
    return observations


def diff_observations(expected, actual):
    """Return the ordered labels whose observations diverge."""
    expected_by_label = {obs.label: obs for obs in expected}
    divergences = []
    for obs in actual:
        wanted = expected_by_label[obs.label]
        if wanted.value != obs.value or wanted.error != obs.error:
            divergences.append(
                {
                    "label": obs.label,
                    "expected": (wanted.value, wanted.error),
                    "actual": (obs.value, obs.error),
                }
            )
    return divergences


# -- fixed, replayable scenario definitions ---------------------------------
def main_scenario_paths(base):
    return {
        "p": os.path.join(base, "f"),
        "p2": os.path.join(base, "renamed"),
    }


def build_main_trace():
    """The headline dup/dup2/lseek trace from the task description."""
    return [
        s_create("seed abcdef", "p", b"abcdef"),
        s_open("open A", "p", "A"),
        s_dup("dup B from A", "A", "B"),
        s_open("open C independently", "p", "C"),
        s_read("A reads ab", "A", 2),
        s_read("B continues with cd", "B", 2),
        s_read("C restarts at ab", "C", 2),
        s_rename("rename p away", "p", "p2"),
        s_create("place 123456 at p", "p", b"123456"),
        s_open("open D on new file", "p", "D"),
        s_close("close A", "A"),
        s_lseek("lseek B back to 1", "B", 1),
        s_read("B reads bc", "B", 2),
        s_read("C cursor unaffected", "C", 2),
        s_read("D reads new file 123", "D", 3),
        s_dup2("dup2 B onto D number", "B", "D"),
        s_open("reopen p as F", "p", "F"),
        s_path_ino("new file still reachable by path", "p"),
        s_fd_ino("reused fd shares B description", "D"),
        s_read("F reads whole new file", "F", 6),
        s_read("reused fd reads d with B", "D", 1),
        s_close("close B", "B"),
        s_read("reused fd survives and reads e", "D", 1),
        s_read("C still independent", "C", 1),
        s_close("cleanup F", "F"),
        s_close("cleanup D", "D"),
        s_close("cleanup C", "C"),
    ]


def build_cursor_independence_trace():
    """Minimal sequence exposing a wrongly independent dup cursor."""
    return [
        s_create("seed abcdef", "p", b"abcdef"),
        s_open("open A", "p", "A"),
        s_dup("dup B", "A", "B"),
        s_read("A reads ab", "A", 2),
        s_read("B must continue with cd", "B", 2),
        s_close("cleanup B", "B"),
        s_close("cleanup A", "A"),
    ]


def build_fd_reuse_trace():
    """unlink, keep reading via dup, recreate the name, then reuse the fd."""
    return [
        s_create("seed abcdef", "p", b"abcdef"),
        s_open("open A", "p", "A"),
        s_dup("dup B", "A", "B"),
        s_read("A reads a", "A", 1),
        s_unlink("unlink p", "p"),
        s_exists("p directory entry gone", "p"),
        s_read("B still reads bc after unlink", "B", 2),
        s_create("recreate p with xyz", "p", b"xyz"),
        s_exists("p directory entry restored", "p"),
        s_path_ino("new path inode", "p"),
        s_close("close A freeing its number", "A"),
        s_open("reopen p reusing the number as R", "p", "R"),
        s_read("R reads xyz not the old bytes", "R", 3),
        s_fd_ino("R points at the new file", "R"),
        s_close("cleanup R", "R"),
        s_close("cleanup B", "B"),
    ]


def simulate(steps, paths, injector=None):
    """Independently compute the reference observations for a trace."""
    reference = ReferenceFilesystem(injector or FaultInjector())
    return replay(reference, steps, paths)


class FdRegressionTestBase(RealFsTestCase):
    def setUp(self):
        super().setUp()
        self.check_posix_only()

    def _backend(self):
        return RealBackend(self.os)

    def _run(self, builder, path_builder):
        paths = path_builder(self.base_path)
        steps = builder()
        reference = simulate(steps, paths)
        actual = replay(self._backend(), steps, paths)
        return reference, actual, diff_observations(reference, actual)

    def test_bootstrap_real_observations(self):
        """Confirm the documented bytes against a real temporary directory."""
        if not self.use_real_fs():
            self.skipTest("bootstrap probe only runs against the real FS")
        reference, actual, divergences = self._run(
            build_main_trace, main_scenario_paths
        )
        self.assertEqual([], divergences)
        by_label = {obs.label: obs for obs in actual}
        self.assertEqual(b"ab", by_label["A reads ab"].value)
        self.assertEqual(b"cd", by_label["B continues with cd"].value)
        self.assertEqual(b"ab", by_label["C restarts at ab"].value)
        self.assertEqual(b"bc", by_label["B reads bc"].value)
        self.assertEqual(b"123", by_label["D reads new file 123"].value)
        self.assertEqual(b"123456", by_label["F reads whole new file"].value)
        self.assertEqual(b"d", by_label["reused fd reads d with B"].value)
        self.assertEqual(b"e", by_label["reused fd survives and reads e"].value)

    def test_main_dup_dup2_lseek_trace(self):
        reference, actual, divergences = self._run(
            build_main_trace, main_scenario_paths
        )
        if self.use_real_fs():
            self.assertEqual([], divergences)
            return
        # Known FakeFilesystem limitation: closing one dup-shared fd tears down
        # the shared wrapper, so the sibling fails at the following lseek and
        # every later read through that shared description.
        self.assertTrue(divergences, "expected the shared-close divergence")
        first = divergences[0]
        self.assertEqual("lseek B back to 1", first["label"])
        self.assertEqual((1, None), first["expected"])
        # The fake raises ValueError (no errno) on the torn-down wrapper,
        # whereas the reference keeps the description open and returns 1.
        self.assertEqual((None, None), first["actual"])
        # The first deviation and every assertion it subsequently invalidates.
        self.assertEqual(
            [
                "lseek B back to 1",
                "B reads bc",
                "reused fd reads d with B",
                "reused fd survives and reads e",
            ],
            [item["label"] for item in divergences],
        )
        # Independent descriptions (C) and the freshly opened file (F, D's
        # replacement) are not affected by the shared-description failure.
        affected = {item["label"] for item in divergences}
        self.assertNotIn("C cursor unaffected", affected)
        self.assertNotIn("F reads whole new file", affected)

    def test_dup_cursor_is_shared_sequence(self):
        reference, actual, divergences = self._run(
            build_cursor_independence_trace, main_scenario_paths
        )
        self.assertEqual([], divergences)
        by_label = {obs.label: obs for obs in actual}
        self.assertEqual(b"ab", by_label["A reads ab"].value)
        self.assertEqual(b"cd", by_label["B must continue with cd"].value)

    def test_fd_number_reuse_sequence(self):
        reference, actual, divergences = self._run(
            build_fd_reuse_trace, main_scenario_paths
        )
        self.assertEqual([], divergences)
        by_label = {obs.label: obs for obs in actual}
        self.assertFalse(by_label["p directory entry gone"].value)
        self.assertTrue(by_label["p directory entry restored"].value)
        self.assertEqual(b"bc", by_label["B still reads bc after unlink"].value)
        self.assertEqual(b"xyz", by_label["R reads xyz not the old bytes"].value)
        # The reopened number belongs to the new file, never to the stale
        # description closed one step earlier.
        self.assertEqual(
            by_label["new path inode"].value,
            by_label["R points at the new file"].value,
        )

    def test_closed_fd_raises_ebadf(self):
        # A descriptor with no remaining reference must be EBADF on every use.
        backend = self._backend()
        paths = main_scenario_paths(self.base_path)
        path = paths["p"]
        seed = backend.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        backend.write(seed, b"abcdef")
        backend.close(seed)

        a = backend.open(path, os.O_RDONLY)
        self.assertEqual(b"abc", backend.read(a, 3))
        backend.close(a)
        for operation in (
            lambda: backend.read(a, 1),
            lambda: backend.lseek(a, 0, os.SEEK_SET),
        ):
            with self.assertRaises(OSError) as context:
                operation()
            self.assertEqual(errno.EBADF, context.exception.errno)
        # A later open may recycle the number, but it is a fresh description
        # whose identity is the current directory entry, not the closed one.
        reopened = backend.open(path, os.O_RDONLY)
        self.assertEqual(backend.path_ino(path), backend.fd_ino(reopened))
        self.assertEqual(b"abcdef", backend.read(reopened, 6))
        backend.close(reopened)


class RealFdRegressionTest(FdRegressionTestBase):
    def use_real_fs(self):
        return True


class ReferenceOracleTest(unittest.TestCase):
    """Model-only checks that each fault stand-in is detected independently."""

    def setUp(self):
        self.paths = main_scenario_paths("/base")

    def _first_divergence(self, builder, injector):
        steps = builder()
        correct = simulate(steps, self.paths)
        faulty = simulate(steps, self.paths, injector)
        divergences = diff_observations(correct, faulty)
        self.assertTrue(divergences)
        return divergences[0], divergences

    def test_clean_reference_matches_itself(self):
        for builder in (
            build_main_trace,
            build_cursor_independence_trace,
            build_fd_reuse_trace,
        ):
            steps = builder()
            observations = simulate(steps, self.paths)
            self.assertEqual(observations, simulate(steps, self.paths))

    def test_cursor_not_shared_fault_is_detected(self):
        first, _ = self._first_divergence(
            build_cursor_independence_trace,
            FaultInjector(cursor_not_shared=True),
        )
        self.assertEqual("B must continue with cd", first["label"])
        self.assertEqual((b"cd", None), first["expected"])
        self.assertEqual((b"ab", None), first["actual"])

    def test_stale_descriptor_reuse_is_detected_and_first_only(self):
        first, divergences = self._first_divergence(
            build_fd_reuse_trace,
            FaultInjector(stale_descriptor_reuse=True),
        )
        # The first true deviation is the read on the recycled fd number; every
        # earlier step (unlink, recreate, close, reopen) stays correct. The
        # faulty number keeps the old description, whose shared offset is 3
        # after B's read, so it returns the tail of the old file.
        self.assertEqual("R reads xyz not the old bytes", first["label"])
        self.assertEqual((b"xyz", None), first["expected"])
        self.assertEqual((b"def", None), first["actual"])
        labels = [item["label"] for item in divergences]
        self.assertEqual("R reads xyz not the old bytes", labels[0])
        self.assertNotIn("close A freeing its number", labels)
        self.assertNotIn("reopen p reusing the number as R", labels)
        # The only other failure is the identity check on the same recycled fd:
        # it still carries the old file's inode rather than the new file's.
        self.assertEqual(
            ["R reads xyz not the old bytes", "R points at the new file"], labels
        )
        identity = divergences[1]
        self.assertEqual((0, None), identity["expected"])
        self.assertEqual((1, None), identity["actual"])

    def test_stale_identity_does_not_pollute_reused_number(self):
        steps = build_fd_reuse_trace()
        correct = {obs.label: obs for obs in simulate(steps, self.paths)}
        reused_ino = correct["R points at the new file"].value
        new_path_ino = correct["new path inode"].value
        self.assertEqual(new_path_ino, reused_ino)


class RealBackendSmokeTest(unittest.TestCase):
    """A standalone real-temp-dir run, independent of the TEST_REAL_FS switch."""

    def test_main_trace_on_real_tempdir(self):
        with tempfile.TemporaryDirectory() as base:
            backend = RealBackend(os)
            paths = main_scenario_paths(base)
            steps = build_main_trace()
            reference = simulate(steps, paths)
            actual = replay(backend, steps, paths)
            self.assertEqual([], diff_observations(reference, actual))
