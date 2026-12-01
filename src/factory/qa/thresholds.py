"""Jeux de seuils (`ThresholdSet`, plan §2.1) : identifiant horodaté, empreinte.

Un `ThresholdSet` est l'**instantané publié** de tous les seuils qui décident du
routage et du score QA (poids MQM, seuil d'échec, confiance, seuil de `minor`,
unités de référence du score, seuils `generic_*`, seconde chance, passes du
juge, désaccord inter-passes). Son identifiant
`ts-<date de fixation>-<empreinte>` estampille chaque ligne `qa_results`
(migration 0022, colonne nullable à côté de `score_version`) : **jamais de
comparaison entre deux jeux de seuils** (§2.1), comme jamais entre deux
`score_version`.

Régimes des valeurs (§2.1, « une seule maison ») :
- poids MQM, `mqm_fail_threshold`, `confidence_threshold`,
  `minor_issue_threshold` : `config.Settings` (admin, base), valeurs
  pre-enregistrees du 27/10/2026 — identiques aux constantes historiques de
  `qa/routing.py`, qui restent le repli quand un reglage est absent ;
- `SCORE_REFERENCE_UNITS` : constante pré-enregistrée de `qa/routing.py`
  (volume nominal de normalisation du score) ;
- seuils `generic_*`, `second_chance_min_gain`, passes du juge, seuil de
  désaccord, date de fixation : `config.Settings` (admin, base).

Chaque valeur est **lue à sa source unique** au moment de la construction :
l'empreinte ne peut pas diverger des valeurs réellement exécutées. Changer un
seuil change l'empreinte et donc l'identifiant — la clé de comparaison vole en
éclats **par construction**. Un `ThresholdSet` déjà estampillé sur des
`qa_results` reste autoritatif : cette construction décrit le jeu **courant**,
elle ne réécrit jamais un identifiant persisté. B-8 ajoutera au jeu les valeurs
issues de la calibration (jeu daté qui estampille alors les `qa_results`) ; la
migration des constantes de routage vers `Settings` suit le même chemin, sans
jamais recopier une valeur à la main.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from factory.config import Settings
from factory.qa import routing


@dataclass(frozen=True)
class ThresholdSet:
    """Instantané publié des seuils : identifiant, date de fixation, empreinte."""

    #: Identifiant horodaté (`ts-AAAA-MM-JJ-<empreinte 12>`) — la clé de
    #: comparaison portée par `qa_results.threshold_set`.
    id: str
    #: Date de fixation (ISO) — `Settings.thresholds_fixed_at`, à remonter à
    #: chaque modification de seuil.
    fixed_at: str
    #: Empreinte SHA-256 des valeurs canoniques (jamais le texte brut des
    #: libellés, uniquement les couples clé/valeur).
    fingerprint: str
    #: Valeurs canoniques, par source unique (invariant de provenance).
    values: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "fixed_at": self.fixed_at,
            "fingerprint": self.fingerprint,
            "values": dict(self.values),
        }


def threshold_values(settings: Settings) -> dict[str, object]:
    """Valeurs canoniques du jeu courant, lues à leur source unique."""
    return {
        "mqm_weight_critical": settings.mqm_weight_critical,
        "mqm_weight_major": settings.mqm_weight_major,
        "mqm_weight_minor": settings.mqm_weight_minor,
        "mqm_weight_cosmetic": settings.mqm_weight_cosmetic,
        "mqm_fail_threshold": settings.mqm_fail_threshold,
        "confidence_threshold": settings.confidence_threshold,
        "minor_issue_threshold": settings.minor_issue_threshold,
        "score_reference_units": routing.SCORE_REFERENCE_UNITS,
        "second_chance_min_gain": settings.second_chance_min_gain,
        "generic_copy_of_source_ratio": settings.generic_copy_of_source_ratio,
        "generic_ngram_min_repeats": settings.generic_ngram_min_repeats,
        "generic_lingua_enabled": settings.generic_lingua_enabled,
        "generic_lingua_min_confidence": settings.generic_lingua_min_confidence,
        "judge_passes": settings.judge_passes,
        "judge_passes_reinforced": settings.judge_passes_reinforced,
        "judge_disagreement_rejudge": settings.judge_disagreement_rejudge,
        "judge_kappa_min": settings.judge_kappa_min,
    }


def _finish(values: dict[str, object], fixed: date) -> ThresholdSet:
    payload = json.dumps(values, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    fixed_at = fixed.isoformat()
    return ThresholdSet(
        id=f"ts-{fixed_at}-{fingerprint[:12]}",
        fixed_at=fixed_at,
        fingerprint=fingerprint,
        values=values,
    )


def build_threshold_set(settings: Settings) -> ThresholdSet:
    """Construit le jeu de seuils **courant** (pur, déterministe).

    `Settings.thresholds_fixed_at` doit être une date ISO valide (le schéma
    typé `SettingSpec("date")` le garantit côté admin ; un champ corrompu en
    base reste refusé ici, jamais accepté silencieusement).
    """
    try:
        fixed = date.fromisoformat(settings.thresholds_fixed_at)
    except ValueError:
        raise ValueError(
            f"thresholds_fixed_at : date ISO attendue (reçu {settings.thresholds_fixed_at!r})"
        ) from None
    return _finish(threshold_values(settings), fixed)


def threshold_set_from_values(values: dict[str, object], *, fixed_at: str) -> ThresholdSet:
    """Jeu daté à partir de valeurs déjà agrégées (B-8 : candidat de balayage).

    Même empreinte et même identifiant que `build_threshold_set` : un jeu
    balayé puis retenu **devient** le jeu qui estampille `qa_results` quand
    l'opérateur reporte ses valeurs (recalibrage manuel, §2.1) — jamais deux
    encodages d'un même jeu.
    """
    try:
        fixed = date.fromisoformat(fixed_at)
    except ValueError:
        raise ValueError(f"fixed_at : date ISO attendue (reçu {fixed_at!r})") from None
    return _finish(dict(values), fixed)
