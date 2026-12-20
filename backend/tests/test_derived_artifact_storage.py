"""Isolated tests for the local derived-artifact service."""
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.services.derived_artifact_storage import (
    ArtifactCorruptError, ArtifactNotFoundError, ArtifactStorageError, LocalDerivedArtifactStorage,
)


def test_audio_persists_and_reopens(tmp_path):
    source = tmp_path / "sample.wav"
    source.write_bytes(b"audio sample")
    storage = LocalDerivedArtifactStorage.from_settings(Settings(upload_dir=tmp_path / "uploads"))
    item = storage.store_audio(source)
    assert item.kind == "audio" and item.extension == ".wav"
    assert item.content_type == "audio/wav" and item.size_bytes == 12
    reopened = LocalDerivedArtifactStorage(tmp_path)
    assert reopened.get_metadata(item.artifact_id) == item
    assert reopened.exists(item.artifact_id)
    with reopened.resolve(item.artifact_id) as path:
        assert path.read_bytes() == source.read_bytes()
    assert path.exists()  # Local resolution does not create a temporary download.


def test_frames_keep_order_and_timestamps(tmp_path):
    first, second = tmp_path / "first.jpg", tmp_path / "second.png"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    storage = LocalDerivedArtifactStorage(tmp_path / "storage")
    items = storage.store_frames([(first, 0.25), (second, 4.5)])
    assert [i.frame_index for i in items] == [0, 1]
    assert [i.timestamp_seconds for i in items] == [0.25, 4.5]
    assert items[0].collection_id == items[1].collection_id
    assert items[0].content_type == "image/jpeg" and items[1].content_type == "image/png"
    for item, source in zip(items, (first, second)):
        assert storage.get_metadata(item.artifact_id) == item
        with storage.resolve(item.artifact_id) as path:
            assert path.read_bytes() == source.read_bytes()


def test_missing_invalid_and_corrupt(tmp_path):
    storage = LocalDerivedArtifactStorage(tmp_path / "storage")
    missing = str(uuid4())
    assert not storage.exists(missing)
    with pytest.raises(ArtifactNotFoundError):
        with storage.resolve(missing):
            pass
    with pytest.raises(ValueError):
        storage.get_metadata("invalid-id")
    source = tmp_path / "sample.wav"
    source.write_bytes(b"original")
    item = storage.store_audio(source)
    with storage.resolve(item.artifact_id) as path:
        pass
    path.write_bytes(b"modified")
    with pytest.raises(ArtifactCorruptError):
        with storage.resolve(item.artifact_id):
            pass
    path.unlink()
    with pytest.raises(ArtifactNotFoundError):
        with storage.resolve(item.artifact_id):
            pass


def test_failed_write_cleans_its_partial_artifact(tmp_path):
    storage = LocalDerivedArtifactStorage(tmp_path / "storage")
    with pytest.raises(ArtifactStorageError, match="Could not store audio"):
        storage.store_audio(tmp_path / "missing.wav")
    assert list(storage.root.iterdir()) == []
    first = tmp_path / "first.jpg"
    first.write_bytes(b"frame")
    with pytest.raises(ArtifactStorageError):
        storage.store_frames([(first, 1.0), (tmp_path / "missing.jpg", 2.0)])
    assert list(storage.root.iterdir()) == []
    assert first.exists()


def test_delete_removes_only_selected_artifact(tmp_path):
    source = tmp_path / "sample.wav"
    source.write_bytes(b"audio")
    storage = LocalDerivedArtifactStorage(tmp_path / "storage")
    one, two = storage.store_audio(source), storage.store_audio(source)
    storage.delete(one.artifact_id)
    assert not storage.exists(one.artifact_id)
    assert storage.exists(two.artifact_id)
    assert source.exists()
    with pytest.raises(ArtifactNotFoundError):
        storage.delete(one.artifact_id)


@pytest.mark.parametrize("timestamp", [-1, float("nan"), float("inf")])
def test_invalid_frame_timestamp_does_not_store(tmp_path, timestamp):
    source = tmp_path / "frame.jpg"
    source.write_bytes(b"frame")
    storage = LocalDerivedArtifactStorage(tmp_path / "storage")
    with pytest.raises(ValueError):
        storage.store_frames([(source, timestamp)])
    assert not storage.root.exists()


def test_unsupported_extension(tmp_path):
    source = tmp_path / "sample.txt"
    source.write_text("text")
    storage = LocalDerivedArtifactStorage(tmp_path / "storage")
    with pytest.raises(ValueError, match="Unsupported"):
        storage.store_audio(source)
