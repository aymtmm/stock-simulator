from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone

import pytest

from stock_simulator.virtual.models import (
    ClassificationBatch,
    ClassificationBatchStatus,
    ClassificationEvidence,
    ClassificationEvidenceRole,
    DataRelease,
    DataReleaseCompletenessStatus,
    DataReleaseDatasetKind,
    DataReleaseKind,
    Instrument,
    InstrumentClassification,
    InstrumentClassificationType,
    InstrumentProductType,
    InstrumentSymbol,
)


UTC = timezone.utc
JST = timezone(timedelta(hours=9))
TIMESTAMP = datetime(2026, 11, 28, 12, 0, tzinfo=JST)
START = date(2026, 10, 1)
END = date(2026, 11, 1)


def make_release(**overrides):
    values = {
        "release_id": 1,
        "source": "JPX",
        "document_id": "release-1",
        "version": None,
        "official_url": "https://example.test/release",
        "published_on": None,
        "effective_from": None,
        "effective_to": None,
        "snapshot_as_of": None,
        "coverage_from": None,
        "coverage_to": None,
        "retrieved_at_utc": TIMESTAMP,
        "file_sha256": "a" * 64,
        "dataset_kind": DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": "DOMESTIC_COMMON_STOCK",
        "release_kind": DataReleaseKind.COMPLETE_SNAPSHOT,
        "completeness_status": DataReleaseCompletenessStatus.VERIFIED_COMPLETE,
        "verification_method": None,
        "record_count": None,
        "expected_record_count": None,
        "base_release_id": None,
        "supersedes_release_id": None,
    }
    values.update(overrides)
    return DataRelease(**values)


def make_instrument(**overrides):
    values = {
        "instrument_id": 1,
        "product_type": InstrumentProductType.DOMESTIC_COMMON_STOCK,
        "market_scope": "TSE_ALL_MARKETS",
        "active_from": None,
        "active_to": None,
        "registered_release_id": None,
        "created_at_utc": TIMESTAMP,
    }
    values.update(overrides)
    return Instrument(**values)


def make_symbol(**overrides):
    values = {
        "instrument_symbol_id": 1,
        "instrument_id": 1,
        "exchange": "TSE",
        "symbol": "7203",
        "valid_from": START,
        "valid_to": None,
        "source_release_id": None,
    }
    values.update(overrides)
    return InstrumentSymbol(**values)


def make_batch(**overrides):
    values = {
        "batch_id": 1,
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": "DOMESTIC_COMMON_STOCK",
        "classification_scheme": "TSE_TOPIX500_V1",
        "target_from": START,
        "target_to": END,
        "status": ClassificationBatchStatus.BUILDING,
        "supersedes_batch_id": None,
        "input_manifest_hash": "b" * 64,
        "result_hash": "c" * 64,
        "created_at_utc": TIMESTAMP,
        "activated_at_utc": None,
    }
    values.update(overrides)
    return ClassificationBatch(**values)


def make_classification(**overrides):
    values = {
        "classification_id": 1,
        "batch_id": 1,
        "instrument_id": 1,
        "classification": InstrumentClassificationType.TOPIX500,
        "valid_from": START,
        "valid_to": None,
    }
    values.update(overrides)
    return InstrumentClassification(**values)


def make_evidence(**overrides):
    values = {
        "evidence_id": 1,
        "batch_id": 1,
        "release_id": 1,
        "evidence_role": ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
        "evidence_from": START,
        "evidence_to": END,
    }
    values.update(overrides)
    return ClassificationEvidence(**values)


