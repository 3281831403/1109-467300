import jsonata
from jsonata.tracing import (
    PRESENCE_EMPTY,
    PRESENCE_NULL,
    PRESENCE_UNDEFINED,
    PRESENCE_VALUE,
    TraceRecorder,
    trace_evaluation,
)


SHIPPING_EXPR = '{"rows": [$[status="ready"].{"key": id, "details": attachments}]}'

SOURCES = [
    {"id": "A", "status": "ready"},
    {"id": "B", "status": "ready", "attachments": None},
    {"id": "C", "status": "ready", "attachments": []},
    {"id": "D", "status": "ready", "attachments": [None]},
    {"id": "E", "status": "draft", "attachments": [{"x": 1}]},
]


def _find_else_nodes(node, found):
    if node is None:
        return
    if node.type == "condition" and getattr(node, "_else", None) is not None:
        found.append(node._else)
    for attr in ("steps", "expressions", "arguments", "predicate",
                 "stages", "lhs_object", "rhs_object"):
        value = getattr(node, attr, None)
        if isinstance(value, list):
            for child in value:
                if isinstance(child, jsonata.Parser.Symbol):
                    _find_else_nodes(child, found)
                elif isinstance(child, (list, tuple)):
                    for nested in child:
                        if isinstance(nested, jsonata.Parser.Symbol):
                            _find_else_nodes(nested, found)
    for attr in ("condition", "then", "_else", "lhs", "rhs", "procedure",
                 "expr", "pattern", "update", "delete", "group"):
        child = getattr(node, attr, None)
        if isinstance(child, jsonata.Parser.Symbol):
            _find_else_nodes(child, found)


def _details_by_source(recorder):
    return {record.source_index: record for record in recorder.by_field("details")}


