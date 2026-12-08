"""Inverted semantic index of video clips in the Gaius Qdrant.

ColBERT-Zero remains `gaius_kb_colbert_zero` (128-d text). This collection
is only Clipstral. Each point is one clip of at most 60 seconds, embedded
from 16 frames. The vector is the lookup key. The payload is the posting
back to the file and the time range. A text query is embedded in the same
1024-d space and cosine search returns those postings.

Clipstral does not emit token vectors, so the collection is a single
dense cosine vector, not a MaxSim multivector.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path
from typing import Any

from gaius.engine.embeddings.clipstral import (
    EMBEDDING_DIM,
    FRAMES_PER_CLIP,
    GURU_BADINDEX,
    GURU_NOVIDEO,
    MODEL_ID,
)

COLLECTION = "gaius_video_clipstral"
CLIP_S = 60.0
QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT = int(os.getenv("QDRANT_PORT", "6339"))

# These collections belong to other encoders. Never write Clipstral here.
PROTECTED_COLLECTIONS = frozenset(
    {
        "gaius_kb_colbert_zero",
        "gaius_kb",
        "gaius_kb_colnomic",
        "sdg_tbox",
        "sdg_aperture",
        "gaius_latent_thoughts",
        "gaius_clt_latent_thoughts",
    }
)


def clip_windows(duration_s: float, clip_s: float = CLIP_S) -> list[tuple[float, float]]:
    """Half-open clips covering ``duration_s``. The last clip may be short."""
    if duration_s <= 0:
        raise ValueError("duration_s must be positive")
    if clip_s <= 0:
        raise ValueError("clip_s must be positive")
    spans: list[tuple[float, float]] = []
    start = 0.0
    while start < duration_s:
        end = min(duration_s, start + clip_s)
        if end <= start:
            break
        spans.append((start, end))
        start = end
    return spans


def sample_times(start: float, end: float, n: int = FRAMES_PER_CLIP) -> list[float]:
    """``n`` timestamps at the midpoints of equal bins inside [start, end)."""
    if n < 1:
        raise ValueError("n must be positive")
    if end <= start:
        raise ValueError("end must be after start")
    width = end - start
    return [start + width * (i + 0.5) / n for i in range(n)]


def point_id(source: str, start_s: float) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source}|{start_s:.3f}"))


def _client() -> Any:
    from qdrant_client import QdrantClient

    return QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)


def ensure_collection(client: Any | None = None, collection: str = COLLECTION) -> None:
    """Create the 1024-d cosine collection. Refuse a foreign or wrong schema."""
    from qdrant_client import models

    if collection in PROTECTED_COLLECTIONS:
        raise RuntimeError(
            f"{GURU_BADINDEX} {collection} is not the Clipstral video index. "
            f"Video points go in {COLLECTION}."
        )
    if collection != COLLECTION:
        raise RuntimeError(
            f"{GURU_BADINDEX} Clipstral video index is {COLLECTION}, not {collection}."
        )
    client = client or _client()
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=models.VectorParams(
                size=EMBEDDING_DIM,
                distance=models.Distance.COSINE,
            ),
        )
        client.create_payload_index(
            collection_name=COLLECTION,
            field_name="source",
            field_schema=models.PayloadSchemaType.KEYWORD,
        )
        return
    info = client.get_collection(COLLECTION)
    params = info.config.params.vectors
    size = getattr(params, "size", None)
    distance = getattr(params, "distance", None)
    dist_name = getattr(distance, "name", str(distance))
    if size != EMBEDDING_DIM or str(dist_name).upper() != "COSINE":
        raise RuntimeError(
            f"{GURU_BADINDEX} {COLLECTION} is size={size} distance={distance}. "
            f"Expected {EMBEDDING_DIM}-d cosine. "
            "Refusing to overwrite it."
        )


def index_status(client: Any | None = None) -> dict[str, Any]:
    """Collection facts. Does not load the model."""
    client = client or _client()
    present = bool(client.collection_exists(COLLECTION))
    points = int(client.count(COLLECTION).count or 0) if present else 0
    colbert = "gaius_kb_colbert_zero"
    colbert_points = (
        int(client.count(colbert).count or 0)
        if client.collection_exists(colbert)
        else 0
    )
    return {
        "collection": COLLECTION,
        "model": MODEL_ID,
        "dim": EMBEDDING_DIM,
        "distance": "cosine",
        "exists": present,
        "points": points,
        "colbert_collection": colbert,
        "colbert_points": colbert_points,
    }


def _probe(path: Path) -> float:
    if not path.is_file():
        raise RuntimeError(f"{GURU_NOVIDEO} no such file: {path}")
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except FileNotFoundError as e:
        raise RuntimeError(
            f"{GURU_NOVIDEO} ffprobe is required to segment video.\n  Install ffmpeg."
        ) from e
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        raise RuntimeError(f"{GURU_NOVIDEO} ffprobe failed for {path}: {err}")
    try:
        duration = float((proc.stdout or "").strip())
    except ValueError as e:
        raise RuntimeError(
            f"{GURU_NOVIDEO} ffprobe returned no duration for {path}."
        ) from e
    if duration <= 0:
        raise RuntimeError(f"{GURU_NOVIDEO} {path} has no positive duration.")
    return duration


def _read_frame(path: Path, at_s: float) -> Any:
    from io import BytesIO

    from PIL import Image

    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{at_s:.3f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except FileNotFoundError as e:
        raise RuntimeError(
            f"{GURU_NOVIDEO} ffmpeg is required to read frames.\n  Install ffmpeg."
        ) from e
    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"{GURU_NOVIDEO} could not read {path} at {at_s:.3f}s. {err}"
        )
    return Image.open(BytesIO(proc.stdout)).convert("RGB")


def index_video(path: str, *, client: Any | None = None) -> dict[str, Any]:
    """Segment ``path``, embed each clip, and replace that source's points."""
    from qdrant_client import models

    from gaius.engine.embeddings.clipstral import get_clipstral_embedder

    source = str(Path(path).expanduser().resolve())
    duration = _probe(Path(source))
    windows = clip_windows(duration)
    embedder = get_clipstral_embedder()
    client = client or _client()
    ensure_collection(client)
    _delete_source(client, source)
    points = []
    for start, end in windows:
        frames = [_read_frame(Path(source), t) for t in sample_times(start, end)]
        vector = embedder.encode_clip(frames)
        points.append(
            models.PointStruct(
                id=point_id(source, start),
                vector=vector.tolist(),
                payload={
                    "source": source,
                    "start_s": start,
                    "end_s": end,
                    "model": MODEL_ID,
                    "modality": "video",
                    "frames": FRAMES_PER_CLIP,
                },
            )
        )
    client.upsert(collection_name=COLLECTION, points=points)
    return {
        "collection": COLLECTION,
        "model": MODEL_ID,
        "source": source,
        "duration_s": duration,
        "clips": len(points),
        "dim": EMBEDDING_DIM,
    }


