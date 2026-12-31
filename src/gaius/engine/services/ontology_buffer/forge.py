"""ACP session over the tiered buffer scratchpad.

prime-agent and grok-build may forge. mistral-vibe may forge only when
its spawn arguments name the local facade. The session cwd stays the
Gaius repo so the MCP server starts. The forge directory is the tree
the prompt tells the session to edit.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from gaius.engine.services.ontology_buffer.models import (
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
Read rings/ambient, rings/prospects, and rings/publishing, and both lanes.
When a sample needs context the harvest does not contain, search the knowledge
base and write what you use into lanes/append or lanes/render. Put the KB path
in the kb header.
Forge schema/schema.omn. Each harvested individual uses an IRI of the form
https://signals.zndx.org/sdg/aperture#<id>, a class from schema/MENU.md, the
fact sdg:effectiveDuring pointing at a temporal region, and an rdfs:comment
that keeps the harvested facts in sentences and uses the class label as ordinary words.
Do not mint a class. List any sample you cannot express in QUARANTINE.md.
Read salience/RUBRIC.md before you score anything. Write one file per sample at
salience/judgments/<id>.md with score, competes_with, and reason. A score with no
reason is discarded, and an individual with no judgment is not admitted.
When a judgment shows the rubric did not separate two samples, revise RUBRIC.md
and leave the earlier judgment files in place.

Scratchpad:
{forge}
"""

REPAIR_PROMPT = """HermiT rejected schema/schema.omn. The report is in HERMIT.md.
Repair schema/schema.omn. Keep classes inside schema/MENU.md. Keep the harvested
facts in the comments. Do not mint a class. Do not delete salience/RUBRIC.md or
earlier files under salience/judgments/.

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
) -> Path:
    forge = root / FORGE_REL
    for name in ("ambient", "prospects", "publishing"):
        _reset(forge / "rings" / name)
    _reset(forge / "lanes" / "append")
    _reset(forge / "lanes" / "render")
    (forge / "schema").mkdir(parents=True, exist_ok=True)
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
                    salience=float(header.get("salience") or 0.5),
                )
            )
    return found


def read_schema(forge: Path, menu: list[ClassRef]) -> tuple[list[Instance], list[Quarantine]]:
    from datetime import datetime, timezone

    path = forge / "schema" / "schema.omn"
    if not path.is_file():
        return [], [Quarantine("", "schema", "", "schema.omn is missing")]
    text = path.read_text(encoding="utf-8")
    allowed = {ref.iri: ref for ref in menu}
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
        if ref is None:
            bad.append(Quarantine(source, "schema", narrative, f"class is not on the menu: {cls}"))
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


async def forge_session(forge: Path, session, reasoner) -> tuple[list[Instance], list[Quarantine]]:
    """Prompt the harness, then once more if HermiT rejects the file."""
    menu = _menu(forge)
    quarantined: list[Quarantine] = []
    for attempt, template in enumerate((FORGE_PROMPT, REPAIR_PROMPT), start=1):
        await session.prompt(template.replace("{forge}", str(forge)))
        instances, bad = read_schema(forge, menu)
        quarantined = bad
        if not instances:
            continue
        try:
            reasoner(instances)
        except Exception as exc:
            (forge / "HERMIT.md").write_text(str(exc), encoding="utf-8")
            if attempt == 2:
                return [], quarantined + [
                    Quarantine("schema", "schema", str(exc), "HermiT rejected the repair"),
                ]
            continue
        return instances, quarantined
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


def _ensure_salience(forge: Path) -> None:
    """The rubric survives later materializations. Judgments accumulate beside it."""
    folder = forge / "salience"
    (folder / "judgments").mkdir(parents=True, exist_ok=True)
    rubric = folder / "RUBRIC.md"
    if not rubric.exists():
        rubric.write_text(RUBRIC, encoding="utf-8")


def read_judgments(forge: Path) -> dict[str, SalienceJudgment]:
    """Judgments the ACP session wrote under salience/judgments. A bare score does not count."""
    folder = forge / "salience" / "judgments"
    if not folder.is_dir():
        return {}
    found: dict[str, SalienceJudgment] = {}
    for path in sorted(folder.glob("*.md")):
        fields: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
        ident = fields.get("id") or path.stem
        reason = " ".join(fields.get("reason", "").split())
        competes = " ".join(fields.get("competes_with", "").split())
        try:
            score = float(fields.get("score", ""))
        except ValueError:
            continue
        if competes and len(reason) >= 40 and 0.0 <= score <= 1.0:
            found[ident] = SalienceJudgment(ident, score, competes, reason)
    return found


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
