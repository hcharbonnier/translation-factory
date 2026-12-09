"""Translation of the UI bundle by the language model (role `translator`).

Translation is done **in batches**: the bundle is flattened into items
(strings, labels, help topics), then split into bounded invocations. Each
item carries its usage context and, for action labels, the title and
the text of the linked contextual help: the model therefore knows in which case the
string is used (invariant 4: structured output, keys on the IDs).

Each call is traced (`llm_calls` log: role, model, prompt version,
cost, latency - invariant 9) and its idempotency key is computed on the
source, the target language and the batch (never on raw text - invariant 1):
re-running the translation of an already translated language replays the cached calls.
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
    """Translated item returned by the model."""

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
    """Batch of translated items."""

    items: list[TranslatedItem] = Field(default_factory=list)


def load_ui_locales_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / UI_LOCALES_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def bundle_digest(bundle: Bundle) -> str:
    """Fingerprint of the bundle content (never raw text in a key)."""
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
    """Idempotency/cache key: target language + source fingerprint + batch.

    The **content** fingerprint of the prompt (`prompt_text`) enters the key: an
    in-place edit of `prompts/{version}/ui_locales.md` re-translates the batch
    (invariant 6, section 6.1) - never the raw text, only this digest.
    """
    return (
        f"ui-locales:{target_locale}:{source_digest}:{prompt_version}:c{chunk_index}"
        f":{prompt_fingerprint(prompt_text)[:16]}"
    )


def _item_payload(item: TranslationItem) -> dict[str, object]:
    """Payload of an item (never the context translations key)."""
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
        # Explicit label -> contextual help link: the model knows in which
        # case the string is used.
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
    """Translate a batch of items (role `translator`)."""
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
    """Translate the whole bundle and return the translated bundle + the calls.

    Each batch is **validated (committed) as soon as it is translated**, before calling
    `on_progress`. A write transaction therefore never covers several
    batches: on SQLite, the write lock taken by the `llm_calls` log is
    released between two batches, and the concurrent writes of the other jobs are no
    longer blocked during the LLM calls.

    The batches are **independent**: with a `session_factory`, they run in
    parallel (one DB session per batch, at most `concurrency` at a time, 0 =
    unlimited), without a second global limiter - the request cap and the throughput
    remain those of the gateway (`llm_max_concurrency`,
    `llm_rate_limit_per_second`). Without a factory, the shared session imposes the
    original sequential mode (stop at the first failure). The results (bundle and
    calls) are always returned **in batch order**, never on arrival;
    progress is monotonic (shared counter under lock).

    With a factory, **all** the batches are attempted even if one fails, then the
    first error in batch order is raised: the already committed batches
    remain valid and a resume replays the missing ones (same keys, unchanged
    indexes). Without a factory, the first failure interrupts the following batches.

    Assumed consequence: progress is **partial but valid** - if a later
    batch fails, the already committed batches remain acquired and a resume
    replays only the missing batches (same idempotency keys). The caller
    remains responsible for the final commit of any writes outside batches.

    In sequential mode, the session is committed by this function: it must therefore
    be dedicated to translation (no pending foreign write) and
    configured with `expire_on_commit=False`, as
    `make_session_factory` does, because the returned `LlmCall` objects are read after the
    commits. In parallel, each batch session comes from `session_factory` and
    is closed again (hence rolled back if not committed) after its batch; it must also
    have `expire_on_commit=False` so that the `LlmCall` remain readable once
    the session is closed again.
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
            # Read before the commit: the calling session may expire its objects.
            model = call.model
            # One batch = one transaction: the SQLite write lock is released
            # before the next batch (and before progress, which therefore reflects
            # the actually committed state). A later failure does not undo this batch.
            await unit.commit()
        async with progress_lock:
            done += 1
            if on_progress is not None:
                on_progress(done, len(chunks))
        return results, call, model

    indexed_chunks = list(enumerate(chunks))
    if session_factory is None:
        # Without a factory, the shared session is not concurrent: we keep the
        # original sequential mode (a failure interrupts the following batches).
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
