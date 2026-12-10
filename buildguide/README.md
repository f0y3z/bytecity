# NightWatch Rule Engine: Build Spec for Antigravity

You are building **NightWatch**, a real-time fraud-rule engine exposed as an HTTP service (Byte City AI Hackathon, Mission 01).
Score is **automated and hidden**: 100 marks across 9 dimensions, graded field by field against the expected responses. Correctness beats features.

## 0. Ground rules for the agent

1. **Authority order:** `docs/Night_Watch_Problem_Statement.md` and `docs/Night_Watch_Rule_Language.md` are the source of truth. This README is the build plan. If they conflict, the docs win. Put both files, plus `Night_Watch_Night_0.json`, in `docs/` and `tests/fixtures/` first.
2. **Do not invent fraud logic.** The rule text decides. Never add checks of your own.
3. Stack: Python 3.11+, FastAPI, uvicorn, httpx, pytest, pytest-asyncio. **Package management is `uv` only** (`pyproject.toml` + committed `uv.lock`). No `requirements.txt`, no pip, no poetry. Add deps with `uv add <pkg>`, dev deps with `uv add --dev pytest pytest-asyncio httpx`.
4. **One uvicorn worker, one process.** State is in memory. Never run multiple workers.
5. Secrets only from environment variables, one **individually named variable per API key** (`GEMINI_API_KEY_1`, `GEMINI_API_KEY_2`, ...; see section 14). Never commit keys. `.env` is git-ignored and docker-ignored; `.env.example` is committed with placeholder values.
6. All state is per `session_id`. Nothing is shared between nights.
7. Money and counts are Python `int`. Never float. Beware `bool` being a subclass of `int` (see section 6).
8. **Do not use pydantic body parameters on `/decide`**, because FastAPI would answer 422 on bad input. Read the raw body, validate by hand (section 7) and map to the exact error codes. Override all FastAPI exception handlers. Add a catch-all so an unexpected exception never returns a non-JSON 500.

## 1. Architecture

```
app/
  main.py                     FastAPI app factory, handlers, startup (key self-test, log replay)
  config.py                   env settings (keys, models, timeouts, TTL, log dir)
  api/
    routes_health.py          GET /health -> {"status":"ok"}  (instant, no I/O)
    routes_decide.py          POST /decide: raw body -> DecisionService
    errors.py                 ApiError(status, code) + handlers
  schemas/
    events.py                 event type tables, required fields, enums (plain dicts/dataclasses)
    validation.py             manual validator -> raises ApiError (section 7)
    rules.py                  CompiledRule, Condition, Outcome dataclasses
    responses.py              response builders (ACK, money decision, error)
  core/
    reorder.py                per-session reorder buffer + gap timeout (section 4)
    pipeline.py               money-event pipeline steps 1-7 (section 5)
    ledger.py                 balances, holds, capture/release
    hold_capacity.py          per Dhaka-hour counters
    engine.py                 rule evaluation (priority order, stop, ops)
    combine.py                combine matched rules -> decision/reasons (isolated, see 5.4)
    operators.py              strict-typed operators
    builtins.py               account.balance, txn.*, counterparty.*
    features.py               data-driven feature registry + evaluator (section 8)
    facts.py                  collects facts the enabled rules read
    explain.py                explanation string
    timeutil.py               parse ts, Dhaka hour, calendar-day diff
  compiler/
    keyword_table.py          whitelist: facts, features, ops, enums
    local_parser.py           deterministic parser for the 1.7 conventions
    gemini_client.py          async call, structured JSON output
    key_pool.py               per-(key, model) slots, cooldowns, buckets, breaker
    verifier.py               checks compiled rules against the text
    orchestrator.py           cache -> parser -> hedged LLM -> verify -> fallback
    prompt.py                 prompt + few-shot (Night 0 rules) + keyword table
    cache.py                  text-hash cache + in-flight dedup
  repositories/
    session_repo.py           dict[session_id, Session]; TTL purge after SESSION_END
    history_repo.py           processed events + per-key indexes
    response_repo.py          seq -> (payload_hash, response)
    event_log.py              append-only JSONL per session (crash recovery)
  services/
    decision_service.py       entrypoint: validate -> idempotency -> reorder -> process
    session_service.py        SESSION_START / RULES_UPDATE / SESSION_END handling
    compile_service.py        wraps orchestrator, applies failure policy
    verdict_service.py        ANALYST_VERDICT effects
tests/                        mirrors app/, plus fixtures/ and chaos/
```

