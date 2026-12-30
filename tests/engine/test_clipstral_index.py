"""Clipstral video index sits beside ColBERT-Zero and does not replace it."""

from __future__ import annotations

import pytest

from gaius.engine.embeddings.clipstral import (
    FRAMES_PER_CLIP,
    GURU_NOCARD,
    MODEL_ID,
    get_clipstral_embedder,
)
from gaius.engine.embeddings.colbert import DEFAULT_MODEL
from gaius.models.registry import ModelCapability, ModelRegistry
from gaius.search.video_index import (
    COLLECTION,
    PROTECTED_COLLECTIONS,
    frame_times,
    frame_windows,
    point_id,
)


def test_colbert_zero_stays_the_text_model() -> None:
    assert DEFAULT_MODEL == "lightonai/ColBERT-Zero"
    assert "gaius_kb_colbert_zero" in PROTECTED_COLLECTIONS
    assert COLLECTION != "gaius_kb_colbert_zero"


def test_registry_keeps_the_two_encoders_apart() -> None:
    reg = ModelRegistry()
    text = reg.get(DEFAULT_MODEL)
    video = reg.get(MODEL_ID)
    assert text is not None and video is not None
    assert ModelCapability.TEXT_EMBEDDING in text.capabilities
    assert "open-embedding" in text.tags
    assert ModelCapability.VIDEO_EMBEDDING in video.capabilities
    assert "open-embedding" not in video.tags
    assert video.embedding_dim == 1024
    assert text.embedding_dim == 128


def test_frame_windows_are_consecutive_blocks() -> None:
    assert frame_windows(48) == [(0, 16), (16, 32), (32, 48)]
    assert frame_windows(20) == [(0, 16)]
    assert frame_windows(15) == []


def test_sixteen_frames_do_not_cover_a_minute() -> None:
    times = frame_times(0, FRAMES_PER_CLIP, fps=30.0)
    assert len(times) == 16
    assert times[-1] - times[0] < 1.0
    assert times == sorted(times)


def test_point_id_is_stable_per_clip() -> None:
    assert point_id("/v.mp4", 0.0) == point_id("/v.mp4", 0.0)
    assert point_id("/v.mp4", 0.0) != point_id("/v.mp4", 16 / 30)


def test_in_process_load_is_refused() -> None:
    with pytest.raises(RuntimeError, match=GURU_NOCARD):
        get_clipstral_embedder()


def test_refuses_to_write_the_colbert_collection() -> None:
    from gaius.search.video_index import ensure_collection

    with pytest.raises(RuntimeError, match="BADINDEX"):
        ensure_collection(client=object(), collection="gaius_kb_colbert_zero")
