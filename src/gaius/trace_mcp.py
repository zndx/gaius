"""MCP workspace for one Overwatch harvest consult.

Overwatch pages the prime-agent trace, reads the aperture tree and the
gate, and writes the next opening. The log is not a prompt.

Rough implementation. A near-future refinement pass will improve this
workspace so subscription Grok can fully optimize prime-agent operations
on tiered buffer understanding and ontology enhancements.
"""

from __future__ import annotations

import json


def main() -> None:
    from mcp.server.fastmcp import FastMCP

    from gaius.engine.services.agenda_notes import kb_root_from_env
    from gaius.engine.services.ontology_buffer.trace import (
        aperture_list as list_aperture,
        aperture_read as read_aperture,
        gate_read as read_gate,
        opening_view,
        outline,
        read,
        search,
        write_opening,
    )

    server = FastMCP("forge-trace")

    @server.tool()
    def trace_outline(limit: int = 40, offset: int = 0) -> str:
        """Map of the forge activity log: event number, time, kind, and a first line.

        The body is not included. Use trace_read for one event.
        """
        return json.dumps(outline(kb_root_from_env(), limit, offset), indent=2)

    @server.tool()
    def trace_search(query: str, limit: int = 20, offset: int = 0) -> str:
        """Find events whose text contains the query. Returns heads and event numbers.

        offset skips earlier matches so a repeated phrase can be paged.
        """
        return json.dumps(search(kb_root_from_env(), query, limit, offset), indent=2)

    @server.tool()
    def trace_read(n: int) -> str:
        """The full text of one activity event. n comes from trace_outline or trace_search."""
        return json.dumps(read(kb_root_from_env(), n), indent=2)

    @server.tool()
    def aperture_list(limit: int = 200) -> str:
        """Names and sizes under current/aperture. Bodies are not included."""
        return json.dumps(list_aperture(kb_root_from_env(), limit), indent=2)

    @server.tool()
    def aperture_read(path: str, offset: int = 0, limit: int = 200) -> str:
        """One file under current/aperture, relative to that directory.

        forge/activity.md is refused. Page that log with trace_read.
        """
        return json.dumps(read_aperture(kb_root_from_env(), path, offset, limit), indent=2)

    @server.tool()
    def gate_read(name: str, offset: int = 0, limit: int = 200) -> str:
        """One ontology_buffer module: forge, hermit, zettel, cycle, verify, alert, ground, models, or observe.

        Pass the file name, for example forge.py. offset pages a long module.
        """
        module = name if name.endswith(".py") else f"{name}.py"
        return json.dumps(read_gate(module, offset, limit), indent=2)

    @server.tool()
    def opening_read() -> str:
        """The code forge prompt, and the sealed opening when one is installed."""
        return json.dumps(opening_view(kb_root_from_env()), indent=2)

    @server.tool()
    def opening_write(text: str) -> str:
        """Store the next prime-agent opening as a draft and return its stamp.

        The draft becomes the next forge prompt only when the final verdict
        names this stamp. A draft that drops a required sentence is refused.
        """
        return json.dumps(write_opening(kb_root_from_env(), text), indent=2)

    server.run()


if __name__ == "__main__":
    main()
