from __future__ import annotations

from typing import Any

from app.core.builtins import BUILTIN_FACTS, eval_builtin_fact
from app.core.features import FEATURE_REGISTRY, eval_feature
from app.core.ledger import Ledger
from app.core.timeutil import parse_ts
from app.repositories.history_repo import HistoryRepo


def _cust(cid: str = "C-1", avg: int = 30000, home_geo: str = "Dhaka") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 2,
        "avg_monthly_out": avg,
        "home_geo": home_geo,
    }


def _add(history: HistoryRepo, seq: int, ts_str: str, ev: dict[str, Any]) -> None:
    ev_copy = {"seq": seq, "ts": ts_str, **ev}
    history.add(seq, parse_ts(ts_str), ev_copy)


def test_all_builtin_facts() -> None:
    ledger = Ledger(balances={"A-1": 25000}, fraud_payees={"X-FRAUD"})
    history = HistoryRepo()
    _add(
        history,
        1,
        "2026-12-10T22:10:00+06:00",
        {
            "type": "BENEFICIARY_ADD",
            "customer": _cust("C-1"),
            "beneficiary": {"account_id": "X-1", "bank": "B", "name": "N"},
        },
    )

    transfer = {
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:25:45+06:00",
        "customer": _cust("C-1", avg=0, home_geo="Dhaka"),
        "account_id": "A-1",
        "amount": 5000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Sylhet",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-08"},
    }
    ts = parse_ts(transfer["ts"])

    assert eval_builtin_fact("account.balance", transfer, ts, ledger, history) == 25000
    assert eval_builtin_fact("txn.hour", transfer, ts, ledger, history) == 22
    assert eval_builtin_fact("txn.geo_is_home", transfer, ts, ledger, history) is False
    # avg_monthly_out=0 -> max(1, 0)=1 -> 5000*100//1
    assert eval_builtin_fact("txn.amount_pct_of_monthly_avg", transfer, ts, ledger, history) == 500000
    assert eval_builtin_fact("counterparty.is_new", transfer, ts, ledger, history) is False
    assert eval_builtin_fact("counterparty.first_seen_days", transfer, ts, ledger, history) == 2
    assert eval_builtin_fact("counterparty.confirmed_fraud", transfer, ts, ledger, history) is False
    assert eval_builtin_fact("counterparty.mins_since_beneficiary_add", transfer, ts, ledger, history) == 15

    # Fraud payee + null first_seen
    transfer_fraud = {
        **transfer,
        "counterparty": {"account_id": "X-FRAUD", "bank": "B", "name": "N", "first_seen": None},
    }
    assert eval_builtin_fact("counterparty.confirmed_fraud", transfer_fraud, ts, ledger, history) is True
    assert eval_builtin_fact("counterparty.is_new", transfer_fraud, ts, ledger, history) is True
    assert eval_builtin_fact("counterparty.first_seen_days", transfer_fraud, ts, ledger, history) is None
    assert eval_builtin_fact("counterparty.mins_since_beneficiary_add", transfer_fraud, ts, ledger, history) is None

    # Non-transfer money-out lacks counterparty facts and geo on BILL_PAY
    bill = {
        "seq": 3,
        "type": "BILL_PAY",
        "ts": "2026-12-10T22:25:45+06:00",
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 1000,
        "biller_category": "ELECTRICITY",
    }
    assert eval_builtin_fact("txn.geo_is_home", bill, ts, ledger, history) is None
    assert eval_builtin_fact("counterparty.is_new", bill, ts, ledger, history) is None
    assert len(BUILTIN_FACTS) == 8


