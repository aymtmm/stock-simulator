from datetime import date, datetime
import sqlite3

from .models import (
    DataRelease,
    DataReleaseCompletenessStatus,
    DataReleaseDatasetKind,
    DataReleaseKind,
)


class DataReleaseFormatConflictError(ValueError):
    pass


class DataReleaseRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert(
        self,
        *,
        source: str,
        document_id: str,
        official_url: str,
        retrieved_at_utc: datetime,
        file_sha256: str,
        dataset_kind: DataReleaseDatasetKind | str,
        market_scope: str,
        product_scope: str,
        release_kind: DataReleaseKind | str,
        completeness_status: DataReleaseCompletenessStatus | str,
        version: str | None = None,
        published_on: date | str | None = None,
        effective_from: date | str | None = None,
        effective_to: date | str | None = None,
        snapshot_as_of: date | str | None = None,
        coverage_from: date | str | None = None,
        coverage_to: date | str | None = None,
        verification_method: str | None = None,
        record_count: int | None = None,
        expected_record_count: int | None = None,
        base_release_id: int | None = None,
        supersedes_release_id: int | None = None,
        format_id: str | None = None,
        format_version: str | None = None,
    ) -> DataRelease:
        # Validate and normalize all values before issuing SQL.
        validation_id = 1
        while validation_id in (base_release_id, supersedes_release_id):
            validation_id += 1
        candidate = DataRelease(
            release_id=validation_id,
            source=source,
            document_id=document_id,
            official_url=official_url,
            retrieved_at_utc=retrieved_at_utc,
            file_sha256=file_sha256,
            dataset_kind=dataset_kind,
            market_scope=market_scope,
            product_scope=product_scope,
            release_kind=release_kind,
            completeness_status=completeness_status,
            version=version,
            published_on=published_on,
            effective_from=effective_from,
            effective_to=effective_to,
            snapshot_as_of=snapshot_as_of,
            coverage_from=coverage_from,
            coverage_to=coverage_to,
            verification_method=verification_method,
            record_count=record_count,
            expected_record_count=expected_record_count,
            base_release_id=base_release_id,
            supersedes_release_id=supersedes_release_id,
            format_id=format_id,
            format_version=format_version,
        )

        self._ensure_sha_format_consistency(candidate)
        try:
            cursor = self._connection.execute(
                """INSERT INTO data_releases
                   (source, document_id, version, official_url, published_on,
                    effective_from, effective_to, snapshot_as_of, coverage_from,
                    coverage_to, retrieved_at_utc, file_sha256, dataset_kind,
                    market_scope, product_scope, release_kind,
                    completeness_status, verification_method, record_count,
                    expected_record_count, base_release_id,
                    supersedes_release_id, format_id, format_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                           ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    candidate.source,
                    candidate.document_id,
                    candidate.version,
                    candidate.official_url,
                    self._date_to_text(candidate.published_on),
                    self._date_to_text(candidate.effective_from),
                    self._date_to_text(candidate.effective_to),
                    self._date_to_text(candidate.snapshot_as_of),
                    self._date_to_text(candidate.coverage_from),
                    self._date_to_text(candidate.coverage_to),
                    candidate.retrieved_at_utc.isoformat(),
                    candidate.file_sha256,
                    candidate.dataset_kind.value,
                    candidate.market_scope,
                    candidate.product_scope,
                    candidate.release_kind.value,
                    candidate.completeness_status.value,
                    candidate.verification_method,
                    candidate.record_count,
                    candidate.expected_record_count,
                    candidate.base_release_id,
                    candidate.supersedes_release_id,
                    candidate.format_id,
                    candidate.format_version,
                ),
            )
        except sqlite3.IntegrityError as exc:
            try:
                self._ensure_sha_format_consistency(candidate)
            except DataReleaseFormatConflictError as conflict:
                raise conflict from exc
            raise
        release_id = cursor.lastrowid
        if release_id is None:
            raise RuntimeError("Inserted data release has no database ID")
        saved = self.get_by_id(release_id)
        if saved is None:
            raise RuntimeError(
                f"Inserted data release {release_id} could not be loaded"
            )
        return saved

    def get_by_id(self, release_id: int) -> DataRelease | None:
        row = self._connection.execute(
            "SELECT * FROM data_releases WHERE release_id = ?",
            (release_id,),
        ).fetchone()
        return None if row is None else self._to_data_release(row)

    def get_by_identity(
        self, source: str, document_id: str, file_sha256: str
    ) -> DataRelease | None:
        row = self._connection.execute(
            """SELECT * FROM data_releases
               WHERE source = ? AND document_id = ? AND file_sha256 = ?""",
            (source, document_id, file_sha256),
        ).fetchone()
        return None if row is None else self._to_data_release(row)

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
    def _to_data_release(cls, row: sqlite3.Row) -> DataRelease:
        return DataRelease(
            release_id=row["release_id"],
            source=row["source"],
            document_id=row["document_id"],
            version=row["version"],
            official_url=row["official_url"],
            published_on=cls._date_from_text(row["published_on"]),
            effective_from=cls._date_from_text(row["effective_from"]),
            effective_to=cls._date_from_text(row["effective_to"]),
            snapshot_as_of=cls._date_from_text(row["snapshot_as_of"]),
            coverage_from=cls._date_from_text(row["coverage_from"]),
            coverage_to=cls._date_from_text(row["coverage_to"]),
            retrieved_at_utc=datetime.fromisoformat(row["retrieved_at_utc"]),
            file_sha256=row["file_sha256"],
            dataset_kind=DataReleaseDatasetKind(row["dataset_kind"]),
            market_scope=row["market_scope"],
            product_scope=row["product_scope"],
            release_kind=DataReleaseKind(row["release_kind"]),
            completeness_status=DataReleaseCompletenessStatus(
                row["completeness_status"]
            ),
            verification_method=row["verification_method"],
            record_count=row["record_count"],
            expected_record_count=row["expected_record_count"],
            base_release_id=row["base_release_id"],
            supersedes_release_id=row["supersedes_release_id"],
            format_id=row["format_id"],
            format_version=row["format_version"],
        )

    def _ensure_sha_format_consistency(
        self, candidate: DataRelease
    ) -> None:
        rows = self._connection.execute(
            """SELECT format_id, format_version
               FROM data_releases WHERE file_sha256 = ?""",
            (candidate.file_sha256,),
        ).fetchall()
        for row in rows:
            if (
                row["format_id"] != candidate.format_id
                or row["format_version"] != candidate.format_version
            ):
                raise DataReleaseFormatConflictError(
                    "This file SHA-256 is already associated with different "
                    "format identification"
                )
