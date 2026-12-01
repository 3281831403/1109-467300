import io

import pytest

from pyorc import CompressionKind, Reader, TypeKind, Writer
from pyorc.converters import ORCConverter


SIGN_SCHEMA = "struct<id:int,readings:array<uniontype<int,string>>,sign:timestamp>"
COUNTERS = {"to_orc": 0, "from_orc": 0, "rows": 0}


class SignConverter(ORCConverter):
    @staticmethod
    def to_orc(obj, timezone):
        COUNTERS["to_orc"] += 1
        if obj == "废":
            raise TypeError("sign-off rejected")
        return 0, 0

    @staticmethod
    def from_orc(seconds, nanoseconds, timezone):
        COUNTERS["from_orc"] += 1
        return (seconds, nanoseconds)


def sign_rows():
    return [
        (8, [7], "甲"),
        (9, [900, "废"], "废"),
        (10, [], "丙"),
        (11, None, "丁"),
        (12, [8], "乙"),
    ]


@pytest.fixture(autouse=True)
def reset_counters():
    for key in COUNTERS:
        COUNTERS[key] = 0


def make_writer(data, **kwargs):
    return Writer(
        data,
        SIGN_SCHEMA,
        batch_size=3,
        row_index_stride=1,
        converters={TypeKind.TIMESTAMP: SignConverter},
        **kwargs,
    )


def test_bad_row_rejected_without_replaying_input():
    data = io.BytesIO()
    consumed = []

    def rows():
        for row in sign_rows():
            consumed.append(row[0])
            yield row

    with make_writer(data, on_error="reject") as writer:
        results = writer.writerows(rows())

    assert consumed == [8, 9, 10, 11, 12]
    assert COUNTERS["to_orc"] == 5
    assert [r["accepted"] for r in results] == [True, False, True, True, True]
    assert results[1]["row"] == (9, [900, "废"], "废")
    assert results[1]["column"] == "sign"
    assert results[1]["column_id"] == 6
    assert writer.find_column("sign") == 6

    data.seek(0)
    reader = Reader(data)
    assert [row[0] for row in reader] == [8, 10, 11, 12]

    data.seek(0)
    rows = list(Reader(data, struct_repr=0))
    assert rows[0][1] == [7]
    assert rows[1][1] == []
    assert rows[2][1] is None
    assert rows[3][1] == [8]

    data.seek(0)
    stats_reader = Reader(data)
    int_stats = stats_reader._statistics(4)
    assert int_stats["minimum"] == 7
    assert int_stats["maximum"] == 8
    assert int_stats["sum"] == 15
    string_stats = stats_reader._statistics(5)
    assert string_stats["number_of_values"] == 0

    assert [r["orc_row"] for r in writer.receipts] == [0, 1, 2, 3]
    assert [r["row_index"] for r in writer.receipts] == [0, 1, 2, 3]
    assert writer.rejected_rows[0]["row"][0] == 9
    assert writer.rejected_rows[0]["column_id"] == 6


def test_bad_row_continues_after_a_rejected_batch():
    data = io.BytesIO()
    with make_writer(data, on_error="reject") as writer:
        for row in sign_rows():
            writer.write(row)
        writer.write((13, [9], "戊"))

    data.seek(0)
    reader = Reader(data)
    assert [row[0] for row in reader] == [8, 10, 11, 12, 13]
    assert [r["orc_row"] for r in writer.receipts] == [0, 1, 2, 3, 4]


class FailingStream(io.BytesIO):
    def write(self, data):
        raise OSError("disk full")


def test_reject_mode_does_not_swallow_disk_failures():
    writer = make_writer(FailingStream(), on_error="reject")
    writer.writerows(sign_rows())
    with pytest.raises(OSError):
        writer.close()


def test_default_writer_still_raises():
    data = io.BytesIO()
    writer = make_writer(data)
    with pytest.raises(TypeError):
        writer.write((8, [7], "甲"))
        writer.write((9, [900, "废"], "废"))
    writer.close()


def test_on_error_validation():
    with pytest.raises(ValueError):
        make_writer(io.BytesIO(), on_error="unknown")


def test_reject_with_dict_struct_repr():
    data = io.BytesIO()
    schema = "struct<id:int,readings:array<uniontype<int,string>>,sign:timestamp>"
    rows = [
        {"id": 8, "readings": [7], "sign": "甲"},
        {"id": 9, "readings": [900, "废"], "sign": "废"},
        {"id": 10, "readings": [], "sign": "丙"},
    ]
    writer = Writer(
        data,
        schema,
        batch_size=2,
        converters={TypeKind.TIMESTAMP: SignConverter},
        struct_repr=1,
        on_error="reject",
    )
    for row in rows:
        writer.write(row)
    writer.close()

    data.seek(0)
    assert [row["id"] for row in Reader(data, struct_repr=1)] == [8, 10]
    assert writer.rejected_rows[0]["row"]["id"] == 9
    assert writer.rejected_rows[0]["column"] == "sign"


@pytest.mark.parametrize("compression", [CompressionKind.NONE, CompressionKind.ZLIB])
def test_bad_row_with_compression(compression):
    data = io.BytesIO()
    with Writer(
        data,
        SIGN_SCHEMA,
        batch_size=3,
        compression=compression,
        converters={TypeKind.TIMESTAMP: SignConverter},
        on_error="reject",
    ) as writer:
        writer.writerows(sign_rows())

    data.seek(0)
    assert [row[0] for row in Reader(data)] == [8, 10, 11, 12]
