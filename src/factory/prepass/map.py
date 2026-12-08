"""Pré-passe, phase map : extraction structurée par chapitre (rôle `extractor`).

Indépendant par chapitre → parallélisé (concurrency bornée, une session par
chapitre). Le mode batch est supprimé (annexe 1e) : batch natif du SDK là où le
provider le supporte, sinon appels unitaires.
Idempotent : clé d'idempotence par (œuvre, chapitre, hash du chapitre, version de
prompt, modèle) — jamais de texte brut (invariant 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Summary
from factory.languages import get_profile, truncate_head
from factory.llm.client import CallPlan, LlmError, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import optional_semaphore
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import ChapterExtraction
from factory.models.relations import RelationKind
from factory.orchestration.errors import JobCanceled

Checkpoint = Callable[[], Awaitable[None]]
# Progression standard (W6) : `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]

EXTRACT_PROMPT_FILE = "extract.md"

#: Version du format d'entrée du map.
#:
#: `2` = chaque segment est préfixé par son identifiant (`[segment_id] texte`).
#: La version entre dans la clé d'idempotence : changer la **forme** de l'entrée
#: rejoue l'extraction (invariant 1 — les clés portent des IDs et des versions,
#: jamais du texte brut ; ici, la version du format).
MAP_INPUT_VERSION = 2

#: Version du prompt d'extraction **avec contexte de série** (lecture seule).
#:
#: Version dediee a l'extraction : `prompts/v6/extract.md`. Elle n'est utilisee
#: que lorsqu'une oeuvre declare une relation de serie dont le resume d'oeuvre
#: est disponible (read-through, jamais copie). Les oeuvres hors serie gardent
#: la version globale (`settings.prompts_version`, v5) : leur prompt et leur cle
#: d'idempotence restent identiques, aucune re-extraction gratuite (invariant 6).
#: Le prompt de **traduction** n'est pas concerne : `settings.prompts_version`
#: reste la version des autres roles.
EXTRACT_PROMPT_VERSION = "v6"

#: Budget du resume de serie injecte dans le prompt d'extraction (caracteres).
#: Parite avec `context.assembler.PRIOR_SUMMARY_CHARS` : meme troncature par la
#: tete (D-7), la fin du resume (point d'entree du tome) est conservee.
PRIOR_SUMMARY_CHARS = 2000


@dataclass(frozen=True)
class SeriesContext:
    """Resume de l'oeuvre de reference, lu a travers (jamais copie)."""

    ref_id: str
    version: int
    kind: RelationKind
    text: str


@dataclass(frozen=True)
class SeriesContextState:
    """Etat du contexte de serie d'une oeuvre au moment du map.

    `context` est renseigne quand une relation `sequel`/`same_universe` porte un
    resume d'oeuvre **non vide**. `missing_related_work_id` et `degradation`
    signalent une relation de serie sans contexte exploitable : `absent` (aucun
    resume d'oeuvre) ou `empty` (resume present mais vide/blanc). L'extraction
    continue sans contexte (degradation **visible**, jamais un echec du run).
    """

    context: SeriesContext | None = None
    missing_related_work_id: str | None = None
    degradation: Literal["absent", "empty"] | None = None