def test_six_instrument_classification_models_normalize_and_are_frozen():
    release = make_release(
        published_on="2024-02-29",
        effective_from="2026-10-01",
        effective_to="2026-11-01",
        snapshot_as_of="2026-10-01",
        coverage_from="2026-10-01",
        coverage_to="2026-11-01",
    )
    instrument = make_instrument(active_from="2026-10-01", active_to="2026-11-01")
    symbol = make_symbol(valid_from="2026-10-01", valid_to="2026-11-01")
    batch = make_batch(
        status="ACTIVE",
        activated_at_utc=TIMESTAMP,
    )
    classification = make_classification(valid_from="2026-10-01", valid_to=END)
    evidence = make_evidence(
        evidence_from="2026-10-01", evidence_to="2026-11-01"
    )

    assert release.published_on == date(2024, 2, 29)
    assert release.retrieved_at_utc == TIMESTAMP.astimezone(UTC)
    assert instrument.created_at_utc == TIMESTAMP.astimezone(UTC)
    assert symbol.valid_from == START
    assert batch.status is ClassificationBatchStatus.ACTIVE
    assert batch.activated_at_utc == TIMESTAMP.astimezone(UTC)
    assert classification.classification is InstrumentClassificationType.TOPIX500
    assert evidence.evidence_to == END

    for model, field_name in (
        (release, "source"),
        (instrument, "market_scope"),
        (symbol, "symbol"),
        (batch, "market_scope"),
        (classification, "batch_id"),
        (evidence, "batch_id"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(model, field_name, "changed")


@pytest.mark.parametrize(
    "model_type",
    [
        DataRelease,
        Instrument,
        InstrumentSymbol,
        ClassificationBatch,
        InstrumentClassification,
        ClassificationEvidence,
    ],
)
def test_model_required_fields_cannot_be_omitted(model_type):
    with pytest.raises(TypeError):
        model_type()


@pytest.mark.parametrize(
    "valid_date",
    ["2026-02-28", "2024-02-29"],
)
def test_date_model_accepts_valid_canonical_calendar_dates(valid_date):
    release = make_release(published_on=valid_date)

    assert release.published_on == date.fromisoformat(valid_date)
    assert release.published_on.isoformat() == valid_date


@pytest.mark.parametrize(
    "invalid_date",
    [
        "2026-02-29",
        "2026-02-30",
        "2026-13-01",
        "2026-1-01",
        "2026/02/28",
        "",
    ],
)
def test_date_model_rejects_invalid_or_noncanonical_dates(invalid_date):
    with pytest.raises(ValueError, match="published_on"):
        make_release(published_on=invalid_date)


def test_date_model_rejects_datetime_as_date_only_value():
    with pytest.raises(ValueError, match="date, not a datetime"):
        make_release(published_on=TIMESTAMP)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: make_release(
            effective_from=END, effective_to=START
        ),
        lambda: make_release(
            coverage_from=START, coverage_to=START
        ),
        lambda: make_instrument(active_from=END, active_to=START),
        lambda: make_symbol(valid_from=END, valid_to=START),
        lambda: make_batch(target_from=END, target_to=START),
        lambda: make_classification(valid_from=END, valid_to=END),
        lambda: make_evidence(evidence_from=END, evidence_to=START),
    ],
)
def test_models_reject_empty_or_reversed_periods(factory):
    with pytest.raises(ValueError, match="later than its start"):
        factory()


@pytest.mark.parametrize(
    ("factory", "field"),
    [
        (lambda value: make_release(dataset_kind=value), "dataset_kind"),
        (lambda value: make_release(release_kind=value), "release_kind"),
        (
            lambda value: make_release(completeness_status=value),
            "completeness_status",
        ),
        (lambda value: make_instrument(product_type=value), "product_type"),
        (lambda value: make_batch(status=value), "status"),
        (lambda value: make_classification(classification=value), "classification"),
        (lambda value: make_evidence(evidence_role=value), "evidence_role"),
    ],
)
def test_models_reject_values_outside_database_enums(factory, field):
    with pytest.raises(ValueError, match=field):
        factory("NOT_SUPPORTED")


@pytest.mark.parametrize(
    ("factory", "field", "value", "extra"),
    [
        (make_release, "dataset_kind", "TOPIX500_MEMBERSHIP", {}),
        (make_release, "release_kind", "DELTA", {}),
        (make_release, "completeness_status", "UNVERIFIED", {}),
        (make_release, "completeness_status", "INCOMPLETE", {}),
        (make_instrument, "product_type", "ETF", {}),
        (make_instrument, "product_type", "ETN", {}),
        (make_instrument, "product_type", "REIT", {}),
        (make_instrument, "product_type", "UNKNOWN", {}),
        (make_batch, "status", "SUPERSEDED", {"activated_at_utc": TIMESTAMP}),
        (make_classification, "classification", "OTHER_STOCK", {}),
        (
            make_evidence,
            "evidence_role",
            "TOPIX500_MEMBERSHIP",
            {},
        ),
    ],
)
def test_models_accept_all_remaining_database_enum_values(
    factory, field, value, extra
):
    model = factory(**{field: value, **extra})

    assert getattr(model, field).value == value


def test_each_model_accepts_none_for_every_nullable_field():
    release = make_release()
    assert all(
        getattr(release, field_name) is None
        for field_name in (
            "version",
            "published_on",
            "effective_from",
            "effective_to",
            "snapshot_as_of",
            "coverage_from",
            "coverage_to",
            "verification_method",
            "record_count",
            "expected_record_count",
            "base_release_id",
            "supersedes_release_id",
        )
    )
    instrument = make_instrument()
    assert instrument.active_from is None
    assert instrument.active_to is None
    assert instrument.registered_release_id is None
    symbol = make_symbol()
    assert symbol.valid_to is None
    assert symbol.source_release_id is None
    batch = make_batch()
    assert batch.supersedes_batch_id is None
    assert batch.activated_at_utc is None
    assert make_classification().valid_to is None


