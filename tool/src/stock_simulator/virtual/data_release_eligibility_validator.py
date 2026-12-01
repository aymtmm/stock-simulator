from dataclasses import dataclass
from datetime import date, datetime
from typing import Mapping, Sequence

from .models import (
    ClassificationBatch,
    ClassificationEvidence,
    ClassificationEvidenceRole,
    DataRelease,
    DataReleaseCompletenessStatus,
    DataReleaseDatasetKind,
    DataReleaseKind,
)


_DOMESTIC_COMMON_STOCK = "DOMESTIC_COMMON_STOCK"

_ROLE_DATASET_KINDS = {
    ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE:
        DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
    ClassificationEvidenceRole.TOPIX500_MEMBERSHIP:
        DataReleaseDatasetKind.TOPIX500_MEMBERSHIP,
}


@dataclass(frozen=True)
class _EligibleEvidenceReference:
    """Validator-produced evidence paired with validated Release periods."""

    evidence: ClassificationEvidence
    effective_from: date
    effective_to: date
    coverage_from: date
    coverage_to: date


@dataclass(frozen=True)
class DataReleaseEligibilityIssue:
    evidence_id: int
    release_id: int
    role: ClassificationEvidenceRole
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class DataReleaseEligibilityResult:
    """Release eligibility for the referenced evidence, not Batch readiness.

    `eligible_evidence` contains individually eligible references even when
    another reference makes the overall result invalid. Consumers must require
    `is_valid` before treating the set as ready for coverage validation.
    `is_valid` means the referenced Releases meet metadata eligibility; it
    does not guarantee that all required Evidence roles are present or that
    the Batch period is continuously covered. Final Batch eligibility also
    requires successful EvidenceCoverageValidator validation.
    """

    is_valid: bool
    batch_id: int
    market_scope: str
    product_scope: str
    target_from: date
    target_to: date
    batch_errors: tuple[str, ...]
    input_errors: tuple[str, ...]
    eligible_evidence: tuple[_EligibleEvidenceReference, ...]
    ineligible_evidence: tuple[DataReleaseEligibilityIssue, ...]


