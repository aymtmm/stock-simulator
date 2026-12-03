from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from stock_simulator.virtual.membership_provider import (
    MembershipParseError,
    MembershipProvider,
    MembershipProviderError,
    MembershipValidationError,
    UnsupportedMembershipDatasetError,
    UnsupportedMembershipFormatError,
)
from stock_simulator.virtual.models import (
    DataRelease,
    DataReleaseDatasetKind,
    MembershipEntry,
    MembershipLoadResult,
)


def make_result(
    *,
    entries=None,
    dataset_kind=DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
):
    return MembershipLoadResult(
        release_id=1,
        file_sha256="a" * 64,
        dataset_kind=dataset_kind,
        provider_id="test-provider",
        provider_version="1",
        entries=(
            entries
            if entries is not None
            else (MembershipEntry("TSE", "1234", "record:1"),)
        ),
    )


def test_membership_entry_is_immutable_and_preserves_input_values():
    entry = MembershipEntry(" TSE ", "0012a ", "row: 3")

    assert entry.exchange == " TSE "
    assert entry.symbol == "0012a "
    with pytest.raises(FrozenInstanceError):
        entry.symbol = "12A"


def test_membership_load_result_is_immutable_and_entries_are_tuple():
    entry = MembershipEntry("TSE", "1234", "record:1")
    result = make_result(entries=[entry])

    assert result.entries == (entry,)
    assert isinstance(result.entries, tuple)
    with pytest.raises(FrozenInstanceError):
        result.provider_id = "changed"
    with pytest.raises(TypeError):
        result.entries[0] = MembershipEntry("TSE", "5678", "record:2")


def test_membership_load_result_normalizes_dataset_kind():
    result = make_result(dataset_kind="TOPIX500_MEMBERSHIP")

    assert result.dataset_kind is DataReleaseDatasetKind.TOPIX500_MEMBERSHIP


def test_membership_load_result_rejects_non_membership_entries():
    with pytest.raises(ValueError, match="only MembershipEntry"):
        make_result(entries=["not-an-entry"])


def test_test_provider_satisfies_membership_provider_protocol():
    result = make_result()

    class TestProvider:
        def load(self, release: DataRelease) -> MembershipLoadResult:
            assert release.release_id == result.release_id
            return result

    release = DataRelease(
        release_id=1,
        source="test",
        document_id="fixture",
        official_url="https://example.test/fixture",
        retrieved_at_utc=datetime(2026, 12, 3, tzinfo=timezone.utc),
        file_sha256="a" * 64,
        dataset_kind=DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
        market_scope="TSE_ALL_MARKETS",
        product_scope="DOMESTIC_COMMON_STOCK",
        release_kind="COMPLETE_SNAPSHOT",
        completeness_status="UNVERIFIED",
    )
    provider: MembershipProvider = TestProvider()

    assert provider.load(release) is result


@pytest.mark.parametrize(
    "error_type",
    [
        UnsupportedMembershipDatasetError,
        UnsupportedMembershipFormatError,
        MembershipParseError,
        MembershipValidationError,
    ],
)
def test_membership_provider_errors_share_base(error_type):
    assert issubclass(error_type, MembershipProviderError)


def test_membership_provider_exception_chaining_preserves_cause():
    cause = ValueError("invalid source value")

    with pytest.raises(MembershipParseError) as raised:
        raise MembershipParseError("could not parse source") from cause

    assert raised.value.__cause__ is cause
