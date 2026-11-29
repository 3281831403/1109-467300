"""Regression tests for the re-keying desk roll pipeline.

A roll is a MessagePack array of extension items:

* extension code 7 carries a reading package (a mapping of station keys to
  ordered readings),
* extension code 8 carries another (forwarded) roll, which may itself contain
  further rolls.

The outer roll directly accepts legacy packages with integer station keys, so
it is unpacked with ``strict_map_key=False``. Every forwarded roll is stricter:
its station keys must be strings, so it is unpacked with
``strict_map_key=True``. The target model always uses integer station keys.

A single pair of preconfigured cattrs converters (one MessagePack, one JSON)
handles the whole roll, including every nested roll reached through the
``ext_hook``. Each item is unpacked, structured into the reading model and, on
success, written to the new archive and the JSON re-keying stream. A rejected
item only affects itself; processing continues with the rest of its roll.

All expectations below are built independently of the converters under test:
incoming mail and expected wire representations are assembled directly with
``msgpack``/``json`` from hand-written values, never from converter output.
"""

from __future__ import annotations

import json
import struct
from base64 import b85encode
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timezone
from typing import Any

import msgpack
from attrs import define
from msgpack import ExtType

from cattrs.errors import BaseValidationError
from cattrs.preconf.json import make_converter as make_json_converter
from cattrs.preconf.msgpack import make_converter as make_msgpack_converter
from cattrs.v import transform_error

READING_EXT = 7
FORWARDED_ROLL_EXT = 8

ARCHIVED = "archived"
REJECTED = "rejected"
UNPACK_STAGE = "unpack"
MODEL_STAGE = "model"

UTC = timezone.utc


@define
class Reading:
    """One ordered meter reading."""

    at: datetime
    day: date
    token: bytes


ReadingBatch = dict[int, list[Reading]]


# ---------------------------------------------------------------------------
# Independently constructed incoming mail (no cattrs involved).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReadingSpec:
    """Hand-written expected value of a single reading."""

    at: datetime
    day: date
    token: bytes


@dataclass(frozen=True)
class PackageSpec:
    """A reading package, exactly as it should appear on the wire."""

    station: int
    readings: tuple[ReadingSpec, ...]
    string_key: bool
    single_float: bool
    bad_at: bool = False


@dataclass(frozen=True)
class RollSpec:
    """An ordered roll of packages and further rolls."""

    children: tuple[PackageSpec | RollSpec, ...]


def _day_timestamp(day: date) -> float:
    return datetime.combine(day, time(tzinfo=UTC)).timestamp()


def _float32(value: float) -> float:
    return struct.unpack(">f", struct.pack(">f", value))[0]


def build_package(spec: PackageSpec) -> bytes:
    """Serialize a package independently of any cattrs converter."""
    key: int | str = str(spec.station) if spec.string_key else spec.station
    records: list[dict[str, Any]] = []
    for index, reading in enumerate(spec.readings):
        records.append(
            {
                "at": "bad" if (spec.bad_at and index == 0) else reading.at.timestamp(),
                "day": _day_timestamp(reading.day),
                "token": reading.token,
            }
        )
    return msgpack.packb({key: records}, use_single_float=spec.single_float)


def _build_node(spec: PackageSpec | RollSpec) -> ExtType:
    if isinstance(spec, PackageSpec):
        return ExtType(READING_EXT, build_package(spec))
    return ExtType(
        FORWARDED_ROLL_EXT,
        msgpack.packb([_build_node(child) for child in spec.children]),
    )


def build_roll(spec: RollSpec) -> bytes:
    """Serialize the top-level roll independently of any cattrs converter."""
    return msgpack.packb([_build_node(child) for child in spec.children])


