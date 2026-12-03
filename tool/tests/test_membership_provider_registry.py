from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from stock_simulator.virtual.membership_provider import (
    MembershipProvider,
    MembershipProviderError,
    UnsupportedMembershipFormatError,
)
from stock_simulator.virtual.membership_provider_registry import (
    DuplicateMembershipProviderError,
    InvalidMembershipProviderKeyError,
    MembershipProviderKey,
    MembershipProviderNotFoundError,
    MembershipProviderRegistry,
)
from stock_simulator.virtual.models import (
    DataRelease,
    DataReleaseDatasetKind,
    MembershipLoadResult,
)


class StubMembershipProvider:
    def load(self, release: DataRelease) -> MembershipLoadResult:
        raise NotImplementedError


def make_key(**overrides) -> MembershipProviderKey:
    values = {
        "dataset_kind": DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
        "source": "JPX",
        "document_id": "universe",
        "format_id": "membership-csv",
        "format_version": "1",
    }
    values.update(overrides)
    return MembershipProviderKey(**values)


def make_release(**overrides) -> DataRelease:
    values = {
        "release_id": 1,
        "source": "JPX",
        "document_id": "universe",
        "official_url": "https://example.test/universe",
        "retrieved_at_utc": datetime(2026, 12, 3, tzinfo=timezone.utc),
        "file_sha256": "a" * 64,
        "dataset_kind": DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
        "market_scope": "TSE_ALL_MARKETS",
        "product_scope": "DOMESTIC_COMMON_STOCK",
        "release_kind": "COMPLETE_SNAPSHOT",
        "completeness_status": "UNVERIFIED",
        "format_id": "membership-csv",
        "format_version": "1",
    }
    values.update(overrides)
    return DataRelease(**values)


def make_registry(provider=None):
    key = make_key()
    provider = provider or StubMembershipProvider()
    return key, provider, MembershipProviderRegistry(((key, provider),))


def test_registry_resolves_provider_by_exact_five_part_key():
    key, provider, registry = make_registry()

    assert registry.resolve(make_release()) is provider
    assert key.dataset_kind is DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE


@pytest.mark.parametrize(
    "changed_value",
    [
        {"dataset_kind": DataReleaseDatasetKind.TOPIX500_MEMBERSHIP},
        {"source": "OTHER_SOURCE"},
        {"document_id": "other-document"},
        {"format_id": "membership-xlsx"},
        {"format_version": "2"},
    ],
)
def test_registry_requires_exact_match_for_each_key_component(changed_value):
    _, _, registry = make_registry()

    with pytest.raises(MembershipProviderNotFoundError):
        registry.resolve(make_release(**changed_value))


@pytest.mark.parametrize(
    "field",
    ["format_id", "format_version"],
)
def test_registry_rejects_release_without_format_identification(field):
    _, _, registry = make_registry()
    release = make_release(**{field: None, **{
        "format_version" if field == "format_id" else "format_id": None
    }})

    with pytest.raises(UnsupportedMembershipFormatError):
        registry.resolve(release)


def test_registry_rejects_unregistered_key():
    registry = MembershipProviderRegistry(())

    with pytest.raises(MembershipProviderNotFoundError):
        registry.resolve(make_release())


def test_registry_rejects_duplicate_registration():
    key = make_key()

    with pytest.raises(DuplicateMembershipProviderError):
        MembershipProviderRegistry(
            (
                (key, StubMembershipProvider()),
                (key, StubMembershipProvider()),
            )
        )


def test_registry_registration_snapshot_cannot_be_mutated_after_creation():
    key, provider, _ = make_registry()
    registrations = [(key, provider)]
    registry = MembershipProviderRegistry(registrations)
    registrations.clear()

    assert registry.resolve(make_release()) is provider
    with pytest.raises(TypeError):
        registry._providers[key] = StubMembershipProvider()
    with pytest.raises(FrozenInstanceError):
        registry._providers = {}


def test_registry_accepts_existing_membership_provider_protocol():
    _, provider, registry = make_registry()
    typed_provider: MembershipProvider = registry.resolve(make_release())

    assert typed_provider is provider


@pytest.mark.parametrize(
    "overrides",
    [
        {"source": ""},
        {"source": " "},
        {"document_id": ""},
        {"format_id": ""},
        {"format_version": " "},
        {"dataset_kind": "UNKNOWN"},
    ],
)
def test_registry_key_rejects_missing_or_unsupported_values(overrides):
    with pytest.raises(InvalidMembershipProviderKeyError):
        make_key(**overrides)


def test_registry_errors_extend_membership_provider_error():
    assert issubclass(DuplicateMembershipProviderError, MembershipProviderError)
    assert issubclass(MembershipProviderNotFoundError, MembershipProviderError)
    assert issubclass(InvalidMembershipProviderKeyError, MembershipProviderError)
