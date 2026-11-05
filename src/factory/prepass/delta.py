"""D-9 — découverte delta d'entités (entre deux lots d'arcs et en fin de run).

La bible est « enrichie en continu » (invariant 2) sans contredire le gel d'un
lot (invariant 8) : le delta s'exécute **entre** deux lots d'arcs et en fin de
run, jamais pendant qu'un lot lit la bible. Deux canaux de découverte :

1. **Locuteurs de la scène** : les `speakers[].entity` de l'analyse de scène qui
   ne se rattachent à aucun alias connu (le prompt de scène peut rendre une
   surface même quand l'analyste ne la rattache pas — F-2 enrichira ce canal).
2. **Balayage d'extraction delta** : un appel `extractor` léger par chapitre du
   lot (`prompts/{version}/delta-extract.md`, sorties structurées
   `DeltaExtraction`), diffé contre les formes connues de la bible.

Sémantique d'écriture (append-only, invariant 9) :

- Chaque forme nouvelle devient une entité (`Entity`) + une ligne d'alias
  `auteur="delta"`, **datée par balayage du texte source** (première/dernière
  occurrence réelle, même appariement que la détection de présence —
  l'anti-spoiler est exact, jamais approximatif).
- Aucune décision de terminologie n'est écrite : une entité `delta` reste
  **non décidée** jusqu'au `namer` (jamais de repli « identité »).
- Aucune décision existante n'est modifiée ; les lignes `delta` survivent à
  toute re-dérivation du pré-passe (comme les lignes `inherited`).
- `invalidate_stale` ne marque que les fenêtres dont le texte contient la
  nouvelle forme : le `context_hash` ne porte que les entités `present`
  (déjà vrai par construction) et les lignes `delta` sont écrites en `version`
  1, sans faire avancer le `bible_version` agrégé.

Écart assumé : aucune fusion de variantes (`Han` ⊂ `Hannah` n'est pas une
variante) — une forme non résolue devient sa propre entité, comme le reliquat
du pré-passe ; le namer et les outils de fusion arbitrent ensuite.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import invalidate_stale
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Alias, Entity
from factory.languages import compact_form_key, get_profile
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import fan_out, unit_limit, unit_session
from factory.llm.roles import ModelsConfig
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import DeltaExtraction
from factory.models.translation import SceneAnalysis
from factory.prepass.map import MAP_INPUT_VERSION, ProgressFn, _chapter_text
from factory.prepass.reduce import entity_id, strip_segment_id_prefix

#: Provenance des lignes découvertes par le delta (append-only, invariant 9).
DELTA_AUTHOR = "delta"

DELTA_EXTRACT_PROMPT_FILE = "delta-extract.md"

#: Formes de repli de `Speaker.entity` : aucun rattachement connu, aucune
#: surface exploitable — jamais un candidat delta.
_NON_FORMS = frozenset({"unknown", "inconnu", "inconnue", "inconnus", "inconnues"})

#: Longueur maximale d'une surface candidate (garde-fou anti-bruit).
_MAX_FORM_LEN = 120


@dataclass(frozen=True)
class DeltaObservation:
    """Une observation de forme datée : un locuteur de scène ou une surface du balayage."""

    form: str
    chapter: int
    source: str = "scene"  # scene | sweep
    type: str = EntityType.CHARACTER.value


@dataclass
class _Candidate:
    """Groupe de surfaces par clé compacte : la future entité delta."""

    canonical_form: str
    type: str
    forms: list[str]
    first_chapter: int


@dataclass
class DeltaPersistResult:
    new_entity_ids: list[str] = field(default_factory=list)
    new_forms: list[str] = field(default_factory=list)


@dataclass
class DeltaPhaseResult:
    """Bilan de la phase delta (jamais silencieux — A-8)."""

    work_id: str
    new_entity_ids: list[str] = field(default_factory=list)
    new_forms: list[str] = field(default_factory=list)
    invalidated_chapters: list[int] = field(default_factory=list)
    #: Échecs du balayage par chapitre (`(index, cause)`) — jamais bloquants.
    sweep_failures: list[tuple[int, str]] = field(default_factory=list)
    #: Balayage sauté (prompt absent de `prompts/{version}/`) : canal 2 inactif.
    sweep_skipped: bool = False


def clean_form(raw: str) -> str | None:
    """Normalise une surface candidate : `None` si non exploitable."""
    form = strip_segment_id_prefix(raw or "").strip()
    if not form or form.casefold() in _NON_FORMS:
        return None
    if "\n" in form or len(form) > _MAX_FORM_LEN:
        return None
    return form


def speaker_observations(scene: SceneAnalysis, chapter_index: int) -> list[DeltaObservation]:
    """Canal 1 : formes de locuteurs non triviales de l'analyse de scène.

    Le diff contre les formes connues est fait par `persist_delta_entities` (la
    bible peut avoir changé entre la traduction et la frontière de lot) — ici,
    on ne filtre que le bruit évident.
    """
    observations: list[DeltaObservation] = []
    seen: set[str] = set()
    for speaker in scene.speakers:
        form = clean_form(speaker.entity)
        if form is None or form in seen:
            continue
        seen.add(form)
        observations.append(
            DeltaObservation(form=form, chapter=chapter_index, source="scene")
        )
    return observations


def sweep_observations(
    extraction: DeltaExtraction, chapter_index: int
) -> list[DeltaObservation]:
    """Canal 2 : surfaces du balayage d'extraction delta, datées du chapitre balayé."""
    observations: list[DeltaObservation] = []
    seen: set[str] = set()
    for ent in extraction.entities:
        form = clean_form(ent.form)
        if form is None or form in seen:
            continue
        seen.add(form)
        observations.append(
            DeltaObservation(
                form=form, chapter=chapter_index, source="sweep", type=ent.type.value
            )
        )
    return observations


