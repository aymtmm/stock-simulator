from decimal import Decimal
import sqlite3
import sys
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor

import pytest

from stock_simulator.cli import main
from stock_simulator.db import connect
from stock_simulator.virtual.accounts import VirtualAccountRepository
from stock_simulator.virtual.order_repository import (
    OrderNotFoundError,
    OrderStateError,
    VirtualOrderRepository,
)
from stock_simulator.virtual.order_service import (
    OrderIdempotencyConflictError,
    VirtualOrderService,
)
from stock_simulator.virtual.orders import OrderStatus


def create_service(tmp_path, *, cash=100_000, position_provider=None):
    connection = connect(tmp_path / "market.sqlite3")
    VirtualAccountRepository(connection).initialize(
        "default", initial_cash_yen=cash
    )
    return connection, VirtualOrderService(connection, position_provider)


def open_service_connection(db_path, *, timeout=5):
    connection = sqlite3.connect(db_path, timeout=timeout)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection, VirtualOrderService(connection)


def place_order_concurrently(db_path, barrier, **order_args):
    connection, service = open_service_connection(db_path)
    try:
        barrier.wait(timeout=10)
        return service.place_order(**order_args)
    finally:
        connection.close()


def cancel_order_concurrently(db_path, barrier, order_id):
    connection, service = open_service_connection(db_path)
    try:
        barrier.wait(timeout=10)
        try:
            return service.cancel_order(order_id)
        except OrderStateError as exc:
            return exc
    finally:
        connection.close()


def retry_order_concurrently(db_path, barrier, order_args):
    connection, service = open_service_connection(db_path)
    try:
        barrier.wait(timeout=10)
        return service.place_order(**order_args)
    finally:
        connection.close()


def test_buy_orders_reserve_and_sum_cash_without_double_use(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        first, created = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price="400",
        )
        second, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price="500",
        )
        rejected, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price="200",
        )

        assert created is True
        assert first.status is OrderStatus.PENDING
        assert first.estimated_cash_yen == first.reserved_cash_yen == 40_000
        assert second.status is OrderStatus.PENDING
        assert second.reserved_cash_yen == 50_000
        assert rejected.status is OrderStatus.REJECTED
        assert rejected.reserved_cash_yen == 0
        assert rejected.estimated_cash_yen == 20_000
        assert "Insufficient buying power" in rejected.rejection_reason
        assert (
            VirtualOrderRepository(connection).sum_pending_buy_reservations(
                first.account_id
            )
            == 90_000
        )
    finally:
        connection.close()


def test_cash_reservation_rounds_up_to_whole_yen(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=Decimal("12.345"),
        )

        assert order.status is OrderStatus.PENDING
        assert order.reference_price == "12.345"
        assert order.estimated_cash_yen == 1_235
        assert order.reserved_cash_yen == 1_235
    finally:
        connection.close()


def test_cancel_releases_reserved_cash_and_terminal_orders_cannot_be_cancelled(
    tmp_path,
):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=400,
        )

        cancelled = service.cancel_order(order.order_id)

        assert cancelled.status is OrderStatus.CANCELLED
        assert cancelled.reserved_cash_yen == 0
        assert cancelled.cancelled_at_utc is not None
        assert (
            VirtualOrderRepository(connection).sum_pending_buy_reservations(
                order.account_id
            )
            == 0
        )
        with pytest.raises(OrderStateError, match="Only PENDING"):
            service.cancel_order(order.order_id)
        with pytest.raises(sqlite3.IntegrityError, match="only PENDING"):
            connection.execute(
                """UPDATE virtual_orders SET status = 'REJECTED',
                   rejection_reason = 'attempted rewrite' WHERE order_id = ?""",
                (order.order_id,),
            )
    finally:
        connection.close()


def test_sell_orders_are_rejected_without_phase_2_3_positions(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="SELL",
            quantity=100,
        )

        assert order.status is OrderStatus.REJECTED
        assert order.reserved_quantity == 0
        assert "available 0" in order.rejection_reason
    finally:
        connection.close()


class FixedPositionProvider:
    def __init__(self, quantity):
        self.quantity = quantity
        self.requests = []

    def get_quantity(self, account_id, symbol):
        self.requests.append((account_id, symbol))
        return self.quantity