class DataReleaseEligibilityValidator:
    """Validate Release metadata and its applicability to a classification Batch.

    Passing this validator does not independently prove source-data completeness.
    In particular, equal record counts are not treated as proof; the
    VERIFIED_COMPLETE status is an existing attestation whose underlying
    verification is outside this validator's scope.
    """

    def validate(
        self,
        batch: ClassificationBatch,
        evidence_items: Sequence[ClassificationEvidence],
        releases: Mapping[int, DataRelease],
    ) -> DataReleaseEligibilityResult:
        batch_errors = self._batch_errors(batch)
        input_errors = (
            []
            if evidence_items
            else ["at least one evidence item is required"]
        )
        batch_period_valid = (
            self._is_date(batch.target_from)
            and self._is_date(batch.target_to)
            and batch.target_from < batch.target_to
        )

        release_error_cache: dict[int, tuple[str, ...]] = {}
        eligible: list[_EligibleEvidenceReference] = []
        ineligible: list[DataReleaseEligibilityIssue] = []

        ordered_evidence = sorted(
            evidence_items,
            key=lambda item: (
                item.evidence_role.value,
                item.release_id,
                item.evidence_from,
                item.evidence_to,
                item.evidence_id,
            ),
        )
        for evidence in ordered_evidence:
            release = releases.get(evidence.release_id)
            reasons: list[str] = []
            if evidence.batch_id != batch.batch_id:
                reasons.append("evidence belongs to a different batch")
            if release is None:
                reasons.append("referenced release was not provided")
            else:
                if release.release_id != evidence.release_id:
                    reasons.append("release mapping key does not match release_id")
                if evidence.release_id not in release_error_cache:
                    release_error_cache[evidence.release_id] = tuple(
                        self._release_errors(
                            batch, release, batch_period_valid
                        )
                    )
                reasons.extend(release_error_cache[evidence.release_id])
                expected_dataset_kind = _ROLE_DATASET_KINDS.get(
                    evidence.evidence_role
                )
                if expected_dataset_kind is None:
                    reasons.append("evidence role is not supported")
                elif release.dataset_kind is not expected_dataset_kind:
                    reasons.append(
                        "release dataset_kind does not match evidence role"
                    )

            reasons = sorted(set(reasons))
            if reasons:
                ineligible.append(
                    DataReleaseEligibilityIssue(
                        evidence_id=evidence.evidence_id,
                        release_id=evidence.release_id,
                        role=evidence.evidence_role,
                        reasons=tuple(reasons),
                    )
                )
            elif release is not None and batch_period_valid and not batch_errors:
                eligible.append(
                    _EligibleEvidenceReference(
                        evidence=evidence,
                        effective_from=release.effective_from,
                        effective_to=release.effective_to,
                        coverage_from=release.coverage_from,
                        coverage_to=release.coverage_to,
                    )
                )

        return DataReleaseEligibilityResult(
            is_valid=not batch_errors and not input_errors and not ineligible,
            batch_id=batch.batch_id,
            market_scope=batch.market_scope,
            product_scope=batch.product_scope,
            target_from=batch.target_from,
            target_to=batch.target_to,
            batch_errors=tuple(batch_errors),
            input_errors=tuple(input_errors),
            eligible_evidence=tuple(eligible),
            ineligible_evidence=tuple(ineligible),
        )

    @classmethod
    def _batch_errors(cls, batch: ClassificationBatch) -> list[str]:
        errors: list[str] = []
        if batch.product_scope != _DOMESTIC_COMMON_STOCK:
            errors.append(
                "batch product_scope must be DOMESTIC_COMMON_STOCK"
            )
        if not cls._is_date(batch.target_from):
            errors.append("batch target_from must be a date")
        if not cls._is_date(batch.target_to):
            errors.append("batch target_to must be a date")
        elif (
            cls._is_date(batch.target_from)
            and batch.target_to <= batch.target_from
        ):
            errors.append("batch target_to must be later than target_from")
        return errors

    @classmethod
    def _release_errors(
        cls,
        batch: ClassificationBatch,
        release: DataRelease,
        batch_period_valid: bool,
    ) -> list[str]:
        errors: list[str] = []
        if release.market_scope != batch.market_scope:
            errors.append("release market_scope does not match batch")
        if release.product_scope != batch.product_scope:
            errors.append("release product_scope does not match batch")
        if release.release_kind is not DataReleaseKind.COMPLETE_SNAPSHOT:
            errors.append("release_kind must be COMPLETE_SNAPSHOT")
        if (
            release.completeness_status
            is not DataReleaseCompletenessStatus.VERIFIED_COMPLETE
        ):
            errors.append(
                "completeness_status must be VERIFIED_COMPLETE"
            )

        periods = (
            ("effective", release.effective_from, release.effective_to),
            ("coverage", release.coverage_from, release.coverage_to),
        )
        for period_name, period_start, period_end in periods:
            if period_start is None:
                errors.append(f"release {period_name}_from is unknown")
            elif not cls._is_date(period_start):
                errors.append(f"release {period_name}_from must be a date")
            if period_end is None:
                errors.append(f"release {period_name}_to is unknown")
            elif not cls._is_date(period_end):
                errors.append(f"release {period_name}_to must be a date")

            if not cls._is_date(period_start) or not cls._is_date(period_end):
                continue
            if period_end <= period_start:
                errors.append(f"release {period_name} period is invalid")
                continue
            if batch_period_valid and max(
                period_start, batch.target_from
            ) >= min(period_end, batch.target_to):
                errors.append(
                    f"release {period_name} period does not overlap "
                    "batch target period"
                )
        if (
            release.record_count is not None
            and release.expected_record_count is not None
            and release.record_count != release.expected_record_count
        ):
            errors.append(
                "record_count does not match expected_record_count"
            )
        return errors

    @staticmethod
    def _is_date(value: object) -> bool:
        return isinstance(value, date) and not isinstance(value, datetime)
