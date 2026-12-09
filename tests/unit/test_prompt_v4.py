"""v4 prompt tests: shared constraints fragment (R7/F2), absence of
JSON prose (R11), compatibility of frozen versions (N2)."""

from __future__ import annotations

import pathlib

from factory.translation.repair import load_repair_prompt
from factory.translation.translator import (
    CONSTRAINTS_TOKEN,
    expand_constraints,
    load_constraints_fragment,
    load_translate_prompt,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"


def test_v4_translate_and_repair_share_constraints_fragment() -> None:
    """R7/F2: repair carries the translation constraints, via the same fragment."""
    fragment = load_constraints_fragment(PROMPTS_DIR, "v4")
    assert "balisage inline" in fragment
    assert "guillemets typographiques" in fragment
    assert "rythme" in fragment
    assert "Les termes de la bible" in fragment, "la règle de terminologie vit dans le fragment"
    assert "address matrix" in fragment, "la règle de matrice vit dans le fragment"
    for name, loader in (("translate", load_translate_prompt), ("repair", load_repair_prompt)):
        prompt = loader(PROMPTS_DIR, "v4")
        assert CONSTRAINTS_TOKEN not in prompt, f"{name} : jeton non développé"
        assert "balisage inline" in prompt, f"{name} : contraintes de traduction absentes"
        assert "guillemets typographiques" in prompt, f"{name} : contraintes absentes"
        assert "Les termes de la bible" in prompt, f"{name} : règle de terminologie absente"


def test_v4_prompts_carry_no_json_shape_echo() -> None:
    """R11: no more prose description of the JSON shape (the schema carries it)."""
    for name in ("translate.md", "repair.md", "judge.md"):
        content = (PROMPTS_DIR / "v4" / name).read_text(encoding="utf-8")
        assert '{ "translations"' not in content, name
        assert '"issues": [' not in content, name
        assert "de la forme" not in content, name


def test_v3_prompts_stay_frozen_without_fragment() -> None:
    """N2: v1-v3 are frozen - the fragment mechanism does not touch them."""
    raw = (PROMPTS_DIR / "v3" / "repair.md").read_text(encoding="utf-8")
    assert load_repair_prompt(PROMPTS_DIR, "v3") == raw
    raw_translate = (PROMPTS_DIR / "v3" / "translate.md").read_text(encoding="utf-8")
    assert load_translate_prompt(PROMPTS_DIR, "v3") == raw_translate


def test_expand_constraints_without_token_is_identity() -> None:
    assert expand_constraints("texte nu", PROMPTS_DIR, "v4") == "texte nu"
