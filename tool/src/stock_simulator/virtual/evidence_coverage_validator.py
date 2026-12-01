from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence

from .models import (
    ClassificationBatch,
    ClassificationEvidenceRole,
)
from .data_release_eligibility_validator import (
    DataReleaseEligibilityResult,
    _EligibleEvidenceReference,
)

_REQUIRED_ROLES = (
    ClassificationEvidenceRole.COMMON_STOCK_UNIVERSE,
    ClassificationEvidenceRole.TOPIX500_MEMBERSHIP,
)


@dataclass(frozen=True, order=True)
class EvidenceCoverageInterval:
    start: date
    end: date


@dataclass(frozen=True)
class EvidenceCoverageOverlap:
    interval: EvidenceCoverageInterval
    release_ids: tuple[int, ...]
    evidence_ids: tuple[int, ...]


@dataclass(frozen=True)
class IneligibleEvidence:
    evidence_id: int
    release_id: int
    role: ClassificationEvidenceRole
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class EvidenceRoleCoverageResult:
    role: ClassificationEvidenceRole
    is_valid: bool
    missing_intervals: tuple[EvidenceCoverageInterval, ...]
    overlapping_intervals: tuple[EvidenceCoverageOverlap, ...]
    ineligible_evidence: tuple[IneligibleEvidence, ...]


@dataclass(frozen=True)
class EvidenceCoverageResult:
    """Evidence-period result; `is_valid` means coverage checks passed only.

    Coverage is skipped unless the complete, valid result from
    DataReleaseEligibilityValidator is supplied. This result does not guarantee
    source-data completeness, symbol resolution, or classification-set
    consistency.
    """

    is_valid: bool
    batch_period_error: str | None
    role_results: tuple[EvidenceRoleCoverageResult, ...]
    eligibility_error: str | None = None


@dataclass(frozen=True)
class _UsableEvidenceInterval:
    evidence_id: int
    release_id: int
    interval: EvidenceCoverageInterval


