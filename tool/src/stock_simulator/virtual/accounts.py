from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import sqlite3


DEFAULT_INITIAL_CASH_YEN = 100_000
_MAX_SQLITE_INTEGER = 2**63 - 1


class InitialCashMismatchError(ValueError):
    pass


class AccountDataIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True)
class VirtualAccount:
    account_id: int
    account_key: str
    initial_cash_yen: int
    cash_balance_yen: int
    created_at_utc: str


class VirtualAccountRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def initialize(
        self,
        account_key: str = "default",
        initial_cash_yen: Decimal | int | str | None = None,
    ) -> tuple[VirtualAccount, bool]:
        normalized_key = self._normalize_account_key(account_key)
        requested_amount_yen = (
            None
            if initial_cash_yen is None
            else self._to_yen(initial_cash_yen)
        )

        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            existing = self.get_by_key(normalized_key)
            if existing is not None:
                if (
                    requested_amount_yen is not None
                    and existing.initial_cash_yen != requested_amount_yen
                ):
                    raise InitialCashMismatchError(
                        f"Account {normalized_key!r} already has initial cash "
                        f"of {existing.initial_cash_yen} yen"
                    )
                return existing, False

            amount_yen = (
                DEFAULT_INITIAL_CASH_YEN
                if requested_amount_yen is None
                else requested_amount_yen
            )
            created_at = datetime.now(timezone.utc).isoformat()
            cursor = self._connection.execute(
                """INSERT INTO virtual_accounts
                   (account_key, initial_cash_yen, created_at_utc)
                   VALUES (?, ?, ?)""",
                (normalized_key, amount_yen, created_at),
            )
            account_id = cursor.lastrowid
            if account_id is None:
                raise AccountDataIntegrityError(
                    f"Created account {normalized_key!r} has no database ID"
                )
            self._connection.execute(
                """INSERT INTO virtual_cash_ledger
                   (account_id, entry_type, amount_yen, idempotency_key,
                    created_at_utc)
                   VALUES (?, 'INITIAL_DEPOSIT', ?, 'initial-deposit', ?)""",
                (account_id, amount_yen, created_at),
            )
            account = self._get_by_id(account_id)
            if account is None:
                raise AccountDataIntegrityError(
                    f"Created account {normalized_key!r} could not be loaded"
                )
            return account, True

    def get_by_key(self, account_key: str) -> VirtualAccount | None:
        normalized_key = self._normalize_account_key(account_key)
        row = self._connection.execute(
            """SELECT a.account_id, a.account_key, a.initial_cash_yen,
                      a.created_at_utc,
                      COALESCE(SUM(l.amount_yen), 0) AS cash_balance_yen,
                      COALESCE(SUM(
                          CASE WHEN l.entry_type = 'INITIAL_DEPOSIT' THEN 1 ELSE 0 END
                      ), 0) AS initial_deposit_count,
                      COALESCE(SUM(
                          CASE WHEN l.entry_type = 'INITIAL_DEPOSIT'
                               THEN l.amount_yen ELSE 0 END
                      ), 0) AS initial_deposit_yen
               FROM virtual_accounts AS a
               LEFT JOIN virtual_cash_ledger AS l ON l.account_id = a.account_id
               WHERE a.account_key = ?
               GROUP BY a.account_id""",
            (normalized_key,),
        ).fetchone()
        if row is None:
            return None
        if (
            row["initial_deposit_count"] != 1
            or row["initial_deposit_yen"] != row["initial_cash_yen"]
        ):
            raise AccountDataIntegrityError(
                f"Account {normalized_key!r} has an inconsistent opening ledger"
            )
        return VirtualAccount(
            account_id=row["account_id"],
            account_key=row["account_key"],
            initial_cash_yen=row["initial_cash_yen"],
            cash_balance_yen=row["cash_balance_yen"],
            created_at_utc=row["created_at_utc"],
        )

    def _get_by_id(self, account_id: int) -> VirtualAccount | None:
        row = self._connection.execute(
            "SELECT account_key FROM virtual_accounts WHERE account_id=?",
            (account_id,),
        ).fetchone()
        if row is None:
            return None
        return self.get_by_key(row["account_key"])

    @staticmethod
    def _normalize_account_key(account_key: str) -> str:
        if not isinstance(account_key, str) or not account_key.strip():
            raise ValueError("account_key must not be empty")
        return account_key.strip()

    @staticmethod
    def _to_yen(amount: Decimal | int | str) -> int:
        if isinstance(amount, bool):
            raise ValueError("initial cash must be a positive whole number of yen")
        try:
            value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("initial cash must be a valid yen amount") from exc

        if (
            not value.is_finite()
            or value <= 0
            or value != value.to_integral_value()
            or value > _MAX_SQLITE_INTEGER
        ):
            raise ValueError(
                "initial cash must be a positive whole number of yen "
                "within SQLite's integer range"
            )
        return int(value)