class TestPresenceTracing:

    def test_four_presence_states_for_ready_sources(self):
        recorder = TraceRecorder()
        result = jsonata.Jsonata(SHIPPING_EXPR).evaluate_traced(SOURCES, recorder)
        details = _details_by_source(recorder)

        assert details[0].presence == PRESENCE_UNDEFINED
        assert details[0].value_shape["kind"] == "undefined"
        assert details[0].source_path == "$.attachments"

        assert details[1].presence == PRESENCE_NULL
        assert details[1].value_shape["is_null"] is True

        assert details[2].presence == PRESENCE_EMPTY
        assert details[2].value_shape["kind"] == "array"
        assert details[2].value_shape["length"] == 0

        # D carries a real array that happens to contain a JSON null item.
        assert details[3].presence == PRESENCE_VALUE
        assert details[3].value_shape["kind"] == "array"
        assert details[3].value_shape["length"] == 1
        assert details[3].value_shape["null_items"] == 1

        # The ordinary result keeps the standard JSONata flattening/null rules.
        assert result == {
            "rows": [
                {"key": "A"},
                {"key": "B", "details": None},
                {"key": "C", "details": []},
                {"key": "D", "details": [None]},
            ]
        }

    def test_traced_result_equals_plain_evaluation(self):
        plain = jsonata.Jsonata(SHIPPING_EXPR).evaluate(SOURCES)
        traced, recorder = trace_evaluation(jsonata.Jsonata(SHIPPING_EXPR), SOURCES)
        assert traced == plain
        assert recorder.presence_summary()["details"] == {
            PRESENCE_UNDEFINED: 1,
            PRESENCE_NULL: 1,
            PRESENCE_EMPTY: 1,
            PRESENCE_VALUE: 1,
        }

    def test_filtered_out_source_is_not_a_missing_field(self):
        recorder = TraceRecorder()
        jsonata.Jsonata(SHIPPING_EXPR).evaluate_traced(SOURCES, recorder)

        # E (index 4) never reaches an output field node.
        assert all(record.source_index != 4 for record in recorder.records)

        # But the predicate audit proves it was evaluated and rejected.
        assert len(recorder.predicate_evaluations) == 1
        evaluation = recorder.predicate_evaluations[0]
        assert evaluation["evaluated_count"] == 5
        assert evaluation["matched_count"] == 4
        by_index = {item["source_index"]: item for item in evaluation["items"]}
        assert by_index[4]["passed"] is False
        assert by_index[0]["passed"] is True

        # Names used only inside the predicate do not become column records.
        assert all(record.field != "status" for record in recorder.records)

    def test_source_position_and_result_nesting(self):
        recorder = TraceRecorder()
        jsonata.Jsonata(SHIPPING_EXPR).evaluate_traced(SOURCES, recorder)
        details = _details_by_source(recorder)
        for source_index in range(4):
            assert details[source_index].result_path == f"$.rows[{source_index}].details"
            assert details[source_index].predicate_paths == ["$[status = 'ready']"]

        constructions = recorder.object_constructions
        # Four per-row constructors plus the wrapping root object constructor.
        row_constructions = [c for c in constructions if c["source_index"] is not None]
        assert [c["ordinal"] for c in row_constructions] == [0, 1, 2, 3]
        root = [c for c in constructions if c["source_index"] is None]
        assert root and root[0]["keys"] == ["rows"]

    def test_fallback_marked_only_when_branch_evaluates(self):
        expression = '$.{"key": id, "details": attachments ? attachments : $backup}'
        compiled = jsonata.Jsonata(expression)

        else_nodes = []
        _find_else_nodes(compiled.ast, else_nodes)
        assert else_nodes and else_nodes[0].type == "variable"

        recorder = TraceRecorder()
        for node in else_nodes:
            recorder.register_fallback(node)

        data = [
            {"id": "F", "attachments": [{"k": 1}]},
            {"id": "G"},
        ]
        result = compiled.evaluate_traced(
            data, recorder, bindings={"backup": {"via": "backup-rule"}}
        )

        # F takes the primary branch; G takes the evaluated backup branch.
        assert result[0]["details"] == [{"k": 1}]
        assert result[1]["details"] == {"via": "backup-rule"}
        details = _details_by_source(recorder)
        assert details[0].origin == "primary"
        assert details[0].fallback_node is None
        assert details[1].origin == "fallback"
        assert details[1].field == "details"
        assert details[1].fallback_node == "$backup"
        assert details[1].result_path.endswith(".details")
        assert details[1].source_path == "$backup"

    def test_unevaluated_fallback_creates_no_record(self):
        expression = '$.{"key": id, "details": attachments ? attachments : $backup}'
        compiled = jsonata.Jsonata(expression)
        else_nodes = []
        _find_else_nodes(compiled.ast, else_nodes)

        recorder = TraceRecorder()
        for node in else_nodes:
            recorder.register_fallback(node)

        # Every source has attachments, so the backup branch never runs.
        data = [{"id": "H", "attachments": [1]}, {"id": "I", "attachments": [2]}]
        compiled.evaluate_traced(data, recorder)
        assert all(record.origin == "primary" for record in recorder.records)
        assert id(else_nodes[0]) not in recorder.evaluated_nodes

    def test_outer_array_wrapper_is_audited(self):
        recorder = TraceRecorder()
        jsonata.Jsonata(SHIPPING_EXPR).evaluate_traced(SOURCES, recorder)

        assert len(recorder.array_constructions) == 1
        wrapper = recorder.array_constructions[0]
        # The explicit [ ... ] keeps the four rows as one protected array
        # (sequence=False), instead of letting grouping flatten them.
        assert wrapper["is_constructed_array"] is True
        assert wrapper["result_shape"]["sequence"] is False
        assert wrapper["result_shape"]["length"] == 4

    def test_to_dict_is_json_friendly(self):
        recorder = TraceRecorder()
        jsonata.Jsonata(SHIPPING_EXPR).evaluate_traced(SOURCES, recorder)
        payload = recorder.to_dict()
        assert set(payload) == {
            "records", "predicates", "constructions", "array_constructions",
            "evaluated_node_count", "presence_summary",
        }
        for record in payload["records"]:
            assert isinstance(record["value_shape"], dict)
