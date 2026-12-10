from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class HoldRecord:
    account_id: str
    amount: int
    counterparty_internal: str | None = None
    open: bool = True


@dataclass(slots=True)
class Ledger:
    balances: dict[str, int] = field(default_factory=dict)
    holds: dict[int, HoldRecord] = field(default_factory=dict)
    frozen: set[str] = field(default_factory=set)
    fraud_payees: set[str] = field(default_factory=set)
    transfer_payees: dict[int, str] = field(default_factory=dict)

    def has_account(self, account_id: str) -> bool:
        return account_id in self.balances

    def available_balance(self, account_id: str) -> int:
        return self.balances[account_id]

    def is_frozen(self, account_id: str) -> bool:
        return account_id in self.frozen

    def freeze(self, account_id: str) -> None:
        self.frozen.add(account_id)

    def credit(self, account_id: str, amount: int) -> int:
        self.balances[account_id] += amount
        return self.balances[account_id]

    def approve_debit(
        self, account_id: str, amount: int, counterparty_internal: str | None = None
    ) -> int:
        self.balances[account_id] -= amount
        if counterparty_internal is not None:
            self.balances[counterparty_internal] += amount
        return self.balances[account_id]

    def reserve_hold(
        self,
        seq: int,
        account_id: str,
        amount: int,
        counterparty_internal: str | None = None,
    ) -> int:
        self.balances[account_id] -= amount
        self.holds[seq] = HoldRecord(
            account_id=account_id,
            amount=amount,
            counterparty_internal=counterparty_internal,
            open=True,
        )
        return self.balances[account_id]

    def record_transfer_payee(self, seq: int, payee_account_id: str) -> None:
        self.transfer_payees[seq] = payee_account_id

    def apply_verdict(self, ref_seq: int, verdict: str) -> None:
        hold = self.holds.get(ref_seq)
        if hold is not None and hold.open:
            hold.open = False
            if verdict == "FRAUD":
                self.balances[hold.account_id] += hold.amount
            elif verdict == "LEGIT":
                if hold.counterparty_internal is not None:
                    self.balances[hold.counterparty_internal] += hold.amount

        if verdict == "FRAUD":
            payee = self.transfer_payees.get(ref_seq)
            if payee is not None:
                self.fraud_payees.add(payee)
