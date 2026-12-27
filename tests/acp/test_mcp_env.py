"""The stdio MCP server has to see the live database URL."""

from gaius.acp.client import gaius_mcp_stdio_env


def test_mcp_env_copies_the_live_database_url(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgres://gaius:gaius@localhost:5444/zndx_gaius?sslmode=disable",
    )
    monkeypatch.setenv("GAIUS_KB_ROOT", "build/dev")
    monkeypatch.delenv("GAIUS_DATABASE_URL", raising=False)
    monkeypatch.delenv("PGPORT", raising=False)
    monkeypatch.delenv("PGHOST", raising=False)

    env = {item["name"]: item["value"] for item in gaius_mcp_stdio_env()}

    assert env["DATABASE_URL"].endswith(":5444/zndx_gaius?sslmode=disable")
    assert env["GAIUS_KB_ROOT"] == "build/dev"
    assert "PGPORT" not in env