Layering: `api -> services -> core/compiler -> repositories`. `core` has no FastAPI imports. Everything is unit-testable without HTTP.

## 2. Scoring map (every dimension has an owner module and tests)

| Dimension (marks) | Owner modules | Must-pass tests |
|---|---|---|
| Facts & features (18) | `features.py`, `builtins.py`, `facts.py` | one test per feature, window edges, current-event inclusion, missing -> null |
| Rule engine (14) | `local_parser`, `engine`, `operators`, `combine`, `compiler/*` | strict types, missing-fact semantics, priority/tie, stop, empty all/any, paraphrase variants |
| Concurrency (12) | `reorder.py`, per-session lock, `ledger.py` | 30 parallel debits on one account never overdraw |
| Out-of-order (12) | `reorder.py` | Night 0 wave [4,3], gap timeout, STALE_SEQ |
| Consequences/Taka (12) | whole pipeline incl. exact rules, freeze, hold capacity | follow official rules exactly = full marks |
| Ledger (10) | `ledger.py`, `verdict_service.py` | hold/capture/release, INTERNAL credit |
| Idempotency (9) | `response_repo.py`, `decision_service.py` | duplicate returns stored response, PAYLOAD_MISMATCH |
| Validation (7) | `validation.py` | one test per error code |
| Isolation (6) | `session_repo.py` | two interleaved sessions never leak state |

## 3. Event categories

| Group | Types | Response |
|---|---|---|
| Session control | SESSION_START, RULES_UPDATE, SESSION_END | `ACK` body (compile happens here) |
| Money in | SALARY_CREDIT, REMITTANCE_IN | credit, `APPROVE`, `["NONE"]`, `balance_after`, `explanation`, no rules |
| Money out | TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY | full pipeline (section 5) |
| History/other | LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD, ANALYST_VERDICT | exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |

All of the first three groups' processed events and the fourth group's events go into history, in seq order. ANALYST_VERDICT also has money effects (section 5.6).

Non-money ACK bodies carry no `facts`, `balance_after`, or `explanation` (see Night 0).

## 4. Delivery handling

### 4.1 Pipeline of one request (DecisionService)
1. Parse raw JSON -> `MALFORMED_JSON` (400).
2. Validate (section 7). An invalid event changes **no** state, is **not stored**, and does **not take its seq's turn**.
3. Session lookup: `UNKNOWN_SESSION` if no SESSION_START (except for SESSION_START itself).
4. Idempotency check by `(session, seq)`:
   - processed before, same payload hash -> return the **stored response** unchanged (even if rules changed since);
   - processed before, different payload -> 409 `PAYLOAD_MISMATCH`;
   - currently waiting in the buffer with the same payload -> await the same future, do not process twice;
   - seq already given up (gap timeout) -> 409 `STALE_SEQ`.
5. Insert into the reorder buffer; await its result future.

Payload hash: SHA-256 of canonical JSON (sorted keys) of the whole body.

### 4.2 Reorder buffer (per session)
- `next_seq` starts at 1. SESSION_START (seq 1) arrives alone and is processed immediately.
- An event with `seq == next_seq` is processed now, then drain every contiguous buffered seq.
- An event with `seq > next_seq` waits. Start one timer per gap: **gap_timeout_ms from config** (1500). When it fires and the missing seq has not arrived, **give up that seq**: mark it given-up, advance, drain.
- A late copy of a given-up seq -> 409 `STALE_SEQ`. It must have no effect.
- Total wait per request must stay well under the 8 s HTTP limit. Use a hard ceiling of about 6.5 s per request, answering whatever the engine produced.
- Processing is strictly in seq order inside one async lock per session. Never process two events of the same session in parallel.
- Several sessions run concurrently (asyncio). A slow Gemini compile in one session must not block another session.
- Out-of-order events respond only after they are **processed**, so the response of seq 4 in Night 0 returns after seq 3 is processed.

