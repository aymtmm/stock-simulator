from dataclasses import FrozenInstanceError
from datetime import date, datetime
import sqlite3

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.instrument_repository import InstrumentRepository
from stock_simulator.virtual.instrument_symbol_repository import (
    InstrumentSymbolAlreadyClosedError,
    InstrumentSymbolIntegrityError,
    InstrumentSymbolNotFoundError,
    InstrumentSymbolRepository,
)
from stock_simulator.virtual.models import (
    InstrumentCreate,
    InstrumentProductType,
    InstrumentSymbol,
    InstrumentSymbolCreate,
)


START = date(2026, 10, 1)
MID = date(2026, 10, 15)
END = date(2026, 11, 1)
TIMESTAMP = "2026-11-29T03:30:00+00:00"


def insert_release(connection):
    return connection.execute(
        """INSERT INTO data_releases
           (source, document_id, official_url, retrieved_at_utc, file_sha256,
            dataset_kind, market_scope, product_scope, release_kind,
            completeness_status)
           VALUES ('JPX', 'symbol-fixture', 'https://example.test/release',
                   ?, ?, 'COMMON_STOCK_UNIVERSE', 'TSE_ALL_MARKETS',
                   'DOMESTIC_COMMON_STOCK', 'COMPLETE_SNAPSHOT',
                   'VERIFIED_COMPLETE')""",
        (TIMESTAMP, "a" * 64),
    ).lastrowid


def insert_instrument(
    connection, *, active_from=START, active_to=END
):
    return InstrumentRepository(connection).insert(
        InstrumentCreate(
            product_type=InstrumentProductType.DOMESTIC_COMMON_STOCK,
            market_scope="TSE_ALL_MARKETS",
            created_at_utc=datetime.fromisoformat(TIMESTAMP),
            active_from=active_from,
            active_to=active_to,
        )
    ).instrument_id


def make_symbol_create(instrument_id, **overrides):
    values = {
        "instrument_id": instrument_id,
        "exchange": "TSE",
        "symbol": "7203",
        "valid_from": START,
        "valid_to": None,
        "source_release_id": None,
    }
    values.update(overrides)
    return InstrumentSymbolCreate(**values)


def insert_symbol(connection, instrument_id, **overrides):
    return InstrumentSymbolRepository(connection).insert(
        make_symbol_create(instrument_id, **overrides)
    )


def insert_classification_for_instrument(connection, instrument_id):
    batch_id = connection.execute(
        """INSERT INTO classification_batches
           (market_scope, product_scope, classification_scheme,
            target_from, target_to, status, input_manifest_hash, result_hash,
            created_at_utc)
           VALUES ('TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                   'TSE_TOPIX500_V1', ?, ?, 'BUILDING', ?, ?, ?)""",
        (START.isoformat(), END.isoformat(), "b" * 64, "c" * 64, TIMESTAMP),
    ).lastrowid
    return connection.execute(
        """INSERT INTO instrument_classifications
           (batch_id, instrument_id, classification, valid_from, valid_to)
           VALUES (?, ?, 'TOPIX500', ?, ?)""",
        (batch_id, instrument_id, START.isoformat(), MID.isoformat()),
    ).lastrowid


