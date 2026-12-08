"""Engine-side embedding models (GPU forward passes live in the engine).

ColBERT-Zero (`gaius.engine.embeddings.colbert`) is the text embedder.
Clipstral (`gaius.engine.embeddings.clipstral`) embeds video clips into
a separate Qdrant collection and is imported on demand.
"""

from .colbert import ColBERTZeroEmbedder, get_colbert_embedder
from .colqwen import ColQwenEmbedder, get_colqwen_embedder

__all__ = [
    "ColBERTZeroEmbedder",
    "get_colbert_embedder",
    "ColQwenEmbedder",
    "get_colqwen_embedder",
]
