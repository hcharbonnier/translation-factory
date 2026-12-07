"""Résumés hiérarchiques : chapitre → arc → œuvre (map-reduce, invariant 3).

Les résumés de chapitre (produits par le map) sont réduits en résumés d'arc puis
en résumé d'œuvre. Alimentent le bloc ARC du contexte (`scope="arc"`,
`ref_id = {work_id}.a{index:02d}`), l'audit d'invalidation et la future webui.

Idempotent : la clé d'idempotence dépend des **réfs + versions** des entrées
(invariant 1) — changer un résumé de chapitre re-déclenche la réduction de son
arc. Append-only : un texte inchangé ne crée pas de version.

**Sortie bornée.** Un pliage *condense* : la sortie est plafonnée
(`MAX_SUMMARY_CHARS`) et le plafond est demandé dans le prompt. Mesuré sur
l'œuvre w009 (500 chapitres, 21/10) : sans plafond, le modèle reproduit au lieu
de condenser (15 710 à 19 593 caractères pour un résumé d'arc de 80 chapitres)
et le pliage final d'un arc part en boucle de génération jusqu'à la troncature
(16 384 tokens, sortie perdue, pré-passe en échec). Un résumé hors budget est
donc **repris par une réparation** (demande resserrée, clé d'idempotence
propre) puis, en dernier recours, **borné mécaniquement** — jamais laissé tel
quel, jamais fatal pour le run.

**Couverture et ancrage.** Deux défauts sont contrôlés :

- *couverture* : le texte d'un chapitre est **tous ses segments, dernier
  inclus** (`chapter_source_text`). Un résumé de chapitre qui ignore le dernier
  segment (relance ou révélation finale) est signalé (`chapter_summary_issues`) ;
- *ancrage* : un résumé ne doit pas forger de nom propre absent des textes dont
  il dérive. Le pliage teste chaque label du résumé contre ses entrées
  (`invented_labels`) et, sur violation, le **régénère** par une réparation
  dédiée ; une violation persistante est signalée (`FoldOutcome.unanchored`)
  sans jamais être fatale (invariant 9). Les résumés restent dans la langue
  source (spec `prompts/{version}/extract.md`) : aucune traduction ici.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile, truncate_head
from factory.llm.client import CallPlan, LlmGateway, LlmTruncatedError, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Arc, Chapter, Segment, Work
from factory.models.prepass import SummaryFold

# Taille d'un lot de réduction (map-reduce hiérarchique au-delà).
CHUNK = 20

#: Plafond de sortie d'un pliage (caractères).
#:
#: Un résumé de synthèse condense 20 résumés de chapitre (≈ 600 caractères
#: chacun) ou 4 résumés d'arc : il tient largement en dessous. Au-delà, le
#: modèle n'a plus condensé — il a reproduit (invariant 4 : la sortie
#: structurée doit être *fiable*, pas bavarde). La coupe de sécurité finale est
#: faite sur une fin de phrase (jamais au milieu d'un mot).
MAX_SUMMARY_CHARS = 6000

#: Version du prompt de pliage (dédiée).
#:
#: Le prompt de pliage est construit dans le code, pas dans `prompts/<version>/` :
#: sans version propre, un changement de texte ne changerait pas la clé
#: d'idempotence et le cache servirait un résumé produit par un autre prompt
#: (invariant 6). La version globale (`prompts_version`) reste dans la clé : elle
#: versionne le reste de la pré-passe.
#:
#: v3 : consigne de couverture (dernier événement fourni inclus) et d'ancrage
#: (aucun nom propre absent des résumés fournis) — les sorties antérieures ne
#: doivent pas être resservies.
FOLD_PROMPT_VERSION = "v3"

# Palier de progression d'un pliage : libellé de l'appel de pliage terminé.
FoldProgressFn = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class FoldOutcome:
    """Bilan d'une phase de pliage : unités produites et résumés bornés.

    `degraded` > 0 : des résumés ont dépassé le budget de sortie et ont été
    bornés mécaniquement après une réparation restée insuffisante — le contenu
    est utilisable mais amputé (invariant 9 : la dégradation est visible).
    `dropped_chars` cumule les caractères amputés par cette borne (A-8) :
    le repli mécanique est mesuré, pas seulement signalé.
    `unanchored` > 0 : des résumés contenaient encore, après réparation, un
    nom propre absent de leurs entrées — signalés, jamais fatals.
    `chapter_issues` > 0 : des résumés de chapitre stockés ont été signalés par
    l'audit de couverture/ancrage (dernier segment manquant ou label inventé).
    """

    units: int
    degraded: int = 0
    dropped_chars: int = 0
    unanchored: int = 0
    chapter_issues: int = 0
    summary: str | None = None


#: Label CJK : suite de deux idéogrammes ou plus (nom propre ou terme forgé).
_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_LABEL = re.compile(rf"[{_CJK}]{{2,}}")

#: Label CJK délimité (non adjacent à d'autres idéogrammes) : forme courte
#: exploitable comme nom propre. Les noms noyés dans une phrase continue ne
#: peuvent pas être isolés sans lexique : ils sont couverts par le guillemetage.
_CJK_DELIMITED_LABEL = re.compile(rf"(?<![{_CJK}])[{_CJK}]{{2,4}}(?![{_CJK}])")

#: Contenu entre guillemets (droit, typographique, CJK) : label cité.
_QUOTED_LABEL = re.compile(r"[「『“\"]([^」』”\"\n]{1,40})[」』”\"]")

#: Label latin : mot capitalisé de deux lettres ou plus (nom propre probable).
_LATIN_LABEL = re.compile(r"(?<![A-Za-zÀ-ÖØ-Þà-öø-ÿ'’-])[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-Þà-öø-ÿ'’-]+")

#: Séparateurs ignorés pour comparer un nom latin à ses variantes d'écriture
#: (« Li-Yao » / « Li Yao » / « LiYao » ; « O'Brien » / « OBrien »).
_LATIN_SEPARATORS = re.compile(r"[\s'’\-]")

#: Fin de phrase : une majuscule en tête de phrase n'est pas un signal de nom.
_SENTENCE_END = ".!?…。！？"


@dataclass(frozen=True)
class SummaryIssues:
    """Anomalies déterministes d'un résumé de chapitre (couverture + ancrage).

    `invented` : labels du résumé absents verbatim du chapitre source.
    `missing_last_segment` : le dernier segment du chapitre n'a laissé aucune
    trace dans le résumé (relance ou révélation finale omise).
    """

    ref_id: str
    invented: tuple[str, ...] = ()
    missing_last_segment: bool = False

    @property
    def has_issues(self) -> bool:
        return bool(self.invented) or self.missing_last_segment


def _is_cjk(label: str) -> bool:
    return _CJK_LABEL.fullmatch(label) is not None


def _label_candidates(text: str) -> list[str]:
    """Candidats « nom propre » d'un texte, sans dépendre de la langue cible.

    Trois familles, volontairement conservatrices (un faux label déclencherait
    une réparation inutile) : contenu guillemeté, runs CJK courts délimités, et
    mots latins capitalisés hors tête de phrase (la majuscule y est grammaticale).
    Un nom CJK noyé dans une phrase continue reste indétectable sans lexique :
    la spec du prompt d'extraction exige déjà qu'aucun label ne soit forgé.
    """
    candidates = [match.group(1).strip() for match in _QUOTED_LABEL.finditer(text)]
    candidates.extend(_CJK_DELIMITED_LABEL.findall(text))
    for match in _LATIN_LABEL.finditer(text):
        prefix = text[: match.start()].rstrip()
        if not prefix or prefix[-1] in _SENTENCE_END:
            continue
        candidates.append(match.group(0))
    return [candidate for candidate in candidates if candidate]


def invented_labels(text: str, reference: str) -> list[str]:
    """Labels de `text` absents de `reference` (ancrage strict, verbatim).

    CJK : présence exacte de la sous-chaîne. Latin : comparaison insensible à la
    casse et aux séparateurs (`_LATIN_SEPARATORS`), pour ne pas signaler une
    variante d'écriture d'un nom réellement présent. Retour trié du plus long au
    plus court (un label composé prime sur ses fragments), dédupliqué.
    """
    labels: dict[str, str] = {}
    normalized_reference = _LATIN_SEPARATORS.sub("", reference.casefold())
    for label in _label_candidates(text):
        found = (
            label in reference
            if _is_cjk(label)
            else _LATIN_SEPARATORS.sub("", label.casefold()) in normalized_reference
        )
        if not found:
            labels.setdefault(label, label)
    return sorted(labels, key=lambda item: (-len(item), item))


def _coverage_tokens(text: str) -> set[str]:
    """Jetons distinctifs d'un segment pour juger sa couverture par un résumé.

    Trigrammes CJK et mots latins de quatre lettres et plus : assez spécifiques
    pour qu'une simple reprise d'un mot creux ne suffise pas, assez larges pour
    qu'une reformulation légitime d'un segment couvert ne soit pas signalée.
    """
    tokens: set[str] = set()
    for run in _CJK_LABEL.findall(text):
        tokens.update(run[index : index + 3] for index in range(len(run) - 2))
    tokens.update(re.findall(r"[A-Za-zÀ-ÖØ-Þà-öø-ÿ]{4,}", text))
    return tokens


def chapter_segments(chapter: Chapter) -> list[Segment]:
    """Segments du chapitre dans leur ordre d'index (titre inclus, dernier inclus)."""
    return sorted(chapter.segments, key=lambda segment: segment.index)


