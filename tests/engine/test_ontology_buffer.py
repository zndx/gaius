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
            _judge(forge / "rings" / "prospects" / "farm.md", "0.82",
                   "the held energy names already in the schema",
                   "The farmland note is not attended yet and it changes which real asset the schema holds.")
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
            _judge(forge / "rings" / "prospects" / "farm.md", "0.4",
                   "the farmland note already staged in the schema",
                   "The note repeats an asset the schema already attends and should not displace it.")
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
    from gaius.engine.services.ontology_buffer.forge import (
        materialize,
        read_judgments,
        read_schema,
        record_antecedent,
    )

    entry = RawEntry("farm", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.0)
    forge = materialize(tmp_path, [entry], [PROSPECT], bodies=True)
    note = forge / "rings" / "prospects" / "farm.md"
    assert "unjudged" in note.read_text(encoding="utf-8")
    rubric = forge.parent / "salience" / "RUBRIC.md"
    before = rubric.read_text(encoding="utf-8")
    assert "instead of" in before
    _judge(note, "0.2", "nothing", "short")
    _judge(note, "0.82", "the held energy names",
           "The farmland note changes which real asset the schema attends.")
    bare = forge / "rings" / "ambient" / "bare.md"
    bare.write_text(
        "---\nid: bare\nbuffer: ambient\nsalience: 0.9\n"
        "competes_with: nothing\nreason: short\n---\nno real judgment\n",
        encoding="utf-8",
    )
    judgments = read_judgments(forge)
    assert "bare" not in judgments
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
    rubric.write_text(before + "\nA farmland note competes with held energy names.\n", encoding="utf-8")
    record_antecedent(forge, before)
    again = materialize(tmp_path, [entry], [PROSPECT], bodies=True)
    kept = (again.parent / "salience" / "RUBRIC.md").read_text(encoding="utf-8")
    assert "farmland note competes" in kept
    antecedents = list((again.parent / "salience" / "antecedents").glob("*.md"))
    assert len(antecedents) == 1
    assert "instead of" in antecedents[0].read_text(encoding="utf-8")
    assert not (again / "salience").exists()
    assert "unjudged" in (again / "rings" / "prospects" / "farm.md").read_text(encoding="utf-8")


def _judge(path: Path, score: str, competes: str, reason: str) -> None:
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\nid: {path.stem}\nbuffer: prospects\nsalience: unjudged\n"
            "at: 2026-12-31T00:00:00+00:00\n---\n"
            "Organic farmland and a cash-flow ETF.\n",
            encoding="utf-8",
        )
    text = path.read_text(encoding="utf-8")
    header, body = text.split("\n---\n", 1)
    lines = [
        line for line in header.splitlines()
        if not line.startswith(("salience:", "competes_with:", "reason:"))
    ]
    lines.extend([
        f"salience: {score}",
        f"competes_with: {competes}",
        f"reason: {reason}",
    ])
    prose = body if reason in body else body.rstrip() + "\n" + reason + "\n"
    path.write_text("\n".join(lines) + "\n---\n" + prose, encoding="utf-8")


def test_an_observation_zettel_chains_prev_and_next(tmp_path) -> None:
    from gaius.engine.services.ontology_buffer.models import Instance
    from gaius.engine.services.ontology_buffer.warehouse import iceberg_rows, kudu_tuples
    from gaius.engine.services.ontology_buffer.zettel import chain_zettel

    first, prev, _nxt = chain_zettel(
        tmp_path,
        [
            {
                "title": "Farmland",
                "prose": "Organic farmland is a prospect because it changes what the schema attends.",
                "salience": 0.82,
                "kind": "prospect",
            },
            {
                "title": "Grid",
                "prose": "A regional grid changes which network the schema attends.",
                "salience": 0.64,
                "kind": "network",
            },
        ],
        now=NOW,
    )
    text = first.read_text(encoding="utf-8")
    assert prev == ""
    assert text.startswith("[[current/aperture]]\nprev: \nnext:\n")
    assert first.name.endswith("_observations_cycle.md")
    assert "# Observations Cycle - 00:00:00" in text
    assert "ontology: external/sdg-corpora/ontology/sdg-ontology.owl" in text
    assert "extensions: external/sdg-corpora/ontology/extensions" in text
    assert "observations: 2" in text
    assert "## 1. Farmland" in text
    assert "## 2. Grid" in text
    assert "**Type:** prospect | **Salience:** 0.82" in text
    assert "**Type:** network | **Salience:** 0.64" in text
    assert "because it changes" in text
    later = NOW.replace(hour=1)
    second, prev2, _ = chain_zettel(
        tmp_path,
        [{"title": "Later", "prose": "A later observation.", "salience": 0.4, "kind": "prospect"}],
        now=later,
    )
    assert prev2 == first.relative_to(tmp_path).as_posix()
    assert f"next: [[{second.relative_to(tmp_path).as_posix()}]]" in first.read_text(encoding="utf-8")
    item = Instance(
        individual_iri="ex:a", class_iri=PROSPECT.iri, class_label="prospect",
        narrative="Organic farmland is a prospect because it changes what the schema attends.",
        relation_iri="https://signals.zndx.org/sdg#effectiveDuring", object_iri="ex:tr",
        valid_from=NOW, valid_to=NOW, source_slice_id="farm", buffer="prospects",
        proof_count=1, salience=0.8, prev_path=prev2, next_path="",
    )
    assert kudu_tuples([item], now=NOW)[0][-2] == prev2
    assert iceberg_rows([item], now=NOW)[0]["prev_path"] == prev2


