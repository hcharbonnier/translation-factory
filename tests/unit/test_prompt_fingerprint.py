"""Arbitration §6.1 (27/10): the **content** fingerprint of the prompt enters the keys.

The idempotency keys no longer carry only the version **name**
(`prompt_version="v5"`): each file-prompt stage adds the digest of the
**effective** prompt (pattern `_seeds_digest` of `judge_key` and of
`chapter_rule_idempotency_key`). Editing a file in `prompts/{version}/` in
place replays exactly the affected stage - the convention "no silent editing
of a released version" becomes mechanically verifiable
(invariant 6). Never raw text in a key, only digests.
"""

from __future__ import annotations

from factory.bible.synonyms import synonyms_idempotency_key
from factory.context.alias_index import AliasIndex
from factory.context.assembler import AssembledContext, Continuity, Window, assemble_context
from factory.llm.client import prompt_fingerprint
from factory.locales.translate import ui_locales_idempotency_key
from factory.models.bible import Bible
from factory.models.ir import Segment as IrSegment
from factory.translation.translator import translation_key, translation_row_key


def _context() -> AssembledContext:
    seg = IrSegment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="他说话。",
        source_hash="h" * 64,
        char_count=4,
    )
    window = Window(work_id="w1", chapter_index=1, segments=(seg,))
    return assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v5",
    )


def test_prompt_fingerprint_stable_and_content_sensitive() -> None:
    assert prompt_fingerprint("PROMPT") == prompt_fingerprint("PROMPT")
    assert prompt_fingerprint("PROMPT") != prompt_fingerprint("autre PROMPT")
    assert prompt_fingerprint("a", "b") != prompt_fingerprint("a\x00b"), (
        "les arguments sont séparés, jamais concaténés à l'ambiguïté"
    )


def test_translation_keys_track_prompt_content() -> None:
    ctx = _context()
    assert translation_key(ctx, "m/a", "m/t", translate_prompt="PROMPT") != translation_key(
        ctx, "m/a", "m/t", translate_prompt="autre PROMPT"
    ), "éditer translate.md en place re-traduit (§6.1)"
    assert translation_row_key(
        ctx, "m/a", "m/t", "w1.c0001.p00001", translate_prompt="PROMPT"
    ) != translation_row_key(
        ctx, "m/a", "m/t", "w1.c0001.p00001", translate_prompt="autre PROMPT"
    ), "la ligne ne survit pas à une édition du prompt qui l'a produite"
    assert translation_key(ctx, "m/a", "m/t", translate_prompt="PROMPT") == translation_key(
        ctx, "m/a", "m/t", translate_prompt="PROMPT"
    ), "clé stable à prompt égal"


def test_synonyms_key_tracks_prompt_content() -> None:
    assert synonyms_idempotency_key("e1", 1, "v5", "ctx", "PROMPT") != synonyms_idempotency_key(
        "e1", 1, "v5", "ctx", "autre PROMPT"
    )
    assert synonyms_idempotency_key("e1", 1, "v5", "ctx", "PROMPT") == synonyms_idempotency_key(
        "e1", 1, "v5", "ctx", "PROMPT"
    )


def test_ui_locales_key_tracks_prompt_content() -> None:
    assert ui_locales_idempotency_key("fr", "src", "v5", 0, "PROMPT") != ui_locales_idempotency_key(
        "fr", "src", "v5", 0, "autre PROMPT"
    )
    assert ui_locales_idempotency_key("fr", "src", "v5", 0, "PROMPT") == ui_locales_idempotency_key(
        "fr", "src", "v5", 0, "PROMPT"
    )
