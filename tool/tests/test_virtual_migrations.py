import sqlite3

import pytest

import stock_simulator.db as db_module
from stock_simulator.db import (
    SCHEMA,
    _ensure_instrument_classification_schema_v3,
    _ensure_virtual_schema_v4,
    _ensure_virtual_schema_v5,
    _migrate_to_virtual_schema_v2,
    _migrate_virtual_schema,
    connect,
)


INSTRUMENT_SCHEMA_TABLES = {
    "data_releases",
    "instruments",
    "instrument_symbols",
    "classification_batches",
    "instrument_classifications",
    "classification_evidence",
}
INSTRUMENT_SCHEMA_INDEXES = {
    "idx_data_releases_dataset_snapshot",
    "idx_instrument_symbols_lookup",
    "idx_instrument_symbols_instrument_period",
    "idx_classification_batches_scope_period",
    "idx_classification_batches_active_exact",
    "idx_instrument_classifications_lookup",
    "idx_classification_evidence_batch_role",
}
INSTRUMENT_SCHEMA_TRIGGERS = {
    "trg_data_releases_no_update",
    "trg_data_releases_no_delete",
    "trg_data_releases_date_format_insert",
    "trg_data_releases_date_format_update",
    "trg_instruments_date_format_insert",
    "trg_instruments_date_format_update",
    "trg_instruments_immutable_attributes",
    "trg_instruments_active_period_consistency",
    "trg_instrument_symbols_date_format_insert",
    "trg_instrument_symbols_date_format_update",
    "trg_instrument_symbols_instrument_period",
    "trg_instrument_symbols_instrument_period_update",
    "trg_instrument_symbols_no_overlap_insert",
    "trg_instrument_symbols_no_overlap_update",
    "trg_instrument_symbols_close_once",
    "trg_instrument_symbols_no_delete",
    "trg_classification_batches_date_format_insert",
    "trg_classification_batches_date_format_update",
    "trg_classification_batches_initial_state",
    "trg_classification_batches_supersedes_match",
    "trg_classification_batches_no_overlap_insert",
    "trg_classification_batches_no_overlap_update",
    "trg_classification_batches_no_overlap",
    "trg_classification_batches_status_transition",
    "trg_classification_batches_immutable",
    "trg_classification_batches_no_delete",
    "trg_instrument_classifications_date_format_insert",
    "trg_instrument_classifications_date_format_update",
    "trg_instrument_classifications_identity",
    "trg_instrument_classifications_no_overlap",
    "trg_instrument_classifications_no_update",
    "trg_instrument_classifications_no_delete",
    "trg_classification_evidence_date_format_insert",
    "trg_classification_evidence_date_format_update",
    "trg_classification_evidence_identity",
    "trg_classification_evidence_no_update",
    "trg_classification_evidence_no_delete",
}


LEGACY_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE virtual_accounts (
    account_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_key TEXT NOT NULL UNIQUE,
    initial_cash_yen INTEGER NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE TABLE virtual_cash_ledger (
    ledger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id),
    entry_type TEXT NOT NULL,
    amount_yen INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    UNIQUE(account_id, idempotency_key)
);
CREATE TABLE virtual_orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id)
        ON DELETE RESTRICT,
    symbol TEXT NOT NULL CHECK(length(trim(symbol)) > 0),
    side TEXT NOT NULL CHECK(side IN ('BUY', 'SELL')),
    order_type TEXT NOT NULL CHECK(order_type = 'MARKET'),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    lot_size INTEGER NOT NULL CHECK(lot_size > 0),
    status TEXT NOT NULL CHECK(status IN ('PENDING', 'REJECTED', 'CANCELLED')),
    reference_price TEXT,
    estimated_cash_yen INTEGER
        CHECK(estimated_cash_yen IS NULL OR estimated_cash_yen >= 0),
    reserved_cash_yen INTEGER NOT NULL DEFAULT 0 CHECK(reserved_cash_yen >= 0),
    reserved_quantity INTEGER NOT NULL DEFAULT 0 CHECK(reserved_quantity >= 0),
    rejection_reason TEXT,
    decision_id TEXT,
    client_order_key TEXT,
    created_at_utc TEXT NOT NULL,
    cancelled_at_utc TEXT,
    UNIQUE(account_id, client_order_key),
    CHECK(
        (status = 'PENDING' AND rejection_reason IS NULL
            AND cancelled_at_utc IS NULL
            AND (
                (side = 'BUY' AND reference_price IS NOT NULL
                    AND estimated_cash_yen IS NOT NULL
                    AND estimated_cash_yen > 0
                    AND reserved_cash_yen = estimated_cash_yen
                    AND reserved_quantity = 0)
                OR
                (side = 'SELL' AND reserved_cash_yen = 0
                    AND reserved_quantity = quantity)
            ))
        OR
        (status = 'REJECTED' AND rejection_reason IS NOT NULL
            AND reserved_cash_yen = 0 AND reserved_quantity = 0
            AND cancelled_at_utc IS NULL)
        OR
        (status = 'CANCELLED' AND cancelled_at_utc IS NOT NULL
            AND reserved_cash_yen = 0 AND reserved_quantity = 0)
    )
);
CREATE INDEX idx_virtual_orders_account_status_created
ON virtual_orders(account_id, status, created_at_utc);
CREATE TRIGGER trg_virtual_orders_pending_lot_insert
BEFORE INSERT ON virtual_orders
WHEN NEW.status = 'PENDING' AND NEW.quantity % NEW.lot_size != 0
BEGIN
    SELECT RAISE(ABORT, 'PENDING order quantity must match its lot size');
END;
CREATE TRIGGER trg_virtual_orders_pending_lot_update
BEFORE UPDATE OF quantity, lot_size, status ON virtual_orders
WHEN NEW.status = 'PENDING' AND NEW.quantity % NEW.lot_size != 0
BEGIN
    SELECT RAISE(ABORT, 'PENDING order quantity must match its lot size');
END;
CREATE TRIGGER trg_virtual_orders_terminal_immutable
BEFORE UPDATE ON virtual_orders
WHEN OLD.status != 'PENDING' OR NEW.status != 'CANCELLED'
BEGIN
    SELECT RAISE(ABORT, 'only PENDING orders may transition to CANCELLED');
END;
CREATE TRIGGER trg_virtual_orders_no_delete
BEFORE DELETE ON virtual_orders
BEGIN
    SELECT RAISE(ABORT, 'virtual orders are immutable and cannot be deleted');
