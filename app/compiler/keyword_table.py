from __future__ import annotations

from app.core.builtins import BUILTIN_FACTS
from app.core.features import FEATURE_REGISTRY
from app.schemas.events import DECISIONS, RULE_REASONS

ALLOWED_OPS = frozenset(
    {
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
        "is_missing",
    }
)

ALLOWED_DECISIONS = DECISIONS
ALLOWED_REASONS = RULE_REASONS

ALLOWED_EVENT_TYPES = frozenset(
    {
        "LOGIN",
        "DEVICE_CHANGE",
        "SIM_SWAP",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
        "ANALYST_VERDICT",
    }
)

ALLOWED_EVENT_FIELDS = frozenset(
    {
        "event.type",
        "event.amount",
        "event.account_id",
        "event.customer.id",
        "event.customer.segment",
        "event.customer.age_band",
        "event.customer.account_age_days",
        "event.customer.last_active_days",
        "event.customer.avg_monthly_out",
        "event.customer.home_geo",
        "event.geo",
        "event.device_id",
        "event.rail",
        "event.memo",
        "event.counterparty.account_id",
        "event.counterparty.bank",
        "event.counterparty.name",
        "event.counterparty.first_seen",
        "event.agent_id",
        "event.card_id",
        "event.merchant.id",
        "event.merchant.category",
        "event.merchant.country",
        "event.entry_mode",
        "event.biller_category",
        "event.source",
        "event.source_country",
        "event.success",
        "event.old_device_id",
        "event.new_device_id",
        "event.method",
        "event.beneficiary.account_id",
        "event.beneficiary.bank",
        "event.beneficiary.name",
        "event.ref_seq",
        "event.verdict",
    }
)

ALLOWED_BUILTINS = BUILTIN_FACTS
ALLOWED_FEATURES = frozenset(FEATURE_REGISTRY.keys())
ALL_KNOWN_FACTS = ALLOWED_EVENT_FIELDS | ALLOWED_BUILTINS | ALLOWED_FEATURES

INT_FACTS = frozenset(
    {
        "event.amount",
        "event.customer.account_age_days",
        "event.customer.last_active_days",
        "event.customer.avg_monthly_out",
        "event.ref_seq",
        "account.balance",
        "txn.hour",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.first_seen_days",
        "counterparty.mins_since_beneficiary_add",
    }
    | {
        name
        for name, spec in FEATURE_REGISTRY.items()
        if spec.agg in {"count", "sum_amount", "max_amount", "distinct", "mins_since"}
    }
)

BOOL_FACTS = frozenset(
    {
        "event.success",
        "txn.geo_is_home",
        "counterparty.is_new",
        "counterparty.confirmed_fraud",
    }
)

STRING_FACTS = (
    (ALLOWED_EVENT_FIELDS - INT_FACTS - BOOL_FACTS)
    | {"f.last_memo", "f.last_out_memo", "f.last_reset_method", "f.new_device"}
)