def search_videos(text: str, *, limit: int = 8, client: Any | None = None) -> list[dict[str, Any]]:
    """Embed ``text`` with Clipstral and return clip postings."""
    query = (text or "").strip()
    if not query:
        raise RuntimeError(f"{GURU_NOVIDEO} video search needs query text.")
    if limit < 1:
        raise RuntimeError(f"{GURU_BADINDEX} limit must be positive.")
    from gaius.engine.embeddings.clipstral import get_clipstral_embedder

    client = client or _client()
    ensure_collection(client)
    vector = get_clipstral_embedder().encode_text([query])[0]
    hits = client.query_points(
        collection_name=COLLECTION,
        query=vector.tolist(),
        limit=limit,
        with_payload=True,
    ).points
    out = []
    for hit in hits:
        payload = dict(hit.payload or {})
        out.append(
            {
                "score": float(hit.score),
                "source": payload.get("source", ""),
                "start_s": payload.get("start_s"),
                "end_s": payload.get("end_s"),
                "model": payload.get("model", ""),
            }
        )
    return out


def _delete_source(client: Any, source: str) -> None:
    from qdrant_client import models

    client.delete(
        collection_name=COLLECTION,
        points_selector=models.FilterSelector(
            filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="source",
                        match=models.MatchValue(value=source),
                    )
                ]
            )
        ),
    )