END;
"""

LEGACY_ORDERS = (
    (
        7, 1, "7203", "BUY", "MARKET", 100, 100, "PENDING", "10",
        1000, 1000, 0, None, "decision-a", "key-a", "2024-01-02T00:00:00+00:00", None,
    ),
    (
        9, 1, "6758", "SELL", "MARKET", 100, 100, "REJECTED", None,
        None, 0, 0, "no position", None, "key-b", "2024-01-02T00:01:00+00:00", None,
    ),
    (
        10, 1, "9984", "BUY", "MARKET", 100, 100, "CANCELLED", "10",
        1000, 0, 0, "legacy note", None, "key-c", "2024-01-02T00:02:00+00:00",
        "2024-01-02T00:03:00+00:00",
    ),
)


def create_legacy_database(db_path):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.executescript(LEGACY_SCHEMA)
    connection.execute(
        """INSERT INTO virtual_accounts
           VALUES (1, 'default', 100000, '2024-01-01T00:00:00+00:00')"""
    )
    connection.execute(
        """INSERT INTO virtual_cash_ledger
           VALUES (1, 1, 'INITIAL_DEPOSIT', 100000, 'initial-deposit',
                   '2024-01-01T00:00:00+00:00')"""
    )
    connection.executemany(
        """INSERT INTO virtual_orders
           (order_id, account_id, symbol, side, order_type, quantity, lot_size,
            status, reference_price, estimated_cash_yen, reserved_cash_yen,
            reserved_quantity, rejection_reason, decision_id, client_order_key,
            created_at_utc, cancelled_at_utc)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        LEGACY_ORDERS,
    )
    connection.execute(
        "UPDATE sqlite_sequence SET seq = 50 WHERE name = 'virtual_orders'"
    )
    connection.commit()
    connection.close()


V1_SCHEMA = """
CREATE TABLE virtual_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id),
    run_status TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    source TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    price_basis TEXT NOT NULL,
    calendar_version TEXT NOT NULL,
    fee_slippage_tick_config_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    completed_at_utc TEXT
);
CREATE TABLE virtual_orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES virtual_runs(run_id),
    account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    order_type TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    lot_size INTEGER NOT NULL,
    status TEXT NOT NULL,
    reference_price TEXT,
    estimated_cash_yen INTEGER,
    reserved_cash_yen INTEGER NOT NULL,
    reserved_quantity INTEGER NOT NULL,
    rejection_reason TEXT,
    decision_id TEXT,
    client_order_key TEXT,
    created_at_utc TEXT NOT NULL,
    cancelled_at_utc TEXT,
    UNIQUE(account_id, client_order_key),
    UNIQUE(order_id, run_id)
);
CREATE TABLE virtual_order_bar_snapshots (
    order_id INTEGER PRIMARY KEY REFERENCES virtual_orders(order_id),
    symbol TEXT NOT NULL,
    source TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    price_basis TEXT NOT NULL,
    bar_start_utc TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL,
    fetched_at_utc TEXT NOT NULL,
    is_complete INTEGER NOT NULL
);
CREATE TABLE virtual_fills (
    fill_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE,
    run_id INTEGER NOT NULL REFERENCES virtual_runs(run_id),
    symbol TEXT NOT NULL,
    execution_bar_start_utc TEXT NOT NULL,
    execution_bar_fetched_at_utc TEXT NOT NULL,
    execution_bar_is_complete INTEGER NOT NULL,
    source TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    price_basis TEXT NOT NULL,
    execution_open REAL NOT NULL,
    execution_high REAL NOT NULL,
    execution_low REAL NOT NULL,
    execution_close REAL NOT NULL,
    execution_volume REAL NOT NULL,
    quantity INTEGER NOT NULL,
    reference_price TEXT NOT NULL,
    execution_price TEXT NOT NULL,
    fee_yen INTEGER NOT NULL,
    slippage_amount_yen INTEGER NOT NULL,
    tick_size TEXT NOT NULL,
    gross_amount_yen INTEGER NOT NULL,
    created_at_utc TEXT NOT NULL,
    FOREIGN KEY(order_id, run_id)
        REFERENCES virtual_orders(order_id, run_id)
);
CREATE TABLE virtual_positions (
    account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id),
    symbol TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    total_cost_basis_yen INTEGER NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY(account_id, symbol)
);
CREATE INDEX idx_virtual_orders_account_status_created
    ON virtual_orders(account_id, status, created_at_utc);
CREATE TRIGGER trg_virtual_orders_terminal_insert
BEFORE INSERT ON virtual_orders
WHEN NEW.status IN ('CANCELLED', 'FILLED', 'EXPIRED')
BEGIN
    SELECT RAISE(ABORT, 'terminal orders must transition from PENDING');
END;
CREATE TRIGGER trg_virtual_orders_pending_lot_insert
BEFORE INSERT ON virtual_orders
WHEN NEW.status = 'PENDING' AND NEW.quantity % NEW.lot_size != 0
BEGIN
    SELECT RAISE(ABORT, 'PENDING order quantity must match its lot size');
END;
CREATE TRIGGER trg_virtual_orders_pending_lot_update
BEFORE UPDATE OF quantity, lot_size, status ON virtual_orders
WHEN NEW.status = 'PENDING' AND NEW.quantity % NEW.lot_size != 0
BEGIN
    SELECT RAISE(ABORT, 'PENDING order quantity must match its lot size');
END;
CREATE TRIGGER trg_virtual_orders_terminal_immutable
BEFORE UPDATE ON virtual_orders
WHEN OLD.status != 'PENDING'
    OR NEW.status NOT IN ('CANCELLED', 'FILLED', 'EXPIRED')
BEGIN
    SELECT RAISE(ABORT, 'only PENDING orders may transition to a terminal state');
END;
CREATE TRIGGER trg_virtual_orders_no_delete
BEFORE DELETE ON virtual_orders
BEGIN
    SELECT RAISE(ABORT, 'virtual orders are immutable and cannot be deleted');
END;
CREATE TRIGGER trg_virtual_runs_status_transition
BEFORE UPDATE OF run_status ON virtual_runs
WHEN OLD.run_status IN ('COMPLETED', 'FAILED')
    AND NEW.run_status != OLD.run_status
BEGIN
    SELECT RAISE(ABORT, 'invalid virtual run status transition');
END;
CREATE TRIGGER trg_virtual_runs_settings_immutable
BEFORE UPDATE ON virtual_runs
WHEN NEW.account_id IS NOT OLD.account_id
    OR NEW.source IS NOT OLD.source
    OR NEW.timeframe IS NOT OLD.timeframe
    OR NEW.price_basis IS NOT OLD.price_basis
    OR NEW.config_hash IS NOT OLD.config_hash
BEGIN
    SELECT RAISE(ABORT, 'virtual run settings are immutable');
END;
"""


