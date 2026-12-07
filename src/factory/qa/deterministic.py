"""QA déterministe (invariant 5, étage 1) : contrôles objectifs, sans LLM.

Chaque contrôle retourne un `DeterministicCheck` (nom, passé, détails, segments
suspects). Les contrôles sont purs et testables unitairement. Couvrent :
alignement, balisage inline, résiduel de script source (filtré par le script de
la cible : `zh->ja` ne signale pas les kanji légitimes), ratio de longueur
(politique à trois niveaux : bornes mesurées de la paire, sinon défauts
génériques par famille de scripts du source avec état `default` explicite,
sinon estimation en ligne au-delà de `RATIO_ONLINE_MIN_SAMPLES` segments
mesurés — B-9),
nombres (frontières, séparateurs par profil + groupement arabe universel,
numéraux idéographiques déclarés par le profil, mots — B-9),
noms de bible, omissions, boucles, ponctuation des dialogues (guillemets du
profil source élargis à sa typographie, sortie attendue selon la typographie de
la cible — B-9), vouvoiement (par profil cible).

`segment_ids` porte les IDs stables des segments fautifs (invariant 1) : la
réparation ciblée de `translation/pipeline.py` les re-traduit, `details` reste
lisible.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Literal

from factory.bible import short_forms as _short_forms
from factory.bible.short_forms import distinctive_tokens as _distinctive_tokens
from factory.bible.short_forms import outermost_match_forms as _outermost_match_forms
from factory.bible.short_forms import outermost_matches as _outermost_matches
from factory.bible.short_forms import present_short_runs as _present_short_runs
from factory.bible.short_forms import short_alias_present as _short_alias_present
from factory.context.alias_index import AliasIndex, AliasMatch
from factory.context.assembler import (
    Window,
    _address_rules_a_date,
    _alias_visible,
    _aliases_by_entity,
    _decision_by_entity,
    _entity_visible,
    _genders_a_date,
)
from factory.languages import (
    TYPOGRAPHY_REGISTRY,
    GenderRules,
    LanguageProfile,
    NameQaRules,
    NumberQaRules,
    ProfileStatus,
    TermRules,
    chinese_to_int,
    get_profile,
    normalize_language_code,
    ratio_bounds_registry,
    roman_to_int,
)
from factory.models.bible import (
    GENDER_LABELS,
    AddressRule,
    Bible,
    Entity,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType
from factory.models.qa import (
    CheckEvidence,
    CheckSeverity,
    DeterministicCheck,
    RatioCalibration,
)
from factory.models.translation import SceneAnalysis
from factory.qa import term_check
from factory.qa.address_matrix import register_violates, resolve_segment_address
from factory.qa.generic import GenericThresholds, run_generic_checks
from factory.qa.omission import check_omission
from factory.qa.scripts import (
    augment_number_separators,
    is_chinese_language,
    residual_matches,
    roman_numerals_for_target,
    source_dialogue_quotes,
)

# Types de segments traduits (author_note est conservé tel quel, non traduit).
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

# Compatibilité des noms privés historiques de ce module (tests unitaires) :
# les helpers vivent désormais dans `factory.bible.short_forms`, partagés avec
# l'audit. Les alias gardent la surface interne de `deterministic`.
_NAME_TOKEN_RE = _short_forms.NAME_TOKEN_RE
_SHORT_RUN_MAX_TOKENS = _short_forms.SHORT_RUN_MAX_TOKENS
_is_strict_short_form = _short_forms.is_strict_short_form
_short_form_key = _short_forms.short_form_key
_short_target_runs = _short_forms.short_target_runs

# Bornes du ratio longueur par paire (source, cible) et par type. Le registre
# est **construit depuis les profils cibles** (`QaProfile.ratio.bounds_by_source`,
# `languages.ratio_bounds_registry`) : le couple de référence `zh→fr` est calibré
# dans le profil `fr`, aucune borne de paire n'est codée ici. Les paires non
# calibrées utilisent les bornes de famille du script source (`ratio_bounds`).
RATIO_BOUNDS: dict[tuple[str, str], dict[str, tuple[float, float]]] = (
    ratio_bounds_registry()
)
#: Repli générique historique (sonde `ratio-bounds`), indépendant de toute paire.
_DEFAULT_RATIO: tuple[float, float] = (0.5, 3.0)

# Chiffres à **frontières** (B-9) : `\d` couvre l'ASCII et la pleine largeur
# (catégorie Nd) ; les bornes excluent la sous-chaîne (« 12 » satisfait
# désormais « 123 » — le défaut A8 disparaît).
NUMBER_RE = re.compile(r"(?<!\d)\d+(?!\d)")
# Nombres décimaux (point ou virgule), à frontières : la normalisation décimale
# compare les valeurs (« 3,5 » ≡ « 3.5 ») sans confondre avec un groupement
# (retiré avant, selon le profil).
DECIMAL_NUMBER_RE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)(?!\d)")
INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

#: Séparateurs de **groupement** entre chiffres (w003, w005) : « 8 000 » est une
#: seule valeur quel que soit le profil, y compris un source chinois dont le
#: profil ne déclare que la virgule. Tous les blancs **horizontaux** Unicode
#: (espace, insecable U+00A0, fine insecable U+202F, figure U+2007,
#: idéographique U+3000, tabulation U+0009, ogham U+1680…) et les séparateurs
#: invisibles (U+200B ZWSP, ZWNJ/ZWJ, U+2060 word joiner, U+FEFF BOM) sont
#: couverts — la typographie d'export peut insérer l'un ou l'autre sans créer de
#: faux positif. Les **sauts de ligne** (``\n``, ``\r``, U+2028/U+2029) sont
#: volontairement exclus : ils ne sont jamais un groupement de milliers, et les
#: fusionner transformerait une omission réelle en faux négatif. Le groupe
#: suivant doit faire exactement trois chiffres pour ne pas fusionner une
#: énumération séparée par des espaces (« 8 9 10 »).
_GROUP_SEPARATOR_CLASS = (
    r" \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
    r"\u200b\u200c\u200d\u2060\ufeff"
)
_SPACE_GROUP_RE = re.compile(
    rf"(?<=\d)[{_GROUP_SEPARATOR_CLASS}](?=\d{{3}}(?!\d))"
)

#: Lettres latines majuscules : un nombre collé à l'une d'elles est un
#: **identifiant** (« 4S », « 3D », « 5G », « A4 »), pas une quantité (w003).
#: Les minuscules sont laissées lisibles pour ne pas perdre une quantité portant
#: une unité collée (« 100km »).
_ASCII_UPPER = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")

# Les numéraux **idéographiques** (scripts han/kana) sont entièrement décrits
# par les profils `QaProfile.numbers` (chiffres, unités, lexèmes figés) : le
# contrôle générique ne connaît aucun caractère de langue, il lit le profil.

# Nombres romains en cible (latine) : canoniques stricts (`roman_to_int`),
# majuscules multi-caractères seulement (« XII » ; « I » seul = pronom anglais,
# bruit inutile — connaissance limite documentée, le « chapitre I » romain
# reste non reconnu côté cible).
ROMAN_RE = re.compile(r"(?<![A-Za-z])([IVXLCDM]{2,})(?![A-Za-z])")


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
    severity: CheckSeverity = CheckSeverity.BLOCKING,
    calibration: RatioCalibration | None = None,
    evidence: list[CheckEvidence] | None = None,
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=segment_ids or [],
        severity=severity,
        calibration=calibration,
        evidence=evidence or [],
    )


#: Détails bornés (B-6, collecte exhaustive) : `segment_ids` porte **tous** les
#: segments fautifs, `details` n'arbitre que la lisibilité (jamais la
#: réparation, qui lit `segment_ids`).
_DETAILS_LIMIT = 5

#: Politique de ratio à trois niveaux (B-9, revue 03/12) :
#:
#: 1. **paire calibrée** (`RATIO_BOUNDS` présent) : bornes mesurées par type de
#:    segment, comportement historique inchangé (non-régression zh→fr), état
#:    ``pair`` ;
#: 2. **paire non calibrée sous le seuil** : défauts génériques de la **famille
#:    de scripts du source** (`LanguageProfile.ratio_bounds`), état ``default``
#:    explicitement non calibré, `warning` seulement — aucune paire n'exige son
#:    propre corpus pour tourner ;
#: 3. **estimation en ligne** : à partir de `RATIO_ONLINE_MIN_SAMPLES` segments
#:    **mesurés** dans la fenêtre (plancher de longueur source appliqué), la
#:    médiane de fenêtre raffine les bornes (état ``online``, provenance portée
#:    par le check). Le seuil est une condition de **raffinement**, jamais un
#:    blocage : en dessous, on garde les défauts de famille.
#:
#: Les bornes en ligne (`médiane*0.4 .. médiane*3.0`, pré-enregistré 03/12 ;
#: dilatation réelle observée ~4,5× zh→en et ~6,8× zh→fr) sont élargies aux
#: bornes de famille (`min`/`max`) pour rester **au moins aussi permissives**.
RATIO_ONLINE_MIN_SAMPLES = 30
RATIO_ONLINE_LOW_FACTOR = 0.4
RATIO_ONLINE_HIGH_FACTOR = 3.0

#: Plancher statique du ratio quand un source alphabétique est traduit vers une
#: cible CJK (caractères cible / caractères source ~0,25–0,45).
ALPHABETIC_TO_CJK_RATIO_FLOOR = 0.15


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
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Aucun caractère du script source résiduel dans la traduction (hors author_note).

    Le motif vient du profil **source** (`LanguageProfile.residual_re`) ; chaque
    match est ensuite filtré par le script accepté de la **cible** (`qa.scripts`)
    pour ne pas signaler un caractère légitime partagé par les deux scripts
    (`zh->ja` : kanji ; `ja->zh` : seuls les kana restent résiduels). Cible de
    script inconnu : contrôle inerte. Collecte exhaustive (B-6) : tous les
    segments avec résidu.
    """
    profile = get_profile(source_language)
    residual_re = profile.residual_re
    if residual_re is None:
        return _check("cjk_residual", True)
    label = "CJK" if is_chinese_language(source_language) else source_language.upper().replace("-", "_")
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        matches = residual_matches(residual_re, fr, target_language)
        if matches:
            sample = "".join(matches[:10])
            suspects.append(seg.id)
            parts.append(f"{seg.id} : {len(matches)} {label} résiduels ({sample})")
    if suspects:
        return _check("cjk_residual", False, _fragments(parts), suspects)
    return _check("cjk_residual", True)


