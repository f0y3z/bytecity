from __future__ import annotations

from app.schemas.rules import CompiledRule, Ruleset


def combine_matched_rules(
    matched: list[CompiledRule],
    ruleset: Ruleset,
) -> tuple[str, list[str], list[str], bool]:
    """Combine matched rules into (decision, reason_codes, matched_rule_ids, should_freeze).

    Assumption documented per Build Guide §5.4 (the official docs do not specify
    multi-rule combination beyond priority order and stop=true):
    - matched_rules: IDs of matched rules in evaluation order.
    - decision: decision of the last matched rule (or ruleset default if none matched).
    - reason_codes: reasons of matched rules in evaluation order, deduplicated,
      with "NONE" stripped; ["NONE"] if empty.
    - should_freeze: True iff final decision is DECLINE and any matched rule
      with decision == "DECLINE" has freeze == True.
    """
    if not matched:
        return ruleset.default_decision, [ruleset.default_reason], [], False

    matched_ids = [r.id for r in matched]
    final_decision = matched[-1].then.decision

    reason_codes: list[str] = []
    seen_reasons: set[str] = set()
    for r in matched:
        reason = r.then.reason
        if reason != "NONE" and reason not in seen_reasons:
            seen_reasons.add(reason)
            reason_codes.append(reason)
    if not reason_codes:
        reason_codes = ["NONE"]

    should_freeze = final_decision == "DECLINE" and any(
        r.then.decision == "DECLINE" and r.then.freeze for r in matched
    )
    return final_decision, reason_codes, matched_ids, should_freeze
