"""HermiT on the render ABox. The certified TBox is not re-proved here."""

from __future__ import annotations

from gaius.engine.services.ontology_buffer.models import GURU_REASONER, Instance


def reasoner_unavailable(exc: BaseException) -> bool:
    """Java or owlready2 is not importable. Devenv provides both.

    A logical rejection from HermiT is a different outcome: the caller may
    repair the file once. A missing reasoner is not repaired around.
    """
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ImportError):
            return True
        text = str(current).lower()
        if "owlready2" in text or "java" in text:
            return True
        current = current.__cause__ or current.__context__
    return False


def hermit_reasoner(instances: list[Instance]) -> None:
    """Load the render as its own ontology and ask HermiT. Java missing raises."""
    reason_extension(instances, [])


def reason_extension(instances: list[Instance], decls: list) -> None:
    """Ask HermiT to accept the individuals together with this cycle's class axioms.

    Declared classes keep their subclass and disjointness axioms. The canonical
    TBox is not re-proved; those IRIs were already required as parents.
    """
    try:
        from owlready2 import AllDisjoint, Thing, get_ontology, sync_reasoner_hermit, types
    except ImportError as exc:
        raise RuntimeError(f"{GURU_REASONER}\n  {exc}") from exc
    onto = get_ontology(f"https://signals.zndx.org/sdg/aperture/render-{id(instances)}.owl")
    with onto:
        created: dict[str, type] = {}
        for decl in decls:
            created[decl.iri] = types.new_class(_owl_name(decl.iri), (Thing,))
        for decl in decls:
            cls = created[decl.iri]
            for parent in decl.parents:
                if parent in created and created[parent] not in cls.is_a:
                    cls.is_a.append(created[parent])
            partners = [created[other] for other in decl.disjoint if other in created and other != decl.iri]
            if partners:
                AllDisjoint([cls, *partners])
        for item in instances:
            cls = created.get(item.class_iri)
            if cls is None:
                cls = types.new_class(_owl_name(item.class_label or item.class_iri), (Thing,))
                created[item.class_iri] = cls
            individual = cls(_owl_name(item.source_slice_id))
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


def _owl_name(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in value) or "Admitted"
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned
