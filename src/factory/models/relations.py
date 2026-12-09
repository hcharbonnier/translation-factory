"""Relations between works of the same literary series (WorkRelation).

At import, a work declares its relation to an existing work:
`sequel` (direct continuation), `same_universe` (same universe, not a sequel) or
`prequel`. The relation drives the bible and summary inheritance profile
(`factory.bible.inherit`): continuity of the lexicon, summary of the previous work
in the translation context.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class RelationKind(StrEnum):
    SEQUEL = "sequel"
    SAME_UNIVERSE = "same_universe"
    PREQUEL = "prequel"


#: Relations whose chain orders a series (volume 1 -> volume 2 -> ...).
SEQUENCE_KINDS: frozenset[RelationKind] = frozenset({RelationKind.SEQUEL, RelationKind.PREQUEL})


class WorkRelation(BaseModel):
    """Link declared by `work_id` toward `related_work_id` (append-only).

    Application constraints (no DB constraint): never a self-link,
    acyclicity of `sequel` (a single `sequel` predecessor per work),
    both works exist and share the same target language.
    """

    id: int | None = None
    work_id: str
    related_work_id: str
    kind: RelationKind