def _looks_like_enumeration(text: str, separators: Sequence[str], minimum: int) -> bool:
    """Énumération compacte (liste) : pas de la prose, aucun signal de ratio.

    Les séparateurs viennent du profil cible (`QaRatioRules`) ; le contrôle
    générique ne connaît aucune ponctuation de langue. Trois séparateurs ou plus
    dans un segment court suffisent à le neutraliser (une liste de courses n'a
    pas la dilatation d'une phrase).
    """
    if not separators or minimum <= 0:
        return False
    return sum(text.count(sep) for sep in separators) >= minimum


def check_ratio(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    ratio_bounds: Mapping[tuple[str, str], Mapping[str, tuple[float, float]]] | None = None,
) -> DeterministicCheck:
    """Le ratio de longueur reste dans les bornes effectives de la paire.

    B-9, politique à trois niveaux (revue 03/12) :

    - **paire calibrée** (registre construit depuis les profils cibles, ou
      injecté via `ratio_bounds`) : bornes mesurées **par type** de segment,
      comportement historique (non-régression du couple de référence), état
      ``pair``. Les types non calibrés du profil (`poem`, `author_note`) sont
      **neutralisés** : jamais comparés à une borne inventée (un poème mal typé
      ou une liste compacte ne déclenche plus de faux positif) ;
    - **paire non calibrée, sous `RATIO_ONLINE_MIN_SAMPLES` segments mesurés** :
      bornes **génériques** de la famille de scripts du source
      (`LanguageProfile.ratio_bounds`), état ``default`` explicitement non
      calibré — signal consultatif, jamais un blocage fonctionnel : aucune paire
      n'exige son propre corpus pour tourner (`ja->fr` reste `default`) ;
    - **à partir du seuil** : bornes **en ligne** dérivées de la médiane de
      fenêtre (`médiane*0.4 .. médiane*3.0`), élargies aux bornes de famille
      (`min`/`max`) pour rester au moins aussi permissives, état ``online`` avec
      provenance.

    `ratio_bounds` permet d'injecter un registre de calibration (tests,
    expériences) sans muter `RATIO_BOUNDS` : les bornes restent configurables et
    déterministes.

    Plancher de longueur source (`ratio_min_source_chars`) : sous le plancher,
    un segment est trop court pour porter un signal de ratio (2 hanzi → 8
    lettres latines explose sans être fautif) — il n'est ni mesuré ni signalé,
    et ne compte donc pas dans le seuil en ligne.

    Sévérité toujours `warning` : un échec ne déclenche jamais de réécriture ni
    ne fait échouer un job.

    Collecte exhaustive (B-6) : tous les segments hors bornes.
    """
    registry = RATIO_BOUNDS if ratio_bounds is None else ratio_bounds
    calibrated = registry.get((source_language, target_language))
    if calibrated is None:
        normalized_source = normalize_language_code(source_language)
        normalized_target = normalize_language_code(target_language)
        if normalized_source is not None and normalized_target is not None:
            normalized_key = (normalized_source, normalized_target)
            if normalized_key != (source_language, target_language):
                calibrated = registry.get(normalized_key)
    source_profile = get_profile(source_language)
    target_profile = get_profile(target_language)
    ratio_rules = target_profile.qa.ratio
    floor = source_profile.ratio_min_source_chars
    family_lo, family_hi = source_profile.ratio_bounds
    #: Famille de scripts du **source** : provenance portée par le check.
    source_family = source_profile.script or "other"
    # Les bornes de famille sont indexées sur le script du source ; une cible
    # CJK à partir d'un source alphabétique est bien plus courte en caractères
    # (en→zh ~0,25–0,45) : plancher élargi, la médiane de fenêtre fait le fin.
    if (
        target_profile.script in ("han", "japanese")
        and source_profile.script not in ("han", "japanese")
    ):
        family_lo = min(family_lo, ALPHABETIC_TO_CJK_RATIO_FLOOR)
    measured: list[tuple[Segment, float]] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        if seg.char_count < floor:
            continue
        if seg.type in ratio_rules.uncalibrated_types:
            continue
        if calibrated is not None and seg.type not in calibrated:
            continue
        if _looks_like_enumeration(
            seg.source_text,
            ratio_rules.enumeration_separators,
            ratio_rules.enumeration_min_separators,
        ):
            continue
        fr = translations.get(seg.id, "")
        measured.append((seg, len(fr) / seg.char_count))
    median = statistics.median(ratio for _seg, ratio in measured) if measured else None
    state: Literal["pair", "online", "default"]
    bounds_meta: list[float] | dict[str, list[float]]
    low: float | None = None
    high: float | None = None
    if calibrated is not None:
        state = "pair"
        bounds_meta = {
            seg_type: [lo, hi] for seg_type, (lo, hi) in calibrated.items()
        }
    elif len(measured) >= RATIO_ONLINE_MIN_SAMPLES:
        state = "online"
        assert median is not None
        low = min(family_lo, median * RATIO_ONLINE_LOW_FACTOR)
        high = max(family_hi, median * RATIO_ONLINE_HIGH_FACTOR)
        bounds_meta = [low, high]
    else:
        state = "default"
        low, high = family_lo, family_hi
        bounds_meta = [family_lo, family_hi]
    if not measured:
        return _check(
            "ratio", True, severity=CheckSeverity.WARNING,
            calibration=RatioCalibration(
                state=state,
                samples=0,
                median=None,
                bounds=bounds_meta,
                source_family=source_family,
            ),
        )
    parts: list[str] = []
    suspects: list[str] = []
    checked = 0
    for seg, ratio in measured:
        if calibrated is not None:
            bounds = calibrated.get(seg.type)
            if bounds is None:
                # Type absent du profil calibré : neutralisé (jamais la borne
                # d'un autre type — c'est le défaut « poème typé narration »).
                continue
            checked += 1
            lo, hi = bounds
            bounds_hint = f" hors bornes [{lo}, {hi}]"
            out = ratio < lo or ratio > hi
        elif state == "online":
            assert low is not None and high is not None
            checked += 1
            out = ratio < low or ratio > high
            bounds_hint = (
                f" hors bornes (en ligne [{low:.2f}, {high:.2f}], "
                f"médiane de fenêtre {median:.2f}, n={len(measured)})"
            )
        else:
            assert low is not None and high is not None
            checked += 1
            out = ratio < low or ratio > high
            bounds_hint = (
                f" hors bornes (famille {source_family} [{low}, {high}], "
                "non calibré)"
            )
        if out:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : ratio {ratio:.2f}{bounds_hint}")
    calibration = RatioCalibration(
        state=state,
        samples=checked,
        median=round(median, 4) if median is not None else None,
        bounds=bounds_meta,
        source_family=source_family,
    )
    if suspects:
        return _check(
            "ratio", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
            calibration=calibration,
        )
    return _check(
        "ratio", True, severity=CheckSeverity.WARNING, calibration=calibration
    )