class _CloseBeforeUpdateConnection:
    def __init__(self, connection, competing_connection, competing_valid_to):
        self._connection = connection
        self._competing_connection = competing_connection
        self._competing_valid_to = competing_valid_to
        self.repository_update_rowcount = None
        self._race_applied = False

    def execute(self, statement, parameters=()):
        if (
            not self._race_applied
            and statement.lstrip().startswith("UPDATE instrument_symbols")
        ):
            self._race_applied = True
            competing_cursor = self._competing_connection.execute(
                """UPDATE instrument_symbols
                   SET valid_to = ?
                   WHERE instrument_symbol_id = ? AND valid_to IS NULL""",
                (self._competing_valid_to.isoformat(), parameters[1]),
            )
            if competing_cursor.rowcount != 1:
                raise AssertionError("Competing close did not update one row")
            self._competing_connection.commit()

            repository_cursor = self._connection.execute(statement, parameters)
            self.repository_update_rowcount = repository_cursor.rowcount
            return repository_cursor
        return self._connection.execute(statement, parameters)


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "instrument-symbols.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_insert_returns_database_id_and_round_trips_all_fields(connection):
    instrument_id = insert_instrument(connection)
    release_id = insert_release(connection)
    create = make_symbol_create(
        instrument_id,
        exchange="TSE",
        symbol="7203",
        valid_from="2026-10-01",
        valid_to=date(2026, 11, 1),
        source_release_id=release_id,
    )

    saved = InstrumentSymbolRepository(connection).insert(create)

    assert saved.instrument_symbol_id > 0
    assert saved == InstrumentSymbol(
        instrument_symbol_id=saved.instrument_symbol_id,
        instrument_id=instrument_id,
        exchange="TSE",
        symbol="7203",
        valid_from=START,
        valid_to=END,
        source_release_id=release_id,
    )


def test_insert_preserves_nullable_fields_as_none(connection):
    instrument_id = insert_instrument(connection, active_to=None)

    saved = insert_symbol(connection, instrument_id)

    assert saved.valid_to is None
    assert saved.source_release_id is None
    assert InstrumentSymbolRepository(connection).get_by_id(
        saved.instrument_symbol_id
    ) == saved


def test_create_model_preserves_exchange_and_symbol_without_normalizing():
    create = make_symbol_create(
        1,
        exchange=" TSE ",
        symbol=" 7203 ",
    )

    assert create.exchange == " TSE "
    assert create.symbol == " 7203 "
    with pytest.raises(FrozenInstanceError):
        create.symbol = "7203"


@pytest.mark.parametrize(
    "overrides",
    [
        {"instrument_id": 0},
        {"exchange": ""},
        {"symbol": "   "},
        {"valid_from": "2026-02-30"},
        {"valid_from": datetime(2026, 10, 1)},
        {"valid_to": START},
        {"source_release_id": 0},
    ],
)
def test_invalid_create_input_is_rejected_before_insert(connection, overrides):
    instrument_id = insert_instrument(connection)
    values = {
        "instrument_id": instrument_id,
        "exchange": "TSE",
        "symbol": "7203",
        "valid_from": START,
        "valid_to": None,
        "source_release_id": None,
    }
    values.update(overrides)

    with pytest.raises(ValueError):
        InstrumentSymbolCreate(**values)

    assert (
        connection.execute("SELECT COUNT(*) FROM instrument_symbols").fetchone()[0]
        == 0
    )


def test_insert_rejects_missing_instrument_foreign_key(connection):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_symbol(connection, 999)

    assert (
        connection.execute("SELECT COUNT(*) FROM instrument_symbols").fetchone()[0]
        == 0
    )


