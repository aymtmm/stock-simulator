from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
import sqlite3

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.instrument_repository import (
    InstrumentNotFoundError,
    InstrumentRepository,
)
from stock_simulator.virtual.models import (
    Instrument,
    InstrumentCreate,
    InstrumentProductType,
)


JST = timezone(timedelta(hours=9))
TIMESTAMP = datetime(2026, 11, 29, 12, 30, tzinfo=JST)
START = date(2026, 10, 1)
END = date(2026, 11, 1)


def make_instrument_create(**overrides):
    values = {
        "product_type": InstrumentProductType.DOMESTIC_COMMON_STOCK,
        "market_scope": "TSE_ALL_MARKETS",
        "created_at_utc": TIMESTAMP,
        "active_from": START,
        "active_to": END,
        "registered_release_id": None,
    }
    values.update(overrides)
    return InstrumentCreate(**values)


def insert_release(connection):
    return connection.execute(
        """INSERT INTO data_releases
           (source, document_id, official_url, retrieved_at_utc, file_sha256,
            dataset_kind, market_scope, product_scope, release_kind,
            completeness_status)
           VALUES ('JPX', 'instrument-fixture', 'https://example.test/release',
                   '2026-11-29T03:30:00+00:00', ?, 'COMMON_STOCK_UNIVERSE',
                   'TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                   'COMPLETE_SNAPSHOT', 'VERIFIED_COMPLETE')""",
        ("a" * 64,),
    ).lastrowid


def insert_instrument(connection, **overrides):
    return InstrumentRepository(connection).insert(
        make_instrument_create(**overrides)
    )


def insert_symbol(connection, instrument_id, *, valid_from, valid_to):
    return connection.execute(
        """INSERT INTO instrument_symbols
           (instrument_id, exchange, symbol, valid_from, valid_to)
           VALUES (?, 'TSE', '7203', ?, ?)""",
        (instrument_id, valid_from, valid_to),
    ).lastrowid


def insert_classification(connection, instrument_id):
    batch_id = connection.execute(
        """INSERT INTO classification_batches
           (market_scope, product_scope, classification_scheme,
            target_from, target_to, status, input_manifest_hash, result_hash,
            created_at_utc)
           VALUES ('TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                   'TSE_TOPIX500_V1', ?, ?, 'BUILDING', ?, ?, ?)""",
        (START.isoformat(), END.isoformat(), "b" * 64, "c" * 64,
         TIMESTAMP.astimezone(timezone.utc).isoformat()),
    ).lastrowid
    return connection.execute(
        """INSERT INTO instrument_classifications
           (batch_id, instrument_id, classification, valid_from, valid_to)
           VALUES (?, ?, 'TOPIX500', ?, '2026-10-20')""",
        (batch_id, instrument_id, START.isoformat()),
    ).lastrowid


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "instruments.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_insert_returns_database_id_and_round_trips_all_attributes(connection):
    release_id = insert_release(connection)
    instrument_create = make_instrument_create(
        product_type=InstrumentProductType.ETF,
        active_from="2026-10-01",
        active_to=date(2026, 11, 1),
        registered_release_id=release_id,
    )

    saved = InstrumentRepository(connection).insert(instrument_create)

    assert saved.instrument_id > 0
    assert saved == Instrument(
        instrument_id=saved.instrument_id,
        product_type=InstrumentProductType.ETF,
        market_scope="TSE_ALL_MARKETS",
        created_at_utc=TIMESTAMP,
        active_from=START,
        active_to=END,
        registered_release_id=release_id,
    )
    assert saved.created_at_utc == TIMESTAMP.astimezone(timezone.utc)


def test_insert_round_trips_nullable_attributes_as_none(connection):
    saved = insert_instrument(
        connection,
        active_from=None,
        active_to=None,
        registered_release_id=None,
    )

    assert saved.active_from is None
    assert saved.active_to is None
    assert saved.registered_release_id is None
    assert InstrumentRepository(connection).get_by_id(saved.instrument_id) == saved


def test_identical_instruments_are_inserted_as_distinct_rows(connection):
    repository = InstrumentRepository(connection)
    instrument_create = make_instrument_create()

    first = repository.insert(instrument_create)
    second = repository.insert(instrument_create)

    assert first.instrument_id != second.instrument_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"product_type": "ORDINARY_STOCK"},
        {"market_scope": ""},
        {"active_from": "2026-02-30"},
        {"active_from": END, "active_to": START},
        {"registered_release_id": 0},
        {"created_at_utc": datetime(2026, 11, 29, 12, 30)},
    ],
)
def test_invalid_input_is_rejected_before_insert(connection, overrides):
    repository = InstrumentRepository(connection)

    with pytest.raises(ValueError):
        repository.insert(make_instrument_create(**overrides))

    assert connection.execute("SELECT COUNT(*) FROM instruments").fetchone()[0] == 0


def test_insert_rejects_missing_registered_release(connection):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_instrument(connection, registered_release_id=999)

    assert connection.execute("SELECT COUNT(*) FROM instruments").fetchone()[0] == 0


def test_get_by_id_returns_model_or_none(connection):
    repository = InstrumentRepository(connection)
    saved = repository.insert(make_instrument_create())

    assert repository.get_by_id(saved.instrument_id) == saved
    assert repository.get_by_id(saved.instrument_id + 100) is None


