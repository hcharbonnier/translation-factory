"""Relations entre œuvres d'une même série littéraire (WorkRelation).

À l'import, une œuvre déclare sa relation à une œuvre existante :
`sequel` (suite directe), `same_universe` (même univers, pas une suite) ou
`prequel`. La relation pilote le profil d'héritage de la bible et des résumés
(`factory.bible.inherit`) : continuité du lexique, résumé de l'œuvre précédente
dans le contexte de traduction.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class RelationKind(StrEnum):
    SEQUEL = "sequel"
    SAME_UNIVERSE = "same_universe"
    PREQUEL = "prequel"


#: Relations dont la chaîne ordonne une série (tome 1 → tome 2 → …).
SEQUENCE_KINDS: frozenset[RelationKind] = frozenset({RelationKind.SEQUEL, RelationKind.PREQUEL})


class WorkRelation(BaseModel):
    """Lien déclaré par `work_id` vers `related_work_id` (append-only).

    Contraintes applicatives (pas de contrainte DB) : jamais d'auto-lien,
    acyclicité des `sequel` (un seul prédécesseur `sequel` par œuvre),
    les deux œuvres existent et partagent la même langue cible.
    """

    id: int | None = None
    work_id: str
    related_work_id: str
    kind: RelationKind