def chapter_source_text(chapter: Chapter) -> str:
    """Texte complet d'un chapitre : **tous** ses segments, dernier inclus.

    Fenêtre d'entrée unique des contrôles de couverture. Toute sélection
    partielle (`[:-1]`, borne de boucle exclusive) omettrait le dernier segment —
    précisément le cas du chapitre 20 de w002, dont la relance finale avait
    disparu du résumé.
    """
    return "\n".join(segment.source_text for segment in chapter_segments(chapter))


def _missing_last_segment(chapter: Chapter, summary: str) -> bool:
    """Vrai si le dernier segment porte des jetons distinctifs tous absents.

    Un dernier segment sans jeton distinctif (ponctuation, onomatopée seule) ne
    permet pas de conclure : il n'est pas signalé.
    """
    segments = chapter_segments(chapter)
    if not segments:
        return False
    tokens = _coverage_tokens(segments[-1].source_text)
    if not tokens:
        return False
    return not any(token in summary for token in tokens)


def chapter_summary_issues(
    work_id: str, chapter: Chapter, summary: str
) -> SummaryIssues | None:
    """Anomalies d'un résumé de chapitre face à son texte source complet.

    `None` si le résumé est ancré et couvre le dernier segment.
    """
    ref_id = f"{work_id}.c{chapter.index:04d}"
    invented = tuple(invented_labels(summary, chapter_source_text(chapter)))
    missing = _missing_last_segment(chapter, summary)
    if not invented and not missing:
        return None
    return SummaryIssues(ref_id=ref_id, invented=invented, missing_last_segment=missing)


