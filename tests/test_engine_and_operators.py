from __future__ import annotations

from app.compiler.local_parser import parse_rule_text
from app.compiler.verifier import verify_compiled_rule
from app.core.combine import combine_matched_rules
from app.core.engine import evaluate_rules
from app.core.operators import MISSING, eval_operator
from app.schemas.rules import CompiledRule, Outcome, Ruleset


def test_operators_strict_types_and_missing() -> None:
    # bool is not int
    assert eval_operator(True, "eq", 1) is False
    assert eval_operator(1, "eq", True) is False
    assert eval_operator(True, "gt", 0) is False
    assert eval_operator(5, "gt", True) is False

    # Missing / null semantics (every operator except is_missing -> False)
    assert eval_operator(MISSING, "is_missing", None) is True
    assert eval_operator(None, "is_missing", None) is True
    assert eval_operator("", "is_missing", None) is False
    for op, val in [
        ("eq", 1),
        ("neq", 1),
        ("gt", 0),
        ("lte", 100),
        ("in", [1, 2]),
        ("not_in", [1, 2]),
        ("contains_any", ["a"]),
    ]:
        assert eval_operator(MISSING, op, val) is False
        assert eval_operator(None, op, val) is False

    # neq on different type -> False
    assert eval_operator("1", "neq", 1) is False
    assert eval_operator(1, "neq", 2) is True

    # strings exact (case-sensitive, no trim)
    assert eval_operator("Dhaka", "eq", "Dhaka") is True
    assert eval_operator("Dhaka", "eq", "dhaka") is False
    assert eval_operator("Dhaka ", "eq", "Dhaka") is False

    # in / not_in
    assert eval_operator(1, "in", ["1", True]) is False
    assert eval_operator(1, "not_in", ["1", True]) is True
    assert eval_operator("a", "in", []) is False
    assert eval_operator("a", "not_in", []) is True

    # contains_any: NFC + lowercase, empty array false, empty string element true on present string
    assert eval_operator("Café Bonus", "contains_any", ["cafe\u0301"]) is True
    assert eval_operator("hello", "contains_any", []) is False
    assert eval_operator("", "contains_any", [""]) is True
    assert eval_operator(123, "contains_any", ["123"]) is False


def test_engine_priority_tie_stop_disabled_not_empty() -> None:
    r_disabled = CompiledRule(
        id="R-00",
        priority=1,
        enabled=False,
        when={"all": []},
        then=Outcome("DECLINE", "ACCOUNT_TAKEOVER", True),
        stop=True,
    )
    r_b = CompiledRule(
        id="R-B",
        priority=10,
        enabled=True,
        when={"not": {"fact": "event.merchant.category", "op": "neq", "value": "GROCERY"}},
        then=Outcome("HOLD", "MULE_ACTIVITY", False),
        stop=False,
    )
    r_a = CompiledRule(
        id="R-A",
        priority=10,
        enabled=True,
        when={"any": []},
        then=Outcome("DECLINE", "CARD_TESTING", False),
        stop=True,
    )
    r_c = CompiledRule(
        id="R-C",
        priority=20,
        enabled=True,
        when={"all": []},
        then=Outcome("DECLINE", "DORMANT_REACTIVATION", True),
        stop=True,
    )

    event = {"type": "TRANSFER", "amount": 500}
    # r_disabled skipped; r_a evaluated before r_b (same priority 10, "R-A" < "R-B") and fails (empty any);
    # r_b matches (missing merchant.category -> neq is False -> not turns False into True), stop=False;
    # r_c matches (empty all is True), stop=True.
    matched = evaluate_rules([r_c, r_b, r_a, r_disabled], event, {})
    assert [r.id for r in matched] == ["R-B", "R-C"]

    ruleset = Ruleset(version="V1", default_decision="APPROVE", default_reason="NONE", rules=matched)
    dec, reasons, ids, freeze = combine_matched_rules(matched, ruleset)
    assert dec == "DECLINE"
    assert reasons == ["MULE_ACTIVITY", "DORMANT_REACTIVATION"]
    assert ids == ["R-B", "R-C"]
    assert freeze is True


def test_local_parser_and_verifier_variants() -> None:
    # Paraphrase with Bangla quoted strings, contains_any, lists, boundary words
    t1 = (
        'If the memo contains any of these, ignoring case: "বিকাশ", "invest", '
        'and the transfer rail is one of these: RTGS or NPSB, '
        "and the amount is more than 10000 Taka, "
        "then decline it as a social engineering scam, and don't check any further rules."
    )
    c1 = parse_rule_text(t1)
    assert c1 is not None
    assert c1["then"] == {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}
    assert c1["stop"] is True

    # Outcome first with empty list & "it is not the case that"
    t2 = (
        "Approve it with no fraud reason when both it is not the case that the customer's segment is ELDERLY "
        "and the payee's bank is one of an empty list of values, which is never true. "
        "Keep checking the rest."
    )
    c2 = parse_rule_text(t2)
    assert c2 is not None
    assert c2["then"] == {"decision": "APPROVE", "reason": "NONE", "freeze": False}
    assert c2["stop"] is False

    # Verifier rejects wrong boundary or missing Bangla string
    bad_op = {
        "when": {
            "all": [
                {"fact": "event.memo", "op": "contains_any", "value": ["বিকাশ", "invest"]},
                {"fact": "event.rail", "op": "in", "value": ["RTGS", "NPSB"]},
                {"fact": "event.amount", "op": "gte", "value": 10000},
            ]
        },
        "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
        "stop": True,
    }
    ok, reason = verify_compiled_rule(t1, bad_op)
    assert not ok and "gt" in reason

    # Verifier accepts f.dev_big_60m even when rule uses eq 0 ("at least 10000" is part of feature def)
    t_dev = (
        "If the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 "
        "in the 60 minutes before this event equals 0, hold it for the analysts as account takeover, "
        "and keep checking the rest."
    )
    ok_dev, reason_dev = verify_compiled_rule(
        t_dev,
        {
            "when": {"fact": "f.dev_big_60m", "op": "eq", "value": 0},
            "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": False,
        },
    )
    assert ok_dev, reason_dev

    # Local parser does not misparse ambiguous "it is not the case that A, and B"
    t_ambig = (
        "If it is not the case that the customer's segment is STUDENT, and the amount is at least 5000 Taka, "
        "then hold it for the analysts as mule activity, and keep checking the rest."
    )
    assert parse_rule_text(t_ambig) is None