def test_set_active_period_updates_only_period_and_allows_same_values(connection):
    repository = InstrumentRepository(connection)
    saved = repository.insert(make_instrument_create())

    updated = repository.set_active_period(
        saved.instrument_id,
        active_from="2026-09-01",
        active_to="2026-12-01",
    )

    assert updated.active_from == date(2026, 9, 1)
    assert updated.active_to == date(2026, 12, 1)
    assert updated.product_type == saved.product_type
    assert updated.market_scope == saved.market_scope
    assert updated.created_at_utc == saved.created_at_utc
    assert updated.registered_release_id == saved.registered_release_id
    assert repository.set_active_period(
        saved.instrument_id,
        active_from=updated.active_from,
        active_to=updated.active_to,
    ) == updated


def test_set_active_period_preserves_null_endpoint_semantics(connection):
    repository = InstrumentRepository(connection)
    saved = repository.insert(
        make_instrument_create(active_from=None, active_to=END)
    )

    updated = repository.set_active_period(
        saved.instrument_id,
        active_from=START,
        active_to=None,
    )

    assert updated.active_from == START
    assert updated.active_to is None


def test_set_active_period_missing_instrument_raises_not_found(connection):
    with pytest.raises(InstrumentNotFoundError, match="Instrument not found"):
        InstrumentRepository(connection).set_active_period(
            999,
            active_from=START,
            active_to=END,
        )


def test_set_active_period_rejects_excluding_symbol_and_preserves_values(
    connection,
):
    saved = insert_instrument(connection)
    insert_symbol(
        connection,
        saved.instrument_id,
        valid_from="2026-10-01",
        valid_to="2026-10-15",
    )
    repository = InstrumentRepository(connection)

    with pytest.raises(sqlite3.IntegrityError, match="active period"):
        repository.set_active_period(
            saved.instrument_id,
            active_from="2026-10-02",
            active_to=END,
        )

    assert repository.get_by_id(saved.instrument_id) == saved


def test_set_active_period_rejects_excluding_classification_and_preserves_values(
    connection,
):
    saved = insert_instrument(connection)
    insert_classification(connection, saved.instrument_id)
    repository = InstrumentRepository(connection)

    with pytest.raises(sqlite3.IntegrityError, match="active period"):
        repository.set_active_period(
            saved.instrument_id,
            active_from=START,
            active_to="2026-10-15",
        )

    assert repository.get_by_id(saved.instrument_id) == saved


def test_repository_has_no_basic_attribute_update_or_delete_api(connection):
    repository = InstrumentRepository(connection)

    assert not hasattr(repository, "update")
    assert not hasattr(repository, "delete")


def test_insert_uses_callers_transaction_and_rolls_back(connection):
    repository = InstrumentRepository(connection)
    connection.execute("BEGIN")

    saved = repository.insert(make_instrument_create())

    assert connection.in_transaction
    assert repository.get_by_id(saved.instrument_id) == saved
    connection.rollback()
    assert repository.get_by_id(saved.instrument_id) is None


def test_failed_insert_leaves_callers_transaction_rollbackable(connection):
    repository = InstrumentRepository(connection)
    connection.execute("BEGIN")
    repository.insert(make_instrument_create())

    with pytest.raises(sqlite3.IntegrityError):
        repository.insert(make_instrument_create(registered_release_id=999))

    assert connection.in_transaction
    connection.rollback()
    assert connection.execute("SELECT COUNT(*) FROM instruments").fetchone()[0] == 0


def test_period_update_uses_callers_transaction_and_rolls_back(connection):
    repository = InstrumentRepository(connection)
    saved = repository.insert(make_instrument_create())
    connection.commit()
    connection.execute("BEGIN")

    repository.set_active_period(
        saved.instrument_id,
        active_from="2026-09-01",
        active_to="2026-12-01",
    )

    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(saved.instrument_id) == saved


def test_failed_period_update_leaves_callers_transaction_rollbackable(connection):
    repository = InstrumentRepository(connection)
    saved = repository.insert(make_instrument_create())
    insert_symbol(
        connection,
        saved.instrument_id,
        valid_from="2026-10-01",
        valid_to="2026-10-15",
    )
    connection.commit()
    connection.execute("BEGIN")

    with pytest.raises(sqlite3.IntegrityError, match="active period"):
        repository.set_active_period(
            saved.instrument_id,
            active_from="2026-10-02",
            active_to=END,
        )

    assert connection.in_transaction
    connection.rollback()
    assert repository.get_by_id(saved.instrument_id) == saved


def test_instrument_create_is_frozen_and_existing_model_is_unchanged():
    created = make_instrument_create()
    with pytest.raises(FrozenInstanceError):
        created.market_scope = "changed"

    saved = Instrument(
        instrument_id=1,
        product_type=InstrumentProductType.DOMESTIC_COMMON_STOCK,
        market_scope="TSE_ALL_MARKETS",
        created_at_utc=TIMESTAMP,
        active_from="2026-10-01",
        active_to="2026-11-01",
    )
    assert saved.active_from == START
    assert saved.created_at_utc == TIMESTAMP.astimezone(timezone.utc)
