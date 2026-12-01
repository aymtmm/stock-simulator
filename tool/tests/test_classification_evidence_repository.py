from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
import sqlite3

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.classification_batch_repository import (
    ClassificationBatchRepository,
)
from stock_simulator.virtual.classification_evidence_repository import (
    ClassificationEvidenceRepository,
)
from stock_simulator.virtual.models import (
    ClassificationBatchCreate,
    ClassificationEvidence,
    ClassificationEvidenceCreate,
    ClassificationEvidenceRole,
)


TIMESTAMP = datetime(
    2026, 11, 29, 12, 30, tzinfo=timezone(timedelta(hours=9))
)
START = date(2026, 10, 1)
MID = date(2026, 10, 15)
END = date(2026, 11, 1)


def make_evidence_create(**overrides):
    values = {
        "batch_id": 1,
        "release_id": 1,
        "evidence_role": ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
        "evidence_from": START,
        "evidence_to": END,
    }
    values.update(overrides)
    return ClassificationEvidenceCreate(**values)


def make_batch(connection, *, classification_scheme="TSE_TOPIX500_V1"):
    return ClassificationBatchRepository(connection).insert(
        ClassificationBatchCreate(
            market_scope="TSE_ALL_MARKETS",
            product_scope="DOMESTIC_COMMON_STOCK",
            classification_scheme=classification_scheme,
            target_from=START,
            target_to=END,
            input_manifest_hash="b" * 64,
            result_hash="c" * 64,
            created_at_utc=TIMESTAMP,
        )
    )


def insert_release(
    connection,
    *,
    dataset_kind="COMMON_STOCK_UNIVERSE",
    document_id="release-1",
    file_sha256="a" * 64,
):
    return connection.execute(
        """INSERT INTO data_releases
           (source, document_id, official_url, retrieved_at_utc, file_sha256,
            dataset_kind, market_scope, product_scope, release_kind,
            completeness_status)
           VALUES ('JPX', ?, 'https://example.test/release',
                   '2026-11-29T03:30:00+00:00', ?, ?, 'TSE_ALL_MARKETS',
                   'DOMESTIC_COMMON_STOCK', 'COMPLETE_SNAPSHOT',
                   'VERIFIED_COMPLETE')""",
        (document_id, file_sha256, dataset_kind),
    ).lastrowid


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "classification-evidence.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_create_model_normalizes_dates_and_role_and_is_frozen():
    created = make_evidence_create(
        evidence_role="TOPIX500_MEMBERSHIP",
        evidence_from="2026-10-01",
        evidence_to=END,
    )

    assert not hasattr(created, "evidence_id")
    assert created.evidence_role is ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
    assert created.evidence_from == START
    assert created.evidence_to == END
    with pytest.raises(FrozenInstanceError):
        created.batch_id = 2


def test_saved_model_uses_the_same_date_and_role_normalization():
    evidence = ClassificationEvidence(
        evidence_id=7,
        batch_id=1,
        release_id=2,
        evidence_role="COMMON_STOCK_UNIVERSE",
        evidence_from="2026-10-01",
        evidence_to=END,
    )

    assert evidence.evidence_role is (
        ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    )
    assert evidence.evidence_from == START
    assert evidence.evidence_to == END


@pytest.mark.parametrize(
    "overrides",
    [
        {"batch_id": 0},
        {"batch_id": None},
        {"release_id": -1},
        {"release_id": None},
        {"evidence_role": None},
        {"evidence_role": ""},
        {"evidence_role": "UNSUPPORTED"},
        {"evidence_from": None},
        {"evidence_from": ""},
        {"evidence_from": "2026-02-30"},
        {"evidence_from": TIMESTAMP},
        {"evidence_to": None},
        {"evidence_to": "2026-13-01"},
        {"evidence_to": TIMESTAMP},
        {"evidence_from": END, "evidence_to": END},
        {"evidence_from": END, "evidence_to": START},
    ],
)
def test_create_model_rejects_invalid_values(overrides):
    with pytest.raises(ValueError):
        make_evidence_create(**overrides)


def test_insert_returns_database_id_and_round_trips_all_fields(connection):
    batch = make_batch(connection)
    release_id = insert_release(
        connection,
        dataset_kind="TOPIX500_MEMBERSHIP",
    )
    repository = ClassificationEvidenceRepository(connection)
    created = ClassificationEvidenceCreate(
        batch_id=batch.batch_id,
        release_id=release_id,
        evidence_role=ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        evidence_from="2026-10-01",
        evidence_to=END,
    )

    saved = repository.insert(created)

    assert saved.evidence_id > 0
    assert saved == ClassificationEvidence(
        evidence_id=saved.evidence_id,
        batch_id=batch.batch_id,
        release_id=release_id,
        evidence_role=ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        evidence_from=START,
        evidence_to=END,
    )
    assert repository.get_by_id(saved.evidence_id) == saved


def test_get_by_id_returns_none_for_missing_evidence(connection):
    repository = ClassificationEvidenceRepository(connection)

    assert repository.get_by_id(999) is None


