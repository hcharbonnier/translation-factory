"""Pre-pass, nomenclature: mechanical terminology candidates.

Strategy per source language (`nomenclature` profile):
- `pinyin` (zh): pinyin romanization, family name first, semantic tables;
- `hepburn` (ja): Hepburn romanization via pykakasi (lazy import); the readings
  of proper names are arbitrary in Japanese, the LLM review (judge -> council),
  informed by its prompt, is the confirmation pass;
- `identity` (others): no mechanical rule proposes a form, the entity remains
  explicitly undecided until an editorial decision (never a silent keeping
  turned into mandatory terminology).

Since D-N2, the mechanical form is a **candidate** (indicative form + bounded
list of variants): the normal pre-pass never persists it as a decision. Only the
degraded fallback, when the `namer` role prompt is absent, persists the
mechanical proposals (explicit and visible load). A persisted proposal remains
justified (strategy + justification).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import TermDecision
from factory.languages import get_profile
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.prepass.reduce import ResolvedEntity, entity_id

PLACE_GENERIC: dict[str, str] = {
    "城": "ville",
    "山": "mont",
    "谷": "vallée",
    "宫": "palais",
    "楼": "tour",
    "殿": "salle",
    "寺": "temple",
    "门": "porte",
    "村": "village",
    "镇": "bourg",
    "国": "pays",
    "海": "mer",
    "湖": "lac",
    "河": "rivière",
    "林": "forêt",
    "岛": "île",
    "峰": "sommet",
    "洞": "grotte",
    "原": "plaine",
    "关": "col",
}

FACTION_SUFFIX: dict[str, str] = {
    "宗": "Secte",
    "派": "École",
    "门": "Secte",
    "府": "Clan",
    "家族": "Clan",
    "帮": "Guilde",
    "教": "Culte",
    "盟": "Alliance",
    "阁": "Pavillon",
}

TECHNIQUE_SUFFIX: dict[str, str] = {
    "术": "Technique",
    "诀": "Formule",
    "法": "Méthode",
    "功": "Art",
    "气": "Qi",
}

TITLE_SEMANTIC: dict[str, str] = {
    "剑圣": "Saint de l'Épée",
    "剑仙": "Immortel de l'Épée",
    "宗主": "Maître de la Secte",
    "掌门": "Maître de la Secte",
    "皇帝": "Empereur",
    "王爷": "Prince",
    "仙人": "Immortel",
    "老祖": "Ancêtre",
}

#: Version of the mechanical candidate generator: enters the naming idempotency
#: key, like the input format version. A change in the order or content of the
#: candidates replays the naming.
MECHANICAL_CANDIDATE_VERSION = 1

#: Hard cap of the candidate list (default form included): bounds the namer
#: payload and the idempotency key. The list remains deterministic.
MECHANICAL_CANDIDATES_MAX = 8


@dataclass(frozen=True)
class NomenclatureProposal:
    """Mechanical proposal, possibly undecided (D-N1)."""

    entity: ResolvedEntity
    target_form: str | None
    strategie: str | None = None
    justification: str | None = None
    mechanical_form: str | None = None


@dataclass(frozen=True)
class NomenclatureDecision(NomenclatureProposal):
    """Complete decision, the only one eligible for persistence and review.

    `confidence`: confidence declared by the `namer` role (`None` for mechanical
    decisions -- the risk routing of the review then ignores it).
    `mechanical_form`: automatic **indicative** romanization of the source
    profile (D-N2 level 1) -- `None` when no rule produced a form, i.e. a purely
    editorial decision; for a mechanical decision, it equals the settled form.
    """

    target_form: str
    strategie: str
    justification: str
    confidence: float | None = None


def _mechanical_decision(
    entity: ResolvedEntity, form: str, strategie: str, justification: str
) -> NomenclatureDecision:
    """Mechanical decision: the form produced by the profile is also the
    indicative `mechanical_form` (D-N2 level 1)."""
    return NomenclatureDecision(
        entity=entity,
        target_form=form,
        strategie=strategie,
        justification=justification,
        mechanical_form=form,
    )


# Kept only to recognize old bibles during the migration.
IDENTITY_STRATEGY = "identité"


def decided_decisions(
    proposals: list[NomenclatureProposal],
) -> list[NomenclatureDecision]:
    """Filter the actually settled proposals, without forced non-decision."""
    decisions: list[NomenclatureDecision] = []
    for proposal in proposals:
        if isinstance(proposal, NomenclatureDecision):
            decisions.append(proposal)
        elif (
            proposal.target_form is not None
            and proposal.strategie is not None
            and proposal.justification is not None
        ):
            decisions.append(
                NomenclatureDecision(
                    entity=proposal.entity,
                    target_form=proposal.target_form,
                    strategie=proposal.strategie,
                    justification=proposal.justification,
                    mechanical_form=proposal.mechanical_form,
                )
            )
    return decisions


def _pinyin_spaced(zh: str) -> str:
    """Family name first, given names romanized without space (林黛玉 -> Lin Daiyu)."""
    if len(zh) <= 1:
        return _pinyin_nospace(zh)
    return f"{_pinyin_nospace(zh[0])} {_pinyin_nospace(zh[1:])}"


def _pinyin_nospace(zh: str) -> str:
    from pypinyin import Style, lazy_pinyin

    joined = "".join(lazy_pinyin(zh, style=Style.NORMAL))
    return joined.capitalize()


def _hepburn_spaced(ja: str) -> str:
    """Hepburn romanization word by word, each word capitalized (田中太郎 -> Tanaka Tarou).

    Warning: the readings of Japanese proper names are arbitrary -- the produced
    form is an automatic proposal, to be confirmed by the LLM review (judge ->
    council), which is informed by its system prompt.
    """
    from pykakasi import kakasi

    words = [
        item["hepburn"]
        for item in kakasi().convert(ja)  # type: ignore[no-untyped-call]
        if item["hepburn"].strip()
    ]
    return " ".join(w.capitalize() for w in words)


def _hepburn_nospace(ja: str) -> str:
    return _hepburn_spaced(ja).replace(" ", "")


def _place(zh: str) -> tuple[str, str, str]:
    for generic_zh, generic_fr in PLACE_GENERIC.items():
        if zh.endswith(generic_zh) and len(zh) > len(generic_zh):
            proper = zh[: -len(generic_zh)]
            return f"{_pinyin_nospace(proper)} ({generic_fr})", "pinyin + générique traduit", (
                "Lieu : romanisation pinyin du nom propre + générique traduit."
            )
    return _pinyin_nospace(zh), "romanisation", "Lieu : romanisation pinyin sans espace."


def _suffixed(zh: str, suffixes: dict[str, str]) -> tuple[str, str, str]:
    for suffix_zh, suffix_fr in suffixes.items():
        if zh.endswith(suffix_zh) and len(zh) > len(suffix_zh):
            proper = zh[: -len(suffix_zh)]
            return f"{suffix_fr} de {_pinyin_nospace(proper)}", "sémantique stable", (
                f"Sémantique stable : suffixe « {suffix_zh} » traduit, nom propre romanisé."
            )
    return _pinyin_nospace(zh), "romanisation", "Romanisation pinyin (aucun suffixe connu)."


def _decide_hepburn(entity: ResolvedEntity) -> NomenclatureDecision:
    """Japanese strategy: Hepburn romanization (characters spaced, others joined).

    No Japanese semantic table at first: factions/techniques/titles are
    romanized; the LLM review (judge -> council) is the correction pass, informed
    to check the readings of proper names.
    """
    ja = entity.canonical_form
    justification = (
        "Romanisation Hepburn automatique (pykakasi) ; lecture des noms propres "
        "arbitraire en japonais, à confirmer par la revue LLM."
    )
    if entity.type == EntityType.CHARACTER:
        return _mechanical_decision(entity, _hepburn_spaced(ja), "hepburn", justification)
    return _mechanical_decision(entity, _hepburn_nospace(ja), "hepburn", justification)


def decide(entity: ResolvedEntity, source_language: str = "zh-s") -> NomenclatureProposal:
    profile = get_profile(source_language)
    if profile.nomenclature == "hepburn":
        return _decide_hepburn(entity)
    if profile.nomenclature != "pinyin":
        return NomenclatureProposal(
            entity=entity,
            target_form=None,
            mechanical_form=None,
        )
    zh = entity.canonical_form
    match entity.type:
        case EntityType.CHARACTER:
            return _mechanical_decision(
                entity,
                _pinyin_spaced(zh),
                "pinyin (nom de famille d'abord)",
                "Personnage : romanisation pinyin sans ton, nom de famille d'abord.",
            )
        case EntityType.PLACE:
            fr, strat, just = _place(zh)
            return _mechanical_decision(entity, fr, strat, just)
        case EntityType.FACTION:
            fr, strat, just = _suffixed(zh, FACTION_SUFFIX)
            return _mechanical_decision(entity, fr, strat, just)
        case EntityType.TECHNIQUE:
            fr, strat, just = _suffixed(zh, TECHNIQUE_SUFFIX)
            return _mechanical_decision(entity, fr, strat, just)
        case EntityType.TITLE:
            if zh in TITLE_SEMANTIC:
                return _mechanical_decision(
                    entity, TITLE_SEMANTIC[zh], "sémantique stable", "Titre : traduction sémantique."
                )
            return _mechanical_decision(
                entity, _pinyin_nospace(zh), "romanisation", "Titre : romanisation pinyin."
            )
        case _:
            return _mechanical_decision(
                entity, _pinyin_nospace(zh), "romanisation", "Entité : romanisation pinyin."
            )


def _pinyin_given_first(zh: str) -> str:
    """Given name first (林黛玉 -> Daiyu Lin): an order variant, never a default."""
    if len(zh) <= 1:
        return _pinyin_nospace(zh)
    return f"{_pinyin_nospace(zh[1:])} {_pinyin_nospace(zh[0])}"


def _pinyin_syllables_spaced(zh: str) -> str:
    """Syllables separated by spaces (洛阳 -> Luo Yang), a spacing variant."""
    from pypinyin import Style, lazy_pinyin

    return " ".join(
        part.capitalize() for part in lazy_pinyin(zh, style=Style.NORMAL) if part
    )


def _dedupe_capped(forms: list[str]) -> list[str]:
    """Deduplicate while preserving order, then cap to `MECHANICAL_CANDIDATES_MAX`."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in forms:
        form = raw.strip()
        if not form or form in seen:
            continue
        seen.add(form)
        out.append(form)
        if len(out) >= MECHANICAL_CANDIDATES_MAX:
            break
    return out


