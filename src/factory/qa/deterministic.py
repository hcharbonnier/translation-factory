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
from factory.context.assembler import Window, _address_rules_a_date
from factory.languages import get_profile
from factory.models.bible import AddressRule, Bible
from factory.models.qa import CheckSeverity, DeterministicCheck
from factory.models.translation import SceneAnalysis
from factory.qa import term_check
from factory.qa.generic import GenericThresholds, run_generic_checks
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
    severity: CheckSeverity = CheckSeverity.BLOCKING,
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=segment_ids or [],
        severity=severity,
    )


#: Détails bornés (B-6, collecte exhaustive) : `segment_ids` porte **tous** les
#: segments fautifs, `details` n'arbitre que la lisibilité (jamais la
#: réparation, qui lit `segment_ids`).
_DETAILS_LIMIT = 5


def _fragments(parts: list[str]) -> str:
    """Fragments d'échec joints, bornés à `_DETAILS_LIMIT` + reliquat compté."""
    if len(parts) <= _DETAILS_LIMIT:
        return " ; ".join(parts)
    rest = len(parts) - _DETAILS_LIMIT
    return " ; ".join(parts[:_DETAILS_LIMIT]) + f" (+{rest} autre(s))"


def check_alignment(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Chaque segment de la fenêtre est traduit, même ensemble d'IDs, aucun en trop.

    Collecte exhaustive (B-6) : tous les manquants dans `segment_ids`, listes
    tronquées dans `details`.
    """
    expected = window.segment_ids
    got = list(translations.keys())
    missing = [sid for sid in expected if sid not in translations]
    extra = [sid for sid in got if sid not in set(expected)]
    if missing or extra:
        parts = [f"{sid} : absent" for sid in missing] + [
            f"{sid} : superflu" for sid in extra
        ]
        return _check("alignment", False, _fragments(parts), missing)
    return _check("alignment", True)


def check_inline_tags(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """L'équilibre du balisage inline est préservé (mêmes jetons, mêmes positions logiques).

    Collecte exhaustive (B-6) : tous les segments déséquilibrés.
    """
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        src_tags = Counter(INLINE_TAG_RE.findall(seg.source_text))
        fr_tags = Counter(INLINE_TAG_RE.findall(fr))
        if src_tags != fr_tags:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : source={dict(src_tags)} cible={dict(fr_tags)}")
    if suspects:
        return _check("inline_tags", False, _fragments(parts), suspects)
    return _check("inline_tags", True)


def check_cjk_residual(
    window: Window, translations: dict[str, str], source_language: str = "zh-s"
) -> DeterministicCheck:
    """Aucun caractère du script source résiduel dans la traduction (hors author_note).

    Collecte exhaustive (B-6) : tous les segments avec résidu.
    """
    profile = get_profile(source_language)
    residual_re = profile.residual_re
    if residual_re is None:
        return _check("cjk_residual", True)
    label = "CJK" if source_language.startswith("zh") else source_language.upper().replace("-", "_")
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        matches = residual_re.findall(fr)
        if matches:
            sample = "".join(matches[:10])
            suspects.append(seg.id)
            parts.append(f"{seg.id} : {len(matches)} {label} résiduels ({sample})")
    if suspects:
        return _check("cjk_residual", False, _fragments(parts), suspects)
    return _check("cjk_residual", True)


def check_ratio(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Le ratio de longueur reste dans les bornes de la paire (source, cible).

    Collecte exhaustive (B-6) : tous les segments hors bornes.
    """
    bounds = RATIO_BOUNDS.get((source_language, target_language))
    parts: list[str] = []
    suspects: list[str] = []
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
            suspects.append(seg.id)
            parts.append(f"{seg.id} : ratio {ratio:.2f} hors bornes [{lo}, {hi}]")
    if suspects:
        return _check(
            "ratio", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
        )
    return _check("ratio", True, severity=CheckSeverity.WARNING)


def check_numbers(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Tous les nombres du source apparaissent dans la traduction.

    Collecte exhaustive (B-6) : tous les segments avec nombre absent.
    """
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        missing = sorted(n for n in set(NUMBER_RE.findall(seg.source_text)) if n not in fr)
        if missing:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : nombre(s) {missing[:_DETAILS_LIMIT]} absent(s)")
    if suspects:
        return _check("numbers", False, _fragments(parts), suspects)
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
    Collecte exhaustive (B-6) : tous les segments fautifs, premier échec par
    segment dans `details`.
    """
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in bible.decisions)
    alias_forms_by_entity: dict[str, list[str]] = {}
    for alias in bible.aliases:
        alias_forms_by_entity.setdefault(alias.entity_id, []).append(alias.alias_form)
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        seg_failure: str | None = None
        for entity_id in alias_index.entities_in(seg.source_text):
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            if not term_check.term_present(
                decision.target_form, fr, mode, target_language=target_language
            ):
                seg_failure = seg_failure or (
                    f"{seg.id} : terme de bible « {decision.target_form} » absent"
                )
                continue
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
                seg_failure = seg_failure or (
                    f"{seg.id} : insertion parasite « {sample} » à côté de « {decision.target_form} »"
                )
        if seg_failure is not None:
            suspects.append(seg.id)
            parts.append(seg_failure)
    if suspects:
        return _check("names", False, _fragments(parts), suspects)
    return _check("names", True)


def check_loops(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Pas de boucle : deux segments distincts ne partagent pas la même traduction.

    Collecte exhaustive (B-6) : tous les segments répétés.
    """
    seen: dict[str, str] = {}
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "").strip()
        if not fr:
            continue
        if fr in seen and seen[fr] != seg.source_text:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : traduction identique à {seen[fr]}")
        else:
            seen.setdefault(fr, seg.source_text)
    if suspects:
        return _check(
            "loops", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
        )
    return _check("loops", True, severity=CheckSeverity.WARNING)


def check_dialogue_punctuation(
    window: Window, translations: dict[str, str], source_language: str = "zh-s"
) -> DeterministicCheck:
    """Les dialogues du source contenant des guillemets typographiques en gardent en sortie.

    Pour zh : vérifie les guillemets chinois (avant normalisation) ; pour les autres
    langues : vérifie les guillemets du profil source. Collecte exhaustive (B-6) :
    tous les dialogues sans guillemets en sortie.
    """
    if source_language.startswith("zh"):
        src_quote_chars = "\u201c\u201d\u300c\u300d\u300e\u300f"
    else:
        src_quote_chars = "".join(get_profile(source_language).dialog_quotes)
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type != "dialogue":
            continue
        fr = translations.get(seg.id, "")
        has_src_quotes = any(q in seg.source_text for q in src_quote_chars)
        has_dst_quotes = any(q in fr for q in ('"', "\u00ab"))
        if has_src_quotes and not has_dst_quotes:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : dialogue sans guillemets en sortie")
    if suspects:
        return _check("dialogue_punctuation", False, _fragments(parts), suspects)
    return _check("dialogue_punctuation", True)


def _rule_pair(entity_a: str, entity_b: str) -> tuple[str, str]:
    return (entity_a, entity_b) if entity_a <= entity_b else (entity_b, entity_a)


def _scene_pairs(scene: SceneAnalysis, bible: Bible) -> dict[str, set[tuple[str, str]]]:
    """Paires d'entités par segment, résolues via la table d'alias (jamais par LLM au runtime)."""
    forms: dict[str, set[str]] = {}
    for entity in bible.entities:
        forms.setdefault(entity.canonical_form, set()).add(entity.id)
    for alias in bible.aliases:
        forms.setdefault(alias.alias_form, set()).add(alias.entity_id)
    pairs: dict[str, set[tuple[str, str]]] = {}
    for speaker in scene.speakers:
        if speaker.addressed_to is None:
            continue
        for entity_a in forms.get(speaker.entity, set()):
            for entity_b in forms.get(speaker.addressed_to, set()):
                if entity_a != entity_b:
                    pairs.setdefault(speaker.segment_id, set()).add(
                        _rule_pair(entity_a, entity_b)
                    )
    return pairs


def _tu_vous_violates(rule: AddressRule, text: str, markers: dict[str, re.Pattern[str]]) -> bool:
    tu = markers.get("tu")
    vous = markers.get("vous")
    has_tu = bool(tu and tu.search(text))
    has_vous = bool(vous and vous.search(text))
    if rule.form == "tu":
        return has_vous and not has_tu
    if rule.form == "vous":
        return has_tu and not has_vous
    return False


def check_tu_vous(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    scene: SceneAnalysis | None = None,
) -> DeterministicCheck:
    """Contrôle T-V par segment, règles à date et attribution de scène.

    Sans scène, une seule règle applicable autorise un repli conservateur ;
    plusieurs couples non attribués ne sont pas mélangés (ils seraient autant de
    faux positifs/faux négatifs). Tous les segments fautifs sont collectés.
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return _check("tu_vous", True, severity=CheckSeverity.WARNING)
    markers = profile.politeness.markers
    present = alias_index.entities_in(window.text)
    rules = _address_rules_a_date(bible, present, window.chapter_index)
    if not rules:
        return _check("tu_vous", True, severity=CheckSeverity.WARNING)

    entities = {entity.id: entity for entity in bible.entities}
    candidates: list[tuple[str, AddressRule]] = []
    if scene is not None and scene.speakers:
        pairs = _scene_pairs(scene, bible)
        for segment in window.segments:
            if segment.id not in translations:
                continue
            segment_pairs = pairs.get(segment.id, set())
            for rule in rules:
                if _rule_pair(rule.entity_a, rule.entity_b) in segment_pairs:
                    candidates.append((segment.id, rule))
    elif len(rules) == 1:
        candidates = [
            (segment.id, rules[0])
            for segment in window.segments
            if segment.id in translations
        ]

    failures: list[tuple[str, str, str]] = []
    for segment_id, rule in candidates:
        if not _tu_vous_violates(rule, translations[segment_id], markers):
            continue
        entity_a = entities.get(rule.entity_a)
        entity_b = entities.get(rule.entity_b)
        label = (
            f"{entity_a.canonical_form if entity_a else rule.entity_a}"
            f"↔{entity_b.canonical_form if entity_b else rule.entity_b}"
        )
        failures.append((segment_id, label, rule.form))
    if not failures:
        return _check("tu_vous", True, severity=CheckSeverity.WARNING)
    segment_ids = list(dict.fromkeys(segment_id for segment_id, _label, _form in failures))
    details = _fragments(
        [
            f"{segment_id} : {label} : registre « {form} » attendu"
            for segment_id, label, form in failures
        ]
    )
    return _check("tu_vous", False, details, segment_ids, severity=CheckSeverity.WARNING)


def run_deterministic_checks(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    scene: SceneAnalysis | None = None,
    generic: GenericThresholds | None = None,
) -> list[DeterministicCheck]:
    """Tous les contrôles déterministes, dans l'ordre (spécifiques puis génériques B-5)."""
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
        check_tu_vous(window, translations, bible, alias_index, target_language, scene=scene),
        *run_generic_checks(
            window, translations, source_language, target_language, generic, bible=bible
        ),
    ]
