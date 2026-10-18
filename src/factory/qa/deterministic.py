"""QA déterministe (invariant 5, étage 1) : contrôles objectifs, sans LLM.

Chaque contrôle retourne un `DeterministicCheck` (nom, passé, détails, segments
suspects). Les contrôles sont purs et testables unitairement. Couvrent :
alignement, balisage inline, résiduel de script source, ratio de longueur (par
paire), nombres, noms de bible, omissions, boucles, ponctuation des dialogues,
vouvoiement (par profil cible).

`segment_ids` porte les IDs stables des segments fautifs (invariant 1) : la
réparation ciblée de `translation/pipeline.py` les re-traduit, `details` reste
lisible.
"""

from __future__ import annotations

import re
from collections import Counter

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.languages import get_profile
from factory.models.bible import Bible
from factory.models.qa import DeterministicCheck
from factory.qa import term_check
from factory.qa.omission import check_omission

# Types de segments traduits (author_note est conservé tel quel, non traduit).
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system"}

# Bornes du ratio longueur par paire (source, cible) et par type.
# Le français est plus verbeux que le chinois ; les segments courts ont un ratio élevé.
# Les paires non calibrées utilisent `_DEFAULT_RATIO`.
_ZH_FR_RATIOS: dict[str, tuple[float, float]] = {
    "dialogue": (0.4, 4.0),
    "narration": (0.5, 4.0),
    "poem": (0.3, 5.0),
    "system": (0.4, 4.0),
    "author_note": (0.0, 10.0),
}
RATIO_BOUNDS: dict[tuple[str, str], dict[str, tuple[float, float]]] = {
    ("zh-s", "fr"): _ZH_FR_RATIOS,
    ("zh-t", "fr"): _ZH_FR_RATIOS,
}
_DEFAULT_RATIO: tuple[float, float] = (0.5, 3.0)

NUMBER_RE = re.compile(r"\d+")
INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=segment_ids or [],
    )


