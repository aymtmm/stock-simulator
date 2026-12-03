from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping

from .membership_provider import (
    MembershipProvider,
    MembershipProviderError,
    UnsupportedMembershipFormatError,
)
from .models import DataRelease, DataReleaseDatasetKind


class MembershipProviderRegistryError(MembershipProviderError):
    pass


class DuplicateMembershipProviderError(MembershipProviderRegistryError):
    pass


class MembershipProviderNotFoundError(MembershipProviderRegistryError):
    pass


class InvalidMembershipProviderKeyError(MembershipProviderRegistryError):
    pass


@dataclass(frozen=True)
class MembershipProviderKey:
    dataset_kind: DataReleaseDatasetKind | str
    source: str
    document_id: str
    format_id: str
    format_version: str

    def __post_init__(self) -> None:
        try:
            dataset_kind = DataReleaseDatasetKind(self.dataset_kind)
        except (TypeError, ValueError) as exc:
            raise InvalidMembershipProviderKeyError(
                "dataset_kind is not supported"
            ) from exc
        object.__setattr__(self, "dataset_kind", dataset_kind)
        for field_name in (
            "source",
            "document_id",
            "format_id",
            "format_version",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise InvalidMembershipProviderKeyError(
                    f"{field_name} must not be empty"
                )


@dataclass(frozen=True, init=False)
class MembershipProviderRegistry:
    _providers: Mapping[MembershipProviderKey, MembershipProvider]

    def __init__(
        self,
        registrations: Iterable[
            tuple[MembershipProviderKey, MembershipProvider]
        ],
    ) -> None:
        providers: dict[MembershipProviderKey, MembershipProvider] = {}
        for key, provider in registrations:
            if not isinstance(key, MembershipProviderKey):
                raise TypeError("registration key must be a MembershipProviderKey")
            if key in providers:
                raise DuplicateMembershipProviderError(
                    f"A Membership Provider is already registered for {key!r}"
                )
            providers[key] = provider
        object.__setattr__(self, "_providers", MappingProxyType(providers))

    def resolve(self, release: DataRelease) -> MembershipProvider:
        if not isinstance(release, DataRelease):
            raise TypeError("release must be a DataRelease")
        if release.format_id is None or release.format_version is None:
            raise UnsupportedMembershipFormatError(
                "DataRelease format_id and format_version are required"
            )
        try:
            key = MembershipProviderKey(
                dataset_kind=release.dataset_kind,
                source=release.source,
                document_id=release.document_id,
                format_id=release.format_id,
                format_version=release.format_version,
            )
        except InvalidMembershipProviderKeyError as exc:
            raise InvalidMembershipProviderKeyError(
                f"DataRelease {release.release_id} has an invalid provider key"
            ) from exc

        provider = self._providers.get(key)
        if provider is None:
            raise MembershipProviderNotFoundError(
                f"No Membership Provider is registered for {key!r}"
            )
        return provider
