"""Pré-passe, nomenclature : décisions de terminologie par ordre de fréquence.

Stratégie par langue source (profil ``nomenclature``) :
- ``pinyin`` (zh) : romanisation pinyin, nom de famille d'abord, tables sémantiques ;
- ``hepburn`` (ja) : romanisation Hepburn via pykakasi (import paresseux) ; les
  lectures des noms propres sont arbitraires en japonais — la revue LLM (judge →
  council), informée par son prompt, est la passe de confirmation ;
- ``identity`` (autres) : la forme canonique est conservée telle quelle — la revue
  LLM (judge/council) reste la passe de correction.
Chaque décision est justifiée (stratégie + justification) — critère de sortie M1.
"""

from __future__ import annotations

from dataclasses import dataclass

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


@dataclass(frozen=True)
class NomenclatureDecision:
    entity: ResolvedEntity
    target_form: str
    strategie: str
    justification: str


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
        return NomenclatureDecision(entity, _hepburn_spaced(ja), "hepburn", justification)
    return NomenclatureDecision(entity, _hepburn_nospace(ja), "hepburn", justification)


def decide(entity: ResolvedEntity, source_language: str = "zh-s") -> NomenclatureDecision:
    profile = get_profile(source_language)
    if profile.nomenclature == "hepburn":
        return _decide_hepburn(entity)
    if profile.nomenclature != "pinyin":
        return NomenclatureDecision(
            entity,
            entity.canonical_form,
            "identité",
            "Romanisation non nécessaire : la forme source est conservée telle quelle.",
        )
    zh = entity.canonical_form
    match entity.type:
        case EntityType.CHARACTER:
            return NomenclatureDecision(
                entity,
                _pinyin_spaced(zh),
                "pinyin (nom de famille d'abord)",
                "Personnage : romanisation pinyin sans ton, nom de famille d'abord.",
            )
        case EntityType.PLACE:
            fr, strat, just = _place(zh)
            return NomenclatureDecision(entity, fr, strat, just)
        case EntityType.FACTION:
            fr, strat, just = _suffixed(zh, FACTION_SUFFIX)
            return NomenclatureDecision(entity, fr, strat, just)
        case EntityType.TECHNIQUE:
            fr, strat, just = _suffixed(zh, TECHNIQUE_SUFFIX)
            return NomenclatureDecision(entity, fr, strat, just)
        case EntityType.TITLE:
            if zh in TITLE_SEMANTIC:
                return NomenclatureDecision(
                    entity, TITLE_SEMANTIC[zh], "sémantique stable", "Titre : traduction sémantique."
                )
            return NomenclatureDecision(
                entity, _pinyin_nospace(zh), "romanisation", "Titre : romanisation pinyin."
            )
        case _:
            return NomenclatureDecision(
                entity, _pinyin_nospace(zh), "romanisation", "Entité : romanisation pinyin."
            )


def build_decisions(
    entities: list[ResolvedEntity], source_language: str = "zh-s"
) -> list[NomenclatureDecision]:
    """Décisions dans l'ordre décroissant de fréquence (entités déjà triées)."""
    return [decide(e, source_language) for e in entities]


async def persist_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureDecision]
) -> None:
    """Persiste les décisions de version 1 (append-only : idempotent, pas de doublon)."""
    for d in decisions:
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
            )
        )
    await session.flush()
