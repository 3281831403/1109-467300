from pipefunc import Pipeline, pipefunc
from pipefunc.map._locality_pipeline import LocalityPlan


@pipefunc(output_name="decoded")
def decode(x: int) -> int:
    return x + 1


@pipefunc(output_name="calibrated")
def calibrate(decoded: int) -> int:
    return decoded * 2


@pipefunc(output_name="despiked")
def despike(decoded: int) -> int:
    return decoded - 1


@pipefunc(output_name="summary")
def summarize(calibrated: int, despiked: int) -> int:
    return calibrated + despiked


def test_pipeline_with_locality_plan() -> None:
    pipeline = Pipeline([decode, calibrate, despike, summarize])
    plan = LocalityPlan(
        nodes={"甲": "3GiB", "乙": "3GiB"},
        intermediates={"decoded": "2GiB"},
        preferences={"decode": ["甲"]},
        item_id="batch-A",
    )
    result = pipeline.map(
        inputs={"x": 10},
        locality=plan,
        storage="dict",
        show_progress=False,
        parallel=False,
    )
    assert result["decoded"].output == 11
    assert result["calibrated"].output == 22
    assert result["despiked"].output == 10
    assert result["summary"].output == 32


def test_pipeline_without_locality_uses_regular_eager() -> None:
    pipeline = Pipeline([decode, calibrate, despike, summarize])
    plan = LocalityPlan(nodes={"甲": "3GiB"}, intermediates={})
    result = pipeline.map(
        inputs={"x": 1},
        locality=plan,
        storage="dict",
        show_progress=False,
        parallel=False,
    )
    assert result["summary"].output == 5


def test_unknown_intermediate_is_rejected() -> None:
    pipeline = Pipeline([decode])
    try:
        LocalityPlan.from_pipeline(
            pipeline,
            node_capacities={"甲": "3GiB"},
            intermediates={"does-not-exist": "1GiB"},
        )
    except ValueError as exc:
        assert "does-not-exist" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected ValueError")


def test_a_b_c_batch_through_pipeline() -> None:
    order: list[tuple[str, str]] = []

    @pipefunc(output_name="decode_A")
    def decode_a(x: int) -> int:
        order.append(("decode_A", "甲"))
        return x

    @pipefunc(output_name="cal_A")
    def cal_a(decode_A: int) -> int:
        order.append(("cal_A", "甲"))
        return decode_A

    @pipefunc(output_name="despike_A")
    def despike_a(decode_A: int) -> int:
        order.append(("despike_A", "甲"))
        return decode_A

    @pipefunc(output_name="decode_B")
    def decode_b(x: int) -> int:
        order.append(("decode_B", "乙"))
        return x

    @pipefunc(output_name="qc_B")
    def qc_b(decode_B: int) -> int:
        order.append(("qc_B", "乙"))
        return decode_B

    @pipefunc(output_name="decode_C")
    def decode_c(x: int) -> int:
        order.append(("decode_C", "甲"))
        return x

    pipeline = Pipeline([decode_a, cal_a, despike_a, decode_b, qc_b, decode_c])
    plan = LocalityPlan(
        nodes={"甲": "3GiB", "乙": "3GiB"},
        intermediates={
            "decode_A": "2GiB",
            "decode_B": "2GiB",
            "decode_C": "2GiB",
        },
        preferences={"decode_A": ["甲"], "decode_B": ["乙"], "decode_C": ["甲", "乙"]},
        item_id="batch-abc",
    )
    pipeline.map(
        inputs={"x": 1},
        locality=plan,
        storage="dict",
        show_progress=False,
        parallel=False,
    )
    names = [name for name, _ in order]
    # A runs on 甲, B on 乙, and C only starts after A's shard was released.
    assert order[0] == ("decode_A", "甲")
    assert ("decode_B", "乙") in order
    assert ("despike_A", "甲") in order
    assert names.index("decode_C") > names.index("despike_A")
