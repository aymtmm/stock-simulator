from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
import sqlite3

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.classification_batch_repository import (
    ClassificationBatchIntegrityError,
    ClassificationBatchNotFoundError,
    ClassificationBatchRepository,
    ClassificationBatchStateError,
)
from stock_simulator.virtual.models import (
    ClassificationBatch,
    ClassificationBatchCreate,
    ClassificationBatchStatus,
)


JST = timezone(timedelta(hours=9))
TIMESTAMP = datetime(2026, 11, 29, 12, 30, tzinfo=JST)
COMPETING_TIMESTAMP = datetime(2026, 11, 29, 14, 30, tzinfo=JST)
START = date(2026, 10, 1)
END = date(2026, 11, 1)


def make_batch_create(**overrides):
    values = {
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": "DOMESTIC_COMMON_STOCK",
        "classification_scheme": "TSE_TOPIX500_V1",
        "target_from": START,
        "target_to": END,
        "input_manifest_hash": "b" * 64,
        "result_hash": "c" * 64,
        "created_at_utc": TIMESTAMP,
        "supersedes_batch_id": None,
    }
    values.update(overrides)
    return ClassificationBatchCreate(**values)


class _CompetingTransitionConnection:
    def __init__(
        self,
        connection,
        competing_connection,
        competing_status,
        competing_activated_at_utc=None,
    ):
        self._connection = connection
        self._competing_connection = competing_connection
        self._competing_status = competing_status
        self._competing_activated_at_utc = competing_activated_at_utc
        self.competing_update_rowcount = None
        self.repository_update_rowcount = None
        self._race_applied = False

    def execute(self, statement, parameters=()):
        if (
            not self._race_applied
            and statement.lstrip().startswith("UPDATE classification_batches")
        ):
            self._race_applied = True
            batch_id = parameters[-1]
            if self._competing_status == ClassificationBatchStatus.ACTIVE:
                cursor = self._competing_connection.execute(
                    """UPDATE classification_batches
                       SET status = 'ACTIVE', activated_at_utc = ?
                       WHERE batch_id = ? AND status = 'BUILDING'""",
                    (
                        self._competing_activated_at_utc.isoformat(),
                        batch_id,
                    ),
                )
            else:
                cursor = self._competing_connection.execute(
                    """UPDATE classification_batches
                       SET status = 'SUPERSEDED'
                       WHERE batch_id = ? AND status = 'ACTIVE'""",
                    (batch_id,),
                )
            self.competing_update_rowcount = cursor.rowcount
            if cursor.rowcount != 1:
                raise AssertionError("Competing transition did not update one row")
            self._competing_connection.commit()

            repository_cursor = self._connection.execute(statement, parameters)
            self.repository_update_rowcount = repository_cursor.rowcount
            return repository_cursor
        return self._connection.execute(statement, parameters)


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "classification-batches.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_insert_returns_database_id_and_round_trips_all_fields(connection):
    repository = ClassificationBatchRepository(connection)
    previous = repository.insert(make_batch_create())
    previous = repository.activate(previous.batch_id, TIMESTAMP)

    created = make_batch_create(
        target_from="2026-10-01",
        target_to="2026-11-01",
        created_at_utc=datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc),
        supersedes_batch_id=previous.batch_id,
        input_manifest_hash="d" * 64,
        result_hash="e" * 64,
    )
    saved = repository.insert(created)

    assert saved.batch_id > previous.batch_id
    assert saved == ClassificationBatch(
        batch_id=saved.batch_id,
        market_scope=created.market_scope,
        product_scope=created.product_scope,
        classification_scheme=created.classification_scheme,
        target_from=START,
        target_to=END,
        status=ClassificationBatchStatus.BUILDING,
        input_manifest_hash=created.input_manifest_hash,
        result_hash=created.result_hash,
        created_at_utc=created.created_at_utc,
        supersedes_batch_id=previous.batch_id,
        activated_at_utc=None,
    )


def test_insert_round_trips_nullable_supersedes_and_building_state(connection):
    saved = ClassificationBatchRepository(connection).insert(
        make_batch_create()
    )

    assert saved.supersedes_batch_id is None
    assert saved.activated_at_utc is None
    assert saved.status is ClassificationBatchStatus.BUILDING


