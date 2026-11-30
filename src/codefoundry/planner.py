import re
from difflib import SequenceMatcher

from .models import Candidate

STOP = set("a an the to of or on for when if and with is in be must can click should allow support add command user option".split())


def similarity(left: str, right: str) -> float:
    def tokens(value):
        return [w for w in re.findall("[a-z]+", value.lower()) if w not in STOP]
    a, b = tokens(left), tokens(right)
    return max(len(set(a) & set(b)) / max(1, len(set(a) | set(b))),
               SequenceMatcher(None, a, b, autojunk=False).ratio())


def duplicate(proposal: Candidate, earlier: list[Candidate]) -> str | None:
    for other in earlier:
        if (proposal.slug == other.slug or similarity(proposal.behavior, other.behavior) >= .72
                or similarity(" ".join(proposal.criteria), " ".join(other.criteria)) >= .75
                or similarity(proposal.mechanism, other.mechanism) >= .85):
            return f"Overlaps with {other.slug}"
    return None


def instruction(c: Candidate) -> str:
    return f"# {c.title}\n\n{c.need}\n\n{c.behavior}\n\n## Acceptance criteria\n\n" + "".join(f"- {x}\n" for x in c.criteria)


def duplicate_implementation(meta, selected):
    for slug, previous in selected:
        if meta["oracle_changes"] == previous["oracle_changes"] or (
            meta.get("implementation_signature") and meta["implementation_signature"] == previous.get("implementation_signature")
        ):
            return f"Reference edits duplicate {slug}; the feature must change a different behavior"
    return None
