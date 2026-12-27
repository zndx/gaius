"""Relevance is the note that carries the fact, not a blob."""
from __future__ import annotations

from pathlib import Path

from gaius.ir.qrels import (
    count_relevant,
    gains_for,
    hit_path,
    is_relevant,
    load_topics,
    require_file_topics,
)


def _topic_lly() -> dict:
    return {
        "id": "fmp-lly",
        "family": "fmp-note",
        "query": "synthetic GIC withdrawal",
        "contains": "synthetic GIC withdrawal",
        "roots": ["scratch", "current/prospects"],
        "order": ["kb", "answer"],
    }


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_suite_topics_cover_bookmarks_notes_and_both_buffer_tiers():
    topics = load_topics()
    families = [topic["family"] for topic in topics]
    assert families.count("bookmark") == 6
    assert families.count("fmp-note") == 3
    assert families.count("buffer") == 2
    buffers = [topic for topic in topics if topic["family"] == "buffer"]
    assert [topic["order"] for topic in buffers] == [["answer", "kb"], ["answer", "kb"]]
    assert {topic["role"] for topic in buffers} == {"content", "summary"}


def test_markdown_copies_are_relevant_and_base_is_not(tmp_path: Path):
    phrase = "synthetic GIC withdrawal"
    _write(tmp_path, "scratch/2026-11-13/070329_prospect_lly.md", f"note\n{phrase}\n")
    _write(tmp_path, "scratch/2026-10-25/070233_prospect_lly.md", phrase)
    _write(tmp_path, "current/prospects/lly/synthesis.md", phrase)
    _write(tmp_path, "current/prospects/lly/prospect.base", phrase)
    _write(tmp_path, "current/bookmarks/papers/2026-W07_papers.md", phrase)
    topic = _topic_lly()
    assert count_relevant(topic, tmp_path) == 3
    assert is_relevant(
        topic, "current/prospects/lly/prospect.base", tmp_path
    ) is False
    gains = gains_for(
        topic,
        [
            {"url": "current/prospects/lly/prospect.base"},
            {"url": "scratch/2026-11-13/070329_prospect_lly.md"},
            {"url": "current/bookmarks/papers/2026-W07_papers.md"},
            {"url": "rustfs://zndx-gaius/current/prospects/lly/synthesis.md"},
        ],
        tmp_path,
    )
    assert gains == [0, 1, 0, 1]


def test_buffer_qrel_is_the_row_id(tmp_path: Path):
    topic = {
        "id": "buf-content",
        "family": "buffer",
        "query": "Is the AI trade losing its dominance",
        "contains": "Is the AI trade losing its dominance",
        "buffer_id": "11f9146a-d75c-4385-b462-61337ce32c80",
        "role": "content",
        "order": ["answer", "kb"],
    }
    _write(
        tmp_path,
        "scratch/2026-12-27/150405_fmp_content_11f9146a.md",
        "---\nbuffer_id: 11f9146a-d75c-4385-b462-61337ce32c80\n---\n\nrow\n",
    )
    _write(
        tmp_path,
        "scratch/2026-12-27/other.md",
        "---\nbuffer_id: b21fbeb3-f6a8-444a-b7e7-5d34a5d1d371\n---\n",
    )
    assert count_relevant(topic, tmp_path) == 1
    assert is_relevant(
        topic,
        "scratch/2026-12-27/150405_fmp_content_11f9146a.md",
        tmp_path,
    )
    assert hit_path("https://example.test/nope") is None


def test_missing_judged_note_fails_the_run(tmp_path: Path):
    try:
        require_file_topics([_topic_lly()], tmp_path)
    except RuntimeError as exc:
        assert "fmp-lly" in str(exc)
    else:
        raise AssertionError("missing note was accepted")