def test_insert_rejects_missing_source_release_foreign_key(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_symbol(connection, instrument_id, source_release_id=999)

    assert (
        connection.execute("SELECT COUNT(*) FROM instrument_symbols").fetchone()[0]
        == 0
    )


def test_get_by_id_returns_model_or_none(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    repository = InstrumentSymbolRepository(connection)
    saved = insert_symbol(connection, instrument_id)

    assert repository.get_by_id(saved.instrument_symbol_id) == saved
    assert repository.get_by_id(saved.instrument_symbol_id + 100) is None


def test_list_by_instrument_is_ordered_and_limited_to_target(connection):
    first_instrument = insert_instrument(connection)
    second_instrument = insert_instrument(connection, active_to=None)
    repository = InstrumentSymbolRepository(connection)
    later = insert_symbol(
        connection,
        first_instrument,
        symbol="7203",
        valid_from="2026-10-10",
        valid_to=MID,
    )
    earliest = insert_symbol(
        connection,
        first_instrument,
        symbol="7204",
        valid_from=START,
        valid_to=END,
    )
    adjacent = insert_symbol(
        connection,
        first_instrument,
        symbol="7203",
        valid_from=MID,
        valid_to=END,
    )
    other = insert_symbol(connection, second_instrument, symbol="9999")

    assert repository.list_by_instrument(first_instrument) == [
        earliest,
        later,
        adjacent,
    ]
    assert repository.list_by_instrument(second_instrument) == [other]
    assert repository.list_by_instrument(999) == []


def test_get_active_uses_half_open_period_boundaries(connection):
    instrument_id = insert_instrument(connection)
    repository = InstrumentSymbolRepository(connection)
    first = insert_symbol(
        connection,
        instrument_id,
        valid_from=START,
        valid_to=MID,
    )
    second = insert_symbol(
        connection,
        instrument_id,
        valid_from=MID,
        valid_to=END,
    )

    assert repository.get_active("TSE", "7203", START) == first
    assert repository.get_active("TSE", "7203", MID) == second
    assert repository.get_active("TSE", "7203", END) is None
    assert repository.get_active("TSE", "9999", START) is None


def test_get_active_matches_open_ended_history_and_validates_as_of(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    repository = InstrumentSymbolRepository(connection)
    saved = insert_symbol(connection, instrument_id)

    assert repository.get_active("TSE", "7203", END) == saved
    with pytest.raises(ValueError, match="date"):
        repository.get_active("TSE", "7203", datetime(2026, 10, 1))
    with pytest.raises(ValueError, match="date"):
        repository.get_active("TSE", "7203", "2026-02-30")


def test_get_active_raises_when_multiple_matches_exist(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    connection.execute(
        "DROP TRIGGER trg_instrument_symbols_no_overlap_insert"
    )
    connection.commit()
    insert_symbol(
        connection,
        instrument_id,
        valid_from=START,
        valid_to=END,
    )
    insert_symbol(
        connection,
        instrument_id,
        valid_from=MID,
        valid_to=END,
    )

    with pytest.raises(InstrumentSymbolIntegrityError, match="Multiple active"):
        InstrumentSymbolRepository(connection).get_active("TSE", "7203", MID)


def test_close_open_history_and_make_same_date_request_idempotent(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    repository = InstrumentSymbolRepository(connection)
    saved = insert_symbol(connection, instrument_id)

    closed = repository.close(saved.instrument_symbol_id, MID)

    assert closed.valid_to == MID
    assert repository.get_by_id(saved.instrument_symbol_id) == closed
    assert repository.close(saved.instrument_symbol_id, MID) == closed
    with pytest.raises(InstrumentSymbolAlreadyClosedError):
        repository.close(saved.instrument_symbol_id, END)


def test_close_rejects_missing_id_and_invalid_end_dates(connection):
    repository = InstrumentSymbolRepository(connection)
    instrument_id = insert_instrument(connection, active_to=None)
    saved = insert_symbol(connection, instrument_id)

    with pytest.raises(InstrumentSymbolNotFoundError):
        repository.close(999, MID)
    with pytest.raises(ValueError):
        repository.close(saved.instrument_symbol_id, START)
    with pytest.raises(ValueError):
        repository.close(saved.instrument_symbol_id, "2026-02-30")
    with pytest.raises(ValueError, match="valid_to"):
        repository.close(saved.instrument_symbol_id, None)

    assert repository.get_by_id(saved.instrument_symbol_id) == saved


def test_close_race_with_same_end_date_returns_competing_close(tmp_path):
    database_path = tmp_path / "same-date-race.sqlite3"
    connection = connect(database_path)
    competing_connection = connect(database_path)
    try:
        instrument_id = insert_instrument(connection, active_to=None)
        saved = insert_symbol(connection, instrument_id)
        connection.commit()
        assert InstrumentSymbolRepository(connection).get_by_id(
            saved.instrument_symbol_id
        ).valid_to is None

        racing_connection = _CloseBeforeUpdateConnection(
            connection, competing_connection, MID
        )
        closed = InstrumentSymbolRepository(racing_connection).close(
            saved.instrument_symbol_id, MID
        )

        assert racing_connection.repository_update_rowcount == 0
        assert closed.valid_to == MID
        assert connection.execute(
            "SELECT valid_to FROM instrument_symbols "
            "WHERE instrument_symbol_id = ?",
            (saved.instrument_symbol_id,),
        ).fetchone()["valid_to"] == MID.isoformat()
    finally:
        competing_connection.close()
        connection.close()


def test_close_race_with_different_end_date_preserves_competing_close(tmp_path):
    database_path = tmp_path / "different-date-race.sqlite3"
    connection = connect(database_path)
    competing_connection = connect(database_path)
    try:
        instrument_id = insert_instrument(connection, active_to=None)
        saved = insert_symbol(connection, instrument_id)
        connection.commit()

        racing_connection = _CloseBeforeUpdateConnection(
            connection, competing_connection, MID
        )
        repository = InstrumentSymbolRepository(racing_connection)

        with pytest.raises(InstrumentSymbolAlreadyClosedError):
            repository.close(saved.instrument_symbol_id, END)

        assert racing_connection.repository_update_rowcount == 0
        assert connection.execute(
            "SELECT valid_to FROM instrument_symbols "
            "WHERE instrument_symbol_id = ?",
            (saved.instrument_symbol_id,),
        ).fetchone()["valid_to"] == MID.isoformat()
    finally:
        competing_connection.close()
        connection.close()


def test_insert_rejects_instrument_period_and_overlapping_history(connection):
    instrument_id = insert_instrument(connection)
    repository = InstrumentSymbolRepository(connection)

    with pytest.raises(sqlite3.IntegrityError, match="instrument symbol period"):
        insert_symbol(
            connection,
            instrument_id,
            valid_from=START,
            valid_to="2026-11-02",
        )

    insert_symbol(connection, instrument_id, valid_from=START, valid_to=MID)
    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        insert_symbol(
            connection,
            instrument_id,
            valid_from="2026-10-14",
            valid_to=END,
        )
    adjacent = insert_symbol(
        connection,
        instrument_id,
        valid_from=MID,
        valid_to=END,
    )
    assert adjacent.valid_from == MID


def test_close_propagates_overlap_trigger_failure(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    connection.execute(
        "DROP TRIGGER trg_instrument_symbols_no_overlap_insert"
    )
    connection.commit()
    repository = InstrumentSymbolRepository(connection)
    open_symbol = insert_symbol(connection, instrument_id, valid_from=START)
    insert_symbol(
        connection,
        instrument_id,
        valid_from="2026-10-10",
        valid_to=END,
    )
    connection.commit()
    connection.execute("BEGIN")

    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        repository.close(open_symbol.instrument_symbol_id, MID)

    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(open_symbol.instrument_symbol_id) == open_symbol


def test_insert_uses_caller_transaction_and_rolls_back(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    connection.commit()
    repository = InstrumentSymbolRepository(connection)
    connection.execute("BEGIN")

    saved = insert_symbol(connection, instrument_id)

    assert connection.in_transaction
    assert repository.get_by_id(saved.instrument_symbol_id) == saved
    connection.rollback()
    assert repository.get_by_id(saved.instrument_symbol_id) is None


def test_failed_insert_leaves_caller_transaction_rollbackable(connection):
    instrument_id = insert_instrument(connection)
    connection.commit()
    repository = InstrumentSymbolRepository(connection)
    connection.execute("BEGIN")
    insert_symbol(connection, instrument_id, valid_from=START, valid_to=MID)

    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        insert_symbol(
            connection,
            instrument_id,
            valid_from="2026-10-14",
            valid_to=END,
        )

    assert connection.in_transaction
    connection.rollback()
    assert repository.list_by_instrument(instrument_id) == []


def test_close_uses_caller_transaction_and_rolls_back(connection):
    instrument_id = insert_instrument(connection, active_to=None)
    repository = InstrumentSymbolRepository(connection)
    saved = insert_symbol(connection, instrument_id)
    connection.commit()
    connection.execute("BEGIN")

    closed = repository.close(saved.instrument_symbol_id, MID)

    assert closed.valid_to == MID
    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(saved.instrument_symbol_id) == saved