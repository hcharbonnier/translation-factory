"""Convention horaire de la politique de traduction, par oeuvre.

La convention est un choix unique (``auto`` | ``12h`` | ``24h``) resolu depuis
le profil de la langue cible quand il vaut ``auto``. Le bloc horaire est
toujours injecte au traducteur (regle universelle : une heure s'ecrit toujours
en chiffres), ce qui change deliberement le prefixe et le ``context_hash`` de
toute oeuvre.
"""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Continuity, Window, assemble_context, slice_context
from factory.models.bible import Alias, Bible, Entity, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType, source_hash
from factory.models.qa import QaCategory, QaIssue, QaSeverity
from factory.qa.judge import build_confirmation_messages, build_judge_messages
from factory.translation.repair import build_repair_messages
from factory.translation_policy import (
    TIME_FORMATS,
    TimeFormat,
    default_times,
    has_time_policy,
    name_policy_fingerprint,
    normalize_policy,
    normalize_times,
    policy_block,
    policy_fingerprint,
    policy_payload,
    resolve_time_format,
    time_policy_block,
    times_for,
)


def _window() -> Window:
    text = "Alice"
    segment = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )
    return Window(work_id="w1", chapter_index=1, segments=(segment,))


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="Alice")
        ],
        aliases=[Alias(entity_id="e1", alias_form="Alice", frequency=10)],
        decisions=[TermDecision(id="d1", entity_id="e1", target_form="Alicia", version=1)],
    )


def _assemble(
    policy: dict[str, object] | None = None, *, target_language: str = "fr"
):
    return assemble_context(
        window=_window(),
        bible=_bible(),
        alias_index=AliasIndex([("Alice", "e1")]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v4",
        target_language=target_language,
        translation_policy=policy,
    )


def test_default_time_format_is_auto_and_legacy_normalizes_safely() -> None:
    assert default_times() == TimeFormat.AUTO.value
    assert {value.value for value in TIME_FORMATS} == {"auto", "12h", "24h"}
    assert normalize_times(None) == "auto"
    assert normalize_times("") == "auto"
    assert normalize_times("furlong") == "auto"
    assert normalize_times("12h") == "12h"
    assert normalize_times({"format": "24h"}) == "24h"
    assert normalize_times({"format": "clock"}) == "auto"
    normalized = normalize_policy({"characters": "keep", "times": "clock"})
    assert normalized["characters"] == "keep"
    assert normalized["times"] == "auto"


def test_times_for_and_has_time_policy() -> None:
    assert times_for(None) == "auto"
    assert times_for({"times": "12h"}) == "12h"
    assert times_for({"times": {"format": "24h"}}) == "24h"
    assert not has_time_policy(None)
    assert not has_time_policy({"times": "auto"})
    assert not has_time_policy({"times": "clock"})
    assert has_time_policy({"times": "24h"})


def test_resolve_time_format_from_explicit_or_target_profile() -> None:
    assert resolve_time_format({"times": "12h"}, "fr") == "12h"
    assert resolve_time_format({"times": "24h"}, "en") == "24h"
    assert resolve_time_format(None, "en") == "12h"
    assert resolve_time_format(None, "en-US") == "12h"
    assert resolve_time_format(None, "fr") == "24h"
    assert resolve_time_format(None, "de") == "24h"
    assert resolve_time_format(None, "other") == "24h"
    assert resolve_time_format(None, "xx-unknown") == "24h"
    assert resolve_time_format(None, "") == "24h"
    assert resolve_time_format(None, None) == "24h"
    assert resolve_time_format({"times": "auto"}, "en-US") == "12h"


def test_fingerprints_include_times_but_naming_stays_name_only() -> None:
    base = policy_fingerprint(None)
    assert policy_fingerprint({"times": "12h"}) != base
    assert policy_fingerprint({"times": "auto"}) == base
    assert name_policy_fingerprint({"times": "12h"}) == name_policy_fingerprint(None)
    assert name_policy_fingerprint({"characters": "keep"}) != name_policy_fingerprint(None)


def test_naming_payload_and_block_ignore_times() -> None:
    """Le nommage ne recoit jamais la convention horaire (aucun rejeu)."""
    assert policy_payload({"times": "12h"}) == policy_payload(None)
    assert policy_payload({"times": "24h"}) == policy_payload({"times": "auto"})
    assert policy_block({"times": "12h"}) == policy_block(None)
    assert policy_block({"times": "24h"}) == policy_block({"times": "auto"})
    assert "HORAIRES" not in policy_block({"times": "12h"})


def test_time_policy_block_always_contains_digit_rule() -> None:
    auto = time_policy_block(None, "fr")
    assert "CONVENTIONS HORAIRES" in auto
    assert "chiffres" in auto
    assert "jamais en toutes lettres" in auto
    assert "14:30" in auto
    assert "24 heures" in auto
    assert "deux heures et demie" in auto
    assert "midi" in auto
    twelve = time_policy_block({"times": "12h"}, "fr")
    assert "12 heures" in twelve
    assert "2:30 PM" in twelve
    assert "choix explicite" in twelve
    assert "24 heures" not in twelve


def test_time_block_reaches_translator_and_repair_not_prepass_or_judge() -> None:
    context = _assemble({"times": "12h"})
    assert context.time_block
    assert context.time_block in context.stable_prefix
    repair = build_repair_messages(
        context, context.window, [], {}, [], [], "PROMPT", target_language="fr"
    )[1]["content"]
    assert "CONVENTIONS HORAIRES" in repair
    judge = build_judge_messages(context, {}, "PROMPT", target_language="fr")[1]["content"]
    assert "CONVENTIONS HORAIRES" not in judge
    issue = QaIssue(
        segment_id=context.window.segments[0].id,
        category=QaCategory.ACCURACY,
        severity=QaSeverity.MINOR,
        description="heure",
    )
    confirmation = build_confirmation_messages(
        context, {issue.segment_id: "x"}, issue, "CONFIRM"
    )
    assert confirmation is not None
    assert "CONVENTIONS HORAIRES" not in confirmation[1]["content"]
    assert "CONVENTIONS HORAIRES" not in context.scene_prefix
    assert "CONVENTIONS HORAIRES" not in policy_block({"times": "12h"})
    assert "times" not in policy_payload({"times": "12h"})


def test_time_change_changes_context_hash_and_slice_preserves_block() -> None:
    auto = _assemble(None)
    twelve = _assemble({"times": "12h"})
    assert auto.context_hash != twelve.context_hash
    assert auto.stable_prefix != twelve.stable_prefix
    assert "CONVENTIONS HORAIRES" in auto.stable_prefix
    assert "14:30" in auto.stable_prefix
    assert "2:30 PM" in twelve.stable_prefix
    sliced = slice_context(twelve, [twelve.window.segments[0].id])
    assert sliced.time_block == twelve.time_block
    assert sliced.time_block in sliced.stable_prefix


def test_time_block_resolves_from_target_language_in_context() -> None:
    english = _assemble(None, target_language="en")
    french = _assemble(None, target_language="fr")
    unknown = _assemble(None, target_language="xx-unknown")
    assert "2:30 PM" in english.stable_prefix
    assert "14:30" in french.stable_prefix
    assert "14:30" in unknown.stable_prefix
    assert english.context_hash != french.context_hash
