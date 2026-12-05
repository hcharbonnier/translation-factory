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
numéraux chinois, mots — B-9),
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
from collections import Counter
from collections.abc import Mapping
from typing import Literal

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    Window,
    _address_rules_a_date,
    _entity_visible,
    _genders_a_date,
)
from factory.languages import (
    TYPOGRAPHY_REGISTRY,
    chinese_to_int,
    get_profile,
    roman_to_int,
)
from factory.models.bible import GENDER_LABELS, AddressRule, Bible
from factory.models.ir import Segment
from factory.models.qa import CheckSeverity, DeterministicCheck, RatioCalibration
from factory.models.translation import SceneAnalysis
from factory.qa import term_check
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

# Bornes du ratio longueur par paire (source, cible) et par type.
# Le français est plus verbeux que le chinois ; les segments courts ont un ratio élevé.
# Les paires non calibrées utilisent `_DEFAULT_RATIO`.
# **Re-calibré le 30/10 (J2-bis)** par la sonde `probes.propose_ratio_bounds` sur
# 1133 traductions publiées du pilote : l'ancien couple (0.4–0.5, 4.0) signalait
# **55,4 %** de vraies traductions (dilatation réelle observée jusqu'à ~6,8×) ;
# proposition retenue = quantiles q01/q99 élargis de 10 %, FP restant 0,7 %.
# `poem`/`system` : n insuffisant (1 et 6 segments) — bornes inchangées, à
# re-mesurer sur plus de données (jamais de calibration sur n < 30).
_ZH_FR_RATIOS: dict[str, tuple[float, float]] = {
    "dialogue": (0.9, 6.2),
    "narration": (1.58, 6.53),
    "poem": (0.3, 5.0),
    "system": (0.4, 4.0),
    "author_note": (0.0, 10.0),
}
RATIO_BOUNDS: dict[tuple[str, str], dict[str, tuple[float, float]]] = {
    ("zh-s", "fr"): _ZH_FR_RATIOS,
    ("zh-t", "fr"): _ZH_FR_RATIOS,
}
_DEFAULT_RATIO: tuple[float, float] = (0.5, 3.0)

# Chiffres à **frontières** (B-9) : `\d` couvre l'ASCII et la pleine largeur
# (catégorie Nd) ; les bornes excluent la sous-chaîne (« 12 » satisfait
# désormais « 123 » — le défaut A8 disparaît).
NUMBER_RE = re.compile(r"(?<!\d)\d+(?!\d)")
INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

# Numéraux chinois (source) : ensemble fermé du convertisseur `chinese_to_int`.
# Seuls les nombres **structurés** (portant une unité 十/百/千/万) sont lus :
# un chiffre han nu (一, 三, 五…) est grammatical en prose (« 一个人 », « 第一 »)
# et ne porte pas de signal exploitable sur un contrôle bloquant — les
# quantités < 10 restent hors périmètre (FN assumé, pré-enregistré 30/10).
CHINESE_NUMERAL_RE = re.compile(r"[零〇一二三四五六七八九十百千万两]+")
_CHINESE_UNITS = frozenset("十百千万")
_CHINESE_DIGITS = frozenset("零〇一二三四五六七八九两")
# Composés figés où le numéral est lexicalisé (adverbe, idiomatique — jamais
# une quantité) : « 十分 » (très), « 千万 » (impératif), « 万千 » (myriade —
# 感慨万千), « 万岁 » (vive). Le mécanisme capture le run entier (千万, 万千)
# ou le run + le caractère qui suit (十|分, 万|岁). Extension par constat
# (pipeline du 30/10 : 感慨万千) — la liste reste fermée et datée.
_CN_NUMERAL_STOPLIST = frozenset(
    {"十分", "千万", "万分", "万一", "百般", "千金", "万千", "万岁", "千岁"}
)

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
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=segment_ids or [],
        severity=severity,
        calibration=calibration,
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

    - **paire calibrée** (`RATIO_BOUNDS`, ou le registre injecté via
      `ratio_bounds`) : bornes mesurées **par type** de segment, comportement
      historique (non-régression du couple de référence), état ``pair`` ;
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
    source_profile = get_profile(source_language)
    floor = source_profile.ratio_min_source_chars
    family_lo, family_hi = source_profile.ratio_bounds
    #: Famille de scripts du **source** : provenance portée par le check.
    source_family = source_profile.script or "other"
    # Les bornes de famille sont indexées sur le script du source ; une cible
    # CJK à partir d'un source alphabétique est bien plus courte en caractères
    # (en→zh ~0,25–0,45) : plancher élargi, la médiane de fenêtre fait le fin.
    if (
        get_profile(target_language).script in ("han", "japanese")
        and source_profile.script not in ("han", "japanese")
    ):
        family_lo = min(family_lo, ALPHABETIC_TO_CJK_RATIO_FLOOR)
    measured: list[tuple[Segment, float]] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        if seg.char_count < floor:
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
    for seg, ratio in measured:
        if calibrated is not None:
            lo, hi = calibrated.get(seg.type, _DEFAULT_RATIO)
            bounds_hint = f" hors bornes [{lo}, {hi}]"
            out = ratio < lo or ratio > hi
        elif state == "online":
            assert low is not None and high is not None
            out = ratio < low or ratio > high
            bounds_hint = (
                f" hors bornes (en ligne [{low:.2f}, {high:.2f}], "
                f"médiane de fenêtre {median:.2f}, n={len(measured)})"
            )
        else:
            assert low is not None and high is not None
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
        samples=len(measured),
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


