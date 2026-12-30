"""Clipstral model identity (`mistralai/Mistral-Multimodal-Embed-1B`).

The weights are served by vLLM on the engine, one process per GPU the
RUNNING activity assigned. This module does not load the model and does
not choose a device. ``gaius.engine.video`` is the call path the CLI and
a remote peer share.
"""

from __future__ import annotations

GURU_NOCARD = "#EM.00000004.NOCARD"
GURU_NOVIDEO = "#EM.00000005.NOVIDEO"
GURU_BADINDEX = "#EM.00000006.BADINDEX"

MODEL_ID = "mistralai/Mistral-Multimodal-Embed-1B"
EMBEDDING_DIM = 1024
FRAMES_PER_CLIP = 16


def get_clipstral_embedder(device: str | None = None):
    """Refuse an in-process load. The engine's vLLM servers own the weights."""
    raise RuntimeError(
        f"{GURU_NOCARD} Clipstral is not loaded in this process. "
        "vLLM serves it on the GPUs the activity assigned. "
        "Call gaius.engine.video."
    )


def reset_clipstral_embedder() -> None:
    """Nothing is cached in-process."""
    return None
