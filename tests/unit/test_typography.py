"""Tests unitaires de la typographie française (M5, invariant 7 : déterministe, hors LLM)."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory.export import typography as typ

_GOLDEN_ROOT = Path(__file__).resolve().parent.parent / "golden" / "typography"
_GOLDEN_CASES = sorted(_GOLDEN_ROOT.glob("*/*.in.txt"))
_GOLDEN_OUTPUTS = sorted(_GOLDEN_ROOT.glob("*/*.out.txt"))

NBSP = "\u00a0"
NNBSP = "\u202f"
AP = "\u2019"  # '
EM = "\u2014"  # —
OPEN = "\u00ab"  # «
CLOSE = "\u00bb"  # »
IN_OPEN = "\u201c"  # “
IN_CLOSE = "\u201d"  # ”


def test_fix_apostrophes() -> None:
    assert typ.fix_apostrophes("l'épée") == f"l{AP}épée"
    assert typ.fix_apostrophes("d'abord et s'asseoir") == f"d{AP}abord et s{AP}asseoir"
    assert typ.fix_apostrophes("épée") == "épée"  # pas d'apostrophe
    assert typ.fix_apostrophes("it's") == f"it{AP}s"  # règle locale (lettre + lettre)


def test_convert_quotes_single() -> None:
    assert typ.convert_quotes('"Bonjour."') == f"{OPEN}{NBSP}Bonjour.{NBSP}{CLOSE}"


def test_convert_quotes_multiple() -> None:
    src = '"A." Elle dit "B."'
    expected = f"{OPEN}{NBSP}A.{NBSP}{CLOSE} Elle dit {OPEN}{NBSP}B.{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_nested() -> None:
    src = '"Il a dit "va" et partit."'
    expected = f"{OPEN}{NBSP}Il a dit {IN_OPEN}{NNBSP}va{NNBSP}{IN_CLOSE} et partit.{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_chinese_corner() -> None:
    assert typ.convert_quotes("「你好」") == f"{OPEN}{NBSP}你好{NBSP}{CLOSE}"


def test_convert_quotes_after_apostrophe_opens() -> None:
    """w004 : l'ouverture après une apostrophe d'élision n'est jamais un fermant."""
    src = "l'\"accumulateur spirituel\""
    expected = f"l'{OPEN}{NBSP}accumulateur spirituel{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_after_typographic_apostrophe_opens() -> None:
    src = f"d{AP}\"épée\""
    expected = f"d{AP}{OPEN}{NBSP}épée{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_after_apostrophe_multiple_pairs() -> None:
    src = "l'\"A\" puis d'\"B\""
    expected = f"l'{OPEN}{NBSP}A{NBSP}{CLOSE} puis d'{OPEN}{NBSP}B{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_without_quotes_unchanged() -> None:
    src = "Rien à signaler : l'accumulateur tient."
    assert typ.convert_quotes(src) == src


def test_apply_typography_quote_after_apostrophe_w004() -> None:
    src = "Il posa l'\"accumulateur spirituel\" sur la table."
    expected = f"Il posa l'{OPEN}{NBSP}accumulateur spirituel{NBSP}{CLOSE} sur la table."
    assert typ.apply_typography(src) == expected
    assert typ.apply_typography(expected) == expected  # idempotence


def test_apply_typography_quote_after_apostrophe_keeps_apostrophe() -> None:
    out = typ.apply_typography("l'\"accumulateur\"")
    assert out.startswith("l'")


def test_apply_typography_quote_after_apostrophe_uses_profile_pair() -> None:
    """La paire de guillemets reste portée par le profil cible, pas en dur."""
    assert typ.apply_typography("l'\"X\"", language="fr") == (
        f"l'{OPEN}{NBSP}X{NBSP}{CLOSE}"
    )
    assert typ.apply_typography("l'\"X\"", language="en") == "l'\u201cX\u201d"