### 4.3 Session lifecycle
- SESSION_START: create the session (config, accounts with opening balances), compile `config.rules`, ACK. If compile fails: 422 `COMPILATION_FAILED`; the night still exists with no rules (default decision for every event reaching the engine). The 422 still takes its seq's turn, and a duplicate gets the same 422.
- RULES_UPDATE: compile the full new ruleset. On success, replace the live ruleset. On failure: 422 and the previous ruleset stays.
- SESSION_END: ACK and mark the session ended. **Do not delete state immediately**: late duplicates still need stored responses. Purge after a TTL (default 30 min) via a background task.

## 5. Money pipeline (money events only, fixed order)

State per session: `balance[account]`, `holds[seq] = {account, amount, counterparty_internal?, open}`, `frozen` set, `fraud_payees` set, `hold_used[dhaka_hour_key]`.

1. **Money in** (SALARY_CREDIT, REMITTANCE_IN): credit, `APPROVE`, `["NONE"]`, `matched_rules []`, `actions []`. Credited even if frozen.
2. **Frozen**: money-out from a frozen account -> `DECLINE`, `["ACCOUNT_FROZEN"]`, `matched_rules []`, `actions []`.
3. **Funds**: available balance < amount -> `DECLINE`, `["INSUFFICIENT_FUNDS"]`, `matched_rules []`, `actions []`.
4. **Rule engine** (section 6). Returns decision, reason_codes, matched_rules, facts.
5. **Hold capacity**: final decision HOLD and `hold_used[hour of ts, Dhaka] >= hold_capacity_per_hour` -> decision `APPROVE`, `reason_codes ["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` unchanged. Only a *final* HOLD increments the counter. Capacity never returns, not even when an analyst resolves a hold.
6. **Freeze**: final decision DECLINE and any matched DECLINE rule has `freeze: true` -> `actions=[{"type":"FREEZE","account_id":...}]` and the account is frozen for the rest of the night. Otherwise `actions=[]`.
7. **Apply and store**: APPROVE debits; HOLD reserves (lowers available balance); DECLINE changes nothing. An approved INTERNAL transfer credits the receiving A- account immediately. Set `balance_after` (available balance after this event, including for declines), build `explanation`, store the response under its seq.

Declines from steps 2 and 3 are still stored and still go into history.

### 5.4 Combining matched rules (isolate in `combine.py`)
Evaluate enabled rules by `priority` ascending, ties by `id` in Unicode code-point order. A matching rule with `stop=true` ends evaluation; a non-matching stop rule has no effect. If none matched, use the ruleset `default` (decision plus reason; `reason_codes=[default.reason]`).

**The documents do not state how multiple matched rules combine.** Night 0 only shows the single-match case (HOLD + `["ACCOUNT_TAKEOVER"]` + `matched_rules ["R-ATO-03"]`). Implement this default, behind one function with unit tests, so it is a one-line change:
- `matched_rules` = ids of matched rules in evaluation order;
- final `decision` = decision of the **last** matched rule;
- `reason_codes` = reasons of matched rules in evaluation order, de-duplicated, with `NONE` removed; if empty, `["NONE"]`.

### 5.5 Hold capacity hour
Hour bucket = the Dhaka clock hour of the **held event's ts** (`YYYY-MM-DD HH`). ts is already `+06:00`.

### 5.6 ANALYST_VERDICT (`ref_seq`, `verdict`)
- Stored decision for `ref_seq` was HOLD and still open: `FRAUD` releases the reserved amount to the sender; `LEGIT` captures it (final debit) and, on an INTERNAL transfer, credits the receiver. The hold is then closed.
- Every other case (not a HOLD, already resolved, never processed, given up, future seq, non-money event): no money effect.
- A FRAUD verdict on a **TRANSFER** (whatever was decided on it, even if it was approved) adds its `counterparty.account_id` to `fraud_payees`. From then on `counterparty.confirmed_fraud` is true for every later transfer to that payee. Repeats change nothing more.
- Response is the plain ACK.

## 6. Rule engine semantics (read Rule Language 1.1-1.5 fully)

Compiled rule: `{id, when, then:{decision, reason, freeze}, stop}`; condition is `{fact, op, value}` or `{all:[..]}`, `{any:[..]}`, `{not:c}`. Every condition is exactly true/false; nothing raises.

