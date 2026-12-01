from datetime import date, datetime
import sqlite3

from .models import InstrumentSymbol, InstrumentSymbolCreate


class InstrumentSymbolNotFoundError(ValueError):
    pass


class InstrumentSymbolAlreadyClosedError(ValueError):
    pass


class InstrumentSymbolIntegrityError(RuntimeError):
    pass


class InstrumentSymbolRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert(self, symbol: InstrumentSymbolCreate) -> InstrumentSymbol:
        cursor = self._connection.execute(
            """INSERT INTO instrument_symbols
               (instrument_id, exchange, symbol, valid_from, valid_to,
                source_release_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                symbol.instrument_id,
                symbol.exchange,
                symbol.symbol,
                symbol.valid_from.isoformat(),
                self._date_to_text(symbol.valid_to),
                symbol.source_release_id,
            ),
        )
        instrument_symbol_id = cursor.lastrowid
        if instrument_symbol_id is None:
            raise InstrumentSymbolIntegrityError(
                "Inserted instrument symbol has no database ID"
            )
        saved = self.get_by_id(instrument_symbol_id)
        if saved is None:
            raise InstrumentSymbolIntegrityError(
                f"Inserted instrument symbol {instrument_symbol_id} "
                "could not be loaded"
            )
        return saved

    def get_by_id(self, instrument_symbol_id: int) -> InstrumentSymbol | None:
        row = self._connection.execute(
            """SELECT * FROM instrument_symbols
               WHERE instrument_symbol_id = ?""",
            (instrument_symbol_id,),
        ).fetchone()
        return None if row is None else self._to_instrument_symbol(row)

    def list_by_instrument(
        self, instrument_id: int
    ) -> list[InstrumentSymbol]:
        rows = self._connection.execute(
            """SELECT * FROM instrument_symbols
               WHERE instrument_id = ?
               ORDER BY valid_from, instrument_symbol_id""",
            (instrument_id,),
        ).fetchall()
        return [self._to_instrument_symbol(row) for row in rows]

    def get_active(
        self, exchange: str, symbol: str, as_of: date
    ) -> InstrumentSymbol | None:
        self._validate_lookup_text(exchange, "exchange")
        self._validate_lookup_text(symbol, "symbol")
        if isinstance(as_of, datetime) or not isinstance(as_of, date):
            raise ValueError("as_of must be a date")
        as_of_text = as_of.isoformat()
        rows = self._connection.execute(
            """SELECT * FROM instrument_symbols
               WHERE exchange = ? AND symbol = ?
                 AND valid_from <= ?
                 AND (valid_to IS NULL OR ? < valid_to)
               LIMIT 2""",
            (exchange, symbol, as_of_text, as_of_text),
        ).fetchall()
        if len(rows) > 1:
            raise InstrumentSymbolIntegrityError(
                f"Multiple active symbol histories found for "
                f"{exchange!r} {symbol!r} on {as_of_text}"
            )
        return None if not rows else self._to_instrument_symbol(rows[0])

    def close(
        self, instrument_symbol_id: int, valid_to: date | str
    ) -> InstrumentSymbol:
        current = self.get_by_id(instrument_symbol_id)
        if current is None:
            raise InstrumentSymbolNotFoundError(
                f"Instrument symbol not found: {instrument_symbol_id}"
            )

        updated_symbol = InstrumentSymbolCreate(
            instrument_id=current.instrument_id,
            exchange=current.exchange,
            symbol=current.symbol,
            valid_from=current.valid_from,
            valid_to=valid_to,
            source_release_id=current.source_release_id,
        )
        if updated_symbol.valid_to is None:
            raise ValueError("valid_to is required to close an instrument symbol")
        if current.valid_to is not None:
            if current.valid_to == updated_symbol.valid_to:
                return current
            raise InstrumentSymbolAlreadyClosedError(
                f"Instrument symbol is already closed: {instrument_symbol_id}"
            )

        cursor = self._connection.execute(
            """UPDATE instrument_symbols
               SET valid_to = ?
               WHERE instrument_symbol_id = ? AND valid_to IS NULL""",
            (updated_symbol.valid_to.isoformat(), instrument_symbol_id),
        )
        if cursor.rowcount == 0:
            latest = self.get_by_id(instrument_symbol_id)
            if latest is None:
                raise InstrumentSymbolNotFoundError(
                    f"Instrument symbol not found: {instrument_symbol_id}"
                )
            if latest.valid_to == updated_symbol.valid_to:
                return latest
            if latest.valid_to is not None:
                raise InstrumentSymbolAlreadyClosedError(
                    f"Instrument symbol is already closed: "
                    f"{instrument_symbol_id}"
                )
            raise InstrumentSymbolIntegrityError(
                f"Instrument symbol could not be closed: {instrument_symbol_id}"
            )

        saved = self.get_by_id(instrument_symbol_id)
        if saved is None:
            raise InstrumentSymbolNotFoundError(
                f"Instrument symbol not found: {instrument_symbol_id}"
            )
        return saved

    @staticmethod
    def _date_to_text(value: date | None) -> str | None:
        return None if value is None else value.isoformat()

    @staticmethod
    def _date_from_text(value: str | None) -> date | None:
        if value is None:
            return None
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("Database date must use YYYY-MM-DD format")
        return parsed

    @staticmethod
    def _validate_lookup_text(value: str, field_name: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must not be empty")

    @classmethod
    def _to_instrument_symbol(
        cls, row: sqlite3.Row
    ) -> InstrumentSymbol:
        return InstrumentSymbol(
            instrument_symbol_id=row["instrument_symbol_id"],
            instrument_id=row["instrument_id"],
            exchange=row["exchange"],
            symbol=row["symbol"],
            valid_from=cls._date_from_text(row["valid_from"]),
            valid_to=cls._date_from_text(row["valid_to"]),
            source_release_id=row["source_release_id"],
        )