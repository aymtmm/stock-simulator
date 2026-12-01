from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from stock_simulator.virtual.evidence_coverage_validator import (
    EvidenceCoverageInterval,
    EvidenceCoverageOverlap,
    EvidenceCoverageValidator,
)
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
GAP_START = date(2026, 10, 16)
END = date(2026, 11, 1)
TIMESTAMP = datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)
BATCH_ID = 7


def make_batch(**overrides):
    values = {
        "batch_id": BATCH_ID,
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": "DOMESTIC_COMMON_STOCK",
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


def make_release(
    release_id,
    role,
    *,
    effective_from=START,
    effective_to=END,
    coverage_from=START,
    coverage_to=END,
    release_kind=DataReleaseKind.COMPLETE_SNAPSHOT,
    completeness_status=DataReleaseCompletenessStatus.VERIFIED_COMPLETE,
):
    dataset_kind = (
        DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE
        if role is ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        else DataReleaseDatasetKind.TOPIX500_MEMBERSHIP
    )
    return DataRelease(
        release_id=release_id,
        source="test",
        document_id=f"release-{release_id}",
        official_url="https://example.test/release",
        retrieved_at_utc=TIMESTAMP,
        file_sha256=f"{release_id:064x}",
        dataset_kind=dataset_kind,
        market_scope="TSE_ALL_MARKETS",
        product_scope="DOMESTIC_COMMON_STOCK",
        release_kind=release_kind,
        completeness_status=completeness_status,
        effective_from=effective_from,
        effective_to=effective_to,
        coverage_from=coverage_from,
        coverage_to=coverage_to,
        verification_method="test",
        record_count=1,
        expected_record_count=1,
    )


def make_evidence(
    evidence_id,
    release_id,
    role,
    *,
    batch_id=BATCH_ID,
    evidence_from=START,
    evidence_to=END,
):
    return ClassificationEvidence(
        evidence_id=evidence_id,
        batch_id=batch_id,
        release_id=release_id,
        evidence_role=role,
        evidence_from=evidence_from,
        evidence_to=evidence_to,
    )


def make_full_inputs():
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        2: make_release(
            2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    }
    evidence = [
        make_evidence(
            11, 1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        make_evidence(
            12, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    ]
    return releases, evidence


def role_result(result, role):
    return next(item for item in result.role_results if item.role is role)


def validate_coverage(batch, evidence, releases):
    eligibility = DataReleaseEligibilityValidator().validate(
        batch, evidence, releases
    )
    assert eligibility.is_valid
    return EvidenceCoverageValidator().validate(batch, eligibility)


def test_one_evidence_per_role_covers_the_entire_batch():
    releases, evidence = make_full_inputs()

    result = validate_coverage(make_batch(), evidence, releases)

    assert result.is_valid
    assert all(item.is_valid for item in result.role_results)
    assert all(not item.missing_intervals for item in result.role_results)


def test_adjacent_evidence_intervals_cover_the_entire_batch():
    releases = {}
    evidence = []
    for role_index, role in enumerate(
        (
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        )
    ):
        for segment_index, (start, end) in enumerate(((START, MID), (MID, END))):
            release_id = role_index * 10 + segment_index + 1
            evidence_id = role_index * 10 + segment_index + 11
            releases[release_id] = make_release(
                release_id,
                role,
                effective_from=start,
                effective_to=end,
                coverage_from=start,
                coverage_to=end,
            )
            evidence.append(
                make_evidence(
                    evidence_id,
                    release_id,
                    role,
                    evidence_from=start,
                    evidence_to=end,
                )
            )

    result = validate_coverage(make_batch(), evidence, releases)

    assert result.is_valid
    assert all(item.is_valid for item in result.role_results)


@pytest.mark.parametrize(
    ("evidence_from", "evidence_to", "expected_gap"),
    [
        (
            date(2026, 10, 2),
            END,
            EvidenceCoverageInterval(START, date(2026, 10, 2)),
        ),
        (
            START,
            date(2026, 10, 31),
            EvidenceCoverageInterval(date(2026, 10, 31), END),
        ),
    ],
)
def test_reports_missing_start_or_end_boundary(
    evidence_from, evidence_to, expected_gap
):
    releases = {}
    evidence = []
    for index, role in enumerate(
        (
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        ),
        start=1,
    ):
        releases[index] = make_release(
            index,
            role,
            effective_from=evidence_from,
            effective_to=evidence_to,
            coverage_from=evidence_from,
            coverage_to=evidence_to,
        )
        evidence.append(
            make_evidence(
                index + 10,
                index,
                role,
                evidence_from=evidence_from,
                evidence_to=evidence_to,
            )
        )

    result = validate_coverage(make_batch(), evidence, releases)

    assert not result.is_valid
    for role in (
        ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
        ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
    ):
        assert role_result(result, role).missing_intervals == (expected_gap,)


def test_reports_a_middle_gap_between_evidence_intervals():
    releases = {}
    evidence = []
    for role_index, role in enumerate(
        (
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        )
    ):
        for segment_index, (start, end) in enumerate(
            ((START, MID), (GAP_START, END))
        ):
            release_id = role_index * 10 + segment_index + 1
            evidence_id = role_index * 10 + segment_index + 11
            releases[release_id] = make_release(
                release_id,
                role,
                effective_from=start,
                effective_to=end,
                coverage_from=start,
                coverage_to=end,
            )
            evidence.append(
                make_evidence(
                    evidence_id,
                    release_id,
                    role,
                    evidence_from=start,
                    evidence_to=end,
                )
            )

    result = validate_coverage(make_batch(), evidence, releases)

    expected_gap = EvidenceCoverageInterval(MID, GAP_START)
    assert not result.is_valid
    assert all(
        role_result(result, role).missing_intervals == (expected_gap,)
        for role in (
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        )
    )


def test_overlapping_releases_in_the_same_role_are_reported():
    overlap_end = date(2026, 10, 20)
    releases = {
        1: make_release(
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            effective_to=overlap_end,
            coverage_to=overlap_end,
        ),
        2: make_release(
            2,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            effective_from=MID,
            coverage_from=MID,
        ),
        3: make_release(
            3, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    }
    evidence = [
        make_evidence(
            11,
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            evidence_to=overlap_end,
        ),
        make_evidence(
            12,
            2,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            evidence_from=MID,
        ),
        make_evidence(
            13, 3, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    ]

    result = validate_coverage(make_batch(), evidence, releases)

    universe_result = role_result(
        result, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    )
    assert not result.is_valid
    assert universe_result.overlapping_intervals == (
        EvidenceCoverageOverlap(
            interval=EvidenceCoverageInterval(MID, overlap_end),
            release_ids=(1, 2),
            evidence_ids=(11, 12),
        ),
    )


def test_overlapping_periods_in_different_roles_are_independent():
    releases, evidence = make_full_inputs()

    result = validate_coverage(make_batch(), evidence, releases)

    assert result.is_valid
    assert all(
        not item.overlapping_intervals for item in result.role_results
    )


def test_overlapping_evidence_for_the_same_release_is_not_ambiguous():
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        2: make_release(
            2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    }
    evidence = [
        make_evidence(
            11,
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            evidence_to=date(2026, 10, 20),
        ),
        make_evidence(
            12,
            1,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            evidence_from=MID,
        ),
        make_evidence(
            13, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    ]

    result = validate_coverage(make_batch(), evidence, releases)

    assert result.is_valid
    assert not role_result(
        result, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    ).overlapping_intervals


def test_adjacent_evidence_for_the_same_release_covers_continuously():
    role = ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    releases = {
        1: make_release(1, role),
        2: make_release(
            2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    }
    evidence = [
        make_evidence(11, 1, role, evidence_to=MID),
        make_evidence(12, 1, role, evidence_from=MID),
        make_evidence(
            13, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
    ]

    result = validate_coverage(make_batch(), evidence, releases)

    assert result.is_valid
    assert not role_result(result, role).missing_intervals


def test_role_mismatch_on_one_release_reference_does_not_mix_diagnostics():
    common_role = ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    topix_role = ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
    evidence = [
        make_evidence(11, 1, common_role),
        make_evidence(12, 1, topix_role),
        make_evidence(13, 2, topix_role),
    ]
    releases = {
        1: make_release(1, common_role),
        2: make_release(2, topix_role),
    }
    eligibility = DataReleaseEligibilityValidator().validate(
        make_batch(), evidence, releases
    )

    assert not eligibility.is_valid
    assert [
        (issue.evidence_id, issue.role, issue.reasons)
        for issue in eligibility.ineligible_evidence
    ] == [
        (
            12,
            topix_role,
            ("release dataset_kind does not match evidence role",),
        )
    ]
    assert [
        item.evidence.evidence_id for item in eligibility.eligible_evidence
    ] == [11, 13]
    result = EvidenceCoverageValidator().validate(make_batch(), eligibility)
    assert not result.is_valid
    assert not role_result(result, common_role).ineligible_evidence
    assert [
        item.evidence_id
        for item in role_result(result, topix_role).ineligible_evidence
    ] == [12]


def test_coverage_rejects_classification_evidence_and_other_input_types():
    batch = make_batch()
    releases, evidence = make_full_inputs()
    eligibility = DataReleaseEligibilityValidator().validate(
        batch, evidence, releases
    )
    validator = EvidenceCoverageValidator()

    with pytest.raises(
        TypeError, match="eligibility must be a DataReleaseEligibilityResult"
    ):
        validator.validate(batch, evidence[0])
    with pytest.raises(
        TypeError, match="eligibility must be a DataReleaseEligibilityResult"
    ):
        validator.validate(batch, list(eligibility.eligible_evidence))


def test_coverage_rejects_an_ineligible_result_even_if_valid_refs_cover_all():
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        2: make_release(
            2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
        3: make_release(
            3,
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            release_kind=DataReleaseKind.DELTA,
        ),
    }
    evidence = [
        make_evidence(
            11, 1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
        make_evidence(
            12, 2, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
        ),
        make_evidence(
            13, 3, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        ),
    ]
    eligibility = DataReleaseEligibilityValidator().validate(
        make_batch(), evidence, releases
    )

    assert not eligibility.is_valid
    assert len(eligibility.eligible_evidence) == 2
    with pytest.raises(
        TypeError, match="eligibility must be a DataReleaseEligibilityResult"
    ):
        EvidenceCoverageValidator().validate(
            make_batch(), eligibility.eligible_evidence
        )

    result = EvidenceCoverageValidator().validate(make_batch(), eligibility)

    assert not result.is_valid
    assert result.eligibility_error is not None
    assert not role_result(
        result, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    ).missing_intervals

    falsely_valid_result = replace(eligibility, is_valid=True)
    rejected_result = EvidenceCoverageValidator().validate(
        make_batch(), falsely_valid_result
    )
    assert not rejected_result.is_valid
    assert rejected_result.eligibility_error == (
        "data release eligibility failed: ineligible evidence is present"
    )


def test_empty_evidence_is_rejected_by_both_validators():
    batch = make_batch()
    eligibility = DataReleaseEligibilityValidator().validate(
        batch, (), {}
    )

    assert not eligibility.is_valid
    assert eligibility.input_errors == (
        "at least one evidence item is required",
    )
    result = EvidenceCoverageValidator().validate(batch, eligibility)

    assert not result.is_valid
    assert result.eligibility_error is not None
    assert all(
        not role.is_valid
        for role in result.role_results
    )
    assert all(
        role.missing_intervals == ()
        for role in result.role_results
    )


def test_eligibility_result_cannot_be_reused_for_another_batch():
    batch = make_batch()
    releases, evidence = make_full_inputs()
    eligibility = DataReleaseEligibilityValidator().validate(
        batch, evidence, releases
    )

    result = EvidenceCoverageValidator().validate(
        make_batch(batch_id=batch.batch_id + 1), eligibility
    )

    assert not result.is_valid
    assert result.eligibility_error == (
        "eligibility result belongs to a different batch"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("market_scope", "TSE_GROWTH"),
        ("product_scope", "ETF"),
        ("target_from", date(2026, 10, 2)),
        ("target_to", date(2026, 10, 31)),
    ],
)
def test_eligibility_result_cannot_be_reused_with_different_batch_conditions(
    field, value
):
    batch = make_batch()
    releases, evidence = make_full_inputs()
    eligibility = DataReleaseEligibilityValidator().validate(
        batch, evidence, releases
    )
    changed_batch = make_batch(**{field: value})

    result = EvidenceCoverageValidator().validate(changed_batch, eligibility)

    assert not result.is_valid
    assert result.eligibility_error == (
        "eligibility result batch conditions do not match: " + field
    )


def test_a_missing_role_fails_the_whole_result():
    releases = {
        1: make_release(
            1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        )
    }
    evidence = [
        make_evidence(
            11, 1, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
        )
    ]

    result = validate_coverage(make_batch(), evidence, releases)

    topix_result = role_result(
        result, ClassificationEvidenceRole.TOPIX500_MEMBERSHIP
    )
    assert not result.is_valid
    assert topix_result.missing_intervals == (
        EvidenceCoverageInterval(START, END),
    )


def test_effective_period_limits_the_usable_coverage():
    releases, evidence = make_full_inputs()
    releases[1] = replace(
        releases[1],
        effective_from=MID,
    )

    result = validate_coverage(make_batch(), evidence, releases)

    universe_result = role_result(
        result, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    )
    assert universe_result.missing_intervals == (
        EvidenceCoverageInterval(START, MID),
    )


def test_coverage_period_limits_the_usable_coverage():
    releases, evidence = make_full_inputs()
    releases[1] = replace(
        releases[1],
        coverage_to=MID,
    )

    result = validate_coverage(make_batch(), evidence, releases)

    universe_result = role_result(
        result, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    )
    assert universe_result.missing_intervals == (
        EvidenceCoverageInterval(MID, END),
    )


def test_batch_with_reversed_period_is_rejected():
    invalid_batch = object.__new__(ClassificationBatch)
    object.__setattr__(invalid_batch, "batch_id", BATCH_ID)
    object.__setattr__(invalid_batch, "market_scope", "TSE_ALL_MARKETS")
    object.__setattr__(invalid_batch, "product_scope", "DOMESTIC_COMMON_STOCK")
    object.__setattr__(invalid_batch, "target_from", END)
    object.__setattr__(invalid_batch, "target_to", START)

    eligibility = DataReleaseEligibilityValidator().validate(
        invalid_batch, (), {}
    )
    result = EvidenceCoverageValidator().validate(
        invalid_batch, eligibility
    )

    assert not result.is_valid
    assert result.eligibility_error == (
        "data release eligibility failed: "
        "batch target_to must be later than target_from; "
        "at least one evidence item is required"
    )


def test_no_intersection_is_reported_as_ineligible():
    releases, evidence = make_full_inputs()
    releases[1] = replace(
        releases[1],
        effective_from=MID,
        coverage_to=MID,
    )

    result = validate_coverage(make_batch(), evidence, releases)

    universe_result = role_result(
        result, ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE
    )
    assert not result.is_valid
    assert universe_result.ineligible_evidence[0].reasons == (
        "evidence and release periods have no common coverage",
    )


def test_input_order_does_not_change_results():
    releases = {}
    evidence = []
    for role_index, role in enumerate(
        (
            ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
            ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
        )
    ):
        for segment_index, (start, end) in enumerate(((START, MID), (MID, END))):
            release_id = role_index * 10 + segment_index + 1
            evidence_id = role_index * 10 + segment_index + 11
            releases[release_id] = make_release(
                release_id,
                role,
                effective_from=start,
                effective_to=end,
                coverage_from=start,
                coverage_to=end,
            )
            evidence.append(
                make_evidence(
                    evidence_id,
                    release_id,
                    role,
                    evidence_from=start,
                    evidence_to=end,
                )
            )

    expected = validate_coverage(make_batch(), evidence, releases)
    reversed_result = validate_coverage(
        make_batch(), list(reversed(evidence)),
        dict(reversed(list(releases.items()))),
    )

    assert reversed_result == expected


def test_validation_does_not_modify_inputs():
    releases, evidence = make_full_inputs()
    original_releases = releases.copy()
    original_evidence = evidence.copy()

    validate_coverage(make_batch(), evidence, releases)

    assert releases == original_releases
    assert evidence == original_evidence