def _digit_ints(text: str, separators: tuple[str, ...]) -> set[int]:
    """Nombres arabes/pleine largeur à frontières, groupements reforment un nombre."""
    pattern = _separator_pat(separators)
    cleaned = pattern.sub("", text) if pattern is not None else text
    return {int(match) for match in NUMBER_RE.findall(cleaned)}


def _chinese_ints(text: str) -> set[int]:
    """Numéraux chinois structurés (unité 十/百/千/万) via `chinese_to_int` (B-9)."""
    out: set[int] = set()
    for match in CHINESE_NUMERAL_RE.finditer(text):
        token = match.group()
        if token in _CN_NUMERAL_STOPLIST:
            continue
        following = text[match.end() : match.end() + 1]
        if token + following in _CN_NUMERAL_STOPLIST:
            continue
        if not any(unit in token for unit in _CHINESE_UNITS):
            continue
        # Une unité nue (百姓, 万物, 千里, 十字路口) est lexicalisée, pas une
        # quantité : un numéral structuré porte au moins un chiffre han
        # (三百, 十五, 一万). `百万` nu reste un FN assumé.
        if not any(digit in token for digit in _CHINESE_DIGITS):
            continue
        value = chinese_to_int(token)
        if value is not None and value > 0:
            out.add(value)
    return out


def _word_number_runs(text: str, words: dict[str, int]) -> list[list[int]]:
    """Valeurs des mots-nombres adjacents (une par occurrence, l'ordre du texte)."""
    if not words:
        return []
    pattern = re.compile(
        r"(?<!\w)(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")(?!\w)",
        re.IGNORECASE,
    )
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


def _composed_ints(runs: list[list[int]]) -> set[int]:
    """Compose les chaînes de mots-nombres : « trois cents » (3×100), « quatre
    cent vingt » (4×100+20), « vingt-trois » (20+3), « cent un » (100+1).

    Périmètre borné (pré-enregistré 30/10) : un multiplicateur (valeur ≥ 100,
    portée par la table : `cent`, `mille`, `hundred`, `thousand`) et des
    quantités additives (≤ 2 mots) autour — les valeurs composées
    n'alimentent que la **présence** (jamais le signalement côté source), une
    composition parasite reste sans effet.
    """
    out: set[int] = set()
    for values in runs:
        out.update(values)
        if len(values) < 2:
            continue
        if values[1] >= 100 and values[0] < 100:
            head = values[0] * values[1]
            out.add(head)
            tails = values[2:]
            if tails and len(tails) <= 2 and all(0 < v < 100 for v in tails):
                out.add(head + sum(tails))
        elif values[0] >= 100:
            smalls = values[1:]
            if len(smalls) <= 2 and all(0 < v < 100 for v in smalls):
                out.add(values[0] + sum(smalls))
        if len(values) == 2 and all(v < 100 for v in values):
            out.add(values[0] + values[1])
    return out