def test_pending_sell_reservations_prevent_double_selling(tmp_path):
    connection, service = create_service(
        tmp_path, position_provider=FixedPositionProvider(150)
    )
    try:
        first, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="SELL",
            quantity=100,
            client_order_key="sell-1",
        )
        second, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="SELL",
            quantity=100,
            client_order_key="sell-2",
        )

        assert first.status is OrderStatus.PENDING
        assert first.reserved_quantity == 100
        assert second.status is OrderStatus.REJECTED
        assert second.reserved_quantity == 0
        assert "available 50" in second.rejection_reason
        assert (
            VirtualOrderRepository(connection).sum_pending_sell_reservations(
                first.account_id, "7203"
            )
            == 100
        )
    finally:
        connection.close()


def test_default_and_per_symbol_lot_sizes_are_enforced(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        assert service.get_symbol_lot_size("7203") == 100
        off_lot, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=50,
            reference_price=100,
        )
        assert off_lot.status is OrderStatus.REJECTED
        assert "not a multiple" in off_lot.rejection_reason

        service.set_symbol_lot_size("7203", 10)
        on_lot, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=30,
            reference_price=1_000,
        )

        assert service.get_symbol_lot_size("7203") == 10
        assert on_lot.status is OrderStatus.PENDING
        assert on_lot.lot_size == 10
    finally:
        connection.close()


@pytest.mark.parametrize("quantity", [0, -100, 1.5, True])
def test_invalid_quantities_are_rejected(tmp_path, quantity):
    connection, service = create_service(tmp_path)
    try:
        with pytest.raises(ValueError, match="quantity"):
            service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=quantity,
                reference_price=100,
            )
        assert connection.execute("SELECT COUNT(*) FROM virtual_orders").fetchone()[0] == 0
    finally:
        connection.close()


@pytest.mark.parametrize("price", [0, -1, "not-a-price", "NaN", True])
def test_invalid_reference_prices_are_rejected(tmp_path, price):
    connection, service = create_service(tmp_path)
    try:
        with pytest.raises(ValueError, match="reference_price"):
            service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=price,
            )
        assert connection.execute("SELECT COUNT(*) FROM virtual_orders").fetchone()[0] == 0
    finally:
        connection.close()


def test_buy_without_reference_price_is_recorded_as_rejected(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
        )

        assert order.status is OrderStatus.REJECTED
        assert order.reference_price is None
        assert order.reserved_cash_yen == 0
        assert "reference price is required" in order.rejection_reason
    finally:
        connection.close()


def test_order_idempotency_returns_existing_and_rejects_key_reuse(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        first, created = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=400,
            client_order_key="request-1",
        )
        retry, created_again = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price="400.0",
            client_order_key="request-1",
        )

        assert created is True
        assert created_again is False
        assert retry.order_id == first.order_id
        assert connection.execute("SELECT COUNT(*) FROM virtual_orders").fetchone()[0] == 1
        with pytest.raises(OrderIdempotencyConflictError):
            service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=200,
                reference_price=400,
                client_order_key="request-1",
            )
    finally:
        connection.close()


def test_distinct_client_keys_allow_identical_pending_orders(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        first, first_created = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=200,
            client_order_key="intent-1",
        )
        second, second_created = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=200,
            client_order_key="intent-2",
        )

        assert first_created is True
        assert second_created is True
        assert first.order_id != second.order_id
        assert first.status is second.status is OrderStatus.PENDING
        assert (
            VirtualOrderRepository(connection).sum_pending_buy_reservations(
                first.account_id
            )
            == 40_000
        )
    finally:
        connection.close()


