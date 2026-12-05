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
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile, truncate_head
from factory.llm.client import CallPlan, LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Arc, Work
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
FOLD_PROMPT_VERSION = "v2"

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
    """

    units: int
    degraded: int = 0
    dropped_chars: int = 0
    summary: str | None = None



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
    hors budget (« ton résumé faisait N caractères »).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    system = (
        f"Tu rédiges un résumé de synthèse pour un pipeline de traduction d'une œuvre "
        f"en {src} vers {tgt}. À partir des résumés fournis ({label}), produis un résumé "
        "condensé qui conserve les faits marquants, l'évolution des personnages et l'état "
        "du récit à la fin de la partie couverte. N'invente rien. Condense : ne réécris "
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
) -> tuple[str, bool, int]:
    """Un pliage : résumés → résumé condensé. `(texte, dégradé, caractères retirés)`.

    Le pliage est **borné** et **réparé** :

    1. appel nominal (budget annoncé dans le prompt) ;
    2. si la sortie est tronquée (`LlmTruncatedError`) ou hors budget, **réparation** :
       même demande, budget resserré et mention de l'échec — c'est un *appel
       différent*, il porte donc **sa propre clé d'idempotence** (invariant 6) ;
    3. en dernier recours, le résumé est **borné mécaniquement** (`bound_summary`) :
       le pliage reste complet, le résumé est amputé — la dégradation est
       signalée (`degraded=True`) et comptée dans le bilan de la phase.

    Une troncature qui résiste à la réparation remonte : on ne fabrique pas de
    résumé à partir d'une sortie incomplète (invariant 4).

    Contrat de session : `session` est dediee a ce pliage (aucune ecriture
    etrangere en attente) ; le commit avant la reparation est volontaire et
    preserve le cache d'idempotence (le nominal commite est reutilise).
    """
    nominal = CallPlan(
        role=role,
        messages=build_fold_messages(
            label, entries, work.source_language, work.target_language
        ),
        key=key,
        thinking=thinking,
    )
    # Réparation : budget resserré + mention de l'échec. Appelé en repli d'une
    # troncature, puis explicitement si la sortie nominale dépasse le budget.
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
    if len(summary) <= MAX_SUMMARY_CHARS:
        return summary, False, 0

    # Hors budget malgre tout : le modele a reproduit au lieu de condenser. On lui
    # redemande un resume plus court (appel distinct, cle distincte).
    #
    # Commit **avant** l'appel de reparation : le resume nominal a deja journalise
    # sa ligne `llm_calls` (flush). Garder cette transaction ouverte pendant le
    # second appel HTTP tiendrait le verrou d'ecriture SQLite (les autres
    # ecrivains attendent puis echouent en `database is locked`). Le nominal est
    # un appel valide et mis en cache : le committer ne perd rien, la reprise le
    # reutilise et ne rejoue que la reparation (invariant 6).
    await session.commit()
    decision, _call = await gateway.complete_resilient(
        session=session,
        plan=repair,
        schema=SummaryFold,
        prompt_version=prompt_version,
    )
    summary = decision.summary
    if len(summary) <= MAX_SUMMARY_CHARS:
        return summary, False, 0
    bounded, dropped = bound_summary(summary)
    return bounded, True, dropped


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
) -> tuple[str, int, int]:
    """Réduction d'une liste de résumés (map-reduce par lots de `CHUNK`).

    La clé du pliage final est chaînée sur l'empreinte des **entrées réelles**
    (`root_digest`) — les refs intermédiaires étant synthétiques (`s{i}@1`), un
    pliage multi-niveaux dont la clé n'en dépendrait pas rejouerait un résumé
    périmé après changement d'une entrée (trou invariant 6).

    Les lots d'un même niveau sont indépendants : ils tournent en parallèle
    (`concurrency`, session DB par lot) ; les niveaux restent séquentiels (un
    niveau pliage le précédent). Retourne `(résumé, résumés bornés, caractères
    retirés)`.
    """
    planned = fold_call_count(len(entries))
    done = 0
    degraded = 0
    dropped_chars = 0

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
        ) -> tuple[str, int, str, bool, int]:
            step_idx, i, chunk = indexed
            digest = _inputs_digest(chunk)
            key = idempotency_key(
                "prepass-fold", work.id, f"{key_tag}.s{step_idx}.{i}", digest,
                FOLD_PROMPT_VERSION, prompt_version, model,
            )
            async with unit_session(session_factory, session) as s:
                summary, bounded, dropped = await _fold_call(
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
            return (f"{key_tag}.s{step_idx}.{i}", 1, summary, bounded, dropped)

        folded = await fan_out(indexed_chunks, _one, limit=unit_limit(session_factory, concurrency))
        degraded += sum(1 for item in folded if item[3])
        dropped_chars += sum(item[4] for item in folded)
        current = [(ref, version, text) for ref, version, text, _bounded, _dropped in folded]
        step += 1
    key = idempotency_key(
        "prepass-fold", work.id, key_tag, root_digest, FOLD_PROMPT_VERSION, prompt_version, model
    )
    summary, bounded, dropped = await _fold_call(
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
    return summary, degraded + (1 if bounded else 0), dropped_chars + dropped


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

    async def _one(item: tuple[Arc, list[tuple[str, int, str]]]) -> tuple[int, int, int]:
        arc, entries = item
        label = f"l'arc {arc.name or arc.index}, chapitres {arc.chapter_start}-{arc.chapter_end}"
        async with unit_session(session_factory, session) as s:
            summary, degraded, dropped = await _fold(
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
        return 1, degraded, dropped

    counts = await fan_out(active, _one, limit=limit)
    return FoldOutcome(
        units=sum(unit for unit, _degraded, _dropped in counts),
        degraded=sum(degraded for _unit, degraded, _dropped in counts),
        dropped_chars=sum(dropped for _unit, _degraded, dropped in counts),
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
    summary, degraded, dropped = await _fold(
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
        units=1, degraded=degraded, dropped_chars=dropped, summary=summary
    )
