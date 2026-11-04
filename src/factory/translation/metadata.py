"""Étape « métadonnées » (E-4) : titre et auteur de l'œuvre en langue cible.

Le titre des chapitres est un segment `title` traduit par le pipeline normal ;
le titre **de l'œuvre** et la ligne d'auteur passent par cette étape dédiée
(un appel LLM structuré, rôle `translator`) dont la sortie alimente les
métadonnées DC de l'export. Prompt en code, versionné (`METADATA_PROMPT_VERSION`) ;
la clé d'idempotence inclut le hash des sources et l'empreinte du prompt
(invariant 6) — une édition du prompt re-joue exactement l'étape, un re-run
sans changement ne rappelle pas le modèle.

L'export est **hors LLM** (invariant 7) : il lit la forme cible persistée
(`db.persist.latest_work_metadata`) avec repli sur la source.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.roles import ModelsConfig
from factory.models.ir import source_hash

#: Version du prompt en code — toute édition du texte ci-dessous la change.
METADATA_PROMPT_VERSION = "e4-1"

METADATA_PROMPT = """\
Tu es traducteur de métadonnées éditoriales d'une web-novel.

On te donne le titre de l'œuvre et la ligne d'auteur dans la langue source.
Produis :
- `title` : le titre de l'œuvre en {target_language}, adapté éditorialement
  (pas une translittération mécanique si une forme établie existe) ;
- `author` : la ligne d'auteur en {target_language} (translittération usuelle
  du nom, sans titre de civilité ajouté).

Réponds uniquement avec l'objet JSON demandé. Ne commente pas.
"""


class WorkMetadataResult(BaseModel):
    """Sortie structurée de l'étape métadonnées."""

    title: str = Field(min_length=1, max_length=512)
    author: str = Field(default="", max_length=512)


def metadata_key(work_id: str, title: str, author: str, model: str, prompt: str) -> str:
    """Clé d'idempotence : hash des sources (jamais le texte brut), modèle, prompt."""
    return idempotency_key(
        "metadata",
        work_id,
        source_hash(f"{title}\u0000{author}"),
        model,
        prompt_fingerprint(prompt),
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

    Idempotent : la clé dépend du hash des sources, du modèle et de l'empreinte
    du prompt — re-jouer sans changement ne produit aucun nouvel appel. Persiste
    deux lignes `work_metadata` (append-only, dernière ligne par champ fait foi).
    """
    translator_model = models.get("translator").spec
    prompt = METADATA_PROMPT.format(target_language=target_language)
    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": (
                f"Langue source : {source_language}\n"
                f"Langue cible : {target_language}\n\n"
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
            key=metadata_key(work_id, title, author or "", translator_model, prompt),
        ),
        schema=WorkMetadataResult,
        prompt_version=METADATA_PROMPT_VERSION,
    )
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
