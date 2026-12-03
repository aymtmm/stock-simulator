from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path

import pytest

from stock_simulator.virtual.models import (
    DataRelease,
    DataReleaseCompletenessStatus,
    DataReleaseDatasetKind,
    DataReleaseKind,
)
from stock_simulator.virtual.release_artifact_store import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactPathError,
    ArtifactSourceError,
    ArtifactStoreIOError,
    InvalidArtifactHashError,
    ReleaseArtifactStore,
)
import stock_simulator.virtual.release_artifact_store as artifact_store_module


def make_release(sha256: str) -> DataRelease:
    return DataRelease(
        release_id=1,
        source="test",
        document_id="fixture",
        official_url="https://example.test/fixture",
        retrieved_at_utc=datetime(2026, 12, 3, tzinfo=timezone.utc),
        file_sha256=sha256,
        dataset_kind=DataReleaseDatasetKind.COMMON_STOCK_UNIVERSE,
        market_scope="TSE_ALL_MARKETS",
        product_scope="DOMESTIC_COMMON_STOCK",
        release_kind=DataReleaseKind.COMPLETE_SNAPSHOT,
        completeness_status=DataReleaseCompletenessStatus.UNVERIFIED,
    )


def test_import_saves_content_addressed_file_and_opens_verified_release(
    tmp_path,
):
    source = tmp_path / "source.csv"
    content = b"original,csv\r\n1,2\r\n"
    source.write_bytes(content)
    expected_sha256 = hashlib.sha256(content).hexdigest()
    store = ReleaseArtifactStore(tmp_path / "artifacts")

    artifact = store.import_file(
        source, expected_sha256=expected_sha256
    )

    assert artifact.sha256 == expected_sha256
    assert artifact.path == (
        tmp_path / "artifacts" / "sha256"
        / expected_sha256[:2] / expected_sha256
    )
    assert artifact.size_bytes == len(content)
    assert not artifact.reused
    with store.open_verified(make_release(expected_sha256)) as stream:
        assert stream.read() == content


def test_import_reuses_same_content_without_duplicate_file(tmp_path):
    first_source = tmp_path / "first.csv"
    second_source = tmp_path / "second.csv"
    first_source.write_bytes(b"same bytes")
    second_source.write_bytes(b"same bytes")
    store = ReleaseArtifactStore(tmp_path / "artifacts")

    first = store.import_file(first_source)
    second = store.import_file(second_source)

    assert second.path == first.path
    assert second.sha256 == first.sha256
    assert second.reused
    assert [
        path
        for path in (tmp_path / "artifacts").rglob("*")
        if path.is_file()
    ] == [first.path]


def test_same_source_filename_with_different_content_is_stored_separately(
    tmp_path,
):
    first_directory = tmp_path / "first"
    second_directory = tmp_path / "second"
    first_directory.mkdir()
    second_directory.mkdir()
    first_source = first_directory / "release.csv"
    second_source = second_directory / "release.csv"
    first_source.write_bytes(b"first content")
    second_source.write_bytes(b"second content")
    store = ReleaseArtifactStore(tmp_path / "artifacts")

    first = store.import_file(first_source)
    second = store.import_file(second_source)

    assert first.sha256 != second.sha256
    assert first.path != second.path
    assert first.path.read_bytes() == b"first content"
    assert second.path.read_bytes() == b"second content"


def test_import_rejects_expected_hash_mismatch_without_persisting_file(
    tmp_path,
):
    source = tmp_path / "source.csv"
    source.write_bytes(b"content")
    store = ReleaseArtifactStore(tmp_path / "artifacts")

    with pytest.raises(ArtifactIntegrityError, match="does not match"):
        store.import_file(source, expected_sha256="a" * 64)

    assert not list((tmp_path / "artifacts").rglob(".artifact-*"))
    assert not list((tmp_path / "artifacts").rglob("?" * 64))


def test_hash_mismatch_remains_primary_when_temp_cleanup_fails(
    tmp_path, monkeypatch, caplog
):
    source = tmp_path / "source.csv"
    source.write_bytes(b"content")
    store = ReleaseArtifactStore(tmp_path / "artifacts")
    original_unlink = Path.unlink

    def fail_temp_unlink(path, *args, **kwargs):
        if path.name.startswith(".artifact-"):
            raise PermissionError("temporary file is locked")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_temp_unlink)

    with pytest.raises(ArtifactIntegrityError, match="does not match"):
        store.import_file(source, expected_sha256="a" * 64)

    assert "Could not remove temporary artifact" in caplog.text
    assert not list((tmp_path / "artifacts").rglob("?" * 64))


def test_successful_save_reports_temp_cleanup_failure(tmp_path, monkeypatch):
    source = tmp_path / "source.csv"
    content = b"content"
    source.write_bytes(content)
    store = ReleaseArtifactStore(tmp_path / "artifacts")
    original_unlink = Path.unlink

    def fail_temp_unlink(path, *args, **kwargs):
        if path.name.startswith(".artifact-"):
            raise PermissionError("temporary file is locked")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_temp_unlink)

    with pytest.raises(
        ArtifactStoreIOError,
        match="operation completed, but cleanup failed",
    ):
        store.import_file(source)

    digest = hashlib.sha256(content).hexdigest()
    artifact_path = (
        tmp_path / "artifacts" / "sha256" / digest[:2] / digest
    )
    assert artifact_path.read_bytes() == content
    assert list((tmp_path / "artifacts").rglob(".artifact-*"))


