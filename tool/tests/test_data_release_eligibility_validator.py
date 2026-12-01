from datetime import date, datetime, timezone

import pytest

from stock_simulator.virtual.data_release_eligibility_validator import (
    DataReleaseEligibilityValidator,
)
from stock_simulator.virtual.models import (
    ClassificationBatch,
    ClassificationBatchStatus,
    ClassificationEvidence,
    ClassificationEvidenceRole,
    DataRelease,
    DataReleaseCompletenessStatus,
    DataReleaseDatasetKind,
    DataReleaseKind,
)


START = date(2026, 10, 1)
MID = date(2026, 10, 15)
END = date(2026, 11, 1)
AFTER_END = date(2026, 12, 1)
TIMESTAMP = datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)
DOMESTIC_COMMON_STOCK = "DOMESTIC_COMMON_STOCK"


def make_batch(**overrides):
    values = {
        "batch_id": 7,
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": DOMESTIC_COMMON_STOCK,
        "classification_scheme": "TSE_TOPIX500_V1",
        "target_from": START,
        "target_to": END,
        "status": ClassificationBatchStatus.BUILDING,
        "input_manifest_hash": "b" * 64,
        "result_hash": "c" * 64,
        "created_at_utc": TIMESTAMP,
        "supersedes_batch_id": None,
        "activated_at_utc": None,
    }
    values.update(overrides)
    return ClassificationBatch(**values)


def dataset_for(role):
    return (
        DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE
        if role is ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        else DataReleaseDatasetKind.TOPIX500_MEMBERSHIP
    )


def make_release(release_id, role, **overrides):
    values = {
        "release_id": release_id,
        "source": "test",
        "document_id": f"release-{release_id}",
        "official_url": "https://example.test/release",
        "retrieved_at_utc": TIMESTAMP,
        "file_sha256": f"{release_id:064x}",
        "dataset_kind": dataset_for(role),
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": DOMESTIC_COMMON_STOCK,
        "release_kind": DataReleaseKind.COMPLETE_SNAPSHOT,
        "completeness_status": (
            DataReleaseCompletenessStatus.VERIFIED_COMPLETE
        ),
        "effective_from": START,
        "effective_to": END,
        "coverage_from": START,
        "coverage_to": END,
        "verification_method": None,
        "record_count": None,
        "expected_record_count": None,
    }
    values.update(overrides)
    return DataRelease(**values)


def make_evidence(evidence_id, release_id, role, **overrides):
    values = {
        "evidence_id": evidence_id,
        "batch_id": 7,
        "release_id": release_id,
        "evidence_role": role,
        "evidence_from": START,
        "evidence_to": END,
    }
    values.update(overrides)
    return ClassificationEvidence(**values)


def validate(batch=None, evidence=None, releases=None):
    if evidence is None:
        evidence = [
            make_evidence(
                11, 1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
            ),
            make_evidence(
                12, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
            ),
        ]
    if releases is None:
        releases = {
            1: make_release(
                1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
            ),
            2: make_release(
                2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
            ),
        }
    return DataReleaseEligibilityValidator().validate(
        batch or make_batch(), evidence, releases
    )


def test_complete_verified_snapshot_is_eligible():
    result = validate()

    assert result.is_valid
    assert not result.batch_errors
    assert not result.ineligible_evidence
    assert len(result.eligible_evidence) == 2


def test_delta_release_is_ineligible():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            release_kind=DataReleaseKind.DELTA,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert "release_kind must be COMPLETE_SNAPSHOT" in (
        result.ineligible_evidence[0].reasons
    )


@pytest.mark.parametrize(
    "status",
    [
        DataReleaseCompletenessStatus.UNVERIFIED,
        DataReleaseCompletenessStatus.INCOMPLETE,
    ],
)
def test_nonverified_release_is_ineligible(status):
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            completeness_status=status,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert result.ineligible_evidence[0].reasons == (
        "completeness_status must be VERIFIED_COMPLETE",
    )


def test_market_scope_must_match_batch():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            market_scope="TSE_GROWTH",
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert "release market_scope does not match batch" in (
        result.ineligible_evidence[0].reasons
    )


def test_release_product_scope_must_match_batch():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            product_scope="ETF",
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert "release product_scope does not match batch" in (
        result.ineligible_evidence[0].reasons
    )


def test_batch_must_be_for_domestic_common_stock():
    result = validate(batch=make_batch(product_scope="ETF"))

    assert not result.is_valid
    assert result.batch_errors == (
        "batch product_scope must be DOMESTIC_COMMON_STOCK",
    )
    assert not result.eligible_evidence


def test_dataset_kind_must_match_evidence_role():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            dataset_kind=DataReleaseDatasetKind.TOPIX500_MEMBERSHIP,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    issue = result.ineligible_evidence[0]
    assert issue.reasons == (
        "release dataset_kind does not match evidence role",
    )


@pytest.mark.parametrize(
    "field",
    [
        "effective_from",
        "effective_to",
        "coverage_from",
        "coverage_to",
    ],
)
def test_null_release_period_boundary_is_ineligible(field):
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            **{field: None},
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert len(result.ineligible_evidence) == 1
    assert any(
        "is unknown" in reason
        for reason in result.ineligible_evidence[0].reasons
    )


