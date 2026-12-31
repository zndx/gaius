"""Two agent passes turn one salient sample into SDG prose.

The heavy local model writes the structure. The first pass chooses a
class from the menu and restates the sample. The second pass refines
that restatement. A class that is not on the menu is refused. A
narrative that drops the harvested facts is refused. The model being
unreachable is an error, not a quarantine.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable

from gaius.core.budgets import REASONING_MAX_TOKENS
from gaius.engine.services.ontology_buffer.models import Claim, ClassRef, Quarantine

GURU_AGENT = (
    "The structuring agent did not answer.\n"
    "  Guru: #OB.00000005.NOAGENT\n"
    "  The render was not swapped."
)

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9.]{3,}")
_STOP = frozenset({
    "this", "that", "with", "from", "have", "been", "were", "they", "their",
    "about", "after", "before", "which", "would", "could", "there", "these",
    "those", "into", "over", "under", "than", "then", "also", "only", "just",
})

EXPRESS = """You express one harvested sample as one SDG individual.
Use only a class_iri from the menu. Do not invent a class.
Write a narrative a person can read: the facts of the sample, in sentences,
using the class label as ordinary words. Keep tickers, names, and dates.
If no class on the menu can carry the sample, return an empty class_iri.

Reply with one JSON object and nothing else:
{"class_iri":"","narrative":""}

Menu:
{menu}

Sample from {buffer}, salience {salience}:
{text}
"""

REFINE = """Revise the narrative. Keep the same class_iri.
Keep every ticker, name, and date from the source.
The class label must appear as ordinary words in the sentences, not as a tag glued on at the end.

Reply with one JSON object and nothing else:
{"class_iri":"","narrative":""}

Menu:
{menu}

Source:
{text}

Draft class_iri: {class_iri}
Draft narrative:
{narrative}
"""


def menu_for(text: str, index: list[ClassRef], *, limit: int = 16) -> list[ClassRef]:
    """A closed shortlist. Overlap ranks it. A miss still offers a short menu."""
    words = _words(text)
    scored: list[tuple[int, int, ClassRef]] = []
    for ref in index:
        if not ref.label or not ref.iri:
            continue
        overlap = len(words & _words(ref.label))
        scored.append((overlap, -len(ref.label), ref))
    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    matched = [ref for score, _length, ref in scored if score > 0][:limit]
    if matched:
        return matched
    short = [ref for _score, _length, ref in scored]
    return short[:limit]


def accept_proposal(claim: Claim, menu: list[ClassRef], raw: str) -> Claim | Quarantine:
    """Apply one agent JSON object. Closed IRIs and source facts only."""
    try:
        data = _object(raw)
    except ValueError as exc:
        return Quarantine(claim.source_id, claim.buffer, claim.text, str(exc))
    iri = str(data.get("class_iri") or "").strip()
    narrative = " ".join(str(data.get("narrative") or "").split())
    if not iri:
        return Quarantine(
            claim.source_id, claim.buffer, claim.text,
            "the agent declined every class on the menu",
        )
    ref = next((item for item in menu if item.iri == iri), None)
    if ref is None:
        return Quarantine(
            claim.source_id, claim.buffer, claim.text,
            f"class is not on the menu: {iri}",
        )
    if ref.label.casefold() not in narrative.casefold():
        return Quarantine(
            claim.source_id, claim.buffer, claim.text,
            "the narrative does not use the class label",
        )
    if not _keeps_source(claim.text, narrative, ref.label):
        return Quarantine(
            claim.source_id, claim.buffer, claim.text,
            "the narrative dropped the harvested facts",
        )
    claim.class_iri = ref.iri
    claim.class_label = ref.label
    claim.narrative = narrative
    return claim


async def agent_refine(
    claim: Claim,
    menu: list[ClassRef],
    *,
    complete: Callable[[str], Awaitable[str]],
) -> Claim | Quarantine:
    """Express, then refine. Two calls. Unreachable model raises."""
    if not menu:
        return Quarantine(
            claim.source_id, claim.buffer, claim.text, "the class menu is empty",
        )
    menu_text = "\n".join(f"- {ref.label} — {ref.iri}" for ref in menu)
    first = await _complete(complete, EXPRESS.replace("{menu}", menu_text, 1)
                            .replace("{buffer}", claim.buffer, 1)
                            .replace("{salience}", f"{claim.salience:.2f}", 1)
                            .replace("{text}", claim.text, 1))
    drafted = accept_proposal(claim, menu, first)
    if isinstance(drafted, Quarantine):
        return drafted
    second = await _complete(
        complete,
        REFINE.replace("{menu}", menu_text, 1)
        .replace("{text}", claim.text, 1)
        .replace("{class_iri}", drafted.class_iri, 1)
        .replace("{narrative}", drafted.narrative, 1),
    )
    return accept_proposal(claim, menu, second)


async def _complete(complete: Callable[[str], Awaitable[str]], prompt: str) -> str:
    try:
        return await complete(prompt)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"{GURU_AGENT}\n  {exc}") from exc


def thinking_budget() -> int:
    return REASONING_MAX_TOKENS


async def local_complete(prompt: str) -> str:
    """One Engine/Complete on the heavy local model."""
    from gaius.client import get_grpc_client
    from gaius.engine.services.cognition_logic import _validate_complete_response

    client = await get_grpc_client()
    if client is None:
        raise RuntimeError(f"{GURU_AGENT}\n  thinking is not connected")
    try:
        response = await client.call(
            service="Scheduler",
            action="complete",
            params={
                "prompt": prompt,
                "system_prompt": (
                    "You express harvested text as one SDG individual. "
                    "You answer with one JSON object. You use only a class_iri "
                    "from the menu."
                ),
                "agent": "thinking",
                "max_tokens": REASONING_MAX_TOKENS,
            },
        )
    except Exception as exc:
        raise RuntimeError(f"{GURU_AGENT}\n  {exc}") from exc
    text, _tokens = _validate_complete_response(response, context="ontology_buffer")
    return text


def _object(raw: str) -> dict:
    text = (raw or "").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the agent returned no JSON object")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"the agent JSON did not parse: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("the agent JSON was not an object")
    return data


def _words(text: str) -> set[str]:
    return {word.casefold() for word in _WORD.findall(text or "") if word.casefold() not in _STOP}


def _keeps_source(source: str, narrative: str, label: str) -> bool:
    folded = narrative.casefold()
    anchors = [
        word for word in _WORD.findall(source or "")
        if word.casefold() not in _STOP and word.casefold() != label.casefold()
    ]
    if not anchors:
        return len(narrative) >= 40
    return any(word.casefold() in folded for word in anchors)
