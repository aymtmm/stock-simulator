import sqlite3
from datetime import datetime
from decimal import Decimal

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.accounts import VirtualAccountRepository
from stock_simulator.virtual.models import (
    VirtualFill,
    VirtualOrderBarSnapshot,
)
from stock_simulator.virtual.records_repository import (
    VirtualTradingRecordRepository,
)


TIMESTAMP = "2024-01-02T00:00:00+00:00"


def insert_run(connection, *, account_id=1):
    cursor = connection.execute(
        """INSERT INTO virtual_runs
           (account_id, run_status, strategy_version, source, timeframe,
            price_basis, calendar_version, fee_slippage_tick_config_json,
            config_hash, created_at_utc)
           VALUES (?, 'CREATED', 'strategy-v1', 'yfinance', '1m', 'raw',
                   'calendar-v1', '{}', ?, ?)""",
        (account_id, "a" * 64, TIMESTAMP),
    )
    return cursor.lastrowid


def insert_pending_order(connection, run_id):
    cursor = connection.execute(
        """INSERT INTO virtual_orders
           (run_id, account_id, symbol, side, order_type, quantity, lot_size,
            status, reference_price, estimated_cash_yen, reserved_cash_yen,
            reserved_quantity, created_at_utc)
           VALUES (?, 1, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                   '100', 10000, 10000, 0, ?)""",
        (run_id, TIMESTAMP),
    )
    return cursor.lastrowid


