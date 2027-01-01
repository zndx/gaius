"""ACP session over the tiered buffer scratchpad.

prime-agent and grok-build may forge. mistral-vibe may forge only when
its spawn arguments name the local facade. The session cwd stays the
Gaius repo so the MCP server starts. The forge directory is the tree
the prompt tells the session to edit.

Rough implementation. A near-future refinement pass will improve it so
subscription Grok can fully optimize these prime-agent operations:
tiered buffer understanding and ontology enhancements. This cut only
installs a sealed opening for the next session.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from gaius.engine.services.ontology_buffer.models import (
    CANONICAL_ONTOLOGY,
    EFFECTIVE_DURING,
    GURU_BADHARNESS,
    TEMPORAL_REGION,
    Claim,
    ClassRef,
    Instance,
    Quarantine,
    RawEntry,
)

FORGE_REL = Path("current/aperture/forge")
_LOCAL = frozenset({"prime-agent", "thinking", "grok-build", "vibe"})
_BLOCK = re.compile(
    r"Individual:\s*<(?P<iri>[^>]+)>\s*"
    r"Types:\s*<(?P<cls>[^>]+)>\s*"
    r"Facts:\s*<(?P<rel>[^>]+)>\s*<(?P<obj>[^>]+)>\s*"
    r'Annotations:\s*rdfs:comment\s*"(?P<comment>(?:[^"\\]|\\.)*)"',
    re.S,
)

FORGE_PROMPT = """You are the ontological blacksmith for this scratchpad.
The directory below is the only tree you edit for this task.
The harvest buffer is a resource, not a prompt. It stays in memory. Do not
expect its rows in this message. List it with list_buffer and pull the rows
you choose with sample_buffer. Read one row with read_buffer. Sample the way
you would open files in a repository: a map first, then the bodies you
actually need. rings/<buffer>/INDEX.md is that map (id, size, first line)
when it is present. It is not the corpus.
When a sample needs context the harvest does not contain, search the knowledge
base and write what you use into lanes/append or lanes/render. Put the KB path
in the kb header.
Forge schema/schema.omn. Each harvested individual uses an IRI of the form
https://signals.zndx.org/sdg/aperture#<id> and a class grounded in the
canonical ontology external/sdg-corpora/ontology/sdg-ontology.owl
(https://signals.zndx.org/sdg#). schema/MENU.md verbalizes classes you
start from. Local modules under external/sdg-corpora/ontology/extensions/
are in force while an upstream pull request is still open; a class there
is a type you may use. When none of those fits, declare the new class in
schema/schema.omn, in the SDG namespace, as a subclass of a class in the
canonical ontology or in those local extensions, and state DisjointWith
against the siblings it must not collapse into. A label with no such parent
is not a type. HermiT must accept the extended schema. Give the individual
the fact sdg:effectiveDuring pointing at a temporal region, and an
rdfs:comment that keeps the harvested facts in sentences and uses the class
label as ordinary words. Express your understanding of the raw buffers as
observations and as schema/schema.omn.
Read the rubric at {rubric} before you score anything. Compose the
observations your samples warrant under lanes/append/. Name the file
observation.md when one observation carries the slice, and add
observation-<id>.md for each further observation the slice warrants.
Each observation's prose carries the harvested facts and the salience reason
in the same sentences. The reason may refer to schema/schema.omn and it may not.
That choice is yours. Write the score on that observation's header as salience,
and copy the reason into the header as reason. A score whose reason is not in
the observation is not admitted. Do not write a judgment file per row and do
not treat the slice as a pair of competitors.
You may call search_settled_observations to pull related observations that have
already settled, through Foundry. You do not have to. A hit may include prev and
next. You may follow those links and you may ignore them. If you use a hit, fold
its text into an observation.
Write type: on each observation header as the class label you assigned.
Leave the scratch note to the cycle. After HermiT accepts the schema, the
observations are filed as one note,
scratch/<date>/<HHMMSS>_observations_cycle.md, in the thoughts-cycle form:
a prev and next link, then one numbered section per observation. The section
type is that class label, and the salience is the score you wrote. The reason
may mention schema/schema.omn and it may not.
When a judgment shows the rubric did not separate two stretches, revise the
rubric in place. Its previous text is kept as an antecedent.

Scratchpad:
{forge}
"""

REPAIR_PROMPT = """HermiT rejected schema/schema.omn. The report is in HERMIT.md.
Repair schema/schema.omn. Keep each class grounded in
external/sdg-corpora/ontology/sdg-ontology.owl or in
external/sdg-corpora/ontology/extensions/. A new class needs SubClassOf a
class already in force and DisjointWith the siblings it must not collapse
into. Keep the harvested facts in the comments. Do not delete the salience rubric.

Scratchpad:
{forge}
"""


def forge_harness_key(
    agent: str,
    *,
    vibe_args: str | None = None,
    facade: str | None = None,
) -> str:
    """prime-agent, grok-build, or local-only vibe."""
    key = (agent or "").strip().lower()
    if key == "grok" or key not in _LOCAL:
        raise RuntimeError(
            f"{GURU_BADHARNESS}\n  refused: {key or '(empty)'}"
        )
    if key == "vibe":
        args = vibe_args if vibe_args is not None else os.environ.get("GAIUS_ACP_VIBE_ARGS", "")
        local = facade or _facade()
        if local not in args:
            raise RuntimeError(
                f"{GURU_BADHARNESS}\n  vibe is not aimed at the local facade {local}"
            )
    return key


def materialize(
    root: Path,
    entries: list[RawEntry],
    menu: list[ClassRef],
    *,
    lanes: dict[str, list[Claim]] | None = None,
    bodies: bool = False,
) -> Path:
    forge = root / FORGE_REL
    for name in ("ambient", "prospects", "publishing"):
        _reset(forge / "rings" / name)
    _reset(forge / "lanes" / "append")
    _reset(forge / "lanes" / "render")
    (forge / "schema").mkdir(parents=True, exist_ok=True)
    if bodies:
        for entry in entries:
            _write_note(
                forge / "rings" / entry.buffer / f"{_safe(entry.id)}.md",
                entry.id,
                entry.buffer,
                f"{entry.salience:.2f}" if entry.judged else "unjudged",
                entry.at.isoformat(),
                "",
                entry.text,
            )
    else:
        _write_index(forge, entries)
    for lane, claims in (lanes or {}).items():
        for claim in claims:
            _write_note(
                forge / "lanes" / lane / f"{_safe(claim.source_id)}.md",
                claim.source_id,
                claim.buffer,
                f"{claim.salience:.2f}",
                claim.at.isoformat(),
                "",
                claim.text,
            )
    menu_lines = ["# Closed classes", ""]
    menu_lines.extend(f"- {ref.label} — {ref.iri}" for ref in menu)
    (forge / "schema" / "MENU.md").write_text("\n".join(menu_lines) + "\n", encoding="utf-8")
    _ensure_salience(forge)
    ids = forge / "slice"
    ids.mkdir(parents=True, exist_ok=True)
    listed = entries if bodies else []
    (ids / "IDS").write_text("\n".join(entry.id for entry in listed) + "\n", encoding="utf-8")
    omn = forge / "schema" / "schema.omn"
    if not omn.exists():
        omn.write_text(
            "Prefix: rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
            "Ontology: <https://signals.zndx.org/sdg/aperture>\n",
            encoding="utf-8",
        )
    return forge


def read_lanes(forge: Path) -> list[Claim]:
    from datetime import datetime, timezone

    found: list[Claim] = []
    for lane in ("append", "render"):
        folder = forge / "lanes" / lane
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            header, body = _split(path.read_text(encoding="utf-8"))
            kb = header.get("kb", "")
            when = header.get("at") or ""
            try:
                at = datetime.fromisoformat(when)
            except ValueError:
                at = datetime.now(timezone.utc)
            text = body if not kb else f"{body}\n\nFrom the knowledge base: {kb}"
            found.append(
                Claim(
                    source_id=header.get("id") or path.stem,
                    buffer=header.get("buffer") or "kb",
                    text=text,
                    at=at,
                    salience=_score(header.get("salience")),
                )
            )
    return found


def read_schema(
    forge: Path,
    menu: list[ClassRef],
    *,
    known: dict[str, str] | None = None,
) -> tuple[list[Instance], list[Quarantine]]:
    from datetime import datetime, timezone

    from gaius.engine.services.ontology_buffer.ground import accepted, declarations

    path = forge / "schema" / "schema.omn"
    if not path.is_file():
        return [], [Quarantine("", "schema", "", "schema.omn is missing")]
    text = path.read_text(encoding="utf-8")
    allowed = {ref.iri: ref for ref in menu}
    prior = dict(known or {})
    declared = accepted(declarations(text), set(allowed) | set(prior))
    instances: list[Instance] = []
    bad: list[Quarantine] = []
    now = datetime.now(timezone.utc)
    for match in _BLOCK.finditer(text):
        cls = match.group("cls")
        if cls == TEMPORAL_REGION:
            continue
        iri = match.group("iri")
        source = iri.rsplit("#", 1)[-1]
        narrative = match.group("comment").replace('\\"', '"')
        ref = allowed.get(cls)
        if ref is None and cls in declared:
            ref = ClassRef(iri=cls, label=declared[cls])
        elif ref is None and cls in prior:
            ref = ClassRef(iri=cls, label=prior[cls])
        if ref is None:
            bad.append(Quarantine(
                source, "schema", narrative,
                f"class is not grounded in {CANONICAL_ONTOLOGY}: {cls}",
            ))
            continue
        if ref.label.casefold() not in narrative.casefold():
            bad.append(Quarantine(source, "schema", narrative, "the narrative does not use the class label"))
            continue
        harvested = _harvest_text(forge, source)
        if harvested and not _keeps(harvested, narrative, ref.label):
            bad.append(Quarantine(source, "schema", narrative, "the narrative dropped the harvested facts"))
            continue
        judgment = read_judgments(forge).get(source)
        if judgment is None:
            bad.append(Quarantine(source, "schema", narrative, "salience was not judged"))
            continue
        instances.append(
            Instance(
                individual_iri=iri,
                class_iri=cls,
                class_label=ref.label,
                narrative=narrative,
                relation_iri=match.group("rel") or EFFECTIVE_DURING,
                object_iri=match.group("obj"),
                valid_from=now,
                valid_to=now,
                source_slice_id=source,
                buffer="forge",
                proof_count=1,
                salience=judgment.score,
                manchester=match.group(0),
            )
        )
    return instances, bad


_STALLS = ("#VLLM.00000005.STALLED", "#GR.00000003.NOCAP")
_OBSERVATION = re.compile(r"^observation(?:-.+)?\.md$")


def stall_markers(text: str) -> list[str]:
    raw = text or ""
    return [code for code in _STALLS if code in raw]


def observation_files(forge: Path) -> list[Path]:
    """Observations the session wrote. One file, or several when the slice warrants them."""
    folder = forge / "lanes" / "append"
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.glob("*.md") if _OBSERVATION.match(path.name))


def observation_ready(path: Path) -> bool:
    """A score counts only when its reason is in the prose and a type is named."""
    header, body = _split(path.read_text(encoding="utf-8"))
    if not header.get("type", "").strip():
        return False
    return _judgment(header, header.get("id") or path.stem, body) is not None


async def forge_session(forge: Path, session, reasoner) -> tuple[list[Instance], list[Quarantine]]:
    """Prompt the harness, then once more if HermiT rejects the file.

    A stall, an empty schema, or a missing Java/HermiT install does not
    continue into a repair prompt. The repair prompt is only for a file
    HermiT actually rejected.

    Rough implementation. The opening this session receives is the first
    cut of Overwatch optimizing prime-agent. A near-future refinement
    pass will extend that to tiered buffer understanding and ontology
    enhancements, not only the opening text.
    """
    from gaius.engine.services.ontology_buffer.ground import live_labels
    from gaius.engine.services.ontology_buffer.hermit import hermit_reasoner, reasoner_unavailable

    menu = _menu(forge)
    known = live_labels()
    rubric = _salience_dir(forge) / "RUBRIC.md"
    before = rubric.read_text(encoding="utf-8") if rubric.is_file() else ""
    quarantined: list[Quarantine] = []
    replies: list[str] = []
    for attempt, template in enumerate((FORGE_PROMPT, REPAIR_PROMPT), start=1):
        reply = await session.prompt(_fill(template, forge))
        replies.append(reply or "")
        (forge / "session_reply.txt").write_text("\n".join(replies), encoding="utf-8")
        if stall_markers(reply or ""):
            break
        instances, bad = read_schema(forge, menu, known=known)
        quarantined = bad
        if not instances:
            if any(CANONICAL_ONTOLOGY in item.reason for item in bad) and attempt == 1:
                (forge / "HERMIT.md").write_text(
                    "\n".join(item.reason for item in bad),
                    encoding="utf-8",
                )
                continue
            break
        try:
            if reasoner is hermit_reasoner:
                from gaius.engine.services.ontology_buffer.hermit import reason_extension
                from gaius.engine.services.ontology_buffer.ground import declarations as class_declarations

                omn = forge / "schema" / "schema.omn"
                text = omn.read_text(encoding="utf-8") if omn.is_file() else ""
                reason_extension(instances, class_declarations(text))
            else:
                reasoner(instances)
        except Exception as exc:
            if reasoner_unavailable(exc):
                raise
            (forge / "HERMIT.md").write_text(str(exc), encoding="utf-8")
            if attempt == 2:
                return [], quarantined + [
                    Quarantine("schema", "schema", str(exc), "HermiT rejected the repair"),
                ]
            continue
        record_antecedent(forge, before)
        return instances, quarantined
    record_antecedent(forge, before)
    return [], quarantined


def _harvest_text(forge: Path, source: str) -> str:
    for name in ("ambient", "prospects", "publishing"):
        folder = forge / "rings" / name
        if not folder.is_dir():
            continue
        for path in folder.glob("*.md"):
            header, body = _split(path.read_text(encoding="utf-8"))
            if header.get("id") == source or path.stem == source:
                return body
    return ""


def _keeps(source: str, narrative: str, label: str) -> bool:
    folded = narrative.casefold()
    words = re.findall(r"[A-Za-z][A-Za-z0-9.]{3,}", source or "")
    anchors = [word for word in words if word.casefold() != label.casefold()]
    if not anchors:
        return True
    return any(word.casefold() in folded for word in anchors)


class SalienceJudgment:
    def __init__(self, ident: str, score: float, competes_with: str, reason: str) -> None:
        self.id = ident
        self.score = score
        self.competes_with = competes_with
        self.reason = reason


RUBRIC = """# Salience rubric

Salience is the claim that this sample should be attended now instead of
something the schema, or another sample in this forge, already holds.

- Score 0 when the sample does not change what is attended.
- Score 1 when the schema is empty or wrong without it.
- Name what the sample competes with. A score without that name is discarded.
- Length, recency, and the mere presence of a ticker are not salience.
- Revise this rubric when a judgment shows it did not separate two samples.
  Leave earlier judgment files in place.
"""


def _salience_dir(forge: Path) -> Path:
    """KB home of the rubric. Sibling of the forge scratchpad, not a judgment ledger."""
    return forge.parent / "salience"


def _ensure_salience(forge: Path) -> None:
    folder = _salience_dir(forge)
    folder.mkdir(parents=True, exist_ok=True)
    rubric = folder / "RUBRIC.md"
    if not rubric.exists():
        rubric.write_text(RUBRIC, encoding="utf-8")


def record_antecedent(forge: Path, before: str) -> None:
    """Keep the previous rubric when the session changes it. Not a per-sample log."""
    rubric = _salience_dir(forge) / "RUBRIC.md"
    if not before or not rubric.is_file():
        return
    after = rubric.read_text(encoding="utf-8")
    if after == before:
        return
    from datetime import datetime, timezone

    folder = _salience_dir(forge) / "antecedents"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    (folder / f"{stamp}.md").write_text(before, encoding="utf-8")


def read_judgments(forge: Path) -> dict[str, SalienceJudgment]:
    """Scores written on the ring and lane files. A bare score does not count."""
    found: dict[str, SalienceJudgment] = {}
    for folder_name in ("rings", "lanes"):
        root = forge / folder_name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            header, _body = _split(path.read_text(encoding="utf-8"))
            judgment = _judgment(header, header.get("id") or path.stem, _body)
            if judgment is not None:
                found[judgment.id] = judgment
    observation = found.get("observation")
    manifest = forge / "slice" / "IDS"
    if observation is not None and manifest.is_file():
        for ident in manifest.read_text(encoding="utf-8").split():
            found.setdefault(ident, observation)
    return found


def _judgment(header: dict[str, str], ident: str, body: str = "") -> SalienceJudgment | None:
    reason = " ".join(header.get("reason", "").split())
    competes = " ".join(header.get("competes_with", "").split())
    try:
        score = float(header.get("salience", ""))
    except ValueError:
        return None
    if not ident or len(reason) < 40 or reason not in body or not 0.0 <= score <= 1.0:
        return None
    return SalienceJudgment(ident, score, competes, reason)


def _score(raw: str | None) -> float:
    try:
        return float(raw or "")
    except ValueError:
        return 0.0


def emit_forge_activity(kind: str, text: str, *, tracer=None) -> None:
    """One finished span per harness event, so a collector can read it while the session is open.

    MetaBot streams each tool step to its client as it happens. This is the same
    shape in OTel: a short span, ended immediately, not a log line waiting for
    the prompt to return. A later surface can tail the OTLP stream.
    """
    from opentelemetry import trace

    active = tracer or trace.get_tracer("gaius.forge")
    with active.start_as_current_span("gaius.forge.activity") as span:
        span.set_attribute("gaius.forge.kind", kind)
        span.set_attribute("gaius.forge.text", text[:8192])
        span.set_attribute("gaius.forge.surface", "harvest")


def activity_callback(forge: Path):
    """Record harness thinking and tool activity while a harvest session runs."""
    import logging
    from datetime import datetime, timezone

    log = logging.getLogger("gaius.ontology_buffer.forge")
    path = forge / "activity.md"

    async def _write(kind: str, text: str) -> None:
        stamp = datetime.now(timezone.utc).isoformat()
        line = f"{stamp} {kind}: {text}\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
        log.info("forge %s: %s", kind, text[:240].replace("\n", " "))
        try:
            emit_forge_activity(kind, text)
        except Exception as exc:
            log.warning("forge otel emit failed: %s", exc)
        try:
            from gaius.engine.services.ontology_buffer.stream import publish

            wire = "reasoning" if kind == "thought" else "tool" if kind.startswith("tool") else "reasoning"
            publish(kind=wire, text=text, phase=kind)
        except Exception as exc:
            log.warning("forge stream publish failed: %s", exc)

    path.write_text(
        f"# Forge activity\n\nOpened {datetime.now(timezone.utc).isoformat()}\n\n",
        encoding="utf-8",
    )
    return _write


def _fill(template: str, forge: Path) -> str:
    from gaius.engine.services.ontology_buffer.alert import (
        applied_opening,
        opening_additions,
    )

    chosen = template
    if template is FORGE_PROMPT:
        written = applied_opening(forge)
        if written:
            chosen = written
    text = (
        chosen.replace("{forge}", str(forge))
        .replace("{rubric}", str(_salience_dir(forge) / "RUBRIC.md"))
    )
    if chosen is FORGE_PROMPT:
        prior = opening_additions(forge)
        if prior:
            return prior + "\n\n" + text
    return text


def apply_judgments(entries: list[RawEntry], forge: Path) -> None:
    """Replace casual scores with the session's judgments."""
    judgments = read_judgments(forge)
    for entry in entries:
        judgment = judgments.get(entry.id)
        if judgment is None:
            continue
        entry.salience = judgment.score
        entry.judged = True


def _facade() -> str:
    from gaius.acp.client import thinking_facade_url

    return thinking_facade_url()


def _menu(forge: Path) -> list[ClassRef]:
    text = (forge / "schema" / "MENU.md").read_text(encoding="utf-8")
    refs = []
    for line in text.splitlines():
        if "—" not in line:
            continue
        label, iri = line.lstrip("- ").split("—", 1)
        refs.append(ClassRef(iri=iri.strip(), label=label.strip()))
    return refs


def _reset(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for child in path.glob("*.md"):
        child.unlink()


def _write_index(forge: Path, entries: list[RawEntry]) -> None:
    """A map of the buffer. Bodies stay in memory until the session asks."""
    by_buffer: dict[str, list[RawEntry]] = {}
    for entry in entries:
        by_buffer.setdefault(entry.buffer, []).append(entry)
    for name, rows in by_buffer.items():
        folder = forge / "rings" / name
        folder.mkdir(parents=True, exist_ok=True)
        lines = ["# Buffer index", "", "id | chars | head", ""]
        for entry in rows:
            head = " ".join(entry.text.split())[:120]
            lines.append(f"{entry.id} | {len(entry.text)} | {head}")
        (folder / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _safe(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-") or "sample"


def _write_note(path: Path, ident: str, buffer: str, salience: str, at: str, kb: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    kb_line = f"kb: {kb}\n" if kb else ""
    path.write_text(
        f"---\nid: {ident}\nbuffer: {buffer}\nsalience: {salience}\nat: {at}\n{kb_line}---\n{body}\n",
        encoding="utf-8",
    )


def _split(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    header: dict[str, str] = {}
    for line in text[3:end].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            header[key.strip()] = value.strip()
    return header, text[end + 4 :].strip()
