"""F-5 tests: full frame of the guided attempt (scene, +-2 neighborhood, goal).

The repair carries the frame of the translation pass - stable prefix, arc,
entities, continuity, **scene analysis** - then the faulty segments with their
**+-2** neighborhood (source + current translation, "do not modify"). The `goal`
distinguishes the correction of a defect (`repair`) from the targeted re-translation W4
(`reformulate`: "another formulation, same fidelity"): two distinct
requests, two distinct idempotency keys (invariant 6).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from factory.models.translation import SceneAnalysis, Speaker
from factory.translation import repair as repair_mod
from factory.translation.repair import build_repair_messages


def _context() -> SimpleNamespace:
    return SimpleNamespace(
        blocks=[
            "PREFIX (consignes + style guide + bible core)",
            "ARC",
            "ENTITÉS (décisions + address matrix)",
            "CONTINUITY",
            "[fenêtre]",
        ],
        context_hash="hash",
    )


def _window(size: int = 6) -> SimpleNamespace:
    segs = [SimpleNamespace(id=f"s{i}", source_text=f"source {i}") for i in range(1, size + 1)]
    return SimpleNamespace(segments=segs)


def _translations(size: int = 6) -> dict[str, str]:
    return {f"s{i}": f"t{i}" for i in range(1, size + 1)}


def _scene() -> SceneAnalysis:
    return SceneAnalysis(
        register_info="dialogue vif",
        speakers=[Speaker(segment_id="s3", entity="林黛玉", addressed_to="贾宝玉")],
    )


def test_repair_messages_carry_the_scene_block() -> None:
    """F-5: the scene analysis (block of the translation pass) enters the frame."""
    messages = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
        scene=_scene(),
    )
    user = messages[1]["content"]
    assert "== SCENE ANALYSIS ==" in user
    assert "dialogue vif" in user
    assert "林黛玉" in user
    order = (user.index("CONTINUITY"), user.index("SCENE ANALYSIS"), user.index("SEGMENTS"))
    assert order == tuple(sorted(order)), "scene after continuity, before the segments"


def test_repair_messages_skip_the_scene_block_without_scene() -> None:
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
    )[1]["content"]
    assert "SCENE ANALYSIS" not in user


def test_neighborhood_spans_two_segments_with_current_translations() -> None:
    """F-5: +-2 neighborhood with the current translation; beyond, nothing."""
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
    )[1]["content"]
    for neighbor, text in (("s1", "t1"), ("s2", "t2"), ("s4", "t4"), ("s5", "t5")):
        assert f"[{neighbor}] voisin : source {neighbor[1:]} → {text}" in user
    assert "[s6] voisin" not in user, "hors voisinage ±2"
    assert "[s3] source : source 3" in user
    assert "[s3] traduction actuelle : t3" in user


def test_failed_segments_are_never_rendered_as_neighbors() -> None:
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3", "s4"],
        _translations(),
        [],
        [],
        "PROMPT",
    )[1]["content"]
    assert "[s3] voisin" not in user
    assert "[s4] voisin" not in user
    assert "[s3] source : source 3" in user
    assert "[s4] source : source 4" in user


def test_shared_neighbor_is_rendered_once() -> None:
    """A neighbor common to two faulty segments is rendered only once."""
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window(7)),
        ["s1", "s4"],
        _translations(7),
        [],
        [],
        "PROMPT",
    )[1]["content"]
    assert user.count("[s2] voisin") == 1
    assert user.count("[s3] voisin") == 1
    assert user.count("[s5] voisin") == 1
    assert user.count("[s6] voisin") == 1


def test_reformulate_goal_asks_another_formulation() -> None:
    """F-5: `retranslate_segments` asks for "another formulation, same fidelity"."""
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
        goal="reformulate",
    )[1]["content"]
    assert "SEGMENTS TO REWORD" in user
    assert "autre formulation, même fidélité" in user
    assert "Corrige UNIQUEMENT" not in user
    assert repair_mod.NO_ADDITION_RULE not in user, (
        "reformulate garde sa propre consigne (autre formulation), hors w008"
    )


def test_repair_goal_keeps_the_correction_instruction() -> None:
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
    )[1]["content"]
    assert "SEGMENTS TO FIX" in user
    assert "Corrige UNIQUEMENT les segments listés" in user
    assert "autre formulation" not in user


def test_goal_and_scene_enter_the_key() -> None:
    """Two distinct requests: never the same cache (invariant 6)."""
    ctx = cast(Any, _context())
    base = repair_mod.repair_key(ctx, ["s3"], [], [], 1, "m", repair_prompt="P")
    assert (
        repair_mod.repair_key(ctx, ["s3"], [], [], 1, "m", repair_prompt="P", goal="reformulate")
        != base
    )
    assert (
        repair_mod.repair_row_key(
            ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P", goal="reformulate"
        )
        != repair_mod.repair_row_key(ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P")
    )
    assert repair_mod.repair_key(ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=_scene()) != base
    assert repair_mod.second_chance_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=_scene()
    ) != repair_mod.second_chance_key(ctx, ["s3"], [], [], 1, "m", repair_prompt="P")


def test_scene_risk_namespace_is_distinct() -> None:
    """F-9: the second targeted scene call has its own keys (never a replay)."""
    ctx = cast(Any, _context())
    scene = SceneAnalysis(register_info="martial", risk_segments=["s3"])
    call = repair_mod.scene_risk_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene, goal="reformulate"
    )
    assert call != repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene, goal="reformulate"
    )
    assert call != repair_mod.second_chance_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene, goal="reformulate"
    )
    assert call == repair_mod.attempt_key_for(
        "scene_risk", ctx, ["s3"], [], [], 1, "m",
        repair_prompt="P", scene=scene, goal="reformulate",
    )
    row = repair_mod.scene_risk_row_key(
        ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P", scene=scene, goal="reformulate"
    )
    assert row != call, "clé de ligne = clé d'appel + segment"
    assert repair_mod.scene_risk_row_key(
        ctx, ["s3"], [], [], 1, "m", "s4", repair_prompt="P", scene=scene, goal="reformulate"
    ) != row


def test_scene_fingerprint_tracks_the_rendered_block() -> None:
    """The fingerprint follows the rendered block: `None` != empty scene != another scene."""
    ctx = cast(Any, _context())
    without = repair_mod.repair_key(ctx, ["s3"], [], [], 1, "m", repair_prompt="P")
    empty = repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=SceneAnalysis()
    )
    filled = repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=_scene()
    )
    assert len({without, empty, filled}) == 3
    again = repair_mod.repair_key(
        ctx,
        ["s3"],
        [],
        [],
        1,
        "m",
        repair_prompt="P",
        scene=SceneAnalysis(
            register_info="dialogue vif",
            speakers=[Speaker(segment_id="s3", entity="林黛玉", addressed_to="贾宝玉")],
        ),
    )
    assert again == filled, "même bloc rendu → même clé (déterminisme)"


def test_attempt_key_for_forwards_goal_and_scene() -> None:
    """The public dispatch shares the exact material of the constructors (contract)."""
    ctx = cast(Any, _context())
    scene = _scene()
    assert repair_mod.attempt_key_for(
        "repair", ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene, goal="reformulate"
    ) == repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene, goal="reformulate"
    )
    assert repair_mod.attempt_key_for(
        "second_chance", ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene
    ) == repair_mod.second_chance_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P", scene=scene
    )


def test_neighbor_translations_enter_the_key() -> None:
    """Invariant 6: the rendered neighborhood is in the key, not only the context."""
    ctx = cast(Any, _context())
    window = cast(Any, _window())
    translations = _translations()
    base = repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=translations,
    )
    assert base == repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=cast(Any, _window()), translations=dict(_translations()),
    ), "voisins inchanges -> meme cle (determinisme)"

    changed_neighbor = {**_translations(), "s2": "t2 retouche"}
    assert repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=changed_neighbor,
    ) != base, "une retouche d'un voisin rendu rejoue la tentative"

    unrelated = {**_translations(), "s6": "t6 retouche"}
    assert repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=unrelated,
    ) == base, "hors voisinage rendu (s6) -> meme cle"

    assert repair_mod.repair_row_key(
        ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P",
        window=window, translations=changed_neighbor,
    ) != repair_mod.repair_row_key(
        ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P",
        window=window, translations=translations,
    )


def test_attempt_key_for_forwards_neighbor_material() -> None:
    """The public dispatch receives the neighborhood rendered by `repair_window`."""
    ctx = cast(Any, _context())
    window = cast(Any, _window())
    translations = _translations()
    assert repair_mod.attempt_key_for(
        "repair", ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=translations,
    ) == repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=translations,
    )


def test_absent_window_and_empty_neighborhood_do_not_collide() -> None:
    """`neighbors:none` (no window) differs from a window without a neighbor."""
    ctx = cast(Any, _context())
    absent = repair_mod.repair_key(ctx, ["s1"], [], [], 1, "m", repair_prompt="P")
    empty_window = repair_mod.repair_key(
        ctx, ["s1"], [], [], 1, "m", repair_prompt="P",
        window=cast(Any, _window(1)), translations=_translations(1),
    )
    assert absent != empty_window
    assert absent == repair_mod.repair_key(
        ctx, ["s1"], [], [], 1, "m", repair_prompt="P"
    ), "marqueur `neighbors:none` stable"
    assert empty_window == repair_mod.repair_key(
        ctx, ["s1"], [], [], 1, "m", repair_prompt="P",
        window=cast(Any, _window(1)), translations=_translations(1),
    ), "fenetre sans voisin stable"


def test_scene_risk_pre_mutation_snapshot_keeps_original_key() -> None:
    """The `scene_risk` row keeps the key of the call taken before mutation."""
    ctx = cast(Any, _context())
    window = cast(Any, _window())
    scene = _scene()
    live = _translations()
    snapshot = dict(live)
    call = repair_mod.scene_risk_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        scene=scene, goal="reformulate", window=window, translations=snapshot,
    )
    live["s2"] = "voisin reecrit par la reparation"
    live["s3"] = "cible reecrite par la reparation"
    row = repair_mod.scene_risk_row_key(
        ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P",
        scene=scene, goal="reformulate", window=window, translations=snapshot,
    )
    assert repair_mod.scene_risk_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        scene=scene, goal="reformulate", window=window, translations=snapshot,
    ) == call, "snapshot pre-mutation -> meme cle d'appel"
    assert row != call
    assert repair_mod.scene_risk_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        scene=scene, goal="reformulate", window=window, translations=live,
    ) != call, "le dictionnaire mute ne sert pas la tentative d'origine"


def test_attempt_key_and_prompt_include_term_constraints_and_strict() -> None:
    """A constrained/strict repair never reuses an unconstrained cache entry."""
    ctx = cast(Any, _context())
    window = cast(Any, _window())
    constraints = {
        "s3": [repair_mod.TermConstraint("LAO", "le Vieux", "exact")]
    }
    base = repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=_translations(),
    )
    constrained = repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=_translations(),
        term_constraints_by_segment=constraints,
    )
    strict = repair_mod.repair_key(
        ctx, ["s3"], [], [], 1, "m", repair_prompt="P",
        window=window, translations=_translations(),
        term_constraints_by_segment=constraints, strict=True,
    )
    assert constrained != base
    assert strict != constrained
    assert repair_mod.repair_row_key(
        ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P",
        window=window, translations=_translations(),
        term_constraints_by_segment=constraints, strict=True,
    ) != repair_mod.repair_row_key(
        ctx, ["s3"], [], [], 1, "m", "s3", repair_prompt="P",
        window=window, translations=_translations(),
        term_constraints_by_segment=constraints,
    )

    prompt = build_repair_messages(
        ctx, window, ["s3"], _translations(), [], [], "PROMPT",
        term_constraints_by_segment=constraints, strict=True,
    )[1]["content"]
    assert "TERMES IMPOS" in prompt
    assert "LAO" in prompt and "le Vieux" in prompt
    assert "REPRISE STRICTE" in prompt


def test_repair_instruction_forbids_any_addition_or_omission() -> None:
    """w008: a repair can neither add nor omit text."""
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
    )[1]["content"]
    assert repair_mod.NO_ADDITION_RULE in user
    for fragment in (
        "Ne rien ajouter",
        "ne rien omettre",
        "de clause",
        "ne pas réordonner",
        "frontières de phrase",
        "Seule la portion défectueuse",
    ):
        assert fragment in user, f"interdiction absente de la consigne : {fragment}"


def test_constrained_repair_also_forbids_any_addition_or_omission() -> None:
    """The rule also covers a repair guided by an imposed term."""
    constraints = {"s3": [repair_mod.TermConstraint("LAO", "le Vieux", "exact")]}
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
        term_constraints_by_segment=constraints,
    )[1]["content"]
    assert repair_mod.NO_ADDITION_RULE in user
    assert "Chaque traduction listée DOIT contenir" in user


def test_strict_repair_forbids_additions_and_rewriting_the_rest() -> None:
    """w008: the strict retry inserts the term without reformulating the rest."""
    constraints = {"s3": [repair_mod.TermConstraint("LAO", "le Vieux", "exact")]}
    user = build_repair_messages(
        cast(Any, _context()),
        cast(Any, _window()),
        ["s3"],
        _translations(),
        [],
        [],
        "PROMPT",
        term_constraints_by_segment=constraints,
        strict=True,
    )[1]["content"]
    assert "REPRISE STRICTE" in user
    assert repair_mod.NO_ADDITION_RULE in user
    assert "même si le reste de la phrase doit être reformulé" not in user
    assert "sans reformuler le reste de la phrase" in user