def create_v1_database(db_path):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    connection.executescript(V1_SCHEMA)
    connection.execute(
        """INSERT INTO virtual_accounts
           VALUES (1, 'default', 100000, '2024-01-01T00:00:00+00:00')"""
    )
    connection.execute(
        """INSERT INTO virtual_runs
           VALUES (3, 1, 'COMPLETED', 'strategy-v1', 'yfinance', '1m',
                   'raw', 'calendar-v1', '{}', ?, ?, ?)""",
        ("a" * 64, "2024-01-01T00:00:00+00:00", "2024-01-01T01:00:00+00:00"),
    )
    connection.execute("DROP TRIGGER trg_virtual_orders_terminal_insert")
    connection.execute(
        """INSERT INTO virtual_orders
           VALUES (12, 3, 1, '7203', 'BUY', 'MARKET', 100, 100, 'FILLED',
                   '100.123456789012345', 10013, 0, 0, NULL, 'd-1',
                   'key-12', '2024-01-01T00:00:00+00:00', NULL)"""
    )
    connection.execute(
        """CREATE TRIGGER trg_virtual_orders_terminal_insert
           BEFORE INSERT ON virtual_orders
           WHEN NEW.status IN ('CANCELLED', 'FILLED', 'EXPIRED')
           BEGIN
               SELECT RAISE(ABORT, 'terminal orders must transition from PENDING');
           END"""
    )
    legacy_open = 100.12345678901235
    connection.execute(
        """INSERT INTO virtual_order_bar_snapshots
           VALUES (12, '7203', 'yfinance', '1m', 'raw', ?, ?, 103, 99, 101,
                   1000, ?, 1)""",
        (
            "2024-01-01T00:00:00+00:00",
            legacy_open,
            "2024-01-01T00:01:00+00:00",
        ),
    )
    connection.execute(
        """INSERT INTO virtual_fills
           VALUES (8, 12, 3, '7203', ?, ?, 0, 'yfinance', '1m', 'raw',
                   ?, 103, 99, 101, 1000, 100, '100.1', '100.2',
                   0, 0, '0.1', 10020, ?)""",
        (
            "2024-01-01T00:01:00+00:00",
            "2024-01-01T00:02:00+00:00",
            legacy_open,
            "2024-01-01T00:02:00+00:00",
        ),
    )
    connection.execute(
        "INSERT INTO virtual_positions VALUES (1, '7203', 100, 10020, ?)",
        ("2024-01-01T00:02:00+00:00",),
    )
    connection.execute(
        "UPDATE sqlite_sequence SET seq = 40 WHERE name = 'virtual_orders'"
    )
    connection.execute(
        "UPDATE sqlite_sequence SET seq = 20 WHERE name = 'virtual_fills'"
    )
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()


def test_legacy_migration_preserves_order_data_and_rebuilds_constraints(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    create_legacy_database(db_path)

    connection = connect(db_path)
    try:
        rows = connection.execute(
        """SELECT order_id, account_id, symbol, side, order_type, quantity,
                  lot_size, status, reference_price, estimated_cash_yen,
                  reserved_cash_yen, reserved_quantity, rejection_reason,
                  decision_id, client_order_key, created_at_utc,
                  cancelled_at_utc, run_id
               FROM virtual_orders ORDER BY order_id"""
        ).fetchall()
        assert [tuple(row) for row in rows] == [
        (
            7, 1, "7203", "BUY", "MARKET", 100, 100, "PENDING", "10",
            1000, 1000, 0, None, "decision-a", "key-a",
            "2024-01-02T00:00:00+00:00", None, None,
        ),
        (
            9, 1, "6758", "SELL", "MARKET", 100, 100, "REJECTED", None,
            None, 0, 0, "no position", None, "key-b",
            "2024-01-02T00:01:00+00:00", None, None,
        ),
        (
            10, 1, "9984", "BUY", "MARKET", 100, 100, "CANCELLED", "10",
            1000, 0, 0, "legacy note", None, "key-c",
            "2024-01-02T00:02:00+00:00",
            "2024-01-02T00:03:00+00:00", None,
        ),
        ]
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert connection.execute(
            "SELECT amount_yen FROM virtual_cash_ledger WHERE ledger_id = 1"
        ).fetchone()[0] == 100_000
        assert connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall() == []
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        } >= INSTRUMENT_SCHEMA_TABLES
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        } >= {
            "trg_virtual_orders_terminal_insert",
            "trg_virtual_orders_pending_lot_insert",
            "trg_virtual_orders_pending_lot_update",
            "trg_virtual_orders_terminal_immutable",
            "trg_virtual_orders_no_delete",
        }

        with pytest.raises(sqlite3.IntegrityError, match="lot size"):
            connection.execute(
                """INSERT INTO virtual_orders
                   (account_id, symbol, side, order_type, quantity, lot_size,
                    status, reference_price, estimated_cash_yen, reserved_cash_yen,
                    reserved_quantity, created_at_utc)
                   VALUES (1, '7203', 'BUY', 'MARKET', 99, 100, 'PENDING',
                           '10', 990, 990, 0, '2024-01-03T00:00:00+00:00')"""
            )

        connection.execute(
            """UPDATE virtual_orders
               SET status = 'FILLED', reserved_cash_yen = 0
               WHERE order_id = 7"""
        )
        assert connection.execute(
            "SELECT status FROM virtual_orders WHERE order_id = 7"
        ).fetchone()[0] == "FILLED"
        with pytest.raises(sqlite3.IntegrityError, match="terminal state"):
            connection.execute(
                """UPDATE virtual_orders SET status = 'PENDING',
                   reserved_cash_yen = 1000 WHERE order_id = 7"""
            )
        connection.execute(
            """INSERT INTO virtual_orders
               (account_id, symbol, side, order_type, quantity, lot_size, status,
                reference_price, estimated_cash_yen, reserved_cash_yen,
                reserved_quantity, created_at_utc)
               VALUES (1, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '10', 1000, 1000, 0, '2024-01-03T00:00:00+00:00')"""
        )
        expired_order_id = connection.execute(
            "SELECT MAX(order_id) FROM virtual_orders"
        ).fetchone()[0]
        assert expired_order_id == 51
        connection.execute(
            """UPDATE virtual_orders SET status = 'EXPIRED',
               reserved_cash_yen = 0 WHERE order_id = ?""",
            (expired_order_id,),
        )
        assert connection.execute(
            "SELECT status FROM virtual_orders WHERE order_id = ?",
            (expired_order_id,),
        ).fetchone()[0] == "EXPIRED"
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                """INSERT INTO virtual_orders
                   (account_id, symbol, side, order_type, quantity, lot_size,
                    status, created_at_utc)
                   VALUES (1, '7203', 'BUY', 'MARKET', 100, 100, 'UNKNOWN', ?)""",
                ("2024-01-03T00:00:00+00:00",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="terminal orders"):
            connection.execute(
                """INSERT INTO virtual_orders
                   (account_id, symbol, side, order_type, quantity, lot_size, status,
                    reference_price, estimated_cash_yen, reserved_cash_yen,
                    reserved_quantity, created_at_utc, cancelled_at_utc)
                   VALUES (1, '7203', 'BUY', 'MARKET', 100, 100, 'CANCELLED',
                           '10', 1000, 0, 0, '2024-01-03T00:00:00+00:00',
                           '2024-01-03T00:01:00+00:00')"""
            )
        for order_id in (7, 9, 10, expired_order_id):
            with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
                connection.execute(
                    "DELETE FROM virtual_orders WHERE order_id = ?", (order_id,)
                )
        assert connection.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'virtual_orders'"
        ).fetchone()[0] == 51
        connection.commit()
    finally:
        connection.close()

    reopened = connect(db_path)
    try:
        rootpage_before = reopened.execute(
            "SELECT rootpage FROM sqlite_master WHERE type='table' AND name='virtual_orders'"
        ).fetchone()[0]
        reopened.close()
        reopened = connect(db_path)
        rootpage_after = reopened.execute(
            "SELECT rootpage FROM sqlite_master WHERE type='table' AND name='virtual_orders'"
        ).fetchone()[0]
        assert rootpage_after == rootpage_before
        assert [
            tuple(row)
            for row in reopened.execute(
                "SELECT order_id FROM virtual_orders ORDER BY order_id"
            ).fetchall()
        ] == [(7,), (9,), (10,), (51,)]
    finally:
        reopened.close()