async def audit_chapter_summaries(
    session: AsyncSession, work: Work
) -> list[SummaryIssues]:
    """Audit déterministe des résumés de chapitre stockés (aucun appel LLM).

    Vérifie chaque résumé contre le texte **complet** de son chapitre : labels
    inventés et couverture du dernier segment. Retourne les anomalies triées par
    `ref_id` ; un chapitre sans résumé n'est pas signalé ici (absence déjà
    visible dans les entrées de pliage).
    """
    entries = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: text for ref, _version, text in entries}
    issues: list[SummaryIssues] = []
    for chapter in sorted(work.chapters, key=lambda item: item.index):
        summary = by_ref.get(f"{work.id}.c{chapter.index:04d}")
        if summary is None:
            continue
        issue = chapter_summary_issues(work.id, chapter, summary)
        if issue is not None:
            issues.append(issue)
    return issues



def fold_call_count(entry_count: int) -> int:
    """Nombre d'appels LLM d'un pliage : lots de `CHUNK`, pliage final inclus.

    Déterministe depuis le compte d'entrées : sert à établir l'échelle de
    progression (`summary_fold_plan`) sans lancer les appels.
    """
    calls = 0
    remaining = entry_count
    while remaining > CHUNK:
        remaining = (remaining + CHUNK - 1) // CHUNK
        calls += remaining
    return calls + 1


