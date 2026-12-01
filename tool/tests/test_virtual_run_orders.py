from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Event
from concurrent.futures import ThreadPoolExecutor

import pytest

from stock_simulator.db import connect
from stock_simulator.market_bar_repository import MarketBarRepository
from stock_simulator.market_bars import MarketBar
from stock_simulator.virtual.accounts import VirtualAccountRepository
from stock_simulator.virtual.models import (
    VirtualRunSettings,
)
from stock_simulator.virtual.order_service import (
    DecisionBarNotFoundError,
    OrderIdempotencyConflictError,
    VirtualOrderService,
)
from stock_simulator.virtual.orders import OrderStatus
from stock_simulator.virtual.records_repository import (
    VirtualTradingRecordRepository,
)
from stock_simulator.virtual.run_service import (
    PendingOrdersError,
    VirtualRunAccountMismatchError,
    VirtualRunService,
)
from stock_simulator.virtual.run_repository import VirtualRunStateError


BAR_START = datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc)
BAR_FETCHED = datetime(2026, 11, 27, 0, 2, tzinfo=timezone.utc)


class FixedPositionProvider:
    def get_quantity(self, account_id, symbol):
        if account_id <= 0 or not symbol:
            raise ValueError("account_id and symbol are required")
        return 100


def create_context(tmp_path, *, cash=100_000, price_basis="raw"):
    connection = connect(tmp_path / "market.sqlite3")
    accounts = VirtualAccountRepository(connection)
    accounts.initialize("account-a", initial_cash_yen=cash)
    runs = VirtualRunService(connection)
    run = runs.create_run(
        account_key="account-a",
        settings=run_settings(price_basis),
    )
    order_service = VirtualOrderService(
        connection, position_provider=FixedPositionProvider()
    )
    return connection, runs, run, order_service


def run_settings(price_basis="raw"):
    return VirtualRunSettings(
        strategy_version="strategy-v1",
        source="yfinance",
        timeframe="1m",
        price_basis=price_basis,
        calendar_version="calendar-v1",
        fee_slippage_tick_config_json='{"buy_fee_rate":"0","sell_fee_rate":"0"}',
    )


def add_bar(
    connection,
    *,
    bar_start_utc=BAR_START,
    is_complete=True,
    close=103.0,
):
    MarketBarRepository(connection).upsert_many(
        [
            MarketBar(
                symbol="7203",
                source_symbol="7203.T",
                source="yfinance",
                timeframe="1m",
                bar_start_utc=bar_start_utc,
                open=100.0,
                high=106.0,
                low=99.0,
                close=close,
                volume=1200.0,
                price_basis="raw",
                fetched_at_utc=BAR_FETCHED,
                is_complete=is_complete,
            )
        ]
    )


def start_run(run_service, run):
    return run_service.start_run(
        run_id=run.run_id, account_key="account-a"
    )


@pytest.mark.parametrize(
    ("side", "expected_reserved_cash", "expected_reserved_quantity"),
    [
        ("BUY", 10_300, 0),
        ("SELL", 0, 100),
    ],
)
def test_run_order_saves_exact_complete_decision_bar_snapshot(
    tmp_path,
    side,
    expected_reserved_cash,
    expected_reserved_quantity,
):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)

        order, created = service.place_run_order(
            account_key="account-a",
            run_id=run.run_id,
            symbol="7203",
            side=side,
            quantity=100,
            decision_bar_start_utc=BAR_START,
            decision_id="decision-1",
        )
        snapshot = VirtualTradingRecordRepository(
            connection
        ).get_order_bar_snapshot(order.order_id)

        assert created is True
        assert order.status is OrderStatus.PENDING
        assert order.run_id == run.run_id
        assert order.account_id == run.account_id
        assert order.symbol == "7203"
        assert order.reference_price == "103"
        assert order.reserved_cash_yen == expected_reserved_cash
        assert order.reserved_quantity == expected_reserved_quantity
        assert snapshot is not None
        assert snapshot.order_id == order.order_id
        assert snapshot.symbol == order.symbol
        assert (snapshot.source, snapshot.timeframe, snapshot.price_basis) == (
            run.source,
            run.timeframe,
            run.price_basis,
        )
        assert snapshot.bar_start_utc == BAR_START
        assert (snapshot.open, snapshot.high, snapshot.low, snapshot.close) == (
            100,
            106,
            99,
            103,
        )
        assert snapshot.volume == 1200
        assert snapshot.fetched_at_utc == BAR_FETCHED
        assert snapshot.is_complete is True
    finally:
        connection.close()


