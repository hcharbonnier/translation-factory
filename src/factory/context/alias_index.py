"""Index d'alias Aho-Corasick (invariant 3 : matching exact sur la table d'alias).

La détection des entités dans une fenêtre de texte repose sur un automaton
Aho-Corasick construit sur les formes d'alias — plus fiable que le vectoriel pour
les noms propres. L'index est sans état et immuable une fois construit.

D-2 : les matchs de script à espaces respectent les **frontières de mots**
(« Han » ne matche pas dans « Hannah ») ; les formes de script sans espaces
(han, kana) restent des sous-chaînes (« 林黛玉 » matche dans « 贾母道林黛玉 »).
La règle du profil source (`TermRules.word_boundaries`) est portée par
`source_language` ; sans profil, la décision est prise par script de la forme
(`languages.alias_match_word_bounded`).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import ahocorasick

from factory.languages import alias_form_word_bounded, alias_match_word_bounded, get_profile


@dataclass(frozen=True)
class AliasMatch:
    """Une occurrence d'un alias dans le texte."""

    entity_id: str
    form: str
    start: int  # inclus
    end: int  # exclus


class AliasIndex:
    """Automaton Aho-Corasick sur la table d'alias (form → entity_id)."""

    def __init__(
        self, aliases: Iterable[tuple[str, str]], *, source_language: str | None = None
    ) -> None:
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
        #: Politique de frontières du profil source (None = décision par script
        #: de la forme, `languages.alias_match_word_bounded`).
        self._word_boundaries = (
            get_profile(source_language).term_rules.word_boundaries
            if source_language is not None
            else None
        )

    def __len__(self) -> int:
        return len(self._forms)

    def _accepted(self, text: str, form: str, start: int) -> bool:
        if not alias_match_word_bounded(form, word_boundaries=self._word_boundaries):
            return True
        return alias_form_word_bounded(text, form, start)

    def detect(self, text: str) -> list[AliasMatch]:
        """Toutes les occurrences d'alias dans `text` (ordre d'apparition)."""
        return list(self.iter_matches(text))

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
            if not self._accepted(text, forme, start):
                continue
            yield AliasMatch(entity_id=entity_id, form=forme, start=start, end=end_idx + 1)