def load_extract_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Prompt système d'extraction depuis `prompts/{version}/extract.md` (None si absent).

    Le prompt est **versionné** avec le schéma : un changement de texte porte une
    nouvelle version de prompt (les clés d'idempotence portent le label de
    version, qui doit dénoter un contenu figé — même convention que pour v2).
    """
    path = Path(prompts_dir) / version / EXTRACT_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _series_context_block(series: SeriesContext | None) -> str:
    """Bloc « contexte de serie » du prompt d'extraction (lecture seule).

    Le resume est **lu a travers** depuis l'oeuvre de reference, jamais copie ;
    il est tronque par la tete (D-7) et toujours presente comme une aide a la
    reconnaissance des entites, jamais comme une source d'extraction : aucun
    fait non revele dans le chapitre ne doit fuiter (invariant 3).
    """
    if series is None or not series.text.strip():
        return ""
    text = truncate_head(series.text.strip(), PRIOR_SUMMARY_CHARS)[0]
    if series.kind is RelationKind.SEQUEL:
        title = "RESUME DE L'OEUVRE PRECEDENTE"
        nature = "l'oeuvre precedente de la serie (suite directe)"
    else:
        title = "CONTEXTE DU MEME UNIVERS"
        nature = "une autre oeuvre du meme univers (pas une suite)"
    return "\n".join(
        [
            f"## Contexte de serie - {title}",
            "",
            f"Le resume ci-dessous decrit {nature}. Il est fourni en lecture seule "
            "pour reconnaitre les entites, les formes de noms et les relations deja "
            "etablies. N'extrais que ce que CE chapitre revele, a sa date : ne "
            "recopie aucun fait, aucune relation ni aucun resume de ce bloc dans "
            "la sortie, et n'invente rien a partir de lui.",
            "",
            text,
            "",
        ]
    )


async def load_series_context(session: AsyncSession, work_id: str) -> SeriesContextState:
    """Lit a travers le resume de l'oeuvre de reference (jamais copie).

    La selection est celle de `db.persist.load_bible` : derniere version de
    resume (`version.desc()`), `sequel` prioritaire, puis `same_universe` ; une
    prequelle ne sert aucun resume (anachronique, profil D3). Une relation de
    serie sans resume d'oeuvre, ou avec un resume vide/blanc, n'est pas une
    erreur : elle est signalee (`missing_related_work_id` + `degradation`) et
    l'extraction continue sans contexte (degradation visible, invariant 9).
    """
    from factory.db import persist

    bible = await persist.load_bible(session, work_id)
    if bible is not None and bible.prior_summary is not None and bible.prior_kind is not None:
        text = bible.prior_summary.text.strip()
        if text:
            return SeriesContextState(
                context=SeriesContext(
                    ref_id=bible.prior_summary.ref_id,
                    version=bible.prior_summary.version,
                    kind=bible.prior_kind,
                    text=text,
                )
            )
        return SeriesContextState(
            missing_related_work_id=bible.prior_summary.ref_id,
            degradation="empty",
        )
    relations = await persist.list_work_relations(session, work_id)
    missing = next(
        (rel.related_work_id for rel in relations if rel.kind is not RelationKind.PREQUEL),
        None,
    )
    return SeriesContextState(
        missing_related_work_id=missing,
        degradation="absent" if missing is not None else None,
    )


def format_extract_prompt(
    prompt_text: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    series_context: SeriesContext | None = None,
) -> str:
    """Formate le prompt d'extraction : langues, libellés T-V et drapeaux de genre.

    `__T_V_LABELS__` reçoit les étiquettes canoniques du profil (`tu`/`vous` pour
    le français) ; sans distinction T-V côté cible, le prompt invite à n'extraire
    des `address_forms` que si la **source** en porte une (schéma canonique).
    C-1 (D-Q1) : `__GENDERED_SOURCE__` et `__HAS_GRAMMATICAL_GENDER__` sont
    pilotés par les drapeaux du profil — jamais par la paire de langues.
    `__PRIOR_SERIES_CONTEXT__` reçoit le bloc de lecture à travers du résumé de
    l'œuvre de référence (vide sans série) ; il n'est jamais copié.
    """
    src_profile = get_profile(source_language)
    tgt_profile = get_profile(target_language)
    src = src_profile.name
    tgt = tgt_profile.name
    politeness = tgt_profile.politeness
    labels = politeness.labels if politeness is not None else ()
    if labels:
        t_v = (
            "Distinction T-V (informel/formel) : étiquettes canoniques "
            + ", ".join(f"« {lab} »" for lab in labels)
            + " — renseigner `address_forms` avec ces étiquettes ; si la langue "
            "source n'a aucune distinction T-V, renvoyer une liste vide."
        )
    else:
        t_v = (
            "Distinction T-V : le profil cible n'en a pas ; ne renseigner "
            "`address_forms` que si la langue source oppose informel/formel "
            "(étiquettes canoniques `tu` = informel, `vous` = formel), sinon "
            "liste vide."
        )
    if src_profile.gendered_source:
        gendered_source = (
            "La langue source marque le genre (pronom écrit, désinence) : relever "
            "`gender` avec `gender_evidence` = fragment source exact qui le prouve. "
            "Sans preuve dans le chapitre : `unknown` — ne jamais deviner."
        )
    else:
        gendered_source = (
            "La langue source ne marque pas le genre de façon fiable : ne renseigner "
            "`gender` que sur une preuve textuelle explicite (`gender_evidence`), "
            "sinon `unknown` — ne jamais deviner."
        )
    if tgt_profile.has_grammatical_gender:
        gendered_target = (
            "La cible accorde le genre (déterminants, participes) : le genre des "
            "personnages est une donnée de traduction critique — extraire chaque "
            "observation avec sa preuve."
        )
    else:
        gendered_target = (
            "La cible n'accorde pas le genre grammatical ; les pronoms restent à "
            "choisir — extraire le genre observé avec sa preuve, sans inventer."
        )
    block = _series_context_block(series_context)
    formatted = (
        prompt_text.replace("__SOURCE_LANGUAGE__", src)
        .replace("__TARGET_LANGUAGE__", tgt)
        .replace("__T_V_LABELS__", t_v)
        .replace("__GENDERED_SOURCE__", gendered_source)
        .replace("__HAS_GRAMMATICAL_GENDER__", gendered_target)
    )
    if "__PRIOR_SERIES_CONTEXT__" in prompt_text:
        return formatted.replace("__PRIOR_SERIES_CONTEXT__", block)
    # Prompt anterieur sans placeholder : le bloc est ajoute en fin de prompt
    # plutot que perdu (jamais une serie silencieusement ignoree).
    return f"{formatted}\n\n{block}" if block else formatted


def system_prompt_for(
    prompts_dir: str | Path,
    version: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    series_context: SeriesContext | None = None,
) -> str:
    """Prompt système d'extraction : fichier versionné, repli sur le texte v1/v2."""
    prompt_text = load_extract_prompt(prompts_dir, version)
    if prompt_text is None:
        fallback = build_system_prompt(source_language, target_language)
        block = _series_context_block(series_context)
        return f"{fallback}\n\n{block}" if block else fallback
    return format_extract_prompt(
        prompt_text,
        source_language,
        target_language,
        series_context=series_context,
    )


