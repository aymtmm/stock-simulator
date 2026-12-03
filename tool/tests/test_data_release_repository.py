from datetime import date, datetime, timedelta, timezone
import sqlite3

import pytest

from stock_simulator.db import connect
from stock_simulator.virtual.data_release_repository import (
    DataReleaseFormatConflictError,
    DataReleaseRepository,
)
from stock_simulator.virtual.models import (
    DataRelease,
    DataReleaseCompletenessStatus,
    DataReleaseDatasetKind,
    DataReleaseKind,
)


JST = timezone(timedelta(hours=9))
TIMESTAMP = datetime(2026, 11, 29, 12, 30, tzinfo=JST)


def release_values(**overrides):
    values = {
        "source": "JPX",
        "document_id": "release-1",
        "official_url": "https://example.test/release",
        "retrieved_at_utc": TIMESTAMP,
        "file_sha256": "a" * 64,
        "dataset_kind": DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": "DOMESTIC_COMMON_STOCK",
        "release_kind": DataReleaseKind.COMPLETE_SNAPSHOT,
        "completeness_status": DataReleaseCompletenessStatus.VERIFIED_COMPLETE,
        "version": None,
        "published_on": None,
        "effective_from": None,
        "effective_to": None,
        "snapshot_as_of": None,
        "coverage_from": None,
        "coverage_to": None,
        "verification_method": None,
        "record_count": None,
        "expected_record_count": None,
        "base_release_id": None,
        "supersedes_release_id": None,
        "format_id": None,
        "format_version": None,
    }
    values.update(overrides)
    return values


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "data-releases.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_insert_and_get_round_trip_all_fields(connection):
    repository = DataReleaseRepository(connection)
    parent = repository.insert(**release_values())
    values = release_values(
        source="JPX",
        document_id="release-2",
        file_sha256="b" * 64,
        version="2026-11",
        published_on=date(2026, 11, 28),
        effective_from="2026-11-01",
        effective_to="2026-12-01",
        snapshot_as_of="2026-11-01",
        coverage_from="2026-11-01",
        coverage_to="2026-12-01",
        retrieved_at_utc=TIMESTAMP,
        dataset_kind=DataReleaseDatasetKind.TOPIX500_MEMBERSHIP,
        release_kind=DataReleaseKind.DELTA,
        completeness_status=DataReleaseCompletenessStatus.INCOMPLETE,
        verification_method="cross-checked",
        record_count=500,
        expected_record_count=500,
        base_release_id=parent.release_id,
        supersedes_release_id=parent.release_id,
        format_id=" jpx-membership-csv ",
        format_version="1 ",
    )

    saved = repository.insert(**values)

    assert saved.release_id > parent.release_id
    assert saved == DataRelease(release_id=saved.release_id, **values)
    assert repository.get_by_id(saved.release_id) == saved
    assert repository.get_by_identity(
        values["source"], values["document_id"], values["file_sha256"]
    ) == saved
    stored = connection.execute(
        "SELECT published_on, retrieved_at_utc, dataset_kind FROM data_releases "
        "WHERE release_id = ?",
        (saved.release_id,),
    ).fetchone()
    assert stored["published_on"] == "2026-11-28"
    assert stored["retrieved_at_utc"] == "2026-11-29T03:30:00+00:00"
    assert stored["dataset_kind"] == "TOPIX500_MEMBERSHIP"
    assert saved.format_id == " jpx-membership-csv "
    assert saved.format_version == "1 "


def test_insert_and_get_round_trip_all_nullable_fields_as_null(connection):
    repository = DataReleaseRepository(connection)

    saved = repository.insert(**release_values())

    assert saved.version is None
    assert saved.format_id is None
    assert saved.format_version is None
    assert saved.published_on is None
    assert saved.effective_from is None
    assert saved.effective_to is None
    assert saved.snapshot_as_of is None
    assert saved.coverage_from is None
    assert saved.coverage_to is None
    assert saved.verification_method is None
    assert saved.record_count is None
    assert saved.expected_record_count is None
    assert saved.base_release_id is None
    assert saved.supersedes_release_id is None
    assert repository.get_by_id(saved.release_id) == saved


def test_get_by_identity_and_missing_id(connection):
    repository = DataReleaseRepository(connection)
    saved = repository.insert(**release_values())

    assert repository.get_by_identity("JPX", "missing", "a" * 64) is None
    assert repository.get_by_id(saved.release_id + 100) is None


@pytest.mark.parametrize(
    ("changed_field", "changed_value"),
    [
        ("source", "OTHER_SOURCE"),
        ("document_id", "other-document"),
        ("file_sha256", "b" * 64),
    ],
)
def test_get_by_identity_requires_each_natural_key_component(
    connection, changed_field, changed_value
):
    repository = DataReleaseRepository(connection)
    values = release_values()
    repository.insert(**values)

    identity = {
        "source": values["source"],
        "document_id": values["document_id"],
        "file_sha256": values["file_sha256"],
    }
    identity[changed_field] = changed_value

    assert repository.get_by_identity(
        identity["source"], identity["document_id"], identity["file_sha256"]
    ) is None


