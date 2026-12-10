from __future__ import annotations

SESSION_CONTROL_TYPES = frozenset({"SESSION_START", "RULES_UPDATE", "SESSION_END"})
MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES
HISTORY_ONLY_TYPES = frozenset(
    {
        "LOGIN",
        "SIM_SWAP",
        "DEVICE_CHANGE",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "ANALYST_VERDICT",
    }
)
EVENT_TYPES = SESSION_CONTROL_TYPES | MONEY_TYPES | HISTORY_ONLY_TYPES

ENVELOPE_REQUIRED = ("session_id", "seq", "type", "ts", "received_at")

TYPE_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": (
        "customer",
        "account_id",
        "amount",
        "rail",
        "device_id",
        "geo",
        "counterparty",
    ),
}

CUSTOMER_REQUIRED = (
    "id",
    "segment",
    "age_band",
    "account_age_days",
    "last_active_days",
    "avg_monthly_out",
    "home_geo",
)

COUNTERPARTY_REQUIRED = ("account_id", "bank", "name")  # plus first_seen key (nullable)
BENEFICIARY_REQUIRED = ("account_id", "bank", "name")
MERCHANT_REQUIRED = ("id", "category", "country")
CONFIG_REQUIRED = (
    "night_start",
    "night_end",
    "hold_capacity_per_hour",
    "gap_timeout_ms",
    "accounts",
    "rules",
)

RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
SEGMENTS = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})
DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
RULE_REASONS = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)
