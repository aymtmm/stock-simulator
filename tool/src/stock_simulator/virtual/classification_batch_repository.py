from datetime import date, datetime
import sqlite3
from typing import NoReturn

from .models import (
    ClassificationBatch,
    ClassificationBatchCreate,
    ClassificationBatchStatus,
)


class ClassificationBatchNotFoundError(ValueError):
    pass


class ClassificationBatchStateError(ValueError):
    pass


class ClassificationBatchIntegrityError(RuntimeError):
    pass


class ClassificationBatchRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert(self, batch: ClassificationBatchCreate) -> ClassificationBatch:
        cursor = self._connection.execute(
            """INSERT INTO classification_batches
               (market_scope, product_scope, classification_scheme,
                target_from, target_to, status, supersedes_batch_id,
                input_manifest_hash, result_hash, created_at_utc,
                activated_at_utc)
               VALUES (?, ?, ?, ?, ?, 'BUILDING', ?, ?, ?, ?, NULL)""",
            (
                batch.market_scope,
                batch.product_scope,
                batch.classification_scheme,
                batch.target_from.isoformat(),
                batch.target_to.isoformat(),
                batch.supersedes_batch_id,
                batch.input_manifest_hash,
                batch.result_hash,
                batch.created_at_utc.isoformat(),
            ),
        )
        batch_id = cursor.lastrowid
        if batch_id is None:
            raise ClassificationBatchIntegrityError(
                "Inserted classification batch has no database ID"
            )
        saved = self.get_by_id(batch_id)
        if saved is None:
            raise ClassificationBatchIntegrityError(
                f"Inserted classification batch {batch_id} could not be loaded"
            )
        return saved

    def get_by_id(self, batch_id: int) -> ClassificationBatch | None:
        row = self._connection.execute(
            "SELECT * FROM classification_batches WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        return None if row is None else self._to_classification_batch(row)

    def list_by_status(
        self, status: ClassificationBatchStatus | str
    ) -> list[ClassificationBatch]:
        try:
            normalized_status = ClassificationBatchStatus(status)
        except (TypeError, ValueError) as exc:
            raise ValueError("status is not supported") from exc
        rows = self._connection.execute(
            """SELECT * FROM classification_batches
               WHERE status = ?
               ORDER BY batch_id""",
            (normalized_status.value,),
        ).fetchall()
        return [self._to_classification_batch(row) for row in rows]

    def get_active(
        self,
        market_scope: str,
        product_scope: str,
        classification_scheme: str,
        as_of: date | str,
    ) -> ClassificationBatch | None:
        self._validate_text(market_scope, "market_scope")
        self._validate_text(product_scope, "product_scope")
        self._validate_text(classification_scheme, "classification_scheme")
        as_of_text = self._as_of_to_text(as_of)
        rows = self._connection.execute(
            """SELECT * FROM classification_batches
               WHERE status = 'ACTIVE'
                 AND market_scope = ?
                 AND product_scope = ?
                 AND classification_scheme = ?
                 AND target_from <= ?
                 AND ? < target_to
               ORDER BY batch_id
               LIMIT 2""",
            (
                market_scope,
                product_scope,
                classification_scheme,
                as_of_text,
                as_of_text,
            ),
        ).fetchall()
        if len(rows) > 1:
            raise ClassificationBatchIntegrityError(
                "Multiple active classification batches found for "
                f"{market_scope!r}, {product_scope!r}, "
                f"{classification_scheme!r} on {as_of_text}"
            )
        return None if not rows else self._to_classification_batch(rows[0])

    def activate(
        self, batch_id: int, activated_at_utc: datetime
    ) -> ClassificationBatch:
        current = self.get_by_id(batch_id)
        if current is None:
            raise ClassificationBatchNotFoundError(
                f"Classification batch not found: {batch_id}"
            )
        if current.status is not ClassificationBatchStatus.BUILDING:
            raise ClassificationBatchStateError(
                f"Classification batch {batch_id} is not BUILDING"
            )

        candidate = ClassificationBatch(
            batch_id=current.batch_id,
            market_scope=current.market_scope,
            product_scope=current.product_scope,
            classification_scheme=current.classification_scheme,
            target_from=current.target_from,
            target_to=current.target_to,
            status=ClassificationBatchStatus.ACTIVE,
            input_manifest_hash=current.input_manifest_hash,
            result_hash=current.result_hash,
            created_at_utc=current.created_at_utc,
            supersedes_batch_id=current.supersedes_batch_id,
            activated_at_utc=activated_at_utc,
        )
        activated_at_utc = candidate.activated_at_utc
        if activated_at_utc is None:
            raise ClassificationBatchIntegrityError(
                "Activated classification batch has no activation timestamp"
            )
        cursor = self._connection.execute(
            """UPDATE classification_batches
               SET status = 'ACTIVE', activated_at_utc = ?
               WHERE batch_id = ? AND status = 'BUILDING'""",
            (activated_at_utc.isoformat(), batch_id),
        )
        if cursor.rowcount != 1:
            latest = self.get_by_id(batch_id)
            self._raise_transition_error(batch_id, latest, "BUILDING")
        return self._get_saved_batch(batch_id)

    def supersede(self, batch_id: int) -> ClassificationBatch:
        current = self.get_by_id(batch_id)
        if current is None:
            raise ClassificationBatchNotFoundError(
                f"Classification batch not found: {batch_id}"
            )
        if current.status is not ClassificationBatchStatus.ACTIVE:
            raise ClassificationBatchStateError(
                f"Classification batch {batch_id} is not ACTIVE"
            )

        cursor = self._connection.execute(
            """UPDATE classification_batches
               SET status = 'SUPERSEDED'
               WHERE batch_id = ? AND status = 'ACTIVE'""",
            (batch_id,),
        )
        if cursor.rowcount != 1:
            latest = self.get_by_id(batch_id)
            self._raise_transition_error(batch_id, latest, "ACTIVE")
        return self._get_saved_batch(batch_id)

    @staticmethod
    def _validate_text(value: str, field_name: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must not be empty")

    @staticmethod
    def _as_of_to_text(value: date | str) -> str:
        if isinstance(value, datetime):
            raise ValueError("as_of must be a date, not a datetime")
        if isinstance(value, date):
            return value.isoformat()
        if not isinstance(value, str):
            raise ValueError("as_of must be a date in YYYY-MM-DD format")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                "as_of must be a valid date in YYYY-MM-DD format"
            ) from exc
        if parsed.isoformat() != value:
            raise ValueError("as_of must use YYYY-MM-DD format")
        return parsed.isoformat()

    @staticmethod
    def _date_from_text(value: str) -> date:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("Database date must use YYYY-MM-DD format")
        return parsed

    def _get_saved_batch(self, batch_id: int) -> ClassificationBatch:
        saved = self.get_by_id(batch_id)
        if saved is None:
            raise ClassificationBatchIntegrityError(
                f"Classification batch {batch_id} could not be loaded"
            )
        return saved

    @staticmethod
    def _raise_transition_error(
        batch_id: int,
        latest: ClassificationBatch | None,
        expected_status: str,
    ) -> NoReturn:
        if latest is None:
            raise ClassificationBatchNotFoundError(
                f"Classification batch not found: {batch_id}"
            )
        raise ClassificationBatchStateError(
            f"Classification batch {batch_id} is not {expected_status}"
        )

    @classmethod
    def _to_classification_batch(
        cls, row: sqlite3.Row
    ) -> ClassificationBatch:
        return ClassificationBatch(
            batch_id=row["batch_id"],
            market_scope=row["market_scope"],
            product_scope=row["product_scope"],
            classification_scheme=row["classification_scheme"],
            target_from=cls._date_from_text(row["target_from"]),
            target_to=cls._date_from_text(row["target_to"]),
            status=ClassificationBatchStatus(row["status"]),
            input_manifest_hash=row["input_manifest_hash"],
            result_hash=row["result_hash"],
            created_at_utc=datetime.fromisoformat(row["created_at_utc"]),
            supersedes_batch_id=row["supersedes_batch_id"],
            activated_at_utc=(
                None
                if row["activated_at_utc"] is None
                else datetime.fromisoformat(row["activated_at_utc"])
            ),
        )