def test_migration_failure_rolls_back_legacy_schema_and_data(tmp_path):
    db_path = tmp_path / "rollback.sqlite3"
    create_legacy_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    def deny_order_rename(action, arg1, arg2, database_name, trigger_name):
        if action == sqlite3.SQLITE_ALTER_TABLE:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_order_rename)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            _migrate_virtual_schema(connection)
    finally:
        connection.set_authorizer(None)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert [
            tuple(row)
            for row in connection.execute(
                "SELECT order_id, status, reserved_cash_yen FROM virtual_orders "
                "ORDER BY order_id"
            ).fetchall()
        ] == [
            (7, "PENDING", 1000),
            (9, "REJECTED", 0),
            (10, "CANCELLED", 0),
        ]
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='virtual_runs'"
        ).fetchone() is None
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND name='trg_virtual_orders_no_delete'"
        ).fetchone() is not None
    finally:
        connection.close()


def test_v1_migration_preserves_data_and_exact_decimal_text(tmp_path):
    db_path = tmp_path / "v1.sqlite3"
    create_v1_database(db_path)

    connection = connect(db_path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert tuple(connection.execute(
            """SELECT order_id, run_id, account_id, status, reserved_cash_yen,
                      client_order_key
               FROM virtual_orders"""
        ).fetchone()) == (12, 3, 1, "FILLED", 0, "key-12")
        snapshot = connection.execute(
            "SELECT open, typeof(open) FROM virtual_order_bar_snapshots"
        ).fetchone()
        assert snapshot[1] == "text"
        assert snapshot[0] == repr(100.12345678901235)
        fill = connection.execute(
            """SELECT execution_open, typeof(execution_open), account_id
               FROM virtual_fills"""
        ).fetchone()
        assert tuple(fill) == (repr(100.12345678901235), "text", 1)
        assert tuple(connection.execute(
            "SELECT quantity, total_cost_basis_yen FROM virtual_positions"
        ).fetchone()) == (100, 10020)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        } >= INSTRUMENT_SCHEMA_TABLES
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        } >= {
            "idx_virtual_orders_account_status_created",
            "idx_virtual_runs_id_account",
            "idx_virtual_runs_fill_identity",
        }
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        } >= {
            "trg_virtual_orders_terminal_insert",
            "trg_virtual_orders_pending_lot_insert",
            "trg_virtual_orders_pending_lot_update",
            "trg_virtual_orders_terminal_immutable",
            "trg_virtual_orders_no_delete",
            "trg_virtual_runs_status_transition",
            "trg_virtual_runs_settings_immutable",
            "trg_virtual_order_bar_snapshot_identity",
            "trg_virtual_order_bar_snapshots_no_update",
            "trg_virtual_order_bar_snapshots_no_delete",
            "trg_virtual_fills_no_update",
            "trg_virtual_fills_no_delete",
        }
        assert connection.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='virtual_orders'"
        ).fetchone()[0] == 40
        assert connection.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='virtual_fills'"
        ).fetchone()[0] == 20
        rootpage = connection.execute(
            "SELECT rootpage FROM sqlite_master WHERE type='table' AND name='virtual_orders'"
        ).fetchone()[0]
    finally:
        connection.close()

    reopened = connect(db_path)
    try:
        assert reopened.execute(
            "SELECT rootpage FROM sqlite_master WHERE type='table' AND name='virtual_orders'"
        ).fetchone()[0] == rootpage
        assert reopened.execute("SELECT COUNT(*) FROM virtual_fills").fetchone()[0] == 1
        assert reopened.execute(
            "SELECT CAST(open AS TEXT) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == repr(100.12345678901235)
    finally:
        reopened.close()


def _capture_v1_virtual_state(connection):
    schema = [
        tuple(row)
        for row in connection.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE name LIKE 'virtual_%'
                  OR name LIKE 'idx_virtual_%'
                  OR name LIKE 'trg_virtual_%'
               ORDER BY type, name"""
        )
    ]
    tables = (
        "virtual_orders",
        "virtual_order_bar_snapshots",
        "virtual_fills",
        "virtual_runs",
        "virtual_positions",
    )
    rows = {
        table: [
            tuple(row)
            for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")
        ]
        for table in tables
    }
    sequences = [
        tuple(row)
        for row in connection.execute(
            "SELECT name, seq FROM sqlite_sequence ORDER BY name"
        )
    ]
    return (
        connection.execute("PRAGMA user_version").fetchone()[0],
        schema,
        rows,
        sequences,
    )


def _insert_v1_filled_order(connection, *, order_id=13, account_id=1):
    connection.execute(
        """INSERT INTO virtual_orders
           VALUES (?, 3, ?, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                   '100', 10000, 10000, 0, NULL, NULL, ?, ?, NULL)""",
        (
            order_id,
            account_id,
            f"key-{order_id}",
            f"2024-01-02T00:{order_id:02}:00+00:00",
        ),
    )


def _insert_v1_fill(
    connection,
    *,
    fill_id=9,
    order_id=13,
    symbol="7203",
    quantity=100,
    source="yfinance",
    execution_open=100,
):
    connection.execute(
        """INSERT INTO virtual_fills
           VALUES (?, ?, 3, ?, ?, ?, 0, ?, '1m', 'raw',
                   ?, 102, 99, 101, 1000, ?, '100', '100',
                   0, 0, '0.1', 10000, ?)""",
        (
            fill_id,
            order_id,
            symbol,
            "2024-01-02T00:01:00+00:00",
            "2024-01-02T00:02:00+00:00",
            source,
            execution_open,
            quantity,
            "2024-01-02T00:02:00+00:00",
        ),
    )


def _assert_failed_v1_migration_preserves_database(connection, expected_message):
    before = _capture_v1_virtual_state(connection)
    with pytest.raises(RuntimeError, match=expected_message):
        _migrate_virtual_schema(connection)
    assert _capture_v1_virtual_state(connection) == before


def test_v1_snapshot_with_null_run_is_reported_and_left_untouched(tmp_path):
    db_path = tmp_path / "v1-null-run-snapshot.sqlite3"
    create_v1_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        """INSERT INTO virtual_orders
           VALUES (13, NULL, 1, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                   '100', 10000, 10000, 0, NULL, NULL, 'key-13',
                   '2024-01-02T00:13:00+00:00', NULL)"""
    )
    connection.execute(
        """INSERT INTO virtual_order_bar_snapshots
           VALUES (13, '7203', 'yfinance', '1m', 'raw', ?, 100, 102, 99, 101,
                   1000, ?, 1)""",
        ("2024-01-02T00:00:00+00:00", "2024-01-02T00:01:00+00:00"),
    )
    connection.commit()
    try:
        _assert_failed_v1_migration_preserves_database(
            connection,
            "snapshot references an order with NULL run_id.*13",
        )
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("invalid_record", "expected_message"),
    [
        ("order-account", "order run/account mismatch.*13"),
        ("snapshot-identity", "snapshot/order/run identity mismatch.*13"),
        ("fill-symbol", "fill/order/run identity mismatch.*9"),
        ("fill-quantity", "fill/order/run identity mismatch.*9"),
        ("fill-settings", "fill/order/run identity mismatch.*9"),
        ("fill-invalid-price", "fill numeric/amount constraint violation.*9"),
    ],
)
def test_v1_composite_constraint_mismatch_is_reported_and_rolled_back(
    tmp_path, invalid_record, expected_message
):
    db_path = tmp_path / f"v1-invalid-{invalid_record}.sqlite3"
    create_v1_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    if invalid_record == "order-account":
        connection.execute(
            """INSERT INTO virtual_accounts
               VALUES (2, 'other', 100000, '2024-01-01T00:00:00+00:00')"""
        )
        _insert_v1_filled_order(connection, account_id=2)
    else:
        _insert_v1_filled_order(connection)
        if invalid_record == "snapshot-identity":
            connection.execute(
                """INSERT INTO virtual_order_bar_snapshots
                   VALUES (13, '6758', 'yfinance', '1m', 'raw', ?, 100, 102, 99,
                           101, 1000, ?, 1)""",
                ("2024-01-02T00:00:00+00:00", "2024-01-02T00:01:00+00:00"),
            )
        elif invalid_record == "fill-symbol":
            _insert_v1_fill(connection, symbol="6758")
        elif invalid_record == "fill-quantity":
            _insert_v1_fill(connection, quantity=200)
        elif invalid_record == "fill-settings":
            _insert_v1_fill(connection, source="other")
        else:
            _insert_v1_fill(connection, execution_open=-1)

    connection.commit()
    try:
        _assert_failed_v1_migration_preserves_database(
            connection, expected_message
        )
    finally:
        connection.close()


def test_v1_migration_failure_rolls_back_full_rebuild(tmp_path):
    db_path = tmp_path / "v1-rollback.sqlite3"
    create_v1_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    def deny_final_drop(action, arg1, arg2, database_name, trigger_name):
        if action == sqlite3.SQLITE_DROP_TABLE and arg1 == "virtual_orders_legacy":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_final_drop)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            _migrate_virtual_schema(connection)
    finally:
        connection.set_authorizer(None)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='virtual_orders'"
        ).fetchone() is not None
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='virtual_orders_legacy'"
        ).fetchone() is None
        assert tuple(connection.execute(
            "SELECT order_id, status, client_order_key FROM virtual_orders"
        ).fetchone()) == (12, "FILLED", "key-12")
        assert connection.execute(
            "SELECT open FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 100.12345678901235
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_fills"
        ).fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()


def test_phase1_market_data_is_unchanged_by_virtual_migration(tmp_path):
    db_path = tmp_path / "market.sqlite3"
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE observations (
            id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, symbol TEXT NOT NULL,
            price REAL NOT NULL, volume REAL, bid_price REAL, ask_price REAL,
            source TEXT NOT NULL DEFAULT 'csv', UNIQUE(timestamp, symbol, source)
        );
        CREATE TABLE candles (
            id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, interval_minutes INTEGER NOT NULL,
            bucket_start TEXT NOT NULL, open REAL NOT NULL, high REAL NOT NULL,
            low REAL NOT NULL, close REAL NOT NULL, volume REAL,
            observation_count INTEGER NOT NULL, source TEXT NOT NULL DEFAULT 'derived'
        );
        CREATE TABLE market_bars (
            symbol TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
            bar_start_utc TEXT NOT NULL, source TEXT NOT NULL, price_basis TEXT NOT NULL,
            open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
            volume REAL, adjusted_close REAL, fetched_at_utc TEXT NOT NULL,
            is_complete INTEGER NOT NULL,
            UNIQUE(symbol, timeframe, bar_start_utc, source, price_basis)
        );
        INSERT INTO observations VALUES (1, '2024-01-01T00:00:00Z', '7203', 10, 1, NULL, NULL, 'test');
        INSERT INTO candles VALUES (1, '7203', 1, '2024-01-01T00:00:00Z', 10, 11, 9, 10, 1, 1, 'test');
        INSERT INTO market_bars VALUES
            ('7203', '7203.T', '1m', '2024-01-01T00:00:00+00:00',
             'yfinance', 'raw', 10, 11, 9, 10, 100, NULL,
             '2024-01-01T00:01:00+00:00', 1);
        """
    )
    connection.commit()
    before = {
        table: connection.execute(
            f"SELECT sql FROM sqlite_master WHERE type='table' AND name='{table}'"
        ).fetchone()[0]
        for table in ("observations", "candles", "market_bars")
    }
    connection.close()

    migrated = connect(db_path)
    try:
        after = {
            table: migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            ).fetchone()[0]
            for table in before
        }
        assert after == before
        assert migrated.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
        assert migrated.execute("SELECT COUNT(*) FROM candles").fetchone()[0] == 1
        assert migrated.execute("SELECT COUNT(*) FROM market_bars").fetchone()[0] == 1
    finally:
        migrated.close()