@pytest.mark.parametrize(
    "overrides",
    [
        {"market_scope": ""},
        {"product_scope": "   "},
        {"classification_scheme": ""},
        {"target_from": "2026-02-30"},
        {"target_from": END, "target_to": START},
        {"input_manifest_hash": "B" * 64},
        {"result_hash": "not-a-hash"},
        {"created_at_utc": datetime(2026, 11, 29, 12, 30)},
        {"supersedes_batch_id": 0},
    ],
)
def test_invalid_create_values_are_rejected_before_insert(connection, overrides):
    repository = ClassificationBatchRepository(connection)

    with pytest.raises(ValueError):
        repository.insert(make_batch_create(**overrides))

    assert connection.execute(
        "SELECT COUNT(*) FROM classification_batches"
    ).fetchone()[0] == 0


def test_create_model_has_no_id_and_is_frozen():
    created = make_batch_create()

    assert not hasattr(created, "batch_id")
    with pytest.raises(FrozenInstanceError):
        created.market_scope = "TSE_GROWTH"


def test_insert_propagates_foreign_key_violation(connection):
    connection.execute(
        "DROP TRIGGER trg_classification_batches_supersedes_match"
    )

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        ClassificationBatchRepository(connection).insert(
            make_batch_create(supersedes_batch_id=999)
        )

    assert connection.execute(
        "SELECT COUNT(*) FROM classification_batches"
    ).fetchone()[0] == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"market_scope": "TSE_GROWTH"},
        {"product_scope": "ETF"},
        {"classification_scheme": "TSE_TOPIX500_V2"},
        {"target_from": "2026-10-15"},
        {"target_to": "2026-12-01"},
    ],
)
def test_insert_rejects_nonmatching_superseded_batch(connection, overrides):
    repository = ClassificationBatchRepository(connection)
    previous = repository.insert(make_batch_create())
    repository.activate(previous.batch_id, TIMESTAMP)

    with pytest.raises(sqlite3.IntegrityError, match="identical scope and period"):
        repository.insert(
            make_batch_create(
                supersedes_batch_id=previous.batch_id,
                **overrides,
            )
        )


def test_get_by_id_returns_model_or_none(connection):
    repository = ClassificationBatchRepository(connection)
    saved = repository.insert(make_batch_create())

    assert repository.get_by_id(saved.batch_id) == saved
    assert repository.get_by_id(saved.batch_id + 100) is None


def test_list_by_status_filters_and_orders_by_id(connection):
    repository = ClassificationBatchRepository(connection)
    first = repository.insert(make_batch_create())
    second = repository.insert(
        make_batch_create(classification_scheme="TSE_TOPIX500_V2")
    )
    third = repository.insert(
        make_batch_create(classification_scheme="TSE_TOPIX500_V3")
    )
    repository.activate(first.batch_id, TIMESTAMP)
    repository.supersede(first.batch_id)

    assert repository.list_by_status("BUILDING") == [second, third]
    assert repository.list_by_status(ClassificationBatchStatus.SUPERSEDED) == [
        repository.get_by_id(first.batch_id)
    ]
    assert repository.list_by_status(ClassificationBatchStatus.ACTIVE) == []

    with pytest.raises(ValueError, match="status"):
        repository.list_by_status("INVALID")


def test_get_active_uses_half_open_target_period(connection):
    repository = ClassificationBatchRepository(connection)
    saved = repository.insert(make_batch_create())
    repository.activate(saved.batch_id, TIMESTAMP)

    assert repository.get_active(
        "TSE_ALL_MARKETS", "DOMESTIC_COMMON_STOCK", "TSE_TOPIX500_V1", START
    ) == repository.get_by_id(saved.batch_id)
    assert repository.get_active(
        "TSE_ALL_MARKETS",
        "DOMESTIC_COMMON_STOCK",
        "TSE_TOPIX500_V1",
        "2026-10-31",
    ) == repository.get_by_id(saved.batch_id)
    assert repository.get_active(
        "TSE_ALL_MARKETS", "DOMESTIC_COMMON_STOCK", "TSE_TOPIX500_V1", END
    ) is None
    assert repository.get_active(
        "TSE_ALL_MARKETS",
        "DOMESTIC_COMMON_STOCK",
        "TSE_TOPIX500_V1",
        date(2026, 9, 30),
    ) is None
    assert repository.get_active(
        "TSE_GROWTH", "DOMESTIC_COMMON_STOCK", "TSE_TOPIX500_V1", START
    ) is None
    assert repository.get_active(
        "TSE_ALL_MARKETS", "ETF", "TSE_TOPIX500_V1", START
    ) is None
    assert repository.get_active(
        "TSE_ALL_MARKETS", "DOMESTIC_COMMON_STOCK", "TSE_TOPIX500_V2", START
    ) is None


