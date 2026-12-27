"""ArticleNew body replaces the placeholder and keeps the heading."""
from gaius.engine.services.collection_service import (
    render_article_markdown,
    replace_article_body,
)


def test_body_replaces_the_curation_placeholder():
    text = render_article_markdown("IR eval", "title: IR eval\nstatus: pending\n", "## Suite\n\nScores.\n")
    assert text.startswith("---\n")
    assert "\n# IR eval\n" in text
    assert "## Suite" in text
    assert "curation pipeline" not in text


def test_empty_body_keeps_the_placeholder():
    text = render_article_markdown("Draft", "title: Draft\n", "  ")
    assert "curation pipeline" in text
    assert "\n# Draft\n" in text


def test_republish_keeps_created_at_and_replaces_the_body(tmp_path):
    article = tmp_path / "article.md"
    article.write_text(
        "---\n"
        "title: IR eval\n"
        "status: pending\n"
        "created_at: '2026-12-27T19:54:30'\n"
        "updated_at: '2026-12-27T19:54:30'\n"
        "version: 0\n"
        "---\n\n"
        "# IR eval\n\n"
        "The answer arms timed out.\n",
        encoding="utf-8",
    )
    seed = tmp_path / "zk" / "seed.md"
    seed.parent.mkdir()
    seed.write_text("keep\n", encoding="utf-8")
    replace_article_body(tmp_path, "IR eval", "## Scores\n\nnDCG.\n")
    text = article.read_text(encoding="utf-8")
    assert "created_at: '2026-12-27T19:54:30'" in text
    assert "The answer arms timed out." not in text
    assert "## Scores" in text
    assert "curation pipeline" not in text
    assert seed.read_text(encoding="utf-8") == "keep\n"
