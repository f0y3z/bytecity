from __future__ import annotations

import re
from typing import Any

from app.compiler.verifier import verify_compiled_rule

_REASON_MAP = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

_ENUM_SEGMENTS = {
    "student": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
}

_ENUM_RAILS = {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL"}
_ENUM_ENTRY_MODES = {"online": "ONLINE", "pos": "POS"}
_ENUM_EVENT_TYPES = {
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "login": "LOGIN",
    "sim swap": "SIM_SWAP",
    "device change": "DEVICE_CHANGE",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}


def _extract_outcome(text: str) -> tuple[dict[str, Any], str] | None:
    """Extract (outcome_dict, condition_text) from rule text."""
    s = text.strip()
    lower = s.lower()

    # Stop flag
    if "don't check any further rules" in lower or "do not check any further rules" in lower:
        stop = True
    elif "keep checking the rest" in lower:
        stop = False
    else:
        return None

    # Decision
    if re.search(r"\bdecline\s+it\b", lower):
        decision = "DECLINE"
    elif re.search(r"\bhold\s+it\b", lower):
        decision = "HOLD"
    elif re.search(r"\bapprove\s+it\b", lower):
        decision = "APPROVE"
    else:
        return None

    # Reason
    reason = None
    for phrase, code in _REASON_MAP:
        if phrase in lower:
            reason = code
            break
    if reason is None:
        return None

    freeze = decision == "DECLINE" and "freeze the account" in lower

    # Split condition vs outcome
    cond_text: str | None = None

    # Pattern 1: "If <cond>, [then] (approve|hold|decline) it ..."
    m_if_then = re.match(
        r"^\s*if\s+(.+?),\s*(?:then\s+)?(?:approve|hold|decline)\s+it\b.*$",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_if_then:
        cond_text = m_if_then.group(1).strip()
    else:
        # Pattern 2: "<outcome> when/if <cond>. [Once that matches, ...]"
        m_out_first = re.match(
            r"^\s*(?:approve|hold|decline)\s+it\b.*?\b(?:when|if)\s+(.+)$",
            s,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if m_out_first:
            rest = m_out_first.group(1).strip()
            # Strip trailing stop sentence if present
            rest = re.sub(
                r"[.\s]+(?:once\s+that\s+matches,\s*)?(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\.?\s*$",
                "",
                rest,
                flags=re.IGNORECASE,
            )
            rest = re.sub(
                r"[.\s]+(?:and\s+)?keep\s+checking\s+the\s+rest\.?\s*$",
                "",
                rest,
                flags=re.IGNORECASE,
            )
            cond_text = rest.strip().rstrip(".")

    if not cond_text:
        return None

    outcome = {
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }
    return outcome, cond_text


def _mask_quotes(s: str) -> tuple[str, list[str]]:
    quoted: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        idx = len(quoted)
        quoted.append(m.group(1))
        return f"__Q{idx}__"

    return re.sub(r'"([^"]*)"', _repl, s), quoted


def _unmask(s: str, quoted: list[str]) -> str:
    return re.sub(r"__Q(\d+)__", lambda m: f'"{quoted[int(m.group(1))]}"', s)


def _split_top_level(s: str, sep_pattern: str) -> list[str]:
    """Split s by regex pattern outside parentheses (and quotes already masked)."""
    parts: list[str] = []
    depth = 0
    last = 0
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "(":
            depth += 1
            i += 1
        elif ch == ")":
            depth = max(0, depth - 1)
            i += 1
        elif depth == 0:
            m = re.match(sep_pattern, s[i:], flags=re.IGNORECASE)
            if m:
                parts.append(s[last:i].strip())
                i += m.end()
                last = i
                continue
            i += 1
        else:
            i += 1
    tail = s[last:].strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _parse_value_token(raw: str, quoted: list[str]) -> Any:
    t = raw.strip().rstrip(".")
    m_q = re.fullmatch(r"(?:the\s+string\s+)?__Q(\d+)__", t, flags=re.IGNORECASE)
    if m_q:
        return quoted[int(m_q.group(1))]
    m_num = re.fullmatch(r"(?:the\s+number\s+)?(-?\d+)(?:\s+(?:taka|minutes?|days?))?", t, flags=re.IGNORECASE)
    if m_num:
        return int(m_num.group(1))
    tl = t.lower()
    if tl == "true":
        return True
    if tl == "false":
        return False
    if tl in _ENUM_RAILS:
        return _ENUM_RAILS[tl]
    if tl in _ENUM_SEGMENTS:
        return _ENUM_SEGMENTS[tl]
    if tl in _ENUM_ENTRY_MODES:
        return _ENUM_ENTRY_MODES[tl]
    if tl in _ENUM_EVENT_TYPES:
        return _ENUM_EVENT_TYPES[tl]
    if re.fullmatch(r"(?:18-25|26-35|36-45|46-59|60\+)", tl):
        return tl
    if tl in ("fraud", "legit"):
        return tl.upper()
    return None


def _parse_list_values(raw: str, quoted: list[str]) -> list[Any] | None:
    s = raw.strip().rstrip(".")
    if "empty list" in s.lower():
        return []
    # Split on ", or", ", and", commas, or bare "or" / "and"
    items = [
        p.strip()
        for p in re.split(r"\s*,\s*(?:or|and)\s+|\s*,\s*|\s+\bor\b\s+|\s+\band\b\s+", s)
        if p.strip()
    ]
    out: list[Any] = []
    for item in items:
        val = _parse_value_token(item, quoted)
        if val is None:
            return None
        out.append(val)
    return out


def _parse_leaf(clause: str, quoted: list[str]) -> dict[str, Any] | None:
    c = clause.strip().rstrip(".")
    cl = c.lower()

    # Empty list of conditions
    if "empty list of conditions" in cl:
        if "all" in cl or "always true" in cl:
            return {"all": []}
        return {"any": []}

    # Special Night 0 & natural-language transfer + new payee phrase
    if re.search(
        r"\btransfer\s+to\s+a\s+payee\s+(?:they|this\s+customer|the\s+customer)\s+(?:have|has)\s+never\s+paid\s+before\b",
        cl,
    ):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    if (
        re.search(r"\b(?:payee|counterparty)\b.*\bconfirmed\s+(?:as\s+a\s+)?fraud", cl)
        and not re.search(
            r"\b(?:is\s+missing|not\s+equal\s+to|something\s+other\s+than|one\s+of|none\s+of|equals|is\s+equal\s+to)\b",
            cl,
        )
    ):
        is_false = "not" in cl
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not is_false}

    # SIM swap N minutes ago or less
    m = re.search(
        r"\bsim\s+(?:was\s+swapped|swap\s+was)\s+(-?\d+)\s+minutes?\s+ago\s+or\s+less\b",
        cl,
    )
    if m:
        return {"fact": "f.mins_since_sim_swap", "op": "lte", "value": int(m.group(1))}

    # Failed logins N times in W minutes
    m = re.search(
        r"\bfailed\s+to\s+log\s+in\s+(-?\d+)\s+or\s+more\s+times\s+in\s+the\s+(\d+)\s+minutes?\s+before\s+this\b",
        cl,
    )
    if m:
        win = int(m.group(2))
        if win in (20, 30, 45, 60):
            return {"fact": f"f.failed_logins_{win}m", "op": "gte", "value": int(m.group(1))}
        if win == 25:
            return {"fact": "f.failed_25m", "op": "gte", "value": int(m.group(1))}
        return {"fact": f"f.failed_logins_{win}m", "op": "gte", "value": int(m.group(1))}

    # Outgoing payments in N minutes (require explicit gte wording: "at least N" or "N or more")
    m = re.search(
        r"\b(?:sent|made)\s+(?:at\s+least\s+(-?\d+)|(-?\d+)\s+or\s+more)\s+outgoing\s+payments?\s*\([^)]*\)\s*in\s+the\s+(\d+)\s+minutes?\s+before\s+this\b",
        cl,
    )
    if m:
        cnt = int(m.group(1) if m.group(1) is not None else m.group(2))
        win = int(m.group(3))
        if win == 60:
            return {"fact": "f.out_cnt_60m", "op": "gte", "value": cnt}
        if win in (10, 15, 20, 25, 30):
            return {"fact": f"f.out_count_{win}m", "op": "gte", "value": cnt}
        return {"fact": f"f.out_count_{win}m", "op": "gte", "value": cnt}

    # Generic "<fact_phrase> <op_phrase> <val_phrase>"
    op_patterns: list[tuple[str, str]] = [
        (r"\bis\s+missing\s+or\s+null\b", "is_missing"),
        (r"\bcontains\s+any\s+of\s+these,\s*ignoring\s+case\s*:\s*(.+)$", "contains_any"),
        (r"\bis\s+one\s+of(?:\s+these)?\s*:?\s*(.+)$", "in"),
        (r"\bis\s+none\s+of(?:\s+these)?\s*:?\s*(.+)$", "not_in"),
        (r"\bis\s+(?:not\s+equal\s+to|something\s+other\s+than)\s+(.+)$", "neq"),
        (r"\b(?:is|was)\s+at\s+least\s+(.+)$", "gte"),
        (r"\b(?:is|was)\s+(?:no\s+more\s+than|at\s+most)\s+(.+)$", "lte"),
        (r"\b(?:is|was)\s+more\s+than\s+(.+)$", "gt"),
        (r"\b(?:is|was)\s+less\s+than\s+(.+)$", "lt"),
        (r"\b(?:is|was)\s+(.+?)\s+or\s+more$", "gte"),
        (r"\b(?:is|was)\s+(.+?)\s+or\s+less$", "lte"),
        (r"\b(?:equals|is\s+equal\s+to)\s+(.+)$", "eq"),
    ]

    for pat, op in op_patterns:
        m_op = re.search(pat, c, flags=re.IGNORECASE)
        if not m_op:
            continue
        lhs = c[: m_op.start()].strip().lower()
        rhs = m_op.group(1).strip() if m_op.lastindex else ""

        fact = _resolve_fact_phrase(lhs)
        if fact is None:
            return None

        if op == "is_missing":
            return {"fact": fact, "op": "is_missing", "value": None}
        if op in ("in", "not_in", "contains_any"):
            vals = _parse_list_values(rhs, quoted)
            if vals is None:
                return None
            return {"fact": fact, "op": op, "value": vals}
        val = _parse_value_token(rhs, quoted)
        if val is None:
            return None
        return {"fact": fact, "op": op, "value": val}

    # Bare "is" / "was" equality (search right-to-left so "whether X is new is true" splits at last "is")
    for m_is in reversed(list(re.finditer(r"\b(?:is|was)\s+", c, flags=re.IGNORECASE))):
        lhs = c[: m_is.start()].strip().lower()
        rhs = c[m_is.end() :].strip()
        fact = _resolve_fact_phrase(lhs)
        if fact is None:
            continue
        val = _parse_value_token(rhs, quoted)
        if val is not None:
            return {"fact": fact, "op": "eq", "value": val}

    # Simple event type check: "it's a transfer" / "it is a card payment"
    m_ev = re.fullmatch(
        r"(?:it(?:'s|\s+is)\s+a(?:n)?|the\s+event\s+is\s+a(?:n)?)\s+([a-z\s-]+)",
        cl,
    )
    if m_ev:
        ev_name = m_ev.group(1).strip()
        if ev_name in _ENUM_EVENT_TYPES:
            return {"fact": "event.type", "op": "eq", "value": _ENUM_EVENT_TYPES[ev_name]}

    return None


def _resolve_fact_phrase(lhs: str) -> str | None:
    # Normalize possessives/articles
    s = re.sub(r"^(?:the|this|that)\s+", "", lhs.strip())
    s = re.sub(r"^(?:customer's|account's|event's|current\s+event's)\s+", "", s)

    simple_map = {
        "amount": "event.amount",
        "transaction amount": "event.amount",
        "event type": "event.type",
        "type": "event.type",
        "rail": "event.rail",
        "transfer rail": "event.rail",
        "memo": "event.memo",
        "geo": "event.geo",
        "device": "event.device_id",
        "device id": "event.device_id",
        "entry mode": "event.entry_mode",
        "card entry mode": "event.entry_mode",
        "biller category": "event.biller_category",
        "merchant category": "event.merchant.category",
        "merchant's category": "event.merchant.category",
        "merchant country": "event.merchant.country",
        "merchant's country": "event.merchant.country",
        "payee's bank": "event.counterparty.bank",
        "payee bank": "event.counterparty.bank",
        "payee's name": "event.counterparty.name",
        "payee name": "event.counterparty.name",
        "customer segment": "event.customer.segment",
        "customer's segment": "event.customer.segment",
        "segment": "event.customer.segment",
        "age band": "event.customer.age_band",
        "customer's age band": "event.customer.age_band",
        "account age in days": "event.customer.account_age_days",
        "days since the account was opened": "event.customer.account_age_days",
        "days since last active": "event.customer.last_active_days",
        "days since the customer was last active before tonight": "event.customer.last_active_days",
        "average monthly outgoing amount": "event.customer.avg_monthly_out",
        "home geo": "event.customer.home_geo",
        "available balance": "account.balance",
        "account balance": "account.balance",
        "hour in dhaka": "txn.hour",
        "dhaka hour": "txn.hour",
        "whether the payee is new": "counterparty.is_new",
        "payee is new": "counterparty.is_new",
        "whether the payee is confirmed fraud": "counterparty.confirmed_fraud",
        "days since first paid this payee": "counterparty.first_seen_days",
        "minutes since sim swap": "f.mins_since_sim_swap",
        "minutes since password reset": "f.mins_since_reset",
        "minutes since device change": "f.mins_since_device_change",
        "last memo": "f.last_memo",
        "last reset method": "f.last_reset_method",
        "new device": "f.new_device",
    }
    if s in simple_map:
        return simple_map[s]
    return None


def _parse_group(text: str, quoted: list[str]) -> dict[str, Any] | None:
    s = text.strip().rstrip(".")
    if not s:
        return None

    # Strip outer parens if matched
    if s.startswith("(") and s.endswith(")"):
        depth = 0
        matched_outer = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    matched_outer = False
                    break
        if matched_outer:
            s = s[1:-1].strip()

    sl = s.lower()

    # "it is not the case that ..." (only when unambiguous: no top-level ", and" / ", or" outside explicit group)
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        rest = m_not.group(1).strip()
        top_splits = _split_top_level(rest, r"(?:,\s*and\s+|,\s*or\s+)")
        if len(top_splits) <= 1 or re.match(
            r"^(?:both|either|all\s+of\s+these|any\s+(?:one\s+)?of\s+these)\b",
            rest,
            flags=re.IGNORECASE,
        ):
            inner = _parse_group(rest, quoted)
            return {"not": inner} if inner is not None else None
        return None

    # "<N> things [come together]: ..."
    m_colon_all = re.match(
        r"^(?:all\s+of\s+these|(?:two|three|four|five|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_colon_all:
        body = m_colon_all.group(1).strip()
        items = _split_top_level(body, r"(?:,\s*and\s+|\s*,\s*)")
        if len(items) >= 2:
            children = [_parse_group(item, quoted) for item in items]
            if all(c is not None for c in children):
                return {"all": children}
        s = body

    m_colon_any = re.match(
        r"^(?:any\s+(?:one\s+)?of\s+these)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_colon_any:
        items = _split_top_level(m_colon_any.group(1), r"(?:,\s*(?:or\s+)?|\s+\bor\b\s+)")
        children = [_parse_group(item, quoted) for item in items]
        if all(c is not None for c in children):
            return {"any": children}
        return None

    # Split top-level "and on top of both of those" / ", and"
    and_parts = _split_top_level(
        s,
        r"(?:,\s*and\s+on\s+top\s+of\s+(?:both|all)\s+of\s+those\s+|,\s*and\s+)",
    )
    if len(and_parts) > 1:
        children = [_parse_group(p, quoted) for p in and_parts]
        if all(c is not None for c in children):
            return {"all": children}
        return None

    # "either A or B"
    m_either = re.match(r"^either\s+(.+)$", s, flags=re.IGNORECASE)
    if m_either:
        or_parts = _split_top_level(m_either.group(1), r"(?:,\s*or\s+|\s+\bor\b\s+)")
        if len(or_parts) >= 2:
            children = [_parse_group(p, quoted) for p in or_parts]
            if all(c is not None for c in children):
                return {"any": children}
            return None

    # "both A and B"
    m_both = re.match(r"^both\s+(.+)$", s, flags=re.IGNORECASE)
    if m_both:
        parts = _split_top_level(m_both.group(1), r"\s+\band\b\s+")
        if len(parts) >= 2:
            children = [_parse_group(p, quoted) for p in parts]
            if all(c is not None for c in children):
                return {"all": children}
            return None

    # Plain "A and B" (when no "either" / "or" at top level)
    plain_and = _split_top_level(s, r"\s+\band\b\s+")
    if len(plain_and) > 1 and not re.search(r"\bor\b", s, flags=re.IGNORECASE):
        # Avoid splitting "X or more" / "10 minutes ago or less" - wait, those use "or", not "and",
        # EXCEPT "transfers, MFS cash-outs, card payments or bill payments" inside parens which _split_top_level skips!
        children = [_parse_group(p, quoted) for p in plain_and]
        if all(c is not None for c in children):
            return {"all": children}

    # Try single leaf
    return _parse_leaf(s, quoted)


def parse_rule_text(text: str) -> dict[str, Any] | None:
    """Deterministically compile a Rule Language §1.7 rule text if high-confidence."""
    extracted = _extract_outcome(text)
    if extracted is None:
        return None
    outcome, cond_text = extracted

    masked, quoted = _mask_quotes(cond_text)
    when = _parse_group(masked, quoted)
    if when is None:
        return None

    candidate = {
        "when": when,
        "then": outcome["then"],
        "stop": outcome["stop"],
    }
    ok, _ = verify_compiled_rule(text, candidate)
    if not ok:
        return None
    return candidate
