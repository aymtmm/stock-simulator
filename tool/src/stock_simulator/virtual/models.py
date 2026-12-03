from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
import hashlib
import json
from typing import TypeVar

from ..market_bars import timeframe_duration


class VirtualRunStatus(str, Enum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class DataReleaseDatasetKind(str, Enum):
    COMMON_STOCK_UNIVERSE = "COMMON_STOCK_UNIVERSE"
    TOPIX500_MEMBERSHIP = "TOPIX500_MEMBERSHIP"


class DataReleaseKind(str, Enum):
    COMPLETE_SNAPSHOT = "COMPLETE_SNAPSHOT"
    DELTA = "DELTA"


class DataReleaseCompletenessStatus(str, Enum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED_COMPLETE = "VERIFIED_COMPLETE"
    INCOMPLETE = "INCOMPLETE"


class InstrumentProductType(str, Enum):
    DOMESTIC_COMMON_STOCK = "DOMESTIC_COMMON_STOCK"
    ETF = "ETF"
    ETN = "ETN"
    REIT = "REIT"
    UNKNOWN = "UNKNOWN"


class ClassificationBatchStatus(str, Enum):
    BUILDING = "BUILDING"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"


class InstrumentClassificationType(str, Enum):
    TOPIX500 = "TOPIX500"
    OTHER_STOCK = "OTHER_STOCK"


class ClassificationEvidenceRole(str, Enum):
    COMMON_STOCK_UNIVERSE = "COMMON_STOCK_UNIVERSE"
    TOPIX500_MEMBERSHIP = "TOPIX500_MEMBERSHIP"


EnumValue = TypeVar("EnumValue", bound=Enum)


def _positive_id(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _nonnegative_integer(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")


def _positive_integer(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")


def _optional_text(value: str | None, field_name: str) -> None:
    if value is not None:
        _text(value, field_name)


def _optional_positive_id(value: int | None, field_name: str) -> None:
    if value is not None:
        _positive_id(value, field_name)


def _enum_value(
    value: str | EnumValue, enum_type: type[EnumValue], field_name: str
) -> EnumValue:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} is not supported") from exc


def _date(value: date | str, field_name: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a date, not a datetime")
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a date in YYYY-MM-DD format")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a valid date in YYYY-MM-DD format"
        ) from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{field_name} must use YYYY-MM-DD format")
    return parsed


def _optional_date(value: date | str | None, field_name: str) -> date | None:
    if value is None:
        return None
    return _date(value, field_name)


def _validate_period(
    valid_from: date, valid_to: date | None, field_name: str
) -> None:
    if valid_to is not None and valid_to <= valid_from:
        raise ValueError(f"{field_name} must be later than its start")


def _sha256(value: str, field_name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or value != value.lower()
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 hex digest")


def _optional_nonnegative_integer(value: int | None, field_name: str) -> None:
    if value is not None:
        _nonnegative_integer(value, field_name)


def _utc_datetime(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value.astimezone(timezone.utc)


def _normalize_instrument_attributes(
    product_type: InstrumentProductType | str,
    market_scope: str,
    active_from: date | str | None,
    active_to: date | str | None,
    registered_release_id: int | None,
    created_at_utc: datetime,
) -> tuple[
    InstrumentProductType,
    str,
    date | None,
    date | None,
    int | None,
    datetime,
]:
    normalized_product_type = _enum_value(
        product_type, InstrumentProductType, "product_type"
    )
    _text(market_scope, "market_scope")
    normalized_active_from = _optional_date(active_from, "active_from")
    normalized_active_to = _optional_date(active_to, "active_to")
    if normalized_active_from is not None:
        _validate_period(
            normalized_active_from, normalized_active_to, "active period"
        )
    _optional_positive_id(registered_release_id, "registered_release_id")
    normalized_created_at_utc = _utc_datetime(created_at_utc, "created_at_utc")
    return (
        normalized_product_type,
        market_scope,
        normalized_active_from,
        normalized_active_to,
        registered_release_id,
        normalized_created_at_utc,
    )


def _normalize_instrument_symbol_attributes(
    instrument_id: int,
    exchange: str,
    symbol: str,
    valid_from: date | str,
    valid_to: date | str | None,
    source_release_id: int | None,
) -> tuple[int, str, str, date, date | None, int | None]:
    _positive_id(instrument_id, "instrument_id")
    _text(exchange, "exchange")
    _text(symbol, "symbol")
    normalized_valid_from = _date(valid_from, "valid_from")
    normalized_valid_to = _optional_date(valid_to, "valid_to")
    _validate_period(
        normalized_valid_from, normalized_valid_to, "symbol validity period"
    )
    _optional_positive_id(source_release_id, "source_release_id")
    return (
        instrument_id,
        exchange,
        symbol,
        normalized_valid_from,
        normalized_valid_to,
        source_release_id,
    )


def _decimal(value: Decimal | int | float | str, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a finite decimal")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{field_name} must be a finite decimal")
    return result


def _positive_decimal(
    value: Decimal | int | float | str, field_name: str
) -> Decimal:
    result = _decimal(value, field_name)
    if result <= 0:
        raise ValueError(f"{field_name} must be greater than zero")
    return result


def _optional_nonnegative_decimal(
    value: Decimal | int | float | str | None, field_name: str
) -> Decimal | None:
    if value is None:
        return None
    result = _decimal(value, field_name)
    if result < 0:
        raise ValueError(f"{field_name} must not be negative")
    return result


def _validate_ohlc(
    open_price: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
) -> None:
    if high < max(open_price, close, low):
        raise ValueError("high must be greater than or equal to open, close, and low")
    if low > min(open_price, close, high):
        raise ValueError("low must be less than or equal to open, close, and high")


def _parse_config(value: str) -> tuple[dict, str]:
    if not isinstance(value, str):
        raise ValueError("fee_slippage_tick_config_json must be JSON text")

    def reject_constant(constant: str):
        raise ValueError(f"Invalid JSON numeric constant: {constant}")

    try:
        parsed = json.loads(value, parse_constant=reject_constant)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            "fee_slippage_tick_config_json must contain a valid JSON object"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError("fee_slippage_tick_config_json must contain a JSON object")
    canonical = json.dumps(
        parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    return parsed, canonical


def calculate_run_config_hash(
    *,
    account_id: int,
    strategy_version: str,
    source: str,
    timeframe: str,
    price_basis: str,
    calendar_version: str,
    fee_slippage_tick_config_json: str,
) -> str:
    config, _ = _parse_config(fee_slippage_tick_config_json)
    payload = {
        "account_id": account_id,
        "strategy_version": strategy_version,
        "source": source,
        "timeframe": timeframe,
        "price_basis": price_basis,
        "calendar_version": calendar_version,
        "fee_slippage_tick_config": config,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class VirtualRunSettings:
    strategy_version: str
    source: str
    timeframe: str
    price_basis: str
    calendar_version: str
    fee_slippage_tick_config_json: str

    def __post_init__(self) -> None:
        for field_name in (
            "strategy_version",
            "source",
            "price_basis",
            "calendar_version",
        ):
            _text(getattr(self, field_name), field_name)
        timeframe_duration(self.timeframe)
        _, canonical_config = _parse_config(self.fee_slippage_tick_config_json)
        object.__setattr__(
            self, "fee_slippage_tick_config_json", canonical_config
        )


@dataclass(frozen=True)
class VirtualRun:
    """Run settings and lifecycle timestamps; old pre-v4 rows may lack start time."""

    run_id: int
    account_id: int
    run_status: VirtualRunStatus
    strategy_version: str
    source: str
    timeframe: str
    price_basis: str
    calendar_version: str
    fee_slippage_tick_config_json: str
    config_hash: str
    created_at_utc: datetime
    completed_at_utc: datetime | None = None
    started_at_utc: datetime | None = None

    def __post_init__(self) -> None:
        _positive_id(self.run_id, "run_id")
        _positive_id(self.account_id, "account_id")
        try:
            status = VirtualRunStatus(self.run_status)
        except ValueError as exc:
            raise ValueError("run_status is not supported") from exc
        object.__setattr__(self, "run_status", status)

        settings = VirtualRunSettings(
            strategy_version=self.strategy_version,
            source=self.source,
            timeframe=self.timeframe,
            price_basis=self.price_basis,
            calendar_version=self.calendar_version,
            fee_slippage_tick_config_json=self.fee_slippage_tick_config_json,
        )
        object.__setattr__(
            self, "fee_slippage_tick_config_json",
            settings.fee_slippage_tick_config_json,
        )
        _text(self.config_hash, "config_hash")
        expected_hash = calculate_run_config_hash(
            account_id=self.account_id,
            strategy_version=settings.strategy_version,
            source=settings.source,
            timeframe=settings.timeframe,
            price_basis=settings.price_basis,
            calendar_version=settings.calendar_version,
            fee_slippage_tick_config_json=settings.fee_slippage_tick_config_json,
        )
        if self.config_hash != expected_hash:
            raise ValueError("config_hash does not match the run settings")

        created_at = _utc_datetime(self.created_at_utc, "created_at_utc")
        object.__setattr__(self, "created_at_utc", created_at)
        if self.started_at_utc is not None:
            started_at = _utc_datetime(self.started_at_utc, "started_at_utc")
            if started_at < created_at:
                raise ValueError("started_at_utc must not precede created_at_utc")
            object.__setattr__(self, "started_at_utc", started_at)
        if self.completed_at_utc is not None:
            completed_at = _utc_datetime(
                self.completed_at_utc, "completed_at_utc"
            )
            earliest_completion = self.started_at_utc or created_at
            if completed_at < earliest_completion:
                raise ValueError(
                    "completed_at_utc must not precede the run start"
                )
            object.__setattr__(self, "completed_at_utc", completed_at)
        if status in (VirtualRunStatus.CREATED, VirtualRunStatus.RUNNING):
            if self.completed_at_utc is not None:
                raise ValueError("active runs must not have completed_at_utc")
        elif self.completed_at_utc is None:
            raise ValueError("terminal runs require completed_at_utc")
        if status is VirtualRunStatus.CREATED and self.started_at_utc is not None:
            raise ValueError("created runs must not have started_at_utc")


@dataclass(frozen=True)
class VirtualOrderBarSnapshot:
    order_id: int
    symbol: str
    source: str
    timeframe: str
    price_basis: str
    bar_start_utc: datetime
    open: Decimal | int | float | str
    high: Decimal | int | float | str
    low: Decimal | int | float | str
    close: Decimal | int | float | str
    volume: Decimal | int | float | str | None
    fetched_at_utc: datetime
    is_complete: bool

    def __post_init__(self) -> None:
        _positive_id(self.order_id, "order_id")
        for field_name in ("symbol", "source", "price_basis"):
            _text(getattr(self, field_name), field_name)
        timeframe_duration(self.timeframe)
        if self.is_complete is not True:
            raise ValueError("decision bar snapshots must be complete")
        object.__setattr__(
            self, "bar_start_utc", _utc_datetime(self.bar_start_utc, "bar_start_utc")
        )
        object.__setattr__(
            self, "fetched_at_utc", _utc_datetime(self.fetched_at_utc, "fetched_at_utc")
        )
        for field_name in ("open", "high", "low", "close"):
            object.__setattr__(
                self,
                field_name,
                _positive_decimal(getattr(self, field_name), field_name),
            )
        object.__setattr__(
            self, "volume", _optional_nonnegative_decimal(self.volume, "volume")
        )
        _validate_ohlc(self.open, self.high, self.low, self.close)


@dataclass(frozen=True)
class VirtualFill:
    order_id: int
    run_id: int
    account_id: int
    symbol: str
    execution_bar_start_utc: datetime
    execution_bar_fetched_at_utc: datetime
    execution_bar_is_complete: bool
    source: str
    timeframe: str
    price_basis: str
    execution_open: Decimal | int | float | str
    execution_high: Decimal | int | float | str
    execution_low: Decimal | int | float | str
    execution_close: Decimal | int | float | str
    execution_volume: Decimal | int | float | str
    quantity: int
    reference_price: Decimal | int | float | str
    execution_price: Decimal | int | float | str
    fee_yen: int
    slippage_amount_yen: int
    tick_size: Decimal | int | float | str
    gross_amount_yen: int
    created_at_utc: datetime
    tick_rule_id: str | None = None
    tick_rule_version: str | None = None
    stock_class: str | None = None
    applicable_on: date | str | None = None
    fill_id: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("order_id", "run_id", "account_id", "quantity"):
            _positive_id(getattr(self, field_name), field_name)
        if self.fill_id is not None:
            _positive_id(self.fill_id, "fill_id")
        for field_name in ("symbol", "source", "price_basis"):
            _text(getattr(self, field_name), field_name)
        timeframe_duration(self.timeframe)
        object.__setattr__(
            self,
            "execution_bar_start_utc",
            _utc_datetime(self.execution_bar_start_utc, "execution_bar_start_utc"),
        )
        object.__setattr__(
            self,
            "execution_bar_fetched_at_utc",
            _utc_datetime(
                self.execution_bar_fetched_at_utc,
                "execution_bar_fetched_at_utc",
            ),
        )
        if not isinstance(self.execution_bar_is_complete, bool):
            raise ValueError("execution_bar_is_complete must be a boolean")
        object.__setattr__(
            self, "created_at_utc", _utc_datetime(self.created_at_utc, "created_at_utc")
        )
        for field_name in (
            "execution_open",
            "execution_high",
            "execution_low",
            "execution_close",
            "reference_price",
            "execution_price",
            "tick_size",
        ):
            object.__setattr__(
                self,
                field_name,
                _positive_decimal(getattr(self, field_name), field_name),
            )
        object.__setattr__(
            self,
            "execution_volume",
            _positive_decimal(self.execution_volume, "execution_volume"),
        )
        _validate_ohlc(
            self.execution_open,
            self.execution_high,
            self.execution_low,
            self.execution_close,
        )
        for field_name in ("fee_yen", "slippage_amount_yen"):
            _nonnegative_integer(getattr(self, field_name), field_name)
        _positive_integer(self.gross_amount_yen, "gross_amount_yen")
        _optional_text(self.tick_rule_id, "tick_rule_id")
        _optional_text(self.tick_rule_version, "tick_rule_version")
        if self.stock_class is not None:
            if self.stock_class not in ("TOPIX500", "OTHER_STOCK"):
                raise ValueError("stock_class must be TOPIX500 or OTHER_STOCK")
        object.__setattr__(
            self,
            "applicable_on",
            _optional_date(self.applicable_on, "applicable_on"),
        )


@dataclass(frozen=True)
class VirtualPosition:
    account_id: int
    symbol: str
    quantity: int
    total_cost_basis_yen: int
    updated_at_utc: datetime

    def __post_init__(self) -> None:
        _positive_id(self.account_id, "account_id")
        _text(self.symbol, "symbol")
        _nonnegative_integer(self.quantity, "quantity")
        _nonnegative_integer(self.total_cost_basis_yen, "total_cost_basis_yen")
        if self.quantity == 0 and self.total_cost_basis_yen != 0:
            raise ValueError("zero-quantity positions must have zero cost basis")
        object.__setattr__(
            self, "updated_at_utc", _utc_datetime(self.updated_at_utc, "updated_at_utc")
        )


@dataclass(frozen=True)
class DataRelease:
    release_id: int
    source: str
    document_id: str
    official_url: str
    retrieved_at_utc: datetime
    file_sha256: str
    dataset_kind: DataReleaseDatasetKind | str
    market_scope: str
    product_scope: str
    release_kind: DataReleaseKind | str
    completeness_status: DataReleaseCompletenessStatus | str
    version: str | None = None
    published_on: date | str | None = None
    effective_from: date | str | None = None
    effective_to: date | str | None = None
    snapshot_as_of: date | str | None = None
    coverage_from: date | str | None = None
    coverage_to: date | str | None = None
    verification_method: str | None = None
    record_count: int | None = None
    expected_record_count: int | None = None
    base_release_id: int | None = None
    supersedes_release_id: int | None = None
    format_id: str | None = None
    format_version: str | None = None

    def __post_init__(self) -> None:
        _positive_id(self.release_id, "release_id")
        for field_name in (
            "source",
            "document_id",
            "official_url",
            "market_scope",
            "product_scope",
        ):
            _text(getattr(self, field_name), field_name)
        _optional_text(self.version, "version")
        _optional_text(self.verification_method, "verification_method")
        _optional_text(self.format_id, "format_id")
        _optional_text(self.format_version, "format_version")
        if (self.format_id is None) != (self.format_version is None):
            raise ValueError(
                "format_id and format_version must be specified together"
            )

        for field_name in (
            "published_on",
            "effective_from",
            "effective_to",
            "snapshot_as_of",
            "coverage_from",
            "coverage_to",
        ):
            object.__setattr__(
                self,
                field_name,
                _optional_date(getattr(self, field_name), field_name),
            )
        if self.effective_from is not None:
            _validate_period(
                self.effective_from, self.effective_to, "effective period"
            )
        if self.coverage_from is not None:
            _validate_period(
                self.coverage_from, self.coverage_to, "coverage period"
            )

        object.__setattr__(
            self,
            "retrieved_at_utc",
            _utc_datetime(self.retrieved_at_utc, "retrieved_at_utc"),
        )
        _sha256(self.file_sha256, "file_sha256")
        object.__setattr__(
            self,
            "dataset_kind",
            _enum_value(
                self.dataset_kind, DataReleaseDatasetKind, "dataset_kind"
            ),
        )
        object.__setattr__(
            self,
            "release_kind",
            _enum_value(self.release_kind, DataReleaseKind, "release_kind"),
        )
        object.__setattr__(
            self,
            "completeness_status",
            _enum_value(
                self.completeness_status,
                DataReleaseCompletenessStatus,
                "completeness_status",
            ),
        )
        _optional_nonnegative_integer(self.record_count, "record_count")
        _optional_nonnegative_integer(
            self.expected_record_count, "expected_record_count"
        )
        _optional_positive_id(self.base_release_id, "base_release_id")
        _optional_positive_id(self.supersedes_release_id, "supersedes_release_id")
        if self.base_release_id == self.release_id:
            raise ValueError("base_release_id must not reference this release")
        if self.supersedes_release_id == self.release_id:
            raise ValueError("supersedes_release_id must not reference this release")


@dataclass(frozen=True)
class MembershipEntry:
    exchange: str
    symbol: str
    source_locator: str

    def __post_init__(self) -> None:
        _text(self.exchange, "exchange")
        _text(self.symbol, "symbol")
        _text(self.source_locator, "source_locator")


@dataclass(frozen=True)
class MembershipLoadResult:
    release_id: int
    file_sha256: str
    dataset_kind: DataReleaseDatasetKind | str
    provider_id: str
    provider_version: str
    entries: tuple[MembershipEntry, ...]

    def __post_init__(self) -> None:
        _positive_id(self.release_id, "release_id")
        _sha256(self.file_sha256, "file_sha256")
        object.__setattr__(
            self,
            "dataset_kind",
            _enum_value(
                self.dataset_kind, DataReleaseDatasetKind, "dataset_kind"
            ),
        )
        _text(self.provider_id, "provider_id")
        _text(self.provider_version, "provider_version")
        try:
            entries = tuple(self.entries)
        except TypeError as exc:
            raise ValueError("entries must be iterable") from exc
        if any(not isinstance(entry, MembershipEntry) for entry in entries):
            raise ValueError("entries must contain only MembershipEntry values")
        object.__setattr__(self, "entries", entries)


@dataclass(frozen=True)
class InstrumentCreate:
    product_type: InstrumentProductType | str
    market_scope: str
    created_at_utc: datetime
    active_from: date | str | None = None
    active_to: date | str | None = None
    registered_release_id: int | None = None

    def __post_init__(self) -> None:
        normalized = _normalize_instrument_attributes(
            self.product_type,
            self.market_scope,
            self.active_from,
            self.active_to,
            self.registered_release_id,
            self.created_at_utc,
        )
        for field_name, value in zip(
            (
                "product_type",
                "market_scope",
                "active_from",
                "active_to",
                "registered_release_id",
                "created_at_utc",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True)
class Instrument:
    instrument_id: int
    product_type: InstrumentProductType | str
    market_scope: str
    created_at_utc: datetime
    active_from: date | str | None = None
    active_to: date | str | None = None
    registered_release_id: int | None = None

    def __post_init__(self) -> None:
        _positive_id(self.instrument_id, "instrument_id")
        normalized = _normalize_instrument_attributes(
            self.product_type,
            self.market_scope,
            self.active_from,
            self.active_to,
            self.registered_release_id,
            self.created_at_utc,
        )
        for field_name, value in zip(
            (
                "product_type",
                "market_scope",
                "active_from",
                "active_to",
                "registered_release_id",
                "created_at_utc",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True)
class InstrumentSymbolCreate:
    instrument_id: int
    exchange: str
    symbol: str
    valid_from: date | str
    valid_to: date | str | None = None
    source_release_id: int | None = None

    def __post_init__(self) -> None:
        normalized = _normalize_instrument_symbol_attributes(
            self.instrument_id,
            self.exchange,
            self.symbol,
            self.valid_from,
            self.valid_to,
            self.source_release_id,
        )
        for field_name, value in zip(
            (
                "instrument_id",
                "exchange",
                "symbol",
                "valid_from",
                "valid_to",
                "source_release_id",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True)
class InstrumentSymbol:
    instrument_symbol_id: int
    instrument_id: int
    exchange: str
    symbol: str
    valid_from: date | str
    valid_to: date | str | None = None
    source_release_id: int | None = None

    def __post_init__(self) -> None:
        _positive_id(self.instrument_symbol_id, "instrument_symbol_id")
        normalized = _normalize_instrument_symbol_attributes(
            self.instrument_id,
            self.exchange,
            self.symbol,
            self.valid_from,
            self.valid_to,
            self.source_release_id,
        )
        for field_name, value in zip(
            (
                "instrument_id",
                "exchange",
                "symbol",
                "valid_from",
                "valid_to",
                "source_release_id",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


def _normalize_classification_batch_attributes(
    *,
    market_scope: str,
    product_scope: str,
    classification_scheme: str,
    target_from: date | str,
    target_to: date | str,
    status: ClassificationBatchStatus | str,
    input_manifest_hash: str,
    result_hash: str,
    created_at_utc: datetime,
    supersedes_batch_id: int | None,
    activated_at_utc: datetime | None,
    batch_id: int | None = None,
) -> tuple[
    str,
    str,
    str,
    date,
    date,
    ClassificationBatchStatus,
    str,
    str,
    datetime,
    int | None,
    datetime | None,
]:
    for field_name, value in (
        ("market_scope", market_scope),
        ("product_scope", product_scope),
        ("classification_scheme", classification_scheme),
    ):
        _text(value, field_name)
    normalized_target_from = _date(target_from, "target_from")
    normalized_target_to = _date(target_to, "target_to")
    _validate_period(normalized_target_from, normalized_target_to, "target period")
    normalized_status = _enum_value(
        status, ClassificationBatchStatus, "status"
    )
    _optional_positive_id(supersedes_batch_id, "supersedes_batch_id")
    if batch_id is not None and supersedes_batch_id == batch_id:
        raise ValueError("supersedes_batch_id must not reference this batch")
    _sha256(input_manifest_hash, "input_manifest_hash")
    _sha256(result_hash, "result_hash")
    normalized_created_at_utc = _utc_datetime(
        created_at_utc, "created_at_utc"
    )
    normalized_activated_at_utc = (
        None
        if activated_at_utc is None
        else _utc_datetime(activated_at_utc, "activated_at_utc")
    )
    if normalized_status is ClassificationBatchStatus.BUILDING:
        if normalized_activated_at_utc is not None:
            raise ValueError("BUILDING batches must not have activated_at_utc")
    elif normalized_activated_at_utc is None:
        raise ValueError("ACTIVE and SUPERSEDED batches require activated_at_utc")
    return (
        market_scope,
        product_scope,
        classification_scheme,
        normalized_target_from,
        normalized_target_to,
        normalized_status,
        input_manifest_hash,
        result_hash,
        normalized_created_at_utc,
        supersedes_batch_id,
        normalized_activated_at_utc,
    )


@dataclass(frozen=True)
class ClassificationBatchCreate:
    market_scope: str
    product_scope: str
    classification_scheme: str
    target_from: date | str
    target_to: date | str
    input_manifest_hash: str
    result_hash: str
    created_at_utc: datetime
    supersedes_batch_id: int | None = None

    def __post_init__(self) -> None:
        normalized = _normalize_classification_batch_attributes(
            market_scope=self.market_scope,
            product_scope=self.product_scope,
            classification_scheme=self.classification_scheme,
            target_from=self.target_from,
            target_to=self.target_to,
            status=ClassificationBatchStatus.BUILDING,
            input_manifest_hash=self.input_manifest_hash,
            result_hash=self.result_hash,
            created_at_utc=self.created_at_utc,
            supersedes_batch_id=self.supersedes_batch_id,
            activated_at_utc=None,
        )
        for field_name, value in zip(
            (
                "market_scope",
                "product_scope",
                "classification_scheme",
                "target_from",
                "target_to",
                "input_manifest_hash",
                "result_hash",
                "created_at_utc",
                "supersedes_batch_id",
            ),
            normalized[:5] + normalized[6:10],
        ):
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True)
class ClassificationBatch:
    batch_id: int
    market_scope: str
    product_scope: str
    classification_scheme: str
    target_from: date | str
    target_to: date | str
    status: ClassificationBatchStatus | str
    input_manifest_hash: str
    result_hash: str
    created_at_utc: datetime
    supersedes_batch_id: int | None = None
    activated_at_utc: datetime | None = None

    def __post_init__(self) -> None:
        _positive_id(self.batch_id, "batch_id")
        normalized = _normalize_classification_batch_attributes(
            market_scope=self.market_scope,
            product_scope=self.product_scope,
            classification_scheme=self.classification_scheme,
            target_from=self.target_from,
            target_to=self.target_to,
            status=self.status,
            input_manifest_hash=self.input_manifest_hash,
            result_hash=self.result_hash,
            created_at_utc=self.created_at_utc,
            supersedes_batch_id=self.supersedes_batch_id,
            activated_at_utc=self.activated_at_utc,
            batch_id=self.batch_id,
        )
        for field_name, value in zip(
            (
                "market_scope",
                "product_scope",
                "classification_scheme",
                "target_from",
                "target_to",
                "status",
                "input_manifest_hash",
                "result_hash",
                "created_at_utc",
                "supersedes_batch_id",
                "activated_at_utc",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True)
class InstrumentClassificationCreate:
    batch_id: int
    instrument_id: int
    classification: InstrumentClassificationType | str
    valid_from: date | str
    valid_to: date | str | None = None

    def __post_init__(self) -> None:
        normalized = _normalize_instrument_classification_attributes(
            self.batch_id,
            self.instrument_id,
            self.classification,
            self.valid_from,
            self.valid_to,
        )
        for field_name, value in zip(
            (
                "batch_id",
                "instrument_id",
                "classification",
                "valid_from",
                "valid_to",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


def _normalize_instrument_classification_attributes(
    batch_id: int,
    instrument_id: int,
    classification: InstrumentClassificationType | str,
    valid_from: date | str,
    valid_to: date | str | None,
) -> tuple[int, int, InstrumentClassificationType, date, date | None]:
    _positive_id(batch_id, "batch_id")
    _positive_id(instrument_id, "instrument_id")
    normalized_classification = _enum_value(
        classification,
        InstrumentClassificationType,
        "classification",
    )
    normalized_valid_from = _date(valid_from, "valid_from")
    normalized_valid_to = _optional_date(valid_to, "valid_to")
    _validate_period(
        normalized_valid_from,
        normalized_valid_to,
        "classification validity period",
    )
    return (
        batch_id,
        instrument_id,
        normalized_classification,
        normalized_valid_from,
        normalized_valid_to,
    )


@dataclass(frozen=True)
class InstrumentClassification:
    classification_id: int
    batch_id: int
    instrument_id: int
    classification: InstrumentClassificationType | str
    valid_from: date | str
    valid_to: date | str | None = None

    def __post_init__(self) -> None:
        _positive_id(self.classification_id, "classification_id")
        normalized = _normalize_instrument_classification_attributes(
            self.batch_id,
            self.instrument_id,
            self.classification,
            self.valid_from,
            self.valid_to,
        )
        for field_name, value in zip(
            (
                "batch_id",
                "instrument_id",
                "classification",
                "valid_from",
                "valid_to",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


def _normalize_classification_evidence_attributes(
    batch_id: int,
    release_id: int,
    evidence_role: ClassificationEvidenceRole | str,
    evidence_from: date | str,
    evidence_to: date | str,
) -> tuple[int, int, ClassificationEvidenceRole, date, date]:
    _positive_id(batch_id, "batch_id")
    _positive_id(release_id, "release_id")
    normalized_role = _enum_value(
        evidence_role, ClassificationEvidenceRole, "evidence_role"
    )
    normalized_evidence_from = _date(evidence_from, "evidence_from")
    normalized_evidence_to = _date(evidence_to, "evidence_to")
    _validate_period(
        normalized_evidence_from,
        normalized_evidence_to,
        "evidence period",
    )
    return (
        batch_id,
        release_id,
        normalized_role,
        normalized_evidence_from,
        normalized_evidence_to,
    )


@dataclass(frozen=True)
class ClassificationEvidenceCreate:
    batch_id: int
    release_id: int
    evidence_role: ClassificationEvidenceRole | str
    evidence_from: date | str
    evidence_to: date | str

    def __post_init__(self) -> None:
        normalized = _normalize_classification_evidence_attributes(
            self.batch_id,
            self.release_id,
            self.evidence_role,
            self.evidence_from,
            self.evidence_to,
        )
        for field_name, value in zip(
            (
                "batch_id",
                "release_id",
                "evidence_role",
                "evidence_from",
                "evidence_to",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True)
class ClassificationEvidence:
    evidence_id: int
    batch_id: int
    release_id: int
    evidence_role: ClassificationEvidenceRole | str
    evidence_from: date | str
    evidence_to: date | str

    def __post_init__(self) -> None:
        _positive_id(self.evidence_id, "evidence_id")
        normalized = _normalize_classification_evidence_attributes(
            self.batch_id,
            self.release_id,
            self.evidence_role,
            self.evidence_from,
            self.evidence_to,
        )
        for field_name, value in zip(
            (
                "batch_id",
                "release_id",
                "evidence_role",
                "evidence_from",
                "evidence_to",
            ),
            normalized,
        ):
            object.__setattr__(self, field_name, value)
