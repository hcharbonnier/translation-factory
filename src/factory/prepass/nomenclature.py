"""Pré-passe, nomenclature : candidats mécaniques de terminologie.

Stratégie par langue source (profil ``nomenclature``) :
- ``pinyin`` (zh) : romanisation pinyin, nom de famille d'abord, tables sémantiques ;
- ``hepburn`` (ja) : romanisation Hepburn via pykakasi (import paresseux) ; les
  lectures des noms propres sont arbitraires en japonais, la revue LLM (judge →
  council), informée par son prompt, est la passe de confirmation ;
- ``identity`` (autres) : aucune règle mécanique ne propose de forme, l'entité
  reste explicitement non décidée jusqu'à une décision éditoriale (jamais une
  conservation silencieuse transformée en terminologie obligatoire).

Depuis D-N2, la forme mécanique est un **candidat** (forme indicative + liste
bornée de variantes) : le pré-passe normale ne la persiste jamais comme décision.
Seul le repli dégradé, quand le prompt du rôle ``namer`` est absent, persiste les
propositions mécaniques (charge explicite et visible). Une proposition persistée
reste justifiée (stratégie + justification).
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

#: Version du générateur de candidats mécaniques : entre dans la clé
#: d'idempotence du nommage, au même titre que la version de format d'entrée.
#: Une modification de l'ordre ou du contenu des candidats rejoue le nommage.
MECHANICAL_CANDIDATE_VERSION = 1

#: Plafond dur de la liste de candidats (forme par défaut incluse) : borne le
#: payload du namer et la clé d'idempotence. La liste reste déterministe.
MECHANICAL_CANDIDATES_MAX = 8


@dataclass(frozen=True)
class NomenclatureProposal:
    """Proposition mécanique, éventuellement non décidée (D-N1)."""

    entity: ResolvedEntity
    target_form: str | None
    strategie: str | None = None
    justification: str | None = None
    mechanical_form: str | None = None


@dataclass(frozen=True)
class NomenclatureDecision(NomenclatureProposal):
    """Décision complète, seule éligible à persistance et revue.

    `confidence` : confiance déclarée par le rôle `namer` (`None` pour les
    décisions mécaniques — le routage par risque de la revue l'ignore alors).
    `mechanical_form` : romanisation automatique **indicative** du profil source
    (D-N2 niveau 1) — `None` quand aucune règle n'a produit de forme, i.e. une
    décision purement éditoriale ; pour une décision mécanique, elle vaut la
    forme tranchée.
    """

    target_form: str
    strategie: str
    justification: str
    confidence: float | None = None


def _mechanical_decision(
    entity: ResolvedEntity, form: str, strategie: str, justification: str
) -> NomenclatureDecision:
    """Décision mécanique : la forme produite par le profil est aussi la forme
    indicative `mechanical_form` (D-N2 niveau 1)."""
    return NomenclatureDecision(
        entity=entity,
        target_form=form,
        strategie=strategie,
        justification=justification,
        mechanical_form=form,
    )


# Conservé uniquement pour reconnaître les anciennes bibles lors de la migration.
IDENTITY_STRATEGY = "identité"


def decided_decisions(
    proposals: list[NomenclatureProposal],
) -> list[NomenclatureDecision]:
    """Filtre les propositions réellement tranchées, sans non-décision forcée."""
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
    """Nom de famille d'abord, prénoms romanisés sans espace (林黛玉 → Lin Daiyu)."""
    if len(zh) <= 1:
        return _pinyin_nospace(zh)
    return f"{_pinyin_nospace(zh[0])} {_pinyin_nospace(zh[1:])}"


def _pinyin_nospace(zh: str) -> str:
    from pypinyin import Style, lazy_pinyin

    joined = "".join(lazy_pinyin(zh, style=Style.NORMAL))
    return joined.capitalize()


def _hepburn_spaced(ja: str) -> str:
    """Romanisation Hepburn mot à mot, chaque mot capitalisé (田中太郎 → Tanaka Tarou).

    Attention : les lectures des noms propres japonais sont arbitraires — la forme
    produite est une proposition automatique, à confirmer par la revue LLM (judge →
    council), qui en est informée par son prompt système.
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
    """Stratégie japonaise : romanisation Hepburn (personnages espacés, autres jointifs).

    Aucune table sémantique japonaise au départ : factions/techniques/titres sont
    romanisés ; la revue LLM (judge → council) est la passe de correction, informée
    de vérifier les lectures des noms propres.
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
    """Prénom d'abord (林黛玉 → Daiyu Lin) : variante d'ordre, jamais un défaut."""
    if len(zh) <= 1:
        return _pinyin_nospace(zh)
    return f"{_pinyin_nospace(zh[1:])} {_pinyin_nospace(zh[0])}"


def _pinyin_syllables_spaced(zh: str) -> str:
    """Syllabes séparées par des espaces (洛阳 → Luo Yang), variante d'espacement."""
    from pypinyin import Style, lazy_pinyin

    return " ".join(
        part.capitalize() for part in lazy_pinyin(zh, style=Style.NORMAL) if part
    )


def _dedupe_capped(forms: list[str]) -> list[str]:
    """Déduplique en préservant l'ordre, puis borne à `MECHANICAL_CANDIDATES_MAX`."""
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
    """Candidats mécaniques bornés pour une entité (D-N2, forme **indicative**).

    La forme par défaut (celle de `decide`) vient en tête, suivie de variantes
    déterministes d'ordre et d'espacement : nom de famille d'abord ou prénom
    d'abord (personnages), avec ou sans espaces. Les profils sans translittération
    (``identity``) rendent une liste vide : aucune décision mécanique n'existe.

    Le résultat est dédupliqué et plafonné à `MECHANICAL_CANDIDATES_MAX`. Il est
    entièrement déterministe pour une entité, un type et un profil donnés ; c'est
    un **candidat**, jamais une décision persistée dans le chemin normal.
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
    """Marquage interne d'une collision de forme cible (w002/w003).

    Porté par la `justification` uniquement : la forme cible reste intacte (elle
    entre dans le prompt de traduction et l'export), le rang est déterministe
    (`-fréquence`, puis forme canonique côté appelant).
    """
    return (
        f"collision de forme cible « {form} » : {total} entité(s) la "
        f"partagent ; marquage interne (rang {rank}/{total})"
    )


def disambiguate_collisions(
    proposals: list[NomenclatureProposal],
) -> list[NomenclatureProposal]:
    """Marque **explicitement** les collisions de forme cible (w002, point 3).

    Deux entités distinctes peuvent produire la même forme mécanique (小明 et
    肖明 → « Xiao Ming »). La forme cible reste **inchangée** : elle est rendue
    telle quelle dans le prompt de traduction (`context.assembler`) et contrôlée
    par la QA, donc aucun marquage ne doit y entrer. Le marquage est porté par la
    `justification`, interne aux décisions et à l'affichage admin (elle n'entre
    ni dans le prompt de traduction, ni dans le texte exporté).

    Chaque membre du groupe reçoit son rang déterministe (`-fréquence`, puis
    forme canonique) : l'identité de forme est signalée, jamais silencieuse. Les
    propositions non tranchées et les formes uniques sont rendues inchangées ;
    l'ordre d'entrée est préservé.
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
    """Propositions dans l'ordre décroissant de fréquence (entités déjà triées).

    Les collisions de forme cible sont désambiguïsées par un marquage explicite
    (`disambiguate_collisions`, w002 point 3) : jamais deux entités distinctes
    avec la même forme nue.
    """
    return disambiguate_collisions([decide(e, source_language) for e in entities])


async def persist_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureProposal]
) -> None:
    """Persiste uniquement les décisions tranchées (append-only, idempotent)."""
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
