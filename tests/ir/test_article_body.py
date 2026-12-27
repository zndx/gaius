"""ArticleNew body replaces the placeholder and keeps the heading."""
from gaius.engine.services.collection_service import render_article_markdown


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
