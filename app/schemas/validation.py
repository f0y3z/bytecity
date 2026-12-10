from __future__ import annotations

import hashlib
import json
from typing import Any

from app.api.errors import ApiError
from app.core.timeutil import parse_date, parse_ts
from app.schemas.events import (
    AGE_BANDS,
    BENEFICIARY_REQUIRED,
    CONFIG_REQUIRED,
    COUNTERPARTY_REQUIRED,
    CUSTOMER_REQUIRED,
    DECISIONS,
    ENVELOPE_REQUIRED,
    ENTRY_MODES,
    EVENT_TYPES,
    MERCHANT_REQUIRED,
    RAILS,
    RULE_REASONS,
    SEGMENTS,
    TYPE_REQUIRED_FIELDS,
    VERDICTS,
)


def _reject_nan(_val: str) -> Any:
    raise ValueError("Non-standard JSON constant")


def parse_raw_json(raw_bytes: bytes) -> dict[str, Any]:
    """Step 1: Parse raw JSON body and verify it is a JSON object."""
    try:
        text = raw_bytes.decode("utf-8")
        obj = json.loads(text, parse_constant=_reject_nan)
    except Exception as exc:
        raise ApiError(400, "MALFORMED_JSON") from exc
    if not isinstance(obj, dict):
        raise ApiError(400, "MALFORMED_JSON")
    return obj


