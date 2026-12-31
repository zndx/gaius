"""Map a salient claim onto a class the TBox already has.

The ontology is coherence. It does not decide which raw entry is kept.
A claim that matches no class is quarantined. The narrative stays the
source prose, with the class label wrapped in only when the prose does
not already say it.
"""

from __future__ import annotations

from gaius.engine.services.ontology_buffer.models import Claim, ClassRef, Quarantine


def structure_claim(claim: Claim, index: list[ClassRef]) -> Claim | Quarantine:
    match = _best(claim.text, index)
    if match is None:
        return Quarantine(
            source_id=claim.source_id,
            buffer=claim.buffer,
            text=claim.text,
            reason="no class in the certified vocabulary is named by this text",
        )
    claim.class_iri = match.iri
    claim.class_label = match.label
    claim.narrative = _wrap(claim.text, match.label)
    return claim


def _best(text: str, index: list[ClassRef]) -> ClassRef | None:
    folded = text.casefold()
    found = [ref for ref in index if ref.label and ref.label.casefold() in folded]
    if not found:
        return None
    found.sort(key=lambda ref: len(ref.label), reverse=True)
    return found[0]


def _wrap(text: str, label: str) -> str:
    body = " ".join((text or "").split())
    if not body:
        body = "The sample has no prose."
    if label.casefold() in body.casefold():
        return body
    return f"{body} This is structured as a {label}."