def test_lists_filter_and_sort_deterministically(connection):
    repository = ClassificationEvidenceRepository(connection)
    first_batch = make_batch(connection)
    second_batch = make_batch(
        connection, classification_scheme="TSE_TOPIX500_V2"
    )
    common_release = insert_release(connection)
    topix_release = insert_release(
        connection,
        dataset_kind="TOPIX500_MEMBERSHIP",
        document_id="release-2",
        file_sha256="d" * 64,
    )

    later_in_first_batch = repository.insert(
        ClassificationEvidenceCreate(
            first_batch.batch_id,
            common_release,
            "COMMON_STOCK_UNIVERSE",
            MID,
            END,
        )
    )
    earlier_common = repository.insert(
        ClassificationEvidenceCreate(
            first_batch.batch_id,
            common_release,
            "COMMON_STOCK_UNIVERSE",
            START,
            END,
        )
    )
    earlier_topix = repository.insert(
        ClassificationEvidenceCreate(
            first_batch.batch_id,
            topix_release,
            "TOPIX500_MEMBERSHIP",
            START,
            END,
        )
    )
    second_batch_evidence = repository.insert(
        ClassificationEvidenceCreate(
            second_batch.batch_id,
            common_release,
            "COMMON_STOCK_UNIVERSE",
            START,
            END,
        )
    )

    assert repository.list_by_batch(first_batch.batch_id) == [
        earlier_common,
        earlier_topix,
        later_in_first_batch,
    ]
    assert repository.list_by_batch(999) == []
    assert repository.list_by_release(common_release) == [
        earlier_common,
        later_in_first_batch,
        second_batch_evidence,
    ]
    assert repository.list_by_release(999) == []


@pytest.mark.parametrize("missing", ["batch", "release"])
def test_insert_rejects_missing_batch_or_release(connection, missing):
    batch = make_batch(connection)
    release_id = insert_release(connection)
    evidence = make_evidence_create(
        batch_id=999 if missing == "batch" else batch.batch_id,
        release_id=999 if missing == "release" else release_id,
    )

    with pytest.raises(sqlite3.IntegrityError):
        ClassificationEvidenceRepository(connection).insert(evidence)


@pytest.mark.parametrize("target_status", ["ACTIVE", "SUPERSEDED"])
def test_insert_rejects_batch_not_in_building_state(connection, target_status):
    batch = make_batch(connection)
    repository = ClassificationBatchRepository(connection)
    if target_status == "ACTIVE":
        repository.activate(batch.batch_id, TIMESTAMP)
    else:
        repository.activate(batch.batch_id, TIMESTAMP)
        repository.supersede(batch.batch_id)
    release_id = insert_release(connection)

    with pytest.raises(sqlite3.IntegrityError, match="match its batch and release"):
        ClassificationEvidenceRepository(connection).insert(
            make_evidence_create(
                batch_id=batch.batch_id,
                release_id=release_id,
            )
        )


def test_insert_rejects_role_that_does_not_match_release_dataset_kind(
    connection,
):
    batch = make_batch(connection)
    release_id = insert_release(connection)

    with pytest.raises(sqlite3.IntegrityError, match="match its batch and release"):
        ClassificationEvidenceRepository(connection).insert(
            make_evidence_create(
                batch_id=batch.batch_id,
                release_id=release_id,
                evidence_role=ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
            )
        )


@pytest.mark.parametrize(
    ("evidence_from", "evidence_to"),
    [
        (date(2026, 9, 30), END),
        (START, date(2026, 11, 2)),
    ],
)
def test_insert_rejects_evidence_outside_batch_period(
    connection, evidence_from, evidence_to
):
    batch = make_batch(connection)
    release_id = insert_release(connection)

    with pytest.raises(sqlite3.IntegrityError, match="match its batch and release"):
        ClassificationEvidenceRepository(connection).insert(
            make_evidence_create(
                batch_id=batch.batch_id,
                release_id=release_id,
                evidence_from=evidence_from,
                evidence_to=evidence_to,
            )
        )


def test_insert_propagates_exact_unique_key_violation(connection):
    batch = make_batch(connection)
    release_id = insert_release(connection)
    repository = ClassificationEvidenceRepository(connection)
    repository.insert(
        make_evidence_create(
            batch_id=batch.batch_id,
            release_id=release_id,
        )
    )

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        repository.insert(
            make_evidence_create(
                batch_id=batch.batch_id,
                release_id=release_id,
                evidence_to=MID,
            )
        )


def test_repository_has_no_update_or_delete_and_database_rejects_both(
    connection,
):
    batch = make_batch(connection)
    release_id = insert_release(connection)
    repository = ClassificationEvidenceRepository(connection)
    saved = repository.insert(
        make_evidence_create(
            batch_id=batch.batch_id,
            release_id=release_id,
        )
    )

    assert not hasattr(repository, "update")
    assert not hasattr(repository, "delete")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            "UPDATE classification_evidence SET evidence_to = ? "
            "WHERE evidence_id = ?",
            (MID.isoformat(), saved.evidence_id),
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM classification_evidence WHERE evidence_id = ?",
            (saved.evidence_id,),
        )


def test_multiple_inserts_can_be_rolled_back_by_caller(connection):
    batch = make_batch(connection)
    release_id = insert_release(connection)
    repository = ClassificationEvidenceRepository(connection)
    connection.commit()
    connection.execute("BEGIN")

    first = repository.insert(
        make_evidence_create(
            batch_id=batch.batch_id,
            release_id=release_id,
            evidence_from=START,
        )
    )
    second = repository.insert(
        make_evidence_create(
            batch_id=batch.batch_id,
            release_id=release_id,
            evidence_from=MID,
        )
    )

    assert first.evidence_id != second.evidence_id
    assert connection.in_transaction
    assert len(repository.list_by_batch(batch.batch_id)) == 2
    connection.rollback()

    assert repository.list_by_batch(batch.batch_id) == []
