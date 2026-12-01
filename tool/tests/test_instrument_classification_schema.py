import sqlite3

import pytest

from stock_simulator.db import connect


START = "2026-10-01"
END = "2026-11-01"
TIMESTAMP = "2026-11-28T02:00:00+00:00"


def insert_release(
    connection,
    *,
    dataset_kind="COMMON_STOCK_UNIVERSE",
    document_id="release-1",
    file_sha256="a" * 64,
    release_kind="COMPLETE_SNAPSHOT",
    completeness_status="VERIFIED_COMPLETE",
    published_on=START,
    snapshot_as_of=START,
    effective_from=START,
    effective_to=END,
    coverage_from=START,
    coverage_to=END,
):
    cursor = connection.execute(
        """INSERT INTO data_releases
           (source, document_id, official_url, published_on, effective_from,
            effective_to, snapshot_as_of, coverage_from, coverage_to,
            retrieved_at_utc, file_sha256, dataset_kind, market_scope,
            product_scope, release_kind, completeness_status,
            verification_method, record_count, expected_record_count)
           VALUES ('JPX', ?, 'https://example.test/release', ?, ?, ?, ?, ?, ?,
                   ?, ?, ?, 'TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                   ?, ?, 'fixture', 1, 1)""",
        (
            document_id,
            published_on,
            effective_from,
            effective_to,
            snapshot_as_of,
            coverage_from,
            coverage_to,
            TIMESTAMP,
            file_sha256,
            dataset_kind,
            release_kind,
            completeness_status,
        ),
    )
    return cursor.lastrowid


def insert_instrument(
    connection,
    *,
    product_type="DOMESTIC_COMMON_STOCK",
    market_scope="TSE_ALL_MARKETS",
    active_from=START,
    active_to=END,
    registered_release_id=None,
):
    cursor = connection.execute(
        """INSERT INTO instruments
           (product_type, market_scope, active_from, active_to,
            registered_release_id, created_at_utc)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            product_type,
            market_scope,
            active_from,
            active_to,
            registered_release_id,
            TIMESTAMP,
        ),
    )
    return cursor.lastrowid


def insert_symbol(
    connection,
    instrument_id,
    *,
    exchange="TSE",
    symbol="7203",
    valid_from=START,
    valid_to=END,
    source_release_id=None,
):
    return connection.execute(
        """INSERT INTO instrument_symbols
           (instrument_id, exchange, symbol, valid_from, valid_to,
            source_release_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (instrument_id, exchange, symbol, valid_from, valid_to, source_release_id),
    ).lastrowid


def insert_batch(
    connection,
    *,
    market_scope="TSE_ALL_MARKETS",
    product_scope="DOMESTIC_COMMON_STOCK",
    classification_scheme="TSE_TOPIX500_V1",
    target_from=START,
    target_to=END,
    supersedes_batch_id=None,
):
    return connection.execute(
        """INSERT INTO classification_batches
           (market_scope, product_scope, classification_scheme,
            target_from, target_to, status, supersedes_batch_id,
            input_manifest_hash, result_hash, created_at_utc)
           VALUES (?, ?, ?, ?, ?, 'BUILDING', ?, ?, ?, ?)""",
        (
            market_scope,
            product_scope,
            classification_scheme,
            target_from,
            target_to,
            supersedes_batch_id,
            "b" * 64,
            "c" * 64,
            TIMESTAMP,
        ),
    ).lastrowid


def activate_batch(connection, batch_id):
    connection.execute(
        """UPDATE classification_batches
           SET status = 'ACTIVE', activated_at_utc = ?
           WHERE batch_id = ?""",
        (TIMESTAMP, batch_id),
    )


def insert_classification(
    connection,
    batch_id,
    instrument_id,
    *,
    classification="TOPIX500",
    valid_from=START,
    valid_to=END,
):
    return connection.execute(
        """INSERT INTO instrument_classifications
           (batch_id, instrument_id, classification, valid_from, valid_to)
           VALUES (?, ?, ?, ?, ?)""",
        (batch_id, instrument_id, classification, valid_from, valid_to),
    ).lastrowid


def insert_evidence(
    connection,
    batch_id,
    release_id,
    *,
    evidence_role="COMMON_STOCK_UNIVERSE",
    evidence_from=START,
    evidence_to=END,
):
    return connection.execute(
        """INSERT INTO classification_evidence
           (batch_id, release_id, evidence_role, evidence_from, evidence_to)
           VALUES (?, ?, ?, ?, ?)""",
        (batch_id, release_id, evidence_role, evidence_from, evidence_to),
    ).lastrowid


@pytest.fixture
def connection(tmp_path):
    conn = connect(tmp_path / "instruments.sqlite3")
    try:
        yield conn
    finally:
        conn.close()


def test_empty_database_initializes_all_v3_instrument_tables(connection):
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
    tables = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert tables >= {
        "data_releases",
        "instruments",
        "instrument_symbols",
        "classification_batches",
        "instrument_classifications",
        "classification_evidence",
    }
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_reinitializing_v4_preserves_new_schema_objects(tmp_path):
    db_path = tmp_path / "reinitialize.sqlite3"
    first = connect(db_path)
    before = [
        tuple(row)
        for row in first.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
        )
    ]
    first.close()

    second = connect(db_path)
    try:
        after = [
            tuple(row)
            for row in second.execute(
                """SELECT type, name, sql FROM sqlite_master
                   WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"""
            )
        ]
        assert second.execute("PRAGMA user_version").fetchone()[0] == 4
        assert after == before
    finally:
        second.close()


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("dataset_kind", "UNKNOWN_DATASET"),
        ("release_kind", "PARTIAL"),
        ("completeness_status", "COMPLETE"),
    ],
)
def test_data_release_rejects_unknown_enumerated_values(
    connection, column, value
):
    values = {
        "dataset_kind": "COMMON_STOCK_UNIVERSE",
        "release_kind": "COMPLETE_SNAPSHOT",
        "completeness_status": "VERIFIED_COMPLETE",
    }
    values[column] = value
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_release(
            connection,
            dataset_kind=values["dataset_kind"],
            release_kind=values["release_kind"],
            completeness_status=values["completeness_status"],
        )


