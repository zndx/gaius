"""Run the KB suite over gRPC and publish the report as an article.

Pytest does not call this. ``/ir-eval`` does.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

from gaius.core.budgets import AGENT_TURN_MAX_TOKENS
from gaius.ir.metrics import macro_average, score_ranking
from gaius.ir.qrels import (
    count_relevant,
    gains_for,
    load_topics,
    require_file_topics,
)
from gaius.ir.report import render_report
from gaius.ir.rlm_factors import collect_factors

KB_DEADLINE_S = 120
SEARCH_LIMIT = 10
ARTICLE_SLUG = "ir-eval-rlm"
ARTICLE_TITLE = "IR eval of bookmarks, FMP notes, and buffer zettels"


def _progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def answer_deadline_s(turns: int = 1) -> int:
    """Outer net for one agent turn, derived from the token budget.

    A buffer answer writes a zettel and then cites, two turns inside one
    RPC, so that trial uses two of these nets.
    """
    one = max(420, AGENT_TURN_MAX_TOKENS // 8 + 180)
    return one * max(1, turns)


def _engine_addr() -> str:
    return os.environ.get("GAIUS_ENGINE_ADDR", "localhost:50051").strip()


async def _assert_buffer_rows(topics: list[dict[str, Any]]) -> None:
    import asyncpg

    from gaius.core.config import get_database_url
    from gaius.ir.buffer_zettel import like_literal

    wanted = [topic for topic in topics if topic["family"] == "buffer"]
    if not wanted:
        return
    conn = await asyncpg.connect(get_database_url())
    try:
        for topic in wanted:
            pattern = f"%{like_literal(topic['contains'])}%"
            row = await conn.fetchrow(
                """
                SELECT role,
                       compacted_at IS NULL AS live,
                       content ILIKE $2 ESCAPE '\\' AS has_phrase
                  FROM buffer_entries
                 WHERE id = $1::uuid
                   AND buffer = $3
                """,
                topic["buffer_id"],
                pattern,
                topic.get("buffer") or "prospects",
            )
            if row is None or not row["live"] or not row["has_phrase"]:
                raise RuntimeError(
                    f"Judged buffer row {topic['buffer_id']} is missing "
                    f"or no longer live ({topic['id']})."
                )
            if str(row["role"]) != topic["role"]:
                raise RuntimeError(
                    f"Judged buffer row {topic['buffer_id']} has role "
                    f"{row['role']}, qrel expects {topic['role']}."
                )
    finally:
        await conn.close()


async def search_grpc(
    query: str,
    stream: str,
    *,
    timeout: float,
    limit: int = SEARCH_LIMIT,
) -> dict[str, Any]:
    """One SEARCH ServerQuery. The deadline is the outer net."""
    import grpc
    from grpc import aio

    from gaius.engine.generated.zndx.engine.v1 import engine_pb2 as zpb
    from gaius.engine.generated.zndx.engine.v1 import engine_pb2_grpc

    channel = aio.insecure_channel(
        _engine_addr(),
        options=[
            ("grpc.max_send_message_length", 16 * 1024 * 1024),
            ("grpc.max_receive_message_length", 16 * 1024 * 1024),
        ],
    )
    try:
        stub = engine_pb2_grpc.EngineStub(channel)
        try:
            resp = await stub.ServerQuery(
                zpb.ServerQueryRequest(
                    kind=zpb.SERVER_QUERY_KIND_SEARCH,
                    query=query,
                    stream=stream,
                    limit=limit,
                    origin_project="gaius",
                ),
                timeout=timeout,
            )
        except grpc.RpcError as exc:
            return {
                "hits": [],
                "note": "",
                "answer": "",
                "error": f"{exc.code().name}: {exc.details()}",
            }
    finally:
        await channel.close()
    hint = resp.search_hint
    hits = [
        {
            "title": hit.title,
            "url": hit.url,
            "snippet": hit.snippet,
            "source": hit.source,
            "score": hit.score,
            "start_index": hit.start_index,
            "end_index": hit.end_index,
        }
        for hit in hint.hits
    ]
    return {
        "hits": hits,
        "note": hint.note,
        "answer": hint.answer,
        "error": "",
    }


def _kb_root() -> Path:
    from gaius.engine.services.agenda_notes import kb_root_from_env

    return kb_root_from_env()


def _prime_home() -> Path:
    from gaius.acp.client import write_prime_agent_home

    return write_prime_agent_home()


async def _publish(body: str) -> dict[str, Any]:
    from gaius.client.grpc_client import get_grpc_client

    client = await get_grpc_client()
    response = await client.ArticleNew(
        slug=ARTICLE_SLUG,
        title=ARTICLE_TITLE,
        body=body,
    )
    if not response.success:
        return {
            "ok": False,
            "slug": response.slug,
            "kb_path": response.kb_path,
            "error": response.error or "ArticleNew failed",
        }
    return {
        "ok": True,
        "slug": response.slug,
        "kb_path": response.kb_path,
        "error": "",
    }


async def run_suite(*, publish: bool = True) -> dict[str, Any]:
    """Score every topic over gRPC. Publish the report when asked."""
    topics = load_topics()
    kb_root = _kb_root()
    require_file_topics(topics, kb_root)
    await _assert_buffer_rows(topics)
    home = _prime_home()
    scored: list[dict[str, Any]] = []
    for topic in topics:
        arms: dict[str, Any] = {}
        for stream in topic["order"]:
            turns = 2 if topic["family"] == "buffer" and stream == "answer" else 1
            timeout = (
                answer_deadline_s(turns) if stream == "answer" else KB_DEADLINE_S
            )
            _progress(f"ir-eval {topic['id']} {stream} timeout={timeout}s")
            started = time.time()
            trial = await search_grpc(topic["query"], stream, timeout=timeout)
            wall = time.time() - started
            if stream == "answer":
                await asyncio.sleep(1)
            gains = [] if trial["error"] else gains_for(topic, trial["hits"], kb_root)
            n_relevant = count_relevant(topic, kb_root)
            metrics = score_ranking(gains, n_relevant)
            record: dict[str, Any] = {
                "hits": trial["hits"],
                "gains": gains,
                "metrics": metrics,
                "error": trial["error"],
                "note": trial["note"],
                "answer": trial["answer"],
                "wall_s": round(wall, 3),
                "n_relevant": n_relevant,
            }
            _progress(
                f"ir-eval {topic['id']} {stream} "
                f"ndcg={metrics['ndcg@10']:.3f} "
                f"mrr={metrics['mrr@10']:.3f} "
                f"recall5={metrics['recall@5']:.3f} "
                f"hits={len(trial['hits'])} "
                f"err={trial['error'] or '-'}"
            )
            if stream == "answer":
                record["rlm"] = collect_factors(
                    home,
                    started,
                    hits=trial["hits"],
                    kb_root=kb_root,
                    relevant=lambda path, t=topic: _path_relevant(t, path, kb_root),
                    wall_s=wall,
                )
            arms[stream] = record
        scored.append(
            {
                "id": topic["id"],
                "family": topic["family"],
                "query": topic["query"],
                "n_relevant": count_relevant(topic, kb_root),
                "arms": arms,
            }
        )
    macro = {
        arm: macro_average(
            [
                topic["arms"][arm]["metrics"]
                for topic in scored
                if arm in topic["arms"]
            ]
        )
        for arm in ("kb", "answer")
    }
    payload: dict[str, Any] = {
        "ok": True,
        "engine": _engine_addr(),
        "deadline_s": answer_deadline_s(1),
        "n_topics": len(scored),
        "topics": scored,
        "macro": macro,
        "publish": {"ok": False, "slug": "", "kb_path": "", "error": ""},
    }
    body = render_report(payload)
    payload["report"] = body
    if publish:
        try:
            payload["publish"] = await _publish(body)
        except Exception as exc:
            payload["publish"] = {
                "ok": False,
                "slug": "",
                "kb_path": "",
                "error": str(exc),
            }
    return payload


def _path_relevant(topic: dict[str, Any], path: str, kb_root: Path) -> bool:
    from gaius.ir.qrels import is_relevant

    return is_relevant(topic, path, kb_root)