def test_new_virtual_tables_enforce_relations_and_record_snapshots(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            insert_run(connection, account_id=999)
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)

        connection.execute(
            """INSERT INTO virtual_order_bar_snapshots
               (order_id, symbol, source, timeframe, price_basis, bar_start_utc,
                open, high, low, close, volume, fetched_at_utc, is_complete)
               VALUES (?, '7203', 'yfinance', '1m', 'raw', ?, 100, 102, 99,
                       101, 1000, ?, 1)""",
            (order_id, TIMESTAMP, TIMESTAMP),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """INSERT INTO virtual_order_bar_snapshots
                   (order_id, symbol, source, timeframe, price_basis, bar_start_utc,
                    open, high, low, close, volume, fetched_at_utc, is_complete)
                   VALUES (?, '7203', 'yfinance', '1m', 'raw', ?, 100, 102, 99,
                           101, 1000, ?, 1)""",
                (order_id, TIMESTAMP, TIMESTAMP),
            )
        with pytest.raises(sqlite3.IntegrityError, match="snapshot identity"):
            connection.execute(
                """INSERT INTO virtual_order_bar_snapshots
                   (order_id, symbol, source, timeframe, price_basis, bar_start_utc,
                    open, high, low, close, volume, fetched_at_utc, is_complete)
                   VALUES (999, '7203', 'yfinance', '1m', 'raw', ?, 100, 102, 99,
                           101, 1000, ?, 0)""",
                (TIMESTAMP, TIMESTAMP),
            )

        connection.execute(
            """UPDATE virtual_orders SET status = 'FILLED',
               reserved_cash_yen = 0 WHERE order_id = ?""",
            (order_id,),
        )
        fill_values = (
            order_id, run_id, 1, "7203", TIMESTAMP, TIMESTAMP, 0,
            "yfinance", "1m", "raw",
            100, 102, 99, 101, 1000, 100, "100", "100.1",
            0, 0, "0.1", 10010, TIMESTAMP,
        )
        fill_sql = """INSERT INTO virtual_fills
            (order_id, run_id, account_id, symbol, execution_bar_start_utc,
             execution_bar_fetched_at_utc, execution_bar_is_complete, source, timeframe,
             price_basis, execution_open, execution_high, execution_low,
             execution_close, execution_volume, quantity, reference_price,
             execution_price, fee_yen, slippage_amount_yen, tick_size,
             gross_amount_yen, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                fill_sql,
                (*fill_values[:18], -1, *fill_values[19:]),
            )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                fill_sql,
                (*fill_values[:14], -1, *fill_values[15:]),
            )
        connection.execute(fill_sql, fill_values)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute(fill_sql, fill_values)

        connection.execute(
            """INSERT INTO virtual_positions
               (account_id, symbol, quantity, total_cost_basis_yen, updated_at_utc)
               VALUES (1, '7203', 100, 10010, ?)""",
            (TIMESTAMP,),
        )
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute(
                """INSERT INTO virtual_positions
                   (account_id, symbol, quantity, total_cost_basis_yen, updated_at_utc)
                   VALUES (1, '7203', 100, 10010, ?)""",
                (TIMESTAMP,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                """INSERT INTO virtual_positions
                   (account_id, symbol, quantity, total_cost_basis_yen, updated_at_utc)
                   VALUES (1, '6758', 0, 1, ?)""",
                (TIMESTAMP,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                """INSERT INTO virtual_positions
                   (account_id, symbol, quantity, total_cost_basis_yen, updated_at_utc)
                   VALUES (1, '6758', -1, 0, ?)""",
                (TIMESTAMP,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(
                """INSERT INTO virtual_positions
                   (account_id, symbol, quantity, total_cost_basis_yen, updated_at_utc)
                   VALUES (999, '6758', 1, 1, ?)""",
                (TIMESTAMP,),
            )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()


def test_order_fill_must_reference_the_run_attached_to_that_order(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        other_run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(
                """INSERT INTO virtual_fills
                   (order_id, run_id, account_id, symbol, execution_bar_start_utc,
                    execution_bar_fetched_at_utc, execution_bar_is_complete,
                    source, timeframe, price_basis, execution_open, execution_high, execution_low,
                    execution_close, execution_volume, quantity, reference_price,
                    execution_price, fee_yen, slippage_amount_yen, tick_size,
                    gross_amount_yen, created_at_utc)
                   VALUES (?, ?, 1, '7203', ?, ?, 0, 'yfinance', '1m', 'raw',
                           100, 102, 99, 101, 1000, 100, '100', '100',
                           0, 0, '0.1', 10000, ?)""",
                (order_id, other_run_id, TIMESTAMP, TIMESTAMP, TIMESTAMP),
            )
    finally:
        connection.close()


def test_run_and_order_account_must_match(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        VirtualAccountRepository(connection).initialize(
            "other", initial_cash_yen=100_000
        )
        run_id = insert_run(connection, account_id=1)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(
                """INSERT INTO virtual_orders
                   (run_id, account_id, symbol, side, order_type, quantity, lot_size,
                    status, reference_price, estimated_cash_yen, reserved_cash_yen,
                    reserved_quantity, created_at_utc)
                   VALUES (?, 2, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                           '100', 10000, 10000, 0, ?)""",
                (run_id, TIMESTAMP),
            )
    finally:
        connection.close()


def test_fill_identity_and_run_market_data_must_match_order(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)
        connection.execute(
            """UPDATE virtual_orders SET status = 'FILLED',
               reserved_cash_yen = 0 WHERE order_id = ?""",
            (order_id,),
        )
        fill_sql = """INSERT INTO virtual_fills
            (order_id, run_id, account_id, symbol, execution_bar_start_utc,
             execution_bar_fetched_at_utc, execution_bar_is_complete, source,
             timeframe, price_basis, execution_open, execution_high, execution_low,
             execution_close, execution_volume, quantity, reference_price,
             execution_price, fee_yen, slippage_amount_yen, tick_size,
             gross_amount_yen, created_at_utc)
            VALUES (?, ?, 1, ?, ?, ?, 0, ?, ?, ?, '100', '102', '99', '101',
                    '1000', ?, '100', '100', 0, 0, '0.1', 10000, ?)"""
        invalid_rows = (
            ("6758", "yfinance", "1m", "raw", 100),
            ("7203", "yfinance", "1m", "raw", 200),
            ("7203", "other", "1m", "raw", 100),
            ("7203", "yfinance", "5m", "raw", 100),
            ("7203", "yfinance", "1m", "adjusted", 100),
        )
        for symbol, source, timeframe, price_basis, quantity in invalid_rows:
            values = (
                order_id, run_id, symbol, TIMESTAMP, TIMESTAMP, source, timeframe,
                price_basis, quantity, TIMESTAMP,
            )
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
                connection.execute(fill_sql, values)

        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_fills"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_snapshot_identity_and_snapshot_fill_immutability(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)
        repository = VirtualTradingRecordRepository(connection)
        snapshot = VirtualOrderBarSnapshot(
            order_id=order_id,
            symbol="7203",
            source="yfinance",
            timeframe="1m",
            price_basis="raw",
            bar_start_utc=datetime.fromisoformat(TIMESTAMP),
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
            volume=Decimal("1000"),
            fetched_at_utc=datetime.fromisoformat(TIMESTAMP),
            is_complete=True,
        )
        for symbol, source, timeframe, price_basis in (
            ("6758", "yfinance", "1m", "raw"),
            ("7203", "other", "1m", "raw"),
            ("7203", "yfinance", "5m", "raw"),
            ("7203", "yfinance", "1m", "adjusted"),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="snapshot identity"):
                connection.execute(
                    """INSERT INTO virtual_order_bar_snapshots
                       (order_id, symbol, source, timeframe, price_basis,
                        bar_start_utc, open, high, low, close, volume,
                        fetched_at_utc, is_complete)
                       VALUES (?, ?, ?, ?, ?, ?, 100, 102, 99, 101, 1000, ?, 1)""",
                    (
                        order_id,
                        symbol,
                        source,
                        timeframe,
                        price_basis,
                        TIMESTAMP,
                        TIMESTAMP,
                    ),
                )
        repository.insert_order_bar_snapshot(snapshot)
        stored_snapshot = repository.get_order_bar_snapshot(order_id)
        assert stored_snapshot is not None
        assert stored_snapshot.open == Decimal("100")

        connection.execute(
            """UPDATE virtual_orders SET status = 'FILLED',
               reserved_cash_yen = 0 WHERE order_id = ?""",
            (order_id,),
        )
        fill = VirtualFill(
            order_id=order_id,
            run_id=run_id,
            account_id=1,
            symbol="7203",
            execution_bar_start_utc=datetime.fromisoformat(TIMESTAMP),
            execution_bar_fetched_at_utc=datetime.fromisoformat(TIMESTAMP),
            execution_bar_is_complete=False,
            source="yfinance",
            timeframe="1m",
            price_basis="raw",
            execution_open=Decimal("100"),
            execution_high=Decimal("102"),
            execution_low=Decimal("99"),
            execution_close=Decimal("101"),
            execution_volume=Decimal("1000"),
            quantity=100,
            reference_price=Decimal("100"),
            execution_price=Decimal("100.1"),
            fee_yen=0,
            slippage_amount_yen=0,
            tick_size=Decimal("0.1"),
            gross_amount_yen=10010,
            created_at_utc=datetime.fromisoformat(TIMESTAMP),
        )
        stored_fill = repository.insert_fill(fill)
        assert stored_fill.fill_id is not None
        assert stored_fill.execution_price == Decimal("100.1")

        for table in ("virtual_order_bar_snapshots", "virtual_fills"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute(f"UPDATE {table} SET symbol = '6758'")
            with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
                connection.execute(f"DELETE FROM {table}")
    finally:
        connection.close()


def test_decimal_prices_round_trip_without_float_conversion(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)
        exact_open = Decimal("123.123456789012345678901")
        exact_high = Decimal("123.123456789012345678902")
        exact_low = Decimal("123.123456789012345678900")
        exact_execution = Decimal("123.123456789012345678901234")
        repository = VirtualTradingRecordRepository(connection)
        repository.insert_order_bar_snapshot(
            VirtualOrderBarSnapshot(
                order_id=order_id,
                symbol="7203",
                source="yfinance",
                timeframe="1m",
                price_basis="raw",
                bar_start_utc=datetime.fromisoformat(TIMESTAMP),
                open=exact_open,
                high=exact_high,
                low=exact_low,
                close=exact_open,
                volume=Decimal("1000.00000000000000001"),
                fetched_at_utc=datetime.fromisoformat(TIMESTAMP),
                is_complete=True,
            )
        )
        stored_snapshot = repository.get_order_bar_snapshot(order_id)
        assert stored_snapshot is not None
        assert stored_snapshot.open == exact_open
        assert stored_snapshot.high == exact_high
        assert stored_snapshot.low == exact_low
        assert stored_snapshot.volume == Decimal("1000.00000000000000001")
        assert connection.execute(
            "SELECT typeof(open) FROM virtual_order_bar_snapshots WHERE order_id = ?",
            (order_id,),
        ).fetchone()[0] == "text"

        connection.execute(
            """UPDATE virtual_orders SET status = 'FILLED',
               reserved_cash_yen = 0 WHERE order_id = ?""",
            (order_id,),
        )
        stored_fill = repository.insert_fill(
            VirtualFill(
                order_id=order_id,
                run_id=run_id,
                account_id=1,
                symbol="7203",
                execution_bar_start_utc=datetime.fromisoformat(TIMESTAMP),
                execution_bar_fetched_at_utc=datetime.fromisoformat(TIMESTAMP),
                execution_bar_is_complete=False,
                source="yfinance",
                timeframe="1m",
                price_basis="raw",
                execution_open=exact_open,
                execution_high=exact_high,
                execution_low=exact_low,
                execution_close=exact_open,
                execution_volume=Decimal("1000.00000000000000001"),
                quantity=100,
                reference_price=exact_open,
                execution_price=exact_execution,
                fee_yen=0,
                slippage_amount_yen=0,
                tick_size=Decimal("0.000000000000000000001"),
                gross_amount_yen=12313,
                created_at_utc=datetime.fromisoformat(TIMESTAMP),
            )
        )
        assert stored_fill.execution_price == exact_execution
        assert stored_fill.tick_size == Decimal("0.000000000000000000001")
        assert connection.execute(
            "SELECT typeof(execution_price) FROM virtual_fills WHERE order_id = ?",
            (order_id,),
        ).fetchone()[0] == "text"
    finally:
        connection.close()


def test_legacy_order_without_run_cannot_be_filled(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        order_id = connection.execute(
            """INSERT INTO virtual_orders
               (account_id, symbol, side, order_type, quantity, lot_size, status,
                reference_price, estimated_cash_yen, reserved_cash_yen,
                reserved_quantity, created_at_utc)
               VALUES (1, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '100', 10000, 10000, 0, ?)""",
            (TIMESTAMP,),
        ).lastrowid
        run_id = insert_run(connection)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(
                """INSERT INTO virtual_fills
                   (order_id, run_id, account_id, symbol, execution_bar_start_utc,
                    execution_bar_fetched_at_utc, execution_bar_is_complete, source,
                    timeframe, price_basis, execution_open, execution_high,
                    execution_low, execution_close, execution_volume, quantity,
                    reference_price, execution_price, fee_yen, slippage_amount_yen,
                    tick_size, gross_amount_yen, created_at_utc)
                   VALUES (?, ?, 1, '7203', ?, ?, 0, 'yfinance', '1m', 'raw',
                           '100', '102', '99', '101', '1000', 100,
                           '100', '100', 0, 0, '0.1', 10000, ?)""",
                (order_id, run_id, TIMESTAMP, TIMESTAMP, TIMESTAMP),
            )
    finally:
        connection.close()


def test_pending_order_can_transition_to_rejected_and_reservations_must_be_zero(
    tmp_path,
):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)

        connection.execute(
            """UPDATE virtual_orders
               SET status='REJECTED', rejection_reason='insufficient buying power',
                   reserved_cash_yen=0, reserved_quantity=0
               WHERE order_id=?""",
            (order_id,),
        )
        assert connection.execute(
            "SELECT status FROM virtual_orders WHERE order_id=?",
            (order_id,),
        ).fetchone()["status"] == "REJECTED"

        rejected_id = connection.execute(
            """INSERT INTO virtual_orders
               (run_id, account_id, symbol, side, order_type, quantity, lot_size,
                status, reference_price, estimated_cash_yen, reserved_cash_yen,
                reserved_quantity, rejection_reason, created_at_utc)
               VALUES (?, 1, '6758', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '100', 10000, 10000, 0, NULL, ?)""",
            (run_id, TIMESTAMP),
        ).lastrowid
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """UPDATE virtual_orders
                   SET status='REJECTED', rejection_reason='',
                       reserved_cash_yen=0, reserved_quantity=0
                   WHERE order_id=?""",
                (rejected_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """UPDATE virtual_orders
                   SET status='REJECTED',
                       rejection_reason='insufficient buying power',
                       reserved_cash_yen=1, reserved_quantity=0
                   WHERE order_id=?""",
                (rejected_id,),
            )
    finally:
        connection.close()


def test_buy_fill_ledger_relation_is_unique_and_must_match_fill(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        account, _ = VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)
        connection.execute(
            "UPDATE virtual_orders SET status='FILLED', reserved_cash_yen=0 "
            "WHERE order_id=?",
            (order_id,),
        )
        fill_id = connection.execute(
            """INSERT INTO virtual_fills
               (order_id, run_id, account_id, symbol, execution_bar_start_utc,
                execution_bar_fetched_at_utc, execution_bar_is_complete, source,
                timeframe, price_basis, execution_open, execution_high,
                execution_low, execution_close, execution_volume, quantity,
                reference_price, execution_price, fee_yen, slippage_amount_yen,
                tick_size, gross_amount_yen, created_at_utc,
                tick_rule_id, tick_rule_version, stock_class, applicable_on)
               VALUES (?, ?, 1, '7203', ?, ?, 1, 'yfinance', '1m', 'raw',
                       '100', '102', '99', '101', '1000', 100,
                       '100', '100.1', 10, 1, '0.1', 10010, ?,
                       'JPX_TSE_CASH_STOCKS', '2026-08-06',
                       'TOPIX500', '2026-11-27')""",
            (order_id, run_id, TIMESTAMP, TIMESTAMP, TIMESTAMP),
        ).lastrowid

        connection.execute(
            """INSERT INTO virtual_cash_ledger
               (account_id, entry_type, amount_yen, idempotency_key,
                created_at_utc, fill_id)
               VALUES (?, 'BUY_FILL', ?, 'buy-fill-1', ?, ?)""",
            (account.account_id, -10_020, TIMESTAMP, fill_id),
        )

        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute(
                """INSERT INTO virtual_cash_ledger
                   (account_id, entry_type, amount_yen, idempotency_key,
                    created_at_utc, fill_id)
                   VALUES (?, 'BUY_FILL', ?, 'buy-fill-2', ?, ?)""",
                (account.account_id, -10_020, TIMESTAMP, fill_id),
            )
        with pytest.raises(sqlite3.IntegrityError, match="BUY_FILL"):
            connection.execute(
                """INSERT INTO virtual_cash_ledger
                   (account_id, entry_type, amount_yen, idempotency_key,
                    created_at_utc, fill_id)
                   VALUES (?, 'BUY_FILL', ?, 'buy-fill-invalid', ?, NULL)""",
                (account.account_id, -10_020, TIMESTAMP),
            )
        with pytest.raises(sqlite3.IntegrityError, match="BUY_FILL"):
            connection.execute(
                """INSERT INTO virtual_cash_ledger
                   (account_id, entry_type, amount_yen, idempotency_key,
                    created_at_utc, fill_id)
                   VALUES (?, 'BUY_FILL', ?, 'buy-fill-missing', ?, 999999)""",
                (account.account_id, -10_020, TIMESTAMP),
            )
    finally:
        connection.close()


def test_fill_tick_replay_fields_are_validated(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        order_id = insert_pending_order(connection, run_id)
        connection.execute(
            "UPDATE virtual_orders SET status='FILLED', reserved_cash_yen=0 "
            "WHERE order_id=?",
            (order_id,),
        )
        with pytest.raises(sqlite3.IntegrityError, match="tick replay fields"):
            connection.execute(
                """INSERT INTO virtual_fills
                   (order_id, run_id, account_id, symbol,
                    execution_bar_start_utc, execution_bar_fetched_at_utc,
                    execution_bar_is_complete, source, timeframe, price_basis,
                    execution_open, execution_high, execution_low,
                    execution_close, execution_volume, quantity,
                    reference_price, execution_price, fee_yen,
                    slippage_amount_yen, tick_size, gross_amount_yen,
                    created_at_utc, tick_rule_id, tick_rule_version,
                    stock_class, applicable_on)
                   VALUES (?, ?, 1, '7203', ?, ?, 1, 'yfinance', '1m', 'raw',
                           '100', '102', '99', '101', '1000', 100,
                           '100', '100.1', 10, 1, '0.1', 10010, ?,
                           '', '2026-08-06', 'TOPIX500', '2026-11-27')""",
                (order_id, run_id, TIMESTAMP, TIMESTAMP, TIMESTAMP),
            )
    finally:
        connection.close()


def test_running_run_configuration_is_immutable(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                """UPDATE virtual_runs SET run_status = 'RUNNING',
                   started_at_utc = ?, source = 'other' WHERE run_id = ?""",
                ("2024-01-02T00:01:00+00:00", run_id),
            )
        connection.execute(
            """UPDATE virtual_runs
               SET run_status = 'RUNNING', started_at_utc = ?
               WHERE run_id = ?""",
            ("2024-01-02T00:01:00+00:00", run_id),
        )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE virtual_runs SET source = 'other' WHERE run_id = ?",
                (run_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="start time is immutable"):
            connection.execute(
                """UPDATE virtual_runs SET started_at_utc = ?
                   WHERE run_id = ?""",
                ("2024-01-02T00:01:30+00:00", run_id),
            )
        connection.execute(
            """UPDATE virtual_runs SET run_status = 'COMPLETED',
               completed_at_utc = ? WHERE run_id = ?""",
            ("2024-01-02T00:02:00+00:00", run_id),
        )
        with pytest.raises(sqlite3.IntegrityError, match="status transition"):
            connection.execute(
                """UPDATE virtual_runs SET run_status = 'CREATED',
                   completed_at_utc = NULL WHERE run_id = ?""",
                (run_id,),
            )

        created_run_id = insert_run(connection)
        with pytest.raises(sqlite3.IntegrityError, match="start time is required"):
            connection.execute(
                "UPDATE virtual_runs SET run_status = 'RUNNING' WHERE run_id = ?",
                (created_run_id,),
            )
    finally:
        connection.close()


def test_run_completion_trigger_rejects_pending_orders(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        VirtualAccountRepository(connection).initialize("default")
        run_id = insert_run(connection)
        insert_pending_order(connection, run_id)
        connection.execute(
            """UPDATE virtual_runs
               SET run_status = 'RUNNING', started_at_utc = ?
               WHERE run_id = ?""",
            ("2024-01-02T00:01:00+00:00", run_id),
        )

        with pytest.raises(sqlite3.IntegrityError, match="pending orders"):
            connection.execute(
                """UPDATE virtual_runs
                   SET run_status = 'COMPLETED', completed_at_utc = ?
                   WHERE run_id = ?""",
                ("2024-01-02T00:02:00+00:00", run_id),
            )

        assert connection.execute(
            "SELECT run_status FROM virtual_runs WHERE run_id = ?", (run_id,)
        ).fetchone()[0] == "RUNNING"
        assert connection.execute(
            "SELECT status FROM virtual_orders WHERE run_id = ?", (run_id,)
        ).fetchone()[0] == "PENDING"
    finally:
        connection.close()
