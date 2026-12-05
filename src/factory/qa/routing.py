"""Routage QA (invariant 5) : accepted / flagged / reparation ciblee.

Regles :
- tout controle deterministe **bloquant** en echec -> `repair` (defaut objectif) ;
  un echec **warning** (controle non calibre) ne repare jamais : il signale
  (`flagged`) - jamais de reecriture declenchee par un controle non calibre (lot B-6) ;
- le juge est **consultatif** (D-J30) : un defaut `critical` ou `major` du juge
  signale (`flagged`), il ne declenche jamais de reparation ;
- confiance du juge basse ou trop de defauts `minor` -> `flagged` (score conserve) ;
- sinon -> `accepted`.

Le `flagged` n'implique aucun humain : c'est une donnee de comparaison (invariant 5).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from factory.models.qa import (
    CheckSeverity,
    DeterministicCheck,
    JudgeResult,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)

if TYPE_CHECKING:
    from factory.config import Settings

#: Valeurs **pre-enregistrees** de repli (27/10/2026). Les seuils effectifs
#: viennent des reglages types (`config.Settings`, base) ; sans reglage
#: disponible, le routage retombe sur ces constantes — memes valeurs.
CONFIDENCE_THRESHOLD = 0.6
MINOR_ISSUE_THRESHOLD = 3

#: Poids MQM standard (lot B-2) : la pénalité est un compte de points MQM,
#: plus un mélange bespoke gravité × confiance. `cosmetic` ne coûte rien
#: (notation conservée, sans effet sur le score). Valeurs **de repli** : les
#: poids effectifs viennent des reglages types (`mqm_weight_*`).
MQM_SEVERITY_WEIGHT: dict[QaSeverity, float] = {
    QaSeverity.CRITICAL: 25.0,
    QaSeverity.MAJOR: 5.0,
    QaSeverity.MINOR: 1.0,
    QaSeverity.COSMETIC: 0.0,
}

#: Volume de référence pour la normalisation : la densité de pénalité est
#: exprimée en **points MQM pour 100 unités source** (mots en alphabetique,
#: caractères en CJK — `count_source_units`).
SCORE_REFERENCE_UNITS = 100

#: Seuil d'échec : densité de points MQM pour 100 unités source à partir de
#: laquelle le score tombe à 0. **Fixé avant mesure** (plan qualité B-2) ;
#: recalibré par `evaluation/calibration.py` sur jeu annoté, ce qui change
#: `SCORE_VERSION` (jamais de comparaison entre deux versions de score).
MQM_FAIL_THRESHOLD = 10.0

#: Version du protocole de score écrite dans `qa_results.score_version` :
#: `None` = score historique (mélange confiance × gravité, fenêtre) ;
#: `"mqm1-window"` = MQM normalisé par le volume source de la fenêtre (B-2) ;
#: `"mqm1-segment"` = MQM normalisé par le volume source **du segment** (B-3).
#: Jamais de comparaison entre deux versions (plan qualité §6.1).
SCORE_VERSION = "mqm1-window"
SEGMENT_SCORE_VERSION = "mqm1-segment"


def _effective_settings(settings: Settings | None) -> Settings | None:
    """Reglages fournis, sinon ceux de l'application ; `None` si indisponibles."""
    if settings is not None:
        return settings
    try:
        from factory.config import get_settings

        return get_settings()
    except Exception:
        return None


def _setting_value[T](settings: Settings | None, name: str, fallback: T) -> T:
    """Valeur d'un reglage, ou `fallback` si le reglage est absent."""
    if settings is None:
        return fallback
    value = getattr(settings, name, None)
    return fallback if value is None else value


def severity_weights(settings: Settings | None = None) -> dict[QaSeverity, float]:
    """Poids MQM effectifs, lus dans les reglages (repli constantes)."""
    resolved = _effective_settings(settings)
    return {
        QaSeverity.CRITICAL: float(
            _setting_value(
                resolved,
                "mqm_weight_critical",
                MQM_SEVERITY_WEIGHT[QaSeverity.CRITICAL],
            )
        ),
        QaSeverity.MAJOR: float(
            _setting_value(resolved, "mqm_weight_major", MQM_SEVERITY_WEIGHT[QaSeverity.MAJOR])
        ),
        QaSeverity.MINOR: float(
            _setting_value(resolved, "mqm_weight_minor", MQM_SEVERITY_WEIGHT[QaSeverity.MINOR])
        ),
        QaSeverity.COSMETIC: float(
            _setting_value(
                resolved,
                "mqm_weight_cosmetic",
                MQM_SEVERITY_WEIGHT[QaSeverity.COSMETIC],
            )
        ),
    }


def count_source_units(text: str, *, is_cjk: bool) -> int:
    """Volume source : caractères (hors espaces) pour le CJK, mots ailleurs.

    Unité par profil (`LanguageProfile.is_cjk`, plan qualité B-2) — aucune
    règle par paire de langues.
    """
    if is_cjk:
        return sum(1 for ch in text if not ch.isspace())
    return len(text.split())


