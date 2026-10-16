"""QA déterministe (invariant 5, étage 1) : contrôles objectifs, sans LLM.

Chaque contrôle retourne un `DeterministicCheck` (nom, passé, détails). Les contrôles
sont purs et testables unitairement. Couvrent : alignement, balisage inline, CJK
résiduel, ratio de longueur, nombres, noms de bible, boucles, ponctuation des
dialogues, tu/vous.
"""

from __future__ import annotations

import re
from collections import Counter

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import Bible
from factory.models.qa import DeterministicCheck

# Types de segments traduits (author_note est conservé tel quel, non traduit).
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system"}

# Bornes du ratio longueur fr/zh par type (ni résumé, ni inflation). Le français est
# plus verbeux que le chinois ; les segments courts ont un ratio élevé (surcoût fixe).
RATIO_BOUNDS: dict[str, tuple[float, float]] = {
    "dialogue": (0.4, 4.0),
    "narration": (0.5, 4.0),
    "poem": (0.3, 5.0),
    "system": (0.4, 4.0),
    "author_note": (0.0, 10.0),
}

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
NUMBER_RE = re.compile(r"\d+")
INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")


def _check(name: str, passed: bool, details: str | None = None) -> DeterministicCheck:
    return DeterministicCheck(name=name, passed=passed, details=details if not passed else None)


def check_alignment(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Chaque segment de la fenêtre est traduit, même ensemble d'IDs, aucun en trop."""
    expected = window.segment_ids
    got = list(translations.keys())
    missing = [sid for sid in expected if sid not in translations]
    extra = [sid for sid in got if sid not in set(expected)]
    if missing or extra:
        details = f"manquants={missing} superflus={extra}"
        return _check("alignment", False, details)
    if len(got) != len(expected):
        return _check("alignment", False, f"doublons : {len(got)} traductions pour {len(expected)} segments")
    return _check("alignment", True)


def check_inline_tags(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """L'équilibre du balisage inline est préservé (mêmes jetons, mêmes positions logiques)."""
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        src_tags = Counter(INLINE_TAG_RE.findall(seg.source_text))
        fr_tags = Counter(INLINE_TAG_RE.findall(fr))
        if src_tags != fr_tags:
            return _check("inline_tags", False, f"{seg.id} : source={dict(src_tags)} fr={dict(fr_tags)}")
    return _check("inline_tags", True)


def check_cjk_residual(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Aucun caractère chinois résiduel dans la traduction (hors author_note)."""
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        matches = CJK_RE.findall(fr)
        if matches:
            sample = "".join(matches[:10])
            return _check("cjk_residual", False, f"{seg.id} : {len(matches)} CJK résiduels ({sample})")
    return _check("cjk_residual", True)


def check_ratio(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Le ratio de longueur fr/zh reste dans les bornes par type."""
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        if seg.char_count == 0:
            continue
        lo, hi = RATIO_BOUNDS.get(seg.type, (0.5, 3.0))
        ratio = len(fr) / seg.char_count
        if ratio < lo or ratio > hi:
            return _check("ratio", False, f"{seg.id} : ratio {ratio:.2f} hors bornes [{lo}, {hi}]")
    return _check("ratio", True)


def check_numbers(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Tous les nombres du source apparaissent dans la traduction."""
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        for num in set(NUMBER_RE.findall(seg.source_text)):
            if num not in fr:
                return _check("numbers", False, f"{seg.id} : nombre « {num} » absent de la traduction")
    return _check("numbers", True)


def check_names(
    window: Window, translations: dict[str, str], bible: Bible, alias_index: AliasIndex
) -> DeterministicCheck:
    """Les termes de bible présents dans le source apparaissent dans la traduction."""
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        fr_norm = _normalize(fr)
        for entity_id in alias_index.entities_in(seg.source_text):
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            if _normalize(decision.traduction_fr) not in fr_norm:
                return _check(
                    "names", False, f"{seg.id} : terme de bible « {decision.traduction_fr} » absent"
                )
    return _check("names", True)


def check_loops(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Pas de boucle : deux segments distincts ne partagent pas la même traduction."""
    seen: dict[str, str] = {}
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "").strip()
        if not fr:
            continue
        if fr in seen and seen[fr] != seg.source_text:
            return _check("loops", False, f"{seg.id} : traduction identique à {seen[fr]}")
        seen.setdefault(fr, seg.source_text)
    return _check("loops", True)


def check_dialogue_punctuation(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Les dialogues du source contenant des guillemets chinois en gardent en sortie."""
    for seg in window.segments:
        if seg.type != "dialogue":
            continue
        fr = translations.get(seg.id, "")
        if _has_chinese_quotes(seg.source_text) and '"' not in fr and "«" not in fr:
            return _check("dialogue_punctuation", False, f"{seg.id} : dialogue sans guillemets en sortie")
    return _check("dialogue_punctuation", True)


def check_tu_vous(
    window: Window, translations: dict[str, str], bible: Bible, alias_index: AliasIndex
) -> DeterministicCheck:
    """Contrôle heuristique de cohérence tu/vous sur la matrice d'appel.

    Vérifie que, pour un couple présent dans la fenêtre avec une règle d'appel, la
    traduction ne mélange pas les formes (présence d'au moins un marqueur de la forme
    attendue). Contrôle souple : ne déclenche que sur mélange manifeste.
    """
    entity_by_id = {e.id: e for e in bible.entities}
    for rule in bible.address_rules:
        if rule.entity_a not in alias_index.entities_in(window.text):
            continue
        if rule.entity_b not in alias_index.entities_in(window.text):
            continue
        a = entity_by_id.get(rule.entity_a)
        b = entity_by_id.get(rule.entity_b)
        if a is None or b is None:
            continue
        fr = " ".join(translations.values())
        has_tu = _has_tu_marker(fr)
        has_vous = _has_vous_marker(fr)
        if rule.form == "tu" and has_vous and not has_tu:
            return _check("tu_vous", False, f"{a.canonical_zh}↔{b.canonical_zh} : « vous » mais règle « tu »")
        if rule.form == "vous" and has_tu and not has_vous:
            return _check("tu_vous", False, f"{a.canonical_zh}↔{b.canonical_zh} : « tu » mais règle « vous »")
    return _check("tu_vous", True)


def run_deterministic_checks(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
) -> list[DeterministicCheck]:
    """Tous les contrôles déterministes, dans l'ordre."""
    return [
        check_alignment(window, translations),
        check_inline_tags(window, translations),
        check_cjk_residual(window, translations),
        check_ratio(window, translations),
        check_numbers(window, translations),
        check_names(window, translations, bible, alias_index),
        check_loops(window, translations),
        check_dialogue_punctuation(window, translations),
        check_tu_vous(window, translations, bible, alias_index),
    ]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _has_chinese_quotes(text: str) -> bool:
    return any(ch in text for ch in "“”「」『』")


def _has_tu_marker(text: str) -> bool:
    return bool(re.search(r"\b(tu|te|toi|tes|t'\w+|ton|ta)\b", text, re.IGNORECASE))


def _has_vous_marker(text: str) -> bool:
    return bool(re.search(r"\b(vous|votre|vos|vôtre)\b", text, re.IGNORECASE))
