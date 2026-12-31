"""The rings are the buffer. Salience retains. HermiT gates the schema."""

from datetime import datetime, timezone

import pytest

from gaius.engine.services.ontology_buffer.cycle import advance_schema, schema_passages, write_printing
from gaius.engine.services.ontology_buffer.manchester import printing
from gaius.engine.services.ontology_buffer.models import ClassRef, Instance, RawEntry
from gaius.engine.services.ontology_buffer.register import DualRegister
from gaius.engine.services.ontology_buffer.rings import RING_ORDER, RawRing
from gaius.engine.services.ontology_buffer.verify import verify_render
from gaius.engine.services.ontology_buffer.warehouse import kudu_tuples

NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
PROSPECT = ClassRef(iri="https://signals.zndx.org/sdg#ProspectRole", label="prospect")
CONTINUANT = ClassRef(iri="https://signals.zndx.org/sdg#MaterialEntity", label="material")


def _entry(name: str, text: str, salience: float = 0.5) -> RawEntry:
    return RawEntry(id=name, buffer=name, text=text, at=NOW, salience=salience)


def test_round_robin_takes_one_salient_entry_from_each_ring() -> None:
    rings = {name: RawRing(name, capacity=8) for name in RING_ORDER}
    for name in RING_ORDER:
        rings[name].add(_entry(f"{name}-low", "low", 0.1))
        rings[name].add(_entry(name, "high", 0.9))
    taken = DualRegister().sample(rings)
    assert [claim.source_id for claim in taken] == list(RING_ORDER)


def test_a_ring_will_not_drop_an_unsliced_entry() -> None:
    ring = RawRing("prospects", capacity=1)
    ring.add(_entry("keep", "a prospect note", 0.2))
    with pytest.raises(RuntimeError, match="UNSLICED"):
        ring.add(_entry("new", "another prospect note", 0.9))
    assert {item.id for item in ring.entries} == {"keep", "new"}


def test_unknown_prose_is_quarantined_and_the_schema_stays_empty() -> None:
    register, quarantined = advance_schema(
        [_entry("prospects", "nothing in the vocabulary", 0.8)],
        index=[PROSPECT],
        reasoner=lambda _instances: None,
        render_now=True,
    )
    assert register.schema.instances == []
    assert quarantined and quarantined[0].source_id == "prospects"


def test_a_consistent_render_keeps_the_narrative_around_the_class() -> None:
    register, quarantined = advance_schema(
        [_entry("prospects", "A prospect in the biotech sleeve.", 0.7)],
        index=[PROSPECT],
        reasoner=lambda _instances: None,
        render_now=True,
    )
    assert quarantined == []
    item = register.schema.instances[0]
    assert item.class_iri == PROSPECT.iri
    assert "prospect" in item.narrative.casefold()
    assert "biotech" in item.narrative.casefold()
    page = printing(register.schema.instances)
    assert "source: slice:prospects" in page
    assert "landscape.md" not in page
    passages = schema_passages(register.schema)
    assert passages[0].origin == "slice:prospects"
    row = kudu_tuples(register.schema.instances, now=NOW)[0]
    assert row[3] == PROSPECT.iri
    assert row[13] == item.narrative


def test_a_disjoint_pair_does_not_swap() -> None:
    left = Instance(
        individual_iri="ex:a",
        class_iri=PROSPECT.iri,
        class_label="prospect",
        narrative="A prospect and a material thing in one breath.",
        relation_iri="https://signals.zndx.org/sdg#effectiveDuring",
        object_iri="ex:tr",
        valid_from=NOW,
        valid_to=NOW,
        source_slice_id="same",
        buffer="prospects",
        proof_count=1,
        salience=0.4,
    )
    right = Instance(
        individual_iri="ex:b",
        class_iri=CONTINUANT.iri,
        class_label="material",
        narrative="A prospect and a material thing in one breath.",
        relation_iri=left.relation_iri,
        object_iri="ex:tr2",
        valid_from=NOW,
        valid_to=NOW,
        source_slice_id="same",
        buffer="prospects",
        proof_count=1,
        salience=0.4,
    )
    called = {"n": 0}

    def _reasoner(_instances: list[Instance]) -> None:
        called["n"] += 1

    kept = verify_render(
        [left, right],
        disjoint={(PROSPECT.iri, CONTINUANT.iri)},
        reasoner=_reasoner,
    )
    assert kept == []
    assert called["n"] == 0


def test_the_printing_is_not_an_origin(tmp_path) -> None:
    from gaius.engine.services.ontology_buffer.models import Schema

    omn, page = write_printing(tmp_path, Schema())
    text = page.read_text(encoding="utf-8")
    assert omn.name == "schema.omn"
    assert "not evidence" in text
    assert "landscape.md" not in text


def test_a_missing_reasoner_does_not_swap() -> None:
    item = Instance(
        individual_iri="ex:a",
        class_iri=PROSPECT.iri,
        class_label="prospect",
        narrative="A prospect remains unverified without HermiT.",
        relation_iri="https://signals.zndx.org/sdg#effectiveDuring",
        object_iri="ex:tr",
        valid_from=NOW,
        valid_to=NOW,
        source_slice_id="s",
        buffer="prospects",
        proof_count=1,
        salience=0.5,
    )
    with pytest.raises(RuntimeError, match="NOREASONER"):
        verify_render([item], disjoint=set(), reasoner=None)


def test_certified_vocabulary_refuses_a_minted_class() -> None:
    from gaius.agents.theta.tbox import CERTIFIED_OWL, class_verbalizations

    if not CERTIFIED_OWL.is_file():
        pytest.fail(f"certified TBox missing at {CERTIFIED_OWL}")
    labels = {item.label.casefold() for item in class_verbalizations()}
    assert "notarealsdgclass999" not in labels


def test_hermit_accepts_or_refuses_closed() -> None:
    from gaius.engine.services.ontology_buffer.hermit import hermit_reasoner

    item = Instance(
        individual_iri="ex:a",
        class_iri=PROSPECT.iri,
        class_label="prospect",
        narrative="A prospect is the prose HermiT is asked to check.",
        relation_iri="https://signals.zndx.org/sdg#effectiveDuring",
        object_iri="ex:tr",
        valid_from=NOW,
        valid_to=NOW,
        source_slice_id="s",
        buffer="prospects",
        proof_count=1,
        salience=0.5,
    )
    try:
        hermit_reasoner([item])
    except RuntimeError as exc:
        assert "NOREASONER" in str(exc)