def arc_ref_id(work_id: str, arc_index: int) -> str:
    """Réf canonique d'un résumé d'arc (attendue par contexte et audit)."""
    return f"{work_id}.a{arc_index:02d}"


def work_ref_id(work_id: str) -> str:
    return work_id


def build_fold_messages(
    label: str,
    entries: list[tuple[str, str]],
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    budget_chars: int = MAX_SUMMARY_CHARS,
    correction: str | None = None,
) -> list[dict[str, str]]:
    """Messages de réduction : `{(ref_id, texte)}` → résumé condensé.

    Prompt neutre en langue : les noms de langues viennent des profils, la
    réponse est demandée dans la langue des résumés fournis (toute paire).

    Le **budget de sortie** est annoncé : sans plafond, le modèle reproduit les
    résumés au lieu de les condenser (mesuré : 15 710 à 19 593 caractères pour un
    arc de 80 chapitres, w009). `correction` porte la reprise après un résumé
    hors budget (« ton résumé faisait N caractères ») ou après un label inventé.

    Deux gardes sont demandées explicitement : la synthèse couvre **toute** la
    portion fournie, dernier événement inclus ; elle n'emploie aucun nom propre
    absent des résumés fournis (ancrage vérifié ensuite dans le code).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"Tu rédiges un résumé de synthèse pour un pipeline de traduction d'une œuvre "
        f"en {src} vers {tgt}. À partir des résumés fournis ({label}), produis un résumé "
        "condensé qui conserve les faits marquants, l'évolution des personnages et l'état "
        "du récit à la fin de la partie couverte. Couvre toute la portion fournie, "
        "y compris le dernier événement : une relance ou une révélation finale n'est "
        "jamais omise. N'invente rien et n'emploie aucun nom propre absent des résumés "
        "fournis : reprends les formes exactes. Condense : ne réécris "
        "pas les événements un par un, ne reprends pas les détails secondaires. "
        f"Le résumé ne doit pas dépasser {budget_chars} caractères. "
        "Réponds dans la même langue que les résumés fournis, UNIQUEMENT en JSON "
        "conforme au schéma."
    )
    parts = [f"- [{ref}] {text}" for ref, text in entries]
    if correction:
        parts.insert(0, correction)
    user = "\n".join(parts)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def bound_summary(text: str, limit: int = MAX_SUMMARY_CHARS) -> tuple[str, int]:
    """Borne un résumé hors budget **par la tête** (D-7). `(texte, retiré)`.

    Garde-fou de **dernier recours** : la fin du résumé (qui mène au point
    d'entrée de l'arc suivant) est conservée, le début cède — jamais la fin de
    l'arc — la tête étant recalée sur une fin de phrase (jamais au milieu d'un
    mot). Le nombre de caractères retirés est renvoyé et compté dans le bilan
    de la phase (`FoldOutcome.dropped_chars`) : un résumé amputé est une
    dégradation **visible** (A-8, invariant 9), pas un résumé comme par le
    pipeline. Implémentation partagée avec la troncature du préfixe stable
    (`languages.truncate_head`).
    """
    return truncate_head(text, limit)


def _inputs_digest(entries: list[tuple[str, int, str]]) -> str:
    """Empreinte des entrées sur réfs + versions (jamais de texte brut, invariant 1)."""
    joined = "|".join(f"{ref}@{version}" for ref, version, _text in sorted(entries))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


async def _latest_summaries(
    session: AsyncSession, work_id: str, scope: str
) -> list[tuple[str, int, str]]:
    """Dernière version de chaque résumé `(ref_id, version, texte)` d'un scope."""
    rows = (
        (
            await session.execute(
                select(Summary).where(Summary.work_id == work_id, Summary.scope == scope)
            )
        )
        .scalars()
        .all()
    )
    latest: dict[str, Summary] = {}
    for row in rows:
        cur = latest.get(row.ref_id)
        if cur is None or row.version > cur.version:
            latest[row.ref_id] = row
    return [(ref, row.version, row.text) for ref, row in sorted(latest.items())]


