from datetime import date, datetime
from decimal import Decimal
import sqlite3

from .models import VirtualFill, VirtualOrderBarSnapshot


class VirtualTradingRecordRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert_order_bar_snapshot(
        self, snapshot: VirtualOrderBarSnapshot
    ) -> VirtualOrderBarSnapshot:
        self._connection.execute(
            """INSERT INTO virtual_order_bar_snapshots
               (order_id, symbol, source, timeframe, price_basis, bar_start_utc,
                open, high, low, close, volume, fetched_at_utc, is_complete)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                snapshot.order_id,
                snapshot.symbol,
                snapshot.source,
                snapshot.timeframe,
                snapshot.price_basis,
                snapshot.bar_start_utc.isoformat(),
                str(snapshot.open),
                str(snapshot.high),
                str(snapshot.low),
                str(snapshot.close),
                None if snapshot.volume is None else str(snapshot.volume),
                snapshot.fetched_at_utc.isoformat(),
                int(snapshot.is_complete),
            ),
        )
        return snapshot

    def get_order_bar_snapshot(
        self, order_id: int
    ) -> VirtualOrderBarSnapshot | None:
        row = self._connection.execute(
            "SELECT * FROM virtual_order_bar_snapshots WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if row is None:
            return None
        return VirtualOrderBarSnapshot(
            order_id=row["order_id"],
            symbol=row["symbol"],
            source=row["source"],
            timeframe=row["timeframe"],
            price_basis=row["price_basis"],
            bar_start_utc=datetime.fromisoformat(row["bar_start_utc"]),
            open=Decimal(row["open"]),
            high=Decimal(row["high"]),
            low=Decimal(row["low"]),
            close=Decimal(row["close"]),
            volume=None if row["volume"] is None else Decimal(row["volume"]),
            fetched_at_utc=datetime.fromisoformat(row["fetched_at_utc"]),
            is_complete=bool(row["is_complete"]),
        )

    def insert_fill(self, fill: VirtualFill) -> VirtualFill:
        columns = (
            "order_id, run_id, account_id, symbol, execution_bar_start_utc, "
            "execution_bar_fetched_at_utc, execution_bar_is_complete, source, "
            "timeframe, price_basis, execution_open, execution_high, "
            "execution_low, execution_close, execution_volume, quantity, "
            "reference_price, execution_price, fee_yen, slippage_amount_yen, "
            "tick_size, gross_amount_yen, created_at_utc, tick_rule_id, "
            "tick_rule_version, stock_class, applicable_on"
        )
        values = (
            fill.order_id,
            fill.run_id,
            fill.account_id,
            fill.symbol,
            fill.execution_bar_start_utc.isoformat(),
            fill.execution_bar_fetched_at_utc.isoformat(),
            int(fill.execution_bar_is_complete),
            fill.source,
            fill.timeframe,
            fill.price_basis,
            str(fill.execution_open),
            str(fill.execution_high),
            str(fill.execution_low),
            str(fill.execution_close),
            str(fill.execution_volume),
            fill.quantity,
            str(fill.reference_price),
            str(fill.execution_price),
            fill.fee_yen,
            fill.slippage_amount_yen,
            str(fill.tick_size),
            fill.gross_amount_yen,
            fill.created_at_utc.isoformat(),
            fill.tick_rule_id,
            fill.tick_rule_version,
            fill.stock_class,
            None if fill.applicable_on is None else fill.applicable_on.isoformat(),
        )
        placeholders = ", ".join("?" for _ in values)
        if fill.fill_id is None:
            cursor = self._connection.execute(
                f"INSERT INTO virtual_fills ({columns}) VALUES ({placeholders})",
                values,
            )
            fill_id = cursor.lastrowid
            if fill_id is None:
                raise RuntimeError("Inserted fill has no database ID")
        else:
            cursor = self._connection.execute(
                f"INSERT INTO virtual_fills (fill_id, {columns}) "
                f"VALUES (?, {placeholders})",
                (fill.fill_id, *values),
            )
            fill_id = fill.fill_id
        saved = self.get_fill_by_order(fill.order_id)
        if saved is None or saved.fill_id != fill_id:
            raise RuntimeError("Inserted fill could not be loaded")
        return saved

    def get_fill_by_order(self, order_id: int) -> VirtualFill | None:
        row = self._connection.execute(
            "SELECT * FROM virtual_fills WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if row is None:
            return None
        return VirtualFill(
            fill_id=row["fill_id"],
            order_id=row["order_id"],
            run_id=row["run_id"],
            account_id=row["account_id"],
            symbol=row["symbol"],
            execution_bar_start_utc=datetime.fromisoformat(
                row["execution_bar_start_utc"]
            ),
            execution_bar_fetched_at_utc=datetime.fromisoformat(
                row["execution_bar_fetched_at_utc"]
            ),
            execution_bar_is_complete=bool(row["execution_bar_is_complete"]),
            source=row["source"],
            timeframe=row["timeframe"],
            price_basis=row["price_basis"],
            execution_open=Decimal(row["execution_open"]),
            execution_high=Decimal(row["execution_high"]),
            execution_low=Decimal(row["execution_low"]),
            execution_close=Decimal(row["execution_close"]),
            execution_volume=Decimal(row["execution_volume"]),
            quantity=row["quantity"],
            reference_price=Decimal(row["reference_price"]),
            execution_price=Decimal(row["execution_price"]),
            fee_yen=row["fee_yen"],
            slippage_amount_yen=row["slippage_amount_yen"],
            tick_size=Decimal(row["tick_size"]),
            gross_amount_yen=row["gross_amount_yen"],
            created_at_utc=datetime.fromisoformat(row["created_at_utc"]),
            tick_rule_id=row["tick_rule_id"],
            tick_rule_version=row["tick_rule_version"],
            stock_class=row["stock_class"],
            applicable_on=(
                None
                if row["applicable_on"] is None
                else date.fromisoformat(row["applicable_on"])
            ),
        )
