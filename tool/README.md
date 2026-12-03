# Stock Simulator - Phase 1

CSV-first Japanese stock market data foundation. This phase does **not** place real orders.

## Requirements

- Windows 10/11
- Python 3.10 or newer (Python 3.12 recommended)
- VS Code optional

The core application uses only Python's standard library. `pytest` is used for tests.

## CSV format

Required columns:

- `timestamp`: `YYYY-MM-DD HH:MM:SS` or ISO 8601
- `symbol`: stock code, e.g. `7610`
- `price`: observed price, greater than zero

Optional columns:

- `volume`: volume value (meaning depends on `--volume-mode`)
- `bid_price`: bid quote
- `ask_price`: ask quote
- `source`: data source label

Example: `sample_ticks.csv`.

### Important: volume semantics

Do not mix volume definitions.

- `incremental`: each row's volume is the amount traded since the previous observation. Candle builder sums values inside each interval.
- `cumulative`: each row's volume is the running cumulative counter. Candle builder calculates differences between consecutive observations. The first observation has no measurable delta.
- `none`: ignore volume.

If the source's volume meaning is unknown, use `none` until verified. A snapshot of cumulative daily volume must **not** be summed directly.

All timestamps should use one consistent timezone. For Japanese market data, use Japan Standard Time consistently.

## Windows setup (PowerShell)

Open PowerShell in this project directory:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

If PowerShell blocks activation, run this for the current terminal only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Commands

Import sample data:

```powershell
stock-sim ingest .\sample_ticks.csv
```

Build 5-minute candles from incremental volume:

```powershell
stock-sim candles --interval 5 --volume-mode incremental
```

Build 1-, 3-, 15-, or 60-minute candles:

```powershell
stock-sim candles --interval 1 --volume-mode incremental
stock-sim candles --interval 3 --volume-mode incremental
stock-sim candles --interval 15 --volume-mode incremental
stock-sim candles --interval 60 --volume-mode incremental
```

Show database status:

```powershell
stock-sim status
```

Initialize or show the default virtual account (initial cash is deposited once):

```powershell
stock-sim virtual account init
stock-sim virtual account status
```

Use `--account-key` to select another account, `--initial-cash` to set its
initial cash in whole JPY, and `--db` to select the SQLite database:

```powershell
stock-sim virtual account init --account-key paper-1 --initial-cash 100000
stock-sim virtual account status --account-key paper-1
```

You can also run without installing the command:

```powershell
python -m stock_simulator.cli ingest .\sample_ticks.csv
```

Import yfinance OHLCV bars into SQLite (from this directory, after installing the
core package and the yfinance test requirements):

```powershell
pip install -e .
pip install -r ..\yfinance_jp_test\requirements.txt
python ..\yfinance_jp_test\fetch_yfinance.py --interval 1m --save-to-db
```

Use `--tickers` to select symbols, `--interval 5m` for five-minute bars, and
`--db .\data\database\market.sqlite3` to select the database. CSV output is
still written as before. Database persistence is opt-in via `--save-to-db`.

## Database

Default path: `data/database/market.sqlite3`

## Release source artifacts

`ReleaseArtifactStore` saves unmodified source files under
`data/releases/sha256/<first-two-hex>/<sha256>`. The store uses the source
content hash as its identifier, so identical files are reused regardless of
their original filenames. This directory is local-only and excluded from Git.

```python
from pathlib import Path

from stock_simulator.virtual.release_artifact_store import ReleaseArtifactStore

store = ReleaseArtifactStore(Path("data/releases"))
artifact = store.import_file(
    Path("downloaded-release.csv"),
    expected_sha256=release.file_sha256,
)
with store.open_verified(release) as original:
    first_bytes = original.read(1024)
```

`import_file` streams into a temporary file, verifies the optional expected
SHA-256, then creates the content-addressed file without replacing an existing
path. `open_verified` verifies the stored bytes against the `DataRelease`
hash before returning a binary stream; callers should close it with a context
manager. The store does not create or update a `DataRelease`, change its
completeness status, or parse the file. The default root is relative to the
current working directory, consistent with the CLI database path. If cleanup
of a temporary file fails after storage succeeds, `import_file` raises
`ArtifactStoreIOError`; the content-addressed artifact may already exist, and
the operation can be safely retried. Cleanup failures during another exception
are logged without replacing the original exception.