async def store_summary(
    session: AsyncSession, work_id: str, scope: str, ref_id: str, text: str
) -> None:
    """Append-only : nouvelle version si le texte change (idempotent sinon)."""
    if not text:
        return
    rows = (
        (
            await session.execute(
                select(Summary).where(
                    Summary.work_id == work_id, Summary.scope == scope, Summary.ref_id == ref_id
                )
                .order_by(Summary.version.desc())
            )
        )
        .scalars()
        .all()
    )
    latest = rows[0] if rows else None
    if latest is not None and latest.text == text:
        return
    version = (latest.version if latest is not None else 0) + 1
    session.add(
        Summary(work_id=work_id, scope=scope, ref_id=ref_id, text=text, version=version)
    )
    await session.flush()


def _anchor_correction(labels: list[str]) -> str:
    """Correction de réparation : noms propres absents des résumés fournis."""
    shown = " », « ".join(labels[:10])
    more = "" if len(labels) <= 10 else f" (+{len(labels) - 10} autres)"
    return (
        "Ta réponse précédente contenait des noms propres absents des résumés "
        f"fournis : « {shown} »{more}. N'emploie aucun nom propre qui ne figure "
        "pas littéralement dans les résumés fournis ; reprends les formes exactes."
    )


async def _fold_call(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    label: str,
    entries: list[tuple[str, str]],
    *,
    prompt_version: str,
    key: str,
    role: str,
    thinking: bool | None = None,
) -> tuple[str, bool, int, bool]:
    """Un pliage : résumés → résumé condensé.

    Retourne `(texte, dégradé, caractères retirés, non ancré)`.

    Le pliage est **borné**, **réparé** et **ancré** :

    1. appel nominal (budget et ancrage annoncés dans le prompt) ;
    2. si la sortie est tronquée (`LlmTruncatedError`), hors budget, ou contient
       un nom propre absent des entrées, **réparation** : c'est un *appel
       différent*, il porte donc **sa propre clé d'idempotence** (invariant 6) ;
    3. en dernier recours, le résumé est **borné mécaniquement** (`bound_summary`) :
       le pliage reste complet, le résumé est amputé — la dégradation est
       signalée (`degraded=True`) et comptée dans le bilan de la phase ;
    4. un label inventé qui résiste à la réparation est **signalé**
       (`unanchored=True`) sans être fatal : le résumé reste utilisable.

    Une troncature qui résiste à la réparation remonte : on ne fabrique pas de
    résumé à partir d'une sortie incomplète (invariant 4).

    Contrat de session : `session` est dediee a ce pliage (aucune ecriture
    etrangere en attente) ; le commit avant la reparation est volontaire et
    preserve le cache d'idempotence (le nominal commite est reutilise).
    """
    reference = "\n".join(text for _ref, text in entries)
    nominal = CallPlan(
        role=role,
        messages=build_fold_messages(
            label, entries, work.source_language, work.target_language
        ),
        key=key,
        thinking=thinking,
    )
    # Réparation budget : budget resserré + mention de l'échec. Appelée en repli
    # d'une troncature, puis explicitement si la sortie nominale dépasse le budget.
    repair = CallPlan(
        role=role,
        messages=build_fold_messages(
            label,
            entries,
            work.source_language,
            work.target_language,
            budget_chars=MAX_SUMMARY_CHARS // 2,
            correction=(
                "Ta réponse précédente était inutilisable (tronquée ou trop longue) : "
                f"produis un résumé de moins de {MAX_SUMMARY_CHARS} caractères, en gardant "
                "l'essentiel."
            ),
        ),
        key=idempotency_key(key, "repair"),
        thinking=thinking,
    )
    decision, _call = await gateway.complete_resilient(
        session=session,
        plan=nominal,
        schema=SummaryFold,
        prompt_version=prompt_version,
        replays=[repair],
    )
    summary = decision.summary
    over_budget = len(summary) > MAX_SUMMARY_CHARS
    invented = invented_labels(summary, reference) if reference else []
    if not over_budget and not invented:
        return summary, False, 0, False

    # Réparation (budget ou ancrage) : appel distinct, clé distincte.
    #
    # Commit **avant** l'appel de réparation : le résumé nominal a déjà journalisé
    # sa ligne `llm_calls` (flush). Garder cette transaction ouverte pendant le
    # second appel HTTP tiendrait le verrou d'écriture SQLite (les autres
    # écrivains attendent puis échouent en `database is locked`). Le nominal est
    # un appel valide et mis en cache : le committer ne perd rien, la reprise le
    # réutilise et ne rejoue que la réparation (invariant 6).
    await session.commit()
    if over_budget:
        plan = repair
        decision, _call = await gateway.complete_resilient(
            session=session,
            plan=plan,
            schema=SummaryFold,
            prompt_version=prompt_version,
        )
    else:
        plan = CallPlan(
            role=role,
            messages=build_fold_messages(
                label,
                entries,
                work.source_language,
                work.target_language,
                correction=_anchor_correction(invented),
            ),
            key=idempotency_key(key, "anchor"),
            thinking=thinking,
        )
        try:
            decision, _call = await gateway.complete_resilient(
                session=session,
                plan=plan,
                schema=SummaryFold,
                prompt_version=prompt_version,
            )
        except LlmTruncatedError:
            # Le nominal est utilisable (dans le budget) : une réparation
            # d'ancrage tronquée ne doit pas faire échouer le pliage. On garde
            # le nominal et on signale le label non ancré (invariant 9).
            return summary, False, 0, True
    summary = decision.summary
    over_budget = len(summary) > MAX_SUMMARY_CHARS
    invented = invented_labels(summary, reference) if reference else []
    if not over_budget and not invented:
        return summary, False, 0, False
    if over_budget:
        bounded, dropped = bound_summary(summary)
        return bounded, True, dropped, bool(invented)
    return summary, False, 0, True