def build_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    """Prompt système historique (v1/v2, sans fichier `extract.md`)."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu es un extracteur pour un pipeline de traduction d'une œuvre en {src} vers {tgt}. "
        "Du chapitre fourni, extrais : les entités (personnages, lieux, factions, objets, "
        "techniques, titres) avec leur rôle ; les relations entre entités ; les faits sur les "
        "personnages ; les formes d'appel entre personnages (distinction T-V : qui s'adresse "
        "à qui, tutoiement ou vouvoiement) ; le registre dominant ; un résumé de 5 à 10 "
        "lignes ; et les segments à "
        "risque (poésie, expressions idiomatiques, références culturelles). Réponds UNIQUEMENT "
        "en JSON strictement conforme au schéma fourni. "
        f"Langue de sortie : les libellés textuels (fact, evidence, summary, note) sont dans "
        f"la langue source ({src}) ; les énumérations du schéma restent inchangées."
    )


def _chapter_text(chapter: Chapter) -> str:
    """Texte du chapitre, chaque segment préfixé par son identifiant.

    Les identifiants sont **nécessaires** : le schéma de sortie demande
    `risks[].segment_id`, et le prompt annonce depuis v3 « un chapitre (texte
    normalisé, segments avec IDs) ». Sans eux, le modèle inventait des
    identifiants (`seg-1`, `seg-001`) et `persist_risks` rejetait **toutes** les
    notes de risque : le canal « risques » était mort, donc l'escalade d'effort
    C2.2 et le juge renforcé ne se déclenchaient jamais.
    """
    return "\n".join(f"[{seg.id}] {seg.source_text}" for seg in chapter.segments)


def build_map_messages(
    chapter: Chapter,
    source_language: str = "zh-s",
    target_language: str = "fr",
    *,
    system_prompt: str | None = None,
) -> list[dict[str, str]]:
    """Messages du map : le schéma de sortie est porté par le tool
    `extractor_output` (function calling), jamais inliné dans le prompt.
    Le doubler coûtait ~1k tokens de préfixe par chapitre et provoquait une
    dérive JSON (écho du schéma dans les champs de la sortie)."""
    user = f"Chapitre {chapter.index} :\n{_chapter_text(chapter)}"
    return [
        {
            "role": "system",
            "content": system_prompt
            if system_prompt is not None
            else build_system_prompt(source_language, target_language),
        },
        {"role": "user", "content": user},
    ]


def _map_key(
    work: Work,
    chapter: Chapter,
    prompt_version: str,
    model: str,
    *,
    system_prompt: str,
    series: SeriesContext | None = None,
) -> str:
    """Clé d'idempotence de l'extraction d'un chapitre, sur IDs/versions (invariant 1).

    Le format de l'entrée (`MAP_INPUT_VERSION`) y figure : un préfixe d'ID
    ajouté aux segments change la demande adressée au modèle, donc son
    extraction doit être rejouée, pas servie depuis le cache. L'empreinte de
    **contenu** du prompt système effectif (`system_prompt`, fichier `extract.md`
    formaté ou repli en code) y figure pareillement : une édition en place de
    `prompts/{version}/extract.md` re-joue l'extraction (invariant 6, §6.1).

    Le contexte de série entre par ses **IDs et versions** (`ref_id`, `version`,
    nature de la relation) : un résumé de l'œuvre de référence révisé re-joue
    l'extraction, jamais un texte brut en clair (invariant 1).
    """
    parts = [
        "map",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{MAP_INPUT_VERSION}",
        prompt_version,
        model,
        prompt_fingerprint(system_prompt),
    ]
    if series is not None:
        parts.append(f"series:{series.ref_id}@v{series.version}:{series.kind.value}")
    return idempotency_key(*parts)


def _failure_details(failed: list[tuple[str, str]]) -> str:
    """Détail d'une consolidation d'échecs : `étiquettes — cause(s) : …`.

    L'étiquette seule (« 500 chapitre(s) en échec ») est indébuggable : la cause
    racine (modèle absent du backend, budget, schéma…) doit figurer dans
    l'erreur. Causes distinctes avec effectif et étiquette témoin, bornées à 3 ;
    étiquettes bornées à 50.
    """
    labels = ", ".join(label for label, _ in failed[:50])
    if len(failed) > 50:
        labels += f", … (+{len(failed) - 50} autres)"
    counts: dict[str, int] = {}
    witness: dict[str, str] = {}
    for label, message in failed:
        counts[message] = counts.get(message, 0) + 1
        witness.setdefault(message, label)
    causes = " ; ".join(
        f"« {message} » ×{count} ({witness[message]})"
        for message, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    )
    if len(counts) > 3:
        causes += f" ; … (+{len(counts) - 3} autre(s) cause(s))"
    return f"{labels} — cause(s) : {causes}"


async def map_chapter(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    *,
    prompt_version: str,
    model: str,
    system_prompt: str | None = None,
    series: SeriesContext | None = None,
) -> ChapterExtraction:
    if system_prompt is not None:
        effective_prompt = system_prompt
    else:
        effective_prompt = build_system_prompt(work.source_language, work.target_language)
        block = _series_context_block(series)
        if block:
            effective_prompt = f"{effective_prompt}\n\n{block}"
    key = _map_key(
        work,
        chapter,
        prompt_version,
        model,
        system_prompt=effective_prompt,
        series=series,
    )
    messages = build_map_messages(
        chapter,
        work.source_language,
        work.target_language,
        system_prompt=effective_prompt,
    )
    plan = CallPlan(role="extractor", messages=messages, key=key)
    # Réparation d'une réponse structurée inexploitable (JSON absent ou mal
    # formé — §6 : retry borné, 2 tentatives) : appel différent, clé propre.
    repair_messages = [dict(message) for message in messages]
    repair_messages[-1]["content"] += (
        "\n\nTa réponse précédente était inutilisable (JSON absent ou mal formé). "
        "Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire. "
        "Les champs d'énumération prennent leurs valeurs exactement comme elles "
        "figurent dans le schéma (en anglais) — ne les traduis jamais."
    )
    repair = CallPlan(
        role="extractor",
        messages=repair_messages,
        key=idempotency_key(key, "repair"),
    )
    extraction, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=ChapterExtraction,
        prompt_version=prompt_version,
        replays=[repair],
    )
    await _store_chapter_summary(session, work.id, chapter, extraction)
    return extraction


async def map_work(
    gateway: LlmGateway,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    *,
    prompt_version: str,
    model: str,
    concurrency: int = 4,
    system_prompt: str | None = None,
    series: SeriesContext | None = None,
    checkpoint: Checkpoint | None = None,
    progress: ProgressFn | None = None,
) -> dict[int, ChapterExtraction]:
    """Extraction de tous les chapitres, parallélisée (concurrency bornée).

    `concurrency <= 0` = illimité : tous les chapitres démarrent, bornés par le
    nombre de chapitres, `llm_max_concurrency` et le débit.

    `checkpoint` (pause coopérative, D-W3) est consulté avant chaque chapitre :
    aucune unité n'est coupée en plein milieu, la reprise repart à la suivante et
    l'idempotence par chapitre garantit zéro doublon. `progress` est appelé après
    chaque chapitre (`phase="map"`, `current`/`total`). `series` (S12.1) porte le
    résumé de l'oeuvre de référence lu à travers : il entre dans le prompt
    effectif et dans la clé d'idempotence, jamais dans une copie persistée.
    """
    sem = optional_semaphore(concurrency)
    total = len(work.chapters)
    done = 0

    async def _one(chapter: Chapter) -> tuple[int, ChapterExtraction]:
        nonlocal done
        async with sem, session_factory() as session:
            try:
                if checkpoint is not None:
                    await checkpoint()
                extraction = await map_chapter(
                    gateway,
                    session,
                    work,
                    chapter,
                    prompt_version=prompt_version,
                    model=model,
                    system_prompt=system_prompt,
                    series=series,
                )
                await session.commit()
            except Exception:
                # Les lignes `llm_calls` des tentatives échouées (invariant 9 :
                # tout appel journalisé) doivent survivre au rollback du
                # chapitre — la session est dédiée, on la committe avant de
                # propager. Ces lignes `error` ne sont jamais un cache
                # (`find_llm_call` ne reprend que les clés `ok`).
                try:
                    await session.commit()
                except Exception:
                    await session.rollback()
                raise
            done += 1
            if progress is not None:
                await progress(
                    {
                        "phase": "map",
                        "current": done,
                        "total": total,
                        "message": f"chapitre {chapter.index}",
                    }
                )
            return chapter.index, extraction

    results = await asyncio.gather(*(_one(c) for c in work.chapters), return_exceptions=True)
    # Consolidation (parité avec le map Batch) : un chapitre en échec n'interrompt
    # pas ses voisins, leurs extractions sont conservées (chaque `_one` commit) ;
    # l'erreur finale liste les chapitres fautifs et la cause racine — le
    # relancement du job ne reprend que ceux-ci (clés d'idempotence). Une
    # annulation n'est jamais un échec de chapitre : elle est relancée telle quelle.
    extractions: dict[int, ChapterExtraction] = {}
    failed: list[tuple[str, str]] = []
    for chapter, item in zip(work.chapters, results, strict=True):
        if isinstance(item, (JobCanceled, asyncio.CancelledError)):
            raise item
        if isinstance(item, BaseException):
            failed.append((f"c{chapter.index:04d}", str(item) or item.__class__.__name__))
            continue
        extractions[item[0]] = item[1]
    if failed:
        raise LlmError(
            f"map d'extraction : {len(failed)} chapitre(s) en échec "
            f"({_failure_details(failed)}) "
            "— les chapitres réussis sont conservés, relancer le job reprend les échecs"
        )
    return extractions


async def _store_chapter_summary(
    session: AsyncSession, work_id: str, chapter: Chapter, extraction: ChapterExtraction
) -> None:
    """Stocke le résumé du chapitre (append-only : nouvelle version si le texte change)."""
    if not extraction.summary:
        return
    chapter_id = f"{work_id}.c{chapter.index:04d}"
    rows = (
        (
            await session.execute(
                select(Summary)
                .where(
                    Summary.work_id == work_id,
                    Summary.scope == "chapter",
                    Summary.ref_id == chapter_id,
                )
                .order_by(Summary.version.desc())
            )
        )
        .scalars()
        .all()
    )
    latest = rows[0] if rows else None
    if latest is not None and latest.text == extraction.summary:
        return
    version = (latest.version if latest is not None else 0) + 1
    session.add(
        Summary(
            work_id=work_id,
            scope="chapter",
            ref_id=chapter_id,
            text=extraction.summary,
            version=version,
        )
    )
    await session.flush()