def create_v2_database(db_path):
    create_legacy_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("BEGIN IMMEDIATE")
    _migrate_to_virtual_schema_v2(connection, 0)
    connection.execute("PRAGMA user_version = 2")
    connection.commit()
    connection.close()


def create_v3_database(db_path):
    create_v2_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("BEGIN IMMEDIATE")
    _ensure_instrument_classification_schema_v3(connection)
    connection.execute("PRAGMA user_version = 3")
    connection.commit()
    connection.close()


def create_v5_database(db_path):
    create_v3_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("BEGIN IMMEDIATE")
    _ensure_virtual_schema_v4(connection)
    _ensure_virtual_schema_v5(
        connection, recreate_terminal_order_trigger=False
    )
    connection.execute("PRAGMA user_version = 5")
    connection.commit()
    connection.close()


def insert_v5_data_release(connection):
    cursor = connection.execute(
        """INSERT INTO data_releases
           (source, document_id, official_url, retrieved_at_utc,
            file_sha256, dataset_kind, market_scope, product_scope,
            release_kind, completeness_status)
           VALUES (
               'JPX', 'release-v5', 'https://example.test/release',
               '2026-12-03T00:00:00+00:00', ?, 'COMMON_STOCK_UNIVERSE',
               'TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
               'COMPLETE_SNAPSHOT', 'UNVERIFIED'
           )""",
        ("a" * 64,),
    )
    return cursor.lastrowid


