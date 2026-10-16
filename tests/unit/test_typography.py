"""Tests unitaires de la typographie française (M5, invariant 7 : déterministe, hors LLM)."""

from __future__ import annotations

from factory.export import typography as typ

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


def test_apply_typography_identity_non_fr() -> None:
    """Hors-fr (en/other/none), la typographie est une identité : texte inchangé, idempotent."""
    src = '"Il dit : l\'épée--trancha." 1,234,567 le retour du roi'
    for lang in ("en", "other", "none"):
        once = typ.apply_typography(src, language=lang)
        assert once == src, lang
        assert typ.apply_typography(once, language=lang) == once, lang


def test_apply_typography_fr_default_and_explicit() -> None:
    """Le défaut (language='fr') et le 'fr' explicite reproduisent le pipeline historique."""
    src = '"Il dit : l\'épée--trancha."'
    expected = f"{OPEN}{NBSP}Il dit{NBSP}: l{AP}épée {EM} trancha.{NBSP}{CLOSE}"
    assert typ.apply_typography(src) == expected
    assert typ.apply_typography(src, language="fr") == expected
    once = typ.apply_typography(src)
    assert typ.apply_typography(once) == once  # idempotence du pipeline fr