def _roman_ints(text: str) -> set[int]:
    out: set[int] = set()
    for match in ROMAN_RE.finditer(text):
        value = roman_to_int(match.group(1))
        if value is not None:
            out.add(value)
    return out


def check_numbers(
    window: Window,
    translations: dict[str, str],
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> DeterministicCheck:
    """Tous les nombres du source apparaissent dans la traduction (B-9).

    Extraction à **frontières** des deux côtés (plus de sous-chaîne : « 12 »
    ne satisfait plus « 123 ») ; les **séparateurs de groupement** par profil
    (`number_separators`) reforment « 10 000 » / « 10,000 », complétés du
    séparateur de milliers arabe U+066C (`qa.scripts`) — les décimaux ne sont
    jamais reformés (ambiguïté « 1,234 » documentée E-2). Le source
    chinois porte ses **numéraux structurés** (unité 十/百/千/万, via
    `chinese_to_int` ; chiffres nus grammaticaux exclus). La cible satisfait
    aussi par **mots** (table optionnelle `number_words` + composition des
    chaînes adjacentes : « trois cents ») et par **romains canoniques**
    (« chapitre XII ») dès que la cible est de script latin. Cible CJK : ses
    propres numéraux comptent symétriquement.

    Collecte exhaustive (B-6) : tous les segments avec nombre absent.
    """
    source_profile = get_profile(source_language)
    target_profile = get_profile(target_language)
    target_cjk = target_profile.script in ("han", "japanese")
    source_separators = augment_number_separators(source_profile)
    target_separators = augment_number_separators(target_profile)
    parts: list[str] = []
    suspects: list[str] = []
    for seg in window.segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id, "")
        source_ints = _digit_ints(seg.source_text, source_separators)
        if source_profile.script in ("han", "japanese"):
            source_ints |= _chinese_ints(seg.source_text)
        target_ints = _digit_ints(fr, target_separators)
        target_ints |= _composed_ints(_word_number_runs(fr, target_profile.number_words))
        if roman_numerals_for_target(target_language):
            target_ints |= _roman_ints(fr)
        if target_cjk:
            target_ints |= _chinese_ints(fr)
        missing = sorted(source_ints - target_ints)
        if missing:
            suspects.append(seg.id)
            parts.append(f"{seg.id} : nombre(s) {missing[:_DETAILS_LIMIT]} absent(s)")
    if suspects:
        return _check("numbers", False, _fragments(parts), suspects)
    return _check("numbers", True)


