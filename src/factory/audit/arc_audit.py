"""Audit de cohérence par œuvre (M4) : contrôles déterministes, sans LLM.

Vérifie la cohérence terminologique sur l'ensemble des traductions finales :
variantes de terme (même entité traduite différemment), entités sans décision,
incohérences tu/vous. Depuis G-2, y ajoute la **stylométrie déterministe**
(par chapitre puis par arc, z-score borné). Résultats exploitables pour
l'invalidation ciblée : la boucle fermée (`closed_loop.py`, G-1) rouvre les
écarts `blocking` localisés.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.audit import style
from factory.audit.findings import AuditFinding, AuditResult
from factory.bible.short_forms import (
    distinctive_tokens,
    is_strict_short_form,
    outermost_match_forms,
    present_short_runs,
)
from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    Window,
    _address_rules_a_date,
    _decision_by_entity,
    _present_entities_at_date,
)
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Chapter, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.languages import NameQaRules, get_profile
from factory.models.bible import Bible, Entity, TermDecision
from factory.models.ir import Segment as IRSegment
from factory.models.qa import CheckSeverity
from factory.orchestration.progress import counter, progress_event
from factory.qa import term_check
from factory.qa.address_matrix import register_violates, resolve_segment_address
from factory.qa.deterministic import _drop_compound_embedded_matches, check_numbers

FINAL_STATUSES = ("accepted", "flagged")
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

# Progression d'étape (W6 fine) : payload `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _report(
    progress: ProgressFn | None,
    phase: str,
    current: int,
    total: int,
    message: str = "",
    *,
    overall: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> None:
    if progress is None:
        return
    await progress(
        progress_event(phase, current, total, message, overall=overall, task=task)
    )


async def load_final_translation_rows(
    session: AsyncSession, segment_ids: Sequence[str]
) -> dict[str, tuple[int, str]]:
    """Meilleure ligne finale par segment : `(id de ligne, texte)`.

    Tie-break `(attempt, id)` : même règle que le pipeline et l'export — deux
    tentatives de même numéro ne se départagent jamais par l'ordre de la
    requête SQL (déterminisme de l'audit et de l'échantillonnage stylistique).
    """
    ids = list(segment_ids)
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id.in_(ids),
                    Translation.status.in_(FINAL_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    best: dict[str, tuple[int, int, str]] = {}
    for row in rows:
        key = (row.attempt, row.id)
        current = best.get(row.segment_id)
        if current is None or key > (current[0], current[1]):
            best[row.segment_id] = (row.attempt, row.id, row.texte)
    return {sid: (value[1], value[2]) for sid, value in best.items()}


def _present_generic_tokens(
    decision: TermDecision,
    entity: Entity | None,
    text: str,
    source_forms: Sequence[str],
    target_language: str,
    mode: term_check.MatchMode,
    rules: NameQaRules,
) -> list[str]:
    """Jetons génériques présents, si le source a généricisé le terme.

    Même règle que le contrôle déterministe des noms (fix w002, `check_names`) :
    lorsqu'une décision porte une forme longue (`星耀联邦` -> « Fédération de
    Xingyao ») mais que le source n'emploie que des alias **strictement plus
    courts / génériques** (`联邦`), un jeton distinctif de la forme décidée
    présent dans la cible (« la Fédération ») est une trace admise — il ne faut
    pas exiger la variante spécifique complète.

    Le garde-fou est le même : **toutes** les formes source matchées doivent
    être strictement plus courtes que la forme canonique. Une mention de la
    forme canonique complète, ou d'un alias de longueur égale/supérieure, garde
    le comportement strict (une forme spécifique différente reste signalée).
    """
    if entity is None or not source_forms:
        return []
    if not all(
        is_strict_short_form(form, entity.canonical_form) for form in source_forms
    ):
        return []
    return [
        token
        for token in distinctive_tokens(decision.target_form, rules)
        if term_check.term_present(token, text, mode, target_language=target_language)
    ]


def check_term_variants(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    decisions: Mapping[str, TermDecision] | None = None,
    visible_entities: set[str] | None = None,
    source_language: str = "zh-s",
) -> list[AuditFinding]:
    """Même entité traduite différemment : le terme de bible est absent de la traduction.

    Correspondance par `qa.term_check` (frontières de mots + flexions selon le
    profil de langue cible, jamais de sous-chaîne) ; les insertions parasites
    (bon terme présent + noyau résiduel hors de la forme décidée) sont signalées
    comme variantes.

    G-3 : `decisions` est la **carte à date** (`_decision_by_entity`) et
    `visible_entities` les entités révélées au chapitre (prompt et QA) — sans
    quoi une décision future ou un alias non encore révélé produirait un faux
    écart. Par défaut (appels historiques) : toutes les décisions, sans filtre.

    **Tolérance alias court** (même règle que la QA des noms, FP mesuré sur
    `w001`) : le matcher conserve la **forme** de chaque occurrence externe
    (`outermost_match_forms`). Lorsque **toutes** les formes source matchées
    sont des alias **strictement plus courts** que la forme canonique de
    l'entité, un bord contigu de la forme cible portant au moins deux mots
    pleins est admis (`Li Yao` pour `Li Yao le Vautour`, `Peng Hai` pour
    `Peng Hai, la Lame démoniaque`). Une mention de la forme canonique complète,
    ou d'un alias de longueur égale ou supérieure, garde le comportement strict :
    l'inversion et l'omission restent `blocking`.

    **Générique couvert** (aligné sur le contrôle déterministe des noms, fix
    w002) : lorsqu'une décision porte une forme longue (`星耀联邦` ->
    « Fédération de Xingyao ») et que le source n'emploie que des alias
    **strictement plus courts / génériques** (`联邦`), un jeton distinctif de la
    forme décidée présent dans la cible (« la Fédération ») est admis ; la
    variante spécifique complète n'est pas exigée. Une forme source canonique
    complète, un alias de longueur égale/supérieure, ou une cible sans aucun
    jeton distinctif gardent le comportement strict (variante spécifique
    différente et terme imposé absent restent `blocking`).
    """
    decision_by_entity = (
        dict(decisions)
        if decisions is not None
        else {d.entity_id: d for d in bible.decisions}
    )
    entity_by_id = {e.id: e for e in bible.entities}
    decided_forms = tuple(d.target_form for d in decision_by_entity.values())
    aliases_by_entity: dict[str, list[str]] = {}
    for a in bible.aliases:
        aliases_by_entity.setdefault(a.entity_id, []).append(a.alias_form)
    name_rules = get_profile(target_language).qa.names
    source_suffixes = get_profile(source_language).alias_compound_suffixes
    findings: list[AuditFinding] = []
    for seg in segments:
        if seg.type not in TRANSLATED_TYPES:
            continue
        fr = translations.get(seg.id)
        if fr is None:
            continue
        forms_by_entity: dict[str, list[str]] = {}
        # Même filtre des composés que la QA et le contrôle de genre (w004) :
        # `小黑` dans `小黑点` n'est pas une mention de l'entité Xiao Hei.
        for match in outermost_match_forms(
            _drop_compound_embedded_matches(
                alias_index.detect(seg.source_text),
                seg.source_text,
                source_suffixes,
            )
        ):
            if visible_entities is not None and match.entity_id not in visible_entities:
                continue
            forms_by_entity.setdefault(match.entity_id, []).append(match.form)
        for entity_id, source_forms in forms_by_entity.items():
            decision = decision_by_entity.get(entity_id)
            if decision is None:
                continue
            entity = entity_by_id.get(entity_id)
            mode = term_check.mode_for(entity.type if entity is not None else None)
            full_present = term_check.term_present(
                decision.target_form, fr, mode, target_language=target_language
            )
            short_runs = present_short_runs(
                decision, entity, fr, target_language, mode, name_rules, source_forms
            )
            # Forme générique nue (`联邦` -> « la Fédération ») sur une décision
            # longue : même tolérance que le contrôle déterministe des noms.
            generic_tokens = _present_generic_tokens(
                decision,
                entity,
                fr,
                source_forms,
                target_language,
                mode,
                name_rules,
            )
            if not full_present and not short_runs and not generic_tokens:
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=f"terme « {decision.target_form} » absent",
                        source_form=(
                            source_forms[0]
                            if source_forms
                            else (entity.canonical_form if entity is not None else None)
                        ),
                        target_form=decision.target_form,
                    )
                )
                continue
            others = tuple(f for f in decided_forms if f != decision.target_form)
            strays = term_check.find_stray_forms(
                decision.target_form,
                fr,
                (*others, *short_runs, *generic_tokens),
                target_language=target_language,
                mode=mode,
                alias_forms=tuple(aliases_by_entity.get(entity_id, ())),
            )
            if strays:
                sample = ", ".join(s.core for s in strays[:3])
                findings.append(
                    AuditFinding(
                        kind="term_variant",
                        entity_id=entity_id,
                        segment_id=seg.id,
                        details=(
                            f"insertion parasite « {sample} » à côté de « {decision.target_form} »"
                        ),
                        source_form=(
                            source_forms[0]
                            if source_forms
                            else (entity.canonical_form if entity is not None else None)
                        ),
                        target_form=decision.target_form,
                    )
                )
    return findings


def check_new_entities(
    segments: Sequence[Segment],
    bible: Bible,
    alias_index: AliasIndex,
    seen: set[str] | None = None,
    *,
    decided: set[str] | None = None,
    visible_entities: set[str] | None = None,
) -> list[AuditFinding]:
    """Entités présentes dans le source mais sans décision de terminologie **à date**.

    `seen` (optionnel) partage la déduplication entre plusieurs lots de segments
    — une entité ne donne qu'un signalement sur toute l'œuvre. G-3 : `decided`
    est la carte des décisions valides au chapitre et `visible_entities` les
    entités révélées (prompt et QA) ; une entité non encore révélée n'est pas
    signalée, et le signalement porte le **segment** de première apparition.
    """
    decided_set = decided if decided is not None else {d.entity_id for d in bible.decisions}
    entity_by_id = {e.id: e for e in bible.entities}
    findings: list[AuditFinding] = []
    if seen is None:
        seen = set()
    for seg in segments:
        entity_ids = alias_index.entities_in(seg.source_text)
        if visible_entities is not None:
            entity_ids &= visible_entities
        for entity_id in entity_ids:
            if entity_id in seen or entity_id in decided_set:
                continue
            seen.add(entity_id)
            ent = entity_by_id.get(entity_id)
            label = ent.canonical_form if ent is not None else entity_id
            findings.append(
                AuditFinding(
                    kind="new_entity",
                    entity_id=entity_id,
                    segment_id=seg.id,
                    details=f"entité « {label} » sans décision",
                )
            )
    return findings


def check_tu_vous(
    segments: Sequence[Segment],
    translations: dict[str, str],
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    *,
    chapter_index: int | None = None,
    present: set[str] | None = None,
    source_language: str = "zh-s",
) -> list[AuditFinding]:
    """Incohérences T-V **par segment**, règles **à date** (G-3).

    Même résolution que le prompt (`_address_rules_a_date`) et même résolution
    de registre que la QA (`qa.address_matrix.resolve_segment_address`).
    Contrairement à la QA, l'audit n'a pas d'analyse de scène : le registre
    explicite du source tranche d'abord, sinon la direction est attribuée par la
    structure du dialogue et **seule** la règle locuteur -> destinataire
    s'applique ; direction indéterminable = segment non jugé. Appliquer les deux
    sens à la fois rendait toute sortie fautive et faisait osciller les rondes
    (constat w004). Une règle n'est appliquée qu'aux segments où **les deux
    entités du couple** sont détectées ; chaque segment fautif devient un
    signalement ciblé (`segment_id`), rouvrable par la boucle fermée.

    `present` (G-3) : entités révélées au chapitre (`_present_entities_at_date`,
    le même filtre que le prompt) ; à défaut, toutes les entités détectées dans
    les segments fournis (appel historique).
    """
    profile = get_profile(target_language)
    if profile.politeness is None:
        return []
    markers = profile.politeness.markers
    entity_by_id = {e.id: e for e in bible.entities}

    # Regroupement par chapitre : l'appelant peut fournir un chapitre précis,
    # sinon on lit `chapter_index` (IR) — l'audit passe toujours par chapitre.
    groups: dict[int, list[Segment]] = {}
    for seg in segments:
        idx = chapter_index if chapter_index is not None else int(
            getattr(seg, "chapter_index", 0)
        )
        groups.setdefault(idx, []).append(seg)

    def _label(entity_a_id: str, entity_b_id: str) -> str:
        a = entity_by_id.get(entity_a_id)
        b = entity_by_id.get(entity_b_id)
        return (
            f"{a.canonical_form if a else entity_a_id}"
            f"↔{b.canonical_form if b else entity_b_id}"
        )

    findings: list[AuditFinding] = []
    source_suffixes = get_profile(source_language).alias_compound_suffixes
    for idx, group in sorted(groups.items()):
        chapter_present = (
            set(present)
            if present is not None
            else alias_index.entities_in("\n".join(s.source_text for s in group))
        )
        rules = _address_rules_a_date(bible, chapter_present, idx)
        if not rules:
            continue
        for seg in group:
            if seg.type not in TRANSLATED_TYPES:
                continue
            text = translations.get(seg.id)
            if text is None:
                continue
            segment_entities = {
                match.entity_id
                for match in _drop_compound_embedded_matches(
                    alias_index.detect(seg.source_text),
                    seg.source_text,
                    source_suffixes,
                )
            }
            applicable = [
                rule
                for rule in rules
                if rule.entity_a in segment_entities
                and rule.entity_b in segment_entities
            ]
            if not applicable:
                continue
            resolved = resolve_segment_address(
                seg.source_text,
                applicable,
                alias_index,
                source_language,
                infer_direction=seg.type == "dialogue",
            )
            if resolved is None:
                continue
            expected, speaker, addressee = resolved
            if not register_violates(expected, text, markers):
                continue
            if speaker is not None and addressee is not None:
                label = _label(speaker, addressee)
                entity_id = speaker
            else:
                label = _label(applicable[0].entity_a, applicable[0].entity_b)
                entity_id = applicable[0].entity_a
            wrong = "vous" if expected == "tu" else "tu"
            findings.append(
                AuditFinding(
                    kind="tu_vous",
                    entity_id=entity_id,
                    segment_id=seg.id,
                    details=f"{label} : « {wrong} » mais règle « {expected} »",
                )
            )
    return findings


async def audit_work(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    *,
    progress: ProgressFn | None = None,
    style_z: float | None = None,
    style_min_arcs: int | None = None,
) -> AuditResult:
    """Audit de cohérence déterministe sur l'ensemble des traductions finales de l'œuvre.

    `progress` (W6 fine) : un palier par chapitre pour les contrôles
    `variantes terminologiques` et `entités sans décision`, une phase simple
    pour `tu/vous`, puis un palier par chapitre pour `stylométrie` et une phase
    `dérive stylistique` — payload `{phase, current, total, message}`.

    `style_z` / `style_min_arcs` : seuils G-2 (défauts pré-enregistrés dans
    `audit/style.py`, surchargeables par les `Settings` de l'appelant).
    """
    target_language = "fr"
    source_language = "zh-s"
    work_row = await session.get(WorkRow, work_id)
    if work_row is not None:
        target_language = work_row.target_language
        source_language = work_row.source_language or source_language

    segment_rows = (
        (
            await session.execute(
                select(Segment)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )
    segment_ids = [s.id for s in segment_rows]
    if not segment_ids:
        return AuditResult(work_id=work_id)

    translation_rows = await load_final_translation_rows(session, segment_ids)
    translations = {sid: value[1] for sid, value in translation_rows.items()}

    # Regroupement par chapitre (ordre d'index) : paliers de progression et
    # parcours déterministe, indépendant de l'ordre de la requête SQL.
    chapter_rows = (
        (
            await session.execute(
                select(Chapter.id, Chapter.index, Chapter.arc_id).where(
                    Chapter.work_id == work_id
                )
            )
        )
        .all()
    )
    index_by_id = {str(cid): int(idx) for cid, idx, _ in chapter_rows}
    arc_by_chapter = {str(cid): arc_id for cid, _, arc_id in chapter_rows}
    rows_by_chapter: dict[str, list[Segment]] = {}
    for seg in segment_rows:
        rows_by_chapter.setdefault(seg.chapter_id, []).append(seg)
    ordered_ids = [cid for cid, _ in sorted(index_by_id.items(), key=lambda t: t[1])]
    total = len(ordered_ids)

    # Jauge globale : chaque controle parcourt tous les segments de l'oeuvre.
    segment_count = {cid: len(rows_by_chapter.get(cid, [])) for cid in ordered_ids}
    checks_total = 5 * len(segment_ids)
    checks_done = 0

    def _overall() -> dict[str, Any]:
        return counter(checks_done, checks_total, "segments", "audit")

    def _task(current: int, task_total: int, label: str, unit: str = "chapters") -> dict[str, Any]:
        return counter(current, task_total, unit, label)

    # G-3 : contexte **à date** par chapitre — mêmes filtres que le prompt
    # (`_present_entities_at_date`) et mêmes décisions que l'assemblage
    # (`_decision_by_entity`, plages `valid_from/to`). Les audits historiques
    # (sans ces filtres) signalaient des décisions et des alias futurs.
    chapter_context: dict[str, tuple[int, set[str], dict[str, TermDecision]]] = {}
    for cid in ordered_ids:
        chapter_index = index_by_id[cid]
        window = Window(
            work_id=work_id,
            chapter_index=chapter_index,
            segments=cast(tuple[IRSegment, ...], tuple(rows_by_chapter.get(cid, []))),
        )
        chapter_context[cid] = (
            chapter_index,
            set(_present_entities_at_date(alias_index, window, bible)),
            _decision_by_entity(bible, chapter_index),
        )

    findings: list[AuditFinding] = []
    await _report(
        progress,
        "variantes terminologiques",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "audit_checks"),
    )
    for k, cid in enumerate(ordered_ids, start=1):
        _, visible, decisions = chapter_context[cid]
        findings.extend(
            check_term_variants(
                rows_by_chapter.get(cid, []),
                translations,
                bible,
                alias_index,
                target_language,
                decisions=decisions,
                visible_entities=visible,
                source_language=source_language,
            )
        )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "variantes terminologiques",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "audit_checks"),
        )

    await _report(
        progress,
        "entités sans décision",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "audit_checks"),
    )
    seen: set[str] = set()
    for k, cid in enumerate(ordered_ids, start=1):
        _, visible, decisions = chapter_context[cid]
        findings.extend(
            check_new_entities(
                rows_by_chapter.get(cid, []),
                bible,
                alias_index,
                seen=seen,
                decided=set(decisions),
                visible_entities=visible,
            )
        )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "entités sans décision",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "audit_checks"),
        )

    await _report(
        progress, "tu/vous", 0, 1, overall=_overall(), task=_task(0, 1, "tu_vous", "steps")
    )
    for cid in ordered_ids:
        chapter_index, visible, _ = chapter_context[cid]
        findings.extend(
            check_tu_vous(
                rows_by_chapter.get(cid, []),
                translations,
                bible,
                alias_index,
                target_language,
                chapter_index=chapter_index,
                present=visible,
                source_language=source_language,
            )
        )
    checks_done += len(segment_ids)
    await _report(
        progress, "tu/vous", 1, 1, overall=_overall(), task=_task(1, 1, "tu_vous", "steps")
    )

    # Défauts déterministes `blocking` localisés (invariant 8, G-1) : la boucle
    # fermée ne doit pas ignorer un contrôle de publication bloquant (constat
    # w005 : `8000 absent` restait `flagged` après les rondes de réparation de la
    # traduction). `numbers` est le seul contrôle déterministe bloquant localisé
    # non déjà couvert par les contrôles d'audit (`term_variant`, `tu_vous`) ;
    # `names` et `tu_vous` QA restent `warning` par conception.
    await _report(
        progress,
        "nombres",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "audit_checks"),
    )
    for k, cid in enumerate(ordered_ids, start=1):
        chapter_segments = rows_by_chapter.get(cid, [])
        chapter_window = Window(
            work_id=work_id,
            chapter_index=index_by_id[cid],
            segments=cast(tuple[IRSegment, ...], tuple(chapter_segments)),
        )
        numbers_check = check_numbers(
            chapter_window, translations, source_language, target_language
        )
        if not numbers_check.passed and numbers_check.severity == CheckSeverity.BLOCKING:
            by_id = {seg.id: seg for seg in chapter_segments}
            for segment_id in numbers_check.segment_ids:
                segment = by_id.get(segment_id)
                if segment is None:
                    continue
                # Détail par segment : le contrôle rejoué sur un seul segment
                # garde un `details` stable et strictement local (la clé de
                # finding n'embarque pas les autres défauts du chapitre).
                single = Window(
                    work_id=work_id,
                    chapter_index=index_by_id[cid],
                    segments=cast(tuple[IRSegment, ...], (segment,)),
                )
                detail_check = check_numbers(
                    single, translations, source_language, target_language
                )
                findings.append(
                    AuditFinding(
                        kind="numbers",
                        segment_id=segment_id,
                        details=detail_check.details or numbers_check.details or "nombre(s) absent(s)",
                    )
                )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "nombres",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "audit_checks"),
        )

    # G-2 : stylométrie déterministe par chapitre puis par arc, z-score borné.
    profile = get_profile(target_language)
    await _report(
        progress,
        "stylométrie",
        0,
        total,
        overall=_overall(),
        task=_task(0, total, "style_metrics"),
    )
    chapter_metrics: dict[str, style.StyleMetrics] = {}
    for k, cid in enumerate(ordered_ids, start=1):
        chapter_metrics[cid] = style.chapter_style_metrics(
            rows_by_chapter.get(cid, []), translations, profile
        )
        checks_done += segment_count[cid]
        await _report(
            progress,
            "stylométrie",
            k,
            total,
            f"chapitre {index_by_id[cid]}",
            overall=_overall(),
            task=_task(k, total, "style_metrics"),
        )

    arc_rows = (
        (await session.execute(select(ArcRow.id, ArcRow.index, ArcRow.name).where(ArcRow.work_id == work_id)))
        .all()
    )
    arcs_by_index: dict[int, style.ArcStyle] = {}
    for arc_id, arc_index, arc_name in arc_rows:
        metrics = style.StyleMetrics()
        for cid, c_arc in arc_by_chapter.items():
            if str(c_arc) == str(arc_id) and cid in chapter_metrics:
                metrics = metrics.merge(chapter_metrics[cid])
        if metrics.measured:
            arcs_by_index[int(arc_index)] = style.ArcStyle(
                index=int(arc_index), name=arc_name, metrics=metrics
            )
    await _report(
        progress, "dérive stylistique", 0, 1, overall=_overall(), task=_task(0, 1, "style_drift", "steps")
    )
    drifts = style.detect_style_drift(
        [arcs_by_index[index] for index in sorted(arcs_by_index)],
        z_threshold=style.STYLE_DRIFT_Z if style_z is None else style_z,
        min_arcs=style.STYLE_DRIFT_MIN_ARCS if style_min_arcs is None else style_min_arcs,
    )
    findings.extend(style.style_drift_findings(drifts))
    await _report(
        progress, "dérive stylistique", 1, 1, overall=_overall(), task=_task(1, 1, "style_drift", "steps")
    )

    return AuditResult(
        work_id=work_id,
        findings=findings,
        segments_checked=sum(1 for s in segment_rows if s.type in TRANSLATED_TYPES),
    )
