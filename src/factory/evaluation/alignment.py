"""Alignement source-cible de la route « chapitre entier » (D-CH1).

Classe d'outils type `bertalign`/Gale-Church : aligneur **monotone** à
transitions m-n (1-1, 1-2, 2-1, 2-2, … bornées par `max_merge`). Le coût suit le
modèle de Gale-Church (1993) : écart au ratio de longueur attendu, calibré sur
le corpus, plus un prior `-ln(p(type))` par type de transition.

Deux exigences du banc, structurelles ici :

- **détecter les fusions** : deux paragraphes source traduits en un seul (2-1)
  et l'inverse (1-2) sont des groupes, pas des erreurs ;
- **ramener à 1-1** : les segments source d'un groupe sont **fusionnés** (même
  jointure que la cible) pour former exactement une paire source↔traduction par
  groupe — la notation et l'étiquetage travaillent sur des paires 1-1.

`bertalign` (embeddings) n'est pas retenu comme dépendance (torch +
sentence-transformers pour un module de banc) ; l'interface reste celle d'un
aligneur interchangeable si un jour un score d'embedding devient nécessaire.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

#: Jointure des unités fusionnées : identique côté source et cible.
MERGE_JOIN = "\n\n"

#: Prior du type d'alignement (Gale-Church 1993) : 1-1 dominant, le reste
#: décroît exponentiellement avec la taille du groupe.
_PRIOR_11 = 0.89


def _prior(ks: int, kt: int) -> float:
    if ks == 1 and kt == 1:
        return _PRIOR_11
    return (1.0 - _PRIOR_11) * 0.5 ** (ks + kt - 2)


def split_paragraphs(text: str) -> list[str]:
    """Unités cible : paragraphes non vides (séparés par des lignes blanches)."""
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


@dataclass(frozen=True)
class AlignGroup:
    """Un groupe aligné : sources fusionnées ↔ cibles fusionnées, paire 1-1."""

    source_ids: tuple[str, ...]
    source_text: str
    target_indices: tuple[int, ...]
    target_text: str

    @property
    def kind(self) -> str:
        """Type de transition observé : `"<k sources>-<l cibles>"` (2-1, 1-2…)."""
        return f"{len(self.source_ids)}-{len(self.target_indices)}"


@dataclass(frozen=True)
class AlignmentResult:
    groups: tuple[AlignGroup, ...]
    kind_counts: dict[str, int]


def align_paragraphs(
    source_units: Sequence[tuple[str, str]],
    target_paragraphs: Sequence[str],
    *,
    max_merge: int = 2,
) -> AlignmentResult:
    """Aligne `(segment_id, texte)` source sur les paragraphes traduits.

    Couverture **totale** des deux côtés : chaque segment et chaque paragraphe
    entrent dans exactement un groupe (pavage exact garanti par la DP) — jamais
    d'orphelin silencieux.

    `max_merge` borne la taille des transitions de part et d'autre ; il est
    relevé automatiquement, sans plafond, selon le déséquilibre des effectifs
    (ex. 2 segments traduits en 9 paragraphes) : aucun ratio ne rend la DP
    infaisable.
    """
    n, m = len(source_units), len(target_paragraphs)
    if n == 0:
        return AlignmentResult(groups=(), kind_counts={})
    if m == 0:
        raise ValueError("traduction vide : aucun paragraphe cible à aligner")
    src_len = [max(1, len(text)) for _sid, text in source_units]
    tgt_len = [max(1, len(text)) for text in target_paragraphs]
    ratio = sum(tgt_len) / sum(src_len)

    # Relevé selon le déséquilibre des effectifs : avec
    # `span >= ceil(max(n, m) / min(n, m))` un pavage exact existe toujours.
    span = max(math.ceil(m / n), math.ceil(n / m), max_merge)

    def step_cost(i: int, ks: int, j: int, kt: int) -> float:
        expected = max(1.0, ratio * sum(src_len[i : i + ks]))
        delta = sum(tgt_len[j : j + kt]) - expected
        # Variance proportionnelle à l'espérance (modèle de Gale-Church sur
        # comptages de caractères, constante 2.25).
        return delta * delta / (2.25 * expected) - math.log(_prior(ks, kt))

    inf = float("inf")
    best: list[list[float]] = [[inf] * (m + 1) for _ in range(n + 1)]
    step: dict[tuple[int, int], tuple[int, int]] = {}
    best[n][m] = 0.0
    for i in range(n, -1, -1):
        for j in range(m, -1, -1):
            if i == n and j == m:
                continue
            current = inf
            for ks in range(1, span + 1):
                if i + ks > n:
                    break
                for kt in range(1, span + 1):
                    if j + kt > m:
                        break
                    candidate = step_cost(i, ks, j, kt) + best[i + ks][j + kt]
                    if candidate < current:
                        current = candidate
                        step[(i, j)] = (ks, kt)
            best[i][j] = current
    if best[0][0] == inf:
        raise ValueError(
            f"alignement infaisable : {n} sources pour {m} paragraphes "
            f"(max_merge effectif {span})"
        )

    groups: list[AlignGroup] = []
    kind_counts: dict[str, int] = {}
    i = j = 0
    while i < n and j < m:
        ks, kt = step[(i, j)]
        groups.append(_group(source_units, target_paragraphs, i, ks, j, kt))
        kind_counts[groups[-1].kind] = kind_counts.get(groups[-1].kind, 0) + 1
        i += ks
        j += kt
    return AlignmentResult(groups=tuple(groups), kind_counts=dict(kind_counts))


def _group(
    source_units: Sequence[tuple[str, str]],
    target_paragraphs: Sequence[str],
    i: int,
    ks: int,
    j: int,
    kt: int,
) -> AlignGroup:
    src_ids = tuple(sid for sid, _t in source_units[i : i + ks])
    src_text = MERGE_JOIN.join(text for _sid, text in source_units[i : i + ks])
    tgt_idx = tuple(range(j, j + kt))
    tgt_text = MERGE_JOIN.join(target_paragraphs[j : j + kt])
    return AlignGroup(
        source_ids=src_ids,
        source_text=src_text,
        target_indices=tgt_idx,
        target_text=tgt_text,
    )