def canonical_payload_hash(event: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON (sorted keys) of the whole body."""
    canonical = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_int(val: Any) -> bool:
    return type(val) is int


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def _check_required_dict_fields(obj: dict[str, Any], fields: tuple[str, ...]) -> None:
    for field in fields:
        if field not in obj or obj[field] is None:
            raise ApiError(400, "MISSING_FIELD")


def _check_missing_fields(event: dict[str, Any], event_type: str) -> None:
    """Step 3: Check all required fields (absent or null -> MISSING_FIELD)."""
    _check_required_dict_fields(event, ENVELOPE_REQUIRED)
    _check_required_dict_fields(event, TYPE_REQUIRED_FIELDS[event_type])

    req = TYPE_REQUIRED_FIELDS[event_type]

    if "customer" in req:
        cust = event.get("customer")
        if isinstance(cust, dict):
            _check_required_dict_fields(cust, CUSTOMER_REQUIRED)

    if "counterparty" in req:
        cp = event.get("counterparty")
        if isinstance(cp, dict):
            _check_required_dict_fields(cp, COUNTERPARTY_REQUIRED)
            if "first_seen" not in cp:
                raise ApiError(400, "MISSING_FIELD")

    if "beneficiary" in req:
        ben = event.get("beneficiary")
        if isinstance(ben, dict):
            _check_required_dict_fields(ben, BENEFICIARY_REQUIRED)

    if "merchant" in req:
        merch = event.get("merchant")
        if isinstance(merch, dict):
            _check_required_dict_fields(merch, MERCHANT_REQUIRED)

    if "config" in req:
        cfg = event.get("config")
        if isinstance(cfg, dict):
            _check_required_dict_fields(cfg, CONFIG_REQUIRED)
            accounts = cfg.get("accounts")
            if isinstance(accounts, list):
                for acc in accounts:
                    if isinstance(acc, dict):
                        _check_required_dict_fields(acc, ("account_id", "customer_id", "balance"))
            rules = cfg.get("rules")
            if isinstance(rules, dict):
                _check_missing_ruleset(rules)

    if "rules" in req:
        rules = event.get("rules")
        if isinstance(rules, dict):
            _check_missing_ruleset(rules)


def _check_missing_ruleset(ruleset: dict[str, Any]) -> None:
    _check_required_dict_fields(ruleset, ("version", "default", "rules"))
    default = ruleset.get("default")
    if isinstance(default, dict):
        _check_required_dict_fields(default, ("decision", "reason"))
    rules = ruleset.get("rules")
    if isinstance(rules, list):
        for r in rules:
            if isinstance(r, dict):
                _check_required_dict_fields(r, ("id", "priority", "enabled", "text"))


def _validate_ts(val: Any) -> None:
    if not isinstance(val, str):
        raise ApiError(400, "INVALID_FIELD")
    try:
        parse_ts(val)
    except ValueError as exc:
        raise ApiError(400, "INVALID_FIELD") from exc


def _validate_ruleset(ruleset: Any) -> None:
    if not isinstance(ruleset, dict):
        raise ApiError(400, "INVALID_FIELD")
    if not _is_nonempty_str(ruleset.get("version")):
        raise ApiError(400, "INVALID_FIELD")
    default = ruleset.get("default")
    if not isinstance(default, dict):
        raise ApiError(400, "INVALID_FIELD")
    if default.get("decision") not in DECISIONS or default.get("reason") not in RULE_REASONS:
        raise ApiError(400, "INVALID_FIELD")
    rules = ruleset.get("rules")
    if not isinstance(rules, list):
        raise ApiError(400, "INVALID_FIELD")
    for r in rules:
        if not isinstance(r, dict):
            raise ApiError(400, "INVALID_FIELD")
        if not _is_nonempty_str(r.get("id")):
            raise ApiError(400, "INVALID_FIELD")
        if not _is_int(r.get("priority")):
            raise ApiError(400, "INVALID_FIELD")
        if type(r.get("enabled")) is not bool:
            raise ApiError(400, "INVALID_FIELD")
        if not isinstance(r.get("text"), str):
            raise ApiError(400, "INVALID_FIELD")


def _validate_customer(cust: Any) -> None:
    if not isinstance(cust, dict):
        raise ApiError(400, "INVALID_FIELD")
    if not _is_nonempty_str(cust.get("id")):
        raise ApiError(400, "INVALID_FIELD")
    if cust.get("segment") not in SEGMENTS:
        raise ApiError(400, "INVALID_FIELD")
    if cust.get("age_band") not in AGE_BANDS:
        raise ApiError(400, "INVALID_FIELD")
    for int_field in ("account_age_days", "last_active_days", "avg_monthly_out"):
        v = cust.get(int_field)
        if not _is_int(v) or v < 0:
            raise ApiError(400, "INVALID_FIELD")
    if not _is_nonempty_str(cust.get("home_geo")):
        raise ApiError(400, "INVALID_FIELD")


def validate_event(event: dict[str, Any]) -> str:
    """Validate event according to Build Guide §7 (steps 2-4).

    Returns event_type. Raises ApiError on any validation failure.
    """
    # Step 2: type absent/null -> MISSING_FIELD; not an event type -> UNKNOWN_TYPE
    if "type" not in event or event["type"] is None:
        raise ApiError(400, "MISSING_FIELD")
    event_type = event["type"]
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise ApiError(400, "UNKNOWN_TYPE")

    # Step 3: required fields absent or null -> MISSING_FIELD
    _check_missing_fields(event, event_type)

    # Step 4: wrong type or impossible value -> INVALID_FIELD
    if not _is_nonempty_str(event["session_id"]):
        raise ApiError(400, "INVALID_FIELD")
    if not _is_int(event["seq"]) or event["seq"] < 1:
        raise ApiError(400, "INVALID_FIELD")
    _validate_ts(event["ts"])
    _validate_ts(event["received_at"])

    if "customer" in TYPE_REQUIRED_FIELDS[event_type]:
        _validate_customer(event["customer"])

    if "account_id" in TYPE_REQUIRED_FIELDS[event_type]:
        if not _is_nonempty_str(event["account_id"]):
            raise ApiError(400, "INVALID_FIELD")

    if "amount" in TYPE_REQUIRED_FIELDS[event_type]:
        amt = event["amount"]
        if not _is_int(amt) or amt <= 0:
            raise ApiError(400, "INVALID_FIELD")

    if "memo" in event and event["memo"] is not None:
        if not isinstance(event["memo"], str):
            raise ApiError(400, "INVALID_FIELD")

    if event_type == "TRANSFER":
        if event["rail"] not in RAILS:
            raise ApiError(400, "INVALID_FIELD")
        if not _is_nonempty_str(event["device_id"]) or not _is_nonempty_str(event["geo"]):
            raise ApiError(400, "INVALID_FIELD")
        cp = event["counterparty"]
        if not isinstance(cp, dict):
            raise ApiError(400, "INVALID_FIELD")
        if (
            not _is_nonempty_str(cp["account_id"])
            or not _is_nonempty_str(cp["bank"])
            or not isinstance(cp["name"], str)
        ):
            raise ApiError(400, "INVALID_FIELD")
        if cp["first_seen"] is not None:
            if not isinstance(cp["first_seen"], str):
                raise ApiError(400, "INVALID_FIELD")
            try:
                parse_date(cp["first_seen"])
            except ValueError as exc:
                raise ApiError(400, "INVALID_FIELD") from exc

    elif event_type == "MFS_CASHOUT":
        if not _is_nonempty_str(event["agent_id"]) or not _is_nonempty_str(event["geo"]):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "CARD_TXN":
        if not _is_nonempty_str(event["card_id"]):
            raise ApiError(400, "INVALID_FIELD")
        if event["entry_mode"] not in ENTRY_MODES:
            raise ApiError(400, "INVALID_FIELD")
        merch = event["merchant"]
        if not isinstance(merch, dict):
            raise ApiError(400, "INVALID_FIELD")
        if (
            not _is_nonempty_str(merch["id"])
            or not _is_nonempty_str(merch["category"])
            or not _is_nonempty_str(merch["country"])
        ):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "BILL_PAY":
        if not _is_nonempty_str(event["biller_category"]):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "SALARY_CREDIT":
        if not _is_nonempty_str(event["source"]):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "REMITTANCE_IN":
        if not _is_nonempty_str(event["source_country"]):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "LOGIN":
        if not _is_nonempty_str(event["device_id"]) or not _is_nonempty_str(event["geo"]):
            raise ApiError(400, "INVALID_FIELD")
        if type(event["success"]) is not bool:
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "DEVICE_CHANGE":
        if not _is_nonempty_str(event["old_device_id"]) or not _is_nonempty_str(
            event["new_device_id"]
        ):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "PASSWORD_RESET":
        if not _is_nonempty_str(event["device_id"]) or not _is_nonempty_str(event["method"]):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "BENEFICIARY_ADD":
        ben = event["beneficiary"]
        if not isinstance(ben, dict):
            raise ApiError(400, "INVALID_FIELD")
        if (
            not _is_nonempty_str(ben["account_id"])
            or not _is_nonempty_str(ben["bank"])
            or not isinstance(ben["name"], str)
        ):
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "ANALYST_VERDICT":
        if not _is_int(event["ref_seq"]) or event["ref_seq"] < 1:
            raise ApiError(400, "INVALID_FIELD")
        if event["verdict"] not in VERDICTS:
            raise ApiError(400, "INVALID_FIELD")

    elif event_type == "RULES_UPDATE":
        _validate_ruleset(event["rules"])

    elif event_type == "SESSION_START":
        cfg = event["config"]
        if not isinstance(cfg, dict):
            raise ApiError(400, "INVALID_FIELD")
        _validate_ts(cfg["night_start"])
        _validate_ts(cfg["night_end"])
        if not _is_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
            raise ApiError(400, "INVALID_FIELD")
        if not _is_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
            raise ApiError(400, "INVALID_FIELD")
        accounts = cfg["accounts"]
        if not isinstance(accounts, list):
            raise ApiError(400, "INVALID_FIELD")
        for acc in accounts:
            if not isinstance(acc, dict):
                raise ApiError(400, "INVALID_FIELD")
            if not _is_nonempty_str(acc["account_id"]) or not _is_nonempty_str(
                acc["customer_id"]
            ):
                raise ApiError(400, "INVALID_FIELD")
            if not _is_int(acc["balance"]) or acc["balance"] < 0:
                raise ApiError(400, "INVALID_FIELD")
        _validate_ruleset(cfg["rules"])

    return event_type