Tables:

- `observations`: normalized source observations, unique by timestamp + symbol + source
- `candles`: derived OHLCV data, unique by symbol + interval + bucket + source
- `market_bars`: provider OHLCV bars, including internal `symbol` and original `source_symbol`; unique by symbol + timeframe + UTC bar start + source + price basis
- `virtual_accounts`: virtual account identity and initial cash
- `virtual_cash_ledger`: append-only cash movements, including the initial deposit
- `virtual_orders`: virtual orders, risk outcomes, and active reservations
- `virtual_symbol_lots`: per-symbol share lot size overrides
- `virtual_runs`: simulation settings and their configuration hash
- `virtual_order_bar_snapshots`: complete decision-bar snapshots, one per order
- `virtual_fills`: execution-bar and fill-value snapshots, at most one per order
- `virtual_positions`: account/symbol quantity and total cost basis

The virtual schema is version 5. `virtual_cash_ledger.fill_id` uniquely links
an optional `BUY_FILL` entry to exactly one Fill; initial deposits and all
other ledger entries have no Fill reference. Ledger entries are immutable:
updates and deletes are rejected by triggers. Existing Fills retain NULL tick
replay metadata. New Fills can store `tick_rule_id`, `tick_rule_version`,
`stock_class`, and `applicable_on`; repository reads and writes these values
without inferring missing legacy metadata.

Raw observations are retained. Candles can be rebuilt at any interval.
`market_bars` keeps the source OHLCV separate from candles derived from observations.
Its `adjusted_close` is stored separately; `open`, `high`, `low`, and `close` remain
the unadjusted values returned with `auto_adjust=False`. New imports require an
explicit mapping in `..\yfinance_jp_test\symbol_mappings.csv`; an unmapped source
symbol aborts the database batch rather than being guessed. Only minute intervals
are accepted. Bar timestamps must include a timezone and are stored in UTC.

`is_complete` is based on observing a later bar for the same symbol, source,
timeframe, and price basis whose start is at or after the current bar's nominal end.
The last bar in a response is therefore incomplete, regardless of wall-clock time.
Previously stored incomplete bars can be confirmed when a later bar is observed.
This confirms that the nominal interval has passed; yfinance does not provide an
authoritative finality signal, and it does not guarantee that the provider will
never revise historical values. Newer fetches may correct OHLCV values, while
completion never regresses. Older fetches cannot overwrite newer prices. Missing
bars are not deleted.
`MarketBarRepository.get_complete_bar` returns a bar only when symbol, source,
timeframe, raw price basis, and UTC bar start all match exactly and the stored
bar is complete. It returns `None` rather than substituting another bar.

Opening a database created by the earlier Phase 1 integration adds
`market_bars.source_symbol` and resets its prior time-based completion flags to
incomplete. The next yfinance database import applies explicit mappings to known
legacy symbols; unknown legacy rows are preserved with a NULL `source_symbol`.
`observations` and `candles` are not migrated or modified.

Virtual account creation and its `INITIAL_DEPOSIT` ledger entry are committed in
one transaction. A new account defaults to 100,000 JPY. Re-running initialization
without an amount returns the existing account; an explicitly different initial
amount is rejected. No repeated deposit is made. Current cash is calculated from
the ledger, and `connect()` never creates an account or deposits funds. This
Phase 2-2 adds virtual market-equivalent order acceptance, reservations, and
cancellation; it does not execute orders or connect to a brokerage.

Buy orders require a positive reference price. The estimated reservation is
`ceil(quantity * reference_price)` in whole JPY; fees and slippage are not included
in this phase. The reference price and estimate are stored on the order. The
order is rejected and recorded if the estimate exceeds available cash. Pending
buy reservations are summed inside a write transaction before a new order is
accepted. Execution must revalidate buying power against the eventual execution
price in a later phase.

