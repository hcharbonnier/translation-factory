"""Pré-passe, revue croisée (2e famille) + conseil.

Le rôle `reviewer` relit **toutes** les décisions transmises (couverture
complète, plan nommage N3 — plus de plafond implicite), par ordre de fréquence
décroissante, par lots de `JUDGE_CHUNK`. Le routage par risque (`needs_council`,
D-N6) saisit le rôle `council` au-delà du seul désaccord : conservation
(`keep`) non confirmée sur un type commun, confiance déclarée sous le seuil,
collision de forme cible, incohérence d'entité composée (N4/D-N7, détectée
mécaniquement par `prepass/composition.py`), violation de la politique
explicite de noms du travail (D-N10) — même si le relecteur est d'accord. Les
collisions sont **résolues** (B5 résiduel) : le conseil les reçoit comme des
points à trancher ; `remaining_collisions` ne garde que les identités que le
conseil laisse volontairement identiques (justifiées).

La relecture est portée par un rôle **distinct du `judge`** : le juge est un
petit modèle dédié à la traduction (volume élevé, QA des fenêtres), tandis que
la relecture de la bible porte sur des décisions de *terminologie* et mérite
le modèle le plus capable (AGENTS.md : « la pré-passe mérite le plus gros
investissement de QA »). Les corrections sont persistées en nouvelles versions
(append-only). Critère M1 : collisions résolues, décisions justifiées.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db.orm import Entity, LlmCall, TermDecision
from factory.languages import get_profile
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, thinking_replay
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import CouncilBatchDecision, CouncilVerdict, ReviewResult, ReviewVerdict
from factory.orchestration.progress import counter, progress_event
from factory.prepass import composition
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import entity_id
from factory.translation_policy import (
    PolicyValue,
    name_policy_fingerprint,
    normalize_policy,
    policy_block,
    value_for_entity,
)

# Taille d'un lot de relecture : borne la sortie du juge (verdicts + raisonnement)
# pour rester sous le timeout de la passerelle — au-delà d'un seul lot,
# la génération dépassait les 20 min et l'appel tombait en timeout.
JUDGE_CHUNK = 40
# Taille d'un lot d'arbitrage du conseil : un appel par désaccord représentait
# 84 % des tokens de sortie du projet (225 appels, ~1 900 tokens de sortie pour
# ~540 d'entrée) ; par lot, le même travail coûte ~1/15 des appels.
COUNCIL_CHUNK = 15

#: Préfixe de stratégie persistée par le namer (`namer : keep`).
NAMER_STRATEGY_PREFIX = "namer : "

#: Préfixe de stratégie persistée par le conseil (`council : keep`) : même
#: régime de traçabilité que le namer (strategie, justification, auteur).
COUNCIL_STRATEGY_PREFIX = "council : "

#: Confiance portée par une correction issue de la proposition du relecteur
#: quand le conseil est muet et que la décision source n'en déclare aucune.
#: Le conseil n'a pas rendu de confiance : la valeur la plus basse honnête
#: (0.0) marque l'absence de déclaration sans inventer de certitude.
COUNCIL_FALLBACK_CONFIDENCE = 0.0

#: Types « communs » (D-N6) : une conservation (`keep`) sur ces types est un
#: signal d'alerte — le relecteur doit la confirmer explicitement (`confirm_keep`),
#: sinon le conseil tranche même en cas d'accord. Un personnage n'en fait pas
#: partie : conserver un nom de personne est la convention par défaut.
RISKY_KEEP_TYPES: frozenset[EntityType] = frozenset(
    {
        EntityType.FACTION,
        EntityType.TECHNIQUE,
        EntityType.ITEM,
        EntityType.TITLE,
        EntityType.PLACE,
    }
)

# Palier de progression de la revue : événement `{phase, current, total, message}`.
ReviewProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _review_report(
    progress: ReviewProgressFn | None, current: int, total: int, message: str
) -> None:
    """Segment de progression de la revue : repart à zéro par type de requête."""
    if progress is not None:
        await progress(
            progress_event(
                "revue",
                current,
                total,
                message,
                task=counter(current, total, "calls", "review"),
            )
        )


def _judge_system_prompt(
    source_language: str = "zh-s",
    target_language: str = "fr",
    translation_policy: dict[str, Any] | None = None,
) -> str:
    """Prompt système du relecteur — critères explicites (N3), toute paire de langues.

    Le prompt vit dans le code et reste versionné par `prompt_version` dans les
    clés d'idempotence (N9) ; tout changement du rendu d'entrée (payload enrichi)
    rejoue la relecture (invariant 6). La politique de noms du travail est
    ajoutée en bloc : une conservation (`keep`) exigée par la politique n'est pas
    un signal d'alerte, une `keep` contraire a la politique en est un.
    """
    profile = get_profile(source_language)
    src = profile.name
    tgt = get_profile(target_language).name
    hepburn_note = ""
    if profile.nomenclature == "hepburn":
        hepburn_note = (
            " Les formes cibles sont des romanisations Hepburn automatiques : vérifie en "
            "particulier la lecture des noms propres (lectures arbitraires fréquentes en "
            "japonais) et corrige celles qui sont manifestement erronées."
        )
    return (
        f"Tu es un relecteur indépendant (famille de modèles différente du traducteur) d'une "
        f"bible de terminologie pour une œuvre en {src} traduite en {tgt}. Relis chaque "
        f"décision ; indique si tu es d'accord, sinon propose une forme cible meilleure et "
        "justifie. Critères, pour toute paire de langues : "
        "(a) une conservation (stratégie « keep ») sur un nom commun — faction, technique, "
        "objet, titre, lieu descriptif — est un signal d'alerte : interroge-la ; si elle est "
        "néanmoins justifiée (nom propre sans équivalent, usage établi dans la langue "
        "cible), confirme-la explicitement avec confirm_keep=true ; "
        "(b) vérifie la cohérence entre entités composées partageant une racine : leurs "
        "formes cibles doivent rester compatibles ; "
        "(c) signale les collisions (plusieurs entités avec la même forme cible) ; "
        "(d) vérifie la cohérence de la forme courte quand elle existe ; "
        "(e) quand une forme mécanique (romanisation automatique du profil source) est "
        "fournie, vérifie-la. "
        f"Langue de sortie : les justifications et raisons sont rédigées en {tgt}."
        f"{hepburn_note} Réponds UNIQUEMENT en JSON conforme au schéma."
        f"\n\n{policy_block(translation_policy)}"
    )


def _council_batch_system_prompt(
    source_language: str = "zh-s",
    target_language: str = "fr",
    translation_policy: dict[str, Any] | None = None,
) -> str:
    """Prompt système du conseil pour un **lot** de points à trancher."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu es un conseil de traduction. Plusieurs points de la bible demandent une décision "
        f"définitive : désaccords du relecteur, conservations (« keep ») non confirmées, "
        f"confiances déclarées basses, collisions de forme cible, incohérences d'entités "
        f"composées (œuvre en {src}, cible {tgt}). "
        f"Tranche **chaque** point de manière définitive et justifie ; dans une collision, "
        f"propose des formes cibles distinctes par entité, sauf identité délibérée — et alors "
        f"justifiée ; dans une incohérence d'entités composées, propose une forme cible qui "
        f"rétablit la cohérence : la composante doit se retrouver dans le composé. "
        f"Pour chaque point, déclare aussi `strategie` (une valeur parmi keep, translate, "
        f"transliterate, hybrid) et `confidence` (nombre entre 0 et 1) : aucune décision "
        f"du conseil n'est admise sans ces deux champs. "
        f"Langue de sortie : les justifications sont rédigées en {tgt}. Réponds "
        "UNIQUEMENT en JSON conforme au schéma : une décision par point, avec le même "
        "`entity_id` que celui du point."
        f"\n\n{policy_block(translation_policy)}"
    )


