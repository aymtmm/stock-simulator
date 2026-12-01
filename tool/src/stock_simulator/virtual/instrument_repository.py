from datetime import date, datetime
import sqlite3

from .models import (
    Instrument,
    InstrumentCreate,
    InstrumentProductType,
)


class InstrumentNotFoundError(ValueError):
    pass


class InstrumentDataIntegrityError(RuntimeError):
    pass


class InstrumentRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert(self, instrument: InstrumentCreate) -> Instrument:
        cursor = self._connection.execute(
            """INSERT INTO instruments
               (product_type, market_scope, active_from, active_to,
                registered_release_id, created_at_utc)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                instrument.product_type.value,
                instrument.market_scope,
                self._date_to_text(instrument.active_from),
                self._date_to_text(instrument.active_to),
                instrument.registered_release_id,
                instrument.created_at_utc.isoformat(),
            ),
        )
        instrument_id = cursor.lastrowid
        if instrument_id is None:
            raise InstrumentDataIntegrityError(
                "Inserted instrument has no database ID"
            )
        saved = self.get_by_id(instrument_id)
        if saved is None:
            raise InstrumentDataIntegrityError(
                f"Inserted instrument {instrument_id} could not be loaded"
            )
        return saved

    def get_by_id(self, instrument_id: int) -> Instrument | None:
        row = self._connection.execute(
            "SELECT * FROM instruments WHERE instrument_id = ?",
            (instrument_id,),
        ).fetchone()
        return None if row is None else self._to_instrument(row)

    def set_active_period(
        self,
        instrument_id: int,
        *,
        active_from: date | str | None,
        active_to: date | str | None,
    ) -> Instrument:
        instrument = self.get_by_id(instrument_id)
        if instrument is None:
            raise InstrumentNotFoundError(
                f"Instrument not found: {instrument_id}"
            )

        updated_period = InstrumentCreate(
            product_type=instrument.product_type,
            market_scope=instrument.market_scope,
            created_at_utc=instrument.created_at_utc,
            active_from=active_from,
            active_to=active_to,
            registered_release_id=instrument.registered_release_id,
        )
        if (
            updated_period.active_from == instrument.active_from
            and updated_period.active_to == instrument.active_to
        ):
            return instrument

        cursor = self._connection.execute(
            """UPDATE instruments
               SET active_from = ?, active_to = ?
               WHERE instrument_id = ?""",
            (
                self._date_to_text(updated_period.active_from),
                self._date_to_text(updated_period.active_to),
                instrument_id,
            ),
        )
        if cursor.rowcount != 1:
            raise InstrumentNotFoundError(
                f"Instrument not found: {instrument_id}"
            )
        saved = self.get_by_id(instrument_id)
        if saved is None:
            raise InstrumentNotFoundError(
                f"Instrument not found: {instrument_id}"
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

    @classmethod
    def _to_instrument(cls, row: sqlite3.Row) -> Instrument:
        return Instrument(
            instrument_id=row["instrument_id"],
            product_type=InstrumentProductType(row["product_type"]),
            market_scope=row["market_scope"],
            active_from=cls._date_from_text(row["active_from"]),
            active_to=cls._date_from_text(row["active_to"]),
            registered_release_id=row["registered_release_id"],
            created_at_utc=datetime.fromisoformat(row["created_at_utc"]),
        )
