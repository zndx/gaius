"""Clipstral video index sits beside ColBERT-Zero and does not replace it."""

from __future__ import annotations

import pytest

from gaius.engine.embeddings.clipstral import (
    GURU_NOCARD,
    LEFTOVER_GPUS,
    MODEL_ID,
    THINKING_GPUS,
    clipstral_cuda_device,
)
from gaius.engine.embeddings.colbert import DEFAULT_MODEL
from gaius.models.registry import ModelCapability, ModelRegistry
from gaius.search.video_index import (
    COLLECTION,
    PROTECTED_COLLECTIONS,
    clip_windows,
    point_id,
    sample_times,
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


def test_clip_windows_cover_the_file() -> None:
    spans = clip_windows(125.0, clip_s=60.0)
    assert spans == [(0.0, 60.0), (60.0, 120.0), (120.0, 125.0)]
    assert clip_windows(30.0) == [(0.0, 30.0)]


def test_sample_times_stay_inside_the_clip() -> None:
    times = sample_times(0.0, 60.0, n=16)
    assert len(times) == 16
    assert times[0] > 0.0
    assert times[-1] < 60.0
    assert times == sorted(times)


def test_point_id_is_stable_per_clip() -> None:
    assert point_id("/v.mp4", 0.0) == point_id("/v.mp4", 0.0)
    assert point_id("/v.mp4", 0.0) != point_id("/v.mp4", 60.0)


def test_device_never_uses_the_thinking_fence() -> None:
    free = {idx: 24000 for idx in range(6)}
    picked = clipstral_cuda_device(free)
    assert picked == f"cuda:{LEFTOVER_GPUS[0]}"
    assert int(picked.split(":")[1]) not in THINKING_GPUS


def test_device_skips_a_shared_card_and_refuses_the_fence() -> None:
    free = {0: 24000, 1: 24000, 2: 24000, 3: 24000, 4: 24000, 5: 17000}
    assert clipstral_cuda_device(free) == "cuda:4"
    with pytest.raises(RuntimeError, match=GURU_NOCARD):
        clipstral_cuda_device(
            {0: 24000, 1: 24000, 2: 24000, 3: 24000, 4: 17000, 5: 17000}
        )


def test_refuses_to_write_the_colbert_collection() -> None:
    from gaius.search.video_index import ensure_collection

    with pytest.raises(RuntimeError, match="BADINDEX"):
        ensure_collection(client=object(), collection="gaius_kb_colbert_zero")
