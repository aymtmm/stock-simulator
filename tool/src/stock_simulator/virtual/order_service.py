from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext
import sqlite3
from typing import Protocol

from .accounts import VirtualAccountRepository
from ..market_bar_repository import MarketBarRepository
from .order_repository import (
    OrderNotFoundError,
    VirtualOrderRepository,
)
from .models import VirtualOrderBarSnapshot, VirtualRunStatus
from .orders import OrderStatus, VirtualOrder
from .records_repository import VirtualTradingRecordRepository
from .run_repository import VirtualRunNotFoundError, VirtualRunRepository
from .run_service import VirtualRunAccountMismatchError, VirtualRunStateError


_MAX_SQLITE_INTEGER = 2**63 - 1


class PositionProvider(Protocol):
    def get_quantity(self, account_id: int, symbol: str) -> int:
        """Return the currently held quantity, or zero when no position exists."""
        ...


class OrderIdempotencyConflictError(ValueError):
    pass


class DecisionBarNotFoundError(ValueError):
    pass


class VirtualOrderService:
    def __init__(
        self,
        connection: sqlite3.Connection,
        position_provider: PositionProvider | None = None,
    ):
        self._connection = connection
        self._accounts = VirtualAccountRepository(connection)
        self._orders = VirtualOrderRepository(connection)
        self._position_provider = position_provider
        self._runs = VirtualRunRepository(connection)
        self._market_bars = MarketBarRepository(connection)
        self._records = VirtualTradingRecordRepository(connection)

    def place_order(
        self,
        *,
        account_key: str,
        symbol: str,
        side: str,
        quantity: int,
        reference_price: Decimal | int | str | None = None,
        decision_id: str | None = None,
        client_order_key: str | None = None,
    ) -> tuple[VirtualOrder, bool]:
        normalized_account_key = self._normalize_text(account_key, "account_key")
        normalized_symbol = self._normalize_text(symbol, "symbol")
        normalized_side = self._normalize_side(side)
        normalized_quantity = self._normalize_quantity(quantity)
        normalized_decision_id = self._optional_text(decision_id, "decision_id")
        normalized_client_key = self._optional_text(
            client_order_key, "client_order_key"
        )
        price_value, price_text = self._normalize_price(reference_price)

        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            account = self._accounts.get_by_key(normalized_account_key)
            if account is None:
                raise ValueError(f"Virtual account not found: {normalized_account_key}")

            if normalized_client_key is not None:
                existing = self._orders.get_by_client_key(
                    account.account_id, normalized_client_key
                )
                if existing is not None:
                    same_request = (
                        existing.run_id is None
                        and existing.symbol == normalized_symbol
                        and existing.side == normalized_side
                        and existing.quantity == normalized_quantity
                        and existing.reference_price == price_text
                        and existing.decision_id == normalized_decision_id
                    )
                    if not same_request:
                        raise OrderIdempotencyConflictError(
                            "client_order_key was already used for a different order"
                        )
                    return existing, False
            else:
                existing = self._orders.get_identical_pending(
                    account_id=account.account_id,
                    symbol=normalized_symbol,
                    side=normalized_side,
                    quantity=normalized_quantity,
                    reference_price=price_text,
                    decision_id=normalized_decision_id,
                )
                if existing is not None:
                    return existing, False

            return self._create_order(
                account_id=account.account_id,
                cash_balance_yen=account.cash_balance_yen,
                symbol=normalized_symbol,
                side=normalized_side,
                quantity=normalized_quantity,
                price_value=price_value,
                price_text=price_text,
                decision_id=normalized_decision_id,
                client_order_key=normalized_client_key,
                run_id=None,
            ), True

    def place_run_order(
        self,
        *,
        account_key: str,
        run_id: int,
        symbol: str,
        side: str,
        quantity: int,
        decision_bar_start_utc: datetime,
        decision_id: str | None = None,
        client_order_key: str | None = None,
    ) -> tuple[VirtualOrder, bool]:
        normalized_account_key = self._normalize_text(account_key, "account_key")
        normalized_symbol = self._normalize_text(symbol, "symbol")
        normalized_side = self._normalize_side(side)
        normalized_quantity = self._normalize_quantity(quantity)
        normalized_decision_id = self._optional_text(decision_id, "decision_id")
        normalized_client_key = self._optional_text(
            client_order_key, "client_order_key"
        )
        bar_start = self._normalize_utc_datetime(
            decision_bar_start_utc, "decision_bar_start_utc"
        )

        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            account = self._accounts.get_by_key(normalized_account_key)
            if account is None:
                raise ValueError(f"Virtual account not found: {normalized_account_key}")

            run = self._runs.get_by_id(run_id)
            if run is None:
                raise VirtualRunNotFoundError(f"Run not found: {run_id}")
            if run.account_id != account.account_id:
                raise VirtualRunAccountMismatchError(
                    f"Run {run.run_id} does not belong to the requested account"
                )

            if normalized_client_key is not None:
                existing = self._orders.get_by_client_key(
                    account.account_id, normalized_client_key
                )
                if existing is not None:
                    if existing.run_id != run.run_id:
                        raise OrderIdempotencyConflictError(
                            "client_order_key was already used for a different Run"
                        )
                    if run.price_basis != "raw":
                        raise ValueError(
                            "Run-associated orders currently require "
                            "price_basis='raw'"
                        )
                    snapshot = self._records.get_order_bar_snapshot(
                        existing.order_id
                    )
                    if not self._matches_run_order_retry(
                        existing=existing,
                        snapshot=snapshot,
                        account_id=account.account_id,
                        run_id=run.run_id,
                        symbol=normalized_symbol,
                        side=normalized_side,
                        quantity=normalized_quantity,
                        decision_id=normalized_decision_id,
                        bar_start_utc=bar_start,
                        source=run.source,
                        timeframe=run.timeframe,
                        price_basis=run.price_basis,
                    ):
                        raise OrderIdempotencyConflictError(
                            "client_order_key was already used for a different "
                            "Run order or Decision Bar"
                        )
                    return existing, False

            if run.price_basis != "raw":
                raise ValueError(
                    "Run-associated orders currently require price_basis='raw'"
                )
            if run.run_status is not VirtualRunStatus.RUNNING:
                raise VirtualRunStateError(
                    "New Run orders require a RUNNING run "
                    f"(current: {run.run_status.value})"
                )

            bar = self._market_bars.get_complete_bar(
                symbol=normalized_symbol,
                source=run.source,
                timeframe=run.timeframe,
                price_basis=run.price_basis,
                bar_start_utc=bar_start,
            )
            if bar is None:
                raise DecisionBarNotFoundError(
                    "No complete Decision Bar matches the requested Run order"
                )
            price_value, price_text = self._normalize_price(
                Decimal(str(bar.close))
            )
            if price_value is None or price_text is None:
                raise RuntimeError("Decision Bar close did not normalize to a price")

            if normalized_client_key is None:
                existing = self._orders.get_identical_pending_for_run(
                    account_id=account.account_id,
                    run_id=run.run_id,
                    symbol=normalized_symbol,
                    side=normalized_side,
                    quantity=normalized_quantity,
                    reference_price=price_text,
                    decision_id=normalized_decision_id,
                    source=run.source,
                    timeframe=run.timeframe,
                    price_basis=run.price_basis,
                    bar_start_utc=bar_start.isoformat(),
                )
                if existing is not None:
                    return existing, False

            order = self._create_order(
                account_id=account.account_id,
                cash_balance_yen=account.cash_balance_yen,
                symbol=normalized_symbol,
                side=normalized_side,
                quantity=normalized_quantity,
                price_value=price_value,
                price_text=price_text,
                decision_id=normalized_decision_id,
                client_order_key=normalized_client_key,
                run_id=run.run_id,
            )
            snapshot = VirtualOrderBarSnapshot(
                order_id=order.order_id,
                symbol=bar.symbol,
                source=bar.source,
                timeframe=bar.timeframe,
                price_basis=bar.price_basis,
                bar_start_utc=bar.bar_start_utc,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
                fetched_at_utc=bar.fetched_at_utc,
                is_complete=bar.is_complete,
            )
            self._records.insert_order_bar_snapshot(snapshot)
            return order, True

    def cancel_order(self, order_id: int) -> VirtualOrder:
        if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id <= 0:
            raise ValueError("order_id must be a positive integer")
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            return self._orders.cancel_pending(
                order_id, datetime.now(timezone.utc).isoformat()
            )

    def get_order(self, order_id: int) -> VirtualOrder:
        order = self._orders.get_by_id(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order not found: {order_id}")
        return order

    def list_orders(
        self, account_key: str, limit: int = 100
    ) -> list[VirtualOrder]:
        account = self._accounts.get_by_key(self._normalize_text(account_key, "account_key"))
        if account is None:
            raise ValueError(f"Virtual account not found: {account_key}")
        return self._orders.list_for_account(account.account_id, limit)

    def set_symbol_lot_size(self, symbol: str, lot_size: int) -> None:
        normalized_symbol = self._normalize_text(symbol, "symbol")
        if isinstance(lot_size, bool) or not isinstance(lot_size, int) or lot_size <= 0:
            raise ValueError("lot_size must be a positive integer")
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            self._orders.set_lot_size(normalized_symbol, lot_size)

    def get_symbol_lot_size(self, symbol: str) -> int:
        return self._orders.get_lot_size(self._normalize_text(symbol, "symbol"))

    def _held_quantity(self, account_id: int, symbol: str) -> int:
        if self._position_provider is None:
            return 0
        quantity = self._position_provider.get_quantity(account_id, symbol)
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, int)
            or quantity < 0
            or quantity > _MAX_SQLITE_INTEGER
        ):
            raise RuntimeError("Position provider returned an invalid quantity")
        return quantity

    def _create_order(
        self,
        *,
        account_id: int,
        cash_balance_yen: int,
        symbol: str,
        side: str,
        quantity: int,
        price_value: Decimal | None,
        price_text: str | None,
        decision_id: str | None,
        client_order_key: str | None,
        run_id: int | None,
    ) -> VirtualOrder:
        lot_size = self._orders.get_lot_size(symbol)
        reason = None
        if quantity % lot_size != 0:
            reason = (
                f"Quantity {quantity} is not a multiple of "
                f"the {lot_size}-share lot size"
            )

        estimated_cash_yen = None
        reserved_cash_yen = 0
        reserved_quantity = 0
        status = OrderStatus.REJECTED

        if reason is None and side == "BUY":
            if price_value is None:
                reason = "A positive reference price is required for BUY orders"
            else:
                estimated_cash_yen = self._estimate_cash(price_value, quantity)
                if estimated_cash_yen is None:
                    reason = "Estimated reservation exceeds SQLite's integer range"
                else:
                    reserved = self._orders.sum_pending_buy_reservations(account_id)
                    if reserved > cash_balance_yen:
                        raise RuntimeError(
                            "Pending buy reservations exceed the cash balance"
                        )
                    available = cash_balance_yen - reserved
                    if estimated_cash_yen > available:
                        reason = (
                            f"Insufficient buying power: need "
                            f"{estimated_cash_yen} JPY, available "
                            f"{max(available, 0)} JPY"
                        )
                    else:
                        status = OrderStatus.PENDING
                        reserved_cash_yen = estimated_cash_yen

        elif reason is None:
            held_quantity = self._held_quantity(account_id, symbol)
            reserved_quantity = self._orders.sum_pending_sell_reservations(
                account_id, symbol
            )
            if reserved_quantity > held_quantity:
                raise RuntimeError(
                    "Pending sell reservations exceed the held quantity"
                )
            available_quantity = held_quantity - reserved_quantity
            if quantity > available_quantity:
                reason = (
                    f"Insufficient sellable quantity: need "
                    f"{quantity} shares, available {available_quantity}"
                )
                reserved_quantity = 0
            else:
                status = OrderStatus.PENDING
                reserved_quantity = quantity

        return self._orders.insert(
            account_id=account_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            lot_size=lot_size,
            status=status,
            reference_price=price_text,
            estimated_cash_yen=estimated_cash_yen,
            reserved_cash_yen=reserved_cash_yen,
            reserved_quantity=reserved_quantity,
            rejection_reason=reason,
            decision_id=decision_id,
            client_order_key=client_order_key,
            created_at_utc=datetime.now(timezone.utc).isoformat(),
            run_id=run_id,
        )

    @staticmethod
    def _normalize_utc_datetime(value: datetime, name: str) -> datetime:
        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise ValueError(f"{name} must be a timezone-aware UTC datetime")
        if value.utcoffset() != timedelta(0):
            raise ValueError(f"{name} must be in UTC")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _matches_run_order_retry(
        *,
        existing: VirtualOrder,
        snapshot: VirtualOrderBarSnapshot | None,
        account_id: int,
        run_id: int,
        symbol: str,
        side: str,
        quantity: int,
        decision_id: str | None,
        bar_start_utc: datetime,
        source: str,
        timeframe: str,
        price_basis: str,
    ) -> bool:
        if snapshot is None:
            return False
        _, snapshot_close = VirtualOrderService._normalize_price(
            Decimal(str(snapshot.close))
        )
        return (
            existing.account_id == account_id
            and existing.run_id == run_id
            and existing.symbol == symbol
            and existing.side == side
            and existing.quantity == quantity
            and existing.reference_price == snapshot_close
            and existing.decision_id == decision_id
            and snapshot.order_id == existing.order_id
            and snapshot.symbol == symbol
            and snapshot.source == source
            and snapshot.timeframe == timeframe
            and snapshot.price_basis == price_basis
            and snapshot.bar_start_utc == bar_start_utc
            and snapshot.is_complete
        )

    @staticmethod
    def _normalize_text(value: str, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must not be empty")
        return value.strip()

    @classmethod
    def _optional_text(cls, value: str | None, name: str) -> str | None:
        return None if value is None else cls._normalize_text(value, name)

    @staticmethod
    def _normalize_side(side: str) -> str:
        if not isinstance(side, str):
            raise ValueError("side must be BUY or SELL")
        normalized = side.upper()
        if normalized not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        return normalized

    @staticmethod
    def _normalize_quantity(quantity: int) -> int:
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, int)
            or quantity <= 0
            or quantity > _MAX_SQLITE_INTEGER
        ):
            raise ValueError("quantity must be a positive SQLite-range integer")
        return quantity

    @staticmethod
    def _normalize_price(
        reference_price: Decimal | int | str | None,
    ) -> tuple[Decimal | None, str | None]:
        if reference_price is None:
            return None, None
        if isinstance(reference_price, bool):
            raise ValueError("reference_price must be a positive finite number")
        try:
            value = (
                reference_price
                if isinstance(reference_price, Decimal)
                else Decimal(str(reference_price))
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(
                "reference_price must be a positive finite number"
            ) from exc
        if not value.is_finite() or value <= 0:
            raise ValueError("reference_price must be a positive finite number")
        with localcontext() as context:
            context.prec = max(28, len(value.as_tuple().digits))
            normalized = str(value.normalize())
        if -18 <= value.adjusted() <= 18:
            normalized = format(value, "f")
            if "." in normalized:
                normalized = normalized.rstrip("0").rstrip(".")
        return value, normalized

    @staticmethod
    def _estimate_cash(price: Decimal, quantity: int) -> int | None:
        if price.adjusted() > 18:
            return None
        with localcontext() as context:
            context.prec = max(
                28,
                len(price.as_tuple().digits) + len(str(quantity)) + 2,
            )
            total = price * quantity
            if total > _MAX_SQLITE_INTEGER:
                return None
            estimated = int(total.to_integral_value(rounding=ROUND_CEILING))
        return estimated if estimated <= _MAX_SQLITE_INTEGER else None