def test_rejected_order_retry_with_same_key_returns_existing_order(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        args = {
            "account_key": "default",
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "reference_price": 2_000,
            "client_order_key": "rejected-retry",
        }
        rejected, created = service.place_order(**args)
        retry, retry_created = service.place_order(**args)

        assert rejected.status is OrderStatus.REJECTED
        assert created is True
        assert retry_created is False
        assert retry.order_id == rejected.order_id
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 1
        assert rejected.reserved_cash_yen == retry.reserved_cash_yen == 0
    finally:
        connection.close()


def test_cancelled_order_retry_with_same_key_returns_existing_order(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        args = {
            "account_key": "default",
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "reference_price": 400,
            "client_order_key": "cancelled-retry",
        }
        order, _ = service.place_order(**args)
        service.cancel_order(order.order_id)
        retry, created = service.place_order(**args)

        assert retry.status is OrderStatus.CANCELLED
        assert retry.order_id == order.order_id
        assert created is False
        assert retry.reserved_cash_yen == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_identical_pending_order_without_key_is_not_reserved_twice(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        first, created = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=400,
        )
        retry, created_again = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price="400.0",
        )

        assert created is True
        assert created_again is False
        assert retry.order_id == first.order_id
        assert connection.execute("SELECT COUNT(*) FROM virtual_orders").fetchone()[0] == 1
    finally:
        connection.close()


def test_simultaneous_buy_orders_cannot_overreserve_account_cash(tmp_path):
    connection, _ = create_service(tmp_path, cash=100_000)
    db_path = tmp_path / "market.sqlite3"
    connection.close()
    barrier = Barrier(2)
    order_args = [
        {
            "account_key": "default",
            "symbol": "7203",
            "side": "BUY",
            "quantity": 100,
            "reference_price": 600,
            "client_order_key": f"concurrent-{index}",
        }
        for index in (1, 2)
    ]

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                place_order_concurrently, db_path, barrier, **args
            )
            for args in order_args
        ]
        results = [future.result(timeout=15)[0] for future in futures]

    check_connection = connect(db_path)
    try:
        statuses = sorted(order.status.value for order in results)
        assert statuses == ["PENDING", "REJECTED"]
        pending_cash = VirtualOrderRepository(
            check_connection
        ).sum_pending_buy_reservations(results[0].account_id)
        assert pending_cash == 60_000
        assert pending_cash <= 100_000
        assert check_connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 2
    finally:
        check_connection.close()


def test_sqlite_lock_error_leaves_order_and_reservation_unchanged(tmp_path):
    connection, _ = create_service(tmp_path)
    db_path = tmp_path / "market.sqlite3"
    connection.close()
    lock_connection = sqlite3.connect(db_path, timeout=0)
    contender, service = open_service_connection(db_path, timeout=0)
    try:
        lock_connection.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=400,
                client_order_key="locked-request",
            )
    finally:
        lock_connection.rollback()
        lock_connection.close()
        contender.close()

    check_connection = connect(db_path)
    try:
        account = VirtualAccountRepository(check_connection).get_by_key("default")
        assert account is not None
        assert account.cash_balance_yen == 100_000
        assert check_connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert VirtualOrderRepository(
            check_connection
        ).sum_pending_buy_reservations(account.account_id) == 0
    finally:
        check_connection.close()


def test_concurrent_double_cancel_releases_reservation_once(tmp_path):
    connection, service = create_service(tmp_path)
    order, _ = service.place_order(
        account_key="default",
        symbol="7203",
        side="BUY",
        quantity=100,
        reference_price=400,
        client_order_key="double-cancel",
    )
    db_path = tmp_path / "market.sqlite3"
    connection.close()
    barrier = Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                cancel_order_concurrently, db_path, barrier, order.order_id
            )
            for _ in range(2)
        ]
        results = [future.result(timeout=15) for future in futures]

    assert sum(isinstance(result, OrderStateError) for result in results) == 1
    final_connection = connect(db_path)
    try:
        final_order = VirtualOrderRepository(final_connection).get_by_id(
            order.order_id
        )
        assert final_order is not None
        assert final_order.status is OrderStatus.CANCELLED
        assert final_order.reserved_cash_yen == 0
        assert VirtualOrderRepository(
            final_connection
        ).sum_pending_buy_reservations(order.account_id) == 0
    finally:
        final_connection.close()


def test_cancel_racing_same_key_retry_keeps_single_consistent_order(tmp_path):
    connection, service = create_service(tmp_path)
    order_args = {
        "account_key": "default",
        "symbol": "7203",
        "side": "BUY",
        "quantity": 100,
        "reference_price": 400,
        "client_order_key": "cancel-retry-race",
    }
    order, _ = service.place_order(**order_args)
    db_path = tmp_path / "market.sqlite3"
    connection.close()
    barrier = Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as executor:
        cancel_future = executor.submit(
            cancel_order_concurrently, db_path, barrier, order.order_id
        )
        retry_future = executor.submit(
            retry_order_concurrently, db_path, barrier, order_args
        )
        cancel_result = cancel_future.result(timeout=15)
        retry_result, retry_created = retry_future.result(timeout=15)

    assert not isinstance(cancel_result, Exception)
    assert retry_created is False
    assert retry_result.order_id == order.order_id
    assert retry_result.status in (OrderStatus.PENDING, OrderStatus.CANCELLED)
    final_connection = connect(db_path)
    try:
        final_order = VirtualOrderRepository(final_connection).get_by_id(
            order.order_id
        )
        assert final_order is not None
        assert final_order.status is OrderStatus.CANCELLED
        assert final_order.reserved_cash_yen == 0
        assert final_connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 1
    finally:
        final_connection.close()


