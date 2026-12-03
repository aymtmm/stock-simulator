from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import BinaryIO

from .models import DataRelease


_CHUNK_SIZE = 1024 * 1024
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_LOGGER = logging.getLogger(__name__)


class ReleaseArtifactStoreError(Exception):
    pass


class InvalidArtifactHashError(ReleaseArtifactStoreError, ValueError):
    pass


class ArtifactSourceError(ReleaseArtifactStoreError):
    pass


class ArtifactNotFoundError(ReleaseArtifactStoreError):
    pass


class ArtifactIntegrityError(ReleaseArtifactStoreError):
    pass


class ArtifactPathError(ReleaseArtifactStoreError):
    pass


class ArtifactStoreIOError(ReleaseArtifactStoreError):
    pass


@dataclass(frozen=True)
class StoredArtifact:
    sha256: str
    path: Path
    size_bytes: int
    reused: bool


class ReleaseArtifactStore:
    """Content-addressed local storage for immutable Release source files."""

    def __init__(self, root: str | Path = Path("data/releases")) -> None:
        self._root = Path(root).expanduser().resolve()

    def import_file(
        self,
        source_path: str | Path,
        *,
        expected_sha256: str | None = None,
    ) -> StoredArtifact:
        source = Path(source_path)
        if expected_sha256 is not None:
            self._validate_sha256(expected_sha256)

        try:
            source_stream = source.open("rb")
        except OSError as exc:
            raise ArtifactSourceError(
                f"Could not read source artifact {source}: {exc}"
            ) from exc

        temporary_path: Path | None = None
        descriptor: int | None = None
        operation_exception: BaseException | None = None
        try:
            with source_stream:
                sha_directory = self._ensure_sha_directory()
                descriptor, temporary_name = tempfile.mkstemp(
                    prefix=".artifact-", dir=sha_directory
                )
                temporary_path = Path(temporary_name)
                target_stream = os.fdopen(descriptor, "wb")
                descriptor = None

                digest = hashlib.sha256()
                size_bytes = 0
                with target_stream:
                    while True:
                        chunk = source_stream.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        target_stream.write(chunk)
                        digest.update(chunk)
                        size_bytes += len(chunk)
                    target_stream.flush()
                    os.fsync(target_stream.fileno())

                actual_sha256 = digest.hexdigest()
                if (
                    expected_sha256 is not None
                    and actual_sha256 != expected_sha256
                ):
                    raise ArtifactIntegrityError(
                        "Source artifact SHA-256 does not match the expected "
                        f"value: expected {expected_sha256}, got "
                        f"{actual_sha256}"
                    )

                artifact_path = self._artifact_path(
                    actual_sha256, create_parent=True
                )
                try:
                    os.link(temporary_path, artifact_path)
                except FileExistsError:
                    existing_size = self._verify_existing(actual_sha256)
                    return StoredArtifact(
                        sha256=actual_sha256,
                        path=artifact_path,
                        size_bytes=existing_size,
                        reused=True,
                    )
                except OSError as exc:
                    raise ArtifactStoreIOError(
                        f"Could not store artifact at {artifact_path}: {exc}"
                    ) from exc

                stored_size = self._verify_existing(actual_sha256)
                return StoredArtifact(
                    sha256=actual_sha256,
                    path=artifact_path,
                    size_bytes=stored_size,
                    reused=False,
                )
        except ReleaseArtifactStoreError as exc:
            operation_exception = exc
            raise
        except OSError as exc:
            operation_exception = ArtifactStoreIOError(
                f"Artifact storage operation failed: {exc}"
            )
            raise operation_exception from exc
        except BaseException as exc:
            operation_exception = exc
            raise
        finally:
            cleanup_errors: list[tuple[str, OSError]] = []
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError as exc:
                    cleanup_errors.append(
                        (f"Could not close temporary file descriptor {descriptor}", exc)
                    )
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    cleanup_errors.append(
                        (f"Could not remove temporary artifact {temporary_path}", exc)
                    )

            if cleanup_errors:
                details = "; ".join(
                    f"{message}: {error}"
                    for message, error in cleanup_errors
                )
                if operation_exception is None:
                    raise ArtifactStoreIOError(
                        "Artifact operation completed, but cleanup failed; "
                        f"the artifact may already be stored: {details}"
                    ) from cleanup_errors[0][1]
                for message, error in cleanup_errors:
                    _LOGGER.warning(
                        "%s while preserving the original %s",
                        message,
                        type(operation_exception).__name__,
                        exc_info=(
                            type(error),
                            error,
                            error.__traceback__,
                        ),
                    )

    def open_verified(self, release: DataRelease) -> BinaryIO:
        if not isinstance(release, DataRelease):
            raise TypeError("release must be a DataRelease")
        return self.open_by_sha256(release.file_sha256)

    def open_by_sha256(self, sha256: str) -> BinaryIO:
        self._validate_sha256(sha256)
        artifact_path = self._artifact_path(sha256)
        try:
            metadata = artifact_path.lstat()
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(
                f"Artifact not found for SHA-256 {sha256}"
            ) from exc
        except OSError as exc:
            raise ArtifactStoreIOError(
                f"Could not inspect artifact {artifact_path}: {exc}"
            ) from exc

        if stat.S_ISLNK(metadata.st_mode):
            raise ArtifactPathError(
                f"Artifact path must not be a symbolic link: {artifact_path}"
            )
        if not stat.S_ISREG(metadata.st_mode):
            raise ArtifactIntegrityError(
                f"Artifact path is not a regular file: {artifact_path}"
            )

        try:
            stream = artifact_path.open("rb")
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(
                f"Artifact not found for SHA-256 {sha256}"
            ) from exc
        except OSError as exc:
            raise ArtifactStoreIOError(
                f"Could not read artifact {artifact_path}: {exc}"
            ) from exc

        try:
            actual_sha256, _ = self._hash_stream(stream)
            if actual_sha256 != sha256:
                raise ArtifactIntegrityError(
                    f"Artifact content does not match its SHA-256 path: "
                    f"expected {sha256}, got {actual_sha256}"
                )
            stream.seek(0)
            return stream
        except OSError as exc:
            stream.close()
            raise ArtifactStoreIOError(
                f"Could not verify artifact {artifact_path}: {exc}"
            ) from exc
        except ReleaseArtifactStoreError:
            stream.close()
            raise

    def _ensure_sha_directory(self) -> Path:
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            sha_directory = self._root / "sha256"
            sha_directory.mkdir(exist_ok=True)
            resolved_root = self._root.resolve()
            resolved_sha_directory = sha_directory.resolve()
        except OSError as exc:
            raise ArtifactStoreIOError(
                f"Could not prepare artifact store {self._root}: {exc}"
            ) from exc

        if not resolved_sha_directory.is_relative_to(resolved_root):
            raise ArtifactPathError(
                f"Artifact directory escapes the configured store: "
                f"{sha_directory}"
            )
        return resolved_sha_directory

    def _artifact_path(
        self, sha256: str, *, create_parent: bool = False
    ) -> Path:
        self._validate_sha256(sha256)
        if create_parent:
            sha_directory = self._ensure_sha_directory()
        else:
            sha_directory = self._root / "sha256"
            if not sha_directory.exists():
                raise ArtifactNotFoundError(
                    f"Artifact not found for SHA-256 {sha256}"
                )
            try:
                resolved_root = self._root.resolve()
                sha_directory = sha_directory.resolve()
            except OSError as exc:
                raise ArtifactStoreIOError(
                    f"Could not resolve artifact directory: {exc}"
                ) from exc
            if not sha_directory.is_relative_to(resolved_root):
                raise ArtifactPathError(
                    f"Artifact directory escapes the configured store: "
                    f"{sha_directory}"
                )

        shard_directory = sha_directory / sha256[:2]
        if create_parent:
            try:
                shard_directory.mkdir(exist_ok=True)
                resolved_shard = shard_directory.resolve()
            except OSError as exc:
                raise ArtifactStoreIOError(
                    f"Could not prepare artifact shard "
                    f"{shard_directory}: {exc}"
                ) from exc
        else:
            if not shard_directory.exists():
                raise ArtifactNotFoundError(
                    f"Artifact not found for SHA-256 {sha256}"
                )
            try:
                resolved_shard = shard_directory.resolve()
            except OSError as exc:
                raise ArtifactStoreIOError(
                    f"Could not resolve artifact shard "
                    f"{shard_directory}: {exc}"
                ) from exc

        if not resolved_shard.is_relative_to(sha_directory):
            raise ArtifactPathError(
                f"Artifact shard escapes the configured store: "
                f"{shard_directory}"
            )

        artifact_path = resolved_shard / sha256
        if artifact_path.is_symlink():
            raise ArtifactPathError(
                f"Artifact path must not be a symbolic link: {artifact_path}"
            )
        return artifact_path

    def _verify_existing(self, expected_sha256: str) -> int:
        with self.open_by_sha256(expected_sha256) as stream:
            return self._stream_size(stream)

    @staticmethod
    def _stream_size(stream: BinaryIO) -> int:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(0)
        return size

    @staticmethod
    def _hash_stream(stream: BinaryIO) -> tuple[str, int]:
        digest = hashlib.sha256()
        size_bytes = 0
        stream.seek(0)
        while True:
            chunk = stream.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size_bytes += len(chunk)
        stream.seek(0)
        return digest.hexdigest(), size_bytes

    @staticmethod
    def _validate_sha256(value: str) -> None:
        if not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None:
            raise InvalidArtifactHashError(
                "SHA-256 must be 64 lowercase hexadecimal characters"
            )
