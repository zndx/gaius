"""Inverted semantic index of video clips in the Gaius Qdrant.

ColBERT-Zero remains `gaius_kb_colbert_zero` (128-d text). This collection
is only Clipstral. Each point is 16 consecutive frames of the source,
embedded by the vLLM server the engine started. The vector is the lookup
key. The payload is the posting back to the file and the time range. A
text query is embedded in the same 1024-d space and cosine search returns
those postings.

Clipstral does not emit token vectors, so the collection is a single
dense cosine vector, not a MaxSim multivector.
"""

from __future__ import annotations

import json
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


def frame_windows(frame_count: int, n: int = FRAMES_PER_CLIP) -> list[tuple[int, int]]:
    """Half-open ranges of ``n`` consecutive frames. A short tail is not a window."""
    if frame_count <= 0:
        raise ValueError("frame_count must be positive")
    if n < 1:
        raise ValueError("n must be positive")
    spans: list[tuple[int, int]] = []
    start = 0
    while start + n <= frame_count:
        spans.append((start, start + n))
        start += n
    return spans


def frame_times(start_frame: int, n: int, fps: float) -> list[float]:
    """Timestamps of ``n`` consecutive frames. The span is ``n / fps`` seconds."""
    if n < 1:
        raise ValueError("n must be positive")
    if fps <= 0:
        raise ValueError("fps must be positive")
    if start_frame < 0:
        raise ValueError("start_frame must be non-negative")
    return [(start_frame + i) / fps for i in range(n)]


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


def _probe(path: Path) -> tuple[float, float, int]:
    if not path.is_file():
        raise RuntimeError(f"{GURU_NOVIDEO} no such file: {path}")
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type,avg_frame_rate,nb_frames",
                "-of",
                "json",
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
        payload = json.loads(proc.stdout or "")
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"{GURU_NOVIDEO} ffprobe returned no duration for {path}."
        ) from e
    try:
        duration = float((payload.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    video = next(
        (
            stream for stream in payload.get("streams") or []
            if stream.get("codec_type") == "video"
        ),
        None,
    )
    if duration <= 0 or video is None:
        raise RuntimeError(f"{GURU_NOVIDEO} {path} has no positive duration.")
    rate = str(video.get("avg_frame_rate") or "0/1")
    num, _, den = rate.partition("/")
    try:
        fps = float(num) / float(den or 1)
    except ValueError:
        fps = 0.0
    if fps <= 0:
        raise RuntimeError(f"{GURU_NOVIDEO} {path} has no frame rate.")
    raw_count = video.get("nb_frames")
    try:
        frame_count = int(raw_count) if raw_count not in (None, "N/A", "") else 0
    except ValueError:
        frame_count = 0
    if frame_count <= 0:
        frame_count = int(duration * fps)
    if frame_count <= 0:
        raise RuntimeError(f"{GURU_NOVIDEO} {path} has no frames.")
    return duration, fps, frame_count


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


def _frame_png(path: Path, at_s: float) -> bytes:
    from io import BytesIO

    image = _read_frame(path, at_s)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def index_video(
    path: str,
    *,
    client: Any | None = None,
    embed: Any | None = None,
) -> dict[str, Any]:
    """Segment ``path`` into 16-frame windows and embed each on the engine's vLLM."""
    from qdrant_client import models

    from gaius.engine.video import embed_frames

    source = str(Path(path).expanduser().resolve())
    duration, fps, frame_count = _probe(Path(source))
    windows = frame_windows(frame_count)
    if not windows:
        raise RuntimeError(
            f"{GURU_NOVIDEO} {path} has {frame_count} frames, "
            f"fewer than {FRAMES_PER_CLIP}."
        )
    encode = embed or embed_frames
    client = client or _client()
    ensure_collection(client)
    _delete_source(client, source)
    points = []
    for start, end in windows:
        times = frame_times(start, end - start, fps)
        span = times[-1] - times[0]
        if span >= 60.0:
            raise RuntimeError(
                f"{GURU_NOVIDEO} a {FRAMES_PER_CLIP}-frame window spans {span:.1f}s. "
                "Refusing to treat that as one clip."
            )
        frames = [_frame_png(Path(source), t) for t in times]
        vector = encode(frames)
        points.append(
            models.PointStruct(
                id=point_id(source, times[0]),
                vector=list(vector),
                payload={
                    "source": source,
                    "start_s": times[0],
                    "end_s": times[-1],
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
        "fps": fps,
        "clips": len(points),
        "dim": EMBEDDING_DIM,
    }


def search_videos(
    text: str,
    *,
    limit: int = 8,
    client: Any | None = None,
    embed_text: Any | None = None,
) -> list[dict[str, Any]]:
    """Embed ``text`` on the engine's vLLM and return clip postings."""
    query = (text or "").strip()
    if not query:
        raise RuntimeError(f"{GURU_NOVIDEO} video search needs query text.")
    if limit < 1:
        raise RuntimeError(f"{GURU_BADINDEX} limit must be positive.")
    from gaius.engine.video import embed_text as embed_text_vllm

    client = client or _client()
    ensure_collection(client)
    encode = embed_text or embed_text_vllm
    vector = encode(query)
    hits = client.query_points(
        collection_name=COLLECTION,
        query=list(vector),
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
