"""HermiT gate for one render. No swap without a reasoner."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from gaius.engine.services.ontology_buffer.manchester import to_manchester
from gaius.engine.services.ontology_buffer.models import (
    EFFECTIVE_DURING,
    GURU_REASONER,
    TEMPORAL_REGION,
    Claim,
    Instance,
    Schema,
)

Reasoner = Callable[[list[Instance]], None]


def instances_of(claims: list[Claim], *, now: datetime) -> list[Instance]:
    out: list[Instance] = []
    for claim in claims:
        if not claim.class_iri or not claim.narrative:
            continue
        source = claim.source_id
        out.append(
            Instance(
                individual_iri=f"https://signals.zndx.org/sdg/aperture#{source}",
                class_iri=claim.class_iri,
                class_label=claim.class_label,
                narrative=claim.narrative,
                relation_iri=EFFECTIVE_DURING,
                object_iri=f"https://signals.zndx.org/sdg/aperture#tr-{source}",
                valid_from=claim.at,
                valid_to=now,
                source_slice_id=source,
                buffer=claim.buffer,
                proof_count=1,
                salience=claim.salience,
            )
        )
    for item in out:
        item.manchester = to_manchester(item)
    return out


def clashes(instances: list[Instance], disjoint: set[tuple[str, str]]) -> list[Instance]:
    """Same source, overlapping interval, disjoint classes. Both are withheld."""
    bad: list[Instance] = []
    for i, left in enumerate(instances):
        for right in instances[i + 1 :]:
            if left.source_slice_id != right.source_slice_id:
                continue
            pair = tuple(sorted((left.class_iri, right.class_iri)))
            if pair not in disjoint and (left.class_iri, right.class_iri) not in disjoint:
                if (right.class_iri, left.class_iri) not in disjoint:
                    continue
            bad.extend([left, right])
    return bad


def verify_render(
    instances: list[Instance],
    *,
    disjoint: set[tuple[str, str]],
    reasoner: Reasoner | None,
) -> list[Instance]:
    """Return the instances HermiT may keep. Missing reasoner raises."""
    if reasoner is None:
        raise RuntimeError(GURU_REASONER)
    withheld = {id(item) for item in clashes(instances, disjoint)}
    kept = [item for item in instances if id(item) not in withheld]
    if not kept:
        return []
    try:
        reasoner(kept)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"{GURU_REASONER}\n  {exc}") from exc
    return kept


def merge(previous: Schema, admitted: list[Instance]) -> Schema:
    """Same individual and class increments the proof count and keeps both narratives."""
    by_key = {(item.individual_iri, item.class_iri): item for item in previous.instances}
    for item in admitted:
        key = (item.individual_iri, item.class_iri)
        prior = by_key.get(key)
        if prior is None:
            by_key[key] = item
            continue
        if item.narrative not in prior.narrative:
            prior.narrative = f"{prior.narrative} {item.narrative}"
            prior.manchester = to_manchester(prior)
        prior.proof_count += 1
        prior.salience = max(prior.salience, item.salience)
        if item.valid_to > prior.valid_to:
            prior.valid_to = item.valid_to
    return Schema(instances=list(by_key.values()))


def temporal_region_iri() -> str:
    return TEMPORAL_REGION
