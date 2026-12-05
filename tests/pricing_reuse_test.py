import json
import pathlib

import pytest

from jsonata import pricing_reuse as reuse

ROOT = pathlib.Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples" / "pricing"


def _contract() -> reuse.Contract:
    return reuse.Contract.from_dict(json.loads((SAMPLES / "contract.json").read_text(encoding="utf-8")))


def _rule(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


class TestNodes:

    def test_scalar_root(self):
        assert reuse.count_nodes("C0") == 1

    def test_explicit_null_is_one_node(self):
        assert reuse.count_nodes(None) == 1

    def test_root_container_and_scalars(self):
        assert reuse.count_nodes({"pn": "R", "costCode": "C0"}) == 3

    def test_nested_list(self):
        # root list + 2 scalar items
        assert reuse.count_nodes(["C0", "C1"]) == 3

    def test_explicit_null_spelling(self):
        # part map root + pn + explicit-null field
        assert reuse.count_nodes({"pn": "B", "costCode": None}) == 3

    def test_parts_are_counted(self):
        data = {"pn": "R", "parts": [{"pn": "A", "costCode": "C1"}]}
        # root + pn + parts list + part map + pn + costCode
        assert reuse.count_nodes(data) == 6


class TestClassification:

    def test_negative_is_a_reception(self):
        outcome, _ = reuse.classify(reuse.evaluate_rule("0 - 1", None))
        assert outcome == reuse.Outcome.NEGATIVE

    def test_unhandled_error_is_a_functional_error(self):
        outcome, _ = reuse.classify(reuse.evaluate_rule('$error("PRICE_MISSING")', None))
        assert outcome == reuse.Outcome.ERROR

    def test_no_value_is_undefined_not_error(self):
        outcome, _ = reuse.classify(reuse.evaluate_rule("$$.parts.nothing", {"parts": [{}]}))
        assert outcome == reuse.Outcome.UNDEFINED

    def test_explicit_null_is_a_value(self):
        outcome, value = reuse.classify(reuse.evaluate_rule("null", None))
        assert outcome == reuse.Outcome.VALUE
        assert value is None

    def test_object_constructed_from_undefined_is_undefined(self):
        outcome, _ = reuse.classify(reuse.evaluate_rule("nothing ? 1 : nothing", None))
        assert outcome == reuse.Outcome.UNDEFINED


class TestAudit:

    def test_external_service_call_is_not_portable(self):
        contract = _contract()
        audit = reuse.audit_rule('$http_request("http://host/label")', contract)
        assert audit.portable is False
        assert "http_request" in audit.external_calls
        assert any("external service" in reason for reason in audit.reasons)

    def test_local_functions_are_portable(self):
        rule = "($q := function($p) { {'pn': $p.pn} }; $$.parts.($q($)))"
        audit = reuse.audit_rule(rule, _contract())
        assert audit.portable is True

    def test_ancestor_depth_beyond_contract(self):
        contract = _contract()
        audit = reuse.audit_rule("$$.parts.parts.parts.{'m': %.%.%.model}", contract)
        assert audit.ancestor_depth == 3
        assert audit.portable is False

    def test_fields_read(self):
        audit = reuse.audit_rule(_rule("old_rule.jsonata"), _contract())
        assert "costCode" in audit.fields_read
        assert "model" in audit.fields_read


class TestSources:

    def test_rebinding_reports_rule_binding_and_occurrence(self):
        rule = ('($c := $$.costCode; $$.parts.($c := costCode; {"code": $c}))')
        tracker = reuse.SourceTracker()
        tracker.reset("flat", "old")
        reuse.evaluate_rule(rule, {"pn": "R", "costCode": "C0", "parts": [{"pn": "A", "costCode": "C1"}]},
                            observer=tracker)
        changes = tracker.changes("list")
        assert changes, "a rebinding from inherited to own must be reported"
        change = changes[0]
        assert change.rule == "old"
        assert change.binding == "c"
        assert change.sequence == 2
        assert change.before == reuse.SOURCE_INHERITED
        assert change.after == reuse.SOURCE_OWN

    def test_variable_field_is_inherited_not_own(self):
        rule = '$$.parts.($par := %; $c := $par.costCode; {"code": $c})'
        tracker = reuse.SourceTracker()
        tracker.reset("flat", "new")
        reuse.evaluate_rule(rule, {"costCode": "C0", "parts": [{"pn": "A", "costCode": "C1"}]},
                            observer=tracker)
        sources = [event.source for event in tracker.events if event.name == "c"]
        assert sources == [reuse.SOURCE_INHERITED]


class TestContract:

    def test_contract_round_trip(self):
        contract = _contract()
        assert contract.name == "small-receiving-contract"
        assert contract.field("costCode").explicit_null is True
        assert contract.allows_child("assembly", "part") is True
        assert contract.allows_child("quoted", "assembly") is False
        assert contract.allows_source("net", "costCode", reuse.SOURCE_INHERITED) is False

    def test_no_value_domain_is_rejected(self):
        with pytest.raises(reuse.ReuseError):
            reuse.Contract.from_dict({
                "name": "empty",
                "fields": {"costCode": {"values": [], "missing": False, "explicit_null": False}},
                "part_relations": {}, "price_classes": {},
            })

    def test_unknown_price_class_source_is_rejected(self):
        with pytest.raises(reuse.ReuseError):
            reuse.Contract.from_dict({
                "name": "bad-source",
                "fields": {"costCode": {"values": ["C0"]}},
                "part_relations": {}, "price_classes": {"list": {"costCode": ["remote"]}},
            })

    def test_structural_field_is_reserved(self):
        with pytest.raises(reuse.ReuseError):
            reuse.Contract.from_dict({
                "name": "shadow",
                "fields": {"parts": {"values": ["x"]}},
                "part_relations": {}, "price_classes": {},
            })


class TestDecision:

    def test_identical_rules_are_applicable(self):
        rule = "$$.parts.{'pn': pn, 'code': costCode}"
        verdict = reuse.decide_reuse(rule, rule, _contract(), [
            ("quoted", {"pn": "R", "costCode": "C0", "priceClass": "list",
                        "parts": [{"pn": "A", "costCode": "C1"}]}),
        ])
        assert verdict.applicable is True
        assert verdict.equal_on_quoted is True
        assert verdict.minimal is None

    def test_new_rule_diverges_on_rules_compared(self):
        verdict = reuse.decide_reuse(_rule("old_rule.jsonata"), _rule("new_rule.jsonata"),
                                     _contract(), {
            "quoted": {"pn": "ROOT", "costCode": "C0", "priceClass": "list",
                       "parts": [{"pn": "A", "costCode": "C1"}]},
            "missing-net": {"pn": "ROOT", "costCode": "C0", "priceClass": "net",
                            "parts": [{"pn": "C"}]},
        })
        assert verdict.applicable is False
        assert verdict.minimal is not None
        # both missing inputs tie on node count; the first one is kept
        assert verdict.minimal.input == "missing-net"

    def test_new_rule_audit_names_the_eager_parent_read(self):
        audit = reuse.audit_rule(_rule("new_rule.jsonata"), _contract())
        assert audit.portable is False
        assert any("before the child's own value" in reason for reason in audit.reasons)

    def test_new_rule_raises_instead_of_inheriting_a_disallowed_code(self):
        new_rule = _rule("new_rule.jsonata")
        data = {"pn": "ROOT", "costCode": "C0", "model": "M0", "priceClass": "net",
                "parts": [{"pn": "C"}]}
        outcome, _ = reuse.classify(reuse.evaluate_rule(new_rule, data))
        assert outcome == reuse.Outcome.ERROR

    def test_old_rule_has_no_eager_parent_read(self):
        audit = reuse.audit_rule(_rule("old_rule.jsonata"), _contract())
        assert audit.portable is True

    def test_explicit_null_child_is_reported_not_masked(self):
        verdict = reuse.decide_reuse(_rule("old_rule.jsonata"), _rule("new_rule.jsonata"),
                                     _contract(), {
            "null-child": {"pn": "ROOT", "costCode": "C0", "priceClass": "list",
                           "parts": [{"pn": "B", "costCode": None}]},
        })
        assert verdict.minimal is not None
        assert verdict.minimal.kind == "value-differs"
        assert verdict.minimal.new_outcome == reuse.Outcome.VALUE
        assert verdict.minimal.old_value is not None
        # the quoted baseline still agrees
        assert verdict.equal_on_quoted is True

    def test_fewest_nodes_wins_and_tie_keeps_first(self):
        left = "$$.parts.{'code': costCode}"
        right = "$$.parts.{'code': 1}"
        small = {"pn": "R", "parts": [{"pn": "A"}]}
        bigger = {"pn": "R", "parts": [{"pn": "A", "costCode": "C1"}]}
        verdict = reuse.decide_reuse(left, right, _contract(), [
            ("bigger", bigger), ("small", small),
        ])
        assert verdict.minimal.input == "small"
        # equal node counts: first in the given order wins
        verdict = reuse.decide_reuse(left, right, _contract(), [
            ("first", small), ("second", {"pn": "R", "parts": [{"pn": "Z"}]}),
        ])
        assert verdict.minimal.input == "first"

    def test_both_branches_undefined_is_still_distinguished_from_error(self):
        left = "false ? nothing : nothing"
        right = '$error("FX")'
        verdict = reuse.decide_reuse(left, right, _contract(), [("both", {"pn": "R"})])
        assert verdict.minimal.kind == "error-vs-undefined"

    def test_negative_vs_error_input(self):
        left = "0 - 1"
        right = '$error("FX")'
        verdict = reuse.decide_reuse(left, right, _contract(), [("neg", {"pn": "R"})])
        assert verdict.minimal.kind == "error-vs-negative"
