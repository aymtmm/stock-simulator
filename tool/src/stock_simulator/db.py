from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL CHECK(price > 0),
    volume REAL,
    bid_price REAL,
    ask_price REAL,
    source TEXT NOT NULL DEFAULT 'csv',
    UNIQUE(timestamp, symbol, source)
);

CREATE INDEX IF NOT EXISTS idx_observations_symbol_time
ON observations(symbol, timestamp);

CREATE TABLE IF NOT EXISTS candles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    interval_minutes INTEGER NOT NULL CHECK(interval_minutes > 0),
    bucket_start TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL,
    observation_count INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'derived',
    UNIQUE(symbol, interval_minutes, bucket_start, source)
);

CREATE INDEX IF NOT EXISTS idx_candles_symbol_interval_time
ON candles(symbol, interval_minutes, bucket_start);

CREATE TABLE IF NOT EXISTS market_bars (
    symbol TEXT NOT NULL,
    source_symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    bar_start_utc TEXT NOT NULL,
    source TEXT NOT NULL,
    price_basis TEXT NOT NULL,
    open REAL NOT NULL CHECK(open > 0),
    high REAL NOT NULL CHECK(high > 0),
    low REAL NOT NULL CHECK(low > 0),
    close REAL NOT NULL CHECK(close > 0),
    volume REAL CHECK(volume IS NULL OR volume >= 0),
    adjusted_close REAL CHECK(adjusted_close IS NULL OR adjusted_close > 0),
    fetched_at_utc TEXT NOT NULL,
    is_complete INTEGER NOT NULL CHECK(is_complete IN (0, 1)),
    UNIQUE(symbol, timeframe, bar_start_utc, source, price_basis)
);

CREATE INDEX IF NOT EXISTS idx_market_bars_symbol_time
ON market_bars(symbol, bar_start_utc);

