from decimal import Decimal
import sqlite3
import sys

import pytest

from stock_simulator.cli import main
from stock_simulator.db import connect
from stock_simulator.virtual.accounts import (
    DEFAULT_INITIAL_CASH_YEN,
    InitialCashMismatchError,
    VirtualAccountRepository,
)


def test_connect_creates_virtual_tables_without_depositing_funds(tmp_path):
    db_path = tmp_path / "market.sqlite3"
    conn = connect(db_path)
    conn.close()

    conn = connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM virtual_accounts").fetchone()[0] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM virtual_cash_ledger").fetchone()[0]
            == 0
        )
    finally:
        conn.close()


def test_initialize_creates_default_account_and_initial_ledger_entry(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        account, created = VirtualAccountRepository(conn).initialize()

        assert created is True
        assert account.account_key == "default"
        assert account.initial_cash_yen == DEFAULT_INITIAL_CASH_YEN
        assert account.cash_balance_yen == DEFAULT_INITIAL_CASH_YEN
        ledger = conn.execute(
            """SELECT entry_type, amount_yen, idempotency_key
               FROM virtual_cash_ledger WHERE account_id=?""",
            (account.account_id,),
        ).fetchall()
        assert [tuple(row) for row in ledger] == [
            ("INITIAL_DEPOSIT", 100_000, "initial-deposit")
        ]
    finally:
        conn.close()


def test_reinitializing_same_account_does_not_duplicate_deposit(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        repository = VirtualAccountRepository(conn)
        first, created = repository.initialize("default", Decimal("100000.00"))
        second, created_again = repository.initialize(" default ", "100000")

        assert created is True
        assert created_again is False
        assert first.account_id == second.account_id
        assert second.cash_balance_yen == 100_000
        assert conn.execute(
            "SELECT COUNT(*) FROM virtual_cash_ledger WHERE account_id=?",
            (first.account_id,),
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_reinitializing_custom_account_without_amount_returns_existing(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        repository = VirtualAccountRepository(conn)
        first, created = repository.initialize("paper-1", 25_000)
        second, created_again = repository.initialize("paper-1")

        assert created is True
        assert created_again is False
        assert second.account_id == first.account_id
        assert second.initial_cash_yen == 25_000
        assert second.cash_balance_yen == 25_000
    finally:
        conn.close()


def test_reinitializing_with_different_amount_fails_without_ledger_change(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        repository = VirtualAccountRepository(conn)
        account, _ = repository.initialize("default", 100_000)

        with pytest.raises(InitialCashMismatchError, match="already has initial cash"):
            repository.initialize("default", 200_000)

        existing = repository.get_by_key("default")
        assert existing is not None
        assert existing.initial_cash_yen == 100_000
        assert existing.cash_balance_yen == 100_000
        assert conn.execute(
            "SELECT COUNT(*) FROM virtual_cash_ledger WHERE account_id=?",
            (account.account_id,),
        ).fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize(
    "amount",
    [0, -1, Decimal("10.5"), Decimal("NaN"), "not-money", True],
)
def test_rejects_invalid_initial_cash(amount, tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        with pytest.raises(ValueError):
            VirtualAccountRepository(conn).initialize("default", amount)
        assert conn.execute("SELECT COUNT(*) FROM virtual_accounts").fetchone()[0] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM virtual_cash_ledger").fetchone()[0]
            == 0
        )
    finally:
        conn.close()


def test_ledger_failure_rolls_back_account_creation(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        conn.execute(
            """CREATE TRIGGER reject_initial_deposit
               BEFORE INSERT ON virtual_cash_ledger
               WHEN NEW.entry_type = 'INITIAL_DEPOSIT'
               BEGIN
                   SELECT RAISE(ABORT, 'ledger insert rejected');
               END"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="ledger insert rejected"):
            VirtualAccountRepository(conn).initialize()

        assert conn.execute("SELECT COUNT(*) FROM virtual_accounts").fetchone()[0] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM virtual_cash_ledger").fetchone()[0]
            == 0
        )
    finally:
        conn.close()


def test_ledger_update_and_delete_are_rejected(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        account, _ = VirtualAccountRepository(conn).initialize()
        ledger_id = conn.execute(
            "SELECT ledger_id FROM virtual_cash_ledger "
            "WHERE account_id=? AND entry_type='INITIAL_DEPOSIT'",
            (account.account_id,),
        ).fetchone()["ledger_id"]

        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute(
                "UPDATE virtual_cash_ledger SET amount_yen=1 "
                "WHERE ledger_id=?",
                (ledger_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            conn.execute(
                "DELETE FROM virtual_cash_ledger WHERE ledger_id=?",
                (ledger_id,),
            )

        assert conn.execute(
            "SELECT amount_yen FROM virtual_cash_ledger "
            "WHERE ledger_id=?",
            (ledger_id,),
        ).fetchone()["amount_yen"] == 100_000
    finally:
        conn.close()


def test_account_initialization_preserves_existing_market_data_tables(tmp_path):
    conn = connect(tmp_path / "market.sqlite3")
    try:
        conn.execute(
            """INSERT INTO observations (timestamp, symbol, price, source)
               VALUES ('2026-11-27 09:00:00', '7203', 100, 'test')"""
        )
        conn.execute(
            """INSERT INTO candles
               (symbol, interval_minutes, bucket_start, open, high, low, close,
                volume, observation_count, source)
               VALUES ('7203', 5, '2026-11-27 09:00:00', 100, 101, 99, 100,
                       10, 1, 'test')"""
        )
        conn.execute(
            """INSERT INTO market_bars
               (symbol, source_symbol, timeframe, bar_start_utc, source, price_basis,
                open, high, low, close, volume, adjusted_close, fetched_at_utc,
                is_complete)
               VALUES ('7203', '7203.T', '1m', '2026-11-27T00:00:00+00:00',
                       'test', 'raw', 100, 101, 99, 100, 10, 100,
                       '2026-11-27T00:02:00+00:00', 0)"""
        )
        conn.commit()
        tables = ("observations", "candles", "market_bars")
        before = {
            table: [
                tuple(row)
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in tables
        }
        definitions_before = {
            row["name"]: row["sql"]
            for row in conn.execute(
                """SELECT name, sql FROM sqlite_master
                   WHERE type='table' AND name IN
                     ('observations', 'candles', 'market_bars')"""
            )
        }

        VirtualAccountRepository(conn).initialize()

        after = {
            table: [
                tuple(row)
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in tables
        }
        definitions_after = {
            row["name"]: row["sql"]
            for row in conn.execute(
                """SELECT name, sql FROM sqlite_master
                   WHERE type='table' AND name IN
                     ('observations', 'candles', 'market_bars')"""
            )
        }
        assert after == before
        assert definitions_after == definitions_before
    finally:
        conn.close()


def test_account_status_cli_reports_cash_balance(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "market.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        ["stock-sim", "virtual", "account", "init", "--db", str(db_path)],
    )
    main()
    init_output = capsys.readouterr().out
    assert "Account: default (Created)" in init_output
    assert "Cash balance: 100000 JPY" in init_output

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "account",
            "status",
            "--account-key",
            "default",
            "--db",
            str(db_path),
        ],
    )
    main()
    assert "Cash balance: 100000 JPY" in capsys.readouterr().out


def test_missing_account_status_reports_error(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "account",
            "status",
            "--account-key",
            "missing",
            "--db",
            str(tmp_path / "market.sqlite3"),
        ],
    )

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 2