def test_convert_quotes_closing_after_apostrophe_stays_closing() -> None:
    """Fragment cité fini par une apostrophe : le fermant ne devient pas un ouvrant."""
    src = "\"l'\""
    expected = f"{OPEN}{NBSP}l'{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_closing_after_apostrophe_after_pair() -> None:
    src = "\"A\" \"l'\""
    expected = f"{OPEN}{NBSP}A{NBSP}{CLOSE} {OPEN}{NBSP}l'{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_convert_quotes_segment_final_closing_quote_stays_closing() -> None:
    """Segment commencé dans un paragraphe précédent : le fermant final reste fermant."""
    src = 'Il partit."'
    expected = f"Il partit.{NBSP}{CLOSE}"
    assert typ.convert_quotes(src) == expected


def test_apply_typography_closing_after_apostrophe_idempotent() -> None:
    src = "\"l'\""
    expected = f"{OPEN}{NBSP}l'{NBSP}{CLOSE}"
    assert typ.apply_typography(src) == expected
    assert typ.apply_typography(expected) == expected


def test_convert_quotes_idempotent() -> None:
    for src in ('"Il a dit "va"."', "« déjà fait »", '「x」 "y"'):
        once = typ.convert_quotes(src)
        assert typ.convert_quotes(once) == once


def test_convert_quotes_preserves_inline_tags() -> None:
    assert typ.convert_quotes('il dit "oui" en <i>silence</i>') == (
        f"il dit {OPEN}{NBSP}oui{NBSP}{CLOSE} en <i>silence</i>"
    )


def test_fix_spacing() -> None:
    assert typ.fix_spacing("bonjour : oui") == f"bonjour{NBSP}: oui"
    assert typ.fix_spacing("fin ! oui") == f"fin{NNBSP}! oui"
    assert typ.fix_spacing("liste ; puis ?") == f"liste{NNBSP}; puis{NNBSP}?"
    assert typ.fix_spacing("http://exemple.fr") == "http://exemple.fr"  # '://' préservé
    assert typ.fix_spacing("10:30") == "10:30"  # horodatage préservé


def test_normalize_dashes() -> None:
    assert typ.normalize_dashes("a--b") == f"a {EM} b"
    assert typ.normalize_dashes(f"a{EM}b") == f"a {EM} b"
    assert typ.normalize_dashes("fin---suite") == f"fin {EM} suite"
    assert typ.normalize_dashes("1990\u20132000") == "1990\u20132000"  # plage (chiffres)
    assert typ.normalize_dashes("porte-manteau") == "porte-manteau"  # trait d'union


def test_format_ellipsis() -> None:
    assert typ.format_ellipsis("il s'arrêta...") == "il s'arrêta\u2026"
    assert typ.format_ellipsis("pas de point") == "pas de point"


def test_format_numbers() -> None:
    assert typ.format_numbers("1,234,567") == f"1{NNBSP}234{NNBSP}567"
    assert typ.format_numbers("1,234") == "1,234"  # ambiguïté décimale : préservé
    assert typ.format_numbers("3.14") == "3.14"
    assert typ.format_numbers("Il a 1,000,000 pièces") == f"Il a 1{NNBSP}000{NNBSP}000 pièces"


def test_format_ordinals() -> None:
    assert typ.format_ordinals("the 1st floor") == "the 1er floor"
    assert typ.format_ordinals("2nd, 3rd, 4th") == "2e, 3e, 4e"
    assert typ.format_ordinals("chapter 11") == "chapter 11"  # sans suffixe : préservé


def test_title_case() -> None:
    assert typ.title_case("le retour du roi") == "Le Retour du Roi"
    assert typ.title_case("La cité des ombres") == "La Cité des Ombres"
    assert typ.title_case("l'essai") == "L'essai"
    assert typ.title_case("") == ""


def test_apply_typography_full() -> None:
    src = '"Il dit : l\'épée--trancha."'
    expected = f"{OPEN}{NBSP}Il dit{NBSP}: l{AP}épée {EM} trancha.{NBSP}{CLOSE}"
    assert typ.apply_typography(src) == expected


