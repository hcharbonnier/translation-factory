"""V-16 — remplissage proxy de la feuille aveugle (délégation opérateur du 29/10).

La doctrine veut une annotation **humaine** (AGENTS.md : « relecture en aveugle,
grille MQM identique pour humain et machine » ; CHECKLIST §5/§10 : « jeu annoté
humain à constituer par l'opérateur »). Par décision d'opérateur (29/10), le
remplissage de la colonne `human` est délégué à un **modèle proxy** —
`anthropic/claude-sonnet-5.5`, raisonnement `low` — d'une **autre famille** que
le traducteur pilote (xiaomi), sur le même principe de garde que le juge
(D-M9 : jamais d'auto-préférence sur ses propres sorties).

Écart méthodologique **assumé et à consigner** : les colonnes `human` sont alors
des étiquettes **machine** ; le kappa de `calibrate` mesure un accord
inter-modèles, pas un accord juge/humain. Une relecture humaine du jeu reste
souhaitable avant tout résultat publié.

Reprise de la grille MQM du juge (`models.qa`, plan §7 / E.6) : mêmes
catégories et sévérités, décision **mécanique**, jamais laissée au modèle —
`>= 1 défaut critical/major -> repair`, sinon `>= 1 minor -> flagged`, sinon
`accepted`. La feuille reste aveugle : le modèle ne voit que source et
traduction, aucun signal machine (issues, confiance, contrôles).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db import persist
from factory.db.orm import Translation
from factory.evaluation.annotation import SheetRow
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import optional_semaphore
from factory.models.qa import QaCategory, QaSeverity

#: Étiquette de version du prompt d'annotation (journal `llm_calls`, invariant 9).
PROXY_ANNOTATION_VERSION = "annotate-proxy-v1"

#: Modèle proxy par défaut (délégation opérateur du 29/10) — autre famille que
#: le traducteur pilote (xiaomi) : la garde D-M9 s'applique à l'annotateur.
DEFAULT_PROXY_MODEL = "anthropic/claude-sonnet-5.5"

#: Effort de raisonnement demandé au proxy (« thinking low ») — sur OpenRouter
#: seul `reasoning_effort` agit (le champ `thinking` est ignoré, handover).
DEFAULT_PROXY_EFFORT = "low"

SYSTEM_PROMPT = """Tu es annotateur pour un pipeline de traduction, en relecture \
AVEUGLE (grille MQM). On te donne un segment SOURCE et sa TRADUCTION publiée, \
pour la paire de langues indiquée. Aucun verdict automatique ne t'est fourni et \
tu ne dois en présumer aucun : juge uniquement ce que tu lis.

Signale les défauts de traduction sur la grille MQM :
- `accuracy` : sens altéré, omission, ajout, inversion de contenu ;
- `terminology` : terme clé incohérent ou impropre ;
- `fluency` : maladresse, syntaxe, répétition, faute de langue ;
- `style` : registre, ton, voix, ponctuation des dialogues ;
- `locale_convention` : conventions typographiques ou culturelles de la langue \
cible ;
- `audience` : inadéquation au public visé.

Pour chaque défaut : `category`, `severity` (`critical` = sens détruit ;
`major` = le sens ou la lisibilité en patit ; `minor` = défaut réel mais local ;
`cosmetic` = polish seul), `quote` (extrait fautif de la TRADUCTION, court),
`description` (français, précis). Aucun défaut → liste vide (ne force pas de
défaut). `notes` : remarque globale en français, ou null.

Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire.
"""


class ProxyAnnotationError(RuntimeError):
    """Échec partiel du remplissage : `partial` porte les lignes déjà annotées."""

    def __init__(self, message: str, *, partial: list[SheetRow]) -> None:
        super().__init__(message)
        self.partial = partial


class ProxyIssue(BaseModel):
    """Défaut MQM vu par le proxy (grille du juge, `models.qa`)."""

    category: QaCategory
    severity: QaSeverity
    description: str
    quote: str | None = None


class ProxyAnnotation(BaseModel):
    """Sortie structurée de l'annotation proxy par segment."""

    issues: list[ProxyIssue] = Field(default_factory=list)
    notes: str | None = None


def human_decision(
    issues: list[ProxyIssue],
) -> Literal["accepted", "flagged", "repair"]:
    """Décision mécanique de la grille E.6 — jamais laissée au modèle."""
    severities = {issue.severity for issue in issues}
    if severities & {QaSeverity.CRITICAL, QaSeverity.MAJOR}:
        return "repair"
    if QaSeverity.MINOR in severities:
        return "flagged"
    return "accepted"


