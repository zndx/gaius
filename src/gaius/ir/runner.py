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
from gaius.engine.services.kb_answer import heavy_endpoint_failure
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

    A buffer answer is one prime-agent turn: the response and, when the
    response uses a buffer row, the zettel.
    """
    one = max(420, AGENT_TURN_MAX_TOKENS // 8 + 180)
    return one * max(1, turns)


def _engine_addr() -> str:
    return os.environ.get("GAIUS_ENGINE_ADDR", "localhost:50051").strip()


async def _adapt_buffer_topics() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Overwatch names the live buffer topics. Fail closed on judge errors."""
    import asyncpg

    from gaius.core.config import get_database_url
    from gaius.engine.services.overwatch_judge import OverwatchJudge
    from gaius.ir.buffer_adapt import adapt_buffer_family

    conn = await asyncpg.connect(get_database_url())
    try:
        return await adapt_buffer_family(conn, OverwatchJudge())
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
    topics = [topic for topic in load_topics() if topic.get("family") != "buffer"]
    kb_root = _kb_root()
    require_file_topics(topics, kb_root)
    try:
        adapted, buffer_adapt = await _adapt_buffer_topics()
    except Exception as exc:
        adapted = []
        buffer_adapt = {
            "ok": False,
            "status": "error",
            "error": f"buffer adaptation failed: {exc}",
            "topics": [],
        }
    topics.extend(adapted)
    home = _prime_home()
    scored: list[dict[str, Any]] = []
    stopped = ""
    for topic in topics:
        arms: dict[str, Any] = {}
        for stream in topic["order"]:
            timeout = (
                answer_deadline_s(1) if stream == "answer" else KB_DEADLINE_S
            )
            _progress(f"ir-eval {topic['id']} {stream} timeout={timeout}s")
            started = time.time()
            trial = await search_grpc(topic["query"], stream, timeout=timeout)
            wall = time.time() - started
            failure = heavy_endpoint_failure(
                f"{trial.get('note') or ''}\n{trial.get('answer') or ''}"
            )
            if failure and not trial["error"]:
                trial["error"] = failure
            if stream == "answer" and failure:
                stopped = failure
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
            if stopped:
                break
        scored.append(
            {
                "id": topic["id"],
                "family": topic["family"],
                "query": topic["query"],
                "n_relevant": count_relevant(topic, kb_root),
                "arms": arms,
            }
        )
        if stopped:
            break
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
        "ok": bool(buffer_adapt.get("ok")) and not stopped,
        "stopped": stopped,
        "engine": _engine_addr(),
        "deadline_s": answer_deadline_s(1),
        "n_topics": len(scored),
        "buffer_adapt": buffer_adapt,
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