def test_apply_typography_idempotent() -> None:
    samples = [
        '"Il dit : l\'épée--trancha."',
        '"A" "B"',
        "l'\"accumulateur spirituel\"",
        "\"l'\"",
        "1,234,567 pièces",
        "le retour du roi",
        "fin ! et puis ; enfin",
        "il a dit « déjà typographié »",
    ]
    for src in samples:
        once = typ.apply_typography(src)
        assert typ.apply_typography(once) == once, src


def test_apply_typography_title() -> None:
    assert typ.apply_typography("le retour du roi", is_title=True) == "Le Retour du Roi"


def test_apply_typography_identity_declared() -> None:
    """`other`/`none` = identité **déclarée** : texte inchangé, idempotent (E-1)."""
    src = '"Il dit : l\'épée--trancha." 1,234,567 le retour du roi'
    for lang in ("other", "none"):
        once = typ.apply_typography(src, language=lang)
        assert once == src, lang
        assert typ.apply_typography(once, language=lang) == once, lang


def test_apply_typography_en() -> None:
    """Profil anglais (E-1) : guillemets « » → “ ”, casse de phrase, pas de
    séparateur de milliers ni d'ordinaux français."""
    src = '"Il dit : l\'épée--trancha." 1,234,567 the 1st floor'
    out = typ.apply_typography(src, language="en")
    assert out.startswith("\u201c") and "trancha.\u201d" in out
    assert f"l{AP}épée {EM} trancha" in out
    assert "1,234,567" in out  # ambiguïté décimale : conservé (E-2)
    assert "1st" in out  # pas d'ordinal français en cible anglaise
    assert typ.apply_typography(out, language="en") == out


def test_apply_typography_en_glues_quotes() -> None:
    """Hors fr, l'espace parasite avant ``:`` et l'espace interne des guillemets sont retirés."""
    out = typ.apply_typography('"Bonjour : oui"', language="en")
    assert out == "\u201cBonjour: oui\u201d"


def test_apply_typography_sentence_case_titles() -> None:
    """Casse de titre `sentence` (E-1) : première lettre seulement."""
    assert typ.apply_typography("le retour du roi", language="en", is_title=True) == (
        "Le retour du roi"
    )
    assert typ.apply_typography("1er étage", language="en", is_title=True) == "1er étage"
    assert typ.apply_typography("<i>le</i> retour", language="en", is_title=True) == (
        "<i>Le</i> retour"
    )


def test_apply_typography_dash_dialogue_es() -> None:
    """Profil espagnol (dialogue_style `dash`) : tiret initial converti, collé."""
    out = typ.apply_typography("-Hola, dijo.", language="es")
    assert out == "\u2014Hola, dijo."
    out2 = typ.apply_typography("\u2014 Hola.", language="es")
    assert out2 == "\u2014Hola."
    assert typ.apply_typography(out, language="es") == out


def test_apply_typography_dash_dialogue_ru_spaced() -> None:
    """Russe : tiret de dialogue espacé (convention « — Привет »)."""
    out = typ.apply_typography("-Привет!", language="ru")
    assert out == "\u2014 Привет!"
    assert typ.apply_typography(out, language="ru") == out


def test_apply_typography_leading_minus_number_not_dialogue() -> None:
    """Signe moins initial devant un nombre : jamais converti en tiret de dialogue."""
    assert typ.apply_typography("-5 puntos", language="es") == "-5 puntos"
    assert typ.apply_typography("-5 градусов", language="ru") == "-5 градусов"
    assert typ.apply_typography("- 5 mètres", language="fr") == "- 5 mètres"