def insert_v3_run(connection):
    cursor = connection.execute(
        """INSERT INTO virtual_runs
           (account_id, run_status, strategy_version, source, timeframe,
            price_basis, calendar_version, fee_slippage_tick_config_json,
            config_hash, created_at_utc, completed_at_utc)
           VALUES (1, 'CREATED', 'strategy-v1', 'yfinance', '5m', 'raw',
                   'calendar-v1', '{}', ?, '2024-01-02T00:00:00+00:00', NULL)""",
        ("a" * 64,),
    )
    return cursor.lastrowid


def test_v2_migration_adds_instrument_schema_without_changing_existing_data(
    tmp_path,
):
    db_path = tmp_path / "v2.sqlite3"
    create_v2_database(db_path)

    connection = connect(db_path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert "started_at_utc" in {
            row["name"]
            for row in connection.execute("PRAGMA table_info(virtual_runs)")
        }
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        } >= INSTRUMENT_SCHEMA_TABLES
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        } >= INSTRUMENT_SCHEMA_INDEXES
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        } >= INSTRUMENT_SCHEMA_TRIGGERS
        assert [
            tuple(row)
            for row in connection.execute(
                "SELECT order_id, account_id, symbol FROM virtual_orders "
                "ORDER BY order_id"
            )
        ] == [(7, 1, "7203"), (9, 1, "6758"), (10, 1, "9984")]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()