def route(
    deterministic: list[DeterministicCheck],
    judge: JudgeResult | None,
    *,
    confidence_threshold: float | None = None,
    minor_issue_threshold: int | None = None,
    settings: Settings | None = None,
) -> RoutingDecision:
    """Décide le routage d'une traduction candidate à partir des résultats QA.

    `confidence_threshold` et `minor_issue_threshold` sont paramétrables pour la
    calibration (C2.1, `evaluation/calibration.py`) ; à défaut, les valeurs
    viennent de `settings` (reglages types en base), elles-memes a defaut des
    constantes pre-enregistrees de ce module.
    """
    resolved = _effective_settings(settings)
    if confidence_threshold is None:
        confidence_threshold = float(
            _setting_value(resolved, "confidence_threshold", CONFIDENCE_THRESHOLD)
        )
    if minor_issue_threshold is None:
        minor_issue_threshold = int(
            _setting_value(resolved, "minor_issue_threshold", MINOR_ISSUE_THRESHOLD)
        )
    if any(
        not c.passed and c.severity == CheckSeverity.BLOCKING for c in deterministic
    ):
        return RoutingDecision.REPAIR
    if judge is not None:
        if any(i.severity in (QaSeverity.CRITICAL, QaSeverity.MAJOR) for i in judge.issues):
            # D-J30 : le juge est consultatif - un defaut majeur signale, il ne
            # declenche jamais de reparation (seul le deterministe bloquant repare).
            return RoutingDecision.FLAGGED
        if judge.confidence < confidence_threshold:
            return RoutingDecision.FLAGGED
        minor = sum(1 for i in judge.issues if i.severity == QaSeverity.MINOR)
        if minor > minor_issue_threshold:
            return RoutingDecision.FLAGGED
    if any(not c.passed for c in deterministic):
        # Seulement des échecs `warning` : signalés, jamais réparés (B-6).
        return RoutingDecision.FLAGGED
    return RoutingDecision.ACCEPTED


def repair_targets(
    window_ids: Sequence[str],
    issues: Sequence[QaIssue],
    checks: Sequence[DeterministicCheck],
    *,
    risk_segments: Sequence[str] = (),
) -> list[str]:
    """Cibles de reparation **localisees** (F-6) : jamais la fenetre entiere.

    Seuls les **controles deterministes en echec** peuvent cibler une
    reparation (D-J30) : les issues du juge sont consultatives et n'entrent
    jamais dans les cibles.

    - les suspects nommes par les controles en echec sont les cibles
      (comportement inchange) ;
    - sans suspect nomme, un echec deterministe s'attribue aux **locus
      probables** deterministes - les segments a risque de l'analyse de scene
      presents dans la fenetre (declares avant traduction ; l'attribution ne
      relance jamais un appel LLM) ;
    - sans locus : le defaut degrade en `warning` : la liste est **vide**, la
      fenetre se publie `flagged` avec son score, sans reparation (jamais de
      reecriture systematique - invariant 5).
    """
    window_set = set(window_ids)
    named = {
        sid for c in checks if not c.passed for sid in c.segment_ids if sid in window_set
    }
    if named:
        return sorted(named)
    # Un echec deterministe sans segment nomme : locus probables, sinon warning.
    # Les issues du juge (`issues`) sont ignorees : avis consultatif seulement.
    if any(not c.passed for c in checks):
        risk = set(risk_segments)
        return [sid for sid in window_ids if sid in risk]
    return []


def segment_statuses(
    segment_ids: Sequence[str],
    deterministic: list[DeterministicCheck],
    judge: JudgeResult | None,
    *,
    settings: Settings | None = None,
) -> dict[str, RoutingDecision]:
    """Verdict **par segment** (lot B-3) : `accepted` ou `flagged`, jamais `repair`.

    Un segment est `accepted` s'il n'a aucune issue `major+`, n'est suspecté par
    aucun contrôle déterministe, et reste sous le seuil de `minor`
    (`minor_issue_threshold`, reglage type — constante en repli) ; sinon
    `flagged`. Un échec déterministe **sans
    suspect nommé** flagge la fenêtre entière, et un verdict de **fenêtre**
    défavorable (`route` : confiance basse…) **sans aucun signal localisable**
    flagge pareillement la fenêtre entière : aucun segment ne se publie
    `accepted` sous un verdict de fenêtre `flagged`/`repair` (graduation B-6) —
    la fenêtre reste alors douteuse dans son ensemble, et la seconde chance la
    reprend comme avant B-3. Un signal **localisé** (même `minor`) ne doute que
    de son segment : les segments sans signal restent `accepted`. Le verdict de
    fenêtre reste un agrégat pour le routage de réparation (`route`) : le
    `repair` n'existe pas au niveau segment (B-3 §4).
    """
    flagged_all = any(not c.passed and not c.segment_ids for c in deterministic)
    minor_limit = int(
        _setting_value(
            _effective_settings(settings), "minor_issue_threshold", MINOR_ISSUE_THRESHOLD
        )
    )
    statuses: dict[str, RoutingDecision] = {
        sid: (RoutingDecision.FLAGGED if flagged_all else RoutingDecision.ACCEPTED)
        for sid in segment_ids
    }
    for check in deterministic:
        if check.passed:
            continue
        for sid in check.segment_ids:
            if sid in statuses:
                statuses[sid] = RoutingDecision.FLAGGED
    localized = False
    if judge is not None:
        minors: dict[str, int] = {}
        for issue in judge.issues:
            if issue.segment_id not in statuses:
                continue
            localized = True
            if issue.severity in (QaSeverity.CRITICAL, QaSeverity.MAJOR):
                statuses[issue.segment_id] = RoutingDecision.FLAGGED
            elif issue.severity == QaSeverity.MINOR:
                minors[issue.segment_id] = minors.get(issue.segment_id, 0) + 1
        for sid, count in minors.items():
            if count > minor_limit:
                statuses[sid] = RoutingDecision.FLAGGED
    if (
        all(st == RoutingDecision.ACCEPTED for st in statuses.values())
        and not localized
        and route(deterministic, judge, settings=settings) != RoutingDecision.ACCEPTED
    ):
        statuses = {sid: RoutingDecision.FLAGGED for sid in segment_ids}
    return statuses


