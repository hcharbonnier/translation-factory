"""Second chance tests (flagged segments): `settings.second_chance` gate
and dedicated idempotency keys (`second_chance_key` / `second_chance_row_key`).

The mechanism is a **gate**, never a default: it activates only if the
setting is set **and** the `second_chance_translator` role is configured
(design decision, `docs/rapport.md` §6) - measurable A/B objective
(ablation) before any default activation.
"""

from __future__ import annotations

import pytest

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import AssembledContext, Continuity, Window, assemble_context
from factory.llm.roles import SECOND_CHANCE_ROLE, ModelsConfig, RoleConfig
from factory.models.bible import Bible
from factory.models.ir import Segment as IrSegment
from factory.models.qa import QaCategory, QaIssue, QaSeverity
from factory.translation import repair as repair_mod
from factory.translation.pipeline import _second_chance_cfg


def _models(*, with_second_chance: bool = True) -> ModelsConfig:
    roles = {
        "translator": RoleConfig(model="nvidia-nemotron-x"),
        "judge": RoleConfig(model="lfm2.5-8b-a1b"),
    }
    if with_second_chance:
        roles[SECOND_CHANCE_ROLE] = RoleConfig(model="unsloth/qwen3.8-27b")
    return ModelsConfig(version=1, roles=roles)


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
        prompt_version="v1",
    )


def _issue() -> list[QaIssue]:
    return [
        QaIssue(
            segment_id="w1.c0001.p00001",
            category=QaCategory.ACCURACY,
            severity=QaSeverity.MAJOR,
            description="omission",
        )
    ]


# ---------------------------------------------------------------------------
# Gate: setting AND configured role, otherwise no new behavior.
# ---------------------------------------------------------------------------


def test_second_chance_setting_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACTORY_SECOND_CHANCE", raising=False)
    assert Settings(_env_file=None).second_chance is False


def test_second_chance_setting_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`FACTORY_SECOND_CHANCE=1` arms the gate (documented variable name)."""
    monkeypatch.setenv("FACTORY_SECOND_CHANCE", "1")
    assert Settings(_env_file=None).second_chance is True


def test_second_chance_gate_needs_setting() -> None:
    """Setting absent: `None` even if the role is configured (gate, not a default)."""
    settings = Settings(_env_file=None, second_chance=False)
    assert _second_chance_cfg(_models(), settings) is None


def test_second_chance_gate_needs_role() -> None:
    """Setting set but role absent: `None` (nothing to activate)."""
    settings = Settings(_env_file=None, second_chance=True)
    assert _second_chance_cfg(_models(with_second_chance=False), settings) is None


def test_second_chance_gate_open() -> None:
    """Setting set + role configured: the role is resolved (dedicated spec)."""
    settings = Settings(_env_file=None, second_chance=True)
    cfg = _second_chance_cfg(_models(), settings)
    assert cfg is not None
    assert cfg.model == "unsloth/qwen3.8-27b"


# ---------------------------------------------------------------------------
# Dedicated idempotency keys (invariant 6): `second_chance` namespace, spec of the
# dedicated role + attempt index; the row derives from the call key + segment.
# ---------------------------------------------------------------------------


def test_second_chance_keys_have_own_namespace() -> None:
    """Same defect material: repair and second chance are two distinct calls."""
    ctx = _context()
    issues = _issue()
    repair = repair_mod.repair_key(ctx, ["s1"], issues, [], 2, "m/sc", repair_prompt="PROMPT")
    second = repair_mod.second_chance_key(ctx, ["s1"], issues, [], 2, "m/sc", repair_prompt="PROMPT")
    assert repair != second
    row_repair = repair_mod.repair_row_key(
        ctx, ["s1"], issues, [], 2, "m/sc", "s1", repair_prompt="PROMPT"
    )
    row_second = repair_mod.second_chance_row_key(
        ctx, ["s1"], issues, [], 2, "m/sc", "s1", repair_prompt="PROMPT"
    )
    assert row_repair != row_second


def test_second_chance_key_reflects_attempt_and_model() -> None:
    """The role spec and the attempt index enter the key (invariant 6)."""
    ctx = _context()
    issues = _issue()
    base = repair_mod.second_chance_key(ctx, ["s1"], issues, [], 1, "m/sc", repair_prompt="PROMPT")
    assert repair_mod.second_chance_key(
        ctx, ["s1"], issues, [], 2, "m/sc", repair_prompt="PROMPT"
    ) != base
    assert repair_mod.second_chance_key(
        ctx, ["s1"], issues, [], 1, "m/other", repair_prompt="PROMPT"
    ) != base
    assert repair_mod.second_chance_key(
        ctx, ["s1"], issues, [], 1, "m/sc", repair_prompt="autre PROMPT"
    ) != base, "l'empreinte de contenu du prompt change la clé (§6.1 : édition en place)"


def test_second_chance_row_key_derives_from_call_key() -> None:
    """Row key = call material + segment ID (invariant 1)."""
    ctx = _context()
    issues = _issue()
    row_a = repair_mod.second_chance_row_key(
        ctx, ["s1"], issues, [], 1, "m/sc", "s1", repair_prompt="PROMPT"
    )
    row_b = repair_mod.second_chance_row_key(
        ctx, ["s1"], issues, [], 1, "m/sc", "s2", repair_prompt="PROMPT"
    )
    assert row_a != row_b
    assert row_a == repair_mod.second_chance_row_key(
        ctx, ["s1"], _issue(), [], 1, "m/sc", "s1", repair_prompt="PROMPT"
    )


def test_attempt_key_for_dispatches_through_public_builders() -> None:
    """The call key of `repair_window` goes through the public API of the namespace
    (`repair_key` / `second_chance_key`) - the contract pinned by the tests is
    the one executed in production."""
    ctx = _context()
    issues = _issue()
    assert repair_mod.attempt_key_for(
        "repair", ctx, ["s1"], issues, [], 2, "m/t", repair_prompt="PROMPT"
    ) == (
        repair_mod.repair_key(ctx, ["s1"], issues, [], 2, "m/t", repair_prompt="PROMPT")
    )
    assert repair_mod.attempt_key_for(
        "second_chance", ctx, ["s1"], issues, [], 2, "m/sc", repair_prompt="PROMPT"
    ) == (
        repair_mod.second_chance_key(ctx, ["s1"], issues, [], 2, "m/sc", repair_prompt="PROMPT")
    )


def test_attempt_key_for_unknown_namespace_raises() -> None:
    """Unknown namespace: explicit error, never a silent fallback."""
    ctx = _context()
    with pytest.raises(ValueError, match="namespace"):
        repair_mod.attempt_key_for("autre", ctx, ["s1"], [], [], 1, "m/t", repair_prompt="PROMPT")
