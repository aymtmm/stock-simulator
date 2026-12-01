import sqlite3

from .models import (
    InstrumentClassification,
    InstrumentClassificationCreate,
)


class InstrumentClassificationIntegrityError(RuntimeError):
    pass


class InstrumentClassificationRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert(
        self, classification: InstrumentClassificationCreate
    ) -> InstrumentClassification:
        cursor = self._connection.execute(
            """INSERT INTO instrument_classifications
               (batch_id, instrument_id, classification, valid_from, valid_to)
               VALUES (?, ?, ?, ?, ?)""",
            (
                classification.batch_id,
                classification.instrument_id,
                classification.classification.value,
                classification.valid_from.isoformat(),
                (
                    None
                    if classification.valid_to is None
                    else classification.valid_to.isoformat()
                ),
            ),
        )
        classification_id = cursor.lastrowid
        if classification_id is None:
            raise InstrumentClassificationIntegrityError(
                "Inserted instrument classification has no database ID"
            )
        saved = self.get_by_id(classification_id)
        if saved is None:
            raise InstrumentClassificationIntegrityError(
                f"Inserted instrument classification {classification_id} "
                "could not be loaded"
            )
        return saved

    def get_by_id(
        self, classification_id: int
    ) -> InstrumentClassification | None:
        row = self._connection.execute(
            """SELECT * FROM instrument_classifications
               WHERE classification_id = ?""",
            (classification_id,),
        ).fetchone()
        return None if row is None else self._to_instrument_classification(row)

    def list_by_batch(self, batch_id: int) -> list[InstrumentClassification]:
        rows = self._connection.execute(
            """SELECT * FROM instrument_classifications
               WHERE batch_id = ?
               ORDER BY valid_from, classification_id""",
            (batch_id,),
        ).fetchall()
        return [self._to_instrument_classification(row) for row in rows]

    def list_by_instrument(
        self, instrument_id: int
    ) -> list[InstrumentClassification]:
        rows = self._connection.execute(
            """SELECT * FROM instrument_classifications
               WHERE instrument_id = ?
               ORDER BY batch_id, valid_from, classification_id""",
            (instrument_id,),
        ).fetchall()
        return [self._to_instrument_classification(row) for row in rows]

    @staticmethod
    def _to_instrument_classification(
        row: sqlite3.Row,
    ) -> InstrumentClassification:
        return InstrumentClassification(
            classification_id=row["classification_id"],
            batch_id=row["batch_id"],
            instrument_id=row["instrument_id"],
            classification=row["classification"],
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
        )