CREATE TABLE IF NOT EXISTS virtual_accounts (
    account_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_key TEXT NOT NULL UNIQUE CHECK(length(trim(account_key)) > 0),
    initial_cash_yen INTEGER NOT NULL CHECK(initial_cash_yen > 0),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS virtual_cash_ledger (
    ledger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id)
        ON DELETE RESTRICT,
    entry_type TEXT NOT NULL,
    amount_yen INTEGER NOT NULL CHECK(amount_yen != 0),
    idempotency_key TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    fill_id INTEGER REFERENCES virtual_fills(fill_id) ON DELETE RESTRICT,
    UNIQUE(account_id, idempotency_key),
    CHECK(entry_type != 'INITIAL_DEPOSIT' OR amount_yen > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_virtual_cash_ledger_initial_deposit
ON virtual_cash_ledger(account_id)
WHERE entry_type = 'INITIAL_DEPOSIT';

CREATE TABLE IF NOT EXISTS virtual_symbol_lots (
    symbol TEXT PRIMARY KEY CHECK(length(trim(symbol)) > 0),
    lot_size INTEGER NOT NULL CHECK(lot_size > 0),
    updated_at_utc TEXT NOT NULL
);
"""


_VIRTUAL_SCHEMA_VERSION = 6
_LEGACY_ORDER_COLUMNS = (
    "order_id",
    "account_id",
    "symbol",
    "side",
    "order_type",
    "quantity",
    "lot_size",
    "status",
    "reference_price",
    "estimated_cash_yen",
    "reserved_cash_yen",
    "reserved_quantity",
    "rejection_reason",
    "decision_id",
    "client_order_key",
    "created_at_utc",
    "cancelled_at_utc",
)
_ORDER_TRIGGER_NAMES = (
    "trg_virtual_orders_terminal_insert",
    "trg_virtual_orders_pending_lot_insert",
    "trg_virtual_orders_pending_lot_update",
    "trg_virtual_orders_terminal_immutable",
    "trg_virtual_orders_no_delete",
)
_SNAPSHOT_TRIGGER_NAMES = (
    "trg_virtual_order_bar_snapshot_identity",
    "trg_virtual_order_bar_snapshots_no_update",
    "trg_virtual_order_bar_snapshots_no_delete",
)
_FILL_TRIGGER_NAMES = (
    "trg_virtual_fills_no_update",
    "trg_virtual_fills_no_delete",
    "trg_virtual_fills_tick_replay_fields",
)
_RUN_TRIGGER_NAMES = (
    "trg_virtual_runs_status_transition",
    "trg_virtual_runs_settings_immutable",
    "trg_virtual_runs_start_time_required",
    "trg_virtual_runs_started_at_immutable",
    "trg_virtual_runs_no_pending_completion",
)
_LEDGER_TRIGGER_NAMES = (
    "trg_virtual_cash_ledger_buy_fill",
    "trg_virtual_cash_ledger_initial_deposit",
    "trg_virtual_cash_ledger_no_update",
    "trg_virtual_cash_ledger_no_delete",
)


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate_market_bars(conn)
    _migrate_virtual_schema(conn)
    return conn


def _migrate_virtual_schema(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > _VIRTUAL_SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than supported "
                f"version {_VIRTUAL_SCHEMA_VERSION}"
            )

        if version < 2:
            _migrate_to_virtual_schema_v2(conn, version)
            _ensure_instrument_classification_schema_v3(conn)
        elif version == 2:
            _ensure_virtual_schema_v2(conn)
            _ensure_instrument_classification_schema_v3(conn)
        else:
            _ensure_instrument_classification_schema_v3(conn)

        _ensure_virtual_schema_v4(conn)
        _ensure_virtual_schema_v5(
            conn, recreate_terminal_order_trigger=version < 5
        )
        if version < 6:
            _ensure_data_release_format_schema_v6(conn)

        if version < _VIRTUAL_SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {_VIRTUAL_SCHEMA_VERSION}")

        foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_errors:
            raise sqlite3.IntegrityError(
                f"Foreign key check failed during migration: {foreign_key_errors}"
            )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _ensure_virtual_schema_v2(conn: sqlite3.Connection) -> None:
    _create_virtual_runs(conn)
    _create_virtual_run_indexes(conn)
    _create_virtual_orders(conn)
    _create_phase_23_tables(conn)
    _create_virtual_order_indexes(conn)
    _create_virtual_order_triggers(conn)
    _create_virtual_run_triggers(conn)
    _create_snapshot_triggers(conn)
    _create_fill_triggers(conn)


def _ensure_virtual_schema_v4(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "virtual_runs"):
        _create_virtual_runs(conn)
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(virtual_runs)")
    }
    if "started_at_utc" not in columns:
        conn.execute("ALTER TABLE virtual_runs ADD COLUMN started_at_utc TEXT")
    _create_virtual_run_start_triggers(conn)


def _ensure_virtual_schema_v5(
    conn: sqlite3.Connection,
    *,
    recreate_terminal_order_trigger: bool = True,
) -> None:
    if _table_exists(conn, "virtual_cash_ledger"):
        ledger_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(virtual_cash_ledger)")
        }
        if "fill_id" not in ledger_columns:
            conn.execute(
                "ALTER TABLE virtual_cash_ledger "
                "ADD COLUMN fill_id INTEGER "
                "REFERENCES virtual_fills(fill_id) ON DELETE RESTRICT"
            )

    if _table_exists(conn, "virtual_fills"):
        fill_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(virtual_fills)")
        }
        if "tick_rule_id" not in fill_columns:
            conn.execute(
                "ALTER TABLE virtual_fills ADD COLUMN tick_rule_id TEXT"
            )
        if "tick_rule_version" not in fill_columns:
            conn.execute(
                "ALTER TABLE virtual_fills ADD COLUMN tick_rule_version TEXT"
            )
        if "stock_class" not in fill_columns:
            conn.execute(
                "ALTER TABLE virtual_fills ADD COLUMN stock_class TEXT"
            )
        if "applicable_on" not in fill_columns:
            conn.execute(
                "ALTER TABLE virtual_fills ADD COLUMN applicable_on TEXT"
            )

    invalid_buy_fill = conn.execute(
        """SELECT ledger_id FROM virtual_cash_ledger
           WHERE entry_type = 'BUY_FILL'
             AND (fill_id IS NULL
                  OR amount_yen >= 0
                  )"""
    ).fetchall()
    if invalid_buy_fill:
        ids = ", ".join(str(row["ledger_id"]) for row in invalid_buy_fill)
        raise sqlite3.IntegrityError(
            "Invalid existing BUY_FILL ledger records: " + ids
        )

    if _table_exists(conn, "virtual_fills"):
        invalid_fill_ledgers = conn.execute(
            """SELECT l.ledger_id
               FROM virtual_cash_ledger AS l
               JOIN virtual_fills AS f ON f.fill_id = l.fill_id
               WHERE l.entry_type = 'BUY_FILL'
                 AND l.account_id != f.account_id"""
        ).fetchall()
        if invalid_fill_ledgers:
            ids = ", ".join(str(row["ledger_id"]) for row in invalid_fill_ledgers)
            raise sqlite3.IntegrityError(
                "BUY_FILL ledger/account does not match fill: " + ids
            )

    duplicate_fill_ledgers = conn.execute(
        """SELECT fill_id, COUNT(*) AS count
           FROM virtual_cash_ledger
           WHERE fill_id IS NOT NULL
           GROUP BY fill_id
           HAVING COUNT(*) > 1"""
    ).fetchall()
    if duplicate_fill_ledgers:
        ids = ", ".join(str(row["fill_id"]) for row in duplicate_fill_ledgers)
        raise sqlite3.IntegrityError(
            "Duplicate virtual_cash_ledger fill references: " + ids
        )

    invalid_rejected = conn.execute(
        """SELECT order_id FROM virtual_orders
           WHERE status = 'REJECTED'
             AND (
                 rejection_reason IS NULL
                 OR length(trim(rejection_reason)) = 0
                 OR reserved_cash_yen != 0
                 OR reserved_quantity != 0
             )"""
    ).fetchall()
    if invalid_rejected:
        ids = ", ".join(str(row["order_id"]) for row in invalid_rejected)
        raise sqlite3.IntegrityError(
            "Invalid existing REJECTED orders: " + ids
        )

    invalid_filled = conn.execute(
        """SELECT order_id FROM virtual_orders
           WHERE status = 'FILLED'
             AND (reserved_cash_yen != 0 OR reserved_quantity != 0)"""
    ).fetchall()
    if invalid_filled:
        ids = ", ".join(str(row["order_id"]) for row in invalid_filled)
        raise sqlite3.IntegrityError(
            "Invalid existing FILLED reservations: " + ids
        )

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "idx_virtual_cash_ledger_fill_id "
        "ON virtual_cash_ledger(fill_id) "
        "WHERE fill_id IS NOT NULL"
    )
    _create_cash_ledger_triggers(conn)
    if recreate_terminal_order_trigger:
        conn.execute(
            "DROP TRIGGER IF EXISTS trg_virtual_orders_terminal_immutable"
        )
    _create_virtual_order_triggers(conn)
    _create_fill_triggers(conn)


def _ensure_instrument_classification_schema_v3(
    conn: sqlite3.Connection,
) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS data_releases (
            release_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL CHECK(length(trim(source)) > 0),
            document_id TEXT NOT NULL CHECK(length(trim(document_id)) > 0),
            version TEXT,
            official_url TEXT NOT NULL CHECK(length(trim(official_url)) > 0),
            published_on TEXT,
            effective_from TEXT,
            effective_to TEXT,
            snapshot_as_of TEXT,
            coverage_from TEXT,
            coverage_to TEXT,
            retrieved_at_utc TEXT NOT NULL
                CHECK(length(trim(retrieved_at_utc)) > 0),
            file_sha256 TEXT NOT NULL CHECK(
                length(file_sha256) = 64
                AND lower(file_sha256) = file_sha256
                AND file_sha256 NOT GLOB '*[^0-9a-f]*'
            ),
            dataset_kind TEXT NOT NULL CHECK(
                dataset_kind IN (
                    'COMMON_STOCK_UNIVERSE', 'TOPIX500_MEMBERSHIP'
                )
            ),
            market_scope TEXT NOT NULL CHECK(length(trim(market_scope)) > 0),
            product_scope TEXT NOT NULL CHECK(length(trim(product_scope)) > 0),
            release_kind TEXT NOT NULL
                CHECK(release_kind IN ('COMPLETE_SNAPSHOT', 'DELTA')),
            completeness_status TEXT NOT NULL CHECK(
                completeness_status IN (
                    'UNVERIFIED', 'VERIFIED_COMPLETE', 'INCOMPLETE'
                )
            ),
            verification_method TEXT,
            record_count INTEGER CHECK(record_count IS NULL OR record_count >= 0),
            expected_record_count INTEGER CHECK(
                expected_record_count IS NULL OR expected_record_count >= 0
            ),
            base_release_id INTEGER REFERENCES data_releases(release_id)
                ON DELETE RESTRICT,
            supersedes_release_id INTEGER REFERENCES data_releases(release_id)
                ON DELETE RESTRICT,
            UNIQUE(source, document_id, file_sha256),
            CHECK(
                effective_from IS NULL OR effective_to IS NULL
                OR effective_to > effective_from
            ),
            CHECK(
                coverage_from IS NULL OR coverage_to IS NULL
                OR coverage_to > coverage_from
            ),
            CHECK(base_release_id IS NULL OR base_release_id != release_id),
            CHECK(
                supersedes_release_id IS NULL
                OR supersedes_release_id != release_id
            )
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS instruments (
            instrument_id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_type TEXT NOT NULL CHECK(product_type IN (
                'DOMESTIC_COMMON_STOCK', 'ETF', 'ETN', 'REIT', 'UNKNOWN'
            )),
            market_scope TEXT NOT NULL CHECK(length(trim(market_scope)) > 0),
            active_from TEXT,
            active_to TEXT,
            registered_release_id INTEGER
                REFERENCES data_releases(release_id) ON DELETE RESTRICT,
            created_at_utc TEXT NOT NULL
                CHECK(length(trim(created_at_utc)) > 0),
            CHECK(
                active_from IS NULL OR active_to IS NULL
                OR active_to > active_from
            )
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS instrument_symbols (
            instrument_symbol_id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id INTEGER NOT NULL
                REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
            exchange TEXT NOT NULL CHECK(length(trim(exchange)) > 0),
            symbol TEXT NOT NULL CHECK(length(trim(symbol)) > 0),
            valid_from TEXT NOT NULL CHECK(length(trim(valid_from)) > 0),
            valid_to TEXT,
            source_release_id INTEGER
                REFERENCES data_releases(release_id) ON DELETE RESTRICT,
            UNIQUE(exchange, symbol, valid_from),
            CHECK(valid_to IS NULL OR valid_to > valid_from)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS classification_batches (
            batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_scope TEXT NOT NULL CHECK(length(trim(market_scope)) > 0),
            product_scope TEXT NOT NULL CHECK(length(trim(product_scope)) > 0),
            classification_scheme TEXT NOT NULL
                CHECK(length(trim(classification_scheme)) > 0),
            target_from TEXT NOT NULL CHECK(length(trim(target_from)) > 0),
            target_to TEXT NOT NULL CHECK(length(trim(target_to)) > 0),
            status TEXT NOT NULL
                CHECK(status IN ('BUILDING', 'ACTIVE', 'SUPERSEDED')),
            supersedes_batch_id INTEGER
                REFERENCES classification_batches(batch_id) ON DELETE RESTRICT,
            input_manifest_hash TEXT NOT NULL CHECK(
                length(input_manifest_hash) = 64
                AND lower(input_manifest_hash) = input_manifest_hash
                AND input_manifest_hash NOT GLOB '*[^0-9a-f]*'
            ),
            result_hash TEXT NOT NULL CHECK(
                length(result_hash) = 64
                AND lower(result_hash) = result_hash
                AND result_hash NOT GLOB '*[^0-9a-f]*'
            ),
            created_at_utc TEXT NOT NULL
                CHECK(length(trim(created_at_utc)) > 0),
            activated_at_utc TEXT,
            CHECK(target_to > target_from),
            CHECK(
                supersedes_batch_id IS NULL
                OR supersedes_batch_id != batch_id
            ),
            CHECK(
                (status = 'BUILDING' AND activated_at_utc IS NULL)
                OR
                (status IN ('ACTIVE', 'SUPERSEDED')
                    AND activated_at_utc IS NOT NULL)
            )
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS instrument_classifications (
            classification_id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL
                REFERENCES classification_batches(batch_id) ON DELETE RESTRICT,
            instrument_id INTEGER NOT NULL
                REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
            classification TEXT NOT NULL
                CHECK(classification IN ('TOPIX500', 'OTHER_STOCK')),
            valid_from TEXT NOT NULL CHECK(length(trim(valid_from)) > 0),
            valid_to TEXT,
            UNIQUE(batch_id, instrument_id, valid_from),
            CHECK(valid_to IS NULL OR valid_to > valid_from)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS classification_evidence (
            evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL
                REFERENCES classification_batches(batch_id) ON DELETE RESTRICT,
            release_id INTEGER NOT NULL
                REFERENCES data_releases(release_id) ON DELETE RESTRICT,
            evidence_role TEXT NOT NULL CHECK(
                evidence_role IN (
                    'COMMON_STOCK_UNIVERSE', 'TOPIX500_MEMBERSHIP'
                )
            ),
            evidence_from TEXT NOT NULL CHECK(length(trim(evidence_from)) > 0),
            evidence_to TEXT NOT NULL CHECK(length(trim(evidence_to)) > 0),
            UNIQUE(batch_id, release_id, evidence_role, evidence_from),
            CHECK(evidence_to > evidence_from)
        )
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_data_releases_dataset_snapshot
        ON data_releases(
            dataset_kind, market_scope, product_scope, snapshot_as_of
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_instrument_symbols_lookup
        ON instrument_symbols(exchange, symbol, valid_from, valid_to)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_instrument_symbols_instrument_period
        ON instrument_symbols(instrument_id, valid_from, valid_to)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_classification_batches_scope_period
        ON classification_batches(
            market_scope, product_scope, classification_scheme,
            status, target_from, target_to
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_classification_batches_active_exact
        ON classification_batches(
            market_scope, product_scope, classification_scheme,
            target_from, target_to
        )
        WHERE status = 'ACTIVE'
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_instrument_classifications_lookup
        ON instrument_classifications(
            batch_id, instrument_id, valid_from, valid_to
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_classification_evidence_batch_role
        ON classification_evidence(batch_id, evidence_role, evidence_from)
        """
    )

    _create_instrument_classification_triggers(conn)


def _date_column_is_valid_sql(column: str) -> str:
    return (
        f"({column} IS NULL OR ("
        f"typeof({column}) = 'text' "
        f"AND length({column}) = 10 "
        f"AND {column} GLOB "
        "'[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' "
        f"AND substr({column}, 1, 4) BETWEEN '0001' AND '9999' "
        f"AND substr({column}, 6, 2) BETWEEN '01' AND '12' "
        f"AND substr({column}, 9, 2) BETWEEN '01' AND '31'))"
    )


def _ensure_data_release_format_schema_v6(
    conn: sqlite3.Connection,
) -> None:
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(data_releases)")
    }
    if "format_id" not in columns:
        conn.execute(
            """ALTER TABLE data_releases
               ADD COLUMN format_id TEXT
               CHECK(
                   format_id IS NULL
                   OR length(
                       trim(
                           format_id,
                           char(9) || char(10) || char(11) || char(12)
                           || char(13) || ' '
                       )
                   ) > 0
               )"""
        )
    if "format_version" not in columns:
        conn.execute(
            """ALTER TABLE data_releases
               ADD COLUMN format_version TEXT
               CHECK(
                   format_version IS NULL
                   OR length(
                       trim(
                           format_version,
                           char(9) || char(10) || char(11) || char(12)
                           || char(13) || ' '
                       )
                   ) > 0
               )"""
        )

    invalid_format = conn.execute(
        """SELECT release_id
           FROM data_releases
           WHERE (format_id IS NULL) != (format_version IS NULL)
              OR (
                  format_id IS NOT NULL
                  AND length(
                      trim(
                          format_id,
                          char(9) || char(10) || char(11) || char(12)
                          || char(13) || ' '
                      )
                  ) = 0
              )
              OR (
                  format_version IS NOT NULL
                  AND length(
                      trim(
                          format_version,
                          char(9) || char(10) || char(11) || char(12)
                          || char(13) || ' '
                      )
                  ) = 0
              )
           LIMIT 1"""
    ).fetchone()
    if invalid_format is not None:
        raise sqlite3.IntegrityError(
            "Existing data release has invalid format identification"
        )

    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_data_releases_format_pair_insert
        BEFORE INSERT ON data_releases
        WHEN (NEW.format_id IS NULL) != (NEW.format_version IS NULL)
          OR (
              NEW.format_id IS NOT NULL
              AND length(
                  trim(
                      NEW.format_id,
                      char(9) || char(10) || char(11) || char(12)
                      || char(13) || ' '
                  )
              ) = 0
          )
          OR (
              NEW.format_version IS NOT NULL
              AND length(
                  trim(
                      NEW.format_version,
                      char(9) || char(10) || char(11) || char(12)
                      || char(13) || ' '
                  )
              ) = 0
          )
        BEGIN
            SELECT RAISE(
                ABORT,
                'format_id and format_version must both be null or non-empty'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_data_releases_format_pair_update
        BEFORE UPDATE OF format_id, format_version ON data_releases
        WHEN (NEW.format_id IS NULL) != (NEW.format_version IS NULL)
          OR (
              NEW.format_id IS NOT NULL
              AND length(
                  trim(
                      NEW.format_id,
                      char(9) || char(10) || char(11) || char(12)
                      || char(13) || ' '
                  )
              ) = 0
          )
          OR (
              NEW.format_version IS NOT NULL
              AND length(
                  trim(
                      NEW.format_version,
                      char(9) || char(10) || char(11) || char(12)
                      || char(13) || ' '
                  )
              ) = 0
          )
        BEGIN
            SELECT RAISE(
                ABORT,
                'format_id and format_version must both be null or non-empty'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_data_releases_format_sha_consistency
        BEFORE INSERT ON data_releases
        WHEN EXISTS (
            SELECT 1
            FROM data_releases AS existing
            WHERE existing.file_sha256 = NEW.file_sha256
              AND (
                  existing.format_id IS NOT NEW.format_id
                  OR existing.format_version IS NOT NEW.format_version
              )
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'file_sha256 already has different format identification'
            );
        END
        """
    )


def _create_date_validation_triggers(conn: sqlite3.Connection) -> None:
    date_columns = {
        "data_releases": (
            "published_on",
            "effective_from",
            "effective_to",
            "snapshot_as_of",
            "coverage_from",
            "coverage_to",
        ),
        "instruments": ("active_from", "active_to"),
        "instrument_symbols": ("valid_from", "valid_to"),
        "classification_batches": ("target_from", "target_to"),
        "instrument_classifications": ("valid_from", "valid_to"),
        "classification_evidence": ("evidence_from", "evidence_to"),
    }
    for table, columns in date_columns.items():
        invalid_date = " OR ".join(
            f"NOT {_date_column_is_valid_sql(f'NEW.{column}')}"
            for column in columns
        )
        for event in ("INSERT", "UPDATE"):
            conn.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS
                    trg_{table}_date_format_{event.lower()}
                BEFORE {event} ON {table}
                WHEN {invalid_date}
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'date values must use YYYY-MM-DD with month/day in range'
                    );
                END
                """
            )


def _create_instrument_classification_triggers(
    conn: sqlite3.Connection,
) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_data_releases_no_update
        BEFORE UPDATE ON data_releases
        BEGIN
            SELECT RAISE(ABORT, 'data releases are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_data_releases_no_delete
        BEFORE DELETE ON data_releases
        BEGIN
            SELECT RAISE(ABORT, 'data releases cannot be deleted');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instruments_immutable_attributes
        BEFORE UPDATE ON instruments
        WHEN NEW.instrument_id IS NOT OLD.instrument_id
          OR NEW.product_type IS NOT OLD.product_type
          OR NEW.market_scope IS NOT OLD.market_scope
          OR NEW.registered_release_id IS NOT OLD.registered_release_id
          OR NEW.created_at_utc IS NOT OLD.created_at_utc
        BEGIN
            SELECT RAISE(ABORT, 'instrument identity attributes are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instruments_active_period_consistency
        BEFORE UPDATE OF active_from, active_to ON instruments
        WHEN EXISTS (
            SELECT 1 FROM instrument_symbols AS symbol
            WHERE symbol.instrument_id = OLD.instrument_id
              AND (
                  (NEW.active_from IS NOT NULL
                   AND symbol.valid_from < NEW.active_from)
                  OR
                  (NEW.active_to IS NOT NULL
                   AND (symbol.valid_to IS NULL
                        OR symbol.valid_to > NEW.active_to))
              )
        )
        OR EXISTS (
            SELECT 1 FROM instrument_classifications AS classification
            WHERE classification.instrument_id = OLD.instrument_id
              AND (
                  (NEW.active_from IS NOT NULL
                   AND classification.valid_from < NEW.active_from)
                  OR
                  (NEW.active_to IS NOT NULL
                   AND (classification.valid_to IS NULL
                        OR classification.valid_to > NEW.active_to))
              )
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'instrument active period conflicts with existing history'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_symbols_instrument_period
        BEFORE INSERT ON instrument_symbols
        WHEN EXISTS (
            SELECT 1 FROM instruments AS instrument
            WHERE instrument.instrument_id = NEW.instrument_id
        )
        AND NOT EXISTS (
            SELECT 1 FROM instruments AS instrument
            WHERE instrument.instrument_id = NEW.instrument_id
              AND (instrument.active_from IS NULL
                   OR NEW.valid_from >= instrument.active_from)
              AND (instrument.active_to IS NULL
                   OR (NEW.valid_to IS NOT NULL
                       AND NEW.valid_to <= instrument.active_to))
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'instrument symbol period must be within instrument active period'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_symbols_instrument_period_update
        BEFORE UPDATE ON instrument_symbols
        WHEN EXISTS (
            SELECT 1 FROM instruments AS instrument
            WHERE instrument.instrument_id = NEW.instrument_id
        )
        AND NOT EXISTS (
            SELECT 1 FROM instruments AS instrument
            WHERE instrument.instrument_id = NEW.instrument_id
              AND (instrument.active_from IS NULL
                   OR NEW.valid_from >= instrument.active_from)
              AND (instrument.active_to IS NULL
                   OR (NEW.valid_to IS NOT NULL
                       AND NEW.valid_to <= instrument.active_to))
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'instrument symbol period must be within instrument active period'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_symbols_no_overlap_insert
        BEFORE INSERT ON instrument_symbols
        WHEN EXISTS (
            SELECT 1 FROM instrument_symbols AS existing
            WHERE existing.exchange = NEW.exchange
              AND existing.symbol = NEW.symbol
              AND (existing.valid_to IS NULL
                   OR NEW.valid_from < existing.valid_to)
              AND (NEW.valid_to IS NULL
                   OR existing.valid_from < NEW.valid_to)
        )
        BEGIN
            SELECT RAISE(ABORT, 'instrument symbol validity periods overlap');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_symbols_no_overlap_update
        BEFORE UPDATE ON instrument_symbols
        WHEN EXISTS (
            SELECT 1 FROM instrument_symbols AS existing
            WHERE existing.instrument_symbol_id != OLD.instrument_symbol_id
              AND existing.exchange = NEW.exchange
              AND existing.symbol = NEW.symbol
              AND (existing.valid_to IS NULL
                   OR NEW.valid_from < existing.valid_to)
              AND (NEW.valid_to IS NULL
                   OR existing.valid_from < NEW.valid_to)
        )
        BEGIN
            SELECT RAISE(ABORT, 'instrument symbol validity periods overlap');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_symbols_close_once
        BEFORE UPDATE ON instrument_symbols
        WHEN NEW.instrument_symbol_id IS NOT OLD.instrument_symbol_id
          OR NEW.instrument_id IS NOT OLD.instrument_id
          OR NEW.exchange IS NOT OLD.exchange
          OR NEW.symbol IS NOT OLD.symbol
          OR NEW.valid_from IS NOT OLD.valid_from
          OR NEW.source_release_id IS NOT OLD.source_release_id
          OR OLD.valid_to IS NOT NULL
          OR NEW.valid_to IS NULL
          OR NEW.valid_to <= OLD.valid_from
        BEGIN
            SELECT RAISE(
                ABORT,
                'instrument symbols are immutable except for closing an open period'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_symbols_no_delete
        BEFORE DELETE ON instrument_symbols
        BEGIN
            SELECT RAISE(ABORT, 'instrument symbol history cannot be deleted');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_initial_state
        BEFORE INSERT ON classification_batches
        WHEN NEW.status != 'BUILDING'
        BEGIN
            SELECT RAISE(ABORT, 'classification batches must start BUILDING');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_supersedes_match
        BEFORE INSERT ON classification_batches
        WHEN NEW.supersedes_batch_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM classification_batches AS old
              WHERE old.batch_id = NEW.supersedes_batch_id
                AND old.status = 'ACTIVE'
                AND old.market_scope = NEW.market_scope
                AND old.product_scope = NEW.product_scope
                AND old.classification_scheme = NEW.classification_scheme
                AND old.target_from = NEW.target_from
                AND old.target_to = NEW.target_to
          )
        BEGIN
            SELECT RAISE(
                ABORT,
                'superseded batch must be ACTIVE with identical scope and period'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_no_overlap_insert
        BEFORE INSERT ON classification_batches
        WHEN NEW.status = 'ACTIVE'
          AND EXISTS (
              SELECT 1 FROM classification_batches AS existing
              WHERE existing.status = 'ACTIVE'
                AND existing.market_scope = NEW.market_scope
                AND existing.product_scope = NEW.product_scope
                AND existing.classification_scheme =
                    NEW.classification_scheme
                AND existing.target_from < NEW.target_to
                AND NEW.target_from < existing.target_to
          )
        BEGIN
            SELECT RAISE(
                ABORT,
                'active classification batch periods overlap'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_no_overlap_update
        BEFORE UPDATE ON classification_batches
        WHEN NEW.status = 'ACTIVE'
          AND EXISTS (
              SELECT 1 FROM classification_batches AS existing
              WHERE existing.batch_id != OLD.batch_id
                AND existing.status = 'ACTIVE'
                AND existing.market_scope = NEW.market_scope
                AND existing.product_scope = NEW.product_scope
                AND existing.classification_scheme =
                    NEW.classification_scheme
                AND existing.target_from < NEW.target_to
                AND NEW.target_from < existing.target_to
          )
        BEGIN
            SELECT RAISE(
                ABORT,
                'active classification batch periods overlap'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_no_overlap
        BEFORE UPDATE OF status ON classification_batches
        WHEN NEW.status = 'ACTIVE'
          AND EXISTS (
              SELECT 1 FROM classification_batches AS existing
              WHERE existing.batch_id != NEW.batch_id
                AND existing.status = 'ACTIVE'
                AND existing.market_scope = NEW.market_scope
                AND existing.product_scope = NEW.product_scope
                AND existing.classification_scheme =
                    NEW.classification_scheme
                AND existing.target_from < NEW.target_to
                AND NEW.target_from < existing.target_to
          )
        BEGIN
            SELECT RAISE(
                ABORT,
                'active classification batch periods overlap'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_status_transition
        BEFORE UPDATE OF status ON classification_batches
        WHEN NEW.status != OLD.status
          AND NOT (
              (OLD.status = 'BUILDING' AND NEW.status = 'ACTIVE')
              OR
              (OLD.status = 'ACTIVE' AND NEW.status = 'SUPERSEDED')
          )
        BEGIN
            SELECT RAISE(ABORT, 'invalid classification batch status transition');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_immutable
        BEFORE UPDATE ON classification_batches
        WHEN NEW.market_scope IS NOT OLD.market_scope
          OR NEW.product_scope IS NOT OLD.product_scope
          OR NEW.classification_scheme IS NOT OLD.classification_scheme
          OR NEW.target_from IS NOT OLD.target_from
          OR NEW.target_to IS NOT OLD.target_to
          OR NEW.supersedes_batch_id IS NOT OLD.supersedes_batch_id
          OR NEW.input_manifest_hash IS NOT OLD.input_manifest_hash
          OR NEW.result_hash IS NOT OLD.result_hash
          OR NEW.created_at_utc IS NOT OLD.created_at_utc
          OR (
              NEW.status = OLD.status
              AND NEW.activated_at_utc IS NOT OLD.activated_at_utc
          )
          OR (
              NEW.status = 'SUPERSEDED'
              AND NEW.activated_at_utc IS NOT OLD.activated_at_utc
          )
          OR (
              NEW.status = 'ACTIVE'
              AND (OLD.status != 'BUILDING'
                   OR NEW.activated_at_utc IS NULL)
          )
        BEGIN
            SELECT RAISE(ABORT, 'classification batch contents are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_batches_no_delete
        BEFORE DELETE ON classification_batches
        BEGIN
            SELECT RAISE(ABORT, 'classification batches cannot be deleted');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_classifications_identity
        BEFORE INSERT ON instrument_classifications
        WHEN NOT EXISTS (
            SELECT 1
            FROM classification_batches AS batch
            JOIN instruments AS instrument
              ON instrument.instrument_id = NEW.instrument_id
            WHERE batch.batch_id = NEW.batch_id
              AND batch.status = 'BUILDING'
              AND instrument.product_type = 'DOMESTIC_COMMON_STOCK'
              AND batch.product_scope = instrument.product_type
              AND instrument.market_scope = batch.market_scope
              AND (
                  instrument.active_from IS NULL
                  OR NEW.valid_from >= instrument.active_from
              )
              AND (
                  instrument.active_to IS NULL
                  OR (NEW.valid_to IS NOT NULL
                      AND NEW.valid_to <= instrument.active_to)
              )
              AND NEW.valid_from >= batch.target_from
              AND NEW.valid_from < batch.target_to
              AND (
                  NEW.valid_to IS NULL
                  OR NEW.valid_to <= batch.target_to
              )
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'classification must match a BUILDING batch and common stock'
            );
        END
        """
    )
    _create_date_validation_triggers(conn)
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_classifications_no_overlap
        BEFORE INSERT ON instrument_classifications
        WHEN EXISTS (
            SELECT 1 FROM instrument_classifications AS existing
            WHERE existing.batch_id = NEW.batch_id
              AND existing.instrument_id = NEW.instrument_id
              AND (existing.valid_to IS NULL
                   OR NEW.valid_from < existing.valid_to)
              AND (NEW.valid_to IS NULL
                   OR existing.valid_from < NEW.valid_to)
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'instrument classification validity periods overlap'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_classifications_no_update
        BEFORE UPDATE ON instrument_classifications
        BEGIN
            SELECT RAISE(ABORT, 'instrument classifications are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_instrument_classifications_no_delete
        BEFORE DELETE ON instrument_classifications
        BEGIN
            SELECT RAISE(ABORT, 'instrument classifications cannot be deleted');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_evidence_identity
        BEFORE INSERT ON classification_evidence
        WHEN NOT EXISTS (
            SELECT 1
            FROM classification_batches AS batch
            JOIN data_releases AS release
              ON release.release_id = NEW.release_id
            WHERE batch.batch_id = NEW.batch_id
              AND batch.status = 'BUILDING'
              AND NEW.evidence_from >= batch.target_from
              AND NEW.evidence_to <= batch.target_to
              AND (
                  (NEW.evidence_role = 'COMMON_STOCK_UNIVERSE'
                   AND release.dataset_kind = 'COMMON_STOCK_UNIVERSE')
                  OR
                  (NEW.evidence_role = 'TOPIX500_MEMBERSHIP'
                   AND release.dataset_kind = 'TOPIX500_MEMBERSHIP')
              )
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'classification evidence must match its batch and release'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_evidence_no_update
        BEFORE UPDATE ON classification_evidence
        BEGIN
            SELECT RAISE(ABORT, 'classification evidence is immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_classification_evidence_no_delete
        BEFORE DELETE ON classification_evidence
        BEGIN
            SELECT RAISE(ABORT, 'classification evidence cannot be deleted');
        END
        """
    )


def _create_virtual_runs(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS virtual_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id)
                ON DELETE RESTRICT,
            run_status TEXT NOT NULL
                CHECK(run_status IN ('CREATED', 'RUNNING', 'COMPLETED', 'FAILED')),
            strategy_version TEXT NOT NULL CHECK(length(trim(strategy_version)) > 0),
            source TEXT NOT NULL CHECK(length(trim(source)) > 0),
            timeframe TEXT NOT NULL CHECK(length(trim(timeframe)) > 0),
            price_basis TEXT NOT NULL CHECK(length(trim(price_basis)) > 0),
            calendar_version TEXT NOT NULL
                CHECK(length(trim(calendar_version)) > 0),
            fee_slippage_tick_config_json TEXT NOT NULL
                CHECK(length(trim(fee_slippage_tick_config_json)) > 0),
            config_hash TEXT NOT NULL CHECK(
                length(config_hash) = 64
                AND lower(config_hash) = config_hash
                AND config_hash NOT GLOB '*[^0-9a-f]*'
            ),
            created_at_utc TEXT NOT NULL,
            completed_at_utc TEXT,
            CHECK(
                (run_status IN ('CREATED', 'RUNNING') AND completed_at_utc IS NULL)
                OR
                (run_status IN ('COMPLETED', 'FAILED')
                    AND completed_at_utc IS NOT NULL)
            )
        )
        """
    )


def _create_virtual_run_indexes(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_virtual_runs_id_account
           ON virtual_runs(run_id, account_id)"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_virtual_runs_fill_identity
           ON virtual_runs(run_id, account_id, source, timeframe, price_basis)"""
    )


def _create_virtual_orders(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS virtual_orders (
            order_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id)
                ON DELETE RESTRICT,
            symbol TEXT NOT NULL CHECK(length(trim(symbol)) > 0),
            side TEXT NOT NULL CHECK(side IN ('BUY', 'SELL')),
            order_type TEXT NOT NULL CHECK(order_type = 'MARKET'),
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            lot_size INTEGER NOT NULL CHECK(lot_size > 0),
            status TEXT NOT NULL
                CHECK(status IN ('PENDING', 'REJECTED', 'CANCELLED', 'FILLED', 'EXPIRED')),
            reference_price TEXT,
            estimated_cash_yen INTEGER
                CHECK(estimated_cash_yen IS NULL OR estimated_cash_yen >= 0),
            reserved_cash_yen INTEGER NOT NULL DEFAULT 0
                CHECK(reserved_cash_yen >= 0),
            reserved_quantity INTEGER NOT NULL DEFAULT 0
                CHECK(reserved_quantity >= 0),
            rejection_reason TEXT,
            decision_id TEXT,
            client_order_key TEXT,
            created_at_utc TEXT NOT NULL,
            cancelled_at_utc TEXT,
            UNIQUE(account_id, client_order_key),
            UNIQUE(order_id, run_id, symbol, quantity, account_id),
            FOREIGN KEY(run_id, account_id)
                REFERENCES virtual_runs(run_id, account_id) ON DELETE RESTRICT,
            CHECK(
                (status = 'PENDING' AND rejection_reason IS NULL
                    AND cancelled_at_utc IS NULL
                    AND (
                        (side = 'BUY' AND reference_price IS NOT NULL
                            AND estimated_cash_yen IS NOT NULL
                            AND estimated_cash_yen > 0
                            AND reserved_cash_yen = estimated_cash_yen
                            AND reserved_quantity = 0)
                        OR
                        (side = 'SELL' AND reserved_cash_yen = 0
                            AND reserved_quantity = quantity)
                    ))
                OR
                (status = 'REJECTED' AND rejection_reason IS NOT NULL
                    AND reserved_cash_yen = 0 AND reserved_quantity = 0
                    AND cancelled_at_utc IS NULL)
                OR
                (status = 'CANCELLED' AND cancelled_at_utc IS NOT NULL
                    AND reserved_cash_yen = 0 AND reserved_quantity = 0)
                OR
                (status IN ('FILLED', 'EXPIRED') AND rejection_reason IS NULL
                    AND cancelled_at_utc IS NULL
                    AND reserved_cash_yen = 0 AND reserved_quantity = 0)
            )
        )
        """
    )


def _create_phase_23_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS virtual_order_bar_snapshots (
            order_id INTEGER PRIMARY KEY REFERENCES virtual_orders(order_id)
                ON DELETE RESTRICT,
            symbol TEXT NOT NULL CHECK(length(trim(symbol)) > 0),
            source TEXT NOT NULL CHECK(length(trim(source)) > 0),
            timeframe TEXT NOT NULL CHECK(length(trim(timeframe)) > 0),
            price_basis TEXT NOT NULL CHECK(length(trim(price_basis)) > 0),
            bar_start_utc TEXT NOT NULL,
            open TEXT NOT NULL CHECK(length(trim(open)) > 0),
            high TEXT NOT NULL CHECK(length(trim(high)) > 0),
            low TEXT NOT NULL CHECK(length(trim(low)) > 0),
            close TEXT NOT NULL CHECK(length(trim(close)) > 0),
            volume TEXT CHECK(volume IS NULL OR length(trim(volume)) > 0),
            fetched_at_utc TEXT NOT NULL,
            is_complete INTEGER NOT NULL CHECK(is_complete = 1),
            CHECK(length(trim(open)) > 0 AND length(trim(high)) > 0
                AND length(trim(low)) > 0 AND length(trim(close)) > 0),
            CHECK(substr(trim(open), 1, 1) != '-'
                AND substr(trim(high), 1, 1) != '-'
                AND substr(trim(low), 1, 1) != '-'
                AND substr(trim(close), 1, 1) != '-'),
            CHECK(volume IS NULL OR (
                length(trim(volume)) > 0
                AND substr(trim(volume), 1, 1) != '-'
            ))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS virtual_fills (
            fill_id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL UNIQUE,
            run_id INTEGER NOT NULL,
            account_id INTEGER NOT NULL,
            symbol TEXT NOT NULL CHECK(length(trim(symbol)) > 0),
            execution_bar_start_utc TEXT NOT NULL,
            execution_bar_fetched_at_utc TEXT NOT NULL,
            execution_bar_is_complete INTEGER NOT NULL
                CHECK(execution_bar_is_complete IN (0, 1)),
            source TEXT NOT NULL CHECK(length(trim(source)) > 0),
            timeframe TEXT NOT NULL CHECK(length(trim(timeframe)) > 0),
            price_basis TEXT NOT NULL CHECK(length(trim(price_basis)) > 0),
            execution_open TEXT NOT NULL CHECK(length(trim(execution_open)) > 0),
            execution_high TEXT NOT NULL CHECK(length(trim(execution_high)) > 0),
            execution_low TEXT NOT NULL CHECK(length(trim(execution_low)) > 0),
            execution_close TEXT NOT NULL CHECK(length(trim(execution_close)) > 0),
            execution_volume TEXT NOT NULL
                CHECK(length(trim(execution_volume)) > 0),
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            reference_price TEXT NOT NULL,
            execution_price TEXT NOT NULL,
            fee_yen INTEGER NOT NULL CHECK(fee_yen >= 0),
            slippage_amount_yen INTEGER NOT NULL
                CHECK(slippage_amount_yen >= 0),
            tick_size TEXT NOT NULL CHECK(length(trim(tick_size)) > 0),
            gross_amount_yen INTEGER NOT NULL CHECK(gross_amount_yen > 0),
            created_at_utc TEXT NOT NULL,
            tick_rule_id TEXT,
            tick_rule_version TEXT,
            stock_class TEXT,
            applicable_on TEXT,
            FOREIGN KEY(order_id, run_id, symbol, quantity, account_id)
                REFERENCES virtual_orders(
                    order_id, run_id, symbol, quantity, account_id
                ) ON DELETE RESTRICT,
            FOREIGN KEY(
                run_id, account_id, source, timeframe, price_basis
            ) REFERENCES virtual_runs(
                run_id, account_id, source, timeframe, price_basis
            ) ON DELETE RESTRICT,
            CHECK(length(trim(execution_open)) > 0
                AND length(trim(execution_high)) > 0
                AND length(trim(execution_low)) > 0
                AND length(trim(execution_close)) > 0),
            CHECK(substr(trim(execution_open), 1, 1) != '-'
                AND substr(trim(execution_high), 1, 1) != '-'
                AND substr(trim(execution_low), 1, 1) != '-'
                AND substr(trim(execution_close), 1, 1) != '-'
                AND substr(trim(execution_volume), 1, 1) != '-')
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS virtual_positions (
            account_id INTEGER NOT NULL REFERENCES virtual_accounts(account_id)
                ON DELETE RESTRICT,
            symbol TEXT NOT NULL CHECK(length(trim(symbol)) > 0),
            quantity INTEGER NOT NULL CHECK(quantity >= 0),
            total_cost_basis_yen INTEGER NOT NULL
                CHECK(total_cost_basis_yen >= 0),
            updated_at_utc TEXT NOT NULL,
            PRIMARY KEY(account_id, symbol),
            CHECK(quantity != 0 OR total_cost_basis_yen = 0)
        )
        """
    )


def _create_virtual_order_indexes(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_virtual_orders_account_status_created
        ON virtual_orders(account_id, status, created_at_utc)
        """
    )


def _create_virtual_order_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_orders_terminal_insert
        BEFORE INSERT ON virtual_orders
        WHEN NEW.status IN ('CANCELLED', 'FILLED', 'EXPIRED')
        BEGIN
            SELECT RAISE(ABORT, 'terminal orders must transition from PENDING');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_orders_pending_lot_insert
        BEFORE INSERT ON virtual_orders
        WHEN NEW.status = 'PENDING' AND NEW.quantity % NEW.lot_size != 0
        BEGIN
            SELECT RAISE(ABORT, 'PENDING order quantity must match its lot size');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_orders_pending_lot_update
        BEFORE UPDATE OF quantity, lot_size, status ON virtual_orders
        WHEN NEW.status = 'PENDING' AND NEW.quantity % NEW.lot_size != 0
        BEGIN
            SELECT RAISE(ABORT, 'PENDING order quantity must match its lot size');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_orders_terminal_immutable
        BEFORE UPDATE ON virtual_orders
        WHEN OLD.status != 'PENDING'
            OR NEW.status NOT IN ('REJECTED', 'CANCELLED', 'FILLED', 'EXPIRED')
            OR NEW.order_id IS NOT OLD.order_id
            OR NEW.run_id IS NOT OLD.run_id
            OR NEW.account_id IS NOT OLD.account_id
            OR NEW.symbol IS NOT OLD.symbol
            OR NEW.side IS NOT OLD.side
            OR NEW.order_type IS NOT OLD.order_type
            OR NEW.quantity IS NOT OLD.quantity
            OR NEW.lot_size IS NOT OLD.lot_size
            OR NEW.reference_price IS NOT OLD.reference_price
            OR NEW.estimated_cash_yen IS NOT OLD.estimated_cash_yen
            OR NEW.decision_id IS NOT OLD.decision_id
            OR NEW.client_order_key IS NOT OLD.client_order_key
            OR NEW.created_at_utc IS NOT OLD.created_at_utc
            OR (
                NEW.status = 'REJECTED'
                AND (
                    OLD.rejection_reason IS NOT NULL
                    OR NEW.rejection_reason IS NULL
                    OR length(trim(NEW.rejection_reason)) = 0
                    OR NEW.reserved_cash_yen != 0
                    OR NEW.reserved_quantity != 0
                    OR NEW.cancelled_at_utc IS NOT NULL
                )
            )
            OR (
                NEW.status = 'CANCELLED'
                AND (
                    NEW.rejection_reason IS NOT OLD.rejection_reason
                    OR NEW.reserved_cash_yen != 0
                    OR NEW.reserved_quantity != 0
                    OR NEW.cancelled_at_utc IS NULL
                    OR OLD.cancelled_at_utc IS NOT NULL
                )
            )
            OR (
                NEW.status IN ('FILLED', 'EXPIRED')
                AND (
                    NEW.rejection_reason IS NOT OLD.rejection_reason
                    OR NEW.reserved_cash_yen != 0
                    OR NEW.reserved_quantity != 0
                    OR NEW.cancelled_at_utc IS NOT OLD.cancelled_at_utc
                )
            )
        BEGIN
            SELECT RAISE(ABORT, 'only PENDING orders may transition to a terminal state');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_orders_no_delete
        BEFORE DELETE ON virtual_orders
        BEGIN
            SELECT RAISE(ABORT, 'virtual orders are immutable and cannot be deleted');
        END
        """
    )


def _create_virtual_run_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_runs_settings_immutable
        BEFORE UPDATE ON virtual_runs
        WHEN NEW.account_id IS NOT OLD.account_id
            OR NEW.strategy_version IS NOT OLD.strategy_version
            OR NEW.source IS NOT OLD.source
            OR NEW.timeframe IS NOT OLD.timeframe
            OR NEW.price_basis IS NOT OLD.price_basis
            OR NEW.calendar_version IS NOT OLD.calendar_version
            OR NEW.fee_slippage_tick_config_json
                IS NOT OLD.fee_slippage_tick_config_json
            OR NEW.config_hash IS NOT OLD.config_hash
            OR NEW.created_at_utc IS NOT OLD.created_at_utc
        BEGIN
            SELECT RAISE(ABORT, 'virtual run settings are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_runs_status_transition
        BEFORE UPDATE OF run_status ON virtual_runs
        WHEN NOT (
            (OLD.run_status = 'CREATED'
                AND NEW.run_status IN ('CREATED', 'RUNNING', 'FAILED'))
            OR
            (OLD.run_status = 'RUNNING'
                AND NEW.run_status IN ('RUNNING', 'COMPLETED', 'FAILED'))
            OR
            (OLD.run_status IN ('COMPLETED', 'FAILED')
                AND NEW.run_status = OLD.run_status)
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid virtual run status transition');
        END
        """
    )


def _create_virtual_run_start_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_runs_start_time_required
        BEFORE UPDATE OF run_status ON virtual_runs
        WHEN (
            OLD.run_status = 'CREATED'
            AND NEW.run_status = 'RUNNING'
            AND NEW.started_at_utc IS NULL
        ) OR (
            OLD.run_status = 'RUNNING'
            AND NEW.run_status = 'COMPLETED'
            AND NEW.started_at_utc IS NULL
        )
        BEGIN
            SELECT RAISE(ABORT, 'virtual run start time is required');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_runs_started_at_immutable
        BEFORE UPDATE OF started_at_utc ON virtual_runs
        WHEN (
            OLD.started_at_utc IS NOT NULL
            AND NEW.started_at_utc IS NOT OLD.started_at_utc
        ) OR (
            OLD.started_at_utc IS NULL
            AND NEW.started_at_utc IS NOT NULL
            AND NOT (
                OLD.run_status = 'CREATED'
                AND NEW.run_status = 'RUNNING'
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'virtual run start time is immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_runs_no_pending_completion
        BEFORE UPDATE OF run_status ON virtual_runs
        WHEN NEW.run_status = 'COMPLETED'
            AND EXISTS (
                SELECT 1 FROM virtual_orders
                WHERE run_id = OLD.run_id AND status = 'PENDING'
            )
        BEGIN
            SELECT RAISE(ABORT, 'virtual run has pending orders');
        END
        """
    )


def _create_snapshot_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_order_bar_snapshot_identity
        BEFORE INSERT ON virtual_order_bar_snapshots
        WHEN NOT EXISTS (
            SELECT 1
            FROM virtual_orders AS o
            JOIN virtual_runs AS r ON r.run_id = o.run_id
            WHERE o.order_id = NEW.order_id
              AND o.run_id IS NOT NULL
              AND o.account_id = r.account_id
              AND o.symbol = NEW.symbol
              AND r.source = NEW.source
              AND r.timeframe = NEW.timeframe
              AND r.price_basis = NEW.price_basis
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'snapshot identity must match its order and run settings'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_order_bar_snapshots_no_update
        BEFORE UPDATE ON virtual_order_bar_snapshots
        BEGIN
            SELECT RAISE(ABORT, 'decision bar snapshots are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_order_bar_snapshots_no_delete
        BEFORE DELETE ON virtual_order_bar_snapshots
        BEGIN
            SELECT RAISE(ABORT, 'decision bar snapshots cannot be deleted');
        END
        """
    )


def _create_cash_ledger_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_cash_ledger_buy_fill
        BEFORE INSERT ON virtual_cash_ledger
        WHEN NEW.entry_type = 'BUY_FILL'
        BEGIN
            SELECT RAISE(
                ABORT,
                'BUY_FILL requires a fill reference and negative combined amount'
            )
            WHERE NEW.fill_id IS NULL
               OR NEW.amount_yen >= 0
               OR NOT EXISTS (
                   SELECT 1 FROM virtual_fills AS f
                   WHERE f.fill_id = NEW.fill_id
                     AND f.account_id = NEW.account_id
               );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_cash_ledger_initial_deposit
        BEFORE INSERT ON virtual_cash_ledger
        WHEN NEW.entry_type = 'INITIAL_DEPOSIT' AND NEW.fill_id IS NOT NULL
        BEGIN
            SELECT RAISE(
                ABORT,
                'INITIAL_DEPOSIT cannot reference a fill'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_cash_ledger_no_update
        BEFORE UPDATE ON virtual_cash_ledger
        BEGIN
            SELECT RAISE(
                ABORT,
                'virtual cash ledger entries are immutable'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_cash_ledger_no_delete
        BEFORE DELETE ON virtual_cash_ledger
        BEGIN
            SELECT RAISE(
                ABORT,
                'virtual cash ledger entries cannot be deleted'
            );
        END
        """
    )


def _create_fill_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_fills_no_update
        BEFORE UPDATE ON virtual_fills
        BEGIN
            SELECT RAISE(ABORT, 'virtual fills are immutable');
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_fills_tick_replay_fields
        BEFORE INSERT ON virtual_fills
        WHEN (
            (NEW.tick_rule_id IS NOT NULL
                AND length(trim(NEW.tick_rule_id)) = 0)
            OR (NEW.tick_rule_version IS NOT NULL
                AND length(trim(NEW.tick_rule_version)) = 0)
            OR (NEW.stock_class IS NOT NULL
                AND NEW.stock_class NOT IN ('TOPIX500', 'OTHER_STOCK'))
            OR (NEW.applicable_on IS NOT NULL
                AND length(trim(NEW.applicable_on)) = 0)
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'fill tick replay fields are invalid'
            );
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_virtual_fills_no_delete
        BEFORE DELETE ON virtual_fills
        BEGIN
            SELECT RAISE(ABORT, 'virtual fills cannot be deleted');
        END
        """
    )


def _migrate_to_virtual_schema_v2(
    conn: sqlite3.Connection, previous_version: int
) -> None:
    has_orders = _table_exists(conn, "virtual_orders")
    has_runs = _table_exists(conn, "virtual_runs")
    old_snapshot = _table_exists(conn, "virtual_order_bar_snapshots")
    old_fills = _table_exists(conn, "virtual_fills")

    if previous_version == 1 and not (
        has_orders
        and has_runs
        and old_snapshot
        and old_fills
        and _table_exists(conn, "virtual_positions")
    ):
        raise RuntimeError("Version 1 database is missing Phase 2-3A tables")

    if has_orders:
        existing_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(virtual_orders)")
        }
        missing_columns = set(_LEGACY_ORDER_COLUMNS) - existing_columns
        if missing_columns:
            raise RuntimeError(
                "Cannot migrate virtual_orders; missing legacy columns: "
                + ", ".join(sorted(missing_columns))
            )

    if previous_version == 1:
        _preflight_v1_data_for_v2(conn)

    managed_tables = {
        "virtual_orders",
        "virtual_order_bar_snapshots",
        "virtual_fills",
        "virtual_cash_ledger",
        "sqlite_sequence",
    }
    rebuild_targets = {
        "virtual_orders",
        "virtual_order_bar_snapshots",
        "virtual_fills",
    }
    for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall():
        table_name = row["name"]
        if table_name in managed_tables:
            continue
        for foreign_key in conn.execute(
            f'PRAGMA foreign_key_list("{table_name}")'
        ).fetchall():
            if foreign_key["table"] in rebuild_targets:
                raise RuntimeError(
                    f"Cannot migrate virtual schema while {table_name} references "
                    f"{foreign_key['table']}"
                )

    previous_sequences = {
        name: _get_sequence(conn, name)
        for name in ("virtual_orders", "virtual_fills")
    }
    for trigger_name in (
        *_ORDER_TRIGGER_NAMES,
        *_SNAPSHOT_TRIGGER_NAMES,
        *_FILL_TRIGGER_NAMES,
        *_RUN_TRIGGER_NAMES,
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger_name}")
    conn.execute("DROP INDEX IF EXISTS idx_virtual_orders_account_status_created")
    conn.execute("DROP INDEX IF EXISTS idx_virtual_runs_id_account")
    conn.execute("DROP INDEX IF EXISTS idx_virtual_runs_fill_identity")

    if old_snapshot:
        conn.execute(
            "ALTER TABLE virtual_order_bar_snapshots "
            "RENAME TO virtual_order_bar_snapshots_legacy"
        )
    if old_fills:
        conn.execute("ALTER TABLE virtual_fills RENAME TO virtual_fills_legacy")
    if has_orders:
        conn.execute("ALTER TABLE virtual_orders RENAME TO virtual_orders_legacy")

    _create_virtual_runs(conn)
    _create_virtual_run_indexes(conn)
    _create_virtual_orders(conn)
    _create_phase_23_tables(conn)
    _create_virtual_order_indexes(conn)

    if has_orders:
        old_order_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(virtual_orders_legacy)")
        }
        run_value = "run_id" if "run_id" in old_order_columns else "NULL"
        order_columns = list(_LEGACY_ORDER_COLUMNS)
        select_columns = list(_LEGACY_ORDER_COLUMNS)
        order_columns.insert(1, "run_id")
        select_columns.insert(1, run_value)
        conn.execute(
            f"""INSERT INTO virtual_orders ({", ".join(order_columns)})
                SELECT {", ".join(select_columns)} FROM virtual_orders_legacy"""
        )
        _assert_migrated_count(
            conn, "virtual_orders_legacy", "virtual_orders", "orders"
        )

    _create_snapshot_triggers(conn)
    if old_snapshot:
        for row in conn.execute(
            "SELECT * FROM virtual_order_bar_snapshots_legacy"
        ).fetchall():
            conn.execute(
                """INSERT INTO virtual_order_bar_snapshots
                   (order_id, symbol, source, timeframe, price_basis,
                    bar_start_utc, open, high, low, close, volume,
                    fetched_at_utc, is_complete)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["order_id"],
                    row["symbol"],
                    row["source"],
                    row["timeframe"],
                    row["price_basis"],
                    row["bar_start_utc"],
                    _legacy_decimal_text(row["open"], positive=True),
                    _legacy_decimal_text(row["high"], positive=True),
                    _legacy_decimal_text(row["low"], positive=True),
                    _legacy_decimal_text(row["close"], positive=True),
                    _legacy_decimal_text(row["volume"], nonnegative=True),
                    row["fetched_at_utc"],
                    row["is_complete"],
                ),
            )
        _assert_migrated_count(
            conn,
            "virtual_order_bar_snapshots_legacy",
            "virtual_order_bar_snapshots",
            "decision bar snapshots",
        )

    _create_fill_triggers(conn)
    if old_fills:
        for row in conn.execute(
            "SELECT * FROM virtual_fills_legacy"
        ).fetchall():
            order = conn.execute(
                "SELECT account_id FROM virtual_orders WHERE order_id = ?",
                (row["order_id"],),
            ).fetchone()
            if order is None:
                raise sqlite3.IntegrityError(
                    f"Legacy fill has no order: {row['order_id']}"
                )
            conn.execute(
                """INSERT INTO virtual_fills
                   (fill_id, order_id, run_id, account_id, symbol,
                    execution_bar_start_utc, execution_bar_fetched_at_utc,
                    execution_bar_is_complete, source, timeframe, price_basis,
                    execution_open, execution_high, execution_low, execution_close,
                    execution_volume, quantity, reference_price, execution_price,
                    fee_yen, slippage_amount_yen, tick_size, gross_amount_yen,
                    created_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                           ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["fill_id"],
                    row["order_id"],
                    row["run_id"],
                    order["account_id"],
                    row["symbol"],
                    row["execution_bar_start_utc"],
                    row["execution_bar_fetched_at_utc"],
                    row["execution_bar_is_complete"],
                    row["source"],
                    row["timeframe"],
                    row["price_basis"],
                    _legacy_decimal_text(row["execution_open"], positive=True),
                    _legacy_decimal_text(row["execution_high"], positive=True),
                    _legacy_decimal_text(row["execution_low"], positive=True),
                    _legacy_decimal_text(row["execution_close"], positive=True),
                    _legacy_decimal_text(row["execution_volume"], positive=True),
                    row["quantity"],
                    _legacy_decimal_text(row["reference_price"], positive=True),
                    _legacy_decimal_text(row["execution_price"], positive=True),
                    row["fee_yen"],
                    row["slippage_amount_yen"],
                    _legacy_decimal_text(row["tick_size"], positive=True),
                    row["gross_amount_yen"],
                    row["created_at_utc"],
                ),
            )
        _assert_migrated_count(
            conn, "virtual_fills_legacy", "virtual_fills", "fills"
        )

    if old_snapshot:
        conn.execute("DROP TABLE virtual_order_bar_snapshots_legacy")
    if old_fills:
        conn.execute("DROP TABLE virtual_fills_legacy")
    if has_orders:
        conn.execute("DROP TABLE virtual_orders_legacy")

    for table_name, sequence in previous_sequences.items():
        _restore_sequence(conn, table_name, sequence)

    _create_virtual_order_triggers(conn)
    _create_virtual_run_triggers(conn)
    _create_snapshot_triggers(conn)
    _create_fill_triggers(conn)


def _preflight_v1_data_for_v2(conn: sqlite3.Connection) -> None:
    issues: list[str] = []
    queries = (
        (
            "order run/account mismatch",
            "order_id",
            """SELECT o.order_id FROM virtual_orders AS o
               LEFT JOIN virtual_runs AS r ON r.run_id = o.run_id
               WHERE o.run_id IS NOT NULL
                 AND (r.run_id IS NULL OR r.account_id IS NOT o.account_id)""",
        ),
        (
            "snapshot references an order with NULL run_id",
            "order_id",
            """SELECT s.order_id
               FROM virtual_order_bar_snapshots AS s
               JOIN virtual_orders AS o ON o.order_id = s.order_id
               WHERE o.run_id IS NULL""",
        ),
        (
            "snapshot references a missing order",
            "order_id",
            """SELECT s.order_id
               FROM virtual_order_bar_snapshots AS s
               LEFT JOIN virtual_orders AS o ON o.order_id = s.order_id
               WHERE o.order_id IS NULL""",
        ),
        (
            "snapshot/order/run identity mismatch",
            "order_id",
            """SELECT s.order_id
               FROM virtual_order_bar_snapshots AS s
               JOIN virtual_orders AS o ON o.order_id = s.order_id
               LEFT JOIN virtual_runs AS r ON r.run_id = o.run_id
               WHERE o.run_id IS NULL OR r.run_id IS NULL
                  OR r.account_id IS NOT o.account_id
                  OR s.symbol IS NOT o.symbol
                  OR s.source IS NOT r.source
                  OR s.timeframe IS NOT r.timeframe
                  OR s.price_basis IS NOT r.price_basis""",
        ),
        (
            "fill/order/run identity mismatch",
            "fill_id",
            """SELECT f.fill_id
               FROM virtual_fills AS f
               LEFT JOIN virtual_orders AS o ON o.order_id = f.order_id
               LEFT JOIN virtual_runs AS r ON r.run_id = f.run_id
               WHERE o.order_id IS NULL OR r.run_id IS NULL
                  OR o.run_id IS NOT f.run_id
                  OR o.account_id IS NOT r.account_id
                  OR o.symbol IS NOT f.symbol
                  OR o.quantity IS NOT f.quantity
                  OR r.source IS NOT f.source
                  OR r.timeframe IS NOT f.timeframe
                  OR r.price_basis IS NOT f.price_basis""",
        ),
        (
            "invalid PENDING order lot size",
            "order_id",
            """SELECT order_id FROM virtual_orders
               WHERE status = 'PENDING'
                 AND (lot_size <= 0 OR quantity <= 0
                      OR quantity % lot_size != 0)""",
        ),
        (
            "duplicate order ID",
            "order_id",
            """SELECT order_id FROM virtual_orders
               GROUP BY order_id HAVING COUNT(*) > 1""",
        ),
        (
            "duplicate account/client order key",
            "order_id",
            """SELECT MIN(order_id) FROM virtual_orders
               WHERE client_order_key IS NOT NULL
               GROUP BY account_id, client_order_key HAVING COUNT(*) > 1""",
        ),
        (
            "duplicate snapshot order",
            "order_id",
            """SELECT order_id FROM virtual_order_bar_snapshots
               GROUP BY order_id HAVING COUNT(*) > 1""",
        ),
        (
            "duplicate fill order",
            "fill_id",
            """SELECT MIN(fill_id) FROM virtual_fills
               GROUP BY order_id HAVING COUNT(*) > 1""",
        ),
    )
    for description, id_column, query in queries:
        rows = conn.execute(query).fetchall()
        if rows:
            ids = ", ".join(str(row[id_column]) for row in rows)
            issues.append(f"{description} ({id_column}: {ids})")

    invalid_order_fields = conn.execute(
        """SELECT order_id FROM virtual_orders
           WHERE symbol IS NULL OR length(trim(symbol)) = 0
              OR side IS NULL OR side NOT IN ('BUY', 'SELL')
              OR order_type IS NULL OR order_type != 'MARKET'
              OR quantity IS NULL OR typeof(quantity) != 'integer'
              OR quantity <= 0 OR lot_size IS NULL
              OR typeof(lot_size) != 'integer' OR lot_size <= 0
              OR status IS NULL OR status NOT IN (
                  'PENDING', 'REJECTED', 'CANCELLED', 'FILLED', 'EXPIRED'
              )
              OR (estimated_cash_yen IS NOT NULL AND (
                  typeof(estimated_cash_yen) != 'integer' OR estimated_cash_yen < 0
              ))
              OR typeof(reserved_cash_yen) != 'integer'
              OR reserved_cash_yen < 0
              OR typeof(reserved_quantity) != 'integer'
              OR reserved_quantity < 0"""
    ).fetchall()
    if invalid_order_fields:
        ids = ", ".join(str(row["order_id"]) for row in invalid_order_fields)
        issues.append(f"order column constraint violation (order_id: {ids})")

    order_check = """SELECT order_id FROM virtual_orders
        WHERE NOT (
            (status = 'PENDING' AND rejection_reason IS NULL
                AND cancelled_at_utc IS NULL
                AND (
                    (side = 'BUY' AND reference_price IS NOT NULL
                        AND estimated_cash_yen IS NOT NULL
                        AND estimated_cash_yen > 0
                        AND reserved_cash_yen = estimated_cash_yen
                        AND reserved_quantity = 0)
                    OR
                    (side = 'SELL' AND reserved_cash_yen = 0
                        AND reserved_quantity = quantity)
                ))
            OR
            (status = 'REJECTED' AND rejection_reason IS NOT NULL
                AND reserved_cash_yen = 0 AND reserved_quantity = 0
                AND cancelled_at_utc IS NULL)
            OR
            (status = 'CANCELLED' AND cancelled_at_utc IS NOT NULL
                AND reserved_cash_yen = 0 AND reserved_quantity = 0)
            OR
            (status IN ('FILLED', 'EXPIRED') AND rejection_reason IS NULL
                AND cancelled_at_utc IS NULL
                AND reserved_cash_yen = 0 AND reserved_quantity = 0)
        )"""
    invalid_orders = conn.execute(order_check).fetchall()
    if invalid_orders:
        ids = ", ".join(str(row["order_id"]) for row in invalid_orders)
        issues.append(f"order state/reservation constraint violation (order_id: {ids})")

    for row in conn.execute(
        "SELECT * FROM virtual_order_bar_snapshots"
    ).fetchall():
        try:
            for field in ("symbol", "source", "timeframe", "price_basis"):
                if not isinstance(row[field], str) or not row[field].strip():
                    raise sqlite3.IntegrityError(f"{field} must not be empty")
            open_price, high, low, close = (
                Decimal(_legacy_decimal_text(row[field], positive=True))
                for field in ("open", "high", "low", "close")
            )
            _legacy_decimal_text(row["volume"], nonnegative=True)
            if high < max(open_price, close, low) or low > min(
                open_price, close, high
            ):
                raise sqlite3.IntegrityError("inconsistent OHLC values")
            if row["is_complete"] != 1:
                raise sqlite3.IntegrityError("decision bar is incomplete")
        except sqlite3.IntegrityError as exc:
            issues.append(
                f"snapshot numeric/completeness constraint violation "
                f"(order_id: {row['order_id']}; {exc})"
            )

    for row in conn.execute("SELECT * FROM virtual_fills").fetchall():
        try:
            for field in ("symbol", "source", "timeframe", "price_basis"):
                if not isinstance(row[field], str) or not row[field].strip():
                    raise sqlite3.IntegrityError(f"{field} must not be empty")
            open_price, high, low, close = (
                Decimal(_legacy_decimal_text(row[field], positive=True))
                for field in (
                    "execution_open",
                    "execution_high",
                    "execution_low",
                    "execution_close",
                )
            )
            for field in (
                "execution_volume",
                "reference_price",
                "execution_price",
                "tick_size",
            ):
                _legacy_decimal_text(row[field], positive=True)
            if high < max(open_price, close, low) or low > min(
                open_price, close, high
            ):
                raise sqlite3.IntegrityError("inconsistent execution OHLC values")
            if (
                not isinstance(row["quantity"], int)
                or row["quantity"] <= 0
                or row["execution_bar_is_complete"] not in (0, 1)
                or not isinstance(row["fee_yen"], int)
                or row["fee_yen"] < 0
                or not isinstance(row["slippage_amount_yen"], int)
                or row["slippage_amount_yen"] < 0
                or not isinstance(row["gross_amount_yen"], int)
                or row["gross_amount_yen"] <= 0
            ):
                raise sqlite3.IntegrityError("invalid quantity or amount")
        except sqlite3.IntegrityError as exc:
            issues.append(
                f"fill numeric/amount constraint violation "
                f"(fill_id: {row['fill_id']}, order_id: {row['order_id']}; {exc})"
            )

    foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    for table, rowid, parent, foreign_key_id in foreign_key_errors:
        issues.append(
            "existing foreign-key violation "
            f"(table: {table}, rowid: {rowid}, parent: {parent}, "
            f"fkid: {foreign_key_id})"
        )

    if issues:
        raise RuntimeError(
            "Version 1 to 2 migration preflight failed: " + "; ".join(issues)
        )


def _get_sequence(conn: sqlite3.Connection, table_name: str) -> int:
    if not _table_exists(conn, "sqlite_sequence"):
        return 0
    row = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = ?", (table_name,)
    ).fetchone()
    return 0 if row is None else row["seq"]


def _restore_sequence(
    conn: sqlite3.Connection, table_name: str, previous_sequence: int
) -> None:
    row = conn.execute(
        f"SELECT COALESCE(MAX(rowid), 0) FROM {table_name}"
    ).fetchone()
    sequence = max(previous_sequence, row[0])
    conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table_name,))
    if sequence:
        conn.execute(
            "INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)",
            (table_name, sequence),
        )


def _assert_migrated_count(
    conn: sqlite3.Connection,
    legacy_table: str,
    current_table: str,
    description: str,
) -> None:
    legacy_count = conn.execute(
        f"SELECT COUNT(*) FROM {legacy_table}"
    ).fetchone()[0]
    migrated_count = conn.execute(
        f"SELECT COUNT(*) FROM {current_table}"
    ).fetchone()[0]
    if legacy_count != migrated_count:
        raise sqlite3.IntegrityError(
            f"Not all legacy {description} were migrated"
        )


def _legacy_decimal_text(
    value: object, *, positive: bool = False, nonnegative: bool = False
) -> str | None:
    if value is None:
        if positive:
            raise sqlite3.IntegrityError("Legacy decimal value is unexpectedly NULL")
        return None
    text = repr(value) if isinstance(value, float) else str(value)
    try:
        decimal_value = Decimal(text)
    except InvalidOperation as exc:
        raise sqlite3.IntegrityError("Legacy decimal value is invalid") from exc
    if not decimal_value.is_finite():
        raise sqlite3.IntegrityError("Legacy decimal value must be finite")
    if positive and decimal_value <= 0:
        raise sqlite3.IntegrityError("Legacy decimal value must be positive")
    if nonnegative and decimal_value < 0:
        raise sqlite3.IntegrityError("Legacy decimal value must not be negative")
    return text


def _migrate_market_bars(conn: sqlite3.Connection) -> None:
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(market_bars)")
    }
    if "source_symbol" not in columns:
        with conn:
            conn.execute("ALTER TABLE market_bars ADD COLUMN source_symbol TEXT")
            conn.execute("UPDATE market_bars SET is_complete = 0")