Operator rules:
- Every operator except `is_missing`: **false** if the fact is missing, null, or of a type the operator/value does not accept. This includes `neq` and `not_in`. A surrounding `not` turns that false into true.
- `eq`/`neq`: same JSON type required; strings exact (case-sensitive, no trim).
- `gt/gte/lt/lte`: both ints; **bool is not a number**: use `type(x) is int`.
- `in`/`not_in`: array; an element of a different type never equals the fact. Empty array: `in` false, `not_in` true (but still false if the fact is missing).
- `contains_any`: fact must be a string; NFC-normalize and lower-case both sides; substring test; empty array false; an empty-string element matches any present string.
- `is_missing`: true if missing or null; value ignored.
- Empty `all` is true; empty `any` is false.
- Fact kinds: `event.<dotted path>` (absent or null -> missing; `""` is present; arrays not addressable), built-in facts, `f.<name>` features. **Anything else is missing.**
- Rules mentioning something the keyword table does not define read a missing fact. Never compute it yourself.
- Disabled rules are skipped completely.

### Facts in the response
For every response that reached the rule engine, `facts` holds the value of **every built-in fact and every feature read by any enabled rule of the live ruleset** (not only matched rules, and even when an earlier stop rule matched), computed for this event; `null` if missing. Do not echo `event.*`, disabled rules' facts, or features no rule reads. Night 0 seq 6 shows the format:

```json
"facts": {"f.mins_since_sim_swap": 15, "counterparty.is_new": true, "f.out_count_10m": 0, "f.failed_logins_45m": 2}
```

Unknown names are not graded: emit `null`.

### Built-in facts (money-out events unless stated)
- `account.balance`: available balance just **before** this event.
- `txn.hour`: Dhaka hour 0-23 of ts.
- `txn.geo_is_home`: `geo == customer.home_geo`; missing when the event has no geo.
- `txn.amount_pct_of_monthly_avg`: `amount*100 // max(1, avg_monthly_out)`.
- `counterparty.is_new`: `first_seen is null`. TRANSFER only; missing on others.
- `counterparty.first_seen_days`: calendar days (Dhaka dates) between ts date and `first_seen`; missing if null. TRANSFER only.
- `counterparty.confirmed_fraud`: payee in `fraud_payees`. TRANSFER only.
- `counterparty.mins_since_beneficiary_add`: whole minutes from the latest earlier BENEFICIARY_ADD of this customer whose `beneficiary.account_id == counterparty.account_id`; missing if never. TRANSFER only.

## 7. Validation (7 marks): exact order and codes

Check in this order and return the **first** problem (each test event has exactly one):

