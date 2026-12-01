from dataclasses import FrozenInstanceError
from datetime import date, datetime, timezone
import sqlite3

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.classification_batch_repository import (
    ClassificationBatchRepository,
)
from stock_simulator.virtual.instrument_classification_repository import (
    InstrumentClassificationRepository,
)
from stock_simulator.virtual.models import (
    ClassificationBatchCreate,
    InstrumentClassification,
    InstrumentClassificationCreate,
    InstrumentClassificationType,
)


START = date(2026, 10, 1)
MID = date(2026, 10, 15)
END = date(2026, 11, 1)
TIMESTAMP = datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)


def make_classification_create(**overrides):
    values = {
        "batch_id": 1,
        "instrument_id": 1,
        "classification": InstrumentClassificationType.TOPIX500,
        "valid_from": START,
        "valid_to": END,
    }
    values.update(overrides)
    return InstrumentClassificationCreate(**values)


def make_batch(connection, *, scheme="TSE_TOPIX500_V1"):
    return ClassificationBatchRepository(connection).insert(
        ClassificationBatchCreate(
            market_scope="TSE_ALL_MARKETS",
            product_scope="DOMESTIC_COMMON_STOCK",
            classification_scheme=scheme,
            target_from=START,
            target_to=END,
            input_manifest_hash="b" * 64,
            result_hash="c" * 64,
            created_at_utc=TIMESTAMP,
        )
    )


def insert_instrument(
    connection,
    *,
    product_type="DOMESTIC_COMMON_STOCK",
    market_scope="TSE_ALL_MARKETS",
    active_to=END,
):
    return connection.execute(
        """INSERT INTO instruments
           (product_type, market_scope, active_from, active_to,
            created_at_utc)
           VALUES (?, ?, ?, ?, ?)""",
        (product_type, market_scope, START.isoformat(),
         None if active_to is None else active_to.isoformat(),
         TIMESTAMP.isoformat()),
    ).lastrowid


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "instrument-classifications.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_create_model_normalizes_values_and_is_frozen():
    created = make_classification_create(
        classification="OTHER_STOCK",
        valid_from="2026-10-01",
        valid_to=None,
    )

    assert not hasattr(created, "classification_id")
    assert created.classification is InstrumentClassificationType.OTHER_STOCK
    assert created.valid_from == START
    assert created.valid_to is None
    with pytest.raises(FrozenInstanceError):
        created.batch_id = 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"batch_id": 0},
        {"batch_id": None},
        {"instrument_id": -1},
        {"instrument_id": None},
        {"classification": None},
        {"classification": ""},
        {"classification": "UNCLASSIFIED"},
        {"valid_from": None},
        {"valid_from": ""},
        {"valid_from": "2026-02-30"},
        {"valid_from": datetime(2026, 10, 1)},
        {"valid_to": "2026-13-01"},
        {"valid_to": datetime(2026, 11, 1)},
        {"valid_from": END, "valid_to": END},
        {"valid_from": END, "valid_to": START},
    ],
)
def test_create_model_rejects_invalid_values(overrides):
    with pytest.raises(ValueError):
        make_classification_create(**overrides)


def test_saved_model_and_create_model_share_normalization():
    saved = InstrumentClassification(
        classification_id=1,
        batch_id=2,
        instrument_id=3,
        classification="TOPIX500",
        valid_from="2026-10-01",
        valid_to=END,
    )

    assert saved.classification is InstrumentClassificationType.TOPIX500
    assert saved.valid_from == START
    assert saved.valid_to == END


def test_insert_returns_database_id_and_round_trips_all_fields(connection):
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection)
    repository = InstrumentClassificationRepository(connection)
    created = make_classification_create(
        batch_id=batch.batch_id,
        instrument_id=instrument_id,
        classification=InstrumentClassificationType.OTHER_STOCK,
    )

    saved = repository.insert(created)

    assert saved.classification_id > 0
    assert saved == InstrumentClassification(
        classification_id=saved.classification_id,
        batch_id=batch.batch_id,
        instrument_id=instrument_id,
        classification=InstrumentClassificationType.OTHER_STOCK,
        valid_from=START,
        valid_to=END,
    )
    assert repository.get_by_id(saved.classification_id) == saved