def test_data_release_rejects_invalid_counts_and_periods(connection):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        connection.execute(
            """INSERT INTO data_releases
               (source, document_id, official_url, retrieved_at_utc,
                file_sha256, dataset_kind, market_scope, product_scope,
                release_kind, completeness_status, record_count)
               VALUES ('JPX', 'bad-count', 'https://example.test', ?,
                       ?, 'COMMON_STOCK_UNIVERSE', 'TSE', 'COMMON_STOCK',
                       'DELTA', 'UNVERIFIED', -1)""",
            (TIMESTAMP, "d" * 64),
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_release(
            connection,
            document_id="bad-effective-period",
            file_sha256="e" * 64,
            effective_from=END,
            effective_to=START,
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_release(
            connection,
            document_id="bad-coverage-period",
            file_sha256="f" * 64,
            coverage_from=END,
            coverage_to=START,
        )


def test_data_release_identity_is_unique_and_immutable(connection):
    release_id = insert_release(connection)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        insert_release(connection)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            "UPDATE data_releases SET version = 'corrected' WHERE release_id = ?",
            (release_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM data_releases WHERE release_id = ?", (release_id,)
        )


def test_instrument_rejects_unknown_product_type(connection):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_instrument(connection, product_type="ORDINARY_STOCK")


def test_instrument_identity_attributes_cannot_be_changed(connection):
    release_id = insert_release(connection)
    instrument_id = insert_instrument(
        connection, registered_release_id=release_id
    )
    updates = (
        ("instrument_id = instrument_id + 1", ()),
        ("product_type = 'ETF'", ()),
        ("market_scope = 'TSE_GROWTH'", ()),
        ("registered_release_id = NULL", ()),
        ("created_at_utc = '2026-11-29T00:00:00+00:00'", ()),
    )
    for update, parameters in updates:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                f"UPDATE instruments SET {update} WHERE instrument_id = ?",
                (*parameters, instrument_id),
            )


def test_instrument_active_period_changes_preserve_child_periods(connection):
    instrument_id = insert_instrument(connection)
    insert_symbol(
        connection,
        instrument_id,
        symbol="7203",
        valid_from="2026-10-01",
        valid_to="2026-10-15",
    )

    with pytest.raises(sqlite3.IntegrityError, match="active period"):
        connection.execute(
            """UPDATE instruments SET active_to = '2026-10-14'
               WHERE instrument_id = ?""",
            (instrument_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="active period"):
        connection.execute(
            """UPDATE instruments SET active_from = '2026-10-02'
               WHERE instrument_id = ?""",
            (instrument_id,),
        )

    connection.execute(
        """UPDATE instruments
           SET active_from = '2026-09-01', active_to = '2026-12-01'
           WHERE instrument_id = ?""",
        (instrument_id,),
    )


def test_instrument_active_period_cannot_exclude_existing_classification(
    connection,
):
    instrument_id = insert_instrument(connection)
    batch_id = insert_batch(connection)
    insert_classification(
        connection,
        batch_id,
        instrument_id,
        valid_from="2026-10-01",
        valid_to="2026-10-20",
    )

    with pytest.raises(sqlite3.IntegrityError, match="active period"):
        connection.execute(
            """UPDATE instruments SET active_to = '2026-10-15'
               WHERE instrument_id = ?""",
            (instrument_id,),
        )


def test_instrument_symbol_foreign_keys_and_half_open_overlap(connection):
    first = insert_instrument(connection)
    second = insert_instrument(connection)
    insert_symbol(connection, first, valid_from="2026-10-01", valid_to="2026-10-15")
    insert_symbol(connection, second, valid_from="2026-10-15", valid_to=END)

    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        insert_symbol(
            connection,
            second,
            symbol="7203",
            valid_from="2026-10-14",
            valid_to="2026-10-20",
        )
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_symbol(connection, 999, symbol="9999")

    with pytest.raises(sqlite3.IntegrityError, match="instrument active period"):
        insert_symbol(
            connection,
            first,
            symbol="7204",
            valid_from=START,
            valid_to="2026-11-02",
        )


def test_instrument_symbol_history_can_only_close_an_open_period(connection):
    first = insert_instrument(connection, active_to=None)
    second = insert_instrument(connection)
    symbol_id = insert_symbol(connection, first, valid_to=None)
    connection.execute(
        """UPDATE instrument_symbols SET valid_to = '2026-10-15'
           WHERE instrument_symbol_id = ?""",
        (symbol_id,),
    )
    second_symbol_id = insert_symbol(
        connection,
        second,
        valid_from="2026-10-15",
        valid_to=END,
    )

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            """UPDATE instrument_symbols SET symbol = '7204'
               WHERE instrument_symbol_id = ?""",
            (symbol_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            "UPDATE instrument_symbols SET valid_to = ? "
            "WHERE instrument_symbol_id = ?",
            (END, symbol_id),
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM instrument_symbols WHERE instrument_symbol_id = ?",
            (second_symbol_id,),
        )


def test_batch_rejects_invalid_status_period_and_foreign_key(connection):
    with pytest.raises(sqlite3.IntegrityError, match="BUILDING"):
        connection.execute(
            """INSERT INTO classification_batches
               (market_scope, product_scope, classification_scheme,
                target_from, target_to, status, input_manifest_hash,
                result_hash, created_at_utc)
               VALUES ('TSE', 'COMMON', 'V1', ?, ?, 'INVALID', ?, ?, ?)""",
            (START, END, "b" * 64, "c" * 64, TIMESTAMP),
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_batch(connection, target_from=END, target_to=START)
    batch_id = insert_batch(connection)
    with pytest.raises(sqlite3.IntegrityError, match="superseded batch"):
        connection.execute(
            """INSERT INTO classification_batches
               (batch_id, market_scope, product_scope, classification_scheme,
                target_from, target_to, status, supersedes_batch_id,
                input_manifest_hash, result_hash, created_at_utc)
               VALUES (77, 'TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                       'TSE_TOPIX500_V1', ?, ?, 'BUILDING', 77, ?, ?, ?)""",
            (START, END, "b" * 64, "c" * 64, TIMESTAMP),
        )
    with pytest.raises(sqlite3.IntegrityError, match="superseded batch"):
        connection.execute(
            """INSERT INTO classification_batches
               (market_scope, product_scope, classification_scheme,
                target_from, target_to, status, supersedes_batch_id,
                input_manifest_hash, result_hash, created_at_utc)
               VALUES ('TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                       'TSE_TOPIX500_V1', ?, ?, 'BUILDING', 999, ?, ?, ?)""",
            (START, END, "b" * 64, "c" * 64, TIMESTAMP),
        )
    assert connection.execute(
        "SELECT status FROM classification_batches WHERE batch_id = ?",
        (batch_id,),
    ).fetchone()[0] == "BUILDING"


def test_active_batch_period_overlap_respects_scope_and_half_open_boundaries(
    connection,
):
    first = insert_batch(connection)
    activate_batch(connection, first)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM classification_batches WHERE batch_id = ?", (first,)
        )

    overlapping = insert_batch(
        connection, target_from="2026-10-15", target_to="2026-11-15"
    )
    with pytest.raises(sqlite3.IntegrityError, match="periods overlap"):
        activate_batch(connection, overlapping)

    with pytest.raises(sqlite3.IntegrityError, match="periods overlap"):
        connection.execute(
            """INSERT INTO classification_batches
               (market_scope, product_scope, classification_scheme,
                target_from, target_to, status, input_manifest_hash,
                result_hash, created_at_utc, activated_at_utc)
               VALUES ('TSE_ALL_MARKETS', 'DOMESTIC_COMMON_STOCK',
                       'TSE_TOPIX500_V1', '2026-10-15', '2026-11-15',
                       'ACTIVE', ?, ?, ?, ?)""",
            ("b" * 64, "c" * 64, TIMESTAMP, TIMESTAMP),
        )

    different_scope = insert_batch(
        connection,
        market_scope="TSE_GROWTH",
        target_from="2026-10-15",
        target_to="2026-11-15",
    )
    activate_batch(connection, different_scope)

    adjacent = insert_batch(
        connection, target_from=END, target_to="2026-12-01"
    )
    activate_batch(connection, adjacent)


def test_superseding_batch_must_match_scope_and_period(connection):
    not_active = insert_batch(connection)
    with pytest.raises(sqlite3.IntegrityError, match="superseded batch"):
        insert_batch(connection, supersedes_batch_id=not_active)

    old_batch = insert_batch(connection)
    activate_batch(connection, old_batch)
    with pytest.raises(sqlite3.IntegrityError, match="identical scope and period"):
        insert_batch(
            connection,
            product_scope="ETF",
            supersedes_batch_id=old_batch,
        )
    with pytest.raises(sqlite3.IntegrityError, match="identical scope and period"):
        insert_batch(
            connection,
            target_from="2026-10-15",
            supersedes_batch_id=old_batch,
        )


def test_superseding_batch_rejects_market_scope_mismatch(connection):
    old_batch = insert_batch(connection)
    activate_batch(connection, old_batch)

    with pytest.raises(sqlite3.IntegrityError, match="identical scope and period"):
        insert_batch(
            connection,
            market_scope="TSE_GROWTH",
            supersedes_batch_id=old_batch,
        )


def test_superseding_batch_rejects_classification_scheme_mismatch(connection):
    old_batch = insert_batch(connection)
    activate_batch(connection, old_batch)

    with pytest.raises(sqlite3.IntegrityError, match="identical scope and period"):
        insert_batch(
            connection,
            classification_scheme="TSE_TOPIX500_V2",
            supersedes_batch_id=old_batch,
        )


def test_superseding_batch_rejects_target_to_mismatch(connection):
    old_batch = insert_batch(connection)
    activate_batch(connection, old_batch)

    with pytest.raises(sqlite3.IntegrityError, match="identical scope and period"):
        insert_batch(
            connection,
            target_to="2026-12-01",
            supersedes_batch_id=old_batch,
        )


def test_batch_replacement_is_atomic_in_status_order_and_preserves_old_batch(
    connection,
):
    old_batch = insert_batch(connection)
    activate_batch(connection, old_batch)
    new_batch = insert_batch(connection, supersedes_batch_id=old_batch)

    with pytest.raises(sqlite3.IntegrityError, match="invalid"):
        connection.execute(
            "UPDATE classification_batches SET status = 'SUPERSEDED' "
            "WHERE batch_id = ?",
            (new_batch,),
        )

    connection.execute(
        """UPDATE classification_batches SET status = 'SUPERSEDED'
           WHERE batch_id = ?""",
        (old_batch,),
    )
    activate_batch(connection, new_batch)
    assert [
        tuple(row)
        for row in connection.execute(
            """SELECT batch_id, status FROM classification_batches
               ORDER BY batch_id"""
        )
    ] == [(old_batch, "SUPERSEDED"), (new_batch, "ACTIVE")]

    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM classification_batches WHERE batch_id = ?", (old_batch,)
        )


def test_batch_status_transitions_and_contents_are_restricted(connection):
    batch_id = insert_batch(connection)
    with pytest.raises(sqlite3.IntegrityError, match="invalid"):
        connection.execute(
            "UPDATE classification_batches SET status = 'SUPERSEDED' "
            "WHERE batch_id = ?",
            (batch_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            "UPDATE classification_batches SET target_to = '2026-12-01' "
            "WHERE batch_id = ?",
            (batch_id,),
        )
    activate_batch(connection, batch_id)
    with pytest.raises(sqlite3.IntegrityError, match="invalid"):
        connection.execute(
            """UPDATE classification_batches
               SET status = 'BUILDING', activated_at_utc = NULL
               WHERE batch_id = ?""",
            (batch_id,),
        )


def test_classification_requires_common_stock_and_batch_period(connection):
    batch_id = insert_batch(connection)
    common_stock = insert_instrument(connection)
    etf = insert_instrument(connection, product_type="ETF")
    other_market = insert_instrument(connection, market_scope="TSE_GROWTH")
    broad_batch = insert_batch(
        connection,
        target_from="2026-09-01",
        target_to=END,
    )

    with pytest.raises(sqlite3.IntegrityError, match="classification"):
        insert_classification(
            connection,
            batch_id,
            common_stock,
            valid_from="2026-09-30",
        )
    with pytest.raises(sqlite3.IntegrityError, match="classification"):
        insert_classification(
            connection,
            batch_id,
            etf,
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_classification(
            connection,
            batch_id,
            common_stock,
            classification="UNCLASSIFIED",
        )
    with pytest.raises(sqlite3.IntegrityError, match="classification"):
        insert_classification(connection, batch_id, other_market)

    limited_instrument = insert_instrument(
        connection,
        active_from=START,
        active_to="2026-10-15",
    )
    with pytest.raises(sqlite3.IntegrityError, match="classification"):
        insert_classification(
            connection,
            broad_batch,
            limited_instrument,
            valid_from="2026-09-15",
            valid_to="2026-10-15",
        )

    mismatched_product_scope = insert_batch(
        connection,
        product_scope="ETF",
    )
    with pytest.raises(sqlite3.IntegrityError, match="classification"):
        insert_classification(
            connection,
            mismatched_product_scope,
            common_stock,
        )


def test_classification_rows_reject_overlaps_and_are_immutable(connection):
    batch_id = insert_batch(connection)
    instrument_id = insert_instrument(connection)
    insert_classification(
        connection,
        batch_id,
        instrument_id,
        valid_from="2026-10-01",
        valid_to="2026-10-20",
    )
    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        insert_classification(
            connection,
            batch_id,
            instrument_id,
            classification="OTHER_STOCK",
            valid_from="2026-10-15",
            valid_to=END,
        )
    classification_id = connection.execute(
        "SELECT classification_id FROM instrument_classifications"
    ).fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            """UPDATE instrument_classifications SET classification = 'OTHER_STOCK'
               WHERE classification_id = ?""",
            (classification_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM instrument_classifications WHERE classification_id = ?",
            (classification_id,),
        )


def test_classification_evidence_checks_role_release_and_batch_period(connection):
    batch_id = insert_batch(connection)
    universe_release = insert_release(connection)
    topix_release = insert_release(
        connection,
        dataset_kind="TOPIX500_MEMBERSHIP",
        document_id="topix-release",
        file_sha256="d" * 64,
    )

    insert_evidence(connection, batch_id, universe_release)
    insert_evidence(
        connection,
        batch_id,
        topix_release,
        evidence_role="TOPIX500_MEMBERSHIP",
    )
    with pytest.raises(sqlite3.IntegrityError, match="match its batch and release"):
        insert_evidence(
            connection,
            batch_id,
            universe_release,
            evidence_role="TOPIX500_MEMBERSHIP",
            evidence_from="2026-10-15",
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_evidence(
            connection,
            batch_id,
            universe_release,
            evidence_from=END,
            evidence_to=START,
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
        connection.execute(
            "DELETE FROM classification_evidence WHERE batch_id = ?",
            (batch_id,),
        )


def test_all_date_columns_reject_noncanonical_format(connection):
    bad_date = "2026-10-1x"
    release_columns = (
        "published_on",
        "effective_from",
        "effective_to",
        "snapshot_as_of",
        "coverage_from",
        "coverage_to",
    )
    for index, column in enumerate(release_columns):
        with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
            insert_release(
                connection,
                document_id=f"bad-format-{index}",
                file_sha256=f"{index + 1:064x}",
                **{column: bad_date},
            )

    instrument_columns = ("active_from", "active_to")
    for column in instrument_columns:
        with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
            insert_instrument(connection, **{column: bad_date})

    instrument_id = insert_instrument(connection)
    for index, column in enumerate(("valid_from", "valid_to")):
        with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
            insert_symbol(
                connection,
                instrument_id,
                symbol=f"BADDATE{index}",
                **{column: bad_date},
            )

    for column in ("target_from", "target_to"):
        with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
            insert_batch(connection, **{column: bad_date})

    batch_id = insert_batch(connection)
    for column in ("valid_from", "valid_to"):
        with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
            insert_classification(
                connection,
                batch_id,
                instrument_id,
                **{column: bad_date},
            )

    release_id = insert_release(
        connection,
        document_id="evidence-release",
        file_sha256="f" * 64,
    )
    for column in ("evidence_from", "evidence_to"):
        with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
            insert_evidence(
                connection,
                batch_id,
                release_id,
                **{column: bad_date},
            )


@pytest.mark.parametrize("bad_date", ["2026-13-01", "2026-01-32", "2026/01/01"])
def test_date_columns_reject_month_day_ranges_and_separators(connection, bad_date):
    with pytest.raises(sqlite3.IntegrityError, match="YYYY-MM-DD"):
        insert_release(connection, published_on=bad_date)


def test_date_format_check_leaves_calendar_validation_to_python(connection):
    release_id = insert_release(connection, published_on="2026-02-30")
    assert connection.execute(
        "SELECT published_on FROM data_releases WHERE release_id = ?",
        (release_id,),
    ).fetchone()[0] == "2026-02-30"