def bare_strategy(strategie: str) -> str:
    """Partie stratégie nue d'un `strategie` persisté (`namer : keep` → `keep`)."""
    for prefix in (NAMER_STRATEGY_PREFIX, COUNCIL_STRATEGY_PREFIX):
        if strategie.startswith(prefix):
            return strategie[len(prefix) :]
    return strategie


def _resolved_threshold(threshold: float | None) -> float:
    """Seuil de confiance effectif : paramètre explicite, sinon `Settings`."""
    if threshold is None:
        return Settings().naming_confidence_threshold
    return threshold


def _policy_reasons(
    decision: NomenclatureDecision, policy: Mapping[str, Any]
) -> list[str]:
    """Motifs objectifs issus de la politique de noms du travail (D-N10).

    Une politique explicite rend la décision mesurable : `keep` exige la
    stratégie nue `keep` **et** la forme source comme forme cible (choix tracé,
    invariant 2) ; `translate` exige une stratégie `translate` ou `hybrid`
    (`keep` et `transliterate` contredisent le choix). `meaningful` exige un
    arbitrage dès que la décision ne tranche pas le sens : une translittération,
    un hybride ou une conservation sur une catégorie contraignable (personnages,
    organisations, lieux) laisse ouverte la question « le nom porte-t-il un
    sens ? » — c'est un jugement, le conseil tranche. Une décision déjà
    `translate` n'a rien à arbitrer ; `auto` ne contraint rien. Les types hors
    des trois catégories restent sans politique (`value_for_entity` rend `auto`).
    """
    value = value_for_entity(policy, decision.entity.type)
    strategy = bare_strategy(decision.strategie)
    if value is PolicyValue.KEEP:
        if strategy != "keep" or decision.target_form != decision.entity.canonical_form:
            return ["politique de noms : conservation exigée"]
    elif value is PolicyValue.TRANSLATE and strategy not in {"translate", "hybrid"}:
        return ["politique de noms : traduction exigée"]
    elif value is PolicyValue.MEANINGFUL and strategy in {"keep", "transliterate", "hybrid"}:
        return ["politique de noms : sens du nom à arbitrer"]
    return []


def _council_reasons(
    verdict: ReviewVerdict,
    decision: NomenclatureDecision,
    *,
    in_collision: bool,
    threshold: float,
    in_composite: bool = False,
    policy: Mapping[str, Any] | None = None,
) -> list[str]:
    """Motifs de routage vers le conseil (D-N6), chacun évalué indépendamment.

    (i) désaccord du relecteur **avec** forme proposée ;
    (ii) conservation (`keep`) sur un type commun que le relecteur n'a pas
    confirmée explicitement (`confirm_keep`) ;
    (iii) confiance déclarée sous le seuil — une décision mécanique (confiance
    `None`) ne route jamais sur ce motif ;
    (iv) collision de forme cible ;
    (v) incohérence d'entité composée (N4/D-N7 : signal mécanique de
    `prepass/composition.py`, sur l'**entité englobante** — sa forme cible
    doit contenir celle de la composante) ;
    (vi) violation de la politique de noms explicite du travail (D-N10) :
    additif, même lorsque le relecteur est d'accord.

    `policy` normalisée (`normalize_policy`) ; `None` n'ajoute aucune
    contrainte. Les motifs historiques restent indépendants et dans le même
    ordre ; les motifs de politique s'ajoutent à la fin.
    """
    reasons: list[str] = []
    if (not verdict.agree) and verdict.proposed_target_form:
        reasons.append("désaccord du relecteur")
    if (
        bare_strategy(decision.strategie) == "keep"
        and decision.entity.type in RISKY_KEEP_TYPES
        and not verdict.confirm_keep
    ):
        reasons.append("conservation non confirmée (keep)")
    if decision.confidence is not None and decision.confidence < threshold:
        reasons.append(
            f"confiance déclarée basse ({decision.confidence:.2f} < {threshold:.2f})"
        )
    if in_collision:
        reasons.append("collision de forme cible")
    if in_composite:
        reasons.append("incohérence d'entité composée")
    if policy is not None:
        reasons.extend(_policy_reasons(decision, policy))
    return reasons


