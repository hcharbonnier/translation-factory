"""Index d'alias Aho-Corasick (invariant 3 : matching exact sur la table d'alias).

La détection des entités dans une fenêtre de texte repose sur un automaton
Aho-Corasick construit sur les formes d'alias — plus fiable que le vectoriel pour
les noms propres. L'index est sans état et immuable une fois construit.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import ahocorasick


@dataclass(frozen=True)
class AliasMatch:
    """Une occurrence d'un alias dans le texte."""

    entity_id: str
    forme_zh: str
    start: int  # inclus
    end: int  # exclus


class AliasIndex:
    """Automaton Aho-Corasick sur la table d'alias (forme_zh → entity_id)."""

    def __init__(self, aliases: Iterable[tuple[str, str]]) -> None:
        self._automaton = ahocorasick.Automaton()
        self._forms: dict[str, str] = {}
        for forme, entity_id in aliases:
            if not forme:
                continue
            self._automaton.add_word(forme, (forme, entity_id))
            self._forms[forme] = entity_id
        self._built = bool(self._forms)
        if self._built:
            self._automaton.make_automaton()

    def __len__(self) -> int:
        return len(self._forms)

    def detect(self, text: str) -> list[AliasMatch]:
        """Toutes les occurrences d'alias dans `text` (ordre d'apparition)."""
        if not self._built:
            return []
        matches: list[AliasMatch] = []
        for end_idx, (forme, entity_id) in self._automaton.iter(text):
            start = end_idx - len(forme) + 1
            matches.append(AliasMatch(entity_id=entity_id, forme_zh=forme, start=start, end=end_idx + 1))
        return matches

    def entities_in(self, text: str) -> set[str]:
        """Ensemble des IDs d'entités dont au moins un alias apparaît dans `text`."""
        return {m.entity_id for m in self.detect(text)}

    def counts_by_entity(self, text: str) -> dict[str, int]:
        """Nombre d'occurrences d'alias par entité (dans `text`)."""
        counts: dict[str, int] = {}
        for m in self.detect(text):
            counts[m.entity_id] = counts.get(m.entity_id, 0) + 1
        return counts

    def iter_matches(self, text: str) -> Iterator[AliasMatch]:
        if not self._built:
            return
        for end_idx, (forme, entity_id) in self._automaton.iter(text):
            start = end_idx - len(forme) + 1
            yield AliasMatch(entity_id=entity_id, forme_zh=forme, start=start, end=end_idx + 1)
