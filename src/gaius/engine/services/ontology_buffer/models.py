"""Records carried in the rings, the register, and the attention schema."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


SDG = "https://signals.zndx.org/sdg"
EFFECTIVE_DURING = f"{SDG}#effectiveDuring"
TEMPORAL_REGION = "http://purl.obolibrary.org/obo/BFO_0000038"
CANONICAL_ONTOLOGY = "external/sdg-corpora/ontology/sdg-ontology.owl"
LOCAL_EXTENSIONS = "external/sdg-corpora/ontology/extensions"

GURU_REASONER = (
    "Attention schema was not verified.\n"
    "  Guru: #OB.00000001.NOREASONER\n"
    "  HermiT did not accept the render. The lanes were not swapped."
)
GURU_UNSLICED = (
    "A raw ring entry would be dropped before it was sliced.\n"
    "  Guru: #OB.00000002.UNSLICED\n"
    "  The entry stays on the ring."
)
GURU_BADHARNESS = (
    "This forge does not use that ACP harness.\n"
    "  Guru: #OB.00000006.BADHARNESS\n"
    "  prime-agent and grok-build are allowed. "
    "mistral-vibe is allowed only when its arguments name the local facade. "
    "A hosted model is refused."
)
GURU_NOCONSOLIDATE = (
    "The harvest session did not consolidate the raw buffers into observations.\n"
    "  Guru: #OB.00000008.NOCONSOLIDATE\n"
    "  The prime-agent session construction and the buffer_consolidation "
    "objective need refinement so the agent can express its understanding "
    "of the raw content buffers.\n"
    "  Overwatch on subscription grok is alerted with that objective."
)
GURU_BADOPENING = (
    "The Overwatch opening cannot be given to prime-agent.\n"
    "  Guru: #OB.00000009.BADOPENING\n"
    "  The next forge prompt is the opening Overwatch sealed. "
    "It is missing a required sentence, or the file no longer matches its seal."
)


@dataclass
class RawEntry:
    """One harvested item on an in-memory ring."""

    id: str
    buffer: str
    text: str
    at: datetime
    salience: float
    sliced: bool = False
    # False means nobody has judged this sample. A default number is not a judgment.
    judged: bool = False


@dataclass(frozen=True)
class ClassRef:
    iri: str
    label: str


@dataclass
class Claim:
    """Semi-structured sample. Not an axiom."""

    source_id: str
    buffer: str
    text: str
    at: datetime
    salience: float
    class_iri: str = ""
    class_label: str = ""
    narrative: str = ""


@dataclass
class Instance:
    """One admitted individual. The narrative wraps the class in prose."""

    individual_iri: str
    class_iri: str
    class_label: str
    narrative: str
    relation_iri: str
    object_iri: str
    valid_from: datetime
    valid_to: datetime
    source_slice_id: str
    buffer: str
    proof_count: int
    salience: float
    manchester: str = ""
    prev_path: str = ""
    next_path: str = ""


@dataclass
class Schema:
    instances: list[Instance] = field(default_factory=list)

    def by_source(self, source_id: str) -> list[Instance]:
        return [item for item in self.instances if item.source_slice_id == source_id]


@dataclass
class Quarantine:
    source_id: str
    buffer: str
    text: str
    reason: str
