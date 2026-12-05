"""Traduction du bundle d'interface par le modèle de langue (rôle `translator`).

La traduction se fait **par lots** : le bundle est aplati en éléments
(chaînes, libellés, sujets d'aide), puis découpé en invocations bornées. Chaque
élément porte son contexte d'usage et, pour les libellés d'action, le titre et
le texte de l'aide contextuelle liée : le modèle sait donc dans quel cas la
chaîne est employée (invariant 4 : sortie structurée, cl�� sur les IDs).

Chaque appel est tracé (journal `llm_calls` : rôle, modèle, version de prompt,
coût, latence — invariant 9) et sa clé d'idempotence est calculée sur la
source, la langue cible et le lot (jamais sur du texte brut — invariant 1) :
relancer la traduction d'une langue déjà traduite rejoue les appels en cache.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import LlmCall
from factory.llm.client import LlmGateway, prompt_fingerprint
from factory.llm.parallel import (
    DEFAULT_PHASE_CONCURRENCY,
    fan_out,
    unit_limit,
    unit_session,
)
from factory.locales.bundle import (
    Bundle,
    TranslationItem,
    apply_items,
    bundle_items,
    chunk_items,
)

UI_LOCALES_PROMPT_FILE = "ui_locales.md"
UI_LOCALES_ROLE = "translator"


class TranslatedItem(BaseModel):
    """Élément traduit renvoyé par le modèle."""

    key: str
    text: str = ""
    simple: str = ""
    tech: str = ""
    title: str = ""
    plain: str = ""
    steps: list[str] = Field(default_factory=list)
    technical: str = ""
    warning: str = ""


class TranslatedChunk(BaseModel):
    """Lot d'éléments traduits."""

    items: list[TranslatedItem] = Field(default_factory=list)