@pytest.mark.parametrize(
    ("factory", "field", "value", "extra"),
    [
        (make_release, "version", "v1", {}),
        (make_release, "published_on", "2026-10-01", {}),
        (make_release, "effective_from", "2026-10-01", {}),
        (make_release, "effective_to", "2026-11-01", {}),
        (make_release, "snapshot_as_of", "2026-10-01", {}),
        (make_release, "coverage_from", "2026-10-01", {}),
        (make_release, "coverage_to", "2026-11-01", {}),
        (make_release, "verification_method", "manual", {}),
        (make_release, "record_count", 0, {}),
        (make_release, "expected_record_count", 1, {}),
        (make_release, "base_release_id", 2, {}),
        (make_release, "supersedes_release_id", 2, {}),
        (make_instrument, "active_from", "2026-10-01", {}),
        (make_instrument, "active_to", "2026-11-01", {}),
        (make_instrument, "registered_release_id", 2, {}),
        (make_symbol, "valid_to", "2026-11-01", {}),
        (make_symbol, "source_release_id", 2, {}),
        (make_batch, "supersedes_batch_id", 2, {}),
        (
            make_batch,
            "activated_at_utc",
            TIMESTAMP,
            {"status": "ACTIVE"},
        ),
        (make_classification, "valid_to", "2026-11-01", {}),
    ],
)
def test_nullable_fields_accept_valid_values(factory, field, value, extra):
    model = factory(**{field: value, **extra})

    assert getattr(model, field) is not None


@pytest.mark.parametrize(
    ("factory", "field"),
    [
        (make_release, "release_id"),
        (make_release, "source"),
        (make_release, "document_id"),
        (make_release, "official_url"),
        (make_release, "retrieved_at_utc"),
        (make_release, "file_sha256"),
        (make_release, "dataset_kind"),
        (make_release, "market_scope"),
        (make_release, "product_scope"),
        (make_release, "release_kind"),
        (make_release, "completeness_status"),
        (make_instrument, "instrument_id"),
        (make_instrument, "product_type"),
        (make_instrument, "market_scope"),
        (make_instrument, "created_at_utc"),
        (make_symbol, "instrument_symbol_id"),
        (make_symbol, "instrument_id"),
        (make_symbol, "exchange"),
        (make_symbol, "symbol"),
        (make_symbol, "valid_from"),
        (make_batch, "batch_id"),
        (make_batch, "market_scope"),
        (make_batch, "product_scope"),
        (make_batch, "classification_scheme"),
        (make_batch, "target_from"),
        (make_batch, "target_to"),
        (make_batch, "status"),
        (make_batch, "input_manifest_hash"),
        (make_batch, "result_hash"),
        (make_batch, "created_at_utc"),
        (make_classification, "classification_id"),
        (make_classification, "batch_id"),
        (make_classification, "instrument_id"),
        (make_classification, "classification"),
        (make_classification, "valid_from"),
        (make_evidence, "evidence_id"),
        (make_evidence, "batch_id"),
        (make_evidence, "release_id"),
        (make_evidence, "evidence_role"),
        (make_evidence, "evidence_from"),
        (make_evidence, "evidence_to"),
    ],
)
def test_required_model_fields_reject_none(factory, field):
    with pytest.raises(ValueError):
        factory(**{field: None})


def test_models_validate_ids_required_text_hashes_counts_and_status_timestamps():
    with pytest.raises(ValueError, match="release_id"):
        make_release(release_id=0)
    with pytest.raises(ValueError, match="source"):
        make_release(source=" ")
    with pytest.raises(ValueError, match="file_sha256"):
        make_release(file_sha256="A" * 64)
    with pytest.raises(ValueError, match="record_count"):
        make_release(record_count=-1)
    with pytest.raises(ValueError, match="base_release_id"):
        make_release(base_release_id=True)
    with pytest.raises(ValueError, match="base_release_id"):
        make_release(base_release_id=1)
    with pytest.raises(ValueError, match="supersedes_batch_id"):
        make_batch(batch_id=4, supersedes_batch_id=4)
    with pytest.raises(ValueError, match="BUILDING"):
        make_batch(activated_at_utc=TIMESTAMP)
    with pytest.raises(ValueError, match="require activated_at_utc"):
        make_batch(status="ACTIVE")
    with pytest.raises(ValueError, match="timezone"):
        make_instrument(created_at_utc=datetime(2026, 11, 28))