def test_duplicate_natural_key_raises_integrity_error(connection):
    repository = DataReleaseRepository(connection)
    repository.insert(**release_values())

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        repository.insert(**release_values())


def test_same_sha_with_different_format_metadata_is_rejected(connection):
    repository = DataReleaseRepository(connection)
    original = repository.insert(
        **release_values(format_id="membership-csv", format_version="1")
    )

    with pytest.raises(DataReleaseFormatConflictError, match="different format"):
        repository.insert(
            **release_values(
                document_id="release-2",
                format_id="membership-xlsx",
                format_version="2",
            )
        )

    assert connection.execute(
        "SELECT COUNT(*) FROM data_releases"
    ).fetchone()[0] == 1
    assert repository.get_by_id(original.release_id) == original


def test_same_sha_unknown_format_cannot_be_replaced_with_known_format(connection):
    repository = DataReleaseRepository(connection)
    original = repository.insert(**release_values())

    with pytest.raises(DataReleaseFormatConflictError, match="different format"):
        repository.insert(
            **release_values(
                document_id="release-2",
                format_id="membership-csv",
                format_version="1",
            )
        )

    assert repository.get_by_id(original.release_id) == original
    assert connection.execute(
        "SELECT COUNT(*) FROM data_releases"
    ).fetchone()[0] == 1


@pytest.mark.parametrize(
    ("format_id", "format_version"),
    [
        (None, "1"),
        ("membership-csv", None),
        ("", "1"),
        ("membership-csv", ""),
        ("\t", "1"),
        ("membership-csv", "\n"),
    ],
)
def test_database_rejects_invalid_format_metadata(
    connection, format_id, format_version
):
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """INSERT INTO data_releases
               (source, document_id, official_url, retrieved_at_utc,
                file_sha256, dataset_kind, market_scope, product_scope,
                release_kind, completeness_status, format_id, format_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "JPX",
                "invalid-format",
                "https://example.test/release",
                TIMESTAMP.isoformat(),
                "b" * 64,
                "COMMON_STOCK_UNIVERSE",
                "TSE_ALL_MARKETS",
                "DOMESTIC_COMMON_STOCK",
                "COMPLETE_SNAPSHOT",
                "UNVERIFIED",
                format_id,
                format_version,
            ),
        )

    assert connection.execute(
        "SELECT COUNT(*) FROM data_releases"
    ).fetchone()[0] == 0


@pytest.mark.parametrize("foreign_key", ["base_release_id", "supersedes_release_id"])
def test_invalid_release_foreign_keys_raise_integrity_error(
    connection, foreign_key
):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        DataReleaseRepository(connection).insert(
            **release_values(**{foreign_key: 9999})
        )


def test_self_reference_is_rejected_by_database(connection):
    repository = DataReleaseRepository(connection)
    first = repository.insert(**release_values())
    next_id = first.release_id + 1

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        repository.insert(**release_values(base_release_id=next_id))


@pytest.mark.parametrize(
    "override",
    [
        {"published_on": "2026-02-30"},
        {"dataset_kind": "UNKNOWN"},
        {"release_kind": "PARTIAL"},
        {"completeness_status": "COMPLETE"},
        {"retrieved_at_utc": datetime(2026, 11, 29, 12, 30)},
        {"file_sha256": "not-a-hash"},
        {"format_id": "membership-csv"},
        {"format_version": "1"},
        {"format_id": "", "format_version": "1"},
        {"format_id": " ", "format_version": "1"},
        {"format_id": "membership-csv", "format_version": ""},
        {"format_id": "membership-csv", "format_version": "  "},
    ],
)
def test_invalid_model_input_is_rejected_before_insert(connection, override):
    with pytest.raises(ValueError):
        DataReleaseRepository(connection).insert(
            **release_values(**override)
        )

    assert connection.execute("SELECT COUNT(*) FROM data_releases").fetchone()[0] == 0


def test_data_release_is_immutable_and_repository_has_no_mutation_api(connection):
    repository = DataReleaseRepository(connection)
    saved = repository.insert(**release_values())

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            "UPDATE data_releases SET version = 'changed' WHERE release_id = ?",
            (saved.release_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM data_releases WHERE release_id = ?",
            (saved.release_id,),
        )

    assert not hasattr(repository, "update")
    assert not hasattr(repository, "delete")


def test_repository_insert_participates_in_caller_transaction(connection):
    repository = DataReleaseRepository(connection)
    connection.execute("BEGIN")

    saved = repository.insert(**release_values())

    assert connection.in_transaction
    assert repository.get_by_id(saved.release_id) == saved
    connection.rollback()
    assert repository.get_by_id(saved.release_id) is None


def test_failed_insert_does_not_commit_callers_transaction(connection):
    repository = DataReleaseRepository(connection)
    connection.execute("BEGIN")
    repository.insert(**release_values())

    with pytest.raises(sqlite3.IntegrityError):
        repository.insert(**release_values())

    assert connection.in_transaction
    connection.rollback()
    assert connection.execute("SELECT COUNT(*) FROM data_releases").fetchone()[0] == 0