def _separator_pat(separators: tuple[str, ...]) -> re.Pattern[str] | None:
    """Motif « séparateur entre deux chiffres » (groupement, B-9) — jamais décimal."""
    if not separators:
        return None
    joined = "|".join(re.escape(sep) for sep in separators)
    return re.compile(rf"(?<=\d)(?:{joined})(?=\d)")


def _decimal_sep(profile: LanguageProfile) -> str:
    """Séparateur décimal déclaré par la typographie du profil (défaut ``.``)."""
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    return typography.number_decimal_sep if typography is not None else "."


def _normalize_numeric_token(token: str) -> str:
    """Chiffres Unicode (pleine largeur, arabo-indiens…) → chiffres ASCII."""
    out: list[str] = []
    for char in token:
        if char.isdigit():
            try:
                out.append(str(unicodedata.digit(char)))
            except (TypeError, ValueError):
                out.append(char)
        else:
            out.append(char)
    return "".join(out)


def _to_decimal(token: str, decimal_sep: str) -> Decimal | None:
    normalized = _normalize_numeric_token(token)
    if decimal_sep != ".":
        normalized = normalized.replace(decimal_sep, ".")
    normalized = normalized.replace(",", ".")
    if normalized.count(".") > 1:
        return None
    try:
        return Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None


def _near_marker(text: str, start: int, end: int, markers: tuple[str, ...]) -> bool:
    """Un marqueur d'approximation jouxte-t-il le nombre (fenêtre courte) ?"""
    if not markers:
        return False
    head = text[max(0, start - 4) : start]
    tail = text[end : end + 4]
    return any(marker in head or marker in tail for marker in markers)


def _digit_values(
    text: str,
    separators: tuple[str, ...],
    decimal_sep: str = ".",
    skippable: tuple[str, ...] = (),
    *,
    identifier_suffixes: tuple[str, ...] = (),
    skip_alnum_identifiers: bool = False,
) -> set[Decimal]:
    """Valeurs numériques arabes/full-width, normalisées et à frontières.

    Les séparateurs de **groupement** du profil (hors séparateur décimal) sont
    retirés avant lecture ; les espaces de groupement universels (« 8 000 ») le
    sont aussi ; les décimaux (point/virgule) sont normalisés en `Decimal`
    (« 3,5 » ≡ « 3.5 »). Les chiffres Unicode sont convertis en ASCII.

    `identifier_suffixes` (donnée du profil **source**) retire un nombre
    immédiatement suivi d'un suffixe d'identifiant (« 11款 ») ; un nombre collé à
    une lettre latine **majuscule** est un identifiant (« 4S ») et n'est lu que
    si `skip_alnum_identifiers` est demandé — jamais côté cible, où la lecture
    d'un identifiant ne crée pas de faux positif.
    """
    group_seps = tuple(
        sep
        for sep in separators
        if sep != decimal_sep and not sep.isspace()
    )
    pattern = _separator_pat(group_seps)
    cleaned = pattern.sub("", text) if pattern is not None else text
    # Les espaces de groupement passent par la règle **stricte** ci-dessus (trois
    # chiffres), jamais par le retrait aveugle du profil : « 8 9 10 » reste une
    # énumération, « 8 000 » un seul nombre.
    cleaned = _SPACE_GROUP_RE.sub("", cleaned)
    values: set[Decimal] = set()
    for match in DECIMAL_NUMBER_RE.finditer(cleaned):
        if _near_marker(cleaned, match.start(), match.end(), skippable):
            continue
        if identifier_suffixes and any(
            cleaned.startswith(suffix, match.end())
            for suffix in identifier_suffixes
        ):
            continue
        if skip_alnum_identifiers and (
            (match.start() > 0 and cleaned[match.start() - 1] in _ASCII_UPPER)
            or (match.end() < len(cleaned) and cleaned[match.end()] in _ASCII_UPPER)
        ):
            continue
        value = _to_decimal(match.group(1), decimal_sep)
        if value is not None:
            values.add(value)
    return values


@lru_cache(maxsize=8)
def _ideographic_pattern_cached(
    digits: frozenset[str], units: frozenset[str]
) -> re.Pattern[str] | None:
    characters = digits | units
    if not characters:
        return None
    return re.compile("[" + re.escape("".join(sorted(characters))) + "]+")


def _ideographic_pattern(rules: NumberQaRules) -> re.Pattern[str] | None:
    """Motif des numéraux idéographiques déclarés par le profil (vide = aucun)."""
    return _ideographic_pattern_cached(
        rules.ideographic_digits, rules.ideographic_units
    )


def _valid_ideographic_grammar(token: str, rules: NumberQaRules) -> bool:
    """Numéral idéographique bien formé : deux chiffres non nuls jamais adjacents.

    Dans la grammaire des numéraux structurés, deux chiffres non nuls ne se
    suivent pas (« 三七 » n'est pas un nombre) ; `chinese_to_int` les
    additionnerait pourtant (« 三七二十一 » → 21). Ces séquences sont des
    idiomes (« 不管三七二十一 ») ou des juxtapositions, jamais des quantités.
    Le zéro explicite (零/〇) reste admis entre deux chiffres.
    """
    zeros = frozenset(
        char
        for char in rules.ideographic_digits
        if chinese_to_int(char) == 0
    )
    previous = ""
    for char in token:
        if (
            previous in rules.ideographic_digits
            and previous not in zeros
            and char in rules.ideographic_digits
            and char not in zeros
        ):
            return False
        previous = char
    return True


def _ideographic_values(
    text: str,
    rules: NumberQaRules,
    skippable: tuple[str, ...] = (),
    *,
    skip_identifier_suffixes: bool = False,
) -> set[Decimal]:
    """Numéraux idéographiques structurés via `chinese_to_int` (données profil).

    Les chiffres, unités et lexèmes figés viennent de `QaProfile.numbers` ; un
    profil sans grammaire idéographique ne lit rien. Seuls les nombres portant
    une unité sont lus (un chiffre nu est grammatical en prose). Sur le
    **source** (`skip_identifier_suffixes`), un numéral collé à un suffixe
    d'identifiant (`十一款`) est un millésime/modèle, pas une quantité.
    """
    pattern = _ideographic_pattern(rules)
    if pattern is None:
        return set()
    out: set[Decimal] = set()
    for match in pattern.finditer(text):
        token = match.group()
        if token in rules.ideographic_stoplist:
            continue
        following = text[match.end() : match.end() + 1]
        if token + following in rules.ideographic_stoplist:
            continue
        if skip_identifier_suffixes and any(
            text.startswith(suffix, match.end())
            for suffix in rules.identifier_suffixes
        ):
            continue
        if _near_marker(text, match.start(), match.end(), skippable):
            continue
        if not any(unit in token for unit in rules.ideographic_units):
            continue
        # Une unité nue (百姓, 万物, 千里, 十字路口) est lexicalisée, pas une
        # quantité : un numéral structuré porte au moins un chiffre
        # idéographique (三百, 十五, 一万). `百万` nu reste un FN assumé.
        if not any(digit in token for digit in rules.ideographic_digits):
            continue
        if not _valid_ideographic_grammar(token, rules):
            continue
        value = chinese_to_int(token)
        if value is not None and value > 0:
            out.add(Decimal(value))
    return out


def _unit_alternatives(
    text: str,
    rules: NumberQaRules,
) -> dict[Decimal, set[Decimal]]:
    """Valeurs équivalentes d'un nombre porté par une unité du profil source.

    Pour chaque unité (`里` → 0,5 km), un nombre qui la précède accepte sa valeur
    **brute ou convertie** : « 三千里 » satisfait « 1 500 km » **ou** « 3 000 li ».
    Le dictionnaire rend `valeur brute -> {valeurs converties}` ; les unités et
    la grammaire idéographique viennent du profil (`NumberQaRules`), le contrôle
    générique n'en connaît aucune.
    """
    alternatives: dict[Decimal, set[Decimal]] = {}

    def add(raw: Decimal, converted: Decimal) -> None:
        alternatives.setdefault(raw, set()).add(converted)

    pattern = _ideographic_pattern(rules)
    for unit, factor in rules.unit_factors.items():
        factor_dec = Decimal(str(factor))
        for match in re.finditer(
            rf"(?<!\d)(\d+(?:[.,]\d+)?)\s*{re.escape(unit)}", text
        ):
            value = _to_decimal(match.group(1), ".")
            if value is not None:
                add(value, value * factor_dec)
        if pattern is None:
            continue
        for match in pattern.finditer(text):
            if text[match.end() : match.end() + len(unit)] != unit:
                continue
            token = match.group()
            if token in rules.ideographic_stoplist:
                continue
            if not any(u in token for u in rules.ideographic_units):
                continue
            if not any(digit in token for digit in rules.ideographic_digits):
                continue
            if not _valid_ideographic_grammar(token, rules):
                continue
            ideographic_value = chinese_to_int(token)
            if ideographic_value is not None and ideographic_value > 0:
                add(
                    Decimal(ideographic_value),
                    Decimal(ideographic_value) * factor_dec,
                )
    return alternatives


