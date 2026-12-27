"""The IR article body. The engine stores it; this module only renders it."""
from __future__ import annotations

from typing import Any


def _fmt(value: float) -> str:
    return f"{value:.3f}"


def _metric_table(topics: list[dict[str, Any]]) -> str:
    lines = [
        "| Topic | Arm | nDCG@10 | MRR@10 | Recall@5 | Relevant hits | Returned | Error |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for topic in topics:
        for arm, trial in topic["arms"].items():
            metrics = trial["metrics"]
            lines.append(
                "| {id} | {arm} | {n} | {m} | {r} | {rel} | {got} | {err} |".format(
                    id=topic["id"],
                    arm=arm,
                    n=_fmt(metrics["ndcg@10"]),
                    m=_fmt(metrics["mrr@10"]),
                    r=_fmt(metrics["recall@5"]),
                    rel=sum(trial["gains"]),
                    got=len(trial["hits"]),
                    err=(trial.get("error") or "").replace("|", "/"),
                )
            )
    return "\n".join(lines)


def _rlm_table(topics: list[dict[str, Any]]) -> str:
    lines = [
        "| Topic | Wall s | Transcripts | search_kb | read_kb | rlm.bash | rlm.spawn | rlm.host_request | Snippet support | Children | Socket |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |",
    ]
    for topic in topics:
        trial = topic["arms"].get("answer")
        if not trial:
            continue
        factors = trial.get("rlm") or {}
        tools = factors.get("tools")
        citations = factors.get("citations") or []
        if citations:
            supported = sum(1 for row in citations if row["snippet_supported"])
            support = f"{supported}/{len(citations)}"
        else:
            support = "0/0"
        def tool(name: str) -> str:
            if tools is None:
                return "unknown"
            return str(tools.get(name, 0))

        lines.append(
            "| {id} | {wall} | {files} | {sk} | {rk} | {bash} | {spawn} | {host} | {support} | {kids} | {sock} |".format(
                id=topic["id"],
                wall=_fmt(float(factors.get("wall_s") or trial.get("wall_s") or 0)),
                files=factors.get("transcripts", "unknown"),
                sk=tool("search_kb"),
                rk=tool("read_kb"),
                bash=tool("rlm.bash"),
                spawn=tool("rlm.spawn"),
                host=tool("rlm.host_request"),
                support=support,
                kids=len(factors.get("prime_agent_pids") or []),
                sock="yes" if factors.get("daemon_socket") else "no",
            )
        )
    return "\n".join(lines)


def render_report(payload: dict[str, Any]) -> str:
    """Markdown body for the article. The engine adds the title heading."""
    macro = payload["macro"]
    kb = macro["kb"]
    answer = macro["answer"]
    lines = [
        "## Suite",
        "",
        "This is a small Cranfield suite over the Gaius knowledge base on this machine.",
        "Judgments are binary. A returned hit that is not in the qrels scores 0 and still occupies its rank.",
        "The headline is nDCG@10, the measure BEIR leads with.",
        "Beside it are MRR@10, the MS MARCO headline, and Recall@5, the shallow TREC cutoff.",
        "Gains are 0 or 1, so a relevant hit at rank i adds `1 / log2(i + 1)` to DCG.",
        "nDCG divides that by the same sum on a perfect ranking of the judged relevant documents, cut at 10.",
        "MRR@10 is `1 / rank` of the first relevant hit inside 10, or 0.",
        "Recall@5 divides relevant hits inside 5 by every judged relevant document, including duplicates the list could not hold.",
        "",
        "## Corpus",
        "",
        "Six bookmark topics judge the week files under `current/bookmarks/` that contain the post.",
        "SharpaWave, SWE-Bench Pro, and 9D VC each appear in more than one week file. Every file that contains the phrase is relevant.",
        "Three FMP note topics judge markdown zettels. LLY (`synthetic GIC withdrawal`) and XOM (`funding growth in the Permian and Guyana`) have many dated copies under `scratch/` plus `current/prospects/*/synthesis.md`. All of those copies are relevant.",
        "A `prospect.base` blob is FMP content and is not a retrieval unit. A hit on it scores 0.",
        "The sitrep topic judges the one scratch note whose correlation id is `a87a1166-61ea-4161-9527-97321f138cd5`.",
        "Two buffer topics judge live `prospects` rows (`compacted_at` is null): one `content` row and one `summary` row.",
        "The qrel key is the buffer id, not a clocked filename.",
        "A hit counts only when the path is under `scratch/` and the note's `buffer_id` is that row.",
        "A topic whose only evidence is a dump of `buffer_entries` fails.",
        "",
        "## Workflow",
        "",
        "Every trial is one `zndx.engine.v1.Engine/ServerQuery` on the local engine, kind SEARCH.",
        "The client sends `query`, `stream`, and `limit`. It does not call the search function in-process.",
        "`stream=kb` is the lexical baseline. It does not call a model. Markdown under the knowledge base is ranked by title-token coverage, then an exact phrase, then `current/` ahead of `scratch/`, then body-token coverage. Published cards that share tokens are placed ahead of notes. The engine returns at most 8 hits, so ranks 9 and 10 are empty and nDCG@10 is computed on that shorter list.",
        "`stream=answer` spawns prime-agent with `--mode acp --provider gaius --model thinking`. The capability token is the local heavy profile on the Engine/Complete facade. The harness reads the knowledge base through MCP `search_kb` and `read_kb`. The reply must end with one fenced JSON citation list. The parser keeps the last fence. A path is returned only when the note exists under `archive/`, `current/`, or `scratch/`.",
        "There is no web arm and no second harness. A deadline is a recorded error and a zero score. The outer deadline for one agent turn is `max(420, max_tokens // 8 + 180)` seconds from the agent-turn token budget. A buffer answer does two turns inside one RPC, so that trial's deadline is twice one turn.",
        "`stream=fmp` is not an arm. It is the CPU buffer glance and it ignores the query.",
        "",
        "## Buffer zettel and RLM",
        "",
        "A buffer row is not itself a knowledge-base path. Retrieval needs a scratch zettel, `scratch/<date>/<HHMMSS>_fmp_<role>_<id>.md`.",
        "On `stream=answer`, when the whole query is at least 12 characters and exactly one live prospects row contains it, the engine assigns that path and calls prime-agent.",
        "The write prompt carries the absolute path, the knowledge-base path, and the exact bytes: frontmatter (`buffer_id`, `buffer`, `role`, `source_url`) plus the row text, not a summary.",
        "prime-agent writes the file with its own tools. The engine does not write the body. If the assigned path is missing, the engine accepts another file in that day's scratch directory that carries the same row, and records the deviation. If nothing matches, the trial notes `#IR.00000001.NOZETTEL` and does not invent a hit.",
        "The same buffer id reuses the ledger path on a later answer. The ledger is `.buffer-zettels.json` at the knowledge-base root, so lexical search does not treat it as a note.",
        "The citation prompt is a second ACP session. It is the normal answer prompt. It does not name the path the write just created. The harness has to find the note.",
        "The isolated prime-agent home persists across those sessions, so a skill or memory left by the write can affect the citation turn. That is an RLM factor, not a second score.",
        "RLM here is the harness kernel: model-generated Python and commands run as the engine user. It is not a sandbox. `rlm.spawn` returns when the child is admitted, and that child calls the same local facade, so one answer can fan out. `rlm.bash` and `rlm.host_request` are the other kernel tools. Factory heartbeats stay off unless the model starts them. Tool counts below are substring counts in session files written during the trial. No new session file means the count is unknown.",
        "After the RPC returns, the runner records whether a `prime-agent --mode acp` process or the isolated daemon socket is still there. A child left alive is reported and not killed.",
        "Buffer topics run `answer` before `kb`, so the lexical arm can see the note the harness just wrote. Bookmark and FMP-note arms do not depend on each other.",
        "",
        "## Scores",
        "",
        f"Macro-average, {payload['n_topics']} topics, unweighted.",
        "",
        "| Arm | nDCG@10 | MRR@10 | Recall@5 |",
        "| --- | ---: | ---: | ---: |",
        f"| kb | {_fmt(kb['ndcg@10'])} | {_fmt(kb['mrr@10'])} | {_fmt(kb['recall@5'])} |",
        f"| answer | {_fmt(answer['ndcg@10'])} | {_fmt(answer['mrr@10'])} | {_fmt(answer['recall@5'])} |",
        "",
        _metric_table(payload["topics"]),
        "",
        "Recall@5 on LLY and XOM stays low even when the top of the list is relevant, because every dated copy is a judged document and the engine returns at most 8.",
        "A scratch zettel also ranks below a `current/` note that shares a single title token, and below a published card placed ahead of the notes. A buffer miss on `stream=kb` with the phrase present in the new file is that rank order, not a missing row.",
        "",
        "## RLM factors",
        "",
        _rlm_table(payload["topics"]),
        "",
        "## Per topic",
        "",
    ]
    for topic in payload["topics"]:
        lines.append(f"### {topic['id']}")
        lines.append("")
        lines.append(
            f"Family `{topic['family']}`, query `{topic['query']}`, judged relevant at grade time: {topic['n_relevant']}."
        )
        lines.append("")
        for arm, trial in topic["arms"].items():
            paths = []
            for hit in trial["hits"]:
                url = str(hit.get("url") or "")
                paths.append(url)
            shown = ", ".join(f"`{path}`" for path in paths[:8]) or "(none)"
            note = trial.get("note") or ""
            lines.append(
                f"- `{arm}` in {trial.get('wall_s', 0):.1f}s, gains {trial['gains']}. Hits: {shown}."
            )
            if note:
                lines.append(f"  Note: {note}")
            if trial.get("error"):
                lines.append(f"  Error: {trial['error']}")
        lines.append("")
    publish = payload.get("publish") or {}
    lines.extend(
        [
            "## Publish",
            "",
            "The CLI sent this body to `ArticleNew`. It did not write the knowledge-base tree.",
            f"Publish ok: {publish.get('ok')}. Slug: `{publish.get('slug') or ''}`. Error: {publish.get('error') or '(none)'}.",
            "",
        ]
    )
    return "\n".join(lines)