1. Body not valid JSON or not an object -> 400 `MALFORMED_JSON`
2. `type` absent/null -> 400 `MISSING_FIELD`; not an event type -> 400 `UNKNOWN_TYPE`
3. Required field absent **or null** -> 400 `MISSING_FIELD` (envelope: `session_id, seq, type, ts, received_at`; plus the type's fields from Problem Statement 7.3; `memo` is optional and may be absent/null; `counterparty.first_seen` key is required but may be null)
4. Wrong type or impossible value -> 400 `INVALID_FIELD`: amount not a positive integer (bool and floats like `10.0` are invalid), unknown rail/segment/age_band/entry_mode/verdict, malformed timestamp (must match `YYYY-MM-DDTHH:MM:SS+06:00`), `seq` not a positive integer, etc.
5. Session unknown -> 400 `UNKNOWN_SESSION`
6. Money event `account_id`, or INTERNAL `counterparty.account_id`, not in `config.accounts` -> 400 `UNKNOWN_ACCOUNT`
7. Idempotency: 409 `PAYLOAD_MISMATCH`, 409 `STALE_SEQ`

Unknown extra fields are ignored. Responses are `{"error": CODE}`.

## 8. Features (18 marks): data-driven registry

Implement features from **one declarative table** (`features.py`), not 60 hand-written functions. Each entry: `name, types, key, window_min | None, include_current, agg, filter`.

Computation rules (Rule Language 1.6):
- **History** = every valid, non-duplicate event already processed this night, in seq order, whatever decision it got (declined/insufficient-funds included). Given-up, invalid and duplicate events are not in it. It includes events from before a RULES_UPDATE. Decisions already made never change.
- A past event counts only if its **key value equals** the current event's key value. If the current event has no value for the key, the feature is **missing** (null). A past event lacking the key never counts.
- Window: past event `ts` in `[t - W minutes, t]`, both ends included, `t` = current ts. "Minutes since" = whole minutes, rounded down, from the latest earlier matching event.
- `include_current`: when true the current event also counts **if it qualifies** (right type, has key, passes filter).
- Empty result: counts/sums/distinct -> 0; max/last/mins_since -> missing (null).
- Keys: account = `account_id`; customer = `customer.id`; card = `card_id`; device = `device_id`; payee = `counterparty.account_id`.
- Index history per `(event type, key kind, key value)` so windows do not scan the whole night.
- Only compute for events that reach the engine (money-out events that pass steps 2-3).

Windowed families use `{N}` with only the listed windows; any other window is **missing** (null).

| Feature | Aggregate | Types | Key | Window | Current | Notes |
|---|---|---|---|---|---|---|
| `f.agents_90m` | distinct `agent_id` | MFS_CASHOUT | account | 90 | yes | |
| `f.bills_20m` | count | BILL_PAY | account | 20 | no | |
| `f.card_30m` | count | CARD_TXN | card | 30 | no | |
| `f.card_cnt_5m` | count | CARD_TXN | card | 5 | no | |
| `f.card_count_10m` | count | CARD_TXN | card | 10 | no | |
| `f.card_txn_15m` | count | CARD_TXN | card | 15 | no | |
| `f.card_max_120m` | max amount | CARD_TXN | card | 120 | yes | missing if none |
| `f.card_max_30m` | max amount | CARD_TXN | card | 30 | no | missing if none |
| `f.cash_count_60m` | count | MFS_CASHOUT | customer | 60 | no | |
| `f.cash_max_45m` | max amount | MFS_CASHOUT | account | 45 | no | missing if none |
| `f.cashouts_10m` | count | MFS_CASHOUT | account | 10 | no | |
| `f.cp_senders_30m` | distinct `event.account_id` | TRANSFER | payee | 30 | yes | |
| `f.cust_amt_60m` | sum amount | TRANSFER, LOGIN | customer | 60 | no | skip events without amount |
| `f.dev_big_60m` | count | TRANSFER, MFS_CASHOUT | device | 60 | no | amount >= 10000 |
| `f.dev_fail_30m` | count | LOGIN | device | 30 | no | success == false |
| `f.dev_people_60m` | distinct `customer.id` | LOGIN, TRANSFER | device | 60 | no | |
| `f.devices_60m` | distinct `device_id` | LOGIN | customer | 60 | no | |
| `f.failed_25m` | count | LOGIN | customer | 25 | no | success == false |
| `f.failed_logins_{N}m` | count | LOGIN | customer | N in 20,30,45,60 | no | success == false |
| `f.last_memo` | memo of latest | TRANSFER | account | none | n/a | missing if none or no memo |
| `f.last_out_memo` | memo of latest | TRANSFER, MFS_CASHOUT | account | none | n/a | same |
| `f.last_reset_method` | `method` of latest | PASSWORD_RESET | customer | none | n/a | |
| `f.mins_since_device_change` | minutes since latest | DEVICE_CHANGE | customer | none | n/a | |
| `f.mins_since_fail` | minutes since latest | LOGIN success==false | customer | none | n/a | |
| `f.mins_since_login` | minutes since latest | LOGIN success==true | customer | none | n/a | |
| `f.mins_since_out` | minutes since latest | TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY | account | none | n/a | |
| `f.mins_since_reset` | minutes since latest | PASSWORD_RESET | customer | none | n/a | |
| `f.mins_since_sim_swap` | minutes since latest | SIM_SWAP | customer | none | n/a | |
| `f.new_device` | `new_device_id` of latest | DEVICE_CHANGE | customer | none | n/a | |
| `f.out_cnt_60m` | count | the 4 out types | account | 60 | no | |
| `f.out_count_{N}m` | count | the 4 out types | account | N in 10,15,20,25,30 | no | |
| `f.out_new_sum_90m` | sum amount | TRANSFER | account | 90 | no | only `first_seen` missing/null |
| `f.out_sum_30m_inc` | sum amount | the 4 out types | account | 30 | yes | |
| `f.out_sum_{N}m` | sum amount | the 4 out types | account | N in 15,30,60,90 | no | |
| `f.payers_60m` | distinct `event.account_id` | TRANSFER | payee | 60 | no | |
| `f.senders_15m` | distinct `event.account_id` | TRANSFER | payee | 15 | yes | |
| `f.senders_to_cp_60m` | distinct `event.account_id` | TRANSFER | payee | 60 | yes | |
| `f.small_card_10m` | count | CARD_TXN | card | 10 | no | amount <= 100 |
| `f.tr_max_60m` | max amount | TRANSFER | account | 60 | no | missing if none |

"The 4 out types" = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY. "Distinct" counts values of different types as different. **Re-read the keyword table in Rule Language section 2 and verify every row above against it before finishing**; the doc is authoritative.

Worked check from Night 0 (must be a test): the TRANSFER at seq 6 (ts 23:20) sees `f.failed_logins_45m = 2` because the failed logins at 22:40 and 23:03 are both inside `[22:35, 23:20]`, which requires seq 3 to be in history. seq 3 arrived after seq 4 and was reordered, and it also predates the RULES_UPDATE at seq 5. `f.mins_since_sim_swap = 15` (SIM swap at 23:05).

## 9. LLM compile layer (section: rules are spoken English)

Goal: turn each rule `text` into a compiled rule exactly, within the **8 s request limit** (compile counts against it). Use a hard compile deadline of about 5 s per ruleset.

```
text -> L0 cache (sha256 of text; in-flight dedup)
     -> local_parser (ms; strict patterns for the 1.7 conventions)
         full parse and verified -> accept, skip the LLM
     -> Gemini primary (structured JSON, temperature 0, ~3 s)
         no answer by ~2 s or 429/5xx -> hedge on a DIFFERENT key/model
     -> verifier -> accept
     -> else local_parser result, else degraded (never-matching) rule
```

- **Batch per ruleset**: one Gemini call returns an array for all uncached rules; parse and verify each rule independently so one bad rule does not discard the batch.
- **Key pool** (every environment variable matching `GEMINI_API_KEY_<n>` with a non-empty value becomes one key, labelled by its variable name in logs, e.g. `GEMINI_API_KEY_2`; ideally each key from a separate Google Cloud project since quotas are per project): each `(key, model)` is a slot with state `healthy|cooling|dead`, cooldown, a local token bucket slightly below the real limit, in-flight cap and an error window. Pick the healthy slot with the most free tokens. 429 -> cooldown (`Retry-After`, else 20-60 s) and reroute immediately. Daily-quota 429 or 401/403 -> mark dead. 5xx/timeout -> count towards a circuit breaker (3 failures in 30 s -> skip Gemini for 60 s). All slots unavailable -> parser only, no waiting. Models from env: `GEMINI_MODEL_PRIMARY` and `GEMINI_MODEL_FALLBACK` (defaults `gemini-2.5-flash` and `gemini-2.5-flash-lite`; confirm the names are available to your keys). Timeouts also come from env (section 14).
- Startup: background self-test of each key. `/health` must never wait on it.
- **Verifier** (every compiled rule must pass before use): schema is whitelisted facts/ops/enums with correct value types per operator; every number in the text appears in the compiled values; every double-quoted string appears exactly (case, spacing, Bangla); boundary words match operators (`at least`/`X or more` = gte, `more than` = gt, `X or less`/`no more than` = lte, `less than` = lt); outcome words match (decision, reason, `freeze` only if "freeze the account" is said, `stop` always set: "don't check any further rules" = true, "keep checking the rest" = false). If a high-confidence parser result and the LLM disagree, trust the parser.
- Phrase mapping per Rule Language 1.7: "is one of" -> in, "is none of" -> not_in, "contains any of these, ignoring case" -> contains_any, "is missing or null" -> is_missing, "is not equal to"/"is something other than" -> neq, "it is not the case that ..." -> not over the whole group, "both ... and" -> all, "either ... or" -> any, "approve/hold/decline it", "with no fraud reason" -> NONE.
- Something the keyword table does not define (risk score, a window not listed) -> compile to a fact name the engine reads as **missing**, never an error and never a guess.
- **Failure policy**: prefer a degraded never-matching rule (logged loudly) over 422 so the event still ACKs and the other rules keep working. Return 422 `COMPILATION_FAILED` only when nothing at all is usable.
- Prompt: include the keyword table, the 1.7 conventions, and Night 0's four rule texts (with their compiled JSON from Rule Language 1.7) as few-shot examples.
- Never put API keys in logs.

## 10. Persistence and recovery

State is dicts. Add `repositories/event_log.py`: append one JSON line per accepted event (including its stored response and, for rule events, the **compiled** JSON rules, so replay never calls Gemini). On startup replay `logs/<session>.jsonl` to rebuild sessions. Logging must not block the event loop for long (write via a small queue). Choose hosting that does not sleep during the 48 h evaluation window.

## 11. Tests (pytest + pytest-asyncio + httpx.AsyncClient with ASGI transport)

- `tests/fixtures/night0.json`: **replayer** that sends deliveries in `waves` order (wave `ooo` order `[4,3]` sent concurrently, staggered about 50 ms) and diffs every graded field against the expected body: status, decision, reason_codes, matched_rules, actions, balance_after, each key in facts. `explanation` is not graded. Must pass fully before anything else.
- Fake Gemini client: injectable delay, 429, 5xx, garbage JSON, wrong-but-valid JSON (verifier must reject), timeout. Verify hedging, key cooldown, breaker, cache and in-flight dedup.
- Parser tests: all Night 0 texts plus paraphrase variants (outcome first/last, "either ... or", lists, boundary words, empty lists, quoted Bangla strings).
- Engine tests: strict types, `1` vs `true`, missing leaf under `not`, empty `all/any`, contains_any NFC/lower-case, priority tie by code point, stop semantics, disabled rule.
- Feature tests: every row of the section 8 table, window start and end inclusion, current-event rule, missing key, empty result.
- Pipeline tests: frozen, insufficient funds, hold capacity per Dhaka hour, freeze action, capacity not returned after a verdict, INTERNAL transfer credit (approved immediately, held only on LEGIT), verdict cases, `confirmed_fraud`.
- Reorder/idempotency tests: shuffled arrival, gap timeout, STALE_SEQ, duplicate while waiting, duplicate after rules changed, PAYLOAD_MISMATCH, invalid event not consuming its seq, 422 consuming its seq.
- Concurrency test: 30 simultaneous debits on one account with a balance for only some; the sum of approved debits never exceeds the balance.
- Isolation test: two sessions interleaved with the same account ids.
- Validation tests: one per error code and each field-type case.
- Chaos test: random shuffle, duplicates, drops of random seqs, bursts across several sessions.
- Contract test: `/health` returns 200 `{"status":"ok"}`; no code path returns 422 except compile failure on SESSION_START/RULES_UPDATE; no non-JSON response.

## 12. Build order (about 2 hours total: deploy a working core first)

**Phase 1 (target 60 min): correct core without Gemini.** uv project, Dockerfile + compose, repo skeleton, schemas/validation, session repo, reorder buffer + idempotency, ledger/pipeline, engine/operators/features, local parser, Night 0 replayer green. **Deploy this version immediately.**
**Phase 2 (about 40 min): Gemini layer.** cache, key pool, client, verifier, orchestrator, fake-client tests. Redeploy.
**Phase 3 (remaining): hardening.** JSONL recovery, chaos tests, load test (30-request bursts, several nights), README run instructions. Final redeploy before submissions lock at 22:00; no commits after that.

## 13. Definition of done

- Night 0 replay passes every graded field.
- All tests green; chaos test shows no crash and no 5xx.
- `GET /health` instant; one worker; keys only from env; public HTTPS URL live.
- Every section 8 row re-verified against the keyword table.
- The open assumption in 5.4 is documented in the code and easy to change.

## 14. Configuration, Docker and AWS

### 14.1 Files at the repository root
The `.env` file lives **in the same directory as the `Dockerfile` and `docker-compose.yml`**.

```
.
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── .gitignore
├── .env            # real secrets: git-ignored AND docker-ignored, created by hand on each machine
├── .env.example    # committed, placeholders only
├── pyproject.toml
├── uv.lock         # committed
├── app/
├── tests/
└── docs/
```

### 14.2 `.env.example` (commit this; copy to `.env` and fill in)
Each API key has its own clearly named variable. `config.py` reads every non-empty `GEMINI_API_KEY_<n>`; blank ones are ignored, and more can be added by incrementing the number.

```dotenv
# ---- Gemini API keys (one per Google account / Cloud project) ----
GEMINI_API_KEY_1=replace-with-key-from-account-1
GEMINI_API_KEY_2=replace-with-key-from-account-2
GEMINI_API_KEY_3=
GEMINI_API_KEY_4=

# ---- Models ----
GEMINI_MODEL_PRIMARY=gemini-2.5-flash
GEMINI_MODEL_FALLBACK=gemini-2.5-flash-lite

# ---- Compile layer timing (seconds) ----
GEMINI_TIMEOUT_SECONDS=3
GEMINI_HEDGE_AFTER_SECONDS=2
COMPILE_DEADLINE_SECONDS=5

# ---- Key pool behaviour ----
KEY_COOLDOWN_SECONDS=30
KEY_MAX_INFLIGHT=4
BREAKER_FAILURES=3
BREAKER_WINDOW_SECONDS=30
BREAKER_OPEN_SECONDS=60

# ---- Service ----
SESSION_TTL_MINUTES=30
EVENT_LOG_DIR=/app/logs
LOG_LEVEL=info
```

`config.py` must have safe defaults for everything except the keys, and the service must still start (parser-only mode) if **no** key is set. Never log key values; log only the variable name.

### 14.3 `.gitignore` (must include)
```gitignore
.env
.env.*
!.env.example
.venv/
__pycache__/
.pytest_cache/
logs/
```

### 14.4 `.dockerignore` (must include)
```dockerignore
.env
.env.*
!.env.example
.git
.venv
__pycache__
.pytest_cache
logs
tests
docs
```
The `.env` file is **never copied into the image**. It is injected at runtime through compose `env_file`.

### 14.5 `Dockerfile` (uv)
```dockerfile
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"

# ONE worker: state is in memory
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
```

### 14.6 `docker-compose.yml`
```yaml
services:
  nightwatch:
    build: .
    env_file: .env
    ports:
      - "8000:8000"
    volumes:
      - ./logs:/app/logs
    restart: unless-stopped
```

### 14.7 Local run
```bash
uv sync                                   # create .venv from uv.lock
cp .env.example .env                      # then fill in the keys
uv run --env-file .env uvicorn app.main:app --port 8000 --workers 1
uv run pytest -q
docker compose up --build                 # same thing, containerised
```

### 14.8 Deploy on AWS (single always-on instance)
Do **not** use Lambda or any scale-to-zero service: state lives in memory and the service must stay up until 12 Dec 22:00.

1. **EC2**: Amazon Linux 2023, `t3.small` (or `t3.micro`), with an **Elastic IP**. Security group: 80/443 open to the world, 22 only from your IP.
2. Install Docker and the compose plugin, enable on boot: `sudo systemctl enable --now docker`.
3. `git clone` the repo, then create `.env` **on the instance** next to the `Dockerfile` (`nano .env` or `scp`). Never commit it.
4. `docker compose up -d --build`. `restart: unless-stopped` brings the container back after a crash or reboot.
5. **Public HTTPS is required** (the grader calls an HTTPS base URL). Pick one:
   - **CloudFront in front of the instance**: origin = the EC2 public DNS over HTTP on port 8000 (open that port to CloudFront), caching disabled, all HTTP methods allowed (POST), all headers and the body forwarded. This gives `https://xxxx.cloudfront.net` with no domain needed.
   - **Own domain + Caddy** container as a reverse proxy to `nightwatch:8000` (automatic Let's Encrypt certificate).
6. Verify from outside: `curl https://<base-url>/health` returns `{"status":"ok"}`.
7. Keep the instance running through the whole evaluation window. Run `docker compose logs -f` to watch compile and key-pool logs.

Because rules are compiled with Gemini and the persistent JSONL log stores the compiled JSON, a container restart can rebuild sessions without calling Gemini again (section 10).