def test_every_feature_in_registry_and_window_edges() -> None:
    history = HistoryRepo()
    # Earlier events across types
    _add(history, 1, "2026-12-10T20:00:00+06:00", {"type": "SIM_SWAP", "customer": _cust("C-1")})
    _add(
        history,
        2,
        "2026-12-10T20:10:00+06:00",
        {"type": "DEVICE_CHANGE", "customer": _cust("C-1"), "old_device_id": "D-0", "new_device_id": "D-2"},
    )
    _add(
        history,
        3,
        "2026-12-10T20:20:00+06:00",
        {"type": "PASSWORD_RESET", "customer": _cust("C-1"), "device_id": "D-2", "method": "CALL_CENTER"},
    )
    # Logins: one success, two fails (one on exact 30m start boundary, one inside)
    _add(
        history,
        4,
        "2026-12-10T21:00:00+06:00",
        {"type": "LOGIN", "customer": _cust("C-1"), "device_id": "D-1", "geo": "Dhaka", "success": False},
    )
    _add(
        history,
        5,
        "2026-12-10T21:15:00+06:00",
        {"type": "LOGIN", "customer": _cust("C-1"), "device_id": "D-2", "geo": "Dhaka", "success": True},
    )
    _add(
        history,
        6,
        "2026-12-10T21:20:00+06:00",
        {"type": "LOGIN", "customer": _cust("C-2"), "device_id": "D-1", "geo": "Dhaka", "success": False},
    )
    # Outgoing events
    _add(
        history,
        7,
        "2026-12-10T20:30:00+06:00",
        {
            "type": "TRANSFER",
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 12000,
            "device_id": "D-1",
            "counterparty": {"account_id": "X-1", "first_seen": None},
            "memo": "first memo",
        },
    )
    _add(
        history,
        8,
        "2026-12-10T21:10:00+06:00",
        {
            "type": "TRANSFER",
            "customer": _cust("C-2"),
            "account_id": "A-2",
            "amount": 5000,
            "device_id": "D-1",
            "counterparty": {"account_id": "X-1", "first_seen": "2026-12-01"},
        },
    )
    _add(
        history,
        9,
        "2026-12-10T21:15:00+06:00",
        {
            "type": "MFS_CASHOUT",
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 3000,
            "agent_id": "AG-1",
            "geo": "Dhaka",
            "memo": "cash memo",
        },
    )
    _add(
        history,
        10,
        "2026-12-10T21:20:00+06:00",
        {
            "type": "BILL_PAY",
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 1500,
            "biller_category": "GAS",
        },
    )
    _add(
        history,
        11,
        "2026-12-10T21:25:00+06:00",
        {
            "type": "CARD_TXN",
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 80,
            "card_id": "CARD-1",
            "entry_mode": "ONLINE",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        },
    )
    _add(
        history,
        12,
        "2026-12-10T21:26:00+06:00",
        {
            "type": "CARD_TXN",
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 500,
            "card_id": "CARD-1",
            "entry_mode": "POS",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        },
    )

    now_ts = parse_ts("2026-12-10T21:30:00+06:00")

    # Current TRANSFER event on A-1 / C-1 / D-1 / X-1
    cur_tr = {
        "seq": 13,
        "type": "TRANSFER",
        "ts": "2026-12-10T21:30:00+06:00",
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 2000,
        "device_id": "D-1",
        "counterparty": {"account_id": "X-1", "first_seen": None},
    }

    assert eval_feature("f.bills_20m", cur_tr, now_ts, history) == 1
    assert eval_feature("f.cash_count_60m", cur_tr, now_ts, history) == 1
    assert eval_feature("f.cash_max_45m", cur_tr, now_ts, history) == 3000
    assert eval_feature("f.cashouts_10m", cur_tr, now_ts, history) == 0
    assert eval_feature("f.cp_senders_30m", cur_tr, now_ts, history) == 2  # A-2 + current A-1
    assert eval_feature("f.cust_amt_60m", cur_tr, now_ts, history) == 12000  # seq 7 (60m edge) + skips LOGIN seq 4,5
    assert eval_feature("f.dev_big_60m", cur_tr, now_ts, history) == 1  # seq 7 (12000)
    assert eval_feature("f.dev_fail_30m", cur_tr, now_ts, history) == 2  # seq 4 (30m edge) & seq 6
    assert eval_feature("f.dev_people_60m", cur_tr, now_ts, history) == 2  # C-1, C-2
    assert eval_feature("f.devices_60m", cur_tr, now_ts, history) == 2  # D-1, D-2
    assert eval_feature("f.failed_25m", cur_tr, now_ts, history) == 0  # seq 4 was 30m ago
    assert eval_feature("f.failed_logins_20m", cur_tr, now_ts, history) == 0
    assert eval_feature("f.failed_logins_30m", cur_tr, now_ts, history) == 1  # seq 4 exact 30m boundary
    assert eval_feature("f.failed_logins_45m", cur_tr, now_ts, history) == 1
    assert eval_feature("f.failed_logins_60m", cur_tr, now_ts, history) == 1
    assert eval_feature("f.last_memo", cur_tr, now_ts, history) == "first memo"
    assert eval_feature("f.last_out_memo", cur_tr, now_ts, history) == "cash memo"
    assert eval_feature("f.last_reset_method", cur_tr, now_ts, history) == "CALL_CENTER"
    assert eval_feature("f.mins_since_device_change", cur_tr, now_ts, history) == 80
    assert eval_feature("f.mins_since_fail", cur_tr, now_ts, history) == 30
    assert eval_feature("f.mins_since_login", cur_tr, now_ts, history) == 15
    assert eval_feature("f.mins_since_out", cur_tr, now_ts, history) == 4
    assert eval_feature("f.mins_since_reset", cur_tr, now_ts, history) == 70
    assert eval_feature("f.mins_since_sim_swap", cur_tr, now_ts, history) == 90
    assert eval_feature("f.new_device", cur_tr, now_ts, history) == "D-2"
    assert eval_feature("f.out_cnt_60m", cur_tr, now_ts, history) == 5  # seq 7, 9, 10, 11, 12
    assert eval_feature("f.out_count_10m", cur_tr, now_ts, history) == 3  # seq 10, 11, 12
    assert eval_feature("f.out_count_15m", cur_tr, now_ts, history) == 4  # seq 9, 10, 11, 12
    assert eval_feature("f.out_count_20m", cur_tr, now_ts, history) == 4
    assert eval_feature("f.out_count_25m", cur_tr, now_ts, history) == 4
    assert eval_feature("f.out_count_30m", cur_tr, now_ts, history) == 4
    assert eval_feature("f.out_new_sum_90m", cur_tr, now_ts, history) == 12000
    assert eval_feature("f.out_sum_15m", cur_tr, now_ts, history) == 3000 + 1500 + 80 + 500
    assert eval_feature("f.out_sum_30m", cur_tr, now_ts, history) == 3000 + 1500 + 80 + 500
    assert eval_feature("f.out_sum_30m_inc", cur_tr, now_ts, history) == 3000 + 1500 + 80 + 500 + 2000
    assert eval_feature("f.out_sum_60m", cur_tr, now_ts, history) == 12000 + 3000 + 1500 + 80 + 500
    assert eval_feature("f.out_sum_90m", cur_tr, now_ts, history) == 12000 + 3000 + 1500 + 80 + 500
    assert eval_feature("f.payers_60m", cur_tr, now_ts, history) == 2  # A-1 (seq 7) and A-2 (seq 8)
    assert eval_feature("f.senders_15m", cur_tr, now_ts, history) == 1  # only current A-1 (seq 8 was 20m ago)
    assert eval_feature("f.senders_to_cp_60m", cur_tr, now_ts, history) == 2  # A-1 and A-2
    assert eval_feature("f.tr_max_60m", cur_tr, now_ts, history) == 12000

    # Card features (on CARD_TXN; on cur_tr without card_id they are None)
    assert eval_feature("f.card_30m", cur_tr, now_ts, history) is None
    cur_card = {
        "seq": 14,
        "type": "CARD_TXN",
        "ts": "2026-12-10T21:30:00+06:00",
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 900,
        "card_id": "CARD-1",
    }
    assert eval_feature("f.card_30m", cur_card, now_ts, history) == 2
    assert eval_feature("f.card_cnt_5m", cur_card, now_ts, history) == 2  # 21:25 is exact 5m edge
    assert eval_feature("f.card_count_10m", cur_card, now_ts, history) == 2
    assert eval_feature("f.card_txn_15m", cur_card, now_ts, history) == 2
    assert eval_feature("f.card_max_30m", cur_card, now_ts, history) == 500
    assert eval_feature("f.card_max_120m", cur_card, now_ts, history) == 900  # includes current
    assert eval_feature("f.small_card_10m", cur_card, now_ts, history) == 1  # seq 11 (80 <= 100)

    # MFS_CASHOUT include_current for f.agents_90m
    cur_mfs = {
        "seq": 15,
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T21:30:00+06:00",
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 500,
        "agent_id": "AG-2",
        "geo": "Dhaka",
    }
    assert eval_feature("f.agents_90m", cur_mfs, now_ts, history) == 2  # AG-1 + AG-2

    # Unlisted window -> None
    assert eval_feature("f.failed_logins_99m", cur_tr, now_ts, history) is None
    assert len(FEATURE_REGISTRY) == 49