def check_alignment(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Chaque segment de la fenêtre est traduit, même ensemble d'IDs, aucun en trop."""
    expected = window.segment_ids
    got = list(translations.keys())
    missing = [sid for sid in expected if sid not in translations]
    extra = [sid for sid in got if sid not in set(expected)]
    if missing or extra:
        details = f"manquants={missing} superflus={extra}"
        return _check("alignment", False, details, missing)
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
            return _check(
                "inline_tags", False, f"{seg.id} : source={dict(src_tags)} fr={dict(fr_tags)}", [seg.id]
            )
    return _check("inline_tags", True)


def check_cjk_residual(
    window: Window, translations: dict[str, str], source_language: str = "zh-s"
) -> DeterministicCheck:
    """Aucun caractère du script source résiduel dans la traduction (hors author_note)."""
    profile = get_profile(source_language)
    residual_re = profile.residual_re
    if residual_re is None:
        return _check("cjk_residual", True)
    label = "CJK" if source_language.startswith("zh") else source_language.upper().replace("-", "_")
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        matches = residual_re.findall(fr)
        if matches:
            sample = "".join(matches[:10])
            return _check(
                "cjk_residual", False, f"{seg.id} : {len(matches)} {label} résiduels ({sample})", [seg.id]
            )
    return _check("cjk_residual", True)


def check_ratio(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Le ratio de longueur reste dans les bornes de la paire (source, cible)."""
    bounds = RATIO_BOUNDS.get((source_language, target_language))
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        if seg.char_count == 0:
            continue
        if bounds is not None:
            lo, hi = bounds.get(seg.type, _DEFAULT_RATIO)
        else:
            lo, hi = _DEFAULT_RATIO
        ratio = len(fr) / seg.char_count
        if ratio < lo or ratio > hi:
            return _check(
                "ratio", False, f"{seg.id} : ratio {ratio:.2f} hors bornes [{lo}, {hi}]", [seg.id]
            )
    return _check("ratio", True)


def check_numbers(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Tous les nombres du source apparaissent dans la traduction."""
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        for num in set(NUMBER_RE.findall(seg.source_text)):
            if num not in fr:
                return _check(
                    "numbers", False, f"{seg.id} : nombre « {num} » absent de la traduction", [seg.id]
                )
    return _check("numbers", True)


def check_names(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
) -> DeterministicCheck:
    """Les termes de bible présents dans le source apparaissent dans la traduction.

    Correspondance par `qa.term_check` (frontières de mots + flexions selon le
    profil de langue cible, jamais de sous-chaîne) : « Secte » ne matche pas
    « respect » ; « Lin Daiyu » matche « de Lin Daiyu ». Les insertions parasites
    (bon terme ajouté + variante d'**alias connue** non retirée) sont signalées
    au même passage — un mot nu inconnu (nom commun) n'est jamais un parasite.
    """
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in bible.decisions)
    alias_forms_by_entity: dict[str, list[str]] = {}
    for alias in bible.aliases:
        alias_forms_by_entity.setdefault(alias.entity_id, []).append(alias.alias_form)
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        for entity_id in alias_index.entities_in(seg.source_text):
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            if not term_check.term_present(
                decision.target_form, fr, mode, target_language=target_language
            ):
                return _check(
                    "names",
                    False,
                    f"{seg.id} : terme de bible « {decision.target_form} » absent",
                    [seg.id],
                )
            others = tuple(f for f in decided_forms if f != decision.target_form)
            strays = term_check.find_stray_forms(
                decision.target_form,
                fr,
                others,
                target_language=target_language,
                mode=mode,
                alias_forms=tuple(alias_forms_by_entity.get(entity_id, ())),
            )
            if strays:
                sample = ", ".join(s.core for s in strays[:3])
                return _check(
                    "names",
                    False,
                    f"{seg.id} : insertion parasite « {sample} » à côté de « {decision.target_form} »",
                    [seg.id],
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
            return _check(
                "loops", False, f"{seg.id} : traduction identique à {seen[fr]}", [seg.id]
            )
        seen.setdefault(fr, seg.source_text)
    return _check("loops", True)


def check_dialogue_punctuation(
    window: Window, translations: dict[str, str], source_language: str = "zh-s"
) -> DeterministicCheck:
    """Les dialogues du source contenant des guillemets typographiques en gardent en sortie.

    Pour zh : vérifie les guillemets chinois (avant normalisation) ; pour les autres
    langues : vérifie les guillemets du profil source.
    """
    if source_language.startswith("zh"):
        src_quote_chars = "\u201c\u201d\u300c\u300d\u300e\u300f"
    else:
        src_quote_chars = "".join(get_profile(source_language).dialog_quotes)
    for seg in window.segments:
        if seg.type != "dialogue":
            continue
        fr = translations.get(seg.id, "")
        has_src_quotes = any(q in seg.source_text for q in src_quote_chars)
        has_dst_quotes = any(q in fr for q in ('"', "\u00ab"))
        if has_src_quotes and not has_dst_quotes:
            return _check(
                "dialogue_punctuation",
                False,
                f"{seg.id} : dialogue sans guillemets en sortie",
                [seg.id],
            )
    return _check("dialogue_punctuation", True)


def check_tu_vous(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
) -> DeterministicCheck:
    """Contrôle heuristique de cohérence de vouvoiement sur la matrice d'appel.

    Actif uniquement si le profil de langue cible définit des marqueurs de vouvoiement.
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return _check("tu_vous", True)
    markers = profile.politeness.markers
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
        has_form_a = bool(markers.get("tu") and markers["tu"].search(fr))
        has_form_b = bool(markers.get("vous") and markers["vous"].search(fr))
        label = f"{a.canonical_form}↔{b.canonical_form}"
        if rule.form == "tu" and has_form_b and not has_form_a:
            return _check("tu_vous", False, f"{label} : « vous » mais règle « tu »")
        if rule.form == "vous" and has_form_a and not has_form_b:
            return _check("tu_vous", False, f"{label} : « tu » mais règle « vous »")
    return _check("tu_vous", True)


def run_deterministic_checks(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> list[DeterministicCheck]:
    """Tous les contrôles déterministes, dans l'ordre."""
    return [
        check_alignment(window, translations),
        check_inline_tags(window, translations),
        check_cjk_residual(window, translations, source_language),
        check_ratio(window, translations, source_language, target_language),
        check_numbers(window, translations),
        check_names(window, translations, bible, alias_index, target_language),
        check_omission(window, translations, source_language),
        check_loops(window, translations),
        check_dialogue_punctuation(window, translations, source_language),
        check_tu_vous(window, translations, bible, alias_index, target_language),
    ]
