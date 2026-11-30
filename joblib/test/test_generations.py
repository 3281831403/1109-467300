"""Tests for generation-aware cache retention and read handles."""

import datetime
import os
import subprocess
import sys
import textwrap
import time

from joblib.memory import Memory
from joblib.testing import raises

from .common import np, with_numpy


def _make_cache(tmp_path, values=(1,)):
    memory = Memory(location=str(tmp_path), verbose=0)
    calls = []

    @memory.cache
    def chunk(key):
        calls.append(key)
        return {"key": key, "value": len(calls)}

    results = [chunk.call_and_shelve(key) for key in values]
    return memory, chunk, results, calls


def test_reference_keeps_old_generation(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)

    old = results[0]
    assert old.generation == 1
    old_value = old.get()

    chunk.call(1)
    assert chunk.get_generation(1) == 2
    assert old.generation == 1
    assert old.get() == old_value
    assert chunk(1)["value"] != old_value["value"]


def test_reference_keeps_reading_when_new_generation_is_written(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    old = results[0]

    handle = old.read_handle()
    chunk.call(1)

    assert handle.get() == old.get()
    assert [
        generation.generation
        for generation in handle.store_backend.get_generations(
            (old.func_id, old.args_id)
        )
    ] == [1, 2]


def test_manifest_records_exact_generations(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path, values=(0, 1))
    k = results[0]
    s = results[1]

    manifest = memory.publish_manifest([k, s])
    loaded = memory.load_manifest(manifest.manifest_id)

    assert [
        (entry.func_id, entry.args_id, entry.generation) for entry in loaded.entries
    ] == [
        (k.func_id, k.args_id, k.generation),
        (s.func_id, s.args_id, s.generation),
    ]
    assert loaded.openable()
    assert manifest.entries[0].size > 0


def test_manifest_survives_newer_generation(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    manifest = memory.publish_manifest([k])

    chunk.call(1)
    assert memory.store_backend.get_generation((k.func_id, k.args_id)) == 2

    handle = memory.open_manifest(manifest)
    assert handle.get() == k.get()
    assert loaded_generations(handle) == [1]


def loaded_generations(handle):
    return [entry.generation for entry in handle.entries]


def test_pinned_generation_is_reported_and_retained(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    handle = memory.read_handle([k])

    time.sleep(0.2)
    chunk.call(1)
    report = memory.reduce_size(age_limit=datetime.timedelta(seconds=0.1))

    assert report.pinned
    assert all(generation.generation == 1 for generation in report.pinned)
    assert report.pinned_bytes > 0
    assert k.get() is not None

    handle.release()
    time.sleep(0.2)
    second = memory.reduce_size(age_limit=datetime.timedelta(seconds=0.1))
    assert not second.pinned
    assert not memory.store_backend.manifest_is_openable(memory.publish_manifest([k]))


def test_unpinned_old_generation_is_evicted_with_age_limit(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    time.sleep(0.2)
    chunk.call(1)
    report = memory.reduce_size(age_limit=datetime.timedelta(seconds=0.1))

    # The old generation is selected using the historical age semantics;
    # the generation written after the deadline survives.
    assert 1 in report.deleted_generations
    assert 2 not in report.deleted_generations
    assert [generation.generation for generation in chunk.generations(1)] == [2]


def test_unused_manifest_does_not_pin_generation(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    memory.publish_manifest([k])

    # The manifest is only a record of dependencies. It must not keep the
    # generation alive without an explicit read handle.
    chunk.call(1)
    report = memory.reduce_size(age_limit=datetime.timedelta(seconds=0))
    assert 1 in report.deleted_generations


def test_slow_reader_with_live_handle_is_not_treated_as_stale(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    handle = memory.read_handle([k])

    # An old registration with no recent mtime update must still count as
    # live because the owner still holds the OS lock.
    owner_path = handle.leases[0].path
    old_time = time.time() - 10 * 24 * 3600
    os.utime(owner_path, (old_time, old_time))

    report = memory.reduce_size(bytes_limit=0)
    assert report.pinned
    assert k.get() is not None


def test_stale_registration_without_live_owner(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    chunk(1)

    leases_dir = memory.store_backend._leases_dir()
    os.makedirs(leases_dir, exist_ok=True)
    stale = os.path.join(
        leases_dir,
        memory.store_backend._lease_paths(k.func_id, k.args_id, 1).__class__.__name__
        and "dead.lease",
    )
    with open(stale, "w") as f:
        f.write('{"pid": 999999, "generation": 1}')

    report = memory.reduce_size(bytes_limit=0)
    assert not os.path.exists(stale)
    assert 1 in report.deleted_generations


def test_handover_report_deduplicates_space(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path, values=(0, 1))
    k, s = results
    manifest = memory.publish_manifest([k, s])

    report = memory.handover_report()
    unique = {(g.func_id, g.args_id, g.generation) for g in report.generations}
    assert report.total_bytes == sum(g.size for g in report.generations)
    assert len(unique) == len(report.generations)
    assert manifest in report.manifests
    assert manifest in report.openable_manifests
    assert {chunk["manifest_id"] for chunk in report.chunks} == {manifest.manifest_id}


def test_memorized_result_generation_roundtrip(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    old = results[0]
    chunk.call(1)

    assert old.generation == 1
    assert old.get() == {"key": 1, "value": 1}

    new = chunk.call_and_shelve(1)
    assert new.generation == 2
    assert new.get() == {"key": 1, "value": 2}


def test_killed_holder_lease_is_not_live(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]

    script = textwrap.dedent(
        f"""
        import sys
        from joblib.memory import Memory, MemorizedResult

        memory = Memory(location={str(tmp_path)!r}, verbose=0)
        reference = MemorizedResult(
            memory.store_backend,
            ({k.func_id!r}, {k.args_id!r}),
            generation={k.generation},
        )
        handle = reference.read_handle()
        print("ready", flush=True)
        sys.stdin.read()
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout.readline().strip() == "ready"
        assert memory.reduce_size(bytes_limit=0).pinned
        proc.kill()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    # A live handle in a process killed with SIGKILL is stale even though
    # the registration file is recent.  It must not be mistaken for a slow
    # reader.
    report = memory.reduce_size(bytes_limit=0)
    assert not report.pinned
    assert 1 in report.deleted_generations


def test_plain_load_does_not_register_dependencies(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    path = os.path.join(
        memory.store_backend.location,
        *memory.store_backend._split_id((k.func_id, k.args_id)),
        "output.pkl",
    )
    from joblib import load

    assert load(path) == {"key": 1, "value": 1}
    assert not os.path.isdir(memory.store_backend._leases_dir())

    chunk.call(1)
    report = memory.reduce_size(bytes_limit=0)
    assert 1 in report.deleted_generations


@with_numpy
def test_mmap_read_handle_keeps_generation_alive(tmp_path):
    memory = Memory(location=str(tmp_path), verbose=0, mmap_mode="r")

    @memory.cache
    def make_image(scale):
        return np.ones(16, dtype=np.float64) * scale

    reference = make_image.call_and_shelve(2)
    handle = reference.read_handle(mmap_mode="r")
    value = handle.get()
    assert isinstance(value, np.memmap)

    make_image.call(3)
    assert reference.get().tolist() == [2.0] * 16
    report = memory.reduce_size(bytes_limit=0)
    assert report.pinned
    assert 1 in {generation.generation for generation in report.pinned}


def test_manifest_open_without_handle_is_evictable(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    manifest = memory.publish_manifest([k])
    chunk.call(1)

    # The manifest is an ordinary published list; reading it is lazy and
    # does not pin anything by itself.
    report = memory.reduce_size(age_limit=datetime.timedelta(seconds=0))
    assert 1 in report.deleted_generations
    assert not manifest.openable()

    with raises(KeyError):
        manifest.open().get()


def test_clear_reference_does_not_discard_pinned_archive(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    handle = memory.read_handle([k])
    chunk.call(1)

    # Clearing the current value must not wipe an archived generation that
    # a reader still holds, even when both share the same cache key.
    assert k.clear() is False
    assert k.get() is not None
    assert handle.get() is not None

    handle.release()
    assert k.clear() is True
    with raises(KeyError):
        k.get()


def test_eviction_rechecks_pin_before_deleting(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    chunk.call(1)
    handle = memory.read_handle([k])

    report = memory.reduce_size(bytes_limit=0, age_limit=datetime.timedelta(seconds=0))
    assert 1 in {generation.generation for generation in report.pinned}
    assert 1 not in report.deleted_generations
    assert handle.get() is not None


def test_archived_generation_remains_visible_after_current_eviction(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    handle = memory.read_handle([k])
    chunk.call(1)

    report = memory.reduce_size(bytes_limit=0, age_limit=datetime.timedelta(seconds=0))
    # Only the current generation (2) is unpinned and old enough; the pinned
    # archive remains discoverable for later cleanup rounds.
    assert report.deleted_generations == [2]
    assert [generation.generation for generation in chunk.generations(1)] == [1]

    handle.release()
    time.sleep(0.2)
    report = memory.reduce_size(age_limit=datetime.timedelta(seconds=0.1))
    assert 1 in report.deleted_generations
    assert chunk.generations(1) == []


def test_open_missing_generation_raises(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    from joblib.generations import ManifestEntry

    missing = ManifestEntry(k.func_id, k.args_id, 99, 0)
    with raises(KeyError):
        memory.read_handle([missing])


def test_manifest_openable_only_depends_on_recorded_generations(tmp_path):
    memory, chunk, results, _ = _make_cache(tmp_path)
    k = results[0]
    manifest = memory.publish_manifest([k])
    chunk.call(1)

    # A manifest records what the derived value was built from; it must not
    # be rewritten to point at whatever generation happens to be current.
    loaded = memory.load_manifest(manifest.manifest_id)
    assert [entry.generation for entry in loaded.entries] == [1]
    assert loaded.openable()
    assert loaded.open().get() == k.get()


def test_reduce_size_without_limits_keeps_generations(tmp_path):
    memory, chunk, _, _ = _make_cache(tmp_path)
    chunk.call(1)
    assert memory.reduce_size() is None
    assert [generation.generation for generation in chunk.generations(1)] == [1, 2]