def test_connect_reapplies_triggers_without_changing_existing_orders(tmp_path):
    connection, service = create_service(tmp_path)
    order, _ = service.place_order(
        account_key="default",
        symbol="7203",
        side="BUY",
        quantity=100,
        reference_price=400,
    )
    db_path = tmp_path / "market.sqlite3"
    connection.close()

    reopened = connect(db_path)
    try:
        current = VirtualOrderRepository(reopened).get_by_id(order.order_id)
        triggers = {
            row["name"]
            for row in reopened.execute(
                """SELECT name FROM sqlite_master WHERE type='trigger'
                   AND name LIKE 'trg_virtual_orders_%'"""
            )
        }
        assert current is not None
        assert current == order
        assert {
            "trg_virtual_orders_pending_lot_insert",
            "trg_virtual_orders_pending_lot_update",
            "trg_virtual_orders_terminal_immutable",
            "trg_virtual_orders_no_delete",
        } <= triggers
    finally:
        reopened.close()


def test_direct_sql_cannot_insert_pending_order_off_lot(tmp_path):
    connection, _ = create_service(tmp_path)
    try:
        account = VirtualAccountRepository(connection).get_by_key("default")
        assert account is not None
        with pytest.raises(
            sqlite3.IntegrityError, match="must match its lot size"
        ):
            connection.execute(
                """INSERT INTO virtual_orders
                   (account_id, symbol, side, order_type, quantity, lot_size, status,
                    reference_price, estimated_cash_yen, reserved_cash_yen,
                    reserved_quantity, created_at_utc)
                   VALUES (?, '7203', 'BUY', 'MARKET', 50, 100, 'PENDING',
                           '100', 5000, 5000, 0, '2026-11-27T00:00:00+00:00')""",
                (account.account_id,),
            )
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_pending_order_cannot_be_deleted_directly(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=400,
        )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute(
                "DELETE FROM virtual_orders WHERE order_id = ?",
                (order.order_id,),
            )
        current = VirtualOrderRepository(connection).get_by_id(order.order_id)
        assert current is not None
        assert current.status is OrderStatus.PENDING
        assert current.reserved_cash_yen == 40_000
    finally:
        connection.close()


@pytest.mark.parametrize("terminal_status", ["REJECTED", "CANCELLED"])
def test_terminal_orders_cannot_be_deleted(tmp_path, terminal_status):
    connection, service = create_service(tmp_path)
    try:
        if terminal_status == "REJECTED":
            order, _ = service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=2_000,
            )
        else:
            order, _ = service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=400,
            )
            order = service.cancel_order(order.order_id)

        assert order.status.value == terminal_status
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute(
                "DELETE FROM virtual_orders WHERE order_id = ?",
                (order.order_id,),
            )
        preserved = VirtualOrderRepository(connection).get_by_id(order.order_id)
        assert preserved == order
    finally:
        connection.close()


def test_rejected_orders_are_listed_and_can_be_loaded_by_id(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        rejected, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=2_000,
            decision_id="decision-42",
        )

        assert service.get_order(rejected.order_id) == rejected
        assert service.list_orders("default") == [rejected]
        assert rejected.decision_id == "decision-42"
        with pytest.raises(OrderNotFoundError):
            service.get_order(999)
    finally:
        connection.close()


