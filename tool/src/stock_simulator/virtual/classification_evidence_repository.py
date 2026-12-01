import sqlite3

from .models import (
    ClassificationEvidence,
    ClassificationEvidenceCreate,
    ClassificationEvidenceRole,
)


class ClassificationEvidenceIntegrityError(RuntimeError):
    pass


class ClassificationEvidenceRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def insert(
        self, evidence: ClassificationEvidenceCreate
    ) -> ClassificationEvidence:
        cursor = self._connection.execute(
            """INSERT INTO classification_evidence
               (batch_id, release_id, evidence_role, evidence_from, evidence_to)
               VALUES (?, ?, ?, ?, ?)""",
            (
                evidence.batch_id,
                evidence.release_id,
                evidence.evidence_role.value,
                evidence.evidence_from.isoformat(),
                evidence.evidence_to.isoformat(),
            ),
        )
        evidence_id = cursor.lastrowid
        if evidence_id is None:
            raise ClassificationEvidenceIntegrityError(
                "Inserted classification evidence has no database ID"
            )
        saved = self.get_by_id(evidence_id)
        if saved is None:
            raise ClassificationEvidenceIntegrityError(
                f"Inserted classification evidence {evidence_id} "
                "could not be loaded"
            )
        return saved

    def get_by_id(self, evidence_id: int) -> ClassificationEvidence | None:
        row = self._connection.execute(
            "SELECT * FROM classification_evidence WHERE evidence_id = ?",
            (evidence_id,),
        ).fetchone()
        return None if row is None else self._to_classification_evidence(row)

    def list_by_batch(self, batch_id: int) -> list[ClassificationEvidence]:
        rows = self._connection.execute(
            """SELECT * FROM classification_evidence
               WHERE batch_id = ?
               ORDER BY evidence_from, evidence_id""",
            (batch_id,),
        ).fetchall()
        return [self._to_classification_evidence(row) for row in rows]

    def list_by_release(self, release_id: int) -> list[ClassificationEvidence]:
        rows = self._connection.execute(
            """SELECT * FROM classification_evidence
               WHERE release_id = ?
               ORDER BY batch_id, evidence_from, evidence_id""",
            (release_id,),
        ).fetchall()
        return [self._to_classification_evidence(row) for row in rows]

    @staticmethod
    def _to_classification_evidence(
        row: sqlite3.Row,
    ) -> ClassificationEvidence:
        return ClassificationEvidence(
            evidence_id=row["evidence_id"],
            batch_id=row["batch_id"],
            release_id=row["release_id"],
            evidence_role=ClassificationEvidenceRole(row["evidence_role"]),
            evidence_from=row["evidence_from"],
            evidence_to=row["evidence_to"],
        )