def test_snapshot_as_of_does_not_replace_a_missing_period_boundary():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            effective_to=None,
            snapshot_as_of=START,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert "release effective_to is unknown" in (
        result.ineligible_evidence[0].reasons
    )


def test_invalid_release_period_is_ineligible():
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }
    object.__setattr__(releases[1], "effective_to", START)

    result = validate(releases=releases)

    assert not result.is_valid
    assert "release effective period is invalid" in (
        result.ineligible_evidence[0].reasons
    )


@pytest.mark.parametrize(
    ("field", "from_value", "to_value"),
    [
        ("effective", END, AFTER_END),
        ("coverage", END, AFTER_END),
    ],
)
def test_release_period_must_overlap_batch(field, from_value, to_value):
    overrides = {
        f"{field}_from": from_value,
        f"{field}_to": to_value,
    }
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE, **overrides
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert f"release {field} period does not overlap batch target period" in (
        result.ineligible_evidence[0].reasons
    )


@pytest.mark.parametrize(
    ("field", "from_value", "to_value"),
    [
        ("effective", date(2026, 9, 1), START),
        ("coverage", date(2026, 9, 1), START),
    ],
)
def test_release_period_touching_batch_start_is_not_eligible(
    field, from_value, to_value
):
    overrides = {
        f"{field}_from": from_value,
        f"{field}_to": to_value,
    }
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE, **overrides
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert f"release {field} period does not overlap batch target period" in (
        result.ineligible_evidence[0].reasons
    )


@pytest.mark.parametrize(
    ("field", "from_value", "to_value"),
    [
        ("effective", date(2026, 10, 31), END),
        ("coverage", date(2026, 10, 31), END),
    ],
)
def test_one_day_release_period_overlap_is_eligible(field, from_value, to_value):
    overrides = {
        f"{field}_from": from_value,
        f"{field}_to": to_value,
    }
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE, **overrides
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert result.is_valid
    assert len(result.eligible_evidence) == 2


def test_both_release_periods_may_partially_overlap_batch():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            effective_from=START,
            effective_to=date(2026, 10, 20),
            coverage_from=date(2026, 10, 10),
            coverage_to=END,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert result.is_valid
    assert len(result.eligible_evidence) == 2


def test_different_record_counts_are_ineligible():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            record_count=499,
            expected_record_count=500,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert "record_count does not match expected_record_count" in (
        result.ineligible_evidence[0].reasons
    )


def test_equal_record_counts_are_not_treated_as_completeness_proof():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            record_count=500,
            expected_record_count=500,
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)

    assert result.is_valid
    assert "does not independently prove source-data completeness" in (
        DataReleaseEligibilityValidator.__doc__
    )


def test_same_release_is_eligible_for_multiple_evidence_items():
    role = ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    release = make_release(1, role)
    evidence = [
        make_evidence(11, 1, role, evidence_to=MID),
        make_evidence(12, 1, role, evidence_from=MID),
        make_evidence(
            13, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    ]

    result = validate(
        evidence=evidence,
        releases={
            1: release,
            2: make_release(
                2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
            ),
        },
    )

    assert result.is_valid
    assert [item.evidence.evidence_id for item in result.eligible_evidence] == [
        11,
        12,
        13,
    ]


def test_ineligible_reason_identifies_release_evidence_and_role():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            product_scope="ETF",
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }

    result = validate(releases=releases)
    issue = result.ineligible_evidence[0]

    assert (
        issue.release_id,
        issue.evidence_id,
        issue.role,
    ) == (
        1,
        11,
        ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
    )


def test_multiple_ineligible_releases_are_all_reported():
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            market_scope="TSE_GROWTH",
        ),
        2: make_release(
            2,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
            product_scope="ETF",
        ),
    }

    result = validate(releases=releases)

    assert not result.is_valid
    assert [
        (issue.release_id, issue.evidence_id)
        for issue in result.ineligible_evidence
    ] == [(1, 11), (2, 12)]


def test_missing_release_and_wrong_batch_are_reported():
    evidence = [
        make_evidence(
            11,
            90,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
        ),
        make_evidence(
            12,
            2,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
            batch_id=8,
        ),
    ]
    releases = {
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP)
    }

    result = validate(evidence=evidence, releases=releases)

    assert not result.is_valid
    assert [
        (issue.evidence_id, issue.release_id)
        for issue in result.ineligible_evidence
    ] == [(11, 90), (12, 2)]


def test_validation_does_not_modify_input_models_or_collections():
    evidence = [
        make_evidence(
            11, 1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        make_evidence(
            12, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    ]
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
    }
    original_evidence = evidence.copy()
    original_releases = releases.copy()

    validate(evidence=evidence, releases=releases)

    assert evidence == original_evidence
    assert releases == original_releases


def test_input_order_does_not_change_results():
    evidence = [
        make_evidence(
            12, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
        make_evidence(
            11, 1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
    ]
    releases = {
        2: make_release(2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP),
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
    }
    validator = DataReleaseEligibilityValidator()

    result = validator.validate(make_batch(), evidence, releases)
    reversed_result = validator.validate(
        make_batch(),
        list(reversed(evidence)),
        dict(reversed(list(releases.items()))),
    )

    assert reversed_result == result