def load_ui_locales_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / UI_LOCALES_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def bundle_digest(bundle: Bundle) -> str:
    """Empreinte du contenu du bundle (jamais le texte brut dans une clé)."""
    payload = json.dumps(
        {
            "strings": bundle.model_dump(mode="json")["strings"],
            "labels": bundle.model_dump(mode="json")["labels"],
            "help": bundle.model_dump(mode="json")["help"],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def ui_locales_idempotency_key(
    target_locale: str, source_digest: str, prompt_version: str, chunk_index: int, prompt_text: str
) -> str:
    """Clé d'idempotence/cache : langue cible + empreinte source + lot.

    L'empreinte de **contenu** du prompt (`prompt_text`) entre dans la clé : une
    édition en place de `prompts/{version}/ui_locales.md` re-traduit le lot
    (invariant 6, §6.1) — jamais le texte brut, seulement ce digest.
    """
    return (
        f"ui-locales:{target_locale}:{source_digest}:{prompt_version}:c{chunk_index}"
        f":{prompt_fingerprint(prompt_text)[:16]}"
    )


def _item_payload(item: TranslationItem) -> dict[str, object]:
    """Charge utile d'un élément (jamais la clé de traductions du contexte)."""
    payload: dict[str, object] = {"kind": item.kind, "key": item.key}
    if item.kind == "string":
        payload["text"] = item.text
    elif item.kind == "label":
        payload["simple"] = item.simple
        payload["tech"] = item.tech
    else:
        payload["title"] = item.title
        payload["plain"] = item.plain
        payload["steps"] = item.steps
        payload["technical"] = item.technical
        payload["warning"] = item.warning
    if item.context:
        payload["context"] = item.context
    if item.help_title:
        # Lien explicite libellé → aide contextuelle : le modèle sait dans quel
        # cas la chaîne est employée.
        payload["related_help"] = {"title": item.help_title, "plain": item.help_plain}
    return payload


async def translate_chunk(
    session: AsyncSession,
    gateway: LlmGateway,
    *,
    target_locale: str,
    target_language: str,
    source_locale: str,
    source_digest: str,
    chunk: list[TranslationItem],
    chunk_index: int,
    prompts_dir: str | Path,
    prompt_version: str,
) -> tuple[list[TranslatedItem], LlmCall]:
    """Traduit un lot d'éléments (rôle `translator`)."""
    system_prompt = load_ui_locales_prompt(prompts_dir, prompt_version)
    user_payload = {
        "source_language": source_locale,
        "target_language": target_language,
        "target_locale": target_locale,
        "items": [_item_payload(item) for item in chunk],
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    parsed, call = await gateway.complete(
        session=session,
        role=UI_LOCALES_ROLE,
        messages=messages,
        schema=TranslatedChunk,
        idempotency_key=ui_locales_idempotency_key(
            target_locale, source_digest, prompt_version, chunk_index, system_prompt
        ),
        prompt_version=prompt_version,
    )
    expected = {item.key for item in chunk}
    returned = {item.key for item in parsed.items}
    missing = expected - returned
    if missing:
        raise ValueError(
            f"traduction incomplète : {len(missing)} élément(s) absent(s) du lot "
            f"({', '.join(sorted(missing)[:5])})"
        )
    return list(parsed.items), call


async def translate_bundle(
    session: AsyncSession,
    gateway: LlmGateway,
    *,
    source: Bundle,
    target_locale: str,
    target_language: str,
    prompts_dir: str | Path,
    prompt_version: str,
    on_progress: Callable[[int, int], None] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> tuple[Bundle, list[LlmCall]]:
    """Traduit l'intégralité du bundle et renvoie le bundle traduit + les appels.

    Chaque lot est **valide (commit) des qu'il est traduit**, avant d'appeler
    `on_progress`. Une transaction d'ecriture ne couvre donc jamais plusieurs
    lots : sur SQLite, le verrou d'ecriture pris par le journal `llm_calls` est
    relache entre deux lots, et les ecritures concurrentes des autres jobs ne
    sont plus bloquees pendant les appels LLM.

    Les lots sont **independants** : avec une `session_factory`, ils tournent en
    parallele (une session DB par lot, au plus `concurrency` a la fois, 0 =
    illimite), sans second limiteur global - le plafond de requetes et le debit
    restent ceux de la passerelle (`llm_max_concurrency`,
    `llm_rate_limit_per_second`). Sans fabrique, la session partagee impose le
    sequentiel d'origine (arret au premier echec). Les resultats (bundle et
    appels) sont toujours rendus **dans l'ordre des lots**, jamais a l'arrivee ;
    la progression est monotone (compteur partage sous verrou).

    Avec une fabrique, **tous** les lots sont tentes meme si l'un echoue, puis la
    premiere erreur dans l'ordre des lots est levee : les lots deja commites
    restent valides et une reprise rejoue les manquants (memes cles, index
    inchanges). Sans fabrique, le premier echec interrompt les lots suivants.

    Consequence assumee : la progression est **partielle mais valide** - si un
    lot ulterieur echoue, les lots deja commites restent acquis et une reprise
    rejoue seulement les lots manquants (memes cles d'idempotence). L'appelant
    reste responsable du commit final des eventuelles ecritures hors lots.

    En sequentiel, la session est commitee par cette fonction : elle doit donc
    etre dediee a la traduction (aucune ecriture etrangere en attente) et
    configuree avec `expire_on_commit=False`, comme le fait
    `make_session_factory`, car les objets `LlmCall` renvoyes sont lus apres les
    commits. En parallele, chaque session de lot vient de `session_factory` et
    est refermee (donc annulee si non commitee) apres son lot ; elle doit aussi
    avoir `expire_on_commit=False` pour que les `LlmCall` restent lisibles une
    fois la session refermee.
    """
    items = bundle_items(source)
    chunks = chunk_items(items)
    digest = bundle_digest(source)
    done = 0
    progress_lock = asyncio.Lock()

    async def _translate_one(
        indexed: tuple[int, list[TranslationItem]],
    ) -> tuple[list[TranslatedItem], LlmCall, str]:
        nonlocal done
        index, chunk = indexed
        async with unit_session(session_factory, session) as unit:
            results, call = await translate_chunk(
                unit,
                gateway,
                target_locale=target_locale,
                target_language=target_language,
                source_locale=source.locale,
                source_digest=digest,
                chunk=chunk,
                chunk_index=index,
                prompts_dir=prompts_dir,
                prompt_version=prompt_version,
            )
            # Lu avant le commit : la session appelante peut expirer ses objets.
            model = call.model
            # Un lot = une transaction : le verrou d'ecriture SQLite est relache
            # avant le lot suivant (et avant la progression, qui reflete donc
            # l'etat reellement commite). Un echec ulterieur ne defait pas ce lot.
            await unit.commit()
        async with progress_lock:
            done += 1
            if on_progress is not None:
                on_progress(done, len(chunks))
        return results, call, model

    indexed_chunks = list(enumerate(chunks))
    if session_factory is None:
        # Sans fabrique, la session partagee n'est pas concurrente : on garde le
        # sequentiel d'origine (un echec interrompt les lots suivants).
        ordered = [await _translate_one(item) for item in indexed_chunks]
    else:
        ordered = await fan_out(
            indexed_chunks, _translate_one, limit=unit_limit(session_factory, concurrency)
        )

    translated: list[TranslationItem] = []
    calls: list[LlmCall] = []
    first_model: str | None = None
    for chunk, (results, call, model) in zip(chunks, ordered, strict=True):
        calls.append(call)
        if first_model is None:
            first_model = model
        by_key = {item.key: item for item in results}
        for item in chunk:
            result = by_key.get(item.key)
            if result is None:
                continue
            translated.append(
                TranslationItem(
                    kind=item.kind,
                    key=item.key,
                    text=result.text,
                    simple=result.simple,
                    tech=result.tech,
                    title=result.title,
                    plain=result.plain,
                    steps=list(result.steps),
                    technical=result.technical,
                    warning=result.warning,
                    related=list(item.related),
                    context=item.context,
                    help_title=item.help_title,
                    help_plain=item.help_plain,
                )
            )
    result_bundle = apply_items(source, translated)
    result_bundle.locale = target_locale
    result_bundle.label = target_language
    result_bundle.source_locale = source.locale
    result_bundle.generator = f"llm:{first_model}" if first_model is not None else "llm"
    return result_bundle, calls