def collect_ext_payloads(roll: bytes) -> dict[tuple[int, ...], tuple[int, bytes]]:
    """Walk raw roll bytes with an identity ext hook, collecting payloads.

    The result maps each item path to its extension code and untouched payload
    bytes, so duplicate payloads across positions can be compared directly.
    """
    found: dict[tuple[int, ...], tuple[int, bytes]] = {}

    def walk(data: bytes, prefix: tuple[int, ...]) -> list[ExtType]:
        items = msgpack.unpackb(data, strict_map_key=False)
        for index, item in enumerate(items):
            path = (*prefix, index)
            found[path] = (item.code, item.data)
            if item.code == FORWARDED_ROLL_EXT:
                walk(item.data, path)
        return items

    walk(roll, ())
    return found


# ---------------------------------------------------------------------------
# The pipeline under test: one MessagePack + one JSON converter for everything.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Receipt:
    path: tuple[int, ...]
    outcome: str
    stage: str | None = None
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchiveEntry:
    model: ReadingBatch
    messagepack: bytes
    json_text: str


@dataclass(frozen=True)
class ProcessingResult:
    receipts: list[Receipt]
    archives: dict[tuple[int, ...], ArchiveEntry]


def process_roll(roll: bytes) -> ProcessingResult:
    """Run the whole roll through a single pair of preconfigured converters."""
    msgpack_converter = make_msgpack_converter(detailed_validation=True)
    json_converter = make_json_converter()
    receipts: list[Receipt] = []
    archives: dict[tuple[int, ...], ArchiveEntry] = {}

    def open_roll(data: bytes, prefix: tuple[int, ...], strict: bool) -> None:
        index = 0

        def ext_hook(code: int, payload: bytes) -> None:
            nonlocal index
            path = (*prefix, index)
            index += 1

            if code == FORWARDED_ROLL_EXT:
                # Forwarded rolls always require string station keys.
                open_roll(payload, path, strict=True)
                return

            assert code == READING_EXT
            # Stage 1: unpack the package under this roll's key convention.
            try:
                raw = msgpack_converter.loads(payload, dict, strict_map_key=strict)
            except ValueError:
                receipts.append(Receipt(path, REJECTED, UNPACK_STAGE))
                return

            # Stage 2: structure into the integer-keyed target model.
            try:
                model = msgpack_converter.structure(raw, ReadingBatch)
            except BaseValidationError as exc:
                receipts.append(
                    Receipt(path, REJECTED, MODEL_STAGE, tuple(transform_error(exc)))
                )
                return

            receipts.append(Receipt(path, ARCHIVED))
            archives[path] = ArchiveEntry(
                model, msgpack_converter.dumps(model), json_converter.dumps(model)
            )

        msgpack_converter.loads(data, list, ext_hook=ext_hook, strict_map_key=False)

    # The outer roll directly accepts legacy integer station keys.
    open_roll(roll, (), strict=False)
    return ProcessingResult(receipts, archives)


# ---------------------------------------------------------------------------
# Independent oracle: expected receipts and wire representations.
# ---------------------------------------------------------------------------


def expected_result(spec: RollSpec) -> ProcessingResult:
    """Compute the full expected result without using any cattrs converter."""
    receipts: list[Receipt] = []
    archives: dict[tuple[int, ...], ArchiveEntry] = {}

    def walk(node: RollSpec, prefix: tuple[int, ...], strict: bool) -> None:
        for index, child in enumerate(node.children):
            path = (*prefix, index)
            if isinstance(child, RollSpec):
                walk(child, path, strict=True)
                continue

            if not child.string_key and strict:
                receipts.append(Receipt(path, REJECTED, UNPACK_STAGE))
                continue
            if child.bad_at:
                receipts.append(
                    Receipt(
                        path,
                        REJECTED,
                        MODEL_STAGE,
                        (
                            "invalid value for type, expected datetime @ "
                            f"$['{child.station}'][0].at",
                        ),
                    )
                )
                continue

            receipts.append(Receipt(path, ARCHIVED))
            records = [
                {
                    "at": reading.at.timestamp(),
                    "day": _day_timestamp(reading.day),
                    "token": reading.token,
                }
                for reading in child.readings
            ]
            expected_messagepack = msgpack.packb({child.station: records})
            expected_json = json.dumps(
                {
                    str(child.station): [
                        {
                            "at": reading.at.isoformat(),
                            "day": reading.day.isoformat(),
                            "token": b85encode(reading.token).decode("utf8"),
                        }
                        for reading in child.readings
                    ]
                }
            )
            expected_model = {
                child.station: [
                    Reading(reading.at, reading.day, reading.token)
                    for reading in child.readings
                ]
            }
            archives[path] = ArchiveEntry(
                expected_model, expected_messagepack, expected_json
            )

    walk(spec, (), strict=False)
    return ProcessingResult(receipts, archives)