def human_decision_major(
    issues: list[ProxyIssue],
) -> Literal["accepted", "repair"]:
    """Décision mécanique de la **barre majeure** (D-J8, 30/10).

    ≥ 1 défaut `critical`/`major` → `repair` ; sinon `accepted` — les mineurs
    restent **informatifs** (notes), jamais décisifs. Motivée par le banc A/B
    (30/10) : la règle E.6 (« tout minor → flagged ») sature à 90 %+ de refus
    quel que soit le traducteur — elle mesure la densité de remarques, pas la
    qualité. La barre majeure est celle qui rend κ mesurable et la garde de
    capacité atteignable.
    """
    severities = {issue.severity for issue in issues}
    if severities & {QaSeverity.CRITICAL, QaSeverity.MAJOR}:
        return "repair"
    return "accepted"


#: Règles de décision mécanique du proxy, par nom (D-J8 : la barre est un choix,
#: jamais un comportement caché).
DECISION_RULES: dict[str, Callable[[list[ProxyIssue]], str]] = {
    "e6": human_decision,
    "major": human_decision_major,
}


def build_annotation_messages(
    source: str,
    target: str,
    source_language: str,
    target_language: str,
) -> list[dict[str, str]]:
    """Messages du proxy : la paire de langues, source et traduction — rien d'autre.

    Aucun signal machine (issues du juge, confiance, contrôles, statut) : la
    feuille reste aveugle, le proxy aussi.
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = f"Langue source : {src}. Langue cible : {tgt}.\n\n{SYSTEM_PROMPT}"
    user = f"== SOURCE ==\n{source}\n\n== TRADUCTION ==\n{target}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _render_notes(result: ProxyAnnotation) -> str | None:
    """Aide de travail dans la feuille : défauts compacts + remarque du proxy."""
    parts = [
        f"{issue.category.value}:{issue.severity.value} — {issue.description}"
        for issue in result.issues
    ]
    if result.notes:
        parts.append(result.notes)
    return " | ".join(parts) if parts else None


async def fill_sheet_proxy(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    rows: list[SheetRow],
    *,
    source_language: str,
    target_language: str,
    model: str = DEFAULT_PROXY_MODEL,
    concurrency: int = 4,
    rule: str = "e6",
) -> list[SheetRow]:
    """Remplit `human` (et `notes`) des lignes non annotées — idempotent.

    Une ligne déjà annotée est conservée telle quelle. Les clés d'idempotence
    portent l'ID de segment, l'ID de la ligne de traduction **publiée**, le
    modèle et l'empreinte du prompt (IDs et versions, jamais de texte brut) :
    une republication entre deux passes ne repeint jamais l'ancienne décision.
    Chaque appel a sa session et est commité au fil de l'eau (comme les sondes
    de contamination) : les tentatives survivent à un échec en cours de route et
    le cache d'idempotence reprend les lignes déjà annotées.

    `rule` (D-J8) : la règle de **décision mécanique** appliquée aux issues
    (`e6` = grille complète, `major` = barre majeure) — elle n'entre pas dans
    la clé : la même analyse d'issues sert les deux barres, sans nouvel appel.
    """
    decision = DECISION_RULES[rule]
    todo = [row for row in rows if not row.human]
    filled: dict[str, SheetRow] = {}
    if todo:
        async with session_factory() as lookup:
            translations: dict[str, tuple[int, str]] = {}
            for tr in (
                (
                    await lookup.execute(
                        select(Translation)
                        .where(Translation.segment_id.in_([r.segment_id for r in todo]))
                        .where(Translation.status.in_(persist.FINAL_STATUSES))
                        .order_by(Translation.segment_id, Translation.id)
                    )
                )
                .scalars()
                .all()
            ):
                translations[tr.segment_id] = (tr.id, tr.texte)
        fingerprint = prompt_fingerprint(SYSTEM_PROMPT)
        sem = optional_semaphore(concurrency)

        async def _one(row: SheetRow) -> tuple[str, SheetRow]:
            found = translations.get(row.segment_id)
            if found is None:
                raise ValueError(
                    f"{row.segment_id} : aucune ligne publiée (accepted/flagged) — non annotable"
                )
            translation_id, published_text = found
            if published_text != row.target:
                raise ValueError(
                    f"{row.segment_id} : republié depuis l'export (texte différent de la "
                    "feuille) — ré-exporter la feuille"
                )
            async with sem, session_factory() as call_session:
                result, _call = await gateway.complete(
                    session=call_session,
                    role="annotator",
                    messages=build_annotation_messages(
                        row.source, row.target, source_language, target_language
                    ),
                    schema=ProxyAnnotation,
                    idempotency_key=idempotency_key(
                        "annotate-fill",
                        row.segment_id,
                        str(translation_id),
                        model,
                        source_language,
                        target_language,
                        fingerprint,
                    ),
                    prompt_version=PROXY_ANNOTATION_VERSION,
                    temperature=0.0,
                )
                await call_session.commit()
            return row.segment_id, replace(
                row,
                human=decision(result.issues),
                notes=_render_notes(result),
            )

        outcomes = await asyncio.gather(*(_one(r) for r in todo), return_exceptions=True)
        errors: list[str] = []
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                errors.append(str(outcome))
            else:
                filled[outcome[0]] = outcome[1]
        if errors:
            raise ProxyAnnotationError(
                f"{len(errors)} segment(s) non annotés sur {len(todo)} "
                f"({len(filled)} annotés ; les appels réussis sont repris par le cache "
                "d'idempotence au prochain passage) : " + " ; ".join(errors[:5]),
                partial=[filled.get(row.segment_id, row) for row in rows],
            )
    return [filled.get(row.segment_id, row) for row in rows]


async def fill_candidates_proxy(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    rows: list[SheetRow],
    *,
    source_language: str,
    target_language: str,
    model: str = DEFAULT_PROXY_MODEL,
    concurrency: int = 4,
    rule: str = "e6",
) -> list[SheetRow]:
    """Étiquette des **candidats** (banc A/B) — même grille que `fill_sheet_proxy`.

    Différences assumées : pas d'exigence de texte publié (le candidat n'est pas
    en base) et la clé d'idempotence porte l'**empreinte du texte candidat**
    (digest, jamais le texte brut) au lieu de l'ID de ligne publiée — un
    candidat étiqueté deux fois garde son étiquette, deux candidats différents
    ne se la partagent jamais. Même modèle, même prompt, même décision E.6
    mécanique : la comparaison avec le jeu reste appariée et honnête.
    `rule` (D-J8) : règle de décision mécanique (`e6`/`major`), hors clé.
    """
    decision = DECISION_RULES[rule]
    todo = [row for row in rows if not row.human]
    filled: dict[str, SheetRow] = {}
    if todo:
        fingerprint = prompt_fingerprint(SYSTEM_PROMPT)
        sem = optional_semaphore(concurrency)

        async def _one(row: SheetRow) -> tuple[str, SheetRow]:
            async with sem, session_factory() as call_session:
                result, _call = await gateway.complete(
                    session=call_session,
                    role="annotator",
                    messages=build_annotation_messages(
                        row.source, row.target, source_language, target_language
                    ),
                    schema=ProxyAnnotation,
                    idempotency_key=idempotency_key(
                        "annotate-candidate",
                        row.segment_id,
                        prompt_fingerprint(row.target),
                        model,
                        source_language,
                        target_language,
                        fingerprint,
                    ),
                    prompt_version=PROXY_ANNOTATION_VERSION,
                    temperature=0.0,
                )
                await call_session.commit()
            return row.segment_id, replace(
                row,
                human=decision(result.issues),
                notes=_render_notes(result),
            )

        outcomes = await asyncio.gather(*(_one(r) for r in todo), return_exceptions=True)
        errors: list[str] = []
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                errors.append(str(outcome))
            else:
                filled[outcome[0]] = outcome[1]
        if errors:
            raise ProxyAnnotationError(
                f"{len(errors)} candidat(s) non annotés sur {len(todo)} "
                f"({len(filled)} annotés ; les appels réussis sont repris par le cache "
                "d'idempotence au prochain passage) : " + " ; ".join(errors[:5]),
                partial=[filled.get(row.segment_id, row) for row in rows],
            )
    return [filled.get(row.segment_id, row) for row in rows]


__all__ = [
    "DEFAULT_PROXY_EFFORT",
    "DEFAULT_PROXY_MODEL",
    "PROXY_ANNOTATION_VERSION",
    "ProxyAnnotation",
    "ProxyAnnotationError",
    "ProxyIssue",
    "SYSTEM_PROMPT",
    "build_annotation_messages",
    "fill_candidates_proxy",
    "fill_sheet_proxy",
    "human_decision",
]
