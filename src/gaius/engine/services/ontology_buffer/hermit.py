"""HermiT on the render ABox. The certified TBox is not re-proved here."""

from __future__ import annotations

from gaius.engine.services.ontology_buffer.models import GURU_REASONER, Instance


def hermit_reasoner(instances: list[Instance]) -> None:
    """Load the render as its own ontology and ask HermiT. Java missing raises."""
    try:
        from owlready2 import Thing, get_ontology, sync_reasoner_hermit, types
    except ImportError as exc:
        raise RuntimeError(f"{GURU_REASONER}\n  {exc}") from exc
    onto = get_ontology("https://signals.zndx.org/sdg/aperture/render.owl")
    classes: dict[str, type] = {}
    with onto:
        for item in instances:
            cls = classes.get(item.class_iri)
            if cls is None:
                name = "".join(ch if ch.isalnum() else "_" for ch in item.class_label) or "Admitted"
                cls = types.new_class(name, (Thing,))
                classes[item.class_iri] = cls
            individual = cls(item.source_slice_id.replace("-", "_"))
            individual.comment.append(item.narrative)
    try:
        sync_reasoner_hermit(onto, infer_property_values=False)
    except TypeError:
        try:
            sync_reasoner_hermit(infer_property_values=False)
        except Exception as exc:
            raise RuntimeError(f"{GURU_REASONER}\n  {exc}") from exc
    except Exception as exc:
        raise RuntimeError(f"{GURU_REASONER}\n  {exc}") from exc
