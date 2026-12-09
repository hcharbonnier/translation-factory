"""Deterministic resolution of the address matrix (T-V) per segment.

The address matrix is **directed**: `AddressRule.entity_a` is the speaker,
`entity_b` the addressee. Two symmetric pairs (A -> B "tu", B -> A
"vous") must therefore remain distinct. Without scene analysis, applying the
two rules to the same text makes any output faulty: a single second-person form
cannot satisfy both "tu" and "vous" (the repair rounds then oscillate without
converging, finding w004).

This module centralizes the resolution shared by QA (`qa.deterministic`) and
the audit (`audit.arc_audit`):

1. **assigned direction** (dialogue segment): the speaker is recognized by the
   dialogue structure (name before the opening quotes or just after
   their closing) and **only** the speaker -> addressee rule applies;
   a reverse rule is never applied;
2. **matrix / explicit source register conflict**: if the source marks
   the register morphologically (Chinese: `你` informal, `您` formal) and it
   contradicts the directed rule, we **abstain**: without a scene, the conflict is
   not decidable and deciding at random would fabricate false positives or make
   the rounds oscillate. QA with a scene, for its part, applies the dated matrix;
3. **source register alone**: failing a direction, it decides (it is the
   strongest deterministic signal when no scene is available);
4. **assumed ambiguity**: if neither direction nor register decides and two
   symmetric forms oppose each other, the segment is not judged (no false
   positive fabricated, no artificial block).

No language rule is hardcoded except the **closed and dated** table
of register markers of Chinese sources (reference pair), which remains
the only source that opposes informal and formal morphologically.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from factory.context.alias_index import AliasIndex
from factory.languages import TYPOGRAPHY_REGISTRY, get_profile, normalize_language_code
from factory.models.bible import AddressRule

#: Explicit **source** register per canonical T-V label. Closed list
#: (07/12/2026, finding w004) carried by Chinese sources: `你` is
#: informal, `您` formal. A source without an entry provides no signal.
_SOURCE_REGISTER_MARKERS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "zh-s": (("tu", re.compile("你")), ("vous", re.compile("您"))),
    "zh-t": (("tu", re.compile("你")), ("vous", re.compile("您"))),
}

#: Quote pairs recognized to delimit reported speech.
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ('"', '"'),
    ("\u201c", "\u201d"),
    ("\u2018", "\u2019"),
    ("\u300c", "\u300d"),
    ("\u300e", "\u300f"),
    ("\u00ab", "\u00bb"),
    ("\u201e", "\u201c"),
)

#: Clause boundaries to isolate the speech label from the rest of the narrative.
#: The colon is not one of them: it ends the label ("李耀说: ").
_CLAUSE_BOUNDARY = re.compile(r"[，,。！？!?；;…\n]")


def source_register(source_text: str, source_language: str) -> str | None:
    """T-V register explicitly marked by the source (`tu`/`vous`), or `None`.

    Ambiguous (both markers present) or source without a table: `None`, never
    a guess.
    """
    code = normalize_language_code(source_language) or source_language
    markers = _SOURCE_REGISTER_MARKERS.get(code)
    if not markers:
        return None
    found = [label for label, pattern in markers if pattern.search(source_text)]
    if len(found) == 1:
        return found[0]
    return None


def _source_quotes(source_language: str) -> set[str]:
    """Quotes declared by the source profile and its typography."""
    profile = get_profile(source_language)
    quotes = set(profile.dialog_quotes)
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    if typography is not None:
        quotes.update(typography.dialogue_quotes)
    return quotes


def _dialogue_span(
    text: str, source_language: str
) -> tuple[int, int] | None:
    """First quote pair of the segment: `(opening, closing end)`."""
    quotes = _source_quotes(source_language)
    best: tuple[int, int] | None = None
    for opening, closing in _QUOTE_PAIRS:
        if opening not in quotes or closing not in quotes:
            continue
        start = text.find(opening)
        if start < 0:
            continue
        end = text.find(closing, start + 1)
        if end < 0:
            continue
        if best is None or start < best[0]:
            best = (start, end + 1)
    return best


def _speaker_and_addressee(
    source_text: str,
    rules: Sequence[AddressRule],
    alias_index: AliasIndex,
    source_language: str,
) -> tuple[str, str] | None:
    """Direction `(speaker, addressee)` read from the dialogue structure.

    The speaker is the **first** name of the pair in the clause carrying
    the speech label, before the opening quotes
    (`李耀对肥龙说:` -> 李耀, never 肥龙 who is only the addressee); failing
    that, the first name of the clause following the closing
    (`"..."李耀说`). The addressee is another entity of the pair, present
    in the reply or in the segment. `None` if the direction cannot be
    assigned without guessing.
    """
    span = _dialogue_span(source_text, source_language)
    if span is None:
        return None
    pair_entities = {r.entity_a for r in rules} | {r.entity_b for r in rules}
    relevant = [
        match
        for match in alias_index.detect(source_text)
        if match.entity_id in pair_entities
    ]
    if not relevant:
        return None
    opening, closing = span
    before_start = 0
    for boundary in _CLAUSE_BOUNDARY.finditer(source_text[:opening]):
        before_start = boundary.end()
    after_end = len(source_text)
    after_boundary = _CLAUSE_BOUNDARY.search(source_text, closing)
    if after_boundary is not None:
        after_end = after_boundary.start()
    before = [
        m for m in relevant if before_start <= m.start and m.end <= opening
    ]
    after = [m for m in relevant if closing <= m.start and m.end <= after_end]
    # Subject first: the first name of the clause is the speaker. A name
    # closer to the quotes may only be the object (" 对肥龙说 ").
    speaker = None
    if before:
        speaker = min(before, key=lambda m: m.start).entity_id
    elif after:
        speaker = min(after, key=lambda m: m.start).entity_id
    if speaker is None:
        return None
    addressee = next(
        (
            m.entity_id
            for m in relevant
            if m.entity_id != speaker and opening <= m.start and m.end <= closing
        ),
        None,
    )
    if addressee is None:
        addressee = next(
            (m.entity_id for m in relevant if m.entity_id != speaker), None
        )
    if addressee is None:
        return None
    return speaker, addressee


def resolve_segment_address(
    source_text: str,
    rules: Sequence[AddressRule],
    alias_index: AliasIndex,
    source_language: str,
    *,
    infer_direction: bool = True,
) -> tuple[str, str | None, str | None] | None:
    """Expected T-V form and direction for a segment, or `None` if ambiguous.

    `rules` contains only the rules **applicable to the segment** (both
    entities are present, chapter bounds respected). Returns
    `(form, speaker, addressee)`; the direction can be `None` when
    only the form is certain (source register).

    `infer_direction`: the dialogue structure is exploited only for a
    segment of type dialogue. A narrative that quotes two names between quotes
    (`"老爹"`) has no assignable speaker: without this guard, an
    invented direction could fabricate a false positive.

    Decision order: assigned direction -> **only** the rule of that direction
    applies; if this rule contradicts the explicit source register, we
    **abstain** (conflict not decidable without a scene). Unknown direction ->
    source register, otherwise the only applicable form, otherwise abstention.
    A reverse rule is never applied.
    """
    valid_forms = {r.form for r in rules if r.form in ("tu", "vous")}
    if not valid_forms:
        return None
    direction = (
        _speaker_and_addressee(source_text, rules, alias_index, source_language)
        if infer_direction
        else None
    )
    speaker = direction[0] if direction is not None else None
    addressee = direction[1] if direction is not None else None
    register = source_register(source_text, source_language)
    if direction is not None:
        matrix_form = next(
            (
                rule.form
                for rule in rules
                if rule.entity_a == direction[0]
                and rule.entity_b == direction[1]
                and rule.form in ("tu", "vous")
            ),
            None,
        )
        if matrix_form is None:
            # Direction known but no rule for that direction: never
            # apply the reverse rule. The source register is the only
            # remaining signal; without it, we abstain.
            if register is not None:
                return register, speaker, addressee
            return None
        if register is not None and register != matrix_form:
            # Explicit conflict dated matrix <-> source register: we do not
            # decide at random (no false positive nor oscillation);
            # the trade-off is documented in the report.
            return None
        return matrix_form, speaker, addressee
    if register is not None:
        return register, speaker, addressee
    if len(valid_forms) == 1:
        return next(iter(valid_forms)), speaker, addressee
    return None


def register_violates(
    expected: str, text: str, markers: dict[str, re.Pattern[str]]
) -> bool:
    """Does the translation contradict the expected register (`tu`/`vous`)?"""
    tu = markers.get("tu")
    vous = markers.get("vous")
    has_tu = bool(tu and tu.search(text))
    has_vous = bool(vous and vous.search(text))
    if expected == "tu":
        return has_vous and not has_tu
    if expected == "vous":
        return has_tu and not has_vous
    return False