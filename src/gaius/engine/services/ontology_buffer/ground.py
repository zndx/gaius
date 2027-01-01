"""Which class IRIs a harvest cycle may use.

The canonical ontology is ``external/sdg-corpora/ontology/sdg-ontology.owl``.
Modules under ``ontology/extensions/`` are in force in this checkout even
while a pull request that would add them upstream is still open. A class
declared in the cycle schema is in force only when it subclasses one of
those and is disjoint from the classes it must not be confused with.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from gaius.engine.services.ontology_buffer.models import CANONICAL_ONTOLOGY, GURU_REASONER, LOCAL_EXTENSIONS

_HEAD = re.compile(
    r"^(Class|Individual|ObjectProperty|DataProperty|AnnotationProperty):\s*(\S+)",
    re.M,
)
_PREFIX = re.compile(r"^Prefix:\s*([A-Za-z0-9]+):\s*<([^>]+)>", re.M)
_SUB = re.compile(r"^\s*SubClassOf:\s*(\S+)", re.M)
_DISJOINT = re.compile(r"^\s*DisjointWith:\s*(\S+)", re.M)
_LABEL = re.compile(r'rdfs:label\s+"([^"]+)"')


@dataclass(frozen=True)
class ClassDecl:
    iri: str
    label: str
    parents: tuple[str, ...]
    disjoint: tuple[str, ...]


def repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def canonical_owl() -> Path:
    return repo_root() / CANONICAL_ONTOLOGY


def extensions_dir() -> Path:
    return repo_root() / LOCAL_EXTENSIONS


@lru_cache(maxsize=1)
def live_labels() -> dict[str, str]:
    """Labels already in force: the canonical ontology plus local extensions."""
    path = canonical_owl()
    if not path.is_file():
        raise RuntimeError(
            f"{GURU_REASONER}\n  canonical ontology missing: {CANONICAL_ONTOLOGY}"
        )
    from gaius.agents.theta.tbox import class_verbalizations

    labels = {item.iri: item.label for item in class_verbalizations(path)}
    folder = extensions_dir()
    if folder.is_dir():
        for omn in sorted(folder.glob("*.omn")):
            for decl in declarations(omn.read_text(encoding="utf-8")):
                labels.setdefault(decl.iri, decl.label)
    return labels


def live_iris() -> frozenset[str]:
    """IRIs already in force: the canonical ontology plus local extensions."""
    return frozenset(live_labels())


def extension_iris(folder: Path) -> set[str]:
    """Class IRIs authored under ontology/extensions. Absent folder is empty."""
    if not folder.is_dir():
        return set()
    found: set[str] = set()
    for path in sorted(folder.glob("*.omn")):
        for decl in declarations(path.read_text(encoding="utf-8")):
            found.add(decl.iri)
    return found


def declarations(text: str) -> list[ClassDecl]:
    prefixes = {match.group(1): match.group(2) for match in _PREFIX.finditer(text)}
    heads = list(_HEAD.finditer(text))
    found: list[ClassDecl] = []
    for index, head in enumerate(heads):
        if head.group(1) != "Class":
            continue
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        body = text[head.end() : end]
        iri = _expand(head.group(2), prefixes)
        label_match = _LABEL.search(body)
        label = label_match.group(1) if label_match else iri.rsplit("#", 1)[-1]
        parents = tuple(_expand(item.group(1), prefixes) for item in _SUB.finditer(body))
        disjoint = tuple(_expand(item.group(1), prefixes) for item in _DISJOINT.finditer(body))
        found.append(ClassDecl(iri=iri, label=label, parents=parents, disjoint=disjoint))
    return found


def accepted(decls: list[ClassDecl], known: set[str]) -> dict[str, str]:
    """Labels of classes this cycle may use.

    A declaration is accepted when it subclasses something already in force
    and names a disjoint class, or when its own IRI is already in force.
    Parents that are themselves declared in this file count once they are
    accepted.
    """
    by_iri = {item.iri: item for item in decls}
    grounded = set(known)
    changed = True
    while changed:
        changed = False
        for item in decls:
            if item.iri in grounded:
                continue
            parent_ok = any(parent in grounded for parent in item.parents)
            universe = grounded | set(by_iri)
            apart = any(other in universe and other != item.iri for other in item.disjoint)
            if parent_ok and apart:
                grounded.add(item.iri)
                changed = True
    return {item.iri: item.label for item in decls if item.iri in grounded}


def _expand(token: str, prefixes: dict[str, str]) -> str:
    token = token.strip().rstrip(",")
    if token.startswith("<") and token.endswith(">"):
        return token[1:-1]
    if ":" in token and not token.startswith("http"):
        prefix, local = token.split(":", 1)
        base = prefixes.get(prefix)
        if base:
            return base + local
    return token