def test_database_insert_failure_does_not_leave_an_order_or_reservation(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        connection.execute(
            """CREATE TRIGGER reject_virtual_order
               BEFORE INSERT ON virtual_orders
               BEGIN
                   SELECT RAISE(ABORT, 'order insert rejected');
               END"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="order insert rejected"):
            service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=400,
            )

        assert connection.execute("SELECT COUNT(*) FROM virtual_orders").fetchone()[0] == 0
        account = VirtualAccountRepository(connection).get_by_key("default")
        assert account is not None
        assert account.cash_balance_yen == 100_000
    finally:
        connection.close()


def test_after_insert_failure_rolls_back_order_and_keeps_account_cash(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        connection.execute(
            """CREATE TRIGGER reject_after_order_insert
               AFTER INSERT ON virtual_orders
               BEGIN
                   SELECT RAISE(ABORT, 'after insert rejected');
               END"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="after insert rejected"):
            service.place_order(
                account_key="default",
                symbol="7203",
                side="BUY",
                quantity=100,
                reference_price=400,
            )

        account = VirtualAccountRepository(connection).get_by_key("default")
        assert account is not None
        assert account.cash_balance_yen == 100_000
        assert connection.execute(
            "SELECT COUNT(*) FROM virtual_orders"
        ).fetchone()[0] == 0
        assert VirtualOrderRepository(
            connection
        ).sum_pending_buy_reservations(account.account_id) == 0
    finally:
        connection.close()


def test_database_cancel_failure_preserves_pending_reservation(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=400,
        )
        connection.execute(
            """CREATE TRIGGER reject_order_cancel
               BEFORE UPDATE OF status ON virtual_orders
               WHEN NEW.status = 'CANCELLED'
               BEGIN
                   SELECT RAISE(ABORT, 'cancel rejected');
               END"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="cancel rejected"):
            service.cancel_order(order.order_id)

        unchanged = service.get_order(order.order_id)
        assert unchanged.status is OrderStatus.PENDING
        assert unchanged.reserved_cash_yen == 40_000
    finally:
        connection.close()


def test_after_update_failure_rolls_back_cancel_and_preserves_reservation(tmp_path):
    connection, service = create_service(tmp_path)
    try:
        order, _ = service.place_order(
            account_key="default",
            symbol="7203",
            side="BUY",
            quantity=100,
            reference_price=400,
        )
        connection.execute(
            """CREATE TRIGGER reject_after_order_cancel
               AFTER UPDATE OF status ON virtual_orders
               WHEN NEW.status = 'CANCELLED'
               BEGIN
                   SELECT RAISE(ABORT, 'after update rejected');
               END"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="after update rejected"):
            service.cancel_order(order.order_id)

        unchanged = service.get_order(order.order_id)
        assert unchanged.status is OrderStatus.PENDING
        assert unchanged.reserved_cash_yen == 40_000
        assert (
            VirtualOrderRepository(connection).sum_pending_buy_reservations(
                order.account_id
            )
            == 40_000
        )
    finally:
        connection.close()


def test_order_cli_can_submit_list_show_and_cancel(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "market.sqlite3"
    connection = connect(db_path)
    VirtualAccountRepository(connection).initialize()
    connection.close()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "order",
            "buy",
            "--symbol",
            "7203",
            "--quantity",
            "100",
            "--reference-price",
            "100",
            "--db",
            str(db_path),
        ],
    )
    main()
    output = capsys.readouterr().out
    assert "Status: PENDING" in output
    assert "Reserved cash: 10000 JPY" in output

    monkeypatch.setattr(
        sys,
        "argv",
        ["stock-sim", "virtual", "orders", "--db", str(db_path)],
    )
    main()
    assert "Order ID: 1" in capsys.readouterr().out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "order",
            "show",
            "--order-id",
            "1",
            "--db",
            str(db_path),
        ],
    )
    main()
    assert "Reference price: 100 JPY" in capsys.readouterr().out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "order",
            "cancel",
            "--order-id",
            "1",
            "--db",
            str(db_path),
        ],
    )
    main()
    assert "Status: CANCELLED" in capsys.readouterr().out


def test_symbol_lot_cli_sets_per_symbol_override(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "market.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "symbol-lot",
            "set",
            "--symbol",
            "7203",
            "--lot-size",
            "10",
            "--db",
            str(db_path),
        ],
    )
    main()
    assert "Lot size: 10 shares" in capsys.readouterr().out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stock-sim",
            "virtual",
            "symbol-lot",
            "show",
            "--symbol",
            "7203",
            "--db",
            str(db_path),
        ],
    )
    main()
    assert "Lot size: 10 shares" in capsys.readouterr().out
