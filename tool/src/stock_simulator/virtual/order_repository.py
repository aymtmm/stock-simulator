from datetime import datetime, timezone
import sqlite3

from .orders import OrderStatus, VirtualOrder


DEFAULT_LOT_SIZE = 100


class OrderNotFoundError(ValueError):
    pass


class OrderStateError(ValueError):
    pass


class OrderDataIntegrityError(RuntimeError):
    pass


class VirtualOrderRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def get_lot_size(self, symbol: str) -> int:
        row = self._connection.execute(
            "SELECT lot_size FROM virtual_symbol_lots WHERE symbol = ?",
            (symbol,),
        ).fetchone()
        return DEFAULT_LOT_SIZE if row is None else row["lot_size"]

    def set_lot_size(self, symbol: str, lot_size: int) -> None:
        self._connection.execute(
            """INSERT INTO virtual_symbol_lots (symbol, lot_size, updated_at_utc)
               VALUES (?, ?, ?)
               ON CONFLICT(symbol) DO UPDATE SET
                   lot_size = excluded.lot_size,
                   updated_at_utc = excluded.updated_at_utc""",
            (symbol, lot_size, datetime.now(timezone.utc).isoformat()),
        )

    def get_by_id(self, order_id: int) -> VirtualOrder | None:
        row = self._connection.execute(
            "SELECT * FROM virtual_orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        return None if row is None else self._to_order(row)

    def get_by_client_key(
        self, account_id: int, client_order_key: str
    ) -> VirtualOrder | None:
        row = self._connection.execute(
            """SELECT * FROM virtual_orders
               WHERE account_id = ? AND client_order_key = ?""",
            (account_id, client_order_key),
        ).fetchone()
        return None if row is None else self._to_order(row)

    def get_identical_pending(
        self,
        *,
        account_id: int,
        symbol: str,
        side: str,
        quantity: int,
        reference_price: str | None,
        decision_id: str | None,
    ) -> VirtualOrder | None:
        row = self._connection.execute(
            """SELECT * FROM virtual_orders
               WHERE account_id = ? AND symbol = ? AND side = ? AND quantity = ?
                 AND reference_price IS ? AND decision_id IS ?
                 AND status = 'PENDING' AND client_order_key IS NULL
                 AND run_id IS NULL
               ORDER BY order_id LIMIT 1""",
            (
                account_id,
                symbol,
                side,
                quantity,
                reference_price,
                decision_id,
            ),
        ).fetchone()
        return None if row is None else self._to_order(row)

    def get_identical_pending_for_run(
        self,
        *,
        account_id: int,
        run_id: int,
        symbol: str,
        side: str,
        quantity: int,
        reference_price: str,
        decision_id: str | None,
        source: str,
        timeframe: str,
        price_basis: str,
        bar_start_utc: str,
    ) -> VirtualOrder | None:
        row = self._connection.execute(
            """SELECT o.* FROM virtual_orders AS o
               JOIN virtual_order_bar_snapshots AS s ON s.order_id = o.order_id
               WHERE o.account_id = ? AND o.run_id = ? AND o.symbol = ?
                 AND o.side = ? AND o.quantity = ? AND o.reference_price = ?
                 AND o.decision_id IS ? AND o.status = 'PENDING'
                 AND o.client_order_key IS NULL
                 AND s.symbol = o.symbol AND s.source = ? AND s.timeframe = ?
                 AND s.price_basis = ? AND s.bar_start_utc = ?
                 AND s.is_complete = 1
               ORDER BY o.order_id LIMIT 1""",
            (
                account_id,
                run_id,
                symbol,
                side,
                quantity,
                reference_price,
                decision_id,
                source,
                timeframe,
                price_basis,
                bar_start_utc,
            ),
        ).fetchone()
        return None if row is None else self._to_order(row)

    def list_for_account(
        self, account_id: int, limit: int = 100
    ) -> list[VirtualOrder]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        rows = self._connection.execute(
            """SELECT * FROM virtual_orders
               WHERE account_id = ?
               ORDER BY order_id DESC LIMIT ?""",
            (account_id, limit),
        ).fetchall()
        return [self._to_order(row) for row in rows]

    def sum_pending_buy_reservations(self, account_id: int) -> int:
        row = self._connection.execute(
            """SELECT COALESCE(SUM(reserved_cash_yen), 0)
               FROM virtual_orders
               WHERE account_id = ? AND side = 'BUY' AND status = 'PENDING'""",
            (account_id,),
        ).fetchone()
        return row[0]

    def sum_pending_sell_reservations(
        self, account_id: int, symbol: str
    ) -> int:
        row = self._connection.execute(
            """SELECT COALESCE(SUM(reserved_quantity), 0)
               FROM virtual_orders
               WHERE account_id = ? AND symbol = ?
                 AND side = 'SELL' AND status = 'PENDING'""",
            (account_id, symbol),
        ).fetchone()
        return row[0]

    def insert(
        self,
        *,
        account_id: int,
        symbol: str,
        side: str,
        quantity: int,
        lot_size: int,
        status: OrderStatus,
        reference_price: str | None,
        estimated_cash_yen: int | None,
        reserved_cash_yen: int,
        reserved_quantity: int,
        rejection_reason: str | None,
        decision_id: str | None,
        client_order_key: str | None,
        created_at_utc: str,
        run_id: int | None = None,
    ) -> VirtualOrder:
        cursor = self._connection.execute(
            """INSERT INTO virtual_orders
               (run_id, account_id, symbol, side, order_type, quantity, lot_size, status,
                reference_price, estimated_cash_yen, reserved_cash_yen,
                reserved_quantity, rejection_reason, decision_id, client_order_key,
                created_at_utc)
               VALUES (?, ?, ?, ?, 'MARKET', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                account_id,
                symbol,
                side,
                quantity,
                lot_size,
                status.value,
                reference_price,
                estimated_cash_yen,
                reserved_cash_yen,
                reserved_quantity,
                rejection_reason,
                decision_id,
                client_order_key,
                created_at_utc,
            ),
        )
        order_id = cursor.lastrowid
        if order_id is None:
            raise OrderDataIntegrityError("Inserted order has no database ID")
        order = self.get_by_id(order_id)
        if order is None:
            raise OrderDataIntegrityError(
                f"Inserted order {order_id} could not be loaded"
            )
        return order

    def cancel_pending(
        self, order_id: int, cancelled_at_utc: str
    ) -> VirtualOrder:
        order = self.get_by_id(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order not found: {order_id}")
        if order.status is not OrderStatus.PENDING:
            raise OrderStateError(
                f"Only PENDING orders can be cancelled (current: {order.status.value})"
            )

        cursor = self._connection.execute(
            """UPDATE virtual_orders
               SET status = 'CANCELLED', reserved_cash_yen = 0,
                   reserved_quantity = 0, cancelled_at_utc = ?
               WHERE order_id = ? AND status = 'PENDING'""",
            (cancelled_at_utc, order_id),
        )
        if cursor.rowcount != 1:
            raise OrderStateError(f"Order is no longer PENDING: {order_id}")
        cancelled = self.get_by_id(order_id)
        if cancelled is None:
            raise OrderDataIntegrityError(
                f"Cancelled order {order_id} could not be loaded"
            )
        return cancelled

    @staticmethod
    def _to_order(row: sqlite3.Row) -> VirtualOrder:
        return VirtualOrder(
            order_id=row["order_id"],
            account_id=row["account_id"],
            symbol=row["symbol"],
            side=row["side"],
            order_type=row["order_type"],
            quantity=row["quantity"],
            lot_size=row["lot_size"],
            status=OrderStatus(row["status"]),
            reference_price=row["reference_price"],
            estimated_cash_yen=row["estimated_cash_yen"],
            reserved_cash_yen=row["reserved_cash_yen"],
            reserved_quantity=row["reserved_quantity"],
            rejection_reason=row["rejection_reason"],
            decision_id=row["decision_id"],
            client_order_key=row["client_order_key"],
            created_at_utc=row["created_at_utc"],
            cancelled_at_utc=row["cancelled_at_utc"],
            run_id=row["run_id"],
        )