def mechanical_candidates(
    entity: ResolvedEntity, source_language: str = "zh-s"
) -> list[str]:
    """Bounded mechanical candidates for an entity (D-N2, **indicative** form).

    The default form (that of `decide`) comes first, followed by deterministic
    order and spacing variants: family name first or given name first
    (characters), with or without spaces. Profiles without transliteration
    (`identity`) return an empty list: no mechanical decision exists.

    The result is deduplicated and capped to `MECHANICAL_CANDIDATES_MAX`. It is
    fully deterministic for a given entity, type and profile; it is a
    **candidate**, never a decision persisted in the normal path.
    """
    profile = get_profile(source_language)
    if profile.nomenclature not in ("pinyin", "hepburn"):
        return []
    proposal = decide(entity, source_language)
    default = proposal.target_form
    forms: list[str] = [default] if default else []
    if profile.nomenclature == "pinyin":
        zh = entity.canonical_form
        forms.append(_pinyin_nospace(zh))
        if entity.type == EntityType.CHARACTER:
            forms.extend(
                [
                    _pinyin_spaced(zh),
                    _pinyin_given_first(zh),
                    _pinyin_given_first(zh).replace(" ", ""),
                    f"{_pinyin_nospace(zh[0])}{_pinyin_nospace(zh[1:])}"
                    if len(zh) > 1
                    else _pinyin_nospace(zh),
                ]
            )
        else:
            forms.append(_pinyin_syllables_spaced(zh))
    else:
        ja = entity.canonical_form
        forms.extend([_hepburn_spaced(ja), _hepburn_nospace(ja)])
        if entity.type == EntityType.CHARACTER:
            words = _hepburn_spaced(ja).split()
            if len(words) > 1:
                forms.extend([" ".join(reversed(words)), "".join(reversed(words))])
    return _dedupe_capped(forms)


