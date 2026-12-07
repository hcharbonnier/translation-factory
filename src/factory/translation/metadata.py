"""Étape « métadonnées » (E-4) : titre et auteur de l'œuvre en langue cible.

Le titre des chapitres est un segment `title` traduit par le pipeline normal ;
le titre **de l'œuvre** et la ligne d'auteur passent par cette étape dédiée
(un appel LLM structuré, rôle `translator`) dont la sortie alimente les
métadonnées DC de l'export. Prompt en code, versionné (`METADATA_PROMPT_VERSION`) ;
la clé d'idempotence inclut le hash des sources et l'empreinte du prompt
(invariant 6) — une édition du prompt re-joue exactement l'étape, un re-run
sans changement ne rappelle pas le modèle.

L'export est **hors LLM** (invariant 7) : il préfère la décision de bible du
titre de l'œuvre quand elle existe, puis lit la forme cible persistée
(`db.persist.latest_work_metadata`), avec repli sur la source.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.roles import ModelsConfig
from factory.models.bible import TermDecision
from factory.models.ir import source_hash
from factory.qa.metadata_checks import (
    check_metadata_numbers,
    repair_metadata_numbers,
    title_decision,
)

logger = logging.getLogger(__name__)

#: Version du prompt en code — toute édition du texte ci-dessous la change.
METADATA_PROMPT_VERSION = "e4-2"

METADATA_PROMPT = """\
Tu es traducteur de métadonnées éditoriales d'une web-novel.

On te donne le titre de l'œuvre et la ligne d'auteur dans la langue source.
Produis :
- `title` : le titre de l'œuvre en {target_language}, adapté éditorialement
  (pas une translittération mécanique si une forme établie existe) ;
- `author` : la ligne d'auteur en {target_language} (translittération usuelle
  du nom, sans titre de civilité ajouté).

Règles contraignantes sur les nombres et quantités :
- préserve exactement les nombres et les quantités : aucun arrondi, aucune
  conversion d'unité, aucune requalification d'échelle ;
- un numéral idéographique se rend avec sa valeur exacte : 万 = 10 000 et
  亿 = 100 000 000. « 四万 » vaut 40 000, jamais 4 000 ; « 十万 » vaut 100 000 ;
- si le titre source porte une quantité, la forme cible doit porter la même
  quantité (en chiffres ou en mots équivalents) ;
- si une décision de bible est fournie pour le titre de l'œuvre, reprends-la
  exactement, sans la reformuler ni la corriger.

Réponds uniquement avec l'objet JSON demandé. Ne commente pas.
"""


class WorkMetadataResult(BaseModel):
    """Sortie structurée de l'étape métadonnées."""

    title: str = Field(min_length=1, max_length=512)
    author: str = Field(default="", max_length=512)


def metadata_key(
    work_id: str,
    title: str,
    author: str,
    model: str,
    prompt: str,
    *,
    bible_title: str = "",
) -> str:
    """Clé d'idempotence : hash des sources (jamais le texte brut), modèle, prompt.

    La forme cible décidée par la bible entre dans l'empreinte : une décision de
    titre qui apparaît ou change re-joue l'étape (invariant 6).
    """
    return idempotency_key(
        "metadata",
        work_id,
        source_hash(f"{title}\u0000{author}\u0000{bible_title}"),
        model,
        prompt_fingerprint(prompt),
    )


def _bible_title_block(decision: TermDecision | None) -> str:
    """Bloc de prompt portant la décision de bible du titre, s'il y en a une."""
    if decision is None:
        return ""
    return (
        "\nDécision de bible pour le titre de l'œuvre (forme à reprendre "
        f"exactement) : {decision.target_form}\n"
    )


async def translate_work_metadata(
    session: AsyncSession,
    gateway: LlmGateway,
    models: ModelsConfig,
    *,
    work_id: str,
    title: str,
    author: str,
    source_language: str,
    target_language: str,
) -> WorkMetadataResult:
    """Traduit le titre et l'auteur de l'œuvre vers la langue cible (rôle `translator`).

    Idempotent : la clé dépend du hash des sources, de la décision de bible du
    titre (si elle existe), du modèle et de l'empreinte du prompt — re-jouer sans
    changement ne produit aucun nouvel appel. Persiste deux lignes
    `work_metadata` (append-only, dernière ligne par champ fait foi).

    Le titre suit la bible quand elle tranche le titre de l'œuvre (invariant 2) :
    la décision est annoncée au modèle et reprise telle quelle dans la sortie.
    Sans décision, le modèle traduit, puis le contrôle déterministe des nombres
    (`qa.metadata_checks`) vérifie la conservation des quantités. Une quantité
    fausse mais localisable est **réparée** par substitution déterministe de
    l'expression fautive (万 = 10 000 : « quatre mille » → « 40 000 »), le reste
    du titre étant conservé ; si aucune expression n'est localisable, le titre
    source est conservé plutôt que de persister une conversion erronée.
    """
    translator_model = models.get("translator").spec
    bible = await persist.load_bible_terms(session, work_id)
    decision = title_decision(bible, title)
    prompt = METADATA_PROMPT.format(target_language=target_language)
    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": (
                f"Langue source : {source_language}\n"
                f"Langue cible : {target_language}\n"
                f"{_bible_title_block(decision)}\n"
                f"Titre source : {title}\n"
                f"Auteur source : {author or '(inconnu)'}\n"
            ),
        },
    ]
    result, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(
            role="translator",
            messages=messages,
            key=metadata_key(
                work_id,
                title,
                author or "",
                translator_model,
                prompt,
                bible_title=decision.target_form if decision is not None else "",
            ),
        ),
        schema=WorkMetadataResult,
        prompt_version=METADATA_PROMPT_VERSION,
    )
    if decision is not None:
        result.title = decision.target_form
        check = check_metadata_numbers(
            title, result.title, source_language, target_language
        )
        if not check.passed:
            logger.warning(
                "métadonnées : la décision de bible du titre ne conserve pas les "
                "quantités source (%s) ; la bible fait foi",
                check.details,
            )
    else:
        check = check_metadata_numbers(
            title, result.title, source_language, target_language
        )
        if not check.passed:
            repair = repair_metadata_numbers(
                title, result.title, source_language, target_language
            )
            if repair.repaired:
                logger.warning(
                    "métadonnées : titre cible réparé (%s) ; le reste de la "
                    "traduction est conservé",
                    repair.details,
                )
                result.title = repair.text
            else:
                logger.warning(
                    "métadonnées : titre cible rejeté par le contrôle des nombres "
                    "(%s) et non réparable ; repli sur le titre source",
                    check.details,
                )
                result.title = title
    await persist.save_work_metadata(
        session,
        work_id,
        title=(title, result.title),
        author=(author or "", result.author),
        model=translator_model,
        prompt_version=METADATA_PROMPT_VERSION,
    )
    await session.commit()
    return result
