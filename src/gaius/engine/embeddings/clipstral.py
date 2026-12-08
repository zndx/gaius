"""Clipstral video embedder (`mistralai/Mistral-Multimodal-Embed-1B`).

Open weights and inference code (Apache 2.0). This is not ColBERT-Zero:
ColBERT-Zero stays the text late-interaction model. Clipstral maps one
text, one image, or one video clip to a single L2-normalized 1024-d
vector. It does not emit token multi-vectors, so it is not a MaxSim index.

Video training uses 16 frames over a clip of about a minute. Longer
files are segmented by the video index; this module embeds one clip.

The forward pass lands on a leftover card (GPU 5, then 4). It does not
take the thinking fence on GPUs 0–3, and it does not load through the
ColBERT light pin.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

GURU_NOCARD = "#EM.00000004.NOCARD"
GURU_NOVIDEO = "#EM.00000005.NOVIDEO"
GURU_BADINDEX = "#EM.00000006.BADINDEX"

MODEL_ID = "mistralai/Mistral-Multimodal-Embed-1B"
EMBEDDING_DIM = 1024
FRAMES_PER_CLIP = 16
# A leftover 24 GiB card is eligible only when it is otherwise idle.
# 8192 MiB would fit the weights on a shared card; two models do not share.
MIN_FREE_MIB = 20000
# Thinking fence. A free reading here is still not a place to load.
THINKING_GPUS = (0, 1, 2, 3)
# Prefer the card that is usually idle, then the other leftover.
LEFTOVER_GPUS = (5, 4)

_embedder: ClipstralEmbedder | None = None


def clipstral_cuda_device(free: dict[int, int] | None = None) -> str:
    """Pick GPU 5, else GPU 4, when it has room. Never GPUs 0–3."""
    if free is None:
        from gaius.engine.sentinel_claim import gpu_free_mib, vllm_held_gpu_ids

        free = gpu_free_mib()
        held = vllm_held_gpu_ids()
    else:
        held = set()
    for idx in LEFTOVER_GPUS:
        if idx in held:
            continue
        if free.get(idx, 0) >= MIN_FREE_MIB:
            return f"cuda:{idx}"
    raise RuntimeError(
        f"{GURU_NOCARD} Clipstral needs one leftover GPU "
        f"(prefer {LEFTOVER_GPUS[0]}, then {LEFTOVER_GPUS[1]}) "
        f"with at least {MIN_FREE_MIB} MiB free, so it does not share a card. "
        f"Thinking stays on GPUs {list(THINKING_GPUS)}. "
        f"Free MiB={free}. "
        "Do not load this model onto the thinking fence."
    )


class ClipstralEmbedder:
    """One shared 1024-d space for text and a 16-frame clip."""

    def __init__(self, device: str | None = None) -> None:
        self.device = device or clipstral_cuda_device()
        self._model: Any = None
        self._tokenizer: Any = None
        self._processor: Any = None
        self._dtype: Any = None

    @property
    def embedding_dim(self) -> int:
        return EMBEDDING_DIM

    def _load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoImageProcessor, AutoModel, AutoTokenizer

        dtype = torch.bfloat16 if self.device.startswith("cuda") else torch.float32
        logger.info("Loading Clipstral %s on %s", MODEL_ID, self.device)
        if self.device.startswith("cuda"):
            torch.cuda.set_device(int(self.device.split(":", 1)[1]))
        model = AutoModel.from_pretrained(
            MODEL_ID, trust_remote_code=True, dtype=dtype
        ).eval()
        self._model = model.to(self.device)
        self._tokenizer = AutoTokenizer.from_pretrained(
            MODEL_ID, trust_remote_code=True
        )
        # Published video path: 16 frames at 224 px.
        self._processor = AutoImageProcessor.from_pretrained(
            MODEL_ID, trust_remote_code=True, size=224
        )
        self._dtype = dtype

    def encode_text(self, texts: list[str]) -> np.ndarray:
        """L2-normalized vectors, shape (len(texts), 1024)."""
        if not texts:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        self._load()
        import torch

        tok = self._tokenizer(texts, padding=True, return_tensors="pt")
        with torch.inference_mode():
            features = self._model.get_text_features(
                tok.input_ids.to(self.device),
                tok.attention_mask.to(self.device),
            )
        arr = features.float().cpu().numpy()
        _check_dim(arr, len(texts))
        return arr

    def encode_clip(self, frames: list[Any]) -> np.ndarray:
        """One L2-normalized vector for these frames, shape (1024,)."""
        if len(frames) != FRAMES_PER_CLIP:
            raise RuntimeError(
                f"{GURU_NOVIDEO} Clipstral embeds {FRAMES_PER_CLIP} frames "
                f"per clip, got {len(frames)}."
            )
        self._load()
        import torch

        processed = self._processor(frames)["pixel_values"]
        if isinstance(processed, torch.Tensor):
            clip = processed
        else:
            clip = torch.stack(list(processed))
        clip = clip.to(device=self.device, dtype=self._dtype)
        with torch.inference_mode():
            features = self._model.get_video_features([clip])
        arr = features.float().cpu().numpy()
        _check_dim(arr, 1)
        return arr[0]


def _check_dim(arr: np.ndarray, rows: int) -> None:
    if arr.shape != (rows, EMBEDDING_DIM):
        raise RuntimeError(
            f"{GURU_BADINDEX} Clipstral returned {tuple(arr.shape)}, "
            f"expected ({rows}, {EMBEDDING_DIM})."
        )


def get_clipstral_embedder(device: str | None = None) -> ClipstralEmbedder:
    """Process-wide embedder. The first call pins the device."""
    global _embedder
    if _embedder is None:
        _embedder = ClipstralEmbedder(device=device)
    return _embedder


def reset_clipstral_embedder() -> None:
    global _embedder
    _embedder = None