def candidate_entities(
    observations: list[DeltaObservation], known_forms: set[str]
) -> list[_Candidate]:
    """Diff déterministe : groupes par clé compacte, formes connues écartées.

    Règle de surface canonique identique au pré-passe (`_canonical_surface`) :
    la forme la plus complète, puis la plus fréquente, ex æquo lexicographique.
    Le type est choisi à la majorité, ex æquo par valeur d'énumération —
    déterministe, indépendant de l'ordre des canaux.
    """
    groups: dict[str, list[DeltaObservation]] = {}
    for obs in observations:
        key = compact_form_key(obs.form)
        if not key or key in known_forms:
            continue
        groups.setdefault(key, []).append(obs)
    candidates: list[_Candidate] = []
    for key in sorted(groups):
        obs_group = groups[key]
        counts = Counter(o.form for o in obs_group)
        canonical = sorted(
            counts.items(),
            key=lambda kv: (-len(compact_form_key(kv[0])), -kv[1], kv[0]),
        )[0][0]
        type_counts = Counter(o.type for o in obs_group)
        entity_type = sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        candidates.append(
            _Candidate(
                canonical_form=canonical,
                type=entity_type,
                forms=sorted(counts),
                first_chapter=min(o.chapter for o in obs_group),
            )
        )
    return candidates


def form_usage(work: Work, forms: list[str]) -> dict[str, list[int]]:
    """Occurrences de chaque forme dans le texte source, par chapitre croissant.

    Balayage déterministe avec **le même appariement** que la détection de
    présence (`AliasIndex`, frontières de mot par profil source) : les dates
    d'alias sont exactes, l'anti-spoiler ne devine jamais.
    """
    unique = [f for f in dict.fromkeys(forms) if f]
    usage: dict[str, list[int]] = {f: [] for f in unique}
    if not unique:
        return usage
    index = AliasIndex(
        [(f, f) for f in unique], source_language=work.source_language
    )
    for chapter in sorted(work.chapters, key=lambda c: c.index):
        found: set[str] = set()
        for seg in chapter.segments:
            for match in index.detect(seg.source_text):
                found.add(match.form)
        for form in found:
            usage[form].append(chapter.index)
    return usage