@pytest.mark.parametrize("status", ["CREATED", "COMPLETED", "FAILED"])
def test_new_run_order_requires_running_run(tmp_path, status):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        if status != "CREATED":
            start_run(run_service, run)
            if status == "COMPLETED":
                run_service.complete_run(
                    run_id=run.run_id, account_key="account-a"
                )
            else:
                run_service.fail_run(run_id=run.run_id, account_key="account-a")
        add_bar(connection)

        with pytest.raises(VirtualRunStateError, match="RUNNING"):
            service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
            )

        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_run_order_rejects_another_accounts_run(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        VirtualAccountRepository(connection).initialize("account-b")
        start_run(run_service, run)

        with pytest.raises(VirtualRunAccountMismatchError):
            service.place_run_order(
                account_key="account-b",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
            )
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_run_order_rejects_non_raw_price_basis(tmp_path):
    connection, run_service, run, service = create_context(
        tmp_path, price_basis="adjusted"
    )
    try:
        start_run(run_service, run)

        with pytest.raises(ValueError, match="price_basis='raw'"):
            service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
            )
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
    finally:
        connection.close()


@pytest.mark.parametrize("is_complete", [False, None])
def test_missing_or_incomplete_decision_bar_leaves_no_order_or_reservation(
    tmp_path, is_complete
):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        if is_complete is not None:
            add_bar(connection, is_complete=is_complete)

        with pytest.raises(DecisionBarNotFoundError):
            service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
            )

        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COALESCE(SUM(reserved_cash_yen), 0) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert not connection.in_transaction
    finally:
        connection.close()


def test_snapshot_failure_rolls_back_order_and_reservation(tmp_path, monkeypatch):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)

        def fail_snapshot(snapshot):
            if snapshot.order_id <= 0:
                raise ValueError("snapshot order_id must be positive")
            raise RuntimeError("injected snapshot failure")

        monkeypatch.setattr(
            service._records, "insert_order_bar_snapshot", fail_snapshot
        )
        with pytest.raises(RuntimeError, match="injected snapshot failure"):
            service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
                client_order_key="atomic-order",
            )

        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COALESCE(SUM(reserved_cash_yen), 0) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert not connection.in_transaction
    finally:
        connection.close()


def test_run_order_client_key_retry_returns_saved_snapshot_once(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        arguments = {
            "account_key": "account-a",
            "run_id": run.run_id,
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "decision_bar_start_utc": BAR_START,
            "decision_id": "decision-1",
            "client_order_key": "run-order-1",
        }

        first, created = service.place_run_order(**arguments)
        retry, retry_created = service.place_run_order(**arguments)

        assert created is True
        assert retry_created is False
        assert retry == first
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT SUM(reserved_cash_yen) FROM virtual_orders"
        ).fetchone()[0] == 10_300
    finally:
        connection.close()


@pytest.mark.parametrize(
    "changed",
    [
        {"quantity": 200},
        {"symbol": "6758"},
        {"side": "SELL"},
        {"decision_id": "different-decision"},
        {"decision_bar_start_utc": datetime(2026, 11, 27, 0, 1, tzinfo=timezone.utc)},
    ],
)
def test_run_order_client_key_rejects_changed_request(tmp_path, changed):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        other_run = run_service.create_run(
            account_key="account-a", settings=run_settings()
        )
        start_run(run_service, other_run)
        arguments = {
            "account_key": "account-a",
            "run_id": run.run_id,
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "decision_bar_start_utc": BAR_START,
            "decision_id": "decision-1",
            "client_order_key": "run-order-conflict",
        }
        service.place_run_order(**arguments)

        with pytest.raises(OrderIdempotencyConflictError):
            service.place_run_order(**(arguments | changed))
    finally:
        connection.close()


