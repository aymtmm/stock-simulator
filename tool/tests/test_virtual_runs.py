import sqlite3
from datetime import datetime, timezone

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.accounts import VirtualAccountRepository
from stock_simulator.virtual.models import (
    VirtualRunSettings,
    VirtualRunStatus,
)
from stock_simulator.virtual.run_repository import (
    VirtualRunNotFoundError,
    VirtualRunStateError,
)
from stock_simulator.virtual.run_service import (
    PendingOrdersError,
    VirtualRunAccountMismatchError,
    VirtualRunService,
)


RUN_SETTINGS = VirtualRunSettings(
    strategy_version="strategy-v1",
    source="yfinance",
    timeframe="5m",
    price_basis="raw",
    calendar_version="calendar-v1",
    fee_slippage_tick_config_json='{"buy_fee_rate":"0","sell_fee_rate":"0"}',
)


def create_service(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    VirtualAccountRepository(connection).initialize("account-a")
    service = VirtualRunService(connection)
    return connection, service


def test_run_creation_retrieval_and_hash_recalculation(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        run = service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        retrieved = service.get_run(run_id=run.run_id, account_key="account-a")

        assert retrieved == run
        assert run.run_status is VirtualRunStatus.CREATED
        assert run.started_at_utc is None
        assert len(run.config_hash) == 64
        assert connection.execute(
            "SELECT config_hash FROM virtual_runs WHERE run_id = ?",
            (run.run_id,),
        ).fetchone()["config_hash"] == run.config_hash
    finally:
        connection.close()


def test_same_settings_create_distinct_runs(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        first = service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        second = service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        assert first.run_id != second.run_id
        assert first.config_hash == second.config_hash
    finally:
        connection.close()


def test_create_and_access_reject_missing_or_mismatched_accounts(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        VirtualAccountRepository(connection).initialize("account-b")
        run = service.create_run(account_key="account-a", settings=RUN_SETTINGS)

        with pytest.raises(ValueError, match="account not found"):
            service.create_run(account_key="missing", settings=RUN_SETTINGS)
        with pytest.raises(VirtualRunAccountMismatchError):
            service.get_run(run_id=run.run_id, account_key="account-b")
        with pytest.raises(VirtualRunNotFoundError):
            service.get_run(run_id=999, account_key="account-a")
    finally:
        connection.close()


def test_run_lifecycle_and_duplicate_transitions(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        run = service.create_run(account_key="account-a", settings=RUN_SETTINGS)

        started = service.start_run(run_id=run.run_id, account_key="account-a")
        assert started.run_status is VirtualRunStatus.RUNNING
        assert started.started_at_utc is not None
        assert started.started_at_utc.tzinfo is not None
        with pytest.raises(VirtualRunStateError, match="CREATED"):
            service.start_run(run_id=run.run_id, account_key="account-a")

        completed = service.complete_run(
            run_id=run.run_id, account_key="account-a"
        )
        assert completed.run_status is VirtualRunStatus.COMPLETED
        assert completed.completed_at_utc is not None
        assert completed.started_at_utc is not None
        assert completed.completed_at_utc >= completed.started_at_utc
        with pytest.raises(VirtualRunStateError, match="RUNNING"):
            service.complete_run(run_id=run.run_id, account_key="account-a")
    finally:
        connection.close()


def test_run_can_fail_before_or_after_start(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        created = service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        failed_before_start = service.fail_run(
            run_id=created.run_id, account_key="account-a"
        )
        assert failed_before_start.run_status is VirtualRunStatus.FAILED
        assert failed_before_start.started_at_utc is None
        assert failed_before_start.completed_at_utc is not None
        with pytest.raises(VirtualRunStateError):
            service.fail_run(run_id=created.run_id, account_key="account-a")

        running = service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        started = service.start_run(run_id=running.run_id, account_key="account-a")
        failed = service.fail_run(run_id=running.run_id, account_key="account-a")
        assert failed.run_status is VirtualRunStatus.FAILED
        assert failed.started_at_utc == started.started_at_utc
        assert failed.completed_at_utc is not None
    finally:
        connection.close()


def test_run_completion_is_rejected_when_pending_orders_exist(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        run = service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        service.start_run(run_id=run.run_id, account_key="account-a")
        with connection:
            connection.execute(
                """INSERT INTO virtual_orders
                   (run_id, account_id, symbol, side, order_type, quantity, lot_size,
                    status, reference_price, estimated_cash_yen, reserved_cash_yen,
                    reserved_quantity, created_at_utc)
                   VALUES (?, ?, '7203', 'BUY', 'MARKET', 100, 100, 'PENDING',
                           '100', 10000, 10000, 0, ?)""",
                (run.run_id, run.account_id, datetime.now(timezone.utc).isoformat()),
            )

        with pytest.raises(PendingOrdersError, match="pending orders"):
            service.complete_run(run_id=run.run_id, account_key="account-a")

        current = service.get_run(run_id=run.run_id, account_key="account-a")
        assert current.run_status is VirtualRunStatus.RUNNING
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders WHERE run_id = ? AND status = 'PENDING'",
            (run.run_id,),
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_run_creation_rolls_back_if_repository_fails_after_insert(
    tmp_path, monkeypatch
):
    connection, service = create_service(tmp_path)
    original_create = service._runs.create

    def insert_then_fail(**kwargs):
        original_create(**kwargs)
        raise RuntimeError("injected repository failure")

    monkeypatch.setattr(service._runs, "create", insert_then_fail)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            service.create_run(account_key="account-a", settings=RUN_SETTINGS)
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_runs"
        ).fetchone()[0] == 0
        assert not connection.in_transaction
    finally:
        connection.close()


def test_run_repository_rejects_nonexistent_account_id(tmp_path):
    connection = connect(tmp_path / "market.sqlite3")
    try:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(
                """INSERT INTO virtual_runs
                   (account_id, run_status, strategy_version, source, timeframe,
                    price_basis, calendar_version, fee_slippage_tick_config_json,
                    config_hash, created_at_utc)
                   VALUES (999, 'CREATED', 'strategy-v1', 'yfinance', '5m',
                           'raw', 'calendar-v1', '{}', ?, ?)""",
                ("0" * 64, datetime.now(timezone.utc).isoformat()),
            )
    finally:
        connection.close()
