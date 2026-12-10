from __future__ import annotations

import json
from typing import Any

from app.compiler.keyword_table import (
    ALLOWED_BUILTINS,
    ALLOWED_EVENT_FIELDS,
    ALLOWED_EVENT_TYPES,
    ALLOWED_FEATURES,
)

SYSTEM_PROMPT = f"""You are a compiler for the NightWatch fraud rule language.
Convert each English fraud rule into exact JSON matching the schema below.

OUTPUT FORMAT:
Return a JSON array with one object per input rule, in the same order:
[
  {{
    "id": "<rule id from input>",
    "when": <condition>,
    "then": {{ "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": "<REASON>", "freeze": true|false }},
    "stop": true|false
  }}
]

CONDITION SCHEMA:
- Leaf: {{"fact": "<keyword>", "op": "<op>", "value": <val>}}
  - Allowed ops: "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"
  - For "is_missing", set "value": null.
  - For "gt","gte","lt","lte", value MUST be an integer (never boolean or string).
  - For "in","not_in", value MUST be a JSON array.
  - For "contains_any", value MUST be a JSON array of strings.
  - Keep exact case, spacing, and Unicode/Bangla for double-quoted strings!
  - Respect exact boundaries: "X or more"/"at least X" -> "gte", "more than X" -> "gt", "X or less"/"no more than X"/"at most X" -> "lte", "less than X" -> "lt".
  - Respect typed values: "the number 1" -> 1, "the string \\"7000\\"" -> "7000", boolean true/false -> true/false.
- Group: {{"all": [...]}} | {{"any": [...]}} | {{"not": <condition>}}
  - "both ... and ..." -> "all", "either ... or ..." -> "any", "it is not the case that ..." -> "not".
  - Empty "all": {{"all": []}}, empty "any": {{"any": []}}.

OUTCOME CONVENTIONS:
- decision: "APPROVE" | "HOLD" | "DECLINE"
- reason: "ACCOUNT_TAKEOVER" | "MULE_ACTIVITY" | "SOCIAL_ENGINEERING_SCAM" | "CARD_TESTING" | "DORMANT_REACTIVATION" | "NONE"
- freeze: true ONLY if "freeze the account" is explicitly stated AND decision is "DECLINE"; otherwise false.
- stop: true if "don't check any further rules"; false if "keep checking the rest".

ALLOWED KEYWORDS:
- Event types (for event.type): {sorted(ALLOWED_EVENT_TYPES)}
- Event fields: {sorted(ALLOWED_EVENT_FIELDS)}
- Built-in facts: {sorted(ALLOWED_BUILTINS)}
- Features: {sorted(ALLOWED_FEATURES)}
If a rule mentions something NOT defined in the lists above (for example a risk score or an unlisted feature window), compile it to a descriptive unknown fact name (like "risk_score" or "f.out_count_5m") rather than guessing a different keyword.

FEW-SHOT EXAMPLES (Night 0):
Input rule:
{{"id": "R-ATO-02", "text": "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."}}
Output:
{{"id": "R-ATO-02", "when": {{"all": [{{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}, {{"fact": "counterparty.is_new", "op": "eq", "value": true}}, {{"any": [{{"fact": "event.amount", "op": "gte", "value": 50000}}, {{"fact": "f.out_count_10m", "op": "gte", "value": 1}}]}}]}}, "then": {{"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true}}, "stop": true}}

Input rule:
{{"id": "R-ATO-03", "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."}}
Output:
{{"id": "R-ATO-03", "when": {{"all": [{{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}}, {{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}]}}, "then": {{"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false}}, "stop": false}}
"""


def build_batch_prompt(rules: list[dict[str, Any]]) -> str:
    payload = [{"id": r["id"], "text": r["text"]} for r in rules]
    return (
        "Compile each rule in the following JSON array. "
        "Return ONLY the JSON array of compiled rules.\n\n"
        + json.dumps(payload, ensure_ascii=False)
    )