def needs_council(
    verdict: ReviewVerdict,
    decision: NomenclatureDecision,
    *,
    in_collision: bool = False,
    threshold: float | None = None,
    in_composite: bool = False,
    policy: Mapping[str, Any] | None = None,
) -> bool:
    """Table de vérité du routage par risque (pure, D-N6/N3).

    Le conseil est saisi si **au moins un** motif tient (voir `_council_reasons`)
    — y compris lorsque le relecteur est d'accord. `threshold` : seuil de
    confiance, lu depuis `Settings.naming_confidence_threshold` par défaut.
    `policy` : politique de noms normalisée (D-N10), `None` = aucune contrainte
    (comportement historique).
    """
    reasons = _council_reasons(
        verdict,
        decision,
        in_collision=in_collision,
        threshold=_resolved_threshold(threshold),
        in_composite=in_composite,
        policy=policy,
    )
    return bool(reasons)


@dataclass(frozen=True)
class Collision:
    target_form: str
    entity_ids: list[str]
    #: Justification du conseil quand l'identité de forme est **délibérée**
    #: (groupe entièrement re-tranché vers la même forme) ; `None` sinon
    #: (collision laissée en l'état, jamais résolue silencieusement).
    justification: str | None = None


@dataclass(frozen=True)
class Correction:
    """Correction du conseil, alignée sur la traçabilité d'une décision namer.

    `strategie` (préfixée `council : `), `confidence`, `valid_from_chapter` et
    les champs de provenance sont persistés tels quels : une décision du conseil
    n'est jamais écrite avec une stratégie nulle ou sans confiance.
    """

    entity_id: str
    target_form: str
    justification: str
    auteur: str
    strategie: str | None = None
    confidence: float | None = None
    valid_from_chapter: int | None = None
    valid_to_chapter: int | None = None
    origin_work_id: str | None = None
    origin_ref_id: str | None = None


@dataclass(frozen=True)
class DecisionReview:
    """Verdict **rapport seul** sur une décision (aperçu webui, D-N8).

    Aucune décision n'est écrite : le relecteur (et le conseil s'il est saisi)
    ne produisent qu'un avis. `council_target_form`/`council_justification`
    restent `None` quand le conseil n'est pas saisi ou ne tranche pas.
    `reviewer_model`/`llm_call_id` portent la provenance de la relecture.
    """

    entity_id: str
    agree: bool
    proposed_target_form: str | None
    reason: str | None
    confirm_keep: bool
    council_target_form: str | None
    council_justification: str | None
    reviewer_model: str
    llm_call_id: int | None


@dataclass(frozen=True)
class Arbitration:
    """Point soumis au conseil : désaccord ou décision à risque (D-N6)."""

    verdict: ReviewVerdict
    decision: NomenclatureDecision | None
    motifs: list[str]
    #: Formes canoniques des autres entités partageant la forme cible.
    collision_with: list[str] = field(default_factory=list)
    #: Incohérences d'entités composées dont l'entité est **l'englobante**
    #: (N4/D-N7) : composante (ID, forme canonique, forme cible) et alias
    #: impliqués — le conseil tranche sur la matière, pas sur un identifiant.
    composite_with: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ReviewOutcome:
    verdicts: list[ReviewVerdict] = field(default_factory=list)
    corrections: list[Correction] = field(default_factory=list)
    remaining_collisions: list[Collision] = field(default_factory=list)
    #: Incohérences d'entités composées laissées en l'état (N4) : signal
    #: mécanique, jamais de correction automatique — le run suivant les
    #: représente au conseil tant qu'elles subsistent.
    remaining_composite_issues: list[composition.CompositeIssue] = field(default_factory=list)


def detect_collisions(work_id: str, decisions: list[NomenclatureDecision]) -> list[Collision]:
    by_fr: dict[str, list[str]] = {}
    for d in decisions:
        eid = entity_id(work_id, d.entity.canonical_form)
        by_fr.setdefault(d.target_form, []).append(eid)
    return [
        Collision(target_form=fr, entity_ids=sorted(eids))
        for fr, eids in sorted(by_fr.items())
        if len(eids) > 1
    ]


def _decisions_payload(work_id: str, decisions: list[NomenclatureDecision]) -> list[dict[str, Any]]:
    """Payload du relecteur (N3) : la décision complète, pas seulement la forme.

    `strategie`, `confidence` et `mechanical_form` rejoignent le rendu — le
    relecteur challenge les conservations, vérifie la forme mécanique quand elle
    existe. Les justifications restent fournies : celles du namer sont un vrai
    raisonnement (plus de justification de repli depuis N1/D-N1).
    """
    return [
        {
            "entity_id": entity_id(work_id, d.entity.canonical_form),
            "canonical_form": d.entity.canonical_form,
            "type": d.entity.type.value,
            "target_form": d.target_form,
            "strategie": d.strategie,
            "confidence": d.confidence,
            "mechanical_form": d.mechanical_form,
            "justification": d.justification,
        }
        for d in decisions
    ]


