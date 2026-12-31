"""The rings are the buffer. An agent writes the SDG form. HermiT gates it."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gaius.engine.services.ontology_buffer.agent import accept_proposal
from gaius.engine.services.ontology_buffer.cycle import advance_schema, schema_passages, write_printing
from gaius.engine.services.ontology_buffer.manchester import printing
from gaius.engine.services.ontology_buffer.models import ClassRef, Claim, Instance, Quarantine, RawEntry
from gaius.engine.services.ontology_buffer.register import DualRegister
from gaius.engine.services.ontology_buffer.rings import RING_ORDER, RawRing
from gaius.engine.services.ontology_buffer.verify import verify_render
from gaius.engine.services.ontology_buffer.warehouse import kudu_tuples

NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
PROSPECT = ClassRef(iri="https://signals.zndx.org/sdg#ProspectRole", label="prospect")
CONTINUANT = ClassRef(iri="https://signals.zndx.org/sdg#MaterialEntity", label="material")


def _entry(name: str, text: str, salience: float = 0.5) -> RawEntry:
    return RawEntry(id=name, buffer=name, text=text, at=NOW, salience=salience, judged=True)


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


def _agent(claim: Claim, menu: list[ClassRef]) -> Claim | Quarantine:
    if "decline" in claim.text:
        return Quarantine(claim.source_id, claim.buffer, claim.text, "declined")
    ref = menu[0]
    claim.class_iri = ref.iri
    claim.class_label = ref.label
    claim.narrative = f"The organic farmland note is a {ref.label}. Cash flow stays in view."
    return claim


def test_unknown_prose_is_quarantined_and_the_schema_stays_empty() -> None:
    register, quarantined = asyncio.run(advance_schema(
        [_entry("prospects", "please decline this sample", 0.8)],
        index=[PROSPECT],
        reasoner=lambda _instances: None,
        structurer=_agent,
        render_now=True,
    ))
    assert register.schema.instances == []
    assert quarantined and quarantined[0].source_id == "prospects"


def test_two_passes_keep_the_refined_narrative() -> None:
    from gaius.engine.services.ontology_buffer.agent import agent_refine

    async def _complete(prompt: str) -> str:
        if "Draft narrative" in prompt:
            return (
                '{"class_iri":"https://signals.zndx.org/sdg#ProspectRole",'
                '"narrative":"Organic farmland funded as a cash-flow ETF is a prospect, and the second pass keeps the farm."}'
            )
        return (
            '{"class_iri":"https://signals.zndx.org/sdg#ProspectRole",'
            '"narrative":"Organic farmland is a prospect."}'
        )

    claim = Claim("s", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.6)
    result = asyncio.run(agent_refine(claim, [PROSPECT], complete=_complete))
    assert isinstance(result, Claim)
    assert "second pass" in result.narrative
    assert "farmland" in result.narrative


def test_the_agent_can_name_a_class_the_harvest_did_not_spell() -> None:
    refused = accept_proposal(
        Claim("s", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.6),
        [PROSPECT],
        '{"class_iri":"https://signals.zndx.org/sdg#ProspectRole","narrative":"A prospect."}',
    )
    assert isinstance(refused, Quarantine)
    admitted = accept_proposal(
        Claim("s", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.6),
        [PROSPECT],
        '{"class_iri":"https://signals.zndx.org/sdg#ProspectRole",'
        '"narrative":"Organic farmland funded like a cash-flow ETF is a prospect."}',
    )
    assert isinstance(admitted, Claim)
    assert "farmland" in admitted.narrative
    minted = accept_proposal(
        Claim("s", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.6),
        [PROSPECT],
        '{"class_iri":"https://example.test#Invented","narrative":"Organic farmland is a prospect."}',
    )
    assert isinstance(minted, Quarantine)


def test_a_consistent_render_keeps_the_narrative_around_the_class() -> None:
    register, quarantined = asyncio.run(advance_schema(
        [_entry("prospects", "Organic farmland and a cash-flow ETF.", 0.7)],
        index=[PROSPECT],
        reasoner=lambda _instances: None,
        structurer=_agent,
        render_now=True,
    ))
    assert quarantined == []
    item = register.schema.instances[0]
    assert item.class_iri == PROSPECT.iri
    assert "prospect" in item.narrative.casefold()
    assert "farmland" in item.narrative.casefold()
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


def test_local_harnesses_are_the_blacksmiths() -> None:
    from gaius.engine.services.ontology_buffer.forge import forge_harness_key

    assert forge_harness_key("prime-agent") == "prime-agent"
    assert forge_harness_key("grok-build") == "grok-build"
    assert forge_harness_key("thinking") == "thinking"
    facade = "http://127.0.0.1:9890/v1"
    assert forge_harness_key(
        "vibe", vibe_args=f"--base-url {facade}", facade=facade,
    ) == "vibe"
    with pytest.raises(RuntimeError, match="BADHARNESS"):
        forge_harness_key("grok")
    with pytest.raises(RuntimeError, match="BADHARNESS"):
        forge_harness_key("vibe", vibe_args="--model mistral-large", facade=facade)


def test_the_session_may_repair_once_and_a_kb_note_stays_on_the_lane(tmp_path) -> None:
    omn_good = (
        "Individual: <https://signals.zndx.org/sdg/aperture#farm>\n"
        "  Types: <https://signals.zndx.org/sdg#ProspectRole>\n"
        "  Facts: <https://signals.zndx.org/sdg#effectiveDuring> "
        "<https://signals.zndx.org/sdg/aperture#tr-farm>\n"
        '  Annotations: rdfs:comment "Organic farmland funded as a cash-flow ETF is a prospect."\n'
    )
    omn_bad = omn_good.replace("is a prospect.", "is a prospect. BROKEN")

    class Session:
        def __init__(self) -> None:
            self.prompts = 0

        async def prompt(self, _message: str) -> str:
            self.prompts += 1
            forge = tmp_path / "current" / "aperture" / "forge"
            body = omn_bad if self.prompts == 1 else omn_good
            (forge / "schema" / "schema.omn").write_text(body, encoding="utf-8")
            (forge / "salience" / "judgments").mkdir(parents=True, exist_ok=True)
            (forge / "salience" / "judgments" / "farm.md").write_text(
                "id: farm\n"
                "score: 0.82\n"
                "competes_with: the held energy names already in the schema\n"
                "reason: The farmland note is not attended yet and it changes which real asset the schema holds.\n",
                encoding="utf-8",
            )
            (forge / "lanes" / "append" / "kb.md").write_text(
                "---\nid: kb1\nbuffer: kb\nsalience: 0.4\n"
                "at: 2026-12-31T00:00:00+00:00\n"
                "kb: current/prospects/xom/synthesis.md\n"
                "---\nExxon context from the knowledge base.\n",
                encoding="utf-8",
            )
            return "forged"

        async def close(self) -> None:
            return None

    def _reasoner(instances: list[Instance]) -> None:
        if any("BROKEN" in item.narrative for item in instances):
            raise RuntimeError("inconsistent")

    session = Session()
    register, _quarantine = asyncio.run(advance_schema(
        [RawEntry("farm", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.8)],
        index=[PROSPECT],
        reasoner=_reasoner,
        session=session,
        forge_root=tmp_path,
    ))
    assert session.prompts == 2
    assert register.schema.instances[0].class_iri == PROSPECT.iri
    assert any("current/prospects/xom/synthesis.md" in claim.text for claim in register.append_lane)


def test_a_second_hermit_rejection_does_not_swap(tmp_path) -> None:
    omn = (
        "Individual: <https://signals.zndx.org/sdg/aperture#farm>\n"
        "  Types: <https://signals.zndx.org/sdg#ProspectRole>\n"
        "  Facts: <https://signals.zndx.org/sdg#effectiveDuring> "
        "<https://signals.zndx.org/sdg/aperture#tr-farm>\n"
        '  Annotations: rdfs:comment "Organic farmland is a prospect. BROKEN"\n'
    )

    class Session:
        def __init__(self) -> None:
            self.prompts = 0

        async def prompt(self, _message: str) -> str:
            self.prompts += 1
            forge = tmp_path / "current" / "aperture" / "forge"
            (forge / "schema" / "schema.omn").write_text(omn, encoding="utf-8")
            (forge / "salience" / "judgments").mkdir(parents=True, exist_ok=True)
            (forge / "salience" / "judgments" / "farm.md").write_text(
                "id: farm\n"
                "score: 0.4\n"
                "competes_with: the farmland note already staged in the schema\n"
                "reason: The note repeats an asset the schema already attends and should not displace it.\n",
                encoding="utf-8",
            )
            return "still broken"

    register, quarantined = asyncio.run(advance_schema(
        [RawEntry("farm", "prospects", "Organic farmland stays in the harvest.", NOW, 0.8)],
        index=[PROSPECT],
        reasoner=lambda _instances: (_ for _ in ()).throw(RuntimeError("inconsistent")),
        session=Session(),
        forge_root=tmp_path,
    ))
    assert register.schema.instances == []
    assert quarantined


def test_an_unjudged_sample_is_not_attended_and_a_bare_score_is_not_a_judgment() -> None:
    ring = RawRing("prospects", capacity=4)
    ring.add(RawEntry("old", "prospects", "already judged", NOW, 0.2, judged=True))
    ring.add(RawEntry("new", "prospects", "not judged yet", NOW, 0.99, judged=False))
    assert ring.salient(set()).id == "old"


def test_a_reasoned_salience_is_what_the_schema_keeps(tmp_path) -> None:
    from gaius.engine.services.ontology_buffer.forge import materialize, read_judgments, read_schema

    entry = RawEntry("farm", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.0)
    forge = materialize(tmp_path, [entry], [PROSPECT])
    assert "unjudged" in (forge / "rings" / "prospects" / "farm.md").read_text(encoding="utf-8")
    rubric = forge / "salience" / "RUBRIC.md"
    assert "instead of" in rubric.read_text(encoding="utf-8")
    rubric.write_text(rubric.read_text(encoding="utf-8") + "\nA farmland note competes with held energy names.\n", encoding="utf-8")
    judgments_dir = forge / "salience" / "judgments"
    (judgments_dir / "short.md").write_text(
        "id: short\nscore: 0.9\ncompetes_with: nothing\nreason: short\n",
        encoding="utf-8",
    )
    (judgments_dir / "farm.md").write_text(
        "id: farm\nscore: 0.82\n"
        "competes_with: the held energy names\n"
        "reason: The farmland note changes which real asset the schema attends.\n",
        encoding="utf-8",
    )
    again = materialize(tmp_path, [entry], [PROSPECT])
    assert "farmland note competes" in (again / "salience" / "RUBRIC.md").read_text(encoding="utf-8")
    assert (again / "salience" / "judgments" / "farm.md").is_file()
    judgments = read_judgments(again)
    assert "short" not in judgments
    assert judgments["farm"].score == 0.82
    (forge / "schema" / "schema.omn").write_text(
        "Individual: <https://signals.zndx.org/sdg/aperture#farm>\n"
        "  Types: <https://signals.zndx.org/sdg#ProspectRole>\n"
        "  Facts: <https://signals.zndx.org/sdg#effectiveDuring> "
        "<https://signals.zndx.org/sdg/aperture#tr-farm>\n"
        '  Annotations: rdfs:comment "Organic farmland funded as a cash-flow ETF is a prospect."\n',
        encoding="utf-8",
    )
    instances, bad = read_schema(forge, [PROSPECT])
    assert bad == []
    assert instances[0].salience == 0.82


def test_structuring_does_not_call_scheduler_complete() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "gaius" / "engine" / "services" / "ontology_buffer"
    text = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
    assert "Scheduler" not in text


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
