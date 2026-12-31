"""In-memory attention-schema buffer.

The rings are the buffer. A database stores slices for restart and for
the warehouse. Kudu is written through impala_fdw, then Iceberg. Foundry
reads the Iceberg table. Helix is not dialed from here.
"""

from gaius.engine.services.ontology_buffer.cycle import advance_schema

__all__ = ["advance_schema"]