def test_a_thought_on_the_stream_is_not_shortened() -> None:
    from gaius.engine.services.ontology_buffer.stream import publish, subscribe, unsubscribe

    queue = subscribe()
    try:
        publish(kind="reasoning", text="z" * 9000, phase="thought")
        event = queue.get_nowait()
    finally:
        unsubscribe(queue)
    assert len(event["text"]) == 9000


def test_overwatch_pages_the_activity_log_instead_of_receiving_it(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.alert import judge_snapshot
    from gaius.engine.services.ontology_buffer.trace import outline, read

    forge = tmp_path / "current" / "aperture" / "forge"
    forge.mkdir(parents=True)
    (forge / "activity.md").write_text(
        "2027-01-01T00:00:00+00:00 thought: " + ("q" * 9000) + "\n",
        encoding="utf-8",
    )
    snapshot = judge_snapshot(tmp_path)
    assert "resource" in snapshot
    assert "q" * 100 not in snapshot
    head = outline(tmp_path, limit=5)["results"][0]
    assert len(head["head"]) <= 160
    assert len(read(tmp_path, 0)["text"]) == 9000


def test_the_next_opening_starts_with_the_latest_framing(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.alert import record_framing
    from gaius.engine.services.ontology_buffer.forge import FORGE_PROMPT, _fill

    record_framing(tmp_path, {
        "blind": ["grepped the tree for effectiveDuring"],
        "add": ["The post-session gate reasons the extension alone. Do not import the canonical ontology into the reasoner world."],
        "drop": ["Hunt for a HermiT jar before you write."],
    })
    forge = tmp_path / "current" / "aperture" / "forge"
    forge.mkdir(parents=True)
    opening = _fill(FORGE_PROMPT, forge)
    assert opening.startswith("Prior Overwatch framing")
    assert "reasons the extension alone" in opening.split("\n\n", 1)[0]


def _candidate_opening() -> str:
    body = "\n".join((
        "You are the ontological blacksmith for this scratchpad.",
        "list_buffer, sample_buffer, and read_buffer are MCP tools on the gaius connection.",
        "Do not load sdg-ontology.owl into the reasoner world, and do not Import <https://signals.zndx.org/sdg>.",
        "Java and HermiT are provided by devenv.",
        "Give the individual the fact sdg:effectiveDuring pointing at a temporal region.",
        "THE SEALED OPENING states the gate world before any search.",
        "Read the rubric at {rubric} before you score anything.",
        "Scratchpad:",
        "{forge}",
    ))
    pad = "Keep the harvested facts in the observation. "
    while len(body) < 400:
        body += pad
    return body


def test_a_sealed_opening_replaces_the_code_prompt(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.alert import (
        accept_opening,
        store_opening_draft,
    )
    from gaius.engine.services.ontology_buffer.forge import FORGE_PROMPT, _fill
    from gaius.engine.services.ontology_buffer.trace import opening_view

    stored = store_opening_draft(tmp_path, _candidate_opening())
    forge = tmp_path / "current" / "aperture" / "forge"
    forge.mkdir(parents=True)
    before = _fill(FORGE_PROMPT, forge)
    assert "THE SEALED OPENING" not in before
    assert before.startswith("You are the ontological blacksmith for this scratchpad.")
    accept_opening(tmp_path, stored["stamp"])
    opening = _fill(FORGE_PROMPT, forge)
    assert "THE SEALED OPENING" in opening
    assert str(forge) in opening
    assert "{forge}" not in opening
    assert "List it with list_buffer and pull the rows" not in opening
    viewed = opening_view(tmp_path)
    assert viewed["applied"] is True
    assert "THE SEALED OPENING" in viewed["applied_opening"]


def test_a_broken_opening_seal_stops_the_forge(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.alert import (
        accept_opening,
        store_opening_draft,
    )
    from gaius.engine.services.ontology_buffer.forge import FORGE_PROMPT, _fill

    stored = store_opening_draft(tmp_path, _candidate_opening())
    accept_opening(tmp_path, stored["stamp"])
    live = tmp_path / "current" / "aperture" / "framing" / "opening.md"
    live.write_text(live.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")
    forge = tmp_path / "current" / "aperture" / "forge"
    with pytest.raises(RuntimeError, match="BADOPENING"):
        _fill(FORGE_PROMPT, forge)


def test_opening_write_refuses_a_prompt_that_drops_a_pin(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.alert import store_opening_draft

    refused = store_opening_draft(tmp_path, "x" * 500)
    assert refused["stamp"] == ""
    assert "list_buffer" in refused["error"]
    assert not (tmp_path / "current" / "aperture" / "framing" / "opening.draft.md").exists()
    banned = store_opening_draft(
        tmp_path, _candidate_opening() + "\nUse Scheduler/complete.\n"
    )
    assert banned["stamp"] == ""
    assert "Scheduler/complete" in banned["error"]


def test_aperture_reads_stay_in_the_tree_and_off_the_activity_log(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.trace import aperture_list, aperture_read

    forge = tmp_path / "current" / "aperture" / "forge"
    (forge / "schema").mkdir(parents=True)
    (forge / "activity.md").write_text(
        "2027-01-01T00:00:00+00:00 thought: secret trace\n",
        encoding="utf-8",
    )
    (forge / "schema" / "schema.omn").write_text("Class: ShiftHandoffBriefing\n", encoding="utf-8")
    listed = aperture_list(tmp_path)
    activity = next(row for row in listed["results"] if row["path"] == "forge/activity.md")
    assert activity["page"] == "trace_read"
    refused = aperture_read(tmp_path, "forge/activity.md")
    assert refused["text"] == ""
    assert "trace_read" in refused["error"]
    escaped = aperture_read(tmp_path, "../wave.json")
    assert escaped["text"] == ""
    page = aperture_read(tmp_path, "forge/schema/schema.omn")
    assert "ShiftHandoffBriefing" in page["text"]


def test_gate_read_pages_one_allowlisted_module() -> None:
    from gaius.engine.services.ontology_buffer.trace import gate_read

    page = gate_read("hermit.py", limit=40)
    assert "HermiT" in page["text"]
    assert page["lines"] > 40
    assert page["truncated"] is True
    refused = gate_read("../models.py")
    assert refused["text"] == ""


def test_trace_search_pages_with_an_offset(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.trace import search

    forge = tmp_path / "current" / "aperture" / "forge"
    forge.mkdir(parents=True)
    (forge / "activity.md").write_text(
        "2027-01-01T00:00:01+00:00 thought: needle one\n"
        "2027-01-01T00:00:02+00:00 thought: needle two\n"
        "2027-01-01T00:00:03+00:00 thought: other\n",
        encoding="utf-8",
    )
    first = search(tmp_path, "needle", limit=1, offset=0)
    second = search(tmp_path, "needle", limit=1, offset=1)
    assert first["results"][0]["n"] == 0
    assert second["results"][0]["n"] == 1


def test_overwatch_file_access_stays_inside_its_roots(tmp_path: Path) -> None:
    from gaius.acp.client import path_within

    root = tmp_path / "aperture"
    inside = root / "forge" / "schema" / "schema.omn"
    inside.parent.mkdir(parents=True)
    inside.write_text("Class: Example\n", encoding="utf-8")
    outside = tmp_path / "secret"
    outside.write_text("no\n", encoding="utf-8")
    link = root / "escape"
    link.symlink_to(outside)
    assert path_within(str(inside), [str(root)])
    assert path_within(str(inside), [str(inside)])
    assert not path_within(str(outside), [str(root)])
    assert not path_within(str(root / ".." / "secret"), [str(root)])
    assert not path_within(str(link), [str(root)])


def test_the_buffer_index_is_a_map_and_not_the_bodies(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.forge import materialize

    entry = RawEntry("farm", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.0)
    forge = materialize(tmp_path, [entry], [PROSPECT])
    index = (forge / "rings" / "prospects" / "INDEX.md").read_text(encoding="utf-8")
    assert "farm" in index
    assert "Organic farmland" in index
    assert not (forge / "rings" / "prospects" / "farm.md").exists()
    assert (forge / "slice" / "IDS").read_text(encoding="utf-8").strip() == ""


def test_a_sample_is_the_ids_the_caller_names() -> None:
    from gaius.ir.buffer_read import MAX_SAMPLE, sample_live_buffer

    async def _run():
        return await sample_live_buffer(None, "prospects", ["not-a-uuid"])

    refused = asyncio.run(_run())
    assert "uuid" in refused["error"]
    assert MAX_SAMPLE == 4


def test_a_slice_is_one_buffer_and_stops_at_the_budget() -> None:
    from gaius.engine.services.ontology_buffer.observe import pack_slice

    entries = [
        RawEntry("a", "prospects", "word " * 20, NOW, 0.0),
        RawEntry("b", "prospects", "word " * 20, NOW, 0.0),
        RawEntry("c", "prospects", "word " * 20, NOW, 0.0),
    ]
    # 20 words is well under a large budget and over a tiny one.
    packed = pack_slice(entries, budget=estimate(entries[0].text) + estimate(entries[1].text))
    assert [item.id for item in packed] == ["a", "b"]
    whole = pack_slice([RawEntry("big", "prospects", "x" * 400, NOW, 0.0)], budget=10)
    assert [item.id for item in whole] == ["big"]
    with pytest.raises(RuntimeError, match="one buffer"):
        pack_slice([
            RawEntry("a", "prospects", "one", NOW, 0.0),
            RawEntry("b", "ambient", "two", NOW, 0.0),
        ])


def estimate(text: str) -> int:
    from gaius.engine.services.ontology_buffer.observe import estimate_tokens

    return estimate_tokens(text)


def test_harvest_opens_the_forge_and_the_book_does_not() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "gaius"
    proc = (root / "engine/services/scheduled_task_processor.py").read_text(encoding="utf-8")
    book = (root / "engine/services/portfolio/cycle.py").read_text(encoding="utf-8")
    assert proc.count("observe_after") >= 2
    assert "use_acp" not in book


def test_settled_search_is_optional_and_uses_foundry() -> None:
    from gaius.engine.services.ontology_buffer.settled import search_settled

    seen = {}

    def _dial(payload: str, _timeout: float) -> dict:
        seen["payload"] = payload
        return {"hits": [{
            "slice_id": "old",
            "narrative": "A settled farmland prospect.",
            "class_iri": PROSPECT.iri,
            "prev_path": "scratch/2026-12-30/120000_observation.md",
            "next_path": "scratch/2026-12-31/120000_observation.md",
        }]}

    hits = search_settled("farmland", dial=_dial)
    assert "search_observations" in seen["payload"]
    assert "gaius.aperture.schema" in seen["payload"]
    assert hits[0]["text"].startswith("A settled")
    assert hits[0]["prev"].startswith("scratch/")
    assert hits[0]["next"].startswith("scratch/")
    mcp = Path(__file__).resolve().parents[2].joinpath("src/gaius/mcp_server.py").read_text(encoding="utf-8")
    assert "search_settled_observations" in mcp


def test_a_reason_may_omit_the_schema() -> None:
    from gaius.engine.services.ontology_buffer.forge import FORGE_PROMPT

    assert "may not" in FORGE_PROMPT
    assert "schema/schema.omn" in FORGE_PROMPT
    assert "observation-<id>.md" in FORGE_PROMPT
    assert "QUARANTINE" not in FORGE_PROMPT
    assert "external/sdg-corpora/ontology/sdg-ontology.owl" in FORGE_PROMPT
    assert "ontology/extensions/" in FORGE_PROMPT
    assert "_observations_cycle.md" in FORGE_PROMPT
    assert "list_buffer" in FORGE_PROMPT
    assert "sample_buffer" in FORGE_PROMPT
    assert "packed to the model context" not in FORGE_PROMPT


def test_forge_activity_is_an_otel_span_while_the_session_runs(tmp_path) -> None:
    import asyncio

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from gaius.engine.services.ontology_buffer.forge import activity_callback, emit_forge_activity

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("gaius.forge")
    emit_forge_activity("thought", "The farmland stretch should be attended.", tracer=tracer)
    spans = exporter.get_finished_spans()
    assert spans[-1].name == "gaius.forge.activity"
    assert spans[-1].attributes["gaius.forge.kind"] == "thought"
    assert "farmland" in spans[-1].attributes["gaius.forge.text"]
    forge = tmp_path / "forge"
    forge.mkdir()
    callback = activity_callback(forge)
    asyncio.run(callback("tool_start", "[TOOL] search_settled_observations"))
    text = (forge / "activity.md").read_text(encoding="utf-8")
    assert "tool_start: [TOOL] search_settled_observations" in text


def test_structuring_does_not_call_scheduler_complete() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "gaius" / "engine" / "services" / "ontology_buffer"
    offenders: list[str] = []
    for path in sorted(root.glob("*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "Scheduler" in line and "OPENING_FORBIDDEN" not in line:
                offenders.append(f"{path.name}:{lineno}")
    assert offenders == []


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


_FARM_REASON = (
    "The farmland note is not attended yet and it changes which real asset the schema holds."
)
_GRID_REASON = (
    "The grid note is not attended yet and it changes which network the schema holds."
)
_FARM_OMN = (
    "Individual: <https://signals.zndx.org/sdg/aperture#farm>\n"
    "  Types: <https://signals.zndx.org/sdg#ProspectRole>\n"
    "  Facts: <https://signals.zndx.org/sdg#effectiveDuring> "
    "<https://signals.zndx.org/sdg/aperture#tr-farm>\n"
    '  Annotations: rdfs:comment "Organic farmland funded as a cash-flow ETF is a prospect."\n'
)


def _observation(path: Path, ident: str, reason: str, prose: str, type_label: str = "prospect") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nid: {ident}\nbuffer: prospects\nsalience: 0.82\n"
        f"type: {type_label}\n"
        f"at: 2026-12-31T00:00:00+00:00\nreason: {reason}\n---\n{prose}\n{reason}\n",
        encoding="utf-8",
    )
    if ident == "observation":
        ids = path.parents[2] / "slice" / "IDS"
        if ids.is_file() and not ids.read_text(encoding="utf-8").strip():
            ids.write_text("farm\n", encoding="utf-8")


def _farm_entry() -> RawEntry:
    return RawEntry("farm", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.0)


def test_a_cycle_publishes_status_and_the_wire_keeps_reasoning(tmp_path: Path) -> None:
    from gaius.engine.generated.zndx.engine.v1 import engine_pb2 as zpb
    from gaius.engine.grpc.servicers.zndx_engine_servicer import _observation_update
    from gaius.engine.services.ontology_buffer import observe as observe_mod
    from gaius.engine.services.ontology_buffer.stream import subscribe, unsubscribe

    queue = subscribe()
    try:
        observe_mod._judged.clear()

        class Session:
            async def prompt(self, _message: str) -> str:
                return "Generation STALLED. #VLLM.00000005.STALLED"

            async def close(self) -> None:
                return None

        async def alert(_record: dict) -> None:
            return None

        result = asyncio.run(observe_mod.observe_wave(
            None,
            "prospects",
            entries=[_farm_entry()],
            session=Session(),
            forge_root=tmp_path,
            index=[PROSPECT],
            reasoner=lambda _instances: None,
            alert=alert,
        ))
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
    finally:
        unsubscribe(queue)
    assert result["status"] == "failed"
    assert any(event["phase"] == "started" for event in events)
    assert any(event["phase"] == "failed" and event["terminal"] for event in events)
    wire = _observation_update(
        {"kind": "reasoning", "phase": "thought", "text": "The farmland stretch should be attended."},
        "prospects",
    )
    assert wire.kind == zpb.OBSERVATION_UPDATE_REASONING
    assert "farmland" in wire.text
    harvest = _observation_update(
        {"kind": "harvest", "phase": "observation", "text": "prospect: Organic farmland is a prospect."},
        "prospects",
    )
    assert harvest.kind == zpb.OBSERVATION_UPDATE_HARVEST
    assert harvest.buffer == "prospects"


def test_a_stalled_harvest_fails_and_alerts_overwatch(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer import observe as observe_mod

    observe_mod._judged.clear()
    alerts: list[dict] = []

    class Session:
        def __init__(self) -> None:
            self.prompts = 0

        async def prompt(self, _message: str) -> str:
            self.prompts += 1
            return "Generation STALLED: no tokens for 120s. #VLLM.00000005.STALLED #GR.00000003.NOCAP"

        async def close(self) -> None:
            return None

    async def alert(record: dict) -> None:
        alerts.append(record)

    entry = _farm_entry()
    session = Session()
    result = asyncio.run(observe_mod.observe_wave(
        None,
        "prospects",
        entries=[entry],
        session=session,
        forge_root=tmp_path,
        index=[PROSPECT],
        reasoner=lambda _instances: None,
        alert=alert,
    ))
    assert result["status"] == "failed"
    assert "NOCONSOLIDATE" in result["guru"]
    assert "quarantined" not in result
    assert session.prompts == 1
    assert entry.id not in observe_mod._judged
    assert entry.judged is False
    assert len(alerts) == 1
    assert "raw content buffers" in alerts[0]["detail"]
    assert "NOCONSOLIDATE" in alerts[0]["guru"]
    assert "#VLLM.00000005.STALLED" in alerts[0]["detail"]


def test_observations_the_session_warrants_are_a_consolidation(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer import observe as observe_mod

    observe_mod._judged.clear()
    alerts: list[dict] = []

    class Session:
        def __init__(self) -> None:
            self.prompts = 0

        async def prompt(self, _message: str) -> str:
            self.prompts += 1
            forge = tmp_path / "current" / "aperture" / "forge"
            (forge / "schema" / "schema.omn").write_text(_FARM_OMN, encoding="utf-8")
            _observation(
                forge / "lanes" / "append" / "observation.md",
                "observation",
                _FARM_REASON,
                "Organic farmland funded as a cash-flow ETF is a prospect.",
            )
            _observation(
                forge / "lanes" / "append" / "observation-grid.md",
                "observation-grid",
                _GRID_REASON,
                "A regional grid changes which network the schema attends.",
                type_label="prospect",
            )
            return "forged"

        async def close(self) -> None:
            return None

    async def alert(record: dict) -> None:
        alerts.append(record)

    result = asyncio.run(observe_mod.observe_wave(
        None,
        "prospects",
        entries=[_farm_entry()],
        session=Session(),
        forge_root=tmp_path,
        index=[PROSPECT],
        reasoner=lambda _instances: None,
        alert=alert,
    ))
    assert result["status"] == "observed"
    assert result["admitted"] == 1
    assert result["observations"] == 2
    assert alerts == []
    notes = list(tmp_path.glob("scratch/*/*_observations_cycle.md"))
    assert len(notes) == 1
    filed = notes[0].read_text(encoding="utf-8")
    assert filed.startswith("[[current/aperture]]\n")
    assert notes[0].name.endswith("_observations_cycle.md")
    assert "## 1." in filed and "## 2." in filed
    assert "**Type:** prospect" in filed
    assert "**Salience:** 0.82" in filed


def test_a_hermit_rejection_fails_the_wave(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer import observe as observe_mod

    observe_mod._judged.clear()
    alerts: list[dict] = []

    class Session:
        def __init__(self) -> None:
            self.prompts = 0

        async def prompt(self, _message: str) -> str:
            self.prompts += 1
            forge = tmp_path / "current" / "aperture" / "forge"
            (forge / "schema" / "schema.omn").write_text(
                _FARM_OMN.replace("is a prospect.", "is a prospect. BROKEN"),
                encoding="utf-8",
            )
            _observation(
                forge / "lanes" / "append" / "observation.md",
                "observation",
                _FARM_REASON,
                "Organic farmland funded as a cash-flow ETF is a prospect. BROKEN",
            )
            return "still rejected"

        async def close(self) -> None:
            return None

    async def alert(record: dict) -> None:
        alerts.append(record)

    session = Session()

    def _reject(_instances: list[Instance]) -> None:
        raise RuntimeError("inconsistent")

    result = asyncio.run(observe_mod.observe_wave(
        None,
        "prospects",
        entries=[_farm_entry()],
        session=session,
        forge_root=tmp_path,
        index=[PROSPECT],
        reasoner=_reject,
        alert=alert,
    ))
    assert session.prompts == 2
    assert result["status"] == "failed"
    assert result["admitted"] == 0
    assert len(alerts) == 1


def test_a_missing_reasoner_is_not_repaired_around(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer import observe as observe_mod

    observe_mod._judged.clear()
    alerts: list[dict] = []

    class Session:
        def __init__(self) -> None:
            self.prompts = 0

        async def prompt(self, _message: str) -> str:
            self.prompts += 1
            forge = tmp_path / "current" / "aperture" / "forge"
            (forge / "schema" / "schema.omn").write_text(_FARM_OMN, encoding="utf-8")
            _observation(
                forge / "lanes" / "append" / "observation.md",
                "observation",
                _FARM_REASON,
                "Organic farmland funded as a cash-flow ETF is a prospect.",
            )
            return "forged"

        async def close(self) -> None:
            return None

    async def alert(record: dict) -> None:
        alerts.append(record)

    session = Session()

    def _missing(_instances: list[Instance]) -> None:
        raise RuntimeError("owlready2 is not installed")

    result = asyncio.run(observe_mod.observe_wave(
        None,
        "prospects",
        entries=[_farm_entry()],
        session=session,
        forge_root=tmp_path,
        index=[PROSPECT],
        reasoner=_missing,
        alert=alert,
    ))
    assert session.prompts == 1
    assert result["status"] == "failed"
    assert "owlready2" in alerts[0]["detail"]
    assert "NOCONSOLIDATE" in alerts[0]["guru"]


def test_latest_observation_ignores_thought_notes(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.zettel import latest_observation

    day = tmp_path / "scratch" / "2025-12-30"
    day.mkdir(parents=True)
    (day / "230412_thought_self_observation.md").write_text(
        "prev: \nA cognition note.\n",
        encoding="utf-8",
    )
    assert latest_observation(tmp_path) is None
    note = day / "120000_observations_cycle.md"
    note.write_text("prev: \nnext: \n\nA harvest observation.\n", encoding="utf-8")
    assert latest_observation(tmp_path) == note


def test_a_consolidation_failure_asks_for_a_session_repair() -> None:
    from gaius.engine.services.overwatch_judge import OverwatchJudge

    detail = (
        "prime-agent session construction needs refinement so the agent can "
        "express its understanding of the raw content buffers. "
        "#VLLM.00000005.STALLED"
    )
    prompt = OverwatchJudge._build_prompt(
        "buffer_consolidation",
        "objective:buffer_consolidation",
        detail,
        "snapshot",
        [],
        [],
    )
    assert "trace_outline" in prompt
    assert "forge-trace" in prompt
    assert "opening_write" in prompt
    assert "gate_read" in prompt
    assert "aperture_read" in prompt
    assert "opening_stamp" in prompt
    assert "COMPLETE ACTIVITY TRACE" not in prompt
    assert prompt.index("TRACE RESOURCE") < prompt.index("FAILURE:")
    assert "blind" in prompt
    assert "propose_session_repair" in prompt
    assert "Scheduler/complete" in prompt
    bare = OverwatchJudge._build_prompt(
        "buffer_consolidation",
        "objective:buffer_consolidation",
        detail,
        "snapshot",
        None,
        [],
    )
    assert "trace_read" in bare
    assert "framing" in bare
    verdict = OverwatchJudge._parse_verdict(
        '{"in_contract": false, "diagnosis": "The session never expressed the buffers.", '
        '"recommended_action": "propose_session_repair", "confidence": 0.8}'
    )
    assert verdict is not None
    assert verdict["recommended_action"] == "propose_session_repair"
    framed = OverwatchJudge._parse_verdict(
        '{"in_contract": false, "diagnosis": "The opening left the tools unnamed.", '
        '"recommended_action": "propose_session_repair", "confidence": 0.9, '
        '"opening_stamp": "20270101T000000000000Z", '
        '"framing": {"blind": ["hunted list_buffer as a Python global"], '
        '"add": ["list_buffer and sample_buffer are already MCP tools on the gaius connection."], '
        '"drop": ["Read the canonical ontology file before you sample."]}}'
    )
    assert framed is not None
    assert framed["opening_stamp"] == "20270101T000000000000Z"
    assert framed["framing"]["add"][0].startswith("list_buffer")
    bare_framing = OverwatchJudge._parse_verdict(
        '{"in_contract": false, "diagnosis": "reasoner only", '
        '"recommended_action": "propose_session_repair", "confidence": 0.4, '
        '"framing": {"blind": [], "add": [], "drop": []}}'
    )
    assert bare_framing is not None
    assert "framing" not in bare_framing


def test_a_failed_wave_record_stays_a_fail_until_the_judge_has_spoken(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.alert import OBJECTIVE_TEXT, gates_for, write_wave

    record = {
        "status": "failed",
        "admitted": 0,
        "observations": [],
        "detail": OBJECTIVE_TEXT,
        "guru": "Guru: #OB.00000008.NOCONSOLIDATE",
    }
    write_wave(tmp_path, record)
    gates = gates_for(tmp_path)
    assert [gate["verdict"] for gate in gates] == ["fail", "fail"]
    assert "raw content buffers" in gates[0]["evidence"]
    assert "judge FINAL CALL" not in gates[0]["evidence"]
    spoken = dict(record)
    spoken["judge_status"] = "verdict"
    spoken_gates = gates_for(tmp_path, spoken)
    assert "judge FINAL CALL" in spoken_gates[0]["evidence"]
    assert spoken_gates[0]["verdict"] == "fail"


def test_a_declared_subclass_is_kept_and_a_bare_class_is_not(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.forge import materialize, read_schema
    from gaius.engine.services.ontology_buffer.ground import accepted, declarations
    from gaius.engine.services.ontology_buffer.models import CANONICAL_ONTOLOGY

    parent = PROSPECT.iri
    child = "https://signals.zndx.org/sdg#CashFlowEtf"
    bare = "https://signals.zndx.org/sdg#FloatingLabel"
    sibling = "https://signals.zndx.org/sdg#MaterialEntity"
    text = (
        f"Class: <{child}>\n"
        '  Annotations: rdfs:label "cash-flow etf"\n'
        f"  SubClassOf: <{parent}>\n"
        f"  DisjointWith: <{sibling}>\n"
        f"Class: <{bare}>\n"
        '  Annotations: rdfs:label "floating label"\n'
        "Individual: <https://signals.zndx.org/sdg/aperture#farm>\n"
        f"  Types: <{child}>\n"
        "  Facts: <https://signals.zndx.org/sdg#effectiveDuring> "
        "<https://signals.zndx.org/sdg/aperture#tr-farm>\n"
        '  Annotations: rdfs:comment "Organic farmland funded as a cash-flow ETF is a cash-flow etf."\n'
        "Individual: <https://signals.zndx.org/sdg/aperture#loose>\n"
        f"  Types: <{bare}>\n"
        "  Facts: <https://signals.zndx.org/sdg#effectiveDuring> "
        "<https://signals.zndx.org/sdg/aperture#tr-loose>\n"
        '  Annotations: rdfs:comment "A floating label is not a grounded type."\n'
    )
    labels = accepted(declarations(text), {parent, sibling})
    assert labels[child] == "cash-flow etf"
    assert bare not in labels
    farm = RawEntry("farm", "prospects", "Organic farmland and a cash-flow ETF.", NOW, 0.0)
    loose = RawEntry("loose", "prospects", "A floating label sits in the harvest.", NOW, 0.0)
    forge = materialize(tmp_path, [farm, loose], [PROSPECT], bodies=True)
    _judge(
        forge / "rings" / "prospects" / "farm.md",
        "0.82",
        "held names",
        "The farmland note changes which real asset the schema attends.",
    )
    (forge / "schema" / "schema.omn").write_text(text, encoding="utf-8")
    instances, bad = read_schema(
        forge, [PROSPECT], known={parent: "prospect", sibling: "material"},
    )
    assert [item.class_iri for item in instances] == [child]
    assert [item.class_label for item in instances] == ["cash-flow etf"]
    assert any(CANONICAL_ONTOLOGY in item.reason for item in bad)


def test_local_extensions_stay_in_force_beside_the_canonical_ontology(tmp_path: Path) -> None:
    from gaius.engine.services.ontology_buffer.ground import (
        canonical_owl,
        extension_iris,
        extensions_dir,
        live_labels,
    )

    assert canonical_owl().is_file()
    assert canonical_owl().name == "sdg-ontology.owl"
    local = extension_iris(extensions_dir())
    assert local
    assert local <= set(live_labels())
    folder = tmp_path / "extensions"
    folder.mkdir()
    (folder / "open-pr.omn").write_text(
        "Prefix: sdg: <https://signals.zndx.org/sdg#>\n"
        'Class: sdg:OpenPullRequestRole\n'
        '  Annotations: rdfs:label "open pull request role"\n',
        encoding="utf-8",
    )
    assert "https://signals.zndx.org/sdg#OpenPullRequestRole" in extension_iris(folder)


def test_an_unsatisfiable_extension_is_refused() -> None:
    from gaius.engine.services.ontology_buffer.ground import ClassDecl
    from gaius.engine.services.ontology_buffer.hermit import reason_extension

    parent = "https://signals.zndx.org/sdg#P"
    left = "https://signals.zndx.org/sdg#A"
    right = "https://signals.zndx.org/sdg#B"
    both = "https://signals.zndx.org/sdg#C"
    decls = [
        ClassDecl(parent, "p", (), ()),
        ClassDecl(left, "a", (parent,), (right,)),
        ClassDecl(right, "b", (parent,), (left,)),
        ClassDecl(both, "c", (left, right), ()),
    ]
    item = Instance(
        individual_iri="ex:c",
        class_iri=both,
        class_label="c",
        narrative="A class cannot sit in two disjoint parents.",
        relation_iri="https://signals.zndx.org/sdg#effectiveDuring",
        object_iri="ex:tr",
        valid_from=NOW,
        valid_to=NOW,
        source_slice_id="c",
        buffer="prospects",
        proof_count=1,
        salience=0.4,
    )
    try:
        reason_extension([item], decls)
    except RuntimeError as exc:
        text = str(exc).lower()
        assert "noreasoner" in text or "inconsistent" in text or "unsatisfiable" in text
    else:
        raise AssertionError("HermiT accepted an unsatisfiable extension")