def verify(spec: RollSpec, result: ProcessingResult) -> None:
    """Assert a pipeline result equals the independently built oracle."""
    expected = expected_result(spec)

    # Receipts must match in processing order, path, outcome and stage.
    assert result.receipts == expected.receipts

    # Rejected items never reach the archives or the JSON stream.
    assert result.archives.keys() == expected.archives.keys()

    for path, expected_entry in expected.archives.items():
        entry = result.archives[path]

        # Known MessagePack and JSON transport representations, byte for byte.
        assert entry.messagepack == expected_entry.messagepack
        assert entry.json_text == expected_entry.json_text

        # The target model keeps integer station keys and every original value.
        assert list(entry.model) == list(expected_entry.model)
        assert all(isinstance(key, int) for key in entry.model)
        for station, readings in entry.model.items():
            expected_readings = expected_entry.model[station]
            assert len(readings) == len(expected_readings)
            for actual, wanted in zip(readings, expected_readings):
                assert actual == wanted


# ---------------------------------------------------------------------------
# Mandated scenario from the desk specification.
# ---------------------------------------------------------------------------


def test_mandated_roll() -> None:
    legacy_at = datetime.fromtimestamp(_float32(1704153599.0), UTC)
    settlement_day = date(2024, 1, 1)
    legacy_reading = ReadingSpec(legacy_at, settlement_day, b"A")

    legacy_package = PackageSpec(
        station=7, readings=(legacy_reading,), string_key=False, single_float=True
    )
    forwarded = RollSpec(
        (
            # Same legacy package: integer keys are illegal past the outer roll.
            PackageSpec(7, (legacy_reading,), False, True),
            # String keys but an unparseable collection timestamp.
            PackageSpec(7, (legacy_reading,), True, True, bad_at=True),
            # String keys and healthy data.
            PackageSpec(7, (legacy_reading,), True, False),
        )
    )
    top = RollSpec((legacy_package, forwarded, legacy_package))

    result = process_roll(build_roll(top))

    assert result.receipts == [
        Receipt((0,), ARCHIVED),
        Receipt((1, 0), REJECTED, UNPACK_STAGE),
        Receipt(
            (1, 1),
            REJECTED,
            MODEL_STAGE,
            ("invalid value for type, expected datetime @ $['7'][0].at",),
        ),
        Receipt((1, 2), ARCHIVED),
        Receipt((2,), ARCHIVED),
    ]
    # Rejected items do not enter the JSON re-keying stream or the archive.
    assert set(result.archives) == {(0,), (1, 2), (2,)}
    verify(top, result)

    # The incoming legacy package really uses single precision on the wire.
    raw_package = build_package(legacy_package)
    single_float_stamp = msgpack.packb(legacy_at.timestamp(), use_single_float=True)
    double_float_stamp = msgpack.packb(legacy_at.timestamp())
    assert single_float_stamp in raw_package
    assert double_float_stamp not in raw_package
    assert single_float_stamp[0] == 0xCA
    assert double_float_stamp[0] == 0xCB

    # The new archive re-emits the same timestamp in default double precision.
    for path in ((0,), (1, 2), (2,)):
        archived = result.archives[path].messagepack
        assert double_float_stamp in archived
        assert single_float_stamp not in archived

        # Independent known wire representation of the archived package.
        expected_wire = msgpack.packb(
            {
                7: [
                    {
                        "at": legacy_at.timestamp(),
                        "day": _day_timestamp(settlement_day),
                        "token": b"A",
                    }
                ]
            }
        )
        assert archived == expected_wire

    # The rounded collection time and the requested settlement day survive.
    entry = result.archives[(0,)]
    assert entry.model == {
        7: [Reading(datetime(2024, 1, 2, tzinfo=UTC), settlement_day, b"A")]
    }
    assert entry.json_text == json.dumps(
        {
            "7": [
                {
                    "at": "2024-01-02T00:00:00+00:00",
                    "day": "2024-01-01",
                    "token": b85encode(b"A").decode("utf8"),
                }
            ]
        }
    )