async def known_entity_forms(session: AsyncSession, work_id: str) -> set[str]:
    """Clés compactes de toutes les formes déjà connues (alias + formes canoniques)."""
    alias_forms = (
        (
            await session.execute(
                select(Alias.alias_form)
                .join(Entity, Alias.entity_id == Entity.id)
                .where(Entity.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )
    canonical_forms = (
        (
            await session.execute(
                select(Entity.canonical_form).where(Entity.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )
    return {
        key
        for key in (compact_form_key(f) for f in (*alias_forms, *canonical_forms))
        if key
    }


async def persist_delta_entities(
    session: AsyncSession, work: Work, observations: list[DeltaObservation]
) -> DeltaPersistResult:
    """Persiste les entités découvertes (append-only, idempotent, non décidées).

    Une entité par clé compacte ; les alias sont datés par balayage du texte
    (`form_usage`), `auteur="delta"` en `version` 1 (jamais de saut du
    `bible_version` agrégé → aucune stale fantôme). Une entité déjà présente
    n'est jamais modifiée.
    """
    known = await known_entity_forms(session, work.id)
    candidates = candidate_entities(observations, known)
    if not candidates:
        return DeltaPersistResult()
    usage = form_usage(work, [form for cand in candidates for form in cand.forms])
    result = DeltaPersistResult()
    for cand in candidates:
        eid = entity_id(work.id, cand.canonical_form)
        if await session.get(Entity, eid) is not None:
            continue
        firsts = [usage[f][0] for f in cand.forms if usage.get(f)]
        session.add(
            Entity(
                id=eid,
                work_id=work.id,
                type=cand.type,
                canonical_form=cand.canonical_form,
                first_chapter=min(firsts) if firsts else cand.first_chapter,
                # Jamais deviné : genre, rôle et liens restent non décidés
                # (invariant 2) — le namer et les éditions tranchent.
                gender=None,
                gender_from_chapter=None,
                role=None,
                disambiguator=None,
                alias_of=None,
                alias_of_from_chapter=None,
            )
        )
        for form in cand.forms:
            chapters = usage.get(form) or []
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters) if chapters else None,
                    to_chapter=max(chapters) if chapters else None,
                    frequency=max(len(chapters), 1),
                    version=1,
                    auteur=DELTA_AUTHOR,
                )
            )
        result.new_entity_ids.append(eid)
        result.new_forms.append(cand.canonical_form)
    await session.flush()
    return result


def load_delta_extract_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Prompt système du balayage delta depuis `prompts/{version}/delta-extract.md`."""
    path = Path(prompts_dir) / version / DELTA_EXTRACT_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def format_delta_prompt(
    prompt_text: str, source_language: str = "zh-s", target_language: str = "fr"
) -> str:
    """Formate le prompt du balayage : langues source et cible."""
    return (
        prompt_text.replace("__SOURCE_LANGUAGE__", get_profile(source_language).name)
        .replace("__TARGET_LANGUAGE__", get_profile(target_language).name)
    )


def build_delta_messages(
    chapter: Chapter,
    *,
    system_prompt: str,
) -> list[dict[str, str]]:
    """Messages du balayage : même entrée segmentée que le map, prompt delta."""
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"Chapitre {chapter.index} :\n{_chapter_text(chapter)}"},
    ]


def _delta_key(
    work: Work, chapter: Chapter, prompt_version: str, model: str, *, system_prompt: str
) -> str:
    """Clé d'idempotence du balayage d'un chapitre, sur IDs/versions (invariant 1)."""
    return idempotency_key(
        "delta-sweep",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{MAP_INPUT_VERSION}",
        prompt_version,
        model,
        prompt_fingerprint(system_prompt),
    )


async def sweep_chapter(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    *,
    prompt_version: str,
    model: str,
    system_prompt: str,
) -> DeltaExtraction:
    """Balayage delta d'un chapitre (rôle `extractor`, idempotent, température 0)."""
    messages = build_delta_messages(chapter, system_prompt=system_prompt)
    key = _delta_key(work, chapter, prompt_version, model, system_prompt=system_prompt)
    plan = CallPlan(role="extractor", messages=messages, key=key)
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
        schema=DeltaExtraction,
        prompt_version=prompt_version,
        temperature=0.0,
        replays=[repair],
    )
    return extraction


async def run_delta_phase(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    chapters: list[Chapter],
    *,
    speaker_observations: list[DeltaObservation],
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    progress: ProgressFn | None = None,
) -> DeltaPhaseResult:
    """Phase delta complète : balayage + diff + persistance + invalidation ciblée.

    Exécutée à chaque frontière de lot et en fin de run (le balayage de chaque
    lot s'exécute à sa frontière, dernière comprise — « entre deux lots et en
    fin de run »). Idempotent : un re-jeu ne redécouvre rien (balayage caché
    par clé, persistance filtrée sur les formes connues).
    """
    result = DeltaPhaseResult(work_id=work.id)
    prompt_version = settings.prompts_version
    system_prompt_text = load_delta_extract_prompt(settings.prompts_dir, prompt_version)
    observations = list(speaker_observations)
    if system_prompt_text is None:
        # Canal 2 inactif (déploiement sans le prompt) : jamais bloquant,
        # annoncé dans le bilan — le canal 1 reste servi.
        result.sweep_skipped = True
    else:
        system_prompt = format_delta_prompt(
            system_prompt_text, work.source_language, work.target_language
        )
        model = models.get("extractor").spec
        sweep_total = len(chapters)
        sweep_done = 0
        # Frontière d'étape : le balayage ouvre des sessions parallèles — la
        # session appelante ne doit retenir aucune transaction ouverte (verrou
        # SQLite partagé = deadlock, discipline de commit du pipeline).
        await session.commit()

        async def _one(chapter: Chapter) -> tuple[int, DeltaExtraction | str]:
            nonlocal sweep_done
            async with unit_session(session_factory, session) as unit:
                try:
                    extraction = await sweep_chapter(
                        gateway,
                        unit,
                        work,
                        chapter,
                        prompt_version=prompt_version,
                        model=model,
                        system_prompt=system_prompt,
                    )
                    await unit.commit()
                    outcome: DeltaExtraction | str = extraction
                except Exception as exc:
                    # Balayage best-effort : un échec de chapitre est annoncé
                    # dans le bilan (`sweep_failures`), jamais bloquant.
                    await unit.rollback()
                    outcome = f"{type(exc).__name__}: {exc}"
            sweep_done += 1
            if progress is not None:
                await progress(
                    {
                        "phase": "delta",
                        "current": sweep_done,
                        "total": sweep_total,
                        "message": f"chapitre {chapter.index}",
                    }
                )
            return chapter.index, outcome

        for index, outcome in await fan_out(
            sorted(chapters, key=lambda c: c.index),
            _one,
            limit=unit_limit(session_factory, 4),
        ):
            if isinstance(outcome, str):
                result.sweep_failures.append((index, outcome))
                continue
            observations.extend(sweep_observations(outcome, index))

    persisted = await persist_delta_entities(session, work, observations)
    result.new_entity_ids = persisted.new_entity_ids
    result.new_forms = persisted.new_forms
    await session.commit()

    if persisted.new_entity_ids:
        # Invalidation ciblée (promesse D-9) : seul le `context_hash` des
        # fenêtres dont le texte contient la nouvelle forme change —
        # `find_stale_chapters` ne marque que celles-ci.
        bible = await persist.load_bible(session, work.id)
        if bible is not None:
            alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
            result.invalidated_chapters = await invalidate_stale(
                session,
                work.id,
                bible,
                alias_index,
                models.get("translator"),
                prompt_version,
            )
            await session.commit()
    return result
