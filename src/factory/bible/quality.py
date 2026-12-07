"""Audit de qualité des données de bible (lecture seule, avertissements).

Quatre familles de défauts expliquent l'essentiel des faux positifs de QA :

1. **plage d'alias vs occurrences** — une surface datée n'apparaît jamais dans
   sa plage, ou seulement en dehors ;
2. **validité de décision vs première occurrence** — la décision courante
   n'entre en vigueur qu'après la première apparition de l'entité ;
3. **script de la forme cible** — la forme cible emprunte des lettres d'un
   script que le profil de langue cible n'attend pas ;
4. **alias imbriqué** — un alias n'existe que comme sous-chaîne d'un mot plus
   long (``Han`` dans ``Hannah``), jamais comme mot autonome.

Aucune correction n'est faite : l'audit **signale**. Les règles linguistiques
(scripts attendus, frontières de mots) viennent exclusivement du
`LanguageProfile` ; un profil inconnu ou sans attente déclarée rend le contrôle
inerte au lieu d'inventer une règle.

Bornes : formes préfiltrées (`QUALITY_SCAN_FORMS`), segments lus
(`QUALITY_SEGMENT_SCAN_CAP`), chapitres échantillonnés
(`QUALITY_SAMPLE_CHAPTERS`), issues rendues (`QUALITY_MAX_ISSUES`). Aucun texte
source n'est renvoyé par l'API ; `truncated` signale toute borne atteinte.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

import ahocorasick
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db.orm import Chapter, Segment
from factory.languages import (
    SCRIPT_CHAR_CLASSES,
    ProfileStatus,
    alias_form_word_bounded,
    alias_match_word_bounded,
    get_profile,
)
from factory.models.bible import Bible

#: Nombre maximal de formes distinctes préfiltrées en SQL (borne aussi le
#: nombre de paramètres liés ; au-delà, `truncated` est vrai).
QUALITY_SCAN_FORMS = 200

#: Plafond de segments lus (une ligne source à la fois, jamais le corpus entier
#: en mémoire : lecture par lots).
QUALITY_SEGMENT_SCAN_CAP = 20000

#: Taille d'un lot de lecture SQL.
QUALITY_SCAN_BATCH = 200

#: Nombre maximal d'issues rendues (les counts portent sur la liste rendue).
QUALITY_MAX_ISSUES = 100

#: Nombre maximal de chapitres cités dans un échantillon.
QUALITY_SAMPLE_CHAPTERS = 5

SEVERITY_WARNING = "warning"

CODE_ALIAS_UNUSED = "alias_unused"
CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE = "occurrence_outside_alias_range"
CODE_DECISION_STARTS_AFTER_FIRST_USE = "decision_starts_after_first_use"
CODE_TARGET_FORM_FOREIGN_SCRIPT = "target_form_foreign_script"
CODE_ALIAS_NESTED_IN_LONGER_WORD = "alias_nested_in_longer_word"
CODE_TARGET_FORM_EMPTY = "target_form_empty"

#: Ordre de restitution : les défauts qui expliquent un faux positif passent
#: avant le bruit des alias simplement inutilisés.
_ISSUE_PRIORITY: dict[str, int] = {
    CODE_DECISION_STARTS_AFTER_FIRST_USE: 0,
    CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE: 1,
    CODE_TARGET_FORM_FOREIGN_SCRIPT: 2,
    CODE_ALIAS_NESTED_IN_LONGER_WORD: 3,
    CODE_TARGET_FORM_EMPTY: 4,
    CODE_ALIAS_UNUSED: 5,
}


@dataclass(frozen=True)
class QualityIssue:
    """Un défaut de donnée de bible, borné et lisible (aucun texte source)."""

    code: str
    severity: str
    entity_id: str
    canonical_form: str
    target_form: str | None
    alias_form: str | None
    chapter_from: int | None
    chapter_to: int | None
    occurrence_count: int
    sample_chapters: tuple[int, ...]
    message: str


@dataclass(frozen=True)
class QualityReport:
    """Rapport borné : issues rendues, compteurs et signal de troncature."""

    work_id: str
    issues: list[QualityIssue]
    counts_by_code: dict[str, int]
    counts_by_severity: dict[str, int]
    truncated: bool


@dataclass(frozen=True)
class _FormSpec:
    """Une surface recherchée pour une entité (canonique ou alias)."""

    form: str
    from_chapter: int | None
    to_chapter: int | None


def _is_letter(char: str) -> bool:
    return unicodedata.category(char).startswith("L")


def _expected_script_pattern(expected_scripts: Iterable[str]) -> re.Pattern[str] | None:
    """Motif des lettres admises par les scripts déclarés (None = inerte)."""
    classes = [
        SCRIPT_CHAR_CLASSES[name]
        for name in expected_scripts
        if name in SCRIPT_CHAR_CLASSES
    ]
    if not classes:
        return None
    return re.compile("[" + "".join(classes) + "]")


def foreign_script_chars(target_form: str, expected_scripts: Iterable[str]) -> list[str]:
    """Lettres de la forme cible hors des scripts attendus (ordre stable).

    Les chiffres, espaces, ponctuations et symboles ne sont jamais des
    « lettres » : ils ne déclenchent pas le contrôle. Un profil sans script
    déclaré rend une liste vide (aucune attente inventée).

    Limite assumée : le contrôle porte sur le **script**, pas sur la langue. Une
    forme latine anglaise dans une œuvre française reste latine, donc n'est pas
    signalée ; l'audit ne prétend pas détecter un emprunt lexical.
    """
    pattern = _expected_script_pattern(expected_scripts)
    if pattern is None:
        return []
    seen: list[str] = []
    for char in target_form:
        if _is_letter(char) and not pattern.match(char) and char not in seen:
            seen.append(char)
    return seen


def _sample_chapters(chapters: Iterable[int]) -> tuple[int, ...]:
    return tuple(sorted(set(chapters))[:QUALITY_SAMPLE_CHAPTERS])


def _range_label(from_chapter: int | None, to_chapter: int | None) -> str:
    if from_chapter is None and to_chapter is None:
        return "the whole work"
    if from_chapter is None:
        return f"up to chapter {to_chapter}"
    if to_chapter is None:
        return f"from chapter {from_chapter}"
    return f"chapters {from_chapter}-{to_chapter}"


def _within_range(chapter: int, from_chapter: int | None, to_chapter: int | None) -> bool:
    if from_chapter is not None and chapter < from_chapter:
        return False
    return not (to_chapter is not None and chapter > to_chapter)


def _bare_strategy(strategie: str | None) -> str:
    """Stratégie nue d'une décision persistée (`namer : keep` → `keep`).

    Les corrections du conseil portent le préfixe `council : ` : elles sont
    reconnues comme les décisions du namer (une conservation reste un `keep`
    quel que soit l'auteur qui l'a tranchée).
    """
    value = (strategie or "").strip().lower()
    for prefix in ("namer : ", "council : "):
        if value.startswith(prefix):
            value = value[len(prefix) :].strip()
    return value


def _is_identity_like(
    target_form: str, strategie: str | None, canonical_form: str
) -> bool:
    """Forme cible volontairement identique à la source (`keep`).

    Une conservation est un choix tracé (invariant 2), pas un défaut de script :
    elle ne doit jamais être signalée comme forme cible étrangère. On reconnaît
    la stratégie `keep` (préfixe `namer : ` compris) et l'égalité stricte avec
    la forme canonique.
    """
    if target_form.strip() == canonical_form.strip():
        return True
    return _bare_strategy(strategie) == "keep"


def _entity_forms(bible: Bible) -> dict[str, dict[str, _FormSpec]]:
    """Formes par entité : canonique d'abord, puis alias (la plage d'alias gagne).

    Une forme canonique sans ligne d'alias reste valable sur toute l'œuvre. Si
    une ligne d'alias porte la même surface que la canonique, sa plage
    s'applique (même convention que `bible.occurrences`).
    """
    forms: dict[str, dict[str, _FormSpec]] = {}
    for entity in bible.entities:
        if entity.canonical_form:
            forms.setdefault(entity.id, {})[entity.canonical_form] = _FormSpec(
                entity.canonical_form, None, None
            )
    for alias in bible.aliases:
        if not alias.alias_form:
            continue
        forms.setdefault(alias.entity_id, {})[alias.alias_form] = _FormSpec(
            alias.alias_form, alias.from_chapter, alias.to_chapter
        )
    return forms


def _owners_by_form(forms: dict[str, dict[str, _FormSpec]]) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for entity_id, entity_forms in forms.items():
        for form in entity_forms:
            owners.setdefault(form, set()).add(entity_id)
    return owners


async def _scan_segments(
    session: AsyncSession,
    work_id: str,
    forms: list[str],
    owners: dict[str, set[str]],
    source_language: str | None,
) -> tuple[
    dict[tuple[str, str], Counter[int]],
    dict[str, Counter[int]],
    Counter[str],
    bool,
]:
    """Balayage borné des segments : occurrences acceptées et brutes.

    Retourne `(accepted, raw, nested, truncated)` :

    - ``accepted[(entity_id, form)][chapter]`` : occurrences acceptées par
      l'automate d'alias (frontières de mots comprises) ;
    - ``raw[form][chapter]`` : occurrences brutes (sous-chaîne), y compris
      imbriquées — matière du contrôle d'alias imbriqué ;
    - ``nested[form]`` : occurrences brutes refusées par la règle de frontière.

    Le préfiltre SQL est borné ; l'automate confirme. Sans forme à chercher,
    aucun segment n'est lu.
    """
    accepted: dict[tuple[str, str], Counter[int]] = {}
    raw: dict[str, Counter[int]] = {}
    nested: Counter[str] = Counter()
    if not forms:
        return accepted, raw, nested, False

    profile = get_profile(source_language)
    word_boundaries = profile.term_rules.word_boundaries

    index = AliasIndex([(form, "") for form in forms], source_language=source_language)
    automaton = ahocorasick.Automaton()
    for form in forms:
        automaton.add_word(form, form)
    automaton.make_automaton()

    criterion = or_(
        *(Segment.source_text.contains(form, autoescape=True) for form in forms)
    )
    base = (
        select(
            Segment.id.label("segment_id"),
            Segment.source_text.label("source_text"),
            Chapter.index.label("chapter_index"),
        )
        .select_from(Segment)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .where(Chapter.work_id == work_id, criterion)
        .order_by(Chapter.index, Segment.index, Segment.id)
    )

    truncated = False
    scanned = 0
    while scanned < QUALITY_SEGMENT_SCAN_CAP:
        batch = min(QUALITY_SCAN_BATCH, QUALITY_SEGMENT_SCAN_CAP - scanned)
        rows = (await session.execute(base.limit(batch).offset(scanned))).all()
        if not rows:
            break
        scanned += len(rows)
        for row in rows:
            text = str(row.source_text)
            chapter_index = int(row.chapter_index)
            for match in index.iter_matches(text):
                for entity_id in owners.get(match.form, ()):
                    counts = accepted.setdefault(
                        (entity_id, match.form), Counter()
                    )
                    counts[chapter_index] += 1
            for end, form in automaton.iter(text):
                start = end - len(form) + 1
                raw.setdefault(form, Counter())[chapter_index] += 1
                requires_boundaries = alias_match_word_bounded(
                    form, word_boundaries=word_boundaries
                )
                if requires_boundaries and not alias_form_word_bounded(
                    text, form, start
                ):
                    nested[form] += 1
        if len(rows) < batch:
            break
    if scanned >= QUALITY_SEGMENT_SCAN_CAP:
        more = (
            await session.execute(base.limit(1).offset(QUALITY_SEGMENT_SCAN_CAP))
        ).first()
        truncated = more is not None
    return accepted, raw, nested, truncated


def _first_occurrence_chapters(
    accepted: dict[tuple[str, str], Counter[int]],
) -> dict[str, int]:
    first: dict[str, int] = {}
    for (entity_id, _form), counts in accepted.items():
        if not counts:
            continue
        chapter = min(counts)
        if entity_id not in first or chapter < first[entity_id]:
            first[entity_id] = chapter
    return first


def _build_issues(
    bible: Bible,
    source_language: str | None,
    target_language: str | None,
    forms_by_entity: dict[str, dict[str, _FormSpec]],
    accepted: dict[tuple[str, str], Counter[int]],
    raw: dict[str, Counter[int]],
    nested: Counter[str],
    scanned_forms: set[str],
    shared_forms: set[str],
    absence_reliable: bool,
) -> list[QualityIssue]:
    profile = get_profile(source_language)
    boundaried_source = (
        profile.status is not ProfileStatus.IDENTITY
        and profile.term_rules.word_boundaries
    )
    target_profile = get_profile(target_language)
    decisions = {decision.entity_id: decision for decision in bible.decisions}
    first_occurrence = _first_occurrence_chapters(accepted)

    issues: list[QualityIssue] = []
    for entity in bible.entities:
        decision = decisions.get(entity.id)
        target_form = decision.target_form if decision is not None else None
        entity_forms = forms_by_entity.get(entity.id, {})
        declared_aliases = {
            alias.alias_form for alias in bible.aliases if alias.entity_id == entity.id
        }

        # Un balayage tronqué ne couvre pas tout le corpus : toute conclusion
        # d'absence (« jamais dans la plage », « seulement en dehors », « toujours
        # imbriqué ») serait un faux positif. On les tait et `truncated` le dit.
        for form, spec in (
            sorted(entity_forms.items()) if absence_reliable else ()
        ):
            if form not in declared_aliases or form not in scanned_forms:
                continue
            shared = form in shared_forms
            counts = accepted.get((entity.id, form), Counter())
            accepted_total = sum(counts.values())
            raw_total = sum(raw.get(form, Counter()).values())
            nested_total = nested.get(form, 0)

            if accepted_total == 0 and raw_total == 0:
                issues.append(
                    QualityIssue(
                        code=CODE_ALIAS_UNUSED,
                        severity=SEVERITY_WARNING,
                        entity_id=entity.id,
                        canonical_form=entity.canonical_form,
                        target_form=target_form,
                        alias_form=form,
                        chapter_from=spec.from_chapter,
                        chapter_to=spec.to_chapter,
                        occurrence_count=0,
                        sample_chapters=(),
                        message=(
                            f"Alias '{form}' has no occurrence in "
                            f"{_range_label(spec.from_chapter, spec.to_chapter)}."
                        ),
                    )
                )
                continue
            if (
                not shared
                and accepted_total == 0
                and boundaried_source
                and nested_total > 0
            ):
                issues.append(
                    QualityIssue(
                        code=CODE_ALIAS_NESTED_IN_LONGER_WORD,
                        severity=SEVERITY_WARNING,
                        entity_id=entity.id,
                        canonical_form=entity.canonical_form,
                        target_form=target_form,
                        alias_form=form,
                        chapter_from=spec.from_chapter,
                        chapter_to=spec.to_chapter,
                        occurrence_count=nested_total,
                        sample_chapters=_sample_chapters(raw.get(form, Counter())),
                        message=(
                            f"Alias '{form}' only occurs inside longer words."
                        ),
                    )
                )
                continue
            if accepted_total == 0:
                continue
            inside = {
                chapter: count
                for chapter, count in counts.items()
                if _within_range(chapter, spec.from_chapter, spec.to_chapter)
            }
            # Une surface partagée par plusieurs entités ne permet pas
            # d'attribuer une occurrence hors plage à une déclaration précise :
            # on s'abstient plutôt que de signaler la mauvaise entité.
            if not shared and not inside:
                issues.append(
                    QualityIssue(
                        code=CODE_OCCURRENCE_OUTSIDE_ALIAS_RANGE,
                        severity=SEVERITY_WARNING,
                        entity_id=entity.id,
                        canonical_form=entity.canonical_form,
                        target_form=target_form,
                        alias_form=form,
                        chapter_from=spec.from_chapter,
                        chapter_to=spec.to_chapter,
                        occurrence_count=accepted_total,
                        sample_chapters=_sample_chapters(counts),
                        message=(
                            f"Alias '{form}' only occurs outside "
                            f"{_range_label(spec.from_chapter, spec.to_chapter)}."
                        ),
                    )
                )

        if decision is None:
            continue
        first_chapter = first_occurrence.get(entity.id)
        if (
            decision.valid_from_chapter is not None
            and first_chapter is not None
            and decision.valid_from_chapter > first_chapter
        ):
            issues.append(
                QualityIssue(
                    code=CODE_DECISION_STARTS_AFTER_FIRST_USE,
                    severity=SEVERITY_WARNING,
                    entity_id=entity.id,
                    canonical_form=entity.canonical_form,
                    target_form=decision.target_form,
                    alias_form=None,
                    chapter_from=first_chapter,
                    chapter_to=decision.valid_from_chapter,
                    occurrence_count=1,
                    sample_chapters=(first_chapter,),
                    message=(
                        f"Decision is valid from chapter "
                        f"{decision.valid_from_chapter} but the entity first "
                        f"appears in chapter {first_chapter}."
                    ),
                )
            )

        if not decision.target_form.strip():
            issues.append(
                QualityIssue(
                    code=CODE_TARGET_FORM_EMPTY,
                    severity=SEVERITY_WARNING,
                    entity_id=entity.id,
                    canonical_form=entity.canonical_form,
                    target_form=decision.target_form,
                    alias_form=None,
                    chapter_from=None,
                    chapter_to=None,
                    occurrence_count=0,
                    sample_chapters=(),
                    message="Target form is empty.",
                )
            )
            continue

        if _is_identity_like(
            decision.target_form, decision.strategie, entity.canonical_form
        ):
            continue

        foreign = foreign_script_chars(
            decision.target_form, target_profile.expected_scripts
        )
        if foreign:
            issues.append(
                QualityIssue(
                    code=CODE_TARGET_FORM_FOREIGN_SCRIPT,
                    severity=SEVERITY_WARNING,
                    entity_id=entity.id,
                    canonical_form=entity.canonical_form,
                    target_form=decision.target_form,
                    alias_form=None,
                    chapter_from=None,
                    chapter_to=None,
                    occurrence_count=len(foreign),
                    sample_chapters=(),
                    message=(
                        "Target form contains characters outside the expected "
                        f"script(s): {' '.join(foreign)}."
                    ),
                )
            )
    return issues


def _sort_key(issue: QualityIssue) -> tuple[int, str, str, str]:
    return (
        _ISSUE_PRIORITY.get(issue.code, len(_ISSUE_PRIORITY)),
        issue.canonical_form,
        issue.alias_form or "",
        issue.code,
    )


async def audit_bible_quality(
    session: AsyncSession,
    work_id: str,
    source_language: str | None,
    target_language: str | None,
    bible: Bible,
) -> QualityReport:
    """Audit borné et en lecture seule de la qualité des données de bible."""
    forms_by_entity = _entity_forms(bible)
    owners = _owners_by_form(forms_by_entity)
    all_forms = sorted({form for forms in forms_by_entity.values() for form in forms})
    scanned = all_forms[:QUALITY_SCAN_FORMS]
    truncated = len(all_forms) > len(scanned)

    accepted, raw, nested, scan_truncated = await _scan_segments(
        session, work_id, scanned, owners, source_language
    )
    truncated = truncated or scan_truncated
    shared_forms = {form for form, forms in owners.items() if len(forms) > 1}

    issues = _build_issues(
        bible,
        source_language,
        target_language,
        forms_by_entity,
        accepted,
        raw,
        nested,
        set(scanned),
        shared_forms,
        not scan_truncated,
    )
    issues.sort(key=_sort_key)
    if len(issues) > QUALITY_MAX_ISSUES:
        issues = issues[:QUALITY_MAX_ISSUES]
        truncated = True

    counts_by_code = dict(Counter(issue.code for issue in issues))
    counts_by_severity = dict(Counter(issue.severity for issue in issues))
    return QualityReport(
        work_id=work_id,
        issues=issues,
        counts_by_code=counts_by_code,
        counts_by_severity=counts_by_severity,
        truncated=truncated,
    )
