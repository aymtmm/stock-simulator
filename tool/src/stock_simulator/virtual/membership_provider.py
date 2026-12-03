from __future__ import annotations

from typing import Protocol

from .models import DataRelease, MembershipLoadResult


class MembershipProviderError(Exception):
    """Base exception for Membership Provider contract failures."""


class UnsupportedMembershipDatasetError(MembershipProviderError):
    pass


class UnsupportedMembershipFormatError(MembershipProviderError):
    pass


class MembershipParseError(MembershipProviderError):
    pass


class MembershipValidationError(MembershipProviderError):
    pass


class MembershipProvider(Protocol):
    def load(self, release: DataRelease) -> MembershipLoadResult:
        """Read and structurally validate one Release's membership artifact."""
        ...