def test_get_active_rejects_invalid_date_and_empty_scope(connection):
    repository = ClassificationBatchRepository(connection)

    with pytest.raises(ValueError, match="as_of"):
        repository.get_active(
            "TSE_ALL_MARKETS",
            "DOMESTIC_COMMON_STOCK",
            "TSE_TOPIX500_V1",
            datetime(2026, 10, 1),
        )
    with pytest.raises(ValueError, match="as_of"):
        repository.get_active(
            "TSE_ALL_MARKETS",
            "DOMESTIC_COMMON_STOCK",
            "TSE_TOPIX500_V1",
            "2026-02-30",
        )
    with pytest.raises(ValueError, match="market_scope"):
        repository.get_active("", "DOMESTIC_COMMON_STOCK", "V1", START)


def test_get_active_detects_multiple_matches(connection):
    repository = ClassificationBatchRepository(connection)
    connection.execute(
        "DROP TRIGGER trg_classification_batches_no_overlap_insert"
    )
    connection.execute(
        "DROP TRIGGER trg_classification_batches_no_overlap_update"
    )
    connection.execute("DROP TRIGGER trg_classification_batches_no_overlap")

    first = repository.insert(make_batch_create())
    second = repository.insert(
        make_batch_create(
            target_from="2026-10-15",
            target_to="2026-11-15",
        )
    )
    repository.activate(first.batch_id, TIMESTAMP)
    repository.activate(second.batch_id, TIMESTAMP)

    with pytest.raises(ClassificationBatchIntegrityError, match="Multiple active"):
        repository.get_active(
            "TSE_ALL_MARKETS",
            "DOMESTIC_COMMON_STOCK",
            "TSE_TOPIX500_V1",
            date(2026, 10, 20),
        )


def test_activate_building_batch_and_normalize_activated_datetime(connection):
    repository = ClassificationBatchRepository(connection)
    saved = repository.insert(make_batch_create())

    activated = repository.activate(saved.batch_id, TIMESTAMP)

    assert activated.status is ClassificationBatchStatus.ACTIVE
    assert activated.activated_at_utc == TIMESTAMP.astimezone(timezone.utc)
    assert activated.created_at_utc == TIMESTAMP.astimezone(timezone.utc)


def test_activate_rejects_naive_datetime_before_update(connection):
    repository = ClassificationBatchRepository(connection)
    saved = repository.insert(make_batch_create())

    with pytest.raises(ValueError, match="timezone"):
        repository.activate(
            saved.batch_id, datetime(2026, 11, 29, 12, 30)
        )

    assert repository.get_by_id(saved.batch_id).status is (
        ClassificationBatchStatus.BUILDING
    )


def test_activate_rejects_overlap_using_database_trigger(connection):
    repository = ClassificationBatchRepository(connection)
    active = repository.insert(make_batch_create())
    repository.activate(active.batch_id, TIMESTAMP)
    overlapping = repository.insert(
        make_batch_create(
            target_from="2026-10-15",
            target_to="2026-11-15",
        )
    )

    with pytest.raises(sqlite3.IntegrityError, match="periods overlap"):
        repository.activate(overlapping.batch_id, TIMESTAMP)

    assert repository.get_by_id(active.batch_id).status is (
        ClassificationBatchStatus.ACTIVE
    )
    assert repository.get_by_id(overlapping.batch_id).status is (
        ClassificationBatchStatus.BUILDING
    )


def test_state_transitions_reject_repeated_or_invalid_requests(connection):
    repository = ClassificationBatchRepository(connection)
    building = repository.insert(make_batch_create())

    with pytest.raises(ClassificationBatchStateError, match="not ACTIVE"):
        repository.supersede(building.batch_id)

    active = repository.activate(building.batch_id, TIMESTAMP)
    with pytest.raises(ClassificationBatchStateError, match="not BUILDING"):
        repository.activate(active.batch_id, TIMESTAMP)

    superseded = repository.supersede(active.batch_id)
    assert superseded.status is ClassificationBatchStatus.SUPERSEDED
    assert superseded.activated_at_utc == active.activated_at_utc
    with pytest.raises(ClassificationBatchStateError, match="not ACTIVE"):
        repository.supersede(superseded.batch_id)


@pytest.mark.parametrize("operation", ["activate", "supersede"])
def test_transition_rejects_missing_batch(operation, connection):
    repository = ClassificationBatchRepository(connection)
    method = getattr(repository, operation)

    with pytest.raises(ClassificationBatchNotFoundError):
        if operation == "activate":
            method(999, TIMESTAMP)
        else:
            method(999)


def test_insert_remains_rollbackable_by_caller(connection):
    repository = ClassificationBatchRepository(connection)
    connection.commit()
    connection.execute("BEGIN")

    saved = repository.insert(make_batch_create())

    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(saved.batch_id) is None