def collision_rank_note(form: str, rank: int, total: int) -> str:
    """Internal marking of a target form collision (w002/w003).

    Carried by the `justification` only: the target form remains intact (it
    enters the translation prompt and the export), the rank is deterministic
    (`-frequency`, then canonical form on the caller side).
    """
    return (
        f"collision de forme cible « {form} » : {total} entité(s) la "
        f"partagent ; marquage interne (rang {rank}/{total})"
    )


def disambiguate_collisions(
    proposals: list[NomenclatureProposal],
) -> list[NomenclatureProposal]:
    """Mark **explicitly** the target form collisions (w002, point 3).

    Two distinct entities may produce the same mechanical form (小明 and
    肖明 -> "Xiao Ming"). The target form remains **unchanged**: it is rendered
    as-is in the translation prompt (`context.assembler`) and checked by the QA,
    so no marking must enter it. The marking is carried by the `justification`,
    internal to the decisions and to the admin display (it enters neither the
    translation prompt nor the exported text).

    Each member of the group receives its deterministic rank (`-frequency`, then
    canonical form): the form identity is signaled, never silent. Undecided
    proposals and unique forms are returned unchanged; the input order is
    preserved.
    """
    by_form: dict[str, list[int]] = {}
    for index, proposal in enumerate(proposals):
        if proposal.target_form:
            by_form.setdefault(proposal.target_form, []).append(index)
    adjusted = list(proposals)
    for form, indices in sorted(by_form.items()):
        if len(indices) < 2:
            continue
        ordered = sorted(
            indices,
            key=lambda i: (
                -proposals[i].entity.frequency,
                proposals[i].entity.canonical_form,
            ),
        )
        total = len(ordered)
        for rank, index in enumerate(ordered, start=1):
            justification = proposals[index].justification or ""
            note = collision_rank_note(form, rank, total)
            separator = " ; " if justification else ""
            adjusted[index] = replace(
                proposals[index],
                justification=f"{justification}{separator}{note}",
            )
    return adjusted


def build_decisions(
    entities: list[ResolvedEntity], source_language: str = "zh-s"
) -> list[NomenclatureProposal]:
    """Proposals in decreasing frequency order (entities already sorted).

    Target form collisions are disambiguated by an explicit marking
    (`disambiguate_collisions`, w002 point 3): never two distinct entities with
    the same bare form.
    """
    return disambiguate_collisions([decide(e, source_language) for e in entities])


async def persist_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureProposal]
) -> None:
    """Persist only the settled decisions (append-only, idempotent)."""
    for d in decided_decisions(decisions):
        eid = entity_id(work.id, d.entity.canonical_form)
        existing = (
            (
                await session.execute(
                    select(TermDecision).where(
                        TermDecision.entity_id == eid, TermDecision.version == 1
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            continue
        session.add(
            TermDecision(
                entity_id=eid,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.entity.first_chapter,
                version=1,
                auteur="nomenclature",
                confidence=d.confidence,
            )
        )
    await session.flush()