# ---------------------------------------------------------------------------
# Generalized coverage: nesting, permutations, varied data and duplicates.
# ---------------------------------------------------------------------------


def _complex_roll() -> RollSpec:
    legacy_at = datetime.fromtimestamp(_float32(1704153599.0), UTC)
    at_one = datetime(2024, 3, 1, tzinfo=UTC)
    at_two = datetime(2024, 3, 2, tzinfo=UTC)

    legacy = PackageSpec(
        7, (ReadingSpec(legacy_at, date(2024, 1, 1), b"A"),), False, True
    )
    two_readings = PackageSpec(
        11,
        (
            ReadingSpec(at_one, date(2024, 2, 2), b"BB"),
            ReadingSpec(at_two, date(2024, 2, 3), b"BC"),
        ),
        True,
        False,
    )
    three_readings = PackageSpec(
        42,
        (
            ReadingSpec(at_one, date(2024, 3, 3), b"C1"),
            ReadingSpec(at_two, date(2024, 3, 4), b"C2"),
            ReadingSpec(at_two, date(2024, 3, 5), b"C3"),
        ),
        True,
        False,
    )
    bad_datetime = PackageSpec(
        9, (ReadingSpec(at_one, date(2024, 1, 1), b"Z"),), True, False, True
    )

    innermost = RollSpec((three_readings, two_readings))
    first_forward = RollSpec((legacy, bad_datetime, two_readings))
    second_forward = RollSpec((innermost, legacy))
    # The same legacy and three-reading packages recur at several positions.
    return RollSpec((legacy, first_forward, second_forward, three_readings))


def test_complex_roll_matches_independent_oracle() -> None:
    spec = _complex_roll()
    raw = build_roll(spec)
    result = process_roll(raw)
    verify(spec, result)

    assert [receipt.path for receipt in result.receipts] == [
        (0,),
        (1, 0),
        (1, 1),
        (1, 2),
        (2, 0, 0),
        (2, 0, 1),
        (2, 1),
        (3,),
    ]
    assert sum(receipt.outcome == ARCHIVED for receipt in result.receipts) == 5
    assert sum(receipt.outcome == REJECTED for receipt in result.receipts) == 3
    assert [
        receipt.stage for receipt in result.receipts if receipt.outcome == REJECTED
    ] == [UNPACK_STAGE, MODEL_STAGE, UNPACK_STAGE]

    # Identical raw payload bytes really do recur at distinct item positions.
    payloads = collect_ext_payloads(raw)
    assert payloads[(2, 0, 0)] == payloads[(3,)]
    assert payloads[(0,)][1] == payloads[(1, 0)][1] == payloads[(2, 1)][1]
    # And their independently expected archives are identical bytes too.
    assert result.archives[(2, 0, 0)].messagepack == result.archives[(3,)].messagepack

    # Varied stations and reading counts are preserved with integer keys.
    stations_by_path = {
        path: list(entry.model) for path, entry in result.archives.items()
    }
    assert stations_by_path[(1, 2)] == [11]
    assert stations_by_path[(2, 0, 0)] == [42]
    assert len(result.archives[(1, 2)].model[11]) == 2
    assert len(result.archives[(2, 0, 0)].model[42]) == 3

    # A roll nested three levels deep still enforces string station keys.
    assert Receipt((2, 1), REJECTED, UNPACK_STAGE) in result.receipts


