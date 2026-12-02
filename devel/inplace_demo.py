"""
Demonstration and audit printout for the bounded-scratch in-place applier.

Run from the repository root with the project virtualenv:

    .venv/bin/python devel/inplace_demo.py

It builds the four-byte work order described in the task, the explicit
backjump patch, and the out-of-range/extra patches, prints the feasible
order with the exact old bytes that must be held, and cross-checks every
result against the original entry points (bsdiff4.core.patch and the
on-disk bspatch4 CLI) on a small source volume.
"""
import os
import subprocess
import sys
import tempfile
from io import BytesIO

from bsdiff4 import patch as core_patch
from bsdiff4.format import write_patch, pack_control_block, read_patch

sys.path.insert(0, os.path.dirname(__file__))
from inplace import (  # noqa: E402
    SRC, DST_SWAP, apply_inplace, expand_orders, minimum_hold,
    patch_backjump, patch_out_of_range, plan_inplace, InfeasibleError)
from patch import patch as python_patch  # noqa: E402


def naive_stream_inplace(volume, patch_bytes):
    """Naive in-place apply honoring stream order with no scratch: this is
    what goes wrong when an overwritten old byte is read later."""
    control_block, diff_block, extra_block = read_patch(BytesIO(patch_bytes))
    src_pos = dst_pos = diff_pos = extra_pos = 0
    broken = bytearray(volume)
    from bsdiff4.format import unpack_control_block
    for x, y, z in unpack_control_block(control_block):
        for j in range(x):
            value = diff_block[diff_pos + j]
            if 0 <= src_pos + j < len(broken):
                value = (value + broken[src_pos + j]) & 0xFF
            broken[dst_pos + j] = value
        for j in range(y):
            broken[dst_pos + x + j] = extra_block[extra_pos + j]
        dst_pos += x + y
        diff_pos += x
        extra_pos += y
        src_pos += x + z
    return bytes(broken)


def print_plan(title, patch_bytes, budget):
    print("=" * 74)
    print(title)
    orders = expand_orders(patch_bytes, len(SRC))
    print("byte orders (dst <- src, payload):")
    for order in orders:
        print("  tuple %d: dst %d <- src %s  payload %3d  (%s)"
              % (order.tuple_index, order.dst, order.src, order.payload,
                 order.kind))
    try:
        plan = plan_inplace(patch_bytes, len(SRC), budget)
    except InfeasibleError as exc:
        print("  RESULT: infeasible -> %s" % exc)
        return None
    print("minimum scratch (reordered): %d byte(s); "
          "strict stream order would need %d byte(s); granted budget: %d"
          % (plan.hold_required, plan.stream_hold_required, budget))
    print("execution order:")
    for step in plan.steps:
        if step.action == 'hold':
            print("  HOLD old byte at position %d into scratch slot %d"
                  % (step.dst, step.hold_slot))
        elif step.action == 'release':
            print("  release scratch slot %d (old position %d fully read)"
                  % (step.hold_slot, step.src))
        else:
            if step.source_kind == 'volume':
                provenance = ("read old byte %d straight from the volume"
                              % step.src)
            elif step.source_kind == 'hold':
                provenance = ("read saved old byte from scratch slot %d"
                              % step.hold_slot)
            elif step.source_kind == 'zero':
                provenance = ("out-of-range diff: native zero "
                              "contribution, no old byte fabricated")
            else:
                provenance = "extra byte: no source read"
            print("  write dst %d (tuple %d, %s): %s"
                  % (step.dst, step.tuple_index, step.kind, provenance))
    volume = bytearray(SRC)
    apply_inplace(volume, patch_bytes, budget)
    result = bytes(volume)
    reference = core_patch(SRC, patch_bytes)
    python_reference = python_patch(SRC, patch_bytes)
    assert result == reference == python_reference
    print("result: %s  (agrees with C core and pure-Python entry)"
          % list(result))
    return result


def cli_cross_check(src, dst, patch_bytes):
    """Re-run the same patch through the installed bspatch4 CLI on files."""
    with tempfile.TemporaryDirectory() as tmp:
        src_path = os.path.join(tmp, 'old.vol')
        patch_path = os.path.join(tmp, 'patch.bsdiff4')
        dst_path = os.path.join(tmp, 'new.vol')
        with open(src_path, 'wb') as fo:
            fo.write(src)
        with open(patch_path, 'wb') as fo:
            fo.write(patch_bytes)
        cli = os.path.join(os.path.dirname(__file__), '..', '.venv', 'bin',
                           'bspatch4')
        subprocess.run([cli, src_path, dst_path, patch_path], check=True)
        with open(dst_path, 'rb') as fi:
            on_disk = fi.read()
        assert on_disk == dst
        print("on-disk bspatch4 cross-check on a %d-byte old volume: "
              "%s (size boundary preserved at %d bytes)"
              % (len(src), list(on_disk), os.path.getsize(dst_path)))


def main():
    print("source volume: %s" % list(SRC))
    print("target volume: %s (first two bytes = old last two plus their "
          "diffs; last two = old first two)\n" % list(DST_SWAP))

    backjump = patch_backjump()
    result_a = print_plan(
        "PATCH A: explicit backjump, two disjoint two-cycles", backjump, 1)
    print("\nnaive zero-scratch stream-order apply gives %s, expected %s "
          "-> proves the swap cannot be done without holding one old byte"
          % (list(naive_stream_inplace(SRC, backjump)), list(result_a)))

    print_plan(
        "\nPATCH B: out-of-range diff, real read, extra overwrite",
        patch_out_of_range(99), 0)
    print_plan(
        "\nPATCH B2: same structure, extra content coincidentally equals "
        "the overwritten old byte",
        patch_out_of_range(30), 0)

    from bsdiff4 import diff
    canonical = diff(SRC, DST_SWAP)
    print_plan(
        "\nREFERENCE: patch actually emitted by bsdiff4.diff (pure extra)",
        canonical, 0)

    print()
    cli_cross_check(SRC, result_a, backjump)
    cli_cross_check(SRC, core_patch(SRC, canonical), canonical)

    print("\nfeasibility guard check:")
    required = minimum_hold(expand_orders(backjump, len(SRC)))
    try:
        plan_inplace(backjump, len(SRC), required - 1)
    except InfeasibleError as exc:
        print("  budget %d rejected up front: %s (no half-written volume)"
              % (required - 1, exc))


if __name__ == '__main__':
    main()