async def _fold(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    label: str,
    entries: list[tuple[str, int, str]],
    *,
    prompt_version: str,
    model: str,
    key_tag: str,
    role: str = "analyst",
    thinking: bool | None = None,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = 1,
) -> tuple[str, int, int, int]:
    """Réduction d'une liste de résumés (map-reduce par lots de `CHUNK`).

    La clé du pliage final est chaînée sur l'empreinte des **entrées réelles**
    (`root_digest`) — les refs intermédiaires étant synthétiques (`s{i}@1`), un
    pliage multi-niveaux dont la clé n'en dépendrait pas rejouerait un résumé
    périmé après changement d'une entrée (trou invariant 6).

    Les lots d'un même niveau sont indépendants : ils tournent en parallèle
    (`concurrency`, session DB par lot) ; les niveaux restent séquentiels (un
    niveau pliage le précédent). Retourne `(résumé, résumés bornés, caractères
    retirés, résumés non ancrés)`.
    """
    planned = fold_call_count(len(entries))
    done = 0
    degraded = 0
    dropped_chars = 0
    unanchored = 0

    async def _tick() -> None:
        nonlocal done
        done += 1
        if progress is not None:
            await progress(f"{label} — pliage {done}/{planned}")

    root_digest = _inputs_digest(entries)
    current = list(entries)
    step = 0
    while len(current) > CHUNK:
        indexed_chunks = [
            (step, i // CHUNK, current[i : i + CHUNK]) for i in range(0, len(current), CHUNK)
        ]

        async def _one(
            indexed: tuple[int, int, list[tuple[str, int, str]]],
        ) -> tuple[str, int, str, bool, int, bool]:
            step_idx, i, chunk = indexed
            digest = _inputs_digest(chunk)
            key = idempotency_key(
                "prepass-fold", work.id, f"{key_tag}.s{step_idx}.{i}", digest,
                FOLD_PROMPT_VERSION, prompt_version, model,
            )
            async with unit_session(session_factory, session) as s:
                summary, bounded, dropped, not_anchored = await _fold_call(
                    gateway,
                    s,
                    work,
                    label,
                    [(r, t) for r, _v, t in chunk],
                    prompt_version=prompt_version,
                    key=key,
                    role=role,
                    thinking=thinking,
                )
                # Au fil de l'eau : l'appel (et son cache idempotent) survit à un
                # arrêt — la reprise rejoue sans re-générer (invariant 6).
                await s.commit()
            await _tick()
            return (
                f"{key_tag}.s{step_idx}.{i}",
                1,
                summary,
                bounded,
                dropped,
                not_anchored,
            )

        folded = await fan_out(indexed_chunks, _one, limit=unit_limit(session_factory, concurrency))
        degraded += sum(1 for item in folded if item[3])
        dropped_chars += sum(item[4] for item in folded)
        unanchored += sum(1 for item in folded if item[5])
        current = [
            (ref, version, text)
            for ref, version, text, _bounded, _dropped, _not_anchored in folded
        ]
        step += 1
    key = idempotency_key(
        "prepass-fold", work.id, key_tag, root_digest, FOLD_PROMPT_VERSION, prompt_version, model
    )
    summary, bounded, dropped, not_anchored = await _fold_call(
        gateway,
        session,
        work,
        label,
        [(r, t) for r, _v, t in current],
        prompt_version=prompt_version,
        key=key,
        role=role,
        thinking=thinking,
    )
    await session.commit()
    await _tick()
    return (
        summary,
        degraded + (1 if bounded else 0),
        dropped_chars + dropped,
        unanchored + (1 if not_anchored else 0),
    )


def _arc_entries(
    work: Work, arc: Arc, by_ref: dict[str, tuple[int, str]]
) -> list[tuple[str, int, str]]:
    """Entrées de pliage d'un arc : résumés de chapitre disponibles, par chapitre."""
    entries: list[tuple[str, int, str]] = []
    for chapter in work.chapters:
        if not (arc.chapter_start <= chapter.index <= arc.chapter_end):
            continue
        ref = f"{work.id}.c{chapter.index:04d}"
        if ref in by_ref:
            version, text = by_ref[ref]
            entries.append((ref, version, text))
    return entries


async def summary_fold_plan(session: AsyncSession, work: Work) -> int:
    """Nombre d'appels de pliage prévus (arcs + œuvre) : échelle de progression.

    Reproduit la sélection de `build_arc_summaries`/`build_work_summary` pour
    que les paliers annoncés (`progress`) soient exactement ceux émis.
    """
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    total = 0
    arc_units = 0
    for arc in work.arcs:
        entries = _arc_entries(work, arc, by_ref)
        if not entries:
            continue
        arc_units += 1
        total += fold_call_count(len(entries))
    if arc_units:
        return total + fold_call_count(arc_units)
    if chapters:
        return fold_call_count(len(chapters))
    return 0


async def build_arc_summaries(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    role: str = "analyst",
    thinking: bool | None = None,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> FoldOutcome:
    """Résumé d'arc par arc (réduction des résumés de chapitre). Bilan de la phase.

    Les arcs sont indépendants (chacun plie ses propres résumés de chapitre) :
    ils tournent en parallèle, session DB par arc. Budget de sessions : au plus
    ≈ `concurrency + arcs_actifs` pour une concurrence positive (lots de pliage
    parallèles seulement si peu d'arcs — `concurrency` réparti entre les deux
    niveaux) ; `concurrency = 0` (illimité) n'a pas de borne de phase et suit le
    nombre d'items. Borne à connaître pour dimensionner le pool
    (`db.engine.make_engine`).
    """
    chapters = await _latest_summaries(session, work.id, "chapter")
    by_ref = {ref: (version, text) for ref, version, text in chapters}
    # Audit déterministe des résumés de chapitre (couverture du dernier segment
    # et ancrage des labels) : signalé au bilan, sans re-génération ici — leur
    # production appartient au map, dont le prompt est corrigé séparément.
    chapter_issues = len(await audit_chapter_summaries(session, work))
    active: list[tuple[Arc, list[tuple[str, int, str]]]] = []
    for arc in work.arcs:
        entries = _arc_entries(work, arc, by_ref)
        if entries:
            active.append((arc, entries))
    limit = unit_limit(session_factory, concurrency)
    # 0 = illimité (avec fabrique de session) : les lots de pliage le restent.
    chunk_parallelism = (
        0 if limit <= 0 else max(1, limit // min(limit, max(1, len(active))))
    )

    async def _one(item: tuple[Arc, list[tuple[str, int, str]]]) -> tuple[int, int, int, int]:
        arc, entries = item
        label = f"l'arc {arc.name or arc.index}, chapitres {arc.chapter_start}-{arc.chapter_end}"
        async with unit_session(session_factory, session) as s:
            summary, degraded, dropped, unanchored = await _fold(
                gateway,
                s,
                work,
                label,
                entries,
                prompt_version=prompt_version,
                model=model,
                key_tag=arc_ref_id(work.id, arc.index),
                role=role,
                thinking=thinking,
                progress=progress,
                session_factory=session_factory if chunk_parallelism != 1 else None,
                concurrency=chunk_parallelism,
            )
            await store_summary(s, work.id, "arc", arc_ref_id(work.id, arc.index), summary)
            await s.commit()
        return 1, degraded, dropped, unanchored

    counts = await fan_out(active, _one, limit=limit)
    return FoldOutcome(
        units=sum(unit for unit, _degraded, _dropped, _unanchored in counts),
        degraded=sum(degraded for _unit, degraded, _dropped, _unanchored in counts),
        dropped_chars=sum(dropped for _unit, _degraded, dropped, _unanchored in counts),
        unanchored=sum(unanchored for _unit, _degraded, _dropped, unanchored in counts),
        chapter_issues=chapter_issues,
    )


async def build_work_summary(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    *,
    prompt_version: str,
    model: str,
    role: str = "analyst",
    thinking: bool | None = None,
    progress: FoldProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> FoldOutcome:
    """Résumé d'œuvre : réduction des résumés d'arc (ou de chapitre sans arc)."""
    entries = await _latest_summaries(session, work.id, "arc")
    label = "l'œuvre entière, par arcs"
    if not entries:
        entries = await _latest_summaries(session, work.id, "chapter")
        label = "l'œuvre entière, par chapitres"
    if not entries:
        return FoldOutcome(units=0)
    summary, degraded, dropped, unanchored = await _fold(
        gateway,
        session,
        work,
        label,
        entries,
        prompt_version=prompt_version,
        model=model,
        key_tag=work_ref_id(work.id),
        role=role,
        thinking=thinking,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    await store_summary(session, work.id, "work", work_ref_id(work.id), summary)
    await session.commit()
    return FoldOutcome(
        units=1,
        degraded=degraded,
        dropped_chars=dropped,
        unanchored=unanchored,
        summary=summary,
    )
