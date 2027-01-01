"""Read-only MCP for one forge activity log.

Overwatch uses this to page a prime-agent trace. The log is not a prompt.
"""

from __future__ import annotations

import json


def main() -> None:
    from mcp.server.fastmcp import FastMCP

    from gaius.engine.services.agenda_notes import kb_root_from_env
    from gaius.engine.services.ontology_buffer.trace import outline, read, search

    server = FastMCP("forge-trace")

    @server.tool()
    def trace_outline(limit: int = 40, offset: int = 0) -> str:
        """Map of the forge activity log: event number, time, kind, and a first line.

        The body is not included. Use trace_read for one event.
        """
        return json.dumps(outline(kb_root_from_env(), limit, offset), indent=2)

    @server.tool()
    def trace_search(query: str, limit: int = 8) -> str:
        """Find events whose text contains the query. Returns heads and event numbers."""
        return json.dumps(search(kb_root_from_env(), query, limit), indent=2)

    @server.tool()
    def trace_read(n: int) -> str:
        """The full text of one activity event. n comes from trace_outline or trace_search."""
        return json.dumps(read(kb_root_from_env(), n), indent=2)

    server.run()


if __name__ == "__main__":
    main()