def test_failed_insert_leaves_callers_transaction_available_for_rollback(
    connection,
):
    repository = ClassificationBatchRepository(connection)
    connection.commit()
    connection.execute("BEGIN")

    with pytest.raises(sqlite3.IntegrityError):
        repository.insert(make_batch_create(supersedes_batch_id=999))

    assert connection.in_transaction
    connection.rollback()
    assert connection.execute(
        "SELECT COUNT(*) FROM classification_batches"
    ).fetchone()[0] == 0


def test_activate_remains_rollbackable_by_caller(connection):
    repository = ClassificationBatchRepository(connection)
    saved = repository.insert(make_batch_create())
    connection.commit()
    connection.execute("BEGIN")

    repository.activate(saved.batch_id, TIMESTAMP)

    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(saved.batch_id).status is (
        ClassificationBatchStatus.BUILDING
    )


def test_supersede_remains_rollbackable_by_caller(connection):
    repository = ClassificationBatchRepository(connection)
    saved = repository.insert(make_batch_create())
    repository.activate(saved.batch_id, TIMESTAMP)
    connection.commit()
    connection.execute("BEGIN")

    repository.supersede(saved.batch_id)

    assert connection.in_transaction
    connection.rollback()
    restored = repository.get_by_id(saved.batch_id)
    assert restored.status is ClassificationBatchStatus.ACTIVE
    assert restored.activated_at_utc == TIMESTAMP.astimezone(timezone.utc)


def test_failed_transition_does_not_rollback_callers_transaction(connection):
    repository = ClassificationBatchRepository(connection)
    active = repository.insert(make_batch_create())
    repository.activate(active.batch_id, TIMESTAMP)
    overlapping = repository.insert(
        make_batch_create(
            target_from="2026-10-15",
            target_to="2026-11-15",
        )
    )
    connection.commit()
    connection.execute("BEGIN")

    with pytest.raises(sqlite3.IntegrityError):
        repository.activate(overlapping.batch_id, TIMESTAMP)

    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(active.batch_id).status is (
        ClassificationBatchStatus.ACTIVE
    )
    assert repository.get_by_id(overlapping.batch_id).status is (
        ClassificationBatchStatus.BUILDING
    )


def test_activate_race_reconciles_zero_row_update_and_preserves_winner(tmp_path):
    database_path = tmp_path / "classification-batch-activate-race.sqlite3"
    connection = connect(database_path)
    competing_connection = connect(database_path)
    try:
        repository = ClassificationBatchRepository(connection)
        building = repository.insert(make_batch_create())
        connection.commit()

        racing_connection = _CompetingTransitionConnection(
            connection,
            competing_connection,
            ClassificationBatchStatus.ACTIVE,
            COMPETING_TIMESTAMP,
        )
        racing_repository = ClassificationBatchRepository(racing_connection)

        with pytest.raises(ClassificationBatchStateError, match="not BUILDING"):
            racing_repository.activate(building.batch_id, TIMESTAMP)

        assert racing_connection.competing_update_rowcount == 1
        assert racing_connection.repository_update_rowcount == 0
        persisted = repository.get_by_id(building.batch_id)
        assert persisted.status is ClassificationBatchStatus.ACTIVE
        assert persisted.activated_at_utc == COMPETING_TIMESTAMP.astimezone(
            timezone.utc
        )
    finally:
        competing_connection.close()
        connection.close()


def test_supersede_race_reconciles_zero_row_update_and_preserves_winner(tmp_path):
    database_path = tmp_path / "classification-batch-supersede-race.sqlite3"
    connection = connect(database_path)
    competing_connection = connect(database_path)
    try:
        repository = ClassificationBatchRepository(connection)
        active = repository.activate(
            repository.insert(make_batch_create()).batch_id,
            COMPETING_TIMESTAMP,
        )
        connection.commit()

        racing_connection = _CompetingTransitionConnection(
            connection,
            competing_connection,
            ClassificationBatchStatus.SUPERSEDED,
        )
        racing_repository = ClassificationBatchRepository(racing_connection)

        with pytest.raises(ClassificationBatchStateError, match="not ACTIVE"):
            racing_repository.supersede(active.batch_id)

        assert racing_connection.competing_update_rowcount == 1
        assert racing_connection.repository_update_rowcount == 0
        persisted = repository.get_by_id(active.batch_id)
        assert persisted.status is ClassificationBatchStatus.SUPERSEDED
        assert persisted.activated_at_utc == COMPETING_TIMESTAMP.astimezone(
            timezone.utc
        )
    finally:
        competing_connection.close()
        connection.close()