def test_item_permutation_changes_position_even_with_same_totals() -> None:
    spec = _complex_roll()
    # Swap the model-rejected and healthy items inside the first forwarded roll.
    first_forward = spec.children[1]
    assert isinstance(first_forward, RollSpec)
    legacy, bad_datetime, healthy = first_forward.children
    swapped_first_forward = RollSpec((legacy, healthy, bad_datetime))
    swapped_spec = RollSpec(
        (spec.children[0], swapped_first_forward, spec.children[2], spec.children[3])
    )

    original = process_roll(build_roll(spec))
    swapped = process_roll(build_roll(swapped_spec))
    verify(spec, original)
    verify(swapped_spec, swapped)

    # Success and rejection totals are unchanged, but positions must move.
    def totals(result: ProcessingResult) -> tuple[int, int]:
        return (
            sum(receipt.outcome == ARCHIVED for receipt in result.receipts),
            sum(receipt.outcome == REJECTED for receipt in result.receipts),
        )

    assert totals(original) == totals(swapped) == (5, 3)
    assert original.receipts != swapped.receipts
    assert set(original.archives) != set(swapped.archives)
    # Originally (1, 1) is the model rejection and (1, 2) is healthy; the
    # swap exchanges which position carries the rejection.
    assert (1, 2) in original.archives and (1, 1) not in original.archives
    assert (1, 1) in swapped.archives and (1, 2) not in swapped.archives


def test_oracle_detects_misassigned_results() -> None:
    spec = _complex_roll()
    result = process_roll(build_roll(spec))
    verify(spec, result)

    def must_reject(tampered: ProcessingResult) -> None:
        try:
            verify(spec, tampered)
        except AssertionError:
            return
        raise AssertionError("oracle accepted a misassigned result")

    # 1. Flip every outcome: same totals, wrong assignment per position.
    flipped_receipts = [
        replace(receipt, outcome=REJECTED if receipt.outcome == ARCHIVED else ARCHIVED)
        for receipt in result.receipts
    ]
    must_reject(ProcessingResult(flipped_receipts, result.archives))

    # 2. Swap the rejection stages while keeping paths and outcomes intact.
    stage_swapped = [
        replace(
            receipt,
            stage=MODEL_STAGE if receipt.stage == UNPACK_STAGE else UNPACK_STAGE,
        )
        if receipt.outcome == REJECTED
        else receipt
        for receipt in result.receipts
    ]
    must_reject(ProcessingResult(stage_swapped, result.archives))

    # 3. Corrupt the reported field path of the model-stage rejection.
    wrong_path = [
        replace(
            receipt,
            errors=("invalid value for type, expected datetime @ $['7'][0].at",),
        )
        if receipt.stage == MODEL_STAGE
        else receipt
        for receipt in result.receipts
    ]
    must_reject(ProcessingResult(wrong_path, result.archives))

    # 4. Shuffle archive contents between two archived positions.
    archived_paths = list(result.archives)
    shuffled_archives = dict(result.archives)
    left, right = archived_paths[0], archived_paths[1]
    shuffled_archives[left], shuffled_archives[right] = (
        result.archives[right],
        result.archives[left],
    )
    must_reject(ProcessingResult(result.receipts, shuffled_archives))

    # 5. Single-precision source bytes must not pass as the double archive.
    legacy_package = spec.children[0]
    assert isinstance(legacy_package, PackageSpec)
    single_precision_archives = dict(result.archives)
    single_precision_archives[(0,)] = ArchiveEntry(
        single_precision_archives[(0,)].model,
        build_package(legacy_package),
        single_precision_archives[(0,)].json_text,
    )
    must_reject(ProcessingResult(result.receipts, single_precision_archives))

    # 6. Aliasing a duplicate position loses an archive despite equal totals.
    aliased_archives = dict(result.archives)
    del aliased_archives[(3,)]
    aliased_archives[(2, 0, 0)] = result.archives[(3,)]
    must_reject(ProcessingResult(result.receipts, aliased_archives))