def _outermost_entities(alias_index: AliasIndex, text: str) -> list[str]:
    """Entités présentes dans `text`, en ignorant les alias **inclus** dans un plus long.

    Un alias court peut être imbriqué dans le nom plus long d'une autre entité
    (« 垃圾 » dans « 联邦第二十三号特种垃圾处理场 ») : l'occurrence intérieure
    n'est pas une mention autonome et ne doit pas être contrôlée séparément, sinon
    la forme décidée du terme court (souvent un nom commun traduit au singulier)
    ferait échouer le contrôle sur une traduction légitime du nom long.

    Seuls les matchs **strictement inclus** dans un match de portée plus grande
    sont supprimés. Les occurrences autonomes du même alias restent donc
    contrôlées ; deux entités de portée **égale** sur le même span ne se
    suppriment pas l'une l'autre ; un chevauchement partiel n'est pas une
    inclusion et est conservé. La suppression est faite occurrence par occurrence,
    puis les entités restantes sont dédupliquées dans l'ordre d'apparition.
    """
    matches = alias_index.detect(text)
    kept: list[str] = []
    seen: set[str] = set()
    for match in matches:
        match_len = match.end - match.start
        if any(
            other.end - other.start > match_len
            and other.start <= match.start
            and other.end >= match.end
            for other in matches
        ):
            continue
        if match.entity_id not in seen:
            seen.add(match.entity_id)
            kept.append(match.entity_id)
    return kept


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

    `warning` **depuis la sonde `probe_names` (J2-bis, 30/10)** : FP mesurés à
    **57 %** sur les traductions publiées de wpilot (13 % wwitness), rappel 99/89 %
    sur formes altérées — au-delà des 5 % de la doctrine §2.2, un échec de ce
    contrôle ne mérite pas la réécriture automatique : il signale, l'humain
    arbitre. La promotion en `blocking` exige un verdict de sonde `ok`.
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
        for entity_id in _outermost_entities(alias_index, seg.source_text):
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
        return _check(
            "names", False, _fragments(parts), suspects,
            severity=CheckSeverity.WARNING,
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


#: Contre-genres pour le contrôle d'accord (C-4) : seul le couple
#: masculin/féminin porte un contraste observable en cible.
_OPPOSITE_GENDER = {"masculine": "feminine", "feminine": "masculine"}


def _segment_gendered_entities(
    alias_index: AliasIndex,
    bible: Bible,
    segment: Segment,
    chapter_index: int,
    genders: dict[str, str | None],
) -> list[tuple[str, str]]:
    """Entités **genrées** (masculin/féminin à date) attribuées au segment source.

    Attribution par détection d'alias dans le texte source (jamais
    devinée) ; un genre neutre, pluriel ou non décidé ne porte aucune
    expectation d'accord et sort du contrôle. La visibilité à date est celle
    de l'assemblage (`_entity_visible`), les régimes sont résolus une fois
    par fenêtre (`genders`).
    """
    entities = {entity.id: entity for entity in bible.entities}
    found: dict[str, str] = {}
    for match in alias_index.detect(segment.source_text):
        entity = entities.get(match.entity_id)
        if entity is None or match.entity_id in found:
            continue
        if not _entity_visible(entity, chapter_index):
            continue
        gender = genders.get(match.entity_id)
        if gender is not None and gender in _OPPOSITE_GENDER:
            found[match.entity_id] = gender
    return sorted(found.items())


def check_gender_agreement(
    window: Window,
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
) -> DeterministicCheck:
    """Contrôle d'accord de genre par segment (C-4/V-15) — `warning`, jamais réparateur.

    Heuristique volontairement étroite : un segment attribué à une **seule**
    entité de genre décidé ne doit porter **aucun** marqueur du genre opposé
    sans **aucun** marqueur du genre attendu (pronoms sujet, participes —
    `GenderRules.markers`). Seule la contradiction franche signale : cas mixte,
    entité neutre/plurielle, plusieurs entités genrées ou genre non décidé
    restent inertes. Inerte si la cible n'a pas de genre grammatical ou si le
    profil n'a pas de marqueurs (autres cibles : calibrage V-15 en attente —
    jamais un marqueur approximatif). Démarre `warning` : la promotion en
    `blocking` suppose la mesure V-15/H13 (§2.2 du plan).
    """
    rules = get_profile(target_language).gender_rules
    if rules is None or not rules.markers:
        return _check("gender_agreement", True, severity=CheckSeverity.WARNING)
    entities = {entity.id: entity for entity in bible.entities}
    genders = _genders_a_date(bible, window.chapter_index)
    failures: list[tuple[str, str, str]] = []
    for segment in window.segments:
        text = translations.get(segment.id)
        if text is None:
            continue
        gendered = _segment_gendered_entities(
            alias_index, bible, segment, window.chapter_index, genders
        )
        if len(gendered) != 1:
            continue
        entity_id, gender = gendered[0]
        opposite = _OPPOSITE_GENDER[gender]
        expected_re = rules.markers.get(gender)
        opposite_re = rules.markers.get(opposite)
        if expected_re is None or opposite_re is None:
            continue
        if not opposite_re.search(text) or expected_re.search(text):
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
        check_names(window, translations, bible, alias_index, target_language),
        check_omission(window, translations, source_language),
        check_loops(window, translations),
        check_dialogue_punctuation(window, translations, source_language, target_language),
        check_tu_vous(window, translations, bible, alias_index, target_language, scene=scene),
        check_gender_agreement(window, translations, bible, alias_index, target_language),
        *run_generic_checks(
            window, translations, source_language, target_language, generic, bible=bible
        ),
    ]
