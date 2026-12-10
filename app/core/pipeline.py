from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.combine import combine_matched_rules
from app.core.engine import evaluate_rules
from app.core.explain import build_explanation
from app.core.facts import compute_response_facts
from app.core.timeutil import dhaka_hour_key, parse_ts
from app.repositories.session_repo import Session
from app.schemas.events import MONEY_IN_TYPES
from app.schemas.responses import ack_response, money_response


def process_money_event(session: Session, event: dict[str, Any], ts: datetime) -> dict[str, Any]:
    """Run money pipeline steps 1-7 (Build Guide §5, Problem Statement §10.2)."""
    seq: int = event["seq"]
    event_type: str = event["type"]
    account_id: str = event["account_id"]
    amount: int = event["amount"]
    ledger = session.ledger

    if event_type == "TRANSFER":
        ledger.record_transfer_payee(seq, event["counterparty"]["account_id"])

    # Step 1: Money coming in
    if event_type in MONEY_IN_TYPES:
        balance_after = ledger.credit(account_id, amount)
        session.history.add(seq, ts, event)
        return money_response(
            decision="APPROVE",
            reason_codes=["NONE"],
            matched_rules=[],
            actions=[],
            balance_after=balance_after,
            explanation=build_explanation(
                decision="APPROVE",
                reason_codes=["NONE"],
                matched_rules=[],
                system_note=f"APPROVE incoming {event_type} of {amount} credited to {account_id}.",
            ),
        )

    # Step 2: Frozen account
    if ledger.is_frozen(account_id):
        balance_after = ledger.available_balance(account_id)
        session.history.add(seq, ts, event)
        return money_response(
            decision="DECLINE",
            reason_codes=["ACCOUNT_FROZEN"],
            matched_rules=[],
            actions=[],
            balance_after=balance_after,
            explanation=build_explanation(
                decision="DECLINE",
                reason_codes=["ACCOUNT_FROZEN"],
                matched_rules=[],
                system_note=f"DECLINE (ACCOUNT_FROZEN): account {account_id} is frozen.",
            ),
        )

    # Step 3: Insufficient funds
    avail = ledger.available_balance(account_id)
    if avail < amount:
        session.history.add(seq, ts, event)
        return money_response(
            decision="DECLINE",
            reason_codes=["INSUFFICIENT_FUNDS"],
            matched_rules=[],
            actions=[],
            balance_after=avail,
            explanation=build_explanation(
                decision="DECLINE",
                reason_codes=["INSUFFICIENT_FUNDS"],
                matched_rules=[],
                system_note=f"DECLINE (INSUFFICIENT_FUNDS): available {avail} < amount {amount}.",
            ),
        )

    # Step 4: Rule engine
    computed_facts = compute_response_facts(
        session.ruleset, event, ts, ledger, session.history
    )
    matched = evaluate_rules(session.ruleset.rules, event, computed_facts)
    decision, reason_codes, matched_rules, should_freeze = combine_matched_rules(
        matched, session.ruleset
    )

    # Step 5: Hold capacity
    if decision == "HOLD":
        hour_key = dhaka_hour_key(ts)
        if session.hold_capacity.has_capacity(hour_key):
            session.hold_capacity.consume(hour_key)
        else:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

    # Step 6: Freeze
    actions: list[dict[str, str]] = []
    if decision == "DECLINE" and should_freeze:
        ledger.freeze(account_id)
        actions = [{"type": "FREEZE", "account_id": account_id}]

    # Step 7: Apply and store
    counterparty_internal: str | None = None
    if event_type == "TRANSFER" and event.get("rail") == "INTERNAL":
        counterparty_internal = event["counterparty"]["account_id"]

    if decision == "APPROVE":
        balance_after = ledger.approve_debit(account_id, amount, counterparty_internal)
    elif decision == "HOLD":
        balance_after = ledger.reserve_hold(seq, account_id, amount, counterparty_internal)
    else:
        balance_after = ledger.available_balance(account_id)

    session.history.add(seq, ts, event)
    explanation = build_explanation(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=matched_rules,
        facts=computed_facts,
    )
    return money_response(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=matched_rules,
        actions=actions,
        balance_after=balance_after,
        facts=computed_facts,
        explanation=explanation,
    )


def process_history_event(session: Session, event: dict[str, Any]) -> dict[str, Any]:
    """Process history/other event (including ANALYST_VERDICT)."""
    seq: int = event["seq"]
    ts = parse_ts(event["ts"])
    if event["type"] == "ANALYST_VERDICT":
        session.ledger.apply_verdict(event["ref_seq"], event["verdict"])
    session.history.add(seq, ts, event)
    return ack_response()
