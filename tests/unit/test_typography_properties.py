"""Propriétés de typographie par profil (V-2/H1, invariant 7)."""

from __future__ import annotations

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from factory.export import epub as epub_mod
from factory.export import typography as typ
from factory.ingestion import segmenter as segmenter_mod
from factory.languages import REGISTRY
from factory.qa import deterministic as deterministic_mod

_ALPHABET = st.sampled_from(
    list("aé 0:;!?»«\"'.-—–…<>/")
    + ["\u00a0", "\u202f", "\u2019", "\u201c", "\u201d", "「", "」", "\n", "<i>", "</i>", "<br/>"]
)
_text = st.lists(_ALPHABET, max_size=40).map("".join)
_PROFILES = tuple(sorted(REGISTRY))


def _alnum_casefold(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum()).casefold()


@pytest.mark.parametrize("language", _PROFILES)
@settings(max_examples=200, derandomize=True, deadline=None)
@given(text=_text)
@example(text='« x »')
@example(text="x\u00a0»")
@example(text="Quoi ? Oui ; non !")
@example(text="<i>le</i>")
def test_profile_idempotent(text: str, language: str) -> None:
    once = typ.apply_typography(text, language=language)
    assert typ.apply_typography(once, language=language) == once


@pytest.mark.parametrize("language", _PROFILES)
@settings(max_examples=200, derandomize=True, deadline=None)
@given(text=_text)
@example(text="<i>le</i>")
def test_profile_title_idempotent(text: str, language: str) -> None:
    once = typ.apply_typography(text, language=language, is_title=True)
    assert typ.apply_typography(once, language=language, is_title=True) == once


@pytest.mark.parametrize("language", _PROFILES)
@settings(max_examples=200, derandomize=True, deadline=None)
@given(text=_text)
def test_profile_preserves_inline_tags(text: str, language: str) -> None:
    for is_title in (False, True):
        output = typ.apply_typography(text, language=language, is_title=is_title)
        assert deterministic_mod.INLINE_TAG_RE.findall(output) == (
            deterministic_mod.INLINE_TAG_RE.findall(text)
        )


@pytest.mark.parametrize("language", _PROFILES)
@settings(max_examples=200, derandomize=True, deadline=None)
@given(text=_text)
def test_profile_preserves_alphanumeric_content(text: str, language: str) -> None:
    output = typ.apply_typography(text, language=language, is_title=True)
    assert _alnum_casefold(output) == _alnum_casefold(text)


def test_inline_tag_regex_inventory_is_not_divergent() -> None:
    patterns = {
        deterministic_mod.INLINE_TAG_RE.pattern,
        epub_mod._INLINE_TAG_RE.pattern,  # noqa: SLF001
        segmenter_mod._INLINE_TAG_RE.pattern,  # noqa: SLF001
    }
    flags = {
        deterministic_mod.INLINE_TAG_RE.flags,
        epub_mod._INLINE_TAG_RE.flags,  # noqa: SLF001
        segmenter_mod._INLINE_TAG_RE.flags,  # noqa: SLF001
    }
    assert len(patterns) == 1
    assert len(flags) == 1


@pytest.mark.parametrize("mark", [":", ";", "!", "?", "»"])
def test_fr_spacing_is_independent_from_model_output(mark: str) -> None:
    outputs = {
        typ.apply_typography(f"Quoi{space}{mark}", language="fr")
        for space in ("", " ", "\u00a0", "\u202f")
    }
    expected_space = "\u00a0" if mark in (":", "»") else "\u202f"
    assert outputs == {f"Quoi{expected_space}{mark}"}


@pytest.mark.parametrize("language", ["fr-CA", "fr_FR", "fra", "FR"])
def test_fr_locales_use_the_french_profile(language: str) -> None:
    assert typ.apply_typography('"x"', language=language) == typ.apply_typography('"x"', language="fr")


@pytest.mark.parametrize(
    "text",
    ["http://exemple.fr/a:b", "10:30", "1,234", "3.14"],
)
def test_fr_spacing_guards(text: str) -> None:
    assert typ.apply_typography(text, language="fr") == text


def test_fr_title_preserves_tags_and_typographic_spaces() -> None:
    assert typ.apply_typography("<i>le</i> retour\u00a0du roi", language="fr", is_title=True) == (
        "<i>Le</i> Retour\u00a0du Roi"
    )


def test_fix_spacing_keeps_consecutive_punctuation_glued() -> None:
    assert typ.fix_spacing('Quoi?! Non!!') == 'Quoi\u202f?! Non\u202f!!'

