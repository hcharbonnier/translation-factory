"""Régression de calibration du juge — constat w002 (10 passes, 07/12/2026).

Constat mesuré en lecture seule sur la base de production w002 : 59 fenêtres,
116/118 lignes ``qa_results`` ``flagged`` (deux lignes par fenêtre —
déterministe + juge), 169 issues du juge (51 ``critical``, 98 ``major``,
20 ``minor``), score moyen 0,8836, 10 passes par lot.

Ce comportement est **conforme à la doctrine** (D-J30/D-J33 : le juge est un
avis consultatif ; ``flagged`` est une donnée de comparaison) et n'est pas un
défaut d'agrégation ou de seuil :

- 56/59 fenêtres portent au moins un ``major``/``critical`` ; ``route`` flagge
  sur la **présence** d'un défaut majeur, indépendamment du score ;
- le score MQM est une **densité** (points pour 100 unités source, seuil
  d'échec 10) : un ``critical`` sur une fenêtre de ~2 500 caractères CJK vaut
  encore ~0,90. Le score 0,8836 est reproduit exactement par la formule sur
  les 59 fenêtres ;
- 22 ``critical`` ne sont vus que par une minorité de passes et survivent au
  plancher B-4 ``needs_confirmation`` (2 passes en mode renforcé), puis sont
  tranchés par la passe de confirmation ; la réconciliation des 59 lignes
  redonne exactement les issues persistées ;
- les cinq axes du constat (``accuracy``, ``terminology``, ``fluency``,
  ``style``, ``locale_convention``) sont tous représentés et aucun n'est
  perdu par l'agrégation ; ``audience`` est à 0 sur w002 mais n'entre pas
  dans le constat.

Les tests ci-dessous figent ce point de fonctionnement : ils ne changent pas
le code, ils empêchent qu'une future modification des seuils, de
l'agrégation ou du routage requalifie silencieusement le constat w002.
"""

from __future__ import annotations

import pytest

from factory.config import Settings
from factory.models.qa import (
    JudgeResult,
    QaCategory,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)
from factory.qa import routing
from factory.qa.judge import aggregate_judge_results

#: Seuils épinglés explicitement : le test ne dépend ni de l'environnement
#: (`Settings` lit les variables `FACTORY_*`) ni d'un réglage admin. Ce sont
#: les valeurs pré-enregistrées qui ont estampillé w002
#: (`ts-2026-10-27-741463c09bb5`).
_SETTINGS = Settings(
    confidence_threshold=0.6,
    minor_issue_threshold=3,
    mqm_weight_critical=25.0,
    mqm_weight_major=5.0,
    mqm_weight_minor=1.0,
    mqm_weight_cosmetic=0.0,
    mqm_fail_threshold=10.0,
)


def _issue(
    severity: QaSeverity,
    category: QaCategory = QaCategory.ACCURACY,
    segment_id: str = "s1",
) -> QaIssue:
    return QaIssue(segment_id=segment_id, category=category, severity=severity, description="d")


def _pass(*issues: QaIssue, confidence: float = 0.95) -> JudgeResult:
    return JudgeResult(issues=list(issues), confidence=confidence)


def test_w002_density_score_and_presence_flag_coexist() -> None:
    """Une fenêtre w002 typique : score ~0,88 et verdict ``flagged`` ensemble.

    Un ``critical`` porté par une seule passe sur dix (minorité) avec un
    ``major`` majoritaire, sur 2 500 unités source : la pénalité (25 + 5) vaut
    0,88 de score, mais la présence d'un défaut majeur suffit à ``flagged``.
    Cette divergence est le point de fonctionnement mesuré, pas une
    incohérence de calcul.
    """
    passes = [
        _pass(
            _issue(QaSeverity.CRITICAL if index == 0 else QaSeverity.MAJOR),
            _issue(QaSeverity.MAJOR, QaCategory.FLUENCY, "s2"),
        )
        for index in range(10)
    ]
    result = aggregate_judge_results(passes)
    critical = next(i for i in result.issues if i.segment_id == "s1")

    assert critical.severity == QaSeverity.CRITICAL
    assert critical.needs_confirmation is True
    assert critical.fallback_severity == QaSeverity.MAJOR
    assert routing.route([], result, settings=_SETTINGS) == RoutingDecision.FLAGGED
    assert routing.score(result, source_units=2500, settings=_SETTINGS) == pytest.approx(0.88)


def test_w002_reinforced_floor_keeps_minority_critical() -> None:
    """Deux passes sur dix suffisent au plancher B-4 renforcé (pas une).

    Un ``critical`` vu par une seule passe tombe (majorité stricte non
    atteinte, plancher 2) ; vu par deux passes, il survit marqué
    ``needs_confirmation``, sans majorité de niveau (aucun repli).
    """
    two = aggregate_judge_results(
        [
            _pass(_issue(QaSeverity.CRITICAL)) if index < 2 else _pass()
            for index in range(10)
        ]
    )
    assert len(two.issues) == 1
    assert two.issues[0].severity == QaSeverity.CRITICAL
    assert two.issues[0].needs_confirmation is True
    assert two.issues[0].fallback_severity is None
    assert routing.route([], two, settings=_SETTINGS) == RoutingDecision.FLAGGED

    one = aggregate_judge_results(
        [
            _pass(_issue(QaSeverity.CRITICAL)) if index == 0 else _pass()
            for index in range(10)
        ]
    )
    assert one.issues == []


def test_w002_all_axes_survive_ten_pass_aggregation() -> None:
    """Aucun axe du constat n'est perdu par l'agrégation multi-passes.

    L'agrégation vote par clé ``(segment_id, category)`` : cinq catégories
    émises par chacune des dix passes restent cinq catégories distinctes
    (aucun cluster 0 % dû à la fusion).
    """
    axes = (
        QaCategory.ACCURACY,
        QaCategory.TERMINOLOGY,
        QaCategory.FLUENCY,
        QaCategory.STYLE,
        QaCategory.LOCALE_CONVENTION,
    )
    passes = [
        _pass(*(_issue(QaSeverity.MAJOR, category, f"s{index}") for index, category in enumerate(axes)))
        for _ in range(10)
    ]
    result = aggregate_judge_results(passes)

    assert {issue.category for issue in result.issues} == set(axes)
    assert len(result.issues) == len(axes)
    assert routing.route([], result, settings=_SETTINGS) == RoutingDecision.FLAGGED


def test_w002_clean_window_is_accepted_by_the_judge() -> None:
    """Le flag n'est pas inconditionnel : une fenêtre propre reste ``accepted``."""
    clean = aggregate_judge_results([_pass(confidence=0.95) for _ in range(10)])
    assert clean.issues == []
    assert routing.route([], clean, settings=_SETTINGS) == RoutingDecision.ACCEPTED