def test_reuse_reports_temp_cleanup_failure_as_successful_operation(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.csv"
    source.write_bytes(b"content")
    store = ReleaseArtifactStore(tmp_path / "artifacts")
    stored = store.import_file(source)
    original_unlink = Path.unlink

    def fail_temp_unlink(path, *args, **kwargs):
        if path.name.startswith(".artifact-"):
            raise PermissionError("temporary file is locked")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_temp_unlink)

    with pytest.raises(
        ArtifactStoreIOError,
        match="operation completed, but cleanup failed",
    ):
        store.import_file(source)

    assert stored.path.read_bytes() == b"content"


def test_fd_is_closed_when_binary_stream_creation_fails(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.csv"
    source.write_bytes(b"content")
    descriptors = []
    closed_descriptors = []
    original_close = os.close

    def fail_fdopen(descriptor, *_args, **_kwargs):
        descriptors.append(descriptor)
        raise OSError("fdopen failed")

    def track_close(descriptor):
        closed_descriptors.append(descriptor)
        return original_close(descriptor)

    monkeypatch.setattr(artifact_store_module.os, "fdopen", fail_fdopen)
    monkeypatch.setattr(artifact_store_module.os, "close", track_close)

    with pytest.raises(ArtifactStoreIOError, match="fdopen failed"):
        ReleaseArtifactStore(tmp_path / "artifacts").import_file(source)

    assert closed_descriptors == descriptors
    with pytest.raises(OSError):
        os.fstat(descriptors[0])
    assert not list((tmp_path / "artifacts").rglob(".artifact-*"))


def test_open_by_sha256_rejects_missing_artifact(tmp_path):
    store = ReleaseArtifactStore(tmp_path / "artifacts")
    expected_sha256 = hashlib.sha256(b"missing").hexdigest()

    with pytest.raises(ArtifactNotFoundError):
        store.open_by_sha256(expected_sha256)


def test_open_verified_rejects_corrupted_artifact(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(b"original")
    store = ReleaseArtifactStore(tmp_path / "artifacts")
    artifact = store.import_file(source)
    artifact.path.write_bytes(b"corrupted")

    with pytest.raises(ArtifactIntegrityError, match="does not match"):
        store.open_verified(make_release(artifact.sha256))


@pytest.mark.parametrize(
    "value",
    ["", "A" * 64, "../" + "a" * 64, "a" * 63, "g" * 64],
)
def test_open_by_sha256_rejects_invalid_hash_without_path_escape(
    tmp_path, value
):
    store = ReleaseArtifactStore(tmp_path / "artifacts")

    with pytest.raises(InvalidArtifactHashError):
        store.open_by_sha256(value)

    assert not (tmp_path / "artifacts").exists()


def test_import_reports_missing_source_file(tmp_path):
    store = ReleaseArtifactStore(tmp_path / "artifacts")

    with pytest.raises(ArtifactSourceError, match="Could not read source"):
        store.import_file(tmp_path / "missing.csv")


def test_import_detects_corrupt_existing_content_instead_of_overwriting(
    tmp_path,
):
    source = tmp_path / "source.csv"
    source.write_bytes(b"original")
    store = ReleaseArtifactStore(tmp_path / "artifacts")
    artifact = store.import_file(source)
    artifact.path.write_bytes(b"corrupted")

    with pytest.raises(ArtifactIntegrityError):
        store.import_file(source)

    assert artifact.path.read_bytes() == b"corrupted"


def test_import_streams_large_files_in_bounded_chunks(tmp_path, monkeypatch):
    source = tmp_path / "large.bin"
    chunk_size = 64 * 1024
    with source.open("wb") as stream:
        for _ in range(128):
            stream.write(b"x" * chunk_size)

    requested_sizes = []
    original_open = Path.open

    class ReadTracker:
        def __init__(self, stream):
            self._stream = stream

        def __enter__(self):
            self._stream.__enter__()
            return self

        def __exit__(self, *args):
            return self._stream.__exit__(*args)

        def read(self, size=-1):
            requested_sizes.append(size)
            return self._stream.read(size)

        def __getattr__(self, name):
            return getattr(self._stream, name)

    def tracked_open(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if path == source and mode == "rb":
            return ReadTracker(stream)
        return stream

    monkeypatch.setattr(artifact_store_module, "_CHUNK_SIZE", chunk_size)
    monkeypatch.setattr(Path, "open", tracked_open)

    artifact = ReleaseArtifactStore(tmp_path / "artifacts").import_file(source)

    assert artifact.size_bytes == 128 * chunk_size
    assert requested_sizes
    assert max(requested_sizes) == chunk_size


def test_import_rejects_shard_symlink_escaping_store(tmp_path):
    store_root = tmp_path / "artifacts"
    store = ReleaseArtifactStore(store_root)
    source = tmp_path / "source.bin"
    source.write_bytes(b"outside")
    digest = hashlib.sha256(b"outside").hexdigest()
    sha_directory = store_root / "sha256"
    sha_directory.mkdir(parents=True)
    outside_directory = tmp_path / "outside"
    outside_directory.mkdir()
    shard = sha_directory / digest[:2]
    try:
        os.symlink(
            outside_directory,
            shard,
            target_is_directory=True,
        )
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")

    with pytest.raises(ArtifactPathError, match="escapes"):
        store.import_file(source)

    assert list(outside_directory.iterdir()) == []
