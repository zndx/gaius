"""One advance of the rings: sample by salience, render, verify, then swap."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from gaius.engine.services.ontology_buffer.agent import agent_refine, menu_for
from gaius.engine.services.ontology_buffer.hermit import hermit_reasoner
from gaius.engine.services.ontology_buffer.manchester import document, printing
from gaius.engine.services.ontology_buffer.models import (
    ClassRef,
    Quarantine,
    RawEntry,
    Schema,
)
from gaius.engine.services.ontology_buffer.register import DualRegister
from gaius.engine.services.ontology_buffer.rings import RING_ORDER, RawRing
from gaius.engine.services.ontology_buffer.verify import instances_of, merge, verify_render


async def advance_schema(
    entries: list[RawEntry],
    *,
    register: DualRegister | None = None,
    index: list[ClassRef],
    disjoint: set[tuple[str, str]] | None = None,
    reasoner: Callable | None = None,
    slicer: Callable[[RawEntry], None] | None = None,
    structurer: Callable | None = None,
    complete: Callable | None = None,
    now: datetime | None = None,
    render_now: bool = False,
) -> tuple[DualRegister, list[Quarantine]]:
    """Sample by salience. The agent expresses each frozen claim, then refines it.

    ``structurer(claim, menu)`` may be sync or async. When it is omitted, the
    heavy local model runs both passes. A missing reasoner does not swap.
    """
    moment = now or datetime.now(timezone.utc)
    register = register or DualRegister()
    rings = _rings(entries, slicer)
    pairs = disjoint or set()
    checker = reasoner if reasoner is not None else hermit_reasoner
    writer = structurer or _default_structurer(complete)
    quarantined = (
        await _commit(register, index, pairs, checker, writer, moment)
        if register.render_lane else []
    )
    register.sample(rings)
    if not register.render_lane and register.append_lane:
        register.freeze()
    if render_now and register.render_lane:
        quarantined.extend(await _commit(register, index, pairs, checker, writer, moment))
    return register, quarantined


def _default_structurer(complete: Callable | None):
    if complete is None:
        from gaius.engine.services.ontology_buffer.agent import GURU_AGENT

        async def _missing(_claim, _menu):
            raise RuntimeError(f"{GURU_AGENT}\n  no complete callable was given")

        return _missing

    async def _write(claim, menu):
        return await agent_refine(claim, menu, complete=complete)

    return _write


async def _commit(register, index, disjoint, reasoner, structurer, moment) -> list[Quarantine]:
    quarantined: list[Quarantine] = []
    admitted = []
    for claim in list(register.render_lane):
        menu = menu_for(claim.text, index)
        structured = structurer(claim, menu)
        if inspect.isawaitable(structured):
            structured = await structured
        if isinstance(structured, Quarantine):
            quarantined.append(structured)
        else:
            admitted.append(structured)
    if not admitted:
        register.lanes[1 - register.append_at] = []
        return quarantined
    instances = instances_of(admitted, now=moment)
    kept = verify_render(instances, disjoint=disjoint, reasoner=reasoner)
    register.schema = merge(register.schema, kept)
    register.lanes[1 - register.append_at] = []
    return quarantined


def schema_passages(schema: Schema):
    """Passages the portfolio cycle may cite. Origins are source slices."""
    from gaius.engine.services.portfolio.aperture import Passage, tokens_ordered

    passages = []
    for item in schema.instances:
        shown = (
            f"class: {item.class_label}\n"
            f"class_iri: {item.class_iri}\n"
            f"source: slice:{item.source_slice_id}\n"
            f"{item.narrative}"
        )
        passages.append(
            Passage(
                origin=f"slice:{item.source_slice_id}",
                buffer=item.buffer,
                kind="schema",
                when=item.valid_from,
                compacted=False,
                shown=shown,
                symbols=tuple(tokens_ordered(shown)),
            )
        )
    return passages


def write_printing(root: Path, schema: Schema) -> tuple[Path, Path]:
    """Manchester is the structured form. The markdown file is only a printing."""
    aperture = root / "current" / "aperture"
    aperture.mkdir(parents=True, exist_ok=True)
    omn = aperture / "schema.omn"
    page = aperture / "landscape.md"
    omn.write_text(document(schema.instances), encoding="utf-8")
    page.write_text(printing(schema.instances), encoding="utf-8")
    return omn, page


def _rings(
    entries: list[RawEntry],
    slicer: Callable[[RawEntry], None] | None,
) -> dict[str, RawRing]:
    rings = {name: RawRing(name, slicer=slicer) for name in RING_ORDER}
    for entry in entries:
        ring = rings.get(entry.buffer)
        if ring is None:
            continue
        ring.add(entry)
    return rings