class EvidenceCoverageValidator:
    """Validate Evidence period coverage from a valid eligibility result.

    Release kind, completeness status, dataset kind, and Release period
    eligibility are validated by DataReleaseEligibilityValidator. This
    validator requires its complete result and refuses invalid or
    cross-Batch results before computing Evidence/Release/Batch intersections,
    role coverage, gaps, and ambiguous overlaps.
    """

    def validate(
        self,
        batch: ClassificationBatch,
        eligibility: DataReleaseEligibilityResult,
    ) -> EvidenceCoverageResult:
        if not isinstance(eligibility, DataReleaseEligibilityResult):
            raise TypeError(
                "eligibility must be a DataReleaseEligibilityResult"
            )

        eligibility_error = self._eligibility_error(batch, eligibility)
        if eligibility_error is not None:
            return self._failed_eligibility_result(
                eligibility, eligibility_error
            )

        batch_period_error = self._batch_period_error(batch)
        if batch_period_error is not None:
            return EvidenceCoverageResult(
                is_valid=False,
                batch_period_error=batch_period_error,
                role_results=tuple(
                    EvidenceRoleCoverageResult(
                        role=role,
                        is_valid=False,
                        missing_intervals=(),
                        overlapping_intervals=(),
                        ineligible_evidence=(),
                    )
                    for role in _REQUIRED_ROLES
                ),
            )

        role_results = tuple(
            self._validate_role(batch, role, eligibility.eligible_evidence)
            for role in _REQUIRED_ROLES
        )
        return EvidenceCoverageResult(
            is_valid=all(result.is_valid for result in role_results),
            batch_period_error=None,
            role_results=role_results,
        )

    @staticmethod
    def _eligibility_error(
        batch: ClassificationBatch,
        eligibility: DataReleaseEligibilityResult,
    ) -> str | None:
        if eligibility.batch_id != batch.batch_id:
            return "eligibility result belongs to a different batch"
        if (
            not eligibility.is_valid
            or eligibility.batch_errors
            or eligibility.input_errors
            or eligibility.ineligible_evidence
        ):
            reasons = (
                *eligibility.batch_errors,
                *eligibility.input_errors,
            )
            reason_text = "; ".join(reasons)
            if not reason_text and eligibility.ineligible_evidence:
                reason_text = "ineligible evidence is present"
            if not reason_text:
                reason_text = "eligibility result is invalid"
            return f"data release eligibility failed: {reason_text}"

        mismatched_conditions = tuple(
            field_name
            for field_name in (
                "market_scope",
                "product_scope",
                "target_from",
                "target_to",
            )
            if getattr(eligibility, field_name) != getattr(batch, field_name)
        )
        if mismatched_conditions:
            return (
                "eligibility result batch conditions do not match: "
                + ", ".join(mismatched_conditions)
            )
        return None

    @staticmethod
    def _failed_eligibility_result(
        eligibility: DataReleaseEligibilityResult,
        eligibility_error: str,
    ) -> EvidenceCoverageResult:
        role_results = tuple(
            EvidenceRoleCoverageResult(
                role=role,
                is_valid=False,
                missing_intervals=(),
                overlapping_intervals=(),
                ineligible_evidence=tuple(
                    IneligibleEvidence(
                        evidence_id=issue.evidence_id,
                        release_id=issue.release_id,
                        role=issue.role,
                        reasons=issue.reasons,
                    )
                    for issue in eligibility.ineligible_evidence
                    if issue.role is role
                ),
            )
            for role in _REQUIRED_ROLES
        )
        return EvidenceCoverageResult(
            is_valid=False,
            batch_period_error=None,
            role_results=role_results,
            eligibility_error=eligibility_error,
        )

    @staticmethod
    def _batch_period_error(batch: ClassificationBatch) -> str | None:
        target_from = batch.target_from
        target_to = batch.target_to
        if not EvidenceCoverageValidator._is_date(target_from):
            return "batch target_from must be a date"
        if not EvidenceCoverageValidator._is_date(target_to):
            return "batch target_to must be a date"
        if target_to <= target_from:
            return "batch target_to must be later than target_from"
        return None

    def _validate_role(
        self,
        batch: ClassificationBatch,
        role: ClassificationEvidenceRole,
        eligible_evidence: Sequence[_EligibleEvidenceReference],
    ) -> EvidenceRoleCoverageResult:
        usable_intervals: list[_UsableEvidenceInterval] = []
        ineligible: list[IneligibleEvidence] = []

        role_items = sorted(
            (
                reference
                for reference in eligible_evidence
                if reference.evidence.evidence_role is role
            ),
            key=lambda item: (
                item.evidence.release_id,
                item.evidence.evidence_from,
                item.evidence.evidence_to,
                item.evidence.evidence_id,
            ),
        )
        for reference in role_items:
            evidence = reference.evidence
            reasons: list[str] = []
            if not self._is_date(evidence.evidence_from):
                reasons.append("evidence_from must be a date")
            if not self._is_date(evidence.evidence_to):
                reasons.append("evidence_to must be a date")
            elif (
                self._is_date(evidence.evidence_from)
                and evidence.evidence_to <= evidence.evidence_from
            ):
                reasons.append("evidence_to must be later than evidence_from")

            if not reasons:
                interval_start = max(
                    batch.target_from,
                    evidence.evidence_from,
                    reference.effective_from,
                    reference.coverage_from,
                )
                interval_end = min(
                    batch.target_to,
                    evidence.evidence_to,
                    reference.effective_to,
                    reference.coverage_to,
                )
                if interval_start >= interval_end:
                    reasons.append(
                        "evidence and release periods have no common coverage"
                    )
                else:
                    usable_intervals.append(
                        _UsableEvidenceInterval(
                            evidence_id=evidence.evidence_id,
                            release_id=evidence.release_id,
                            interval=EvidenceCoverageInterval(
                                interval_start, interval_end
                            ),
                        )
                    )

            if reasons:
                ineligible.append(
                    IneligibleEvidence(
                        evidence_id=evidence.evidence_id,
                        release_id=evidence.release_id,
                        role=role,
                        reasons=tuple(sorted(set(reasons))),
                    )
                )

        missing_intervals = self._missing_intervals(
            batch.target_from,
            batch.target_to,
            [item.interval for item in usable_intervals],
        )
        overlapping_intervals = self._overlapping_intervals(usable_intervals)
        ineligible.sort(
            key=lambda item: (
                item.release_id,
                item.evidence_id,
                item.reasons,
            )
        )
        is_valid = not (
            missing_intervals or overlapping_intervals or ineligible
        )
        return EvidenceRoleCoverageResult(
            role=role,
            is_valid=is_valid,
            missing_intervals=missing_intervals,
            overlapping_intervals=overlapping_intervals,
            ineligible_evidence=tuple(ineligible),
        )

    @staticmethod
    def _missing_intervals(
        target_from: date,
        target_to: date,
        intervals: Sequence[EvidenceCoverageInterval],
    ) -> tuple[EvidenceCoverageInterval, ...]:
        cursor = target_from
        missing: list[EvidenceCoverageInterval] = []
        for interval in sorted(intervals):
            if interval.start > cursor:
                missing.append(
                    EvidenceCoverageInterval(cursor, interval.start)
                )
            if interval.end > cursor:
                cursor = interval.end
        if cursor < target_to:
            missing.append(EvidenceCoverageInterval(cursor, target_to))
        return tuple(missing)

    @staticmethod
    def _overlapping_intervals(
        intervals: Sequence[_UsableEvidenceInterval],
    ) -> tuple[EvidenceCoverageOverlap, ...]:
        boundaries = sorted(
            {
                boundary
                for item in intervals
                for boundary in (item.interval.start, item.interval.end)
            }
        )
        overlaps: list[EvidenceCoverageOverlap] = []
        for start, end in zip(boundaries, boundaries[1:]):
            active = [
                item
                for item in intervals
                if item.interval.start <= start and end <= item.interval.end
            ]
            release_ids = tuple(sorted({item.release_id for item in active}))
            if len(release_ids) < 2:
                continue
            evidence_ids = tuple(sorted({item.evidence_id for item in active}))
            current = EvidenceCoverageOverlap(
                interval=EvidenceCoverageInterval(start, end),
                release_ids=release_ids,
                evidence_ids=evidence_ids,
            )
            if (
                overlaps
                and overlaps[-1].interval.end == start
                and overlaps[-1].release_ids == release_ids
            ):
                previous = overlaps[-1]
                overlaps[-1] = EvidenceCoverageOverlap(
                    interval=EvidenceCoverageInterval(
                        previous.interval.start, end
                    ),
                    release_ids=release_ids,
                    evidence_ids=tuple(
                        sorted(set(previous.evidence_ids).union(evidence_ids))
                    ),
                )
            else:
                overlaps.append(current)
        return tuple(overlaps)

    @staticmethod
    def _is_date(value: object) -> bool:
        return isinstance(value, date) and not isinstance(value, datetime)