@lru_cache(maxsize=8)
def _word_number_pattern(keys: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(
        r"(?<!\w)(" + "|".join(re.escape(word) for word in keys) + r")(?!\w)",
        re.IGNORECASE,
    )


def _word_number_runs(text: str, words: dict[str, int]) -> list[list[int]]:
    """Valeurs des mots-nombres adjacents (une par occurrence, l'ordre du texte)."""
    if not words:
        return []
    pattern = _word_number_pattern(tuple(sorted(words, key=len, reverse=True)))
    runs: list[list[int]] = []
    current: list[int] = []
    last_end = -1
    for match in pattern.finditer(text):
        gap = text[last_end : match.start()] if last_end >= 0 else None
        separate = gap is not None and gap.strip(" -") not in ("", "et")
        if separate or not current:
            if current:
                runs.append(current)
            current = []
        current.append(words[match.group().lower()])
        last_end = match.end()
    if current:
        runs.append(current)
    return runs


def _composed_values(runs: list[list[int]]) -> set[Decimal]:
    """Compose les chaînes de mots-nombres (multiplicateurs et additifs).

    Algorithme générique sur la **table du profil** : un mot de valeur ≥ 1000
    multiplie l'accumulé (« deux cent mille » = 200 000), une valeur 100–999
    multiplie le préfixe (« trois cents » = 300, « mille neuf cent » = 1 900),
    les valeurs < 100 s'additionnent. Sans table, aucun nombre en lettres n'est
    produit (repli : skip, jamais de faux positif).
    """
    out: set[Decimal] = set()
    for values in runs:
        out.update(Decimal(value) for value in values)
        if len(values) < 2:
            continue
        total = 0
        current = 0
        for value in values:
            if value >= 1000:
                current = (current or 1) * value
                total += current
                current = 0
            elif value >= 100:
                current = (current or 1) * value
            else:
                current += value
        out.add(Decimal(total + current))
    return out


def _roman_values(text: str) -> set[Decimal]:
    out: set[Decimal] = set()
    for match in ROMAN_RE.finditer(text):
        value = roman_to_int(match.group(1))
        if value is not None:
            out.add(Decimal(value))
    return out


def check_numbers(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Tous les nombres du source apparaissent dans la traduction (B-9).

    Extraction à **frontières** des deux côtés (plus de sous-chaîne : « 12 »
    ne satisfait plus « 123 »), comparée en **valeurs numériques** normalisées
    (chiffres Unicode, groupements du profil, espaces de groupement universels
    « 8 000 », décimaux). Un source dont le
    profil déclare une grammaire de numéraux **idéographiques** porte ses
    numéraux structurés (unités 十/百/千/万, via `chinese_to_int` ; chiffres nus
    grammaticaux exclus) ; un profil sans cette grammaire n'en lit aucun. La
    cible satisfait aussi par **mots**
    (table du profil + composition générique des chaînes adjacentes : « trois
    cents », « deux cent mille »), par **romains canoniques** (« chapitre XII »)
    dès que la cible est de script latin, et par ses propres numéraux si elle
    est CJK.

    Repli sûr (contrat QA, pas de règle de langue dans ce module) :

    - marqueurs d'**approximation/idiome/époque** du profil source (十几,
      约三百, 九十年代, 二十世纪) : le numéral n'est pas une quantité exacte —
      ignoré ; les **ordinaux** (第三十年) restent lus et la cible les satisfait
      par sa table de mots ordinaux (« la trentième année ») ou par chiffres ;
    - **identifiants** (w003) : un nombre collé à un suffixe d'identifiant du
      profil source (« 11款 », millésime/modèle) ou à une lettre latine
      majuscule (« 4S », « 3D ») n'est pas une quantité — ignoré côté source ;
    - **grammaire idéographique** : un token qui juxtapose deux chiffres non
      nuls (« 三七二十一 ») est un idiome ou une juxtaposition, jamais une
      quantité — `chinese_to_int` l'additionnerait pourtant (21) ;
    - **unités** convertibles du profil source (三千里 → 3 000 ou 1 500) : la
      valeur brute **ou** convertie satisfait ;
    - cible sans profil (`other`) : contrôle **inerte** (aucun lexique de
      nombres, aucun faux positif) ;
    - défaut **`warning`** : un profil n'active le blocage que par
      `QaProfile.numbers.blocking`.

    Collecte exhaustive (B-6) : tous les segments avec nombre absent.
    """
    source_profile = get_profile(source_language)
    target_profile = get_profile(target_language)
    # Cible sans profil : « other » (identité) n'offre aucun lexique de nombres
    # ni de mots ; exiger des chiffres produirait des faux positifs sur une
    # langue non outillée. Le contrôle est inerte, jamais bloquant.
    if target_profile.status is ProfileStatus.IDENTITY:
        return _check("numbers", True, severity=CheckSeverity.WARNING)
    number_rules = target_profile.qa.numbers
    source_number_rules = source_profile.qa.numbers
    severity = (
        CheckSeverity.BLOCKING if number_rules.blocking else CheckSeverity.WARNING
    )
    source_separators = augment_number_separators(source_profile)
    target_separators = augment_number_separators(target_profile)
    source_decimal = _decimal_sep(source_profile)
    target_decimal = _decimal_sep(target_profile)
    word_table = number_rules.words or target_profile.number_words
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        source_values = _digit_values(
            seg.source_text,
            source_separators,
            source_decimal,
            source_number_rules.skippable_markers,
            identifier_suffixes=tuple(source_number_rules.identifier_suffixes),
            skip_alnum_identifiers=True,
        )
        source_values |= _ideographic_values(
            seg.source_text,
            source_number_rules,
            source_number_rules.skippable_markers,
            skip_identifier_suffixes=True,
        )
        alternatives = (
            _unit_alternatives(seg.source_text, source_number_rules)
            if source_number_rules.unit_factors
            else {}
        )
        target_values = _digit_values(fr, target_separators, target_decimal)
        if word_table:
            target_values |= _composed_values(_word_number_runs(fr, word_table))
        if roman_numerals_for_target(target_language):
            target_values |= _roman_values(fr)
        target_values |= _ideographic_values(fr, number_rules)
        missing = sorted(
            value
            for value in source_values
            if value not in target_values
            and not (alternatives.get(value, set()) & target_values)
        )
        if missing:
            suspects.append(seg.id)
            shown = [str(value) for value in missing[:_DETAILS_LIMIT]]
            parts.append(f"{seg.id} : nombre(s) {shown} absent(s)")
    if suspects:
        return _check(
            "numbers", False, _fragments(parts), suspects, severity=severity
        )
    return _check("numbers", True, severity=severity)


def _outermost_entities(alias_index: AliasIndex, text: str) -> list[str]:
    """Entités présentes dans `text`, en ignorant les alias **inclus** dans un plus long.

    Un alias court peut être imbriqué dans le nom plus long d'une autre entité
    (« 垃圾 » dans « 联邦第二十三号特种垃圾处理场 ») : l'occurrence intérieure
    n'est pas une mention autonome et ne doit pas être contrôlée séparément, sinon
    la forme décidée du terme court (souvent un nom commun traduit au singulier)
    ferait échouer le contrôle sur une traduction légitime du nom long.
    """
    return _outermost_matches(alias_index.detect(text))


def _drop_compound_embedded_matches(
    matches: Sequence[AliasMatch],
    text: str,
    suffixes: frozenset[str],
) -> list[AliasMatch]:
    """Retire les occurrences suivies d'un suffixe nominal du script source.

    Un script sans espaces n'a pas de frontière de mot : `小黑` matche dans
    `小黑点` alors que le surnom n'y est pas une mention autonome. Les suffixes
    viennent du profil **source** (`alias_compound_suffixes`, donnée de script
    fermée) ; un profil sans liste laisse le comportement historique inchangé.
    """
    if not suffixes:
        return list(matches)
    kept: list[AliasMatch] = []
    for match in matches:
        following = text[match.end : match.end + 1]
        if following and following in suffixes:
            continue
        kept.append(match)
    return kept


#: Désinences de pluriel d'un seul caractère admises sur une forme cible d'un
#: seul token (le « e » féminin français reste exclu : ce n'est pas un pluriel).
_PLURAL_SUFFIX_SINGLE = frozenset({"s", "x"})


def _form_spans(
    form: str,
    text: str,
    target_language: str,
    transform: Callable[[str], str] = term_check.normalize,
) -> list[tuple[int, int]]:
    """Occurrences d'une forme cible dans l'espace de normalisation `transform`."""
    rules = get_profile(target_language).term_rules
    tokens = transform(form).split()
    if not tokens:
        return []
    body = r"\s+".join(re.escape(token) for token in tokens)
    pattern = re.compile(rf"(?<!\w){body}(?!\w)" if rules.word_boundaries else body)
    return [
        (match.start(), match.end())
        for match in pattern.finditer(transform(text))
    ]


def _plural_suffixes(rules: TermRules) -> tuple[str, ...]:
    """Désinences plurielles du profil cible (`s`/`x`, `es`…), sans le « e »."""
    return tuple(
        suffix
        for suffix in rules.inflections
        if len(suffix) > 1 or suffix in _PLURAL_SUFFIX_SINGLE
    )


def _plural_pattern(token: str, rules: TermRules) -> re.Pattern[str] | None:
    suffixes = _plural_suffixes(rules)
    if not suffixes:
        return None
    escaped = sorted((re.escape(suffix) for suffix in suffixes), key=len, reverse=True)
    return re.compile(
        rf"(?<!\w){re.escape(token)}(?:{'|'.join(escaped)})?(?!\w)"
    )


def _single_token_plural_present(
    target_form: str,
    text: str,
    target_language: str,
    other_forms: Sequence[str] = (),
) -> bool:
    """Le **pluriel** d'une forme cible d'un seul token est-il présent ?

    Repli étroit du contrôle `names` (w003) : un terme commun décidé au
    singulier (« Charognard ») rendu au pluriel (« charognards ») est une
    flexion morphologique, pas une variante de nom. La tolérance est bornée :

    - un **seul** token alphabétique (« Charognard » oui, « le Vieux » non) —
      un nom propre composé reste strict, donc un `le Vieux` réellement absent
      reste signalé ;
    - seules les désinences **plurielles** du profil cible (`s`/`x`, `es`…),
      jamais la flexion de genre ;
    - une occurrence **couverte par la forme décidée d'une autre entité**
      (« déchets » dans le nom du site) n'est pas une trace du terme ; toutes
      les occurrences sont examinées, une occurrence libre suffit ;
    - la couverture est testée en normalisation **et** en repli `preferred`
      (accents/tirets), pour suivre les autres formes quelle que soit leur
      politique ;
    - cibles à script sans espaces (CJK) ou profil sans flexion : inerte.

    Elle ne remplace pas les essais stricts (forme complète, synonymes, jetons
    distinctifs), qui restent tentés d'abord.
    """
    rules = get_profile(target_language).term_rules
    if not rules.word_boundaries or not rules.inflections:
        return False
    if len(term_check.normalize(target_form).split()) != 1:
        return False
    for transform in (term_check.normalize, term_check.fold):
        tokens = transform(target_form).split()
        if len(tokens) != 1 or not tokens[0].isalpha():
            continue
        pattern = _plural_pattern(tokens[0], rules)
        if pattern is None:
            continue
        text_t = transform(text)
        covered = [
            span
            for form in other_forms
            for span in _form_spans(form, text_t, target_language, transform)
        ]
        for match in pattern.finditer(text_t):
            if not any(
                match.start() < end and match.end() > start
                for start, end in covered
            ):
                return True
    return False


def _name_present(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    rules: NameQaRules,
    source_forms: Sequence[str] = (),
    other_forms: Sequence[str] = (),
) -> bool:
    """La forme décidée, un synonyme déclaré ou un jeton distinctif est présent.

    La forme complète respecte le mode de l'entité (noms propres stricts,
    concepts tolérants) ; le repli des jetons accepte les **formes courtes**
    (« Daiyu » pour « Lin Daiyu ») et, lorsque le mode de l'entité le permet
    (`INFLECTABLE`/`PREFERRED`), les flexions déclarées par le profil
    (`TermRules.inflections`). Les synonymes ne sont admis que s'ils sont
    déclarés par le profil — jamais devinés. Un **pluriel** d'une forme cible
    d'un seul token est admis même en mode `EXACT` (« Charognard » →
    « charognards », w003) : c'est une flexion, pas une variante de nom ; un nom
    propre composé garde le mode strict.

    **Tolérance alias court** (FP mesuré, `w001.c0001`) : si **toutes** les
    formes source matchées sont des alias **strictement plus courts** que la
    forme canonique de l'entité, un bord contigu de la forme cible portant au
    moins deux mots pleins est admis (« Li Yao » pour « Li Yao le Vautour »).
    Une mention du nom canonique complet ou d'un alias de longueur égale ou
    supérieure garde le comportement strict, même si un alias court figure
    aussi dans le segment ; le bord doit être littéral (aucune forme inventée)
    et jamais composé de seuls mots-outils. La forme complète, les synonymes et
    les jetons distinctifs restent essayés **d'abord**. Un profil cible sans
    ``stopwords`` (non calibré) ou une cible à script sans espaces (CJK) ne
    produit aucun run : la tolérance reste alors désactivée.
    """
    mode = term_check.mode_for(entity.type if entity is not None else None)
    if term_check.term_present(
        decision.target_form, text, mode, target_language=target_language
    ):
        return True
    for synonym in rules.synonyms.get(decision.target_form, ()):
        if term_check.term_present(
            synonym,
            text,
            term_check.MatchMode.INFLECTABLE,
            target_language=target_language,
        ):
            return True
    # Le jeton distinctif garde le **mode de l'entité** : un nom propre strict
    # (`EXACT`) ne se satisfait pas d'un pluriel ni d'un mot commun d'une autre
    # entité ; une entité flexive (`INFLECTABLE`) accepte les flexions du profil.
    token_mode = (
        term_check.MatchMode.EXACT
        if mode is term_check.MatchMode.EXACT
        else term_check.MatchMode.INFLECTABLE
    )
    for token in _distinctive_tokens(decision.target_form, rules):
        if term_check.term_present(
            token,
            text,
            token_mode,
            target_language=target_language,
        ):
            return True
    # Pluriel d'un terme commun décidé au singulier (« charognards ») : flexion
    # morphologique bornée à une forme cible d'un seul token (w003). Un nom
    # propre composé (« le Vieux ») reste strict.
    if mode is term_check.MatchMode.EXACT and _single_token_plural_present(
        decision.target_form, text, target_language, other_forms
    ):
        return True
    return _short_alias_present(
        decision, entity, text, target_language, mode, rules, source_forms
    )


def _present_generic_tokens(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
    source_forms: Sequence[str],
) -> list[str]:
    """Jetons génériques de la forme décidée présents, si le source a généricisé.

    Un terme générique nu (« 联邦 » pour « 星耀联邦 ») ne doit pas exiger la
    variante **spécifique** complète : lorsque **toutes** les formes source
    matchées sont strictement plus courtes que la forme canonique, un jeton
    distinctif de la forme décidée présent dans la cible est une trace admise.
    Ces jetons couvrent les variantes d'alias qu'ils contiennent lors du contrôle
    des insertions parasites (« la Fédération » pour « Fédération de Xingyao »),
    au lieu de les signaler à tort. Une mention de la forme canonique complète
    ou d'un alias de longueur égale/supérieure garde le comportement strict.
    """
    if entity is None or not source_forms:
        return []
    if not all(
        _is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    return [
        token
        for token in _distinctive_tokens(decision.target_form, rules)
        if term_check.term_present(
            token, text, mode, target_language=target_language
        )
    ]


def check_names(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    source_language: str | None = None,
) -> DeterministicCheck:
    """Les termes de bible présents dans le source apparaissent dans la traduction.

    **Vue datée** (invariant 3) : seules les décisions et les alias visibles au
    chapitre de la fenêtre comptent (`_decision_by_entity`, `_aliases_by_entity`,
    `_alias_visible`) — un alias futur ne déclenche pas de contrôle, une entité
    non révélée non plus. Le matcher applique la règle du **plus long/plus
    externe** (`_outermost_match_forms`) : un alias imbriqué dans un nom plus
    long n'est pas une mention autonome.

    Correspondance par `qa.term_check` (frontières de mots + flexions selon le
    profil de langue cible, jamais de sous-chaîne aveugle) : « Secte » ne matche
    pas « respect » ; « Lin Daiyu » matche « de Lin Daiyu ». Repli **générique**
    sur les jetons distinctifs de la forme cible (formes courtes, pluriels
    déclarés) et synonymes déclarés par le profil (`QaProfile.names`) — aucune
    règle de langue dans ce module. Le **pluriel** d'une forme cible d'un seul
    token est admis même pour un nom propre (`Charognard` → `charognards`,
    w003) : flexion morphologique, pas variante ; les formes composées restent
    strictes (`le Vieux` absent reste signalé). Les insertions parasites (bon
    terme ajouté + variante d'**alias connue** non retirée) sont signalées au
    même passage — un mot nu inconnu (nom commun) n'est jamais un parasite.
    Collecte exhaustive (B-6) : tous les segments fautifs, premier échec par
    segment dans `details`.
    Chaque échec localisé porte une **preuve courte** (`evidence`) : forme cible
    décidée (`expected`) et, pour un parasite, jeton réellement trouvé (`found`) ;
    jamais le segment entier.

    **Limite CJK** : un script sans espaces n'a pas de frontière de mot. Le
    matcher retire d'abord les alias **imbriqués dans un alias plus long de la
    bible**, puis, lorsque le profil source déclare ses suffixes nominaux
    (`alias_compound_suffixes`), les occurrences suivies d'un tel suffixe
    (`小黑` dans `小黑点` forme un autre mot, pas une mention autonome). Un
    suffixe inconnu du profil laisse la limite historique : un alias court peut
    encore matcher à l'intérieur d'un mot absent de la bible.

    **Tolérance alias court** (FP mesuré sur `w001.c0001`) : le matcher conserve
    désormais la **forme** de chaque occurrence externe (`_outermost_match_forms`)
    et non seulement l'entité. Lorsque **toutes** les formes source matchées sont
    des alias **strictement plus courts** que la forme canonique de l'entité
    (« 李耀 » pour « 秃鹫李耀 »), un bord contigu de la forme cible portant au
    moins deux mots pleins est admis (« Li Yao » pour « Li Yao le Vautour ») :
    préfixe ou suffixe littéral, jamais une forme inventée, jamais un run de
    seuls mots-outils, et uniquement selon le mode de l'entité et les
    frontières/flexions du profil cible. Une mention de la forme canonique
    **complète** ou d'un alias non strictement plus court garde le comportement
    strict (forme complète ou jeton distinctif >= au seuil), même si un alias
    court figure aussi dans le segment. Le run admis couvre les variantes
    d'alias qu'il contient lors du contrôle des insertions parasites (une
    source latine « Li » rendue « Li Yao » n'est pas un parasite). La tolérance
    est désactivée pour un profil cible sans ``stopwords`` (non calibré) et pour
    une cible à script sans espaces (CJK), où le comportement strict reste en
    vigueur. Elle reste `warning` : elle réduit un faux positif sans durcir le
    contrôle.

    `warning` **depuis la sonde `probe_names` (J2-bis, 30/10)** : FP mesurés à
    **57 %** sur les traductions publiées de wpilot (13 % wwitness), rappel 99/89 %
    sur formes altérées — au-delà des 5 % de la doctrine §2.2, un échec de ce
    contrôle ne mérite pas la réécriture automatique : il signale, l'humain
    arbitre. La promotion en `blocking` exige un verdict de sonde `ok`.
    """
    chapter_index = window.chapter_index
    decision_by_entity = _decision_by_entity(bible, chapter_index)
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in decision_by_entity.values())
    alias_forms_by_entity = _aliases_by_entity(bible, chapter_index)
    name_rules = get_profile(target_language).qa.names
    #: Suffixes nominaux du script source (donnée de profil) : une occurrence
    #: d'alias suivie d'un suffixe forme un autre mot, pas une mention autonome.
    source_suffixes = (
        get_profile(source_language).alias_compound_suffixes
        if source_language is not None
        else frozenset()
    )
    # Visibilité datée : forme canonique + alias, entité révélée au chapitre.
    entity_visible = {
        entity_id: _entity_visible(entity, chapter_index)
        for entity_id, entity in entity_by_id.items()
    }
    visible_forms: dict[tuple[str, str], bool] = {
        (entity.id, entity.canonical_form): entity_visible[entity.id]
        for entity in bible.entities
    }
    for alias in bible.aliases:
        visible_forms[(alias.entity_id, alias.alias_form)] = (
            entity_visible.get(alias.entity_id, True)
            and _alias_visible(alias, chapter_index)
        )
    parts: list[str] = []
    suspects: list[str] = []
    evidence: list[CheckEvidence] = []
    seen_evidence: set[tuple[str, str, str, str | None]] = set()

    def add_evidence(item: CheckEvidence) -> None:
        key = (item.segment_id, item.kind, item.expected or "", item.found)
        if key not in seen_evidence:
            seen_evidence.add(key)
            evidence.append(item)

    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        seg_failure: str | None = None
        matches = [
            match
            for match in _drop_compound_embedded_matches(
                alias_index.detect(seg.source_text),
                seg.source_text,
                source_suffixes,
            )
            if entity_visible.get(match.entity_id, True)
            and visible_forms.get((match.entity_id, match.form), True)
        ]
        forms_by_entity: dict[str, list[str]] = {}
        for match in _outermost_match_forms(matches):
            forms_by_entity.setdefault(match.entity_id, []).append(match.form)
        for entity_id, source_forms in forms_by_entity.items():
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            others = tuple(f for f in decided_forms if f != decision.target_form)
            if not _name_present(
                decision,
                entity,
                fr,
                target_language,
                name_rules,
                source_forms,
                others,
            ):
                seg_failure = seg_failure or (
                    f"{seg.id} : terme de bible « {decision.target_form} » absent"
                )
                add_evidence(
                    CheckEvidence(
                        segment_id=seg.id,
                        kind="missing",
                        expected=decision.target_form,
                    )
                )
                continue
            # Un run court légitime couvre aussi les variantes d'alias qu'il
            # contient : sans cela, une source latine (alias « Li » dans la cible
            # « Li Yao ») serait signalée comme insertion parasite alors que le
            # nom est rendu par sa forme courte.
            covered_short = _present_short_runs(
                decision, entity, fr, target_language, mode, name_rules, source_forms
            )
            # Un générique nu admis ne doit pas être signalé comme insertion
            # parasite : les jetons distinctifs déjà présents couvrent la
            # variante d'alias générique qu'ils contiennent.
            covered_generic = _present_generic_tokens(
                decision, entity, fr, target_language, mode, name_rules, source_forms
            )
            strays = term_check.find_stray_forms(
                decision.target_form,
                fr,
                (*others, *covered_short, *covered_generic),
                target_language=target_language,
                mode=mode,
                alias_forms=tuple(alias_forms_by_entity.get(entity_id, ())),
            )
            if strays:
                sample = ", ".join(s.core for s in strays[:3])
                seg_failure = seg_failure or (
                    f"{seg.id} : insertion parasite « {sample} » à côté de « {decision.target_form} »"
                )
                for stray in strays:
                    add_evidence(
                        CheckEvidence(
                            segment_id=seg.id,
                            kind="stray",
                            expected=decision.target_form,
                            found=stray.core,
                        )
                    )
        if seg_failure is not None:
            suspects.append(seg.id)
            parts.append(seg_failure)
    if suspects:
        return _check(
            "names", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
            evidence=evidence,
        )
    return _check("names", True, severity=CheckSeverity.WARNING)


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


def _target_dialogue_quotes(target_language: str) -> tuple[str, ...]:
    """Guillemets acceptés en cible : `TypographyProfile` de la **langue cible**
    (B-9/E-1). Cible sans profil de typographie enregistré : vide — le contrôle
    est inerte (« any cible » n'est pas une convention)."""
    profile = get_profile(target_language)
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    if typography is None:
        return ()
    return typography.dialogue_quotes


def check_dialogue_punctuation(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Les dialogues du source contenant des guillemets typographiques en gardent en sortie.

    Guillemets du **source** : jeu du profil source élargi à son
    `TypographyProfile` (`qa.scripts.source_dialogue_quotes` — `es`/`ru` « »,
    `en` “ ”, `de` „ “ ; branche `zh` historique). Guillemets attendus côté
    **cible** : ceux du `TypographyProfile` de la cible (B-9/E-1 : `fr`, `en`,
    `es`, `de`, `it`, `ru`, `pt`, `ja`, `zh`, `ko` ; couverture historique
    `"`/`«` + `”` pour `fr`/`none`). Cible sans profil de typographie
    enregistré : contrôle inerte. Collecte exhaustive (B-6) : tous les dialogues
    sans guillemets en sortie.
    """
    src_quote_chars = source_dialogue_quotes(source_language)
    dst_quote_chars = _target_dialogue_quotes(target_language)
    if not dst_quote_chars:
        # Pas de conventions déclarées pour cette cible : le contrôle est
        # **inert** (passé), jamais un jeu de guillemets inventé (B-9 : les
        # autres langues attendent leurs profils E-1).
        return _check("dialogue_punctuation", True)
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type != "dialogue":
            continue
        fr = translations.get(seg.id, "")
        has_src_quotes = any(q in seg.source_text for q in src_quote_chars)
        has_dst_quotes = any(q in fr for q in dst_quote_chars)
        if has_src_quotes and not has_dst_quotes:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : dialogue sans guillemets en sortie")
    if suspects:
        return _check("dialogue_punctuation", False, _fragments(parts), suspects)
    return _check("dialogue_punctuation", True)


def _scene_pairs(scene: SceneAnalysis, bible: Bible) -> dict[str, set[tuple[str, str]]]:
    """Paires **dirigées** (locuteur, destinataire) par segment, résolues via la table d'alias.

    La matrice d'appel est éditoriale et **dirigée** (`AddressRule.entity_a` =
    locuteur, `entity_b` = destinataire) : deux couples symétriques (A→B « tu »,
    B→A « vous ») doivent rester distincts. Résolution par alias, jamais par LLM
    au runtime ; l'ordre des IDs est celui de la règle, jamais trié.
    """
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
                        (entity_a, entity_b)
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
    source_language: str = "zh-s",
) -> DeterministicCheck:
    """Contrôle T-V par segment, règles **dirigées** à date et attribution de scène.

    La matrice d'appel est une donnée **éditoriale** (pré-passe puis décisions
    humaines) : le contrôle la **lit** via `_address_rules_a_date` (dernière
    version à date, sans la modifier) et l'applique **dans le sens**
    locuteur → destinataire. Deux couples symétriques ne se contaminent donc pas.

    Sans scène, le repli passe par `qa.address_matrix.resolve_segment_address` :
    le registre explicite du source (`你`/`您`) tranche d'abord, sinon la
    direction est attribuée par la structure du dialogue et **seule** la règle
    locuteur → destinataire s'applique ; si elle reste ambiguë, le segment n'est
    pas jugé. Appliquer les deux sens à la fois rendait toute sortie fautive et
    faisait osciller les rondes de réparation (constat w004).
    Tous les segments fautifs sont collectés.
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

    def _label(entity_a_id: str, entity_b_id: str) -> str:
        entity_a = entities.get(entity_a_id)
        entity_b = entities.get(entity_b_id)
        return (
            f"{entity_a.canonical_form if entity_a else entity_a_id}"
            f"↔{entity_b.canonical_form if entity_b else entity_b_id}"
        )

    failures: list[tuple[str, str, str]] = []
    if scene is not None and scene.speakers:
        pairs = _scene_pairs(scene, bible)
        for segment in window.segments:
            if segment.id not in translations:
                continue
            segment_pairs = pairs.get(segment.id, set())
            for rule in rules:
                if (rule.entity_a, rule.entity_b) not in segment_pairs:
                    continue
                if not _tu_vous_violates(rule, translations[segment.id], markers):
                    continue
                failures.append(
                    (segment.id, _label(rule.entity_a, rule.entity_b), rule.form)
                )
    else:
        source_suffixes = get_profile(source_language).alias_compound_suffixes
        for segment in window.segments:
            if segment.id not in translations:
                continue
            segment_entities = {
                match.entity_id
                for match in _drop_compound_embedded_matches(
                    alias_index.detect(segment.source_text),
                    segment.source_text,
                    source_suffixes,
                )
            }
            applicable = [
                rule
                for rule in rules
                if {rule.entity_a, rule.entity_b}.issubset(segment_entities)
            ]
            if not applicable:
                continue
            resolved = resolve_segment_address(
                segment.source_text,
                applicable,
                alias_index,
                source_language,
                infer_direction=segment.type == SegmentType.DIALOGUE,
            )
            if resolved is None:
                continue
            expected, speaker, addressee = resolved
            if not register_violates(expected, translations[segment.id], markers):
                continue
            if speaker is not None and addressee is not None:
                label = _label(speaker, addressee)
            else:
                label = _label(applicable[0].entity_a, applicable[0].entity_b)
            failures.append((segment.id, label, expected))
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


#: Contre-genres pour le contrôle d'accord (C-4) : seul le couple
#: masculin/féminin porte un contraste observable en cible.
_OPPOSITE_GENDER = {"masculine": "feminine", "feminine": "masculine"}


def _segment_gendered_entities(
    alias_index: AliasIndex,
    bible: Bible,
    segment: Segment,
    chapter_index: int,
    genders: dict[str, str | None],
    source_suffixes: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """Entités **genrées** (masculin/féminin à date) attribuées au segment source.

    Attribution par détection d'alias dans le texte source (jamais
    devinée) ; un genre neutre, pluriel ou non décidé ne porte aucune
    expectation d'accord et sort du contrôle. La visibilité à date est celle
    de l'assemblage (`_entity_visible` et `_alias_visible`) : un alias futur
    ne fait pas attribuer un accord au chapitre courant. Les régimes sont
    résolus une fois par fenêtre (`genders`). Les occurrences d'alias suivies
    d'un **suffixe nominal** du script source (`小黑` dans `小黑点`) sont
    écartées comme dans `check_names` : le composé n'est pas une mention de
    l'entité et ne doit pas lui attribuer un accord (w003).
    """
    entities = {entity.id: entity for entity in bible.entities}
    invisible_aliases = {
        (alias.entity_id, alias.alias_form)
        for alias in bible.aliases
        if not _alias_visible(alias, chapter_index)
    }
    visible_matches = [
        match
        for match in _drop_compound_embedded_matches(
            alias_index.detect(segment.source_text),
            segment.source_text,
            source_suffixes,
        )
        if (match.entity_id, match.form) not in invisible_aliases
        and (entity := entities.get(match.entity_id)) is not None
        and _entity_visible(entity, chapter_index)
    ]
    found: dict[str, str] = {}
    for entity_id in _outermost_matches(visible_matches):
        entity = entities.get(entity_id)
        if entity is None:
            continue
        gender = genders.get(entity_id)
        if gender is not None and gender in _OPPOSITE_GENDER:
            found[entity_id] = gender
    return sorted(found.items())


def _marker_matches(
    text: str, pattern: re.Pattern[str], exclusions: tuple[re.Pattern[str], ...]
) -> Iterator[re.Match[str]]:
    """Occurrences d'un marqueur hors tournures impersonnelles déclarées."""
    exclusion_spans = [
        (match.start(), match.end())
        for exclusion in exclusions
        for match in exclusion.finditer(text)
    ]
    for match in pattern.finditer(text):
        if any(
            start <= match.start() and end >= match.end()
            for start, end in exclusion_spans
        ):
            continue
        yield match


#: Fenêtre de recherche de l'antécédent d'un pronom sujet (caractères) : couvre
#: la phrase précédente pour distinguer l'entité d'un autre nom (objet, décor).
_PRONOUN_ANTECEDENT_WINDOW = 240


def _nearest_entity_form_span(
    window: str, entity_forms: Sequence[str]
) -> tuple[int, int] | None:
    """Occurrence la plus proche (fin la plus avancée) d'une forme de l'entité."""
    best: tuple[int, int] | None = None
    for form in entity_forms:
        if not form:
            continue
        for match in re.finditer(
            rf"(?<!\w){re.escape(form)}(?!\w)", window, re.IGNORECASE
        ):
            if best is None or match.end() > best[1]:
                best = (match.start(), match.end())
    return best


def _preceded_by_non_subject(
    window: str, entity_start: int, rules: GenderRules
) -> bool:
    """La mention est-elle introduite par une préposition/possessif non sujet ?

    « par Li Yao » / « de Li Yao » : Li Yao est un complément, pas le sujet dont
    un pronom (« elle ») reprend l'accord. Sans introducteur, la mention peut
    être le sujet (comportement historique conservé).
    """
    if not rules.non_subject_introducers:
        return False
    prefix = window[:entity_start].rstrip()
    match = re.search(r"([^\W\d_][\w'’\-]*)$", prefix, re.UNICODE)
    if match is None:
        return False
    token = match.group(1).casefold()
    return token in {intro.casefold() for intro in rules.non_subject_introducers}


def _pronoun_antecedent_is_entity(
    text: str,
    pronoun_start: int,
    rules: GenderRules,
    entity_forms: Sequence[str],
) -> bool:
    """Le pronom sujet se rattache-t-il à l'entité du segment ?

    Un pronom du genre opposé ne conclut que si son antécédent le plus proche
    n'est pas un **autre** groupe nominal (« Li Yao regarda l'épée. Elle
    scintillait » : « elle » reprend l'épée, pas Li Yao), ni la même entité
    citée en **complément** (« après modification par Li Yao, elle ... » :
    « par Li Yao » n'est pas le sujet, le pronom ne le reprend pas). La
    recherche couvre la phrase précédente ; sans nom concurrent ni introducteur
    non sujet, l'attribution conservatrice à l'entité du segment reste en
    vigueur. Aucun motif de langue ici : le groupe nominal et les introducteurs
    viennent du profil `GenderRules`.
    """
    start = max(0, pronoun_start - _PRONOUN_ANTECEDENT_WINDOW)
    window = text[start:pronoun_start]
    entity_span = _nearest_entity_form_span(window, entity_forms)
    entity_end = entity_span[1] if entity_span is not None else -1
    noun_end = -1
    noun_is_entity = False
    if rules.noun_phrase is not None:
        for noun_match in rules.noun_phrase.finditer(window):
            if noun_match.end() >= noun_end:
                noun_end = noun_match.end()
                phrase = noun_match.group(0).casefold()
                noun_is_entity = any(
                    form and form.casefold() in phrase for form in entity_forms
                )
    if entity_span is not None and _preceded_by_non_subject(
        window, entity_span[0], rules
    ):
        return False
    if noun_end < 0 or noun_is_entity:
        return True
    return entity_end >= noun_end


def _opposite_marker_attributed(
    text: str,
    match: re.Match[str],
    opposite: str,
    rules: GenderRules,
    entity_forms: tuple[str, ...],
) -> bool:
    """Un marqueur du genre opposé se rattache-t-il à l'entité du segment ?

    Attribution par **sujet le plus proche** (contrat QA du profil) : pronom
    sujet déclaré, sinon groupe nominal (déterminant + nom). Un groupe nominal
    qui n'est pas l'entité désigne un **autre référent** : le marqueur est exclu
    (accord avec un autre nom). Pour un **pronom** du genre opposé, son
    antécédent est vérifié plus loin en arrière (`_pronoun_antecedent_is_entity`) :
    un nom concurrent plus proche que l'entité exclut le marqueur (pronom
    reprenant un objet), sinon l'attribution conservatrice à l'entité reste.
    Aucun motif de langue ici : pronoms et groupe nominal viennent du profil
    `GenderRules`.
    """
    marker_text = match.group(0).strip().casefold()
    if any(
        marker_text == pronoun.casefold()
        for pronoun in rules.subject_pronouns.get(opposite, ())
    ):
        # Le marqueur **est** le pronom sujet : son antécédent peut être un nom
        # concurrent de la phrase précédente (pronom reprenant un objet).
        return _pronoun_antecedent_is_entity(
            text, match.start(), rules, entity_forms
        )
    prefix = text[: match.start()]
    cutoff = max((prefix.rfind(char) for char in ".!?;"), default=-1)
    window = prefix[cutoff + 1 :]
    best_pronoun: tuple[int, str] | None = None
    for gender, pronouns in rules.subject_pronouns.items():
        for pronoun in pronouns:
            for pronoun_match in re.finditer(
                rf"(?<!\w){re.escape(pronoun)}(?!\w)", window, re.IGNORECASE
            ):
                if best_pronoun is None or pronoun_match.start() > best_pronoun[0]:
                    best_pronoun = (pronoun_match.start(), gender)
    best_noun: tuple[int, str] | None = None
    if rules.noun_phrase is not None:
        for noun_match in rules.noun_phrase.finditer(window):
            if best_noun is None or noun_match.start() > best_noun[0]:
                best_noun = (noun_match.start(), noun_match.group(0))
    if best_pronoun is not None and (
        best_noun is None or best_pronoun[0] >= best_noun[0]
    ):
        if best_pronoun[1] != opposite:
            return False
        return _pronoun_antecedent_is_entity(
            text, cutoff + 1 + best_pronoun[0], rules, entity_forms
        )
    if best_noun is not None:
        phrase = best_noun[1].casefold()
        return any(form and form.casefold() in phrase for form in entity_forms)
    return True


def check_gender_agreement(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    source_language: str | None = None,
) -> DeterministicCheck:
    """Contrôle d'accord de genre par segment (C-4/V-15) — `warning`, jamais réparateur.

    Heuristique volontairement étroite : un segment attribué à une **seule**
    entité de genre décidé ne doit porter **aucun** marqueur du genre opposé
    **attribué à l'entité** sans **aucun** marqueur du genre attendu (pronoms
    sujet, participes — `GenderRules.markers`). Seule la contradiction franche
    signale : cas mixte, entité neutre/plurielle, plusieurs entités genrées ou
    genre non décidé restent inertes.

    **Attribution** (contrat QA du profil) : un marqueur du genre opposé qui se
    rattache à un autre groupe nominal (« La salle était éclairée » pour une
    entité masculine) est exclu ; les tournures impersonnelles déclarées
    (« il était une fois », « il y a ») ne comptent pas. Les pronoms sujets et
    le motif de groupe nominal vivent dans le profil de la cible — le contrôle
    générique n'encode aucune règle de langue.

    Inerte si la cible n'a pas de genre grammatical ou si le profil n'a pas de
    marqueurs (cible inconnue : aucun contrôle, jamais un marqueur approximatif).
    Les alias **imbriqués dans un composé** du script source (`小黑` dans
    `小黑点`, suffixes du profil source) n'attribuent pas d'accord (w003), comme
    dans `check_names`. Démarre `warning` : la promotion en `blocking` suppose
    la mesure V-15/H13 (§2.2 du plan).
    """
    rules = get_profile(target_language).gender_rules
    if rules is None or not rules.markers:
        return _check("gender_agreement", True, severity=CheckSeverity.WARNING)
    source_suffixes = (
        get_profile(source_language).alias_compound_suffixes
        if source_language is not None
        else frozenset()
    )
    entities = {entity.id: entity for entity in bible.entities}
    genders = _genders_a_date(bible, window.chapter_index)
    decisions = _decision_by_entity(bible, window.chapter_index)
    failures: list[tuple[str, str, str]] = []
    for segment in window.segments:
        text = translations.get(segment.id)
        if text is None:
            continue
        gendered = _segment_gendered_entities(
            alias_index, bible, segment, window.chapter_index, genders,
            source_suffixes,
        )
        if len(gendered) != 1:
            continue
        entity_id, gender = gendered[0]
        opposite = _OPPOSITE_GENDER[gender]
        expected_re = rules.markers.get(gender)
        opposite_re = rules.markers.get(opposite)
        if expected_re is None or opposite_re is None:
            continue
        expected_matches = list(_marker_matches(text, expected_re, rules.exclusions))
        if expected_matches:
            continue
        decision = decisions.get(entity_id)
        entity_forms = (decision.target_form,) if decision is not None else ()
        if decision is None:
            entity = entities.get(entity_id)
            entity_forms = (entity.canonical_form,) if entity is not None else ()
        attributed = [
            match
            for match in _marker_matches(text, opposite_re, rules.exclusions)
            if _opposite_marker_attributed(
                text, match, opposite, rules, entity_forms
            )
        ]
        if not attributed:
            continue
        entity = entities.get(entity_id)
        label = entity.canonical_form if entity is not None else entity_id
        failures.append((segment.id, label, gender))
    if not failures:
        return _check("gender_agreement", True, severity=CheckSeverity.WARNING)
    segment_ids = list(dict.fromkeys(segment_id for segment_id, _label, _gender in failures))
    details = _fragments(
        [
            f"{segment_id} : {label} ({GENDER_LABELS[gender]}) : accords"
            f" « {GENDER_LABELS[_OPPOSITE_GENDER[gender]]} » sans aucun accord"
            f" « {GENDER_LABELS[gender]} »"
            for segment_id, label, gender in failures
        ]
    )
    return _check(
        "gender_agreement", False, details, segment_ids, severity=CheckSeverity.WARNING
    )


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
    ratio_bounds: Mapping[tuple[str, str], Mapping[str, tuple[float, float]]] | None = None,
) -> list[DeterministicCheck]:
    """Tous les contrôles déterministes, dans l'ordre (spécifiques puis génériques B-5).

    `ratio_bounds` est transmis à `check_ratio` (registre de calibration injecté,
    jamais muté) ; par défaut le registre du module (`RATIO_BOUNDS`) s'applique.
    """
    return [
        check_alignment(window, translations),
        check_inline_tags(window, translations),
        check_cjk_residual(window, translations, source_language, target_language),
        check_ratio(
            window, translations, source_language, target_language,
            ratio_bounds=ratio_bounds,
        ),
        check_numbers(window, translations, source_language, target_language),
        check_names(
            window, translations, bible, alias_index, target_language,
            source_language=source_language,
        ),
        check_omission(window, translations, source_language),
        check_loops(window, translations),
        check_dialogue_punctuation(window, translations, source_language, target_language),
        check_tu_vous(
            window,
            translations,
            bible,
            alias_index,
            target_language,
            scene=scene,
            source_language=source_language,
        ),
        check_gender_agreement(
            window, translations, bible, alias_index, target_language,
            source_language=source_language,
        ),
        *run_generic_checks(
            window, translations, source_language, target_language, generic, bible=bible
        ),
    ]