def test_run_order_client_key_conflicts_when_run_id_changes(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        other_run = run_service.create_run(
            account_key="account-a", settings=run_settings()
        )
        start_run(run_service, other_run)
        arguments = {
            "account_key": "account-a",
            "run_id": run.run_id,
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "decision_bar_start_utc": BAR_START,
            "client_order_key": "run-order-run-conflict",
        }
        service.place_run_order(**arguments)

        with pytest.raises(OrderIdempotencyConflictError):
            service.place_run_order(**{**arguments, "run_id": other_run.run_id})
    finally:
        connection.close()


def test_client_key_retry_is_allowed_after_run_completion(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        arguments = {
            "account_key": "account-a",
            "run_id": run.run_id,
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "decision_bar_start_utc": BAR_START,
            "client_order_key": "terminal-retry",
        }
        order, _ = service.place_run_order(**arguments)
        service.cancel_order(order.order_id)
        run_service.complete_run(run_id=run.run_id, account_key="account-a")

        retry, created = service.place_run_order(**arguments)

        assert created is False
        assert retry.order_id == order.order_id
        assert retry.status is OrderStatus.CANCELLED
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_run_order_without_key_deduplicates_only_same_run_and_decision_bar(
    tmp_path,
):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        later_bar_start = datetime(2026, 11, 27, 0, 1, tzinfo=timezone.utc)
        add_bar(connection)
        add_bar(connection, bar_start_utc=later_bar_start)
        other_run = run_service.create_run(
            account_key="account-a", settings=run_settings()
        )
        start_run(run_service, other_run)
        arguments = {
            "account_key": "account-a",
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "decision_bar_start_utc": BAR_START,
        }

        first, first_created = service.place_run_order(
            run_id=run.run_id, **arguments
        )
        retry, retry_created = service.place_run_order(
            run_id=run.run_id, **arguments
        )
        later, later_created = service.place_run_order(
            run_id=run.run_id,
            **{**arguments, "decision_bar_start_utc": later_bar_start},
        )
        other_run_order, other_run_created = service.place_run_order(
            run_id=other_run.run_id, **arguments
        )

        assert first_created is True
        assert retry_created is False
        assert retry.order_id == first.order_id
        assert later_created is True
        assert other_run_created is True
        assert len(
            {first.order_id, later.order_id, other_run_order.order_id}
        ) == 3
    finally:
        connection.close()


def test_run_order_does_not_deduplicate_an_identical_runless_order(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        legacy_order, _ = service.place_order(
            account_key="account-a",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=103,
        )

        run_order, created = service.place_run_order(
            account_key="account-a",
            run_id=run.run_id,
            symbol="7203",
            side="BUY",
            quantity=100,
            decision_bar_start_utc=BAR_START,
        )

        assert created is True
        assert legacy_order.run_id is None
        assert run_order.run_id == run.run_id
        assert run_order.order_id != legacy_order.order_id
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_runless_order_does_not_deduplicate_an_identical_run_order(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        run_order, _ = service.place_run_order(
            account_key="account-a",
            run_id=run.run_id,
            symbol="7203",
            side="BUY",
            quantity=100,
            decision_bar_start_utc=BAR_START,
        )

        runless_order, created = service.place_order(
            account_key="account-a",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=103,
        )

        assert created is True
        assert run_order.run_id == run.run_id
        assert runless_order.run_id is None
        assert runless_order.order_id != run_order.order_id
    finally:
        connection.close()


def test_runless_client_key_cannot_replay_a_run_order(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        service.place_run_order(
            account_key="account-a",
            run_id=run.run_id,
            symbol="7203",
            side="BUY",
            quantity=100,
            decision_bar_start_utc=BAR_START,
            client_order_key="shared-key",
        )

        with pytest.raises(OrderIdempotencyConflictError):
            service.place_order(
                account_key="account-a",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=103,
                client_order_key="shared-key",
            )
    finally:
        connection.close()


def test_rejected_run_order_also_saves_decision_snapshot(tmp_path):
    connection, run_service, run, service = create_context(tmp_path, cash=1_000)
    try:
        start_run(run_service, run)
        add_bar(connection)

        order, created = service.place_run_order(
            account_key="account-a",
            run_id=run.run_id,
            symbol="7203",
            side="BUY",
            quantity=100,
            decision_bar_start_utc=BAR_START,
        )

        assert created is True
        assert order.status is OrderStatus.REJECTED
        assert order.reserved_cash_yen == 0
        assert order.reference_price == "103"
        assert VirtualTradingRecordRepository(
            connection
        ).get_order_bar_snapshot(order.order_id) is not None
    finally:
        connection.close()


def test_runless_order_api_still_creates_order_without_snapshot(tmp_path):
    connection, _, _, service = create_context(tmp_path)
    try:
        order, created = service.place_order(
            account_key="account-a",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=100,
        )

        assert created is True
        assert order.run_id is None
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 0
    finally:
        connection.close()


@pytest.mark.parametrize(
    "decision_bar_start_utc",
    [
        datetime(2026, 11, 27, 0, 0),
        datetime(2026, 11, 27, 9, 0, tzinfo=timezone(timedelta(hours=9))),
    ],
)
def test_decision_bar_start_must_be_utc_aware(tmp_path, decision_bar_start_utc):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        with pytest.raises(ValueError, match="decision_bar_start_utc"):
            service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=decision_bar_start_utc,
            )
    finally:
        connection.close()


def test_unexpected_snapshot_constraint_failure_rolls_back_transaction(tmp_path):
    connection, run_service, run, service = create_context(tmp_path)
    try:
        start_run(run_service, run)
        add_bar(connection)
        connection.execute(
            """CREATE TRIGGER reject_snapshot
               BEFORE INSERT ON virtual_order_bar_snapshots
               BEGIN SELECT RAISE(ABORT, 'snapshot rejected'); END"""
        )
        with pytest.raises(sqlite3.IntegrityError):
            service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
            )
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COALESCE(SUM(reserved_cash_yen), 0) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert not connection.in_transaction
    finally:
        connection.close()


def test_run_completion_serializes_with_order_and_snapshot_creation(tmp_path):
    connection, run_service, run, _ = create_context(tmp_path)
    start_run(run_service, run)
    add_bar(connection)
    db_path = tmp_path / "market.sqlite3"
    connection.close()

    order_has_write_lock = Event()
    allow_order_to_continue = Event()
    completion_started = Event()
    completion_finished = Event()

    def open_thread_connection():
        thread_connection = sqlite3.connect(
            db_path, timeout=5, check_same_thread=False
        )
        thread_connection.row_factory = sqlite3.Row
        thread_connection.execute("PRAGMA foreign_keys = ON")
        return thread_connection

    def place_order():
        thread_connection = open_thread_connection()
        try:
            service = VirtualOrderService(thread_connection)
            original_lookup = service._market_bars.get_complete_bar

            def wait_while_holding_transaction(**kwargs):
                order_has_write_lock.set()
                if not allow_order_to_continue.wait(timeout=5):
                    raise TimeoutError("timed out waiting to continue order")
                return original_lookup(**kwargs)

            service._market_bars.get_complete_bar = wait_while_holding_transaction
            return service.place_run_order(
                account_key="account-a",
                run_id=run.run_id,
                symbol="7203",
                side="BUY",
                quantity=100,
                decision_bar_start_utc=BAR_START,
            )
        finally:
            thread_connection.close()

    def complete_run():
        thread_connection = open_thread_connection()
        try:
            completion_service = VirtualRunService(thread_connection)
            completion_started.set()
            try:
                completion_service.complete_run(
                    run_id=run.run_id, account_key="account-a"
                )
            except PendingOrdersError as exc:
                return exc
            return None
        finally:
            completion_finished.set()
            thread_connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        order_future = executor.submit(place_order)
        assert order_has_write_lock.wait(timeout=5)
        completion_future = executor.submit(complete_run)
        assert completion_started.wait(timeout=5)
        assert not completion_finished.wait(timeout=0.1)
        allow_order_to_continue.set()

        order, created = order_future.result(timeout=5)
        completion_result = completion_future.result(timeout=5)

    check_connection = connect(db_path)
    try:
        assert created is True
        assert order.status is OrderStatus.PENDING
        assert isinstance(completion_result, PendingOrdersError)
        assert check_connection.execute(
            "SELECT run_status FROM virtual_runs WHERE run_id = ?",
            (run.run_id,),
        ).fetchone()["run_status"] == "RUNNING"
        assert check_connection.execute(
            "SELECT COUNT(*) FROM virtual_order_bar_snapshots"
        ).fetchone()[0] == 1
    finally:
        check_connection.close()