def test_insert_and_get_by_id_support_nullable_valid_to(connection):
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection, active_to=None)
    repository = InstrumentClassificationRepository(connection)

    saved = repository.insert(
        make_classification_create(
            batch_id=batch.batch_id,
            instrument_id=instrument_id,
            valid_to=None,
        )
    )

    assert saved.valid_to is None
    assert repository.get_by_id(999) is None


def test_lists_filter_and_sort_deterministically(connection):
    repository = InstrumentClassificationRepository(connection)
    first_batch = make_batch(connection)
    second_batch = make_batch(connection, scheme="TSE_TOPIX500_V2")
    first_instrument = insert_instrument(connection)
    second_instrument = insert_instrument(connection)

    later = repository.insert(
        make_classification_create(
            batch_id=first_batch.batch_id,
            instrument_id=first_instrument,
            valid_from=MID,
        )
    )
    earlier = repository.insert(
        make_classification_create(
            batch_id=first_batch.batch_id,
            instrument_id=first_instrument,
            valid_to=MID,
        )
    )
    other_instrument = repository.insert(
        make_classification_create(
            batch_id=first_batch.batch_id,
            instrument_id=second_instrument,
        )
    )
    other_batch = repository.insert(
        make_classification_create(
            batch_id=second_batch.batch_id,
            instrument_id=first_instrument,
        )
    )

    assert repository.list_by_batch(first_batch.batch_id) == [
        earlier,
        other_instrument,
        later,
    ]
    assert repository.list_by_batch(999) == []
    assert repository.list_by_instrument(first_instrument) == [
        earlier,
        later,
        other_batch,
    ]
    assert repository.list_by_instrument(999) == []


def test_insert_propagates_foreign_key_violations(connection):
    connection.execute("DROP TRIGGER trg_instrument_classifications_identity")
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection)
    repository = InstrumentClassificationRepository(connection)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        repository.insert(
            make_classification_create(batch_id=999, instrument_id=instrument_id)
        )
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        repository.insert(
            make_classification_create(batch_id=batch.batch_id, instrument_id=999)
        )


def test_insert_propagates_unique_constraint_violation(connection):
    connection.execute(
        "DROP TRIGGER trg_instrument_classifications_no_overlap"
    )
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection)
    repository = InstrumentClassificationRepository(connection)
    created = make_classification_create(
        batch_id=batch.batch_id,
        instrument_id=instrument_id,
    )
    repository.insert(created)

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        repository.insert(created)


def test_insert_propagates_trigger_rejections(connection):
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection)
    connection.execute(
        """UPDATE classification_batches
           SET status = 'ACTIVE', activated_at_utc = ?
           WHERE batch_id = ?""",
        (TIMESTAMP.isoformat(), batch.batch_id),
    )

    with pytest.raises(sqlite3.IntegrityError, match="BUILDING batch"):
        InstrumentClassificationRepository(connection).insert(
            make_classification_create(
                batch_id=batch.batch_id,
                instrument_id=instrument_id,
            )
        )


def test_insert_propagates_overlapping_period_trigger_rejection(connection):
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection)
    repository = InstrumentClassificationRepository(connection)
    repository.insert(
        make_classification_create(
            batch_id=batch.batch_id,
            instrument_id=instrument_id,
            valid_to=MID,
        )
    )

    with pytest.raises(sqlite3.IntegrityError, match="validity periods overlap"):
        repository.insert(
            make_classification_create(
                batch_id=batch.batch_id,
                instrument_id=instrument_id,
                valid_from=date(2026, 10, 10),
            )
        )


def test_repository_does_not_commit_and_caller_can_rollback(connection):
    batch = make_batch(connection)
    instrument_id = insert_instrument(connection)
    repository = InstrumentClassificationRepository(connection)

    saved = repository.insert(
        make_classification_create(
            batch_id=batch.batch_id,
            instrument_id=instrument_id,
        )
    )

    assert connection.in_transaction
    assert repository.get_by_id(saved.classification_id) == saved
    connection.rollback()
    assert repository.get_by_id(saved.classification_id) is None


def test_repository_does_not_expose_update_or_delete(connection):
    repository = InstrumentClassificationRepository(connection)

    assert not hasattr(repository, "update")
    assert not hasattr(repository, "delete")