The default share lot is 100. Per-symbol overrides can be set with
`stock-sim virtual symbol-lot set`. In Phase 2-2 there are no positions yet, so
sell orders are recorded as rejected for insufficient sellable shares. The order
service has a position-provider seam for later position integration.

An identical request without a client key reuses an existing identical PENDING
order. `--client-order-key` makes retries idempotent even after an order reaches
a terminal state; reusing the key for different order details is an error. To
submit an intentional second identical order, provide a distinct key. Rejections
are stored with their reason. Only PENDING orders can be cancelled; cancellation
atomically clears their cash/share reservation. No fill, position, AI, fee, or
slippage processing is implemented.

The Phase 2-3A schema migration is versioned with SQLite `user_version`. Opening
a Phase 2-2 database preserves existing order IDs, statuses, reservations,
client idempotency keys, account and ledger data while rebuilding only
`virtual_orders` to permit the future `FILLED` and `EXPIRED` terminal states.
The migration also adds the run/snapshot/fill/position tables and verifies
foreign keys in a transaction. The existing `observations`, `candles`, and
`market_bars` tables are not part of this migration.

The version 1 to version 2 migration checks existing order/run, snapshot, and
fill relationships before rebuilding tables. If any row cannot satisfy the new
constraints, migration stops with the affected record IDs and rolls back without
changing or deleting the existing records. In particular, a decision snapshot
attached to an order with no `run_id` must be resolved before retrying migration;
the migration will not infer missing run settings.

`virtual_runs` stores strategy/data/calendar identifiers and a canonical JSON
snapshot of fee, slippage, and tick settings with a SHA-256 configuration hash.
The settings are immutable after run creation; statuses are `CREATED`, `RUNNING`,
`COMPLETED`, and `FAILED`. This phase selects no fee, slippage, or tick-size
defaults. `VirtualRunService` creates a separate Run for every invocation,
starts it with a UTC `started_at_utc`, and records normal completion or failure
in `completed_at_utc`. Completion is rejected while that Run has pending orders;
pending orders are never automatically cancelled or filled. Run lifecycle access
is currently a Python service API, not a CLI command.
The version 3 to version 4 migration adds `started_at_utc` without rebuilding
`virtual_runs`. Existing Runs retain their data; their start time remains NULL
because it cannot be reliably reconstructed. A legacy RUNNING Run without a
recorded start time cannot be completed by the service, but can be marked FAILED.
`virtual_order_bar_snapshots` accepts only complete decision bars.
`virtual_fills` records the execution OHLCV and cost fields and has a unique
order constraint, but this phase does not create fills or update positions.
Order state constraints permit only `PENDING` to transition to `FILLED`,
`EXPIRED`, or `CANCELLED`; rejected and other terminal orders remain immutable.

Phase 2-3A adds the Run-related schema and validated data models. Phase 2-3B-2A
adds Run lifecycle management, and Phase 2-3B-2C adds the
`VirtualOrderService.place_run_order` Python API. It requires a RUNNING Run and
an explicit UTC Decision Bar start time, looks up only the exact complete raw
bar configured for that Run, uses its close as the order reference price, and
stores an immutable `VirtualOrderBarSnapshot` in the same transaction as the
order and any reservation. Rejected orders retain the Decision Bar snapshot as
well. A retry with the same client key returns the existing order only when its
Run, order details, and stored snapshot identity match. Run-associated order
creation is available through the service API; the existing CLI order commands
remain Run-less. Order execution/expiry, fee or slippage application, and
position/P&L updates are not implemented.

Snapshot and fill writes must use the `VirtualOrderBarSnapshot` / `VirtualFill`
models and `VirtualTradingRecordRepository`. This is the supported application
write path: it validates Decimal values and stores them as text without a
SQLite `REAL` conversion, then reconstructs `Decimal` values on reads. Direct
SQL writes to `virtual_order_bar_snapshots` or `virtual_fills` are not a
supported application interface; SQL constraints still enforce identity and
immutability, but do not replace the models' complete numeric validation.

Submit, inspect, cancel, and list orders:

```powershell
stock-sim virtual order buy --account-key default --symbol 7203 --quantity 100 --reference-price 950 --client-order-key buy-7203-1
stock-sim virtual order sell --account-key default --symbol 7203 --quantity 100
stock-sim virtual order show --order-id 1
stock-sim virtual order cancel --order-id 1
stock-sim virtual orders --account-key default
stock-sim virtual symbol-lot set --symbol 7203 --lot-size 100
stock-sim virtual symbol-lot show --symbol 7203
```

Each command accepts `--db` to select the SQLite database. Order requests can
also include `--decision-id` to link a future decision record.

### Phase 2-3B-1 pricing and costs

`stock_simulator.virtual.pricing` provides Decimal-based slippage, execution
price/tick rounding, whole-yen trade amount, fee, and combined trade calculations.
Only `price_basis="raw"` is accepted. It is a calculation component only: it
does not accept or execute orders, write to the database, or update cash and
positions. No broker fee defaults are provided; zero costs must be selected
explicitly in `TradingCostSettings`.
The settings serialize to canonical JSON with decimal values represented as
strings and expose a SHA-256 hash.

The tick provider implements the JPX TSE cash common-stock table for the
`TOPIX500` (including TOPIX100 and TOPIX Mid400) and `OTHER_STOCK` categories.
The caller must supply the category; ETFs, ETNs, and unclassified instruments
are not inferred as ordinary stocks and are rejected. Buy prices round upward
and sell prices downward to valid tick multiples, including across price-band
boundaries. Buy gross amount is rounded up to whole yen, sell gross amount down,
and fees up, using Decimal arithmetic.

| JPX price band (JPY) | TOPIX500 tick (JPY) | Other-stock tick (JPY) |
| --- | ---: | ---: |
| Up to 1,000 | 0.1 | 1 |
| Over 1,000 through 3,000 | 0.5 | 1 |
| Over 3,000 through 5,000 | 1 | 5 |
| Over 5,000 through 10,000 | 1 | 10 |
| Over 10,000 through 30,000 | 5 | 10 |
| Over 30,000 through 50,000 | 10 | 50 |
| Over 50,000 through 100,000 | 10 | 100 |
| Over 100,000 through 300,000 | 50 | 100 |
| Over 300,000 through 500,000 | 100 | 500 |
| Over 500,000 through 1,000,000 | 100 | 1,000 |
| Over 1,000,000 through 3,000,000 | 500 | 1,000 |
| Over 3,000,000 through 5,000,000 | 1,000 | 5,000 |
| Over 5,000,000 through 10,000,000 | 1,000 | 10,000 |
| Over 10,000,000 through 30,000,000 | 5,000 | 10,000 |
| Over 30,000,000 through 50,000,000 | 10,000 | 50,000 |
| Over 50,000,000 | 10,000 | 100,000 |

Source: JPX, [呼値の単位](https://www.jpx.co.jp/equities/trading/domestic/07.html),
checked 2026-11-28. The implementation identifies this ruleset as
`JPX_TSE_CASH_STOCKS` version `2026-08-06` and supports dates from 2026-08-06
through 2027-02-28. JPX's current page does not establish the original
effective date of the currently displayed table; 2026-08-06 is the published
source snapshot date used as the earliest verified date, not a claim about the
rule's original commencement. JPX announces a change to STR-based classification
from 2027-03-01; that future table is not implemented, and dates outside the
supported window are rejected.

## Tests

```powershell
pytest
```

## Known limitations in Phase 1

- This is a data foundation, not a trading strategy or brokerage integration.
- CSV rows are observations; they are not necessarily every individual trade.
- OHLC values are only as accurate as the input sampling frequency.
- Bid/ask values are stored for future spread-aware simulation but are not yet used for execution simulation.
- The current candle builder treats each calendar interval independently. Exchange-session rules, lunch breaks, holidays, and daylight/timezone validation will be added before strategy backtesting.
- Duplicate key is `(timestamp, symbol, source)`. If a provider emits multiple distinct observations with the same timestamp, the ingestion key will need a provider-specific sequence or event ID.