def test_v2_migration_failure_rolls_back_all_new_schema_objects(tmp_path):
    db_path = tmp_path / "v2-rollback.sqlite3"
    create_v2_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    before_schema = [
        tuple(row)
        for row in connection.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
        )
    ]
    before_orders = [
        tuple(row)
        for row in connection.execute(
            "SELECT * FROM virtual_orders ORDER BY order_id"
        )
    ]

    def deny_classification_table(action, arg1, arg2, database_name, trigger_name):
        if action == sqlite3.SQLITE_CREATE_TABLE and arg1 == "instrument_classifications":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_classification_table)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            _migrate_virtual_schema(connection)
    finally:
        connection.set_authorizer(None)

    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        assert [
            tuple(row)
            for row in connection.execute(
                """SELECT type, name, sql FROM sqlite_master
                   WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
            )
        ] == before_schema
        assert [
            tuple(row)
            for row in connection.execute(
                "SELECT * FROM virtual_orders ORDER BY order_id"
            )
        ] == before_orders
        assert {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }.isdisjoint(INSTRUMENT_SCHEMA_TABLES)
    finally:
        connection.close()


def test_existing_v3_database_adds_supplemental_triggers_without_rebuilding_tables(
    tmp_path,
):
    db_path = tmp_path / "existing-v3.sqlite3"
    create_v3_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    run_id = insert_v3_run(connection)
    connection.execute(
        """INSERT INTO instruments
           (product_type, market_scope, active_from, active_to,
            created_at_utc)
           VALUES ('DOMESTIC_COMMON_STOCK', 'TSE_ALL_MARKETS',
                   '2026-10-01', '2026-11-01', '2026-11-28T00:00:00+00:00')"""
    )
    instrument_rootpage = connection.execute(
        "SELECT rootpage FROM sqlite_master "
        "WHERE type = 'table' AND name = 'instruments'"
    ).fetchone()[0]
    supplemental_triggers = {
        "trg_instruments_immutable_attributes",
        "trg_instruments_active_period_consistency",
        "trg_instrument_symbols_instrument_period",
        "trg_instrument_symbols_instrument_period_update",
        "trg_classification_batches_no_overlap_insert",
        "trg_classification_batches_no_overlap_update",
        *{
            f"trg_{table}_date_format_{event}"
            for table in (
                "data_releases",
                "instruments",
                "instrument_symbols",
                "classification_batches",
                "instrument_classifications",
                "classification_evidence",
            )
            for event in ("insert", "update")
        },
    }
    for trigger in supplemental_triggers:
        connection.execute(f'DROP TRIGGER "{trigger}"')
    connection.commit()
    connection.close()

    migrated = connect(db_path)
    try:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == 6
        assert "started_at_utc" in {
            row["name"]
            for row in migrated.execute("PRAGMA table_info(virtual_runs)")
        }
        assert tuple(
            migrated.execute(
                "SELECT run_status, created_at_utc, started_at_utc "
                "FROM virtual_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        ) == ("CREATED", "2024-01-02T00:00:00+00:00", None)
        assert migrated.execute(
            "SELECT product_type FROM instruments WHERE instrument_id = 1"
        ).fetchone()[0] == "DOMESTIC_COMMON_STOCK"
        assert migrated.execute(
            "SELECT rootpage FROM sqlite_master "
            "WHERE type = 'table' AND name = 'instruments'"
        ).fetchone()[0] == instrument_rootpage
        assert supplemental_triggers <= {
            row["name"]
            for row in migrated.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
    finally:
        migrated.close()


def test_v3_migration_failure_rolls_back_started_at_column_and_data(tmp_path):
    db_path = tmp_path / "v3-rollback.sqlite3"
    create_v3_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    run_id = insert_v3_run(connection)
    connection.commit()
    before_schema = [
        tuple(row)
        for row in connection.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
        )
    ]

    def deny_alter_table(
        action, _arg1, _arg2, _database_name, _trigger_name
    ):
        if action == sqlite3.SQLITE_ALTER_TABLE:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_alter_table)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            _migrate_virtual_schema(connection)
    finally:
        connection.set_authorizer(None)

    try:
        assert not connection.in_transaction
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        assert [
            tuple(row)
            for row in connection.execute(
                """SELECT type, name, sql FROM sqlite_master
                   WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
            )
        ] == before_schema
        assert "started_at_utc" not in {
            row["name"]
            for row in connection.execute("PRAGMA table_info(virtual_runs)")
        }
        assert tuple(
            connection.execute(
                "SELECT run_id, run_status FROM virtual_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        ) == (run_id, "CREATED")
    finally:
        connection.close()


def test_v4_migration_reads_version_after_lock_and_skips_legacy_upgrade(
    tmp_path, monkeypatch
):
    connection = connect(tmp_path / "v3-concurrent-startup.sqlite3")
    statements = []
    connection.set_trace_callback(statements.append)

    def unexpected_legacy_upgrade(*args, **kwargs):
        raise AssertionError("a v3 database must not run the legacy upgrade")

    monkeypatch.setattr(
        "stock_simulator.db._migrate_to_virtual_schema_v2",
        unexpected_legacy_upgrade,
    )
    try:
        _migrate_virtual_schema(connection)
        normalized = [statement.strip().upper() for statement in statements]
        assert normalized.index("BEGIN IMMEDIATE") < normalized.index(
            "PRAGMA USER_VERSION"
        )
        assert not any(
            statement.startswith(
                "DROP TRIGGER IF EXISTS TRG_VIRTUAL_ORDERS_TERMINAL_IMMUTABLE"
            )
            for statement in normalized
        )
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
    finally:
        connection.set_trace_callback(None)
        connection.close()


def test_v4_migration_failure_restores_old_trigger_and_schema(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "v4-rollback.sqlite3"
    create_v3_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("BEGIN IMMEDIATE")
    _ensure_virtual_schema_v4(connection)
    connection.execute(
        "DROP TRIGGER IF EXISTS trg_virtual_orders_terminal_immutable"
    )
    connection.execute(
        """
        CREATE TRIGGER trg_virtual_orders_terminal_immutable
        BEFORE UPDATE ON virtual_orders
        WHEN OLD.status != 'PENDING'
            OR NEW.status NOT IN ('CANCELLED', 'FILLED', 'EXPIRED')
        BEGIN
            SELECT RAISE(
                ABORT,
                'only PENDING orders may transition to a terminal state'
            );
        END
        """
    )
    connection.execute("PRAGMA user_version = 4")
    connection.commit()

    before_schema = [
        tuple(row)
        for row in connection.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
        )
    ]
    old_trigger_sql = connection.execute(
        """SELECT sql FROM sqlite_master
           WHERE type='trigger'
             AND name='trg_virtual_orders_terminal_immutable'"""
    ).fetchone()["sql"]

    def fail_creating_virtual_order_triggers(_connection, **_kwargs):
        raise RuntimeError("forced v5 trigger creation failure")

    monkeypatch.setattr(
        "stock_simulator.db._create_virtual_order_triggers",
        fail_creating_virtual_order_triggers,
    )
    try:
        with pytest.raises(
            RuntimeError, match="forced v5 trigger creation failure"
        ):
            _migrate_virtual_schema(connection)

        assert not connection.in_transaction
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        assert [
            tuple(row)
            for row in connection.execute(
                """SELECT type, name, sql FROM sqlite_master
                   WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
            )
        ] == before_schema
        assert connection.execute(
            """SELECT sql FROM sqlite_master
               WHERE type='trigger'
                 AND name='trg_virtual_orders_terminal_immutable'"""
        ).fetchone()["sql"] == old_trigger_sql
        assert "fill_id" not in {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(virtual_cash_ledger)"
            )
        }
    finally:
        connection.close()


def test_v4_migration_recreates_terminal_trigger_for_rejected_transition(
    tmp_path,
):
    db_path = tmp_path / "v4-terminal-trigger.sqlite3"
    connection = connect(db_path)
    try:
        connection.execute(
            "DROP TRIGGER IF EXISTS trg_virtual_orders_terminal_immutable"
        )
        connection.execute(
            """
            CREATE TRIGGER trg_virtual_orders_terminal_immutable
            BEFORE UPDATE ON virtual_orders
            WHEN OLD.status != 'PENDING'
                OR NEW.status NOT IN ('CANCELLED', 'FILLED', 'EXPIRED')
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'only PENDING orders may transition to a terminal state'
                );
            END
            """
        )
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
    finally:
        connection.close()

    connection = connect(db_path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6

        trigger_sql = connection.execute(
            """SELECT sql FROM sqlite_master
               WHERE type='trigger'
                 AND name='trg_virtual_orders_terminal_immutable'"""
        ).fetchone()["sql"].upper()
        assert "NEW.STATUS = 'REJECTED'" in trigger_sql
        assert "NEW.REJECTION_REASON" in trigger_sql
        assert "NEW.RESERVED_CASH_YEN != 0" in trigger_sql
        assert "NEW.RESERVED_QUANTITY != 0" in trigger_sql

        account = connection.execute(
            """INSERT INTO virtual_accounts
               (account_key, initial_cash_yen, created_at_utc)
               VALUES ('default', 100000, '2024-01-02T00:00:00+00:00')"""
        ).lastrowid
        connection.execute(
            """INSERT INTO virtual_cash_ledger
               (account_id, entry_type, amount_yen, idempotency_key,
                created_at_utc)
               VALUES (?, 'INITIAL_DEPOSIT', 100000, 'initial-deposit',
                       '2024-01-02T00:00:00+00:00')""",
            (account,),
        )
        order_id = connection.execute(
            """INSERT INTO virtual_orders
               (account_id, symbol, side, order_type, quantity, lot_size,
                status, reference_price, estimated_cash_yen,
                reserved_cash_yen, reserved_quantity, created_at_utc)
               VALUES (?, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '100', 10000, 10000, 0,
                       '2024-01-02T00:00:00+00:00')""",
            (account,),
        ).lastrowid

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

        for reason, reserved_cash, reserved_quantity in (
            ("", 0, 0),
            ("insufficient buying power", 1, 0),
            ("insufficient buying power", 0, 1),
        ):
            retry_id = connection.execute(
                """INSERT INTO virtual_orders
                   (account_id, symbol, side, order_type, quantity, lot_size,
                    status, reference_price, estimated_cash_yen,
                    reserved_cash_yen, reserved_quantity, created_at_utc)
                   VALUES (?, '6758', 'BUY', 'MARKET', 100, 100, 'PENDING',
                           '100', 10000, 10000, 0,
                           '2024-01-02T00:00:00+00:00')""",
                (account,),
            ).lastrowid
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    """UPDATE virtual_orders
                       SET status='REJECTED', rejection_reason=?,
                           reserved_cash_yen=?, reserved_quantity=?
                       WHERE order_id=?""",
                    (reason, reserved_cash, reserved_quantity, retry_id),
                )

        filled_id = connection.execute(
            """INSERT INTO virtual_orders
               (account_id, symbol, side, order_type, quantity, lot_size,
                status, reference_price, estimated_cash_yen,
                reserved_cash_yen, reserved_quantity, created_at_utc)
               VALUES (?, '9984', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '100', 10000, 10000, 0,
                       '2024-01-02T00:00:00+00:00')""",
            (account,),
        ).lastrowid
        connection.execute(
            """UPDATE virtual_orders
               SET status='FILLED', reserved_cash_yen=0,
                   reserved_quantity=0
               WHERE order_id=?""",
            (filled_id,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE virtual_orders SET reserved_cash_yen=1 "
                "WHERE order_id=?",
                (filled_id,),
            )

        cancelled_id = connection.execute(
            """INSERT INTO virtual_orders
               (account_id, symbol, side, order_type, quantity, lot_size,
                status, reference_price, estimated_cash_yen,
                reserved_cash_yen, reserved_quantity, created_at_utc)
               VALUES (?, '9984', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '100', 10000, 10000, 0,
                       '2024-01-02T00:00:00+00:00')""",
            (account,),
        ).lastrowid
        connection.execute(
            """UPDATE virtual_orders
               SET status='CANCELLED',
                   reserved_cash_yen=0, reserved_quantity=0,
                   cancelled_at_utc='2024-01-02T00:01:00+00:00'
               WHERE order_id=?""",
            (cancelled_id,),
        )
        assert connection.execute(
            "SELECT status FROM virtual_orders WHERE order_id=?",
            (cancelled_id,),
        ).fetchone()["status"] == "CANCELLED"

        expired_id = connection.execute(
            """INSERT INTO virtual_orders
               (account_id, symbol, side, order_type, quantity, lot_size,
                status, reference_price, estimated_cash_yen,
                reserved_cash_yen, reserved_quantity, created_at_utc)
               VALUES (?, '9984', 'BUY', 'MARKET', 100, 100, 'PENDING',
                       '100', 10000, 10000, 0,
                       '2024-01-02T00:00:00+00:00')""",
            (account,),
        ).lastrowid
        connection.execute(
            """UPDATE virtual_orders
               SET status='EXPIRED',
                   reserved_cash_yen=0, reserved_quantity=0
               WHERE order_id=?""",
            (expired_id,),
        )
        assert connection.execute(
            "SELECT status FROM virtual_orders WHERE order_id=?",
            (expired_id,),
        ).fetchone()["status"] == "EXPIRED"
    finally:
        connection.close()


def test_unsupported_schema_version_is_rejected_after_lock_and_rolled_back(
    tmp_path,
):
    connection = connect(tmp_path / "unsupported-version.sqlite3")
    connection.execute("PRAGMA user_version = 7")
    connection.commit()
    try:
        with pytest.raises(RuntimeError, match="newer than supported"):
            _migrate_virtual_schema(connection)
        assert not connection.in_transaction
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
    finally:
        connection.close()


def test_v5_migration_adds_release_format_fields_without_changing_release_data(
    tmp_path,
):
    db_path = tmp_path / "v5-release-format.sqlite3"
    create_v5_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    release_id = insert_v5_data_release(connection)
    connection.commit()
    before_release = tuple(
        connection.execute(
            """SELECT source, document_id, file_sha256, dataset_kind,
                      market_scope, product_scope
               FROM data_releases WHERE release_id = ?""",
            (release_id,),
        ).fetchone()
    )
    before_indexes = {
        row["name"]
        for row in connection.execute("PRAGMA index_list(data_releases)")
    }

    try:
        _migrate_virtual_schema(connection)

        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(data_releases)")
        }
        assert {"format_id", "format_version"} <= columns
        release = connection.execute(
            """SELECT source, document_id, file_sha256, dataset_kind,
                      market_scope, product_scope, format_id, format_version
               FROM data_releases WHERE release_id = ?""",
            (release_id,),
        ).fetchone()
        assert tuple(release[:6]) == before_release
        assert tuple(release[6:]) == (None, None)
        assert before_indexes <= {
            row["name"]
            for row in connection.execute("PRAGMA index_list(data_releases)")
        }
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not connection.in_transaction
    finally:
        connection.close()


def test_v5_format_migration_failure_rolls_back_columns_triggers_and_data(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "v5-release-format-rollback.sqlite3"
    create_v5_database(db_path)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    release_id = insert_v5_data_release(connection)
    connection.commit()
    before_schema = [
        tuple(row)
        for row in connection.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
        )
    ]

    original_migration = db_module._ensure_data_release_format_schema_v6

    def fail_after_schema_changes(conn):
        original_migration(conn)
        raise RuntimeError("forced v6 migration failure")

    monkeypatch.setattr(
        db_module,
        "_ensure_data_release_format_schema_v6",
        fail_after_schema_changes,
    )
    try:
        with pytest.raises(RuntimeError, match="forced v6"):
            _migrate_virtual_schema(connection)

        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
        assert not connection.in_transaction
        assert [
            tuple(row)
            for row in connection.execute(
                """SELECT type, name, sql FROM sqlite_master
                   WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
            )
        ] == before_schema
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(data_releases)")
        }
        assert "format_id" not in columns
        assert "format_version" not in columns
        assert tuple(
            connection.execute(
                "SELECT source, document_id, file_sha256 "
                "FROM data_releases WHERE release_id = ?",
                (release_id,),
            ).fetchone()
        ) == (
            "JPX",
            "release-v5",
            "a" * 64,
        )
    finally:
        connection.close()