def _decisions_digest(work_id: str, decisions: list[NomenclatureDecision]) -> str:
    payload = json.dumps(_decisions_payload(work_id, decisions), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _collision_with_forms(
    collisions: list[Collision], by_eid: dict[str, NomenclatureDecision]
) -> dict[str, list[str]]:
    """Par entité en collision, les formes canoniques des entités concurrentes."""
    with_forms: dict[str, list[str]] = {}
    for collision in collisions:
        for eid in collision.entity_ids:
            decision = by_eid.get(eid)
            if decision is None:
                continue
            others = sorted(
                by_eid[other].entity.canonical_form
                for other in collision.entity_ids
                if other != eid and other in by_eid
            )
            with_forms[eid] = others
    return with_forms


def _bible_aliases(by_eid: dict[str, NomenclatureDecision]) -> list[tuple[str, str]]:
    """Table d'alias du périmètre relu : formes canoniques et alias par entité.

    Même matière que l'index du nommage (`naming._occurrences`, invariant 3 :
    matching exact sur la table d'alias) — les entités composées y sont
    détectées par contenance, jamais par vectoriel.
    """
    return [
        (form, eid)
        for eid, decision in by_eid.items()
        for form in (decision.entity.canonical_form, *decision.entity.aliases)
    ]


def _composite_with_forms(
    issues: list[composition.CompositeIssue], by_eid: dict[str, NomenclatureDecision]
) -> dict[str, list[dict[str, Any]]]:
    """Par entité englobante en incohérence, ses composantes avec leurs formes.

    Le conseil tranche sur la matière : ID de la composante, forme canonique,
    forme cible et alias impliqués — jamais un identifiant seul (D-N3).
    """
    by_long: dict[str, list[dict[str, Any]]] = {}
    for issue in issues:
        source = by_eid.get(issue.entity_short)
        by_long.setdefault(issue.entity_long, []).append(
            {
                "entity_id": issue.entity_short,
                "canonical_form": source.entity.canonical_form if source else "",
                "forme_cible": issue.target_short,
                "alias_long": issue.alias_long,
                "alias_court": issue.alias_short,
            }
        )
    return {
        eid: sorted(items, key=lambda item: str(item["entity_id"]))
        for eid, items in by_long.items()
    }


def _composite_digest(issues: list[composition.CompositeIssue]) -> str:
    """Empreinte des incohérences de composition injectées dans un lot.

    Les incohérences dépendent de la **table d'alias**, absente de l'empreinte
    des décisions : elles entrent dans la clé d'idempotence pour qu'un
    changement d'alias rejoue la relecture (invariant 6). La version de format
    couvre le rendu (`COMPOSITE_INPUT_VERSION`) ; un lot sans incohérence
    reçoit l'empreinte constante du vide.
    """
    payload = json.dumps(
        {
            "v": composition.COMPOSITE_INPUT_VERSION,
            "issues": composition.issues_payload(issues),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _collisions_digest(collisions: list[Collision]) -> str:
    """Empreinte de la table de collisions injectée au relecteur.

    Les collisions sont calculées sur **toutes** les décisions relues, pas
    seulement sur le lot courant : elles entrent donc dans la clé d'idempotence
    pour qu'un changement de collision (ou une table partielle en aperçu)
    rejoue la relecture au lieu de servir un verdict rendu dans un autre
    contexte (invariant 6).
    """
    payload = json.dumps(
        [
            {"target_form": collision.target_form, "entity_ids": collision.entity_ids}
            for collision in collisions
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _corrections_for(
    chunk: list[Arbitration], council: dict[str, CouncilVerdict]
) -> list[Correction]:
    """Corrections d'un lot : la décision du conseil fait foi.

    À défaut de décision du conseil : la proposition du relecteur sur un
    désaccord (comportement historique). Un point routé sans décision du conseil
    **et** sans proposition reste en l'état ; un point sans décision source
    (verdict hors périmètre transmis) n'est jamais corrigé — dégradation sûre,
    jamais de forme vide, jamais de décision `council` non tracée.

    Toute correction porte la traçabilité d'une décision namer (stratégie,
    confiance, validité, provenance) : le conseil déclare sa stratégie et sa
    confiance ; quand il est muet, la proposition du relecteur hérite de la
    stratégie et de la confiance de la décision source (confiance 0.0 si la
    source n'en déclarait aucune — jamais `None`, invariant 2).
    """
    out: list[Correction] = []
    for item in chunk:
        verdict = item.verdict
        source = item.decision
        decided = council.get(verdict.entity_id)
        valid_from = source.entity.first_chapter if source is not None else None
        if decided is not None and decided.target_form.strip():
            out.append(
                Correction(
                    entity_id=verdict.entity_id,
                    target_form=decided.target_form.strip(),
                    justification=(
                        decided.justification or verdict.reason or "tranché par le conseil"
                    ),
                    auteur="council",
                    strategie=f"{COUNCIL_STRATEGY_PREFIX}{decided.strategie}",
                    confidence=decided.confidence,
                    valid_from_chapter=valid_from,
                )
            )
        elif (not verdict.agree) and verdict.proposed_target_form:
            # Sans décision source (verdict hors périmètre transmis), aucune
            # stratégie n'est dérivable : le point reste en l'état plutôt que
            # d'écrire une correction `council` non tracée (invariant 2).
            if source is None:
                continue
            out.append(
                Correction(
                    entity_id=verdict.entity_id,
                    target_form=verdict.proposed_target_form,
                    justification=verdict.reason
                    or "silence du conseil : proposition du relecteur retenue",
                    auteur="council",
                    strategie=f"{COUNCIL_STRATEGY_PREFIX}{bare_strategy(source.strategie)}",
                    confidence=(
                        source.confidence
                        if source.confidence is not None
                        else COUNCIL_FALLBACK_CONFIDENCE
                    ),
                    valid_from_chapter=valid_from,
                )
            )
    return out


def _justified_collisions(
    collisions: list[Collision], corrected: dict[str, Correction]
) -> list[Collision]:
    """Qualifie les collisions résiduelles (N3/B5 résiduel).

    Un groupe que le conseil a re-tranché **en entier** vers la même forme est
    une identité délibérée : la justification du conseil est attachée. Un
    groupe laissé tel quel (décision absente, entité non corrigée) reste
    anonyme — il sera de nouveau soumis au run suivant.
    """
    out: list[Collision] = []
    for collision in collisions:
        entries = [corrected.get(eid) for eid in collision.entity_ids]
        if all(entries) and all(
            entry.target_form == collision.target_form for entry in entries if entry is not None
        ):
            justification = " ; ".join(
                sorted(entry.justification for entry in entries if entry is not None)
            )
            out.append(replace(collision, justification=justification))
        else:
            out.append(collision)
    return out


async def review_decisions(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    *,
    prompt_version: str,
    reviewer_model: str,
    council_model: str,
    reviewer_role: str = "judge",
    max_decisions: int | None = None,
    confidence_threshold: float | None = None,
    progress: ReviewProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ReviewOutcome:
    """Relecture croisée à couverture complète + arbitrage par le conseil.

    Couverture (N3/D-N6) : **toutes** les décisions transmises sont relues, par
    ordre de fréquence décroissante (tri déterministe `(-fréquence, forme)`),
    par lots de `JUDGE_CHUNK` — plus de plafond implicite. `max_decisions`
    (`Settings.review_max_decisions`, défaut illimité) borne le coût : seules
    les décisions les plus fréquentes sont relues, la borne est affichée dans
    la progression.

    Routage par risque : le conseil arbitre les désaccords **et** les décisions
    à risque (conservation non confirmée, confiance sous `confidence_threshold`
    — défaut `Settings.naming_confidence_threshold` —, collision, incohérence
    d'entité composée sur l'entité englobante, violation de la politique de
    noms explicite du travail, D-N10), même si le relecteur est d'accord. Les
    collisions sont résolues : `remaining_collisions` ne garde que les identités
    que le conseil laisse volontairement ; les incohérences d'entités composées
    laissées en l'état sont rendues dans `remaining_composite_issues` (N4 :
    jamais de correction automatique).

    `reviewer_role` : rôle de la passerelle pour la relecture — `reviewer` dans
    la configuration cible (le modèle le plus capable, hors du petit `judge`
    dédié à la traduction) ; repli `judge` pour les configurations qui ne
    définissent pas ce rôle. `reviewer_model` : le spec effectif du rôle, qui
    entre dans la clé d'idempotence (invariant 6) — un changement de modèle
    re-joue la relecture.
    """
    ordered = sorted(
        decisions, key=lambda d: (-d.entity.frequency, d.entity.canonical_form)
    )
    label = "relecture des décisions"
    if max_decisions is not None and len(ordered) > max_decisions:
        ordered = ordered[:max_decisions]
        label = (
            f"relecture plafonnée à {max_decisions} décision(s) "
            "(review_max_decisions)"
        )
    collisions = detect_collisions(work.id, ordered)

    # Cohérence des entités composées (N4/D-N7) : signal mécanique, calculé
    # sur la table d'alias du périmètre relu — jamais de correction
    # automatique, les incohérences sont injectées par ID au relecteur puis
    # routées au conseil comme points à trancher.
    by_eid = {entity_id(work.id, d.entity.canonical_form): d for d in ordered}
    links = composition.find_composites(
        _bible_aliases(by_eid), source_language=work.source_language
    )
    issues = composition.check_composite_consistency(
        links,
        {eid: d.target_form for eid, d in by_eid.items()},
        target_language=work.target_language,
    )

    result = await _review(
        gateway, session, work, ordered, collisions, prompt_version, reviewer_model,
        role=reviewer_role, label=label, composite_issues=issues,
        progress=progress, session_factory=session_factory, concurrency=concurrency,
    )

    collision_with = _collision_with_forms(collisions, by_eid)
    collision_eids = {eid for collision in collisions for eid in collision.entity_ids}
    composite_eids = {issue.entity_long for issue in issues}
    composite_with = _composite_with_forms(issues, by_eid)
    threshold = _resolved_threshold(confidence_threshold)
    # Politique de noms normalisée une seule fois : contrainte objective du
    # routage, jamais re-normalisée dans la boucle (D-N10).
    policy = normalize_policy(work.translation_policy)
    routed: list[Arbitration] = []
    # Un relecteur qui omet une décision ne la soustrait pas au routage : les
    # motifs déterministes (collision, confiance basse, keep non confirmé,
    # incohérence composée) ne dépendent pas du verdict — un verdict neutre
    # (« d'accord », sans confirmation) est synthétisé pour chaque décision
    # sans verdict.
    seen = {v.entity_id for v in result.verdicts}
    verdicts = list(result.verdicts) + [
        ReviewVerdict(entity_id=eid, agree=True) for eid in by_eid if eid not in seen
    ]
    for verdict in verdicts:
        decision = by_eid.get(verdict.entity_id)
        if decision is None:
            # Verdict hors du périmètre transmis : seul le désaccord historique
            # s'arbitre — sans contexte de décision, aucun autre motif n'est
            # évaluable.
            if (not verdict.agree) and verdict.proposed_target_form:
                routed.append(Arbitration(verdict, None, ["désaccord du relecteur"]))
            continue
        if needs_council(
            verdict,
            decision,
            in_collision=verdict.entity_id in collision_eids,
            threshold=threshold,
            in_composite=verdict.entity_id in composite_eids,
            policy=policy,
        ):
            routed.append(
                Arbitration(
                    verdict,
                    decision,
                    _council_reasons(
                        verdict,
                        decision,
                        in_collision=verdict.entity_id in collision_eids,
                        threshold=threshold,
                        in_composite=verdict.entity_id in composite_eids,
                        policy=policy,
                    ),
                    collision_with.get(verdict.entity_id, []),
                    composite_with.get(verdict.entity_id, []),
                )
            )

    await _review_report(progress, 0, len(routed), "arbitrage du conseil")
    done = 0

    # Arbitrage par lots : un appel par point coûtait 84 % des tokens de
    # sortie du projet (225 appels mesurés, ~1 900 tokens de sortie pour ~540
    # d'entrée). Le conseil tranche désormais COUNCIL_CHUNK points par appel ;
    # la décision est rattachée à son point par `entity_id`, jamais par
    # l'ordre d'apparition.
    async def _one(indexed: tuple[int, list[Arbitration]]) -> list[Correction]:
        nonlocal done
        lot, chunk = indexed
        async with unit_session(session_factory, session) as s:
            decisions_by_id = await _council_batch(
                gateway, s, work, chunk, prompt_version, council_model
            )
            await s.commit()
        done += 1
        await _review_report(
            progress, done, len(routed), f"lot {lot + 1}/{len(chunks)} — {len(chunk)} point(s)"
        )
        return _corrections_for(chunk, decisions_by_id)

    chunks = [routed[i : i + COUNCIL_CHUNK] for i in range(0, len(routed), COUNCIL_CHUNK)]
    # Points indépendants : arbitrage en parallèle, corrections rendues
    # dans l'ordre des points routés (jamais à l'arrivée).
    grouped = await fan_out(
        list(enumerate(chunks)), _one, limit=unit_limit(session_factory, concurrency)
    )
    corrections: list[Correction] = []
    for chunk_corrections in grouped:
        corrections.extend(chunk_corrections)

    await _review_report(progress, 0, 1, "persistance des corrections")
    await persist_corrections(session, work, corrections)
    # Commit **avant** le report de progression : `jobs.progress` s'ecrit sur une
    # autre connexion. Tant que les `term_decisions` corrigees ne sont pas
    # commitees, SQLite garde le verrou d'ecriture et cette seconde connexion
    # attend puis echoue en `database is locked` (auto-interblocage).
    await session.commit()
    await _review_report(progress, 1, 1, "persistance des corrections")

    # Collisions résiduelles après corrections (les entités corrigées changent
    # de traduction) ; la forme mécanique et la confiance suivent la décision
    # d'origine, seule la forme cible change.
    corrected = {c.entity_id: c.target_form for c in corrections}
    effective = [
        NomenclatureDecision(
            entity=d.entity,
            target_form=corrected.get(entity_id(work.id, d.entity.canonical_form), d.target_form),
            strategie=d.strategie,
            justification=d.justification,
            mechanical_form=d.mechanical_form,
            confidence=d.confidence,
        )
        for d in ordered
    ]
    remaining = _justified_collisions(
        detect_collisions(work.id, effective), {c.entity_id: c for c in corrections}
    )
    # Incohérences d'entités composées résiduelles après corrections : même
    # matière (liens), formes cibles effectives. Celles que le conseil laisse
    # en l'état restent visibles (N4) : un run suivant les lui représente.
    remaining_issues = composition.check_composite_consistency(
        links,
        {entity_id(work.id, d.entity.canonical_form): d.target_form for d in effective},
        target_language=work.target_language,
    )
    return ReviewOutcome(
        verdicts=result.verdicts,
        corrections=corrections,
        remaining_collisions=remaining,
        remaining_composite_issues=remaining_issues,
    )


async def _review(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decisions: list[NomenclatureDecision],
    collisions: list[Collision],
    prompt_version: str,
    model: str,
    *,
    role: str = "judge",
    label: str = "relecture des décisions",
    composite_issues: list[composition.CompositeIssue] | None = None,
    progress: ReviewProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> ReviewResult:
    """Relecture par lots de `JUDGE_CHUNK` décisions (sortie bornée).

    Un seul lot de plusieurs centaines de décisions dépassait le timeout de la
    passerelle : la sortie du relecteur (verdicts + raisonnement) se comptait
    en dizaines de milliers de tokens et les deux tentatives tombaient en
    timeout. Chaque lot porte sa clé d'idempotence : la reprise ne re-joue que
    les lots non aboutis (invariant 6). Les lots sont indépendants : ils
    tournent en parallèle, les verdicts sont agrégés dans l'ordre des lots
    (jamais à l'arrivée).

    `composite_issues` (N4/D-N7) : incohérences d'entités composées à injecter
    au relecteur — seules celles qui touchent une entité du lot (englobante ou
    composante). Leur empreinte entre dans la clé du lot (invariant 6).
    """
    chunks = [decisions[i : i + JUDGE_CHUNK] for i in range(0, len(decisions), JUDGE_CHUNK)]
    await _review_report(progress, 0, len(chunks), label)
    policy = normalize_policy(work.translation_policy)
    policy_print = name_policy_fingerprint(policy)
    judge_prompt = _judge_system_prompt(
        work.source_language, work.target_language, policy
    )
    done = 0

    async def _one(indexed: tuple[int, list[NomenclatureDecision]]) -> list[ReviewVerdict]:
        nonlocal done
        lot, chunk = indexed
        payload = _decisions_payload(work.id, chunk)
        chunk_eids = {entity_id(work.id, d.entity.canonical_form) for d in chunk}
        chunk_issues = [
            issue
            for issue in (composite_issues or [])
            if issue.entity_long in chunk_eids or issue.entity_short in chunk_eids
        ]
        sections = [
            "Collisions détectées : "
            + json.dumps(
                [{"forme_cible": c.target_form, "entites": c.entity_ids} for c in collisions],
                ensure_ascii=False,
            )
        ]
        if chunk_issues:
            sections.append(
                "Incohérences d'entités composées détectées : "
                + json.dumps(composition.issues_payload(chunk_issues), ensure_ascii=False)
            )
        user = (
            "\n".join(sections)
            + "\n"
            + f"Décisions à relire :\n{json.dumps(payload, ensure_ascii=False)}"
        )
        key = idempotency_key(
            "review-judge",
            work.id,
            f"b{lot}.{_decisions_digest(work.id, chunk)}.{_collisions_digest(collisions)}."
            f"{_composite_digest(chunk_issues)}",
            prompt_version,
            model,
            policy_print,
        )
        plan = CallPlan(
            role=role,
            messages=[
                {
                    "role": "system",
                    "content": judge_prompt,
                },
                {"role": "user", "content": user},
            ],
            key=key,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=plan,
                schema=ReviewResult,
                prompt_version=prompt_version,
                replays=[thinking_replay(plan)],
            )
            await s.commit()
        done += 1
        await _review_report(
            progress, done, len(chunks), f"lot {lot + 1}/{len(chunks)} — {len(chunk)} décision(s)"
        )
        return result.verdicts

    grouped = await fan_out(
        list(enumerate(chunks)), _one, limit=unit_limit(session_factory, concurrency)
    )
    verdicts: list[ReviewVerdict] = []
    for chunk_verdicts in grouped:
        verdicts.extend(chunk_verdicts)
    return ReviewResult(verdicts=verdicts)


async def _council_batch(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    items: list[Arbitration],
    prompt_version: str,
    model: str,
) -> dict[str, CouncilVerdict]:
    """Arbitre un lot de points en un appel ; renvoie les décisions par `entity_id`.

    Chaque point est décrit par sa décision (forme canonique source, type, forme
    cible, stratégie, confiance), la position du relecteur, ses **motifs de
    routage** et, le cas échéant, les formes canoniques concurrentes de la
    collision ou les **composantes** des incohérences d'entités composées
    (N4) — le conseil tranche sur la matière, pas sur un identifiant haché.
    Un point sans décision dans la réponse n'en reçoit pas : un désaccord
    retombe sur la proposition du relecteur, un point à risque reste en l'état
    (dégradation sûre, jamais d'entité perdue).
    """
    payload: list[dict[str, Any]] = []
    for item in items:
        source = item.decision
        payload.append(
            {
                "entity_id": item.verdict.entity_id,
                "canonical_form": source.entity.canonical_form if source else "",
                "type": source.entity.type.value if source else "",
                "nomenclature_target_form": source.target_form if source else "",
                "strategie": source.strategie if source else None,
                "confidence": source.confidence if source else None,
                "proposed_target_form": item.verdict.proposed_target_form,
                "reason": item.verdict.reason,
                "motifs": item.motifs,
                "collision_with": item.collision_with,
                "composite_with": item.composite_with,
            }
        )
    user = f"Points à trancher :\n{json.dumps(payload, ensure_ascii=False)}"
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    policy = normalize_policy(work.translation_policy)
    key = idempotency_key(
        "review-council", work.id, digest, prompt_version, model, name_policy_fingerprint(policy)
    )
    plan = CallPlan(
        role="council",
        messages=[
            {
                "role": "system",
                "content": _council_batch_system_prompt(
                    work.source_language, work.target_language, policy
                ),
            },
            {"role": "user", "content": user},
        ],
        key=key,
    )
    batch, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=CouncilBatchDecision,
        prompt_version=prompt_version,
        replays=[thinking_replay(plan)],
    )
    return {d.entity_id: d for d in batch.decisions}


async def _review_single(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decision: NomenclatureDecision,
    collisions: list[Collision],
    composite_issues: list[composition.CompositeIssue],
    prompt_version: str,
    model: str,
    *,
    role: str = "judge",
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> tuple[ReviewVerdict, LlmCall]:
    """Relit **une** décision avec la même mécanique qu'un lot de `_review`.

    Le rendu, le prompt et la clé d'idempotence sont identiques à la relecture
    par lots (`b0` d'un lot d'une décision) **à table de collisions égale** :
    un verdict rendu dans un autre contexte de collision n'est jamais servi.
    Retourne le verdict de l'entité (ou un accord neutre si le relecteur
    l'omet, même dégradation sûre que la revue complète) et la ligne
    `llm_calls` de l'appel.
    """
    eid = entity_id(work.id, decision.entity.canonical_form)
    policy = normalize_policy(work.translation_policy)
    judge_prompt = _judge_system_prompt(
        work.source_language, work.target_language, policy
    )
    payload = _decisions_payload(work.id, [decision])
    chunk_issues = [
        issue
        for issue in composite_issues
        if issue.entity_long == eid or issue.entity_short == eid
    ]
    sections = [
        "Collisions détectées : "
        + json.dumps(
            [{"forme_cible": c.target_form, "entites": c.entity_ids} for c in collisions],
            ensure_ascii=False,
        )
    ]
    if chunk_issues:
        sections.append(
            "Incohérences d'entités composées détectées : "
            + json.dumps(composition.issues_payload(chunk_issues), ensure_ascii=False)
        )
    user = (
        "\n".join(sections)
        + "\n"
        + f"Décisions à relire :\n{json.dumps(payload, ensure_ascii=False)}"
    )
    key = idempotency_key(
        "review-judge",
        work.id,
        f"b0.{_decisions_digest(work.id, [decision])}.{_collisions_digest(collisions)}."
        f"{_composite_digest(chunk_issues)}",
        prompt_version,
        model,
        name_policy_fingerprint(policy),
    )
    plan = CallPlan(
        role=role,
        messages=[
            {"role": "system", "content": judge_prompt},
            {"role": "user", "content": user},
        ],
        key=key,
    )
    async with unit_session(session_factory, session) as s:
        result, call = await gateway.complete_resilient(
            session=s,
            plan=plan,
            schema=ReviewResult,
            prompt_version=prompt_version,
            replays=[thinking_replay(plan)],
        )
        await s.commit()
    verdict = next(
        (v for v in result.verdicts if v.entity_id == eid),
        ReviewVerdict(entity_id=eid, agree=True),
    )
    return verdict, call


async def review_decision(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    decision: NomenclatureDecision,
    *,
    all_decisions: list[NomenclatureDecision] | None = None,
    prompt_version: str,
    reviewer_model: str,
    council_model: str | None = None,
    reviewer_role: str = "judge",
    confidence_threshold: float | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> DecisionReview:
    """Relecture **rapport seul** d'une décision modifiée (aperçu webui, D-N8).

    Même relecteur et même routage par risque que `review_decisions`, mais :
    - aucune correction n'est persistée (jamais `persist_corrections`) : une
      édition humaine n'est pas re-décidée par la machine ;
    - `all_decisions` porte **toute** la table des formes cibles courantes de la
      bible : la collision est détectée contre la bible entière, pas seulement
      contre la décision transmise (la revue ciblée du re-nommage ne voit que
      son lot) ;
    - le verdict borné inclut la décision du conseil quand il est saisi.
    """
    eid = entity_id(work.id, decision.entity.canonical_form)
    # Table complète de la bible, la décision relue remplaçant sa version
    # courante (une collision avec elle-même n'existe pas).
    targets = [
        d
        for d in (all_decisions or [])
        if entity_id(work.id, d.entity.canonical_form) != eid
    ]
    targets.append(decision)
    by_eid = {entity_id(work.id, d.entity.canonical_form): d for d in targets}
    collisions = detect_collisions(work.id, targets)
    links = composition.find_composites(
        _bible_aliases(by_eid), source_language=work.source_language
    )
    issues = composition.check_composite_consistency(
        links,
        {key: d.target_form for key, d in by_eid.items()},
        target_language=work.target_language,
    )
    collision_eids = {x for collision in collisions for x in collision.entity_ids}
    composite_eids = {issue.entity_long for issue in issues}

    verdict, call = await _review_single(
        gateway,
        session,
        work,
        decision,
        collisions,
        issues,
        prompt_version,
        reviewer_model,
        role=reviewer_role,
        session_factory=session_factory,
    )

    threshold = _resolved_threshold(confidence_threshold)
    policy = normalize_policy(work.translation_policy)
    reasons = _council_reasons(
        verdict,
        decision,
        in_collision=eid in collision_eids,
        threshold=threshold,
        in_composite=eid in composite_eids,
        policy=policy,
    )
    council_target: str | None = None
    council_justification: str | None = None
    if reasons and council_model is not None:
        arbitration = Arbitration(
            verdict,
            decision,
            reasons,
            _collision_with_forms(collisions, by_eid).get(eid, []),
            _composite_with_forms(issues, by_eid).get(eid, []),
        )
        async with unit_session(session_factory, session) as s:
            council = await _council_batch(
                gateway, s, work, [arbitration], prompt_version, council_model
            )
            await s.commit()
        decided = council.get(eid)
        if decided is not None and decided.target_form.strip():
            council_target = decided.target_form.strip()
            council_justification = decided.justification

    return DecisionReview(
        entity_id=eid,
        agree=verdict.agree,
        proposed_target_form=verdict.proposed_target_form,
        reason=verdict.reason,
        confirm_keep=verdict.confirm_keep,
        council_target_form=council_target,
        council_justification=council_justification,
        reviewer_model=reviewer_model,
        llm_call_id=call.id,
    )


async def persist_corrections(
    session: AsyncSession, work: Work, corrections: list[Correction]
) -> None:
    """Persiste les corrections en nouvelles versions (append-only, idempotent).

    Une correction `council` doit porter une stratégie et une confiance
    (invariant 2) : la validation échoue avant toute écriture plutôt que de
    persister une décision non tracée (les 60 lignes w002 à stratégie nulle
    venaient d'ici). `valid_from_chapter` est hérité de l'entité quand le point
    routé n'en portait pas (verdict hors périmètre transmis).
    """
    # Tout valider avant la première écriture : une correction invalide ne doit
    # jamais laisser un lot partiellement ajouté à la session.
    for c in corrections:
        _validate_correction(c)
    for c in corrections:
        existing = (
            (
                await session.execute(
                    select(TermDecision).where(
                        TermDecision.entity_id == c.entity_id,
                        TermDecision.auteur == c.auteur,
                        TermDecision.target_form == c.target_form,
                    )
                )
            )
            .scalars()
            .all()
        )
        if existing:
            continue
        max_version = (
            await session.execute(
                select(func.max(TermDecision.version)).where(TermDecision.entity_id == c.entity_id)
            )
        ).scalar_one()
        valid_from = c.valid_from_chapter
        if valid_from is None:
            valid_from = (
                await session.execute(
                    select(Entity.first_chapter).where(Entity.id == c.entity_id)
                )
            ).scalar_one_or_none()
        session.add(
            TermDecision(
                entity_id=c.entity_id,
                target_form=c.target_form,
                strategie=c.strategie,
                justification=c.justification,
                valid_from_chapter=valid_from,
                valid_to_chapter=c.valid_to_chapter,
                version=(max_version or 0) + 1,
                auteur=c.auteur,
                confidence=c.confidence,
                origin_work_id=c.origin_work_id,
                origin_ref_id=c.origin_ref_id,
            )
        )
    await session.flush()


def _validate_correction(c: Correction) -> None:
    """Refuse une décision du conseil sans stratégie ni confiance.

    Le schéma du conseil exige déjà ces champs ; cette barrière protège aussi
    les appels directs à `persist_corrections` (reprise, scripts) et empêche
    toute décision `council` non tracée d'entrer en base (invariant 2).
    """
    if c.auteur != "council":
        return
    strategie = (c.strategie or "").strip()
    confidence = c.confidence
    if not strategie or confidence is None or not (0.0 <= confidence <= 1.0):
        raise ValueError(
            "décision council sans stratégie ni confiance : "
            f"entity_id={c.entity_id!r}, strategie={c.strategie!r}, "
            f"confidence={c.confidence!r}"
        )