def test_apply_typography_ja_quotes() -> None:
    """Profil japonais : guillemets droits/curly → 「…」, pas d'espace interne."""
    out = typ.apply_typography('"こんにちは"', language="ja")
    assert out == "\u300cこんにちは\u300d"
    out2 = typ.apply_typography("\u300e こん \u300f", language="ja")
    assert out2 == "\u300eこん\u300f"  # espaces internes retirés (collé)
    assert typ.apply_typography(out, language="ja") == out


def test_apply_typography_zh_straight_quotes_cjk_glued() -> None:
    """Guillemets droits collés à du CJK : rôle par profondeur, pas « fermant » partout."""
    out = typ.apply_typography('他说"你好"。', language="zh-s")
    assert out == "他说\u201c你好\u201d。"
    assert typ.apply_typography(out, language="zh-s") == out


def test_apply_typography_fr_default_and_explicit() -> None:
    """Le défaut (language='fr') et le 'fr' explicite reproduisent le pipeline historique."""
    src = '"Il dit : l\'épée--trancha."'
    expected = f"{OPEN}{NBSP}Il dit{NBSP}: l{AP}épée {EM} trancha.{NBSP}{CLOSE}"
    assert typ.apply_typography(src) == expected
    assert typ.apply_typography(src, language="fr") == expected
    once = typ.apply_typography(src)
    assert typ.apply_typography(once) == once  # idempotence du pipeline fr


def _golden_case_id(path: Path, suffix: str) -> str:
    return f"{path.parent.name}/{path.name.removesuffix(suffix)}"


def _read_fixture(path: Path) -> str:
    """Lit une fixture exacte : UTF-8 valide et aucun CR (politique LF du depot)."""
    raw = path.read_bytes()
    assert b"\r" not in raw, f"{path}: byte CR interdit (conversion CRLF)"
    return raw.decode("utf-8")


def test_golden_fixtures_exist() -> None:
    """Les paires (input, expected) couvrent au moins le profil de reference et un autre."""
    profiles = {path.parent.name for path in _GOLDEN_CASES}
    assert {"fr", "en", "other"} <= profiles


def test_golden_fixtures_are_paired() -> None:
    """Chaque entree a sa sortie attendue, et reciproquement (pas de fichier orphelin)."""
    inputs = {_golden_case_id(path, ".in.txt") for path in _GOLDEN_CASES}
    outputs = {_golden_case_id(path, ".out.txt") for path in _GOLDEN_OUTPUTS}
    assert inputs == outputs


def test_golden_fixtures_are_utf8_lf_with_exact_spacing_bytes() -> None:
    """Octets verifies : UTF-8 sans CR, et espaces uniquement ASCII, U+00A0 ou U+202F."""
    allowed_spaces = {" ", NBSP, NNBSP}
    for path in (*_GOLDEN_CASES, *_GOLDEN_OUTPUTS):
        text = _read_fixture(path)
        spaces = {ch for ch in text if ch.isspace()}
        assert spaces <= allowed_spaces, f"{path}: espaces inattendues {spaces!r}"

    fr_outputs = sorted((_GOLDEN_ROOT / "fr").glob("*.out.txt"))
    assert any(NBSP.encode("utf-8") in path.read_bytes() for path in fr_outputs)
    assert any(NNBSP.encode("utf-8") in path.read_bytes() for path in fr_outputs)


@pytest.mark.parametrize(
    "in_path",
    _GOLDEN_CASES,
    ids=lambda path: _golden_case_id(path, ".in.txt"),
)
def test_typography_golden(in_path: Path) -> None:
    """Sortie exacte par profil, puis idempotence : appliquer deux fois = une fois."""
    profile = in_path.parent.name
    expected_path = in_path.with_name(f"{in_path.name.removesuffix('.in.txt')}.out.txt")
    assert expected_path.is_file(), f"sortie attendue manquante : {expected_path}"
    source = _read_fixture(in_path)
    expected = _read_fixture(expected_path)
    actual = typ.apply_typography(source, language=profile)
    assert actual == expected
    assert typ.apply_typography(actual, language=profile) == actual
