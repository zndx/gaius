"""Manchester syntax for one admitted individual, narrative included."""

from __future__ import annotations

from gaius.engine.services.ontology_buffer.models import TEMPORAL_REGION, Instance


def to_manchester(item: Instance) -> str:
    comment = item.narrative.replace('"', "'")
    return (
        f"Individual: <{item.individual_iri}>\n"
        f"  Types: <{item.class_iri}>\n"
        f"  Facts: <{item.relation_iri}> <{item.object_iri}>\n"
        f"  Annotations: rdfs:comment \"{comment}\"\n"
        f"Individual: <{item.object_iri}>\n"
        f"  Types: <{TEMPORAL_REGION}>\n"
    )


def document(instances: list[Instance]) -> str:
    body = "\n".join(item.manchester or to_manchester(item) for item in instances)
    return (
        "Prefix: rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
        "Prefix: sdg: <https://signals.zndx.org/sdg#>\n"
        "Ontology: <https://signals.zndx.org/sdg/aperture>\n\n"
        f"{body}"
    )


def printing(instances: list[Instance]) -> str:
    """A reading of the schema. Citations name the source slice, not this file."""
    lines = [
        "# Aperture printing",
        "",
        "This file is a printing of the verified attention schema.",
        "It is not evidence. Cite the source slice named on each instance.",
        "",
    ]
    if not instances:
        lines.append("The schema admitted no individuals in this render.")
        lines.append("")
    for item in instances:
        lines.append(f"## slice:{item.source_slice_id}")
        lines.append(f"class: {item.class_label}")
        lines.append(f"class_iri: {item.class_iri}")
        lines.append(item.narrative)
        lines.append(f"source: slice:{item.source_slice_id}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