def score(
    judge: JudgeResult | None,
    *,
    source_units: int | None = None,
    weights: Mapping[QaSeverity, float] | None = None,
    fail_threshold: float | None = None,
    settings: Settings | None = None,
) -> float:
    """Score MQM normalisé 0→1 (lot B-2) : 1 − densité de pénalité / seuil d'échec.

    `penalty = Σ poids(sévérité)` (poids MQM, reglages types — constante en
    repli), normalisée par le volume source (`source_units` ; sans volume
    fourni, référence `SCORE_REFERENCE_UNITS`), exprimée en points pour
    `SCORE_REFERENCE_UNITS` unités puis bornée par le seuil d'échec
    (`fail_threshold`, reglage type `mqm_fail_threshold` en repli). La
    `confidence` du juge n'entre **plus** dans le score : c'est un signal
    séparé (`route`, relecture). Signature conservée : un appel `score(judge)`
    reste valide (normalisation sur volume nominal).
    """
    if judge is None:
        return 1.0
    resolved = _effective_settings(settings)
    effective_weights = (
        weights if weights is not None else severity_weights(resolved)
    )
    limit = (
        float(fail_threshold)
        if fail_threshold is not None
        else float(_setting_value(resolved, "mqm_fail_threshold", MQM_FAIL_THRESHOLD))
    )
    penalty = sum(effective_weights[i.severity] for i in judge.issues)
    units = source_units if source_units is not None and source_units > 0 else SCORE_REFERENCE_UNITS
    density = penalty * SCORE_REFERENCE_UNITS / units
    return max(0.0, min(1.0, 1.0 - min(1.0, density / limit)))


#: Rang d'ordre de préférence entre deux candidats de traduction d'une fenêtre :
#: `accepted` > `flagged` > `repair` (un verdict qui demande encore une réparation
#: est le pire des trois : il n'est même pas publiable en l'état).
_DECISION_RANK: dict[RoutingDecision, int] = {
    RoutingDecision.REPAIR: 0,
    RoutingDecision.FLAGGED: 1,
    RoutingDecision.ACCEPTED: 2,
}


def is_better(
    decision: RoutingDecision,
    candidate_score: float | None,
    baseline: RoutingDecision,
    baseline_score: float | None,
    *,
    candidate_accepted: int,
    baseline_accepted: int,
    min_gain: float = 0.0,
) -> bool:
    """Un candidat est-il meilleur que le candidat de référence (seconde chance) ?

    Règle de sélection : on garde le **meilleur** candidat, jamais contre le
    verdict du juge. Ordre : `accepted` > `flagged` > `repair` ; à décision
    égale, le **nombre de segments `accepted`** (B-3, constat T8 : un candidat
    qui améliore 1 segment et en dégrade 5 n'est pas meilleur) ; puis le score
    doit dépasser la référence d'au moins `min_gain` (à gain nul, toute
    amélioration stricte suffit). À stricte égalité, `False` : le candidat de
    référence (le premier traduit) est conservé — la seconde chance n'est
    retenue que si elle **améliore** quelque chose (statu quo sinon).

    Un score `None` signifie **juge indisponible** (jamais `1.0` fabriqué) : un
    candidat non noté ne peut pas être prouvé meilleur qu'une référence **notée**
    — la référence est conservée (sinon un `accepted` déterministe non jugé
    remplacerait un `flagged` jugé et ferait perdre ses défauts). Quand les deux
    scores sont `None`, la décision et le compte d'acceptés restent seuls
    départageurs, et une stricte égalité conserve la référence.
    """
    if candidate_score is None and baseline_score is not None:
        return False
    rank = _DECISION_RANK[decision] - _DECISION_RANK[baseline]
    if rank != 0:
        return rank > 0
    if candidate_accepted != baseline_accepted:
        return candidate_accepted > baseline_accepted
    if candidate_score is None or baseline_score is None:
        return False
    if min_gain > 0:
        return candidate_score >= baseline_score + min_gain
    return candidate_score > baseline_score
