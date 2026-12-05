"""Profils de langue multilingues : schéma explicite, détection, typographie.

Couvre le jeu prioritaire (en, es, de, it, pt, ru, ja, ko, zh-Hant, ar, hi) :
statut explicite, métadonnées de script/sens, typographie déterministe et
idempotente, conversion des guillemets/dialogues, repli identité, absence de
fuite entre profils, et non-régression dorée du profil de référence ``fr``.
"""

from __future__ import annotations

import pytest

from factory.export import typography as typ
from factory.languages import (
    DIRECTION_LTR,
    DIRECTION_RTL,
    PRIORITY_LANGUAGES,
    TYPOGRAPHY_REGISTRY,
    ProfileStatus,
    detect_source_language,
    get_profile,
    is_rtl,
    language_inventory,
    script_counts,
)

NBSP = "\u00a0"
NNBSP = "\u202f"
EM = "\u2014"

#: Guillemets canoniques attendus pour une réplique simple ``"x"``.
_QUOTE_EXPECTATIONS: dict[str, str] = {
    "fr": f"\u00ab{NBSP}x{NBSP}\u00bb",
    "en": "\u201cx\u201d",
    "es": "\u00abx\u00bb",
    "de": "\u201ex\u201c",
    "it": "\u00abx\u00bb",
    "pt": "\u00abx\u00bb",
    "ru": "\u00abx\u00bb",
    "ja": "\u300cx\u300d",
    "zh-s": "\u201cx\u201d",
    "zh-t": "\u201cx\u201d",
    "ko": "\u201cx\u201d",
    "ar": "\u00abx\u00bb",
    "hi": "\u201cx\u201d",
}

#: Espace canonique avant ``%`` (``None`` = règle inactive, texte inchangé).
_PERCENT_EXPECTATIONS: dict[str, str] = {
    "fr": "50 %",
    "en": "50%",
    "es": f"50{NBSP}%",
    "de": f"50{NBSP}%",
    "it": "50%",
    "pt": "50%",
    "ru": f"50{NBSP}%",
    "ja": "50%",
    "zh-t": "50%",
    "ko": "50%",
    "ar": "50%",
    "hi": "50%",
}

#: Séparateur de milliers attendu pour ``1,234,567``.
_NUMBER_EXPECTATIONS: dict[str, str] = {
    "fr": f"1{NNBSP}234{NNBSP}567",
    "en": "1,234,567",
    "es": "1.234.567",
    "de": "1.234.567",
    "it": "1.234.567",
    "pt": "1.234.567",
    "ru": f"1{NBSP}234{NBSP}567",
    "ja": "1,234,567",
    "zh-t": "1,234,567",
    "ko": "1,234,567",
    "ar": "1\u066c234\u066c567",
    "hi": "1,234,567",
}


def _alnum(text: str) -> str:
    """Contenu alphanumérique comparable (sémantique du texte, pas la ponctuation)."""
    return "".join(ch for ch in text if ch.isalnum())


# ---------------------------------------------------------------------------
# Schéma explicite et inventaire.
# ---------------------------------------------------------------------------


def test_priority_languages_are_explicitly_implemented() -> None:
    for code in PRIORITY_LANGUAGES:
        profile = get_profile(code)
        assert profile.code == code, code
        assert profile.status is ProfileStatus.IMPLEMENTED, code
        assert profile.script is not None, code
        assert profile.direction in (DIRECTION_LTR, DIRECTION_RTL), code
        assert profile.typography in TYPOGRAPHY_REGISTRY, code
        assert not TYPOGRAPHY_REGISTRY[profile.typography].identity, code


def test_every_registered_profile_has_explicit_status_and_reason() -> None:
    inventory = language_inventory()
    identity_codes = [entry.code for entry in inventory if entry.status is ProfileStatus.IDENTITY]
    assert identity_codes == ["other"]
    for entry in inventory:
        assert entry.status in (ProfileStatus.IMPLEMENTED, ProfileStatus.IDENTITY)
        assert entry.status_reason, entry.code
        if entry.status is ProfileStatus.IDENTITY:
            assert entry.typography_identity, entry.code
        else:
            assert not entry.typography_identity, entry.code


def test_inventory_describes_script_direction_and_typography() -> None:
    inventory = {entry.code: entry for entry in language_inventory()}
    assert inventory["ar"].direction == DIRECTION_RTL
    assert inventory["ar"].script == "arabic"
    assert inventory["hi"].direction == DIRECTION_LTR
    assert inventory["hi"].script == "devanagari"
    assert inventory["ja"].quote_open == "\u300c"
    assert inventory["de"].quote_open == "\u201e"
    assert inventory["fr"].percent_space is None
    assert inventory["en"].percent_space == ""


def test_arabic_and_hindi_declare_their_dialogue_quotes() -> None:
    """Le profil source porte ses guillemets (segmenter + QA lisent ce champ)."""
    assert "\u00ab" in get_profile("ar").dialog_quotes
    assert "\u00bb" in get_profile("ar").dialog_quotes
    assert "\u201c" in get_profile("hi").dialog_quotes
    assert "\u201d" in get_profile("hi").dialog_quotes


def test_arabic_and_hindi_profiles_satisfy_the_qa_adapter_contract() -> None:
    """Contrat QA agnostique : script, résiduel, séparateurs et guillemets.

    La branche `qa-language-agnostic` lit `script`, `residual_re`,
    `number_separators` et le jeu de guillemets du profil ; ces valeurs doivent
    être réelles pour `ar`/`hi` (au lieu du repli `other`), sans dépendre de la
    typographie seule.
    """
    ar = get_profile("ar")
    hi = get_profile("hi")
    assert ar.script == "arabic"
    assert hi.script == "devanagari"
    assert ar.residual_re is not None and ar.residual_re.search("مرحبا")
    assert hi.residual_re is not None and hi.residual_re.search("नमस्ते")
    assert "\u066c" in ar.number_separators
    assert ar.dialog_quotes and hi.dialog_quotes


def test_direction_metadata_is_declarative() -> None:
    assert get_profile("ar").direction == DIRECTION_RTL
    assert is_rtl("ar") is True
    assert is_rtl("ar-SA") is True
    assert is_rtl("hi") is False
    assert is_rtl("fr") is False
    assert is_rtl("unknown") is False


# ---------------------------------------------------------------------------
# Détection de script / de source.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("مرحبا بالعالم", "ar"),
        ("नमस्ते दुनिया", "hi"),
        ("안녕하세요", "ko"),
        ("Привет мир", "ru"),
        ("こんにちは", "ja"),
        ("你好世界", "zh-s"),
        ("他走進了房間，看了看四周。", "zh-t"),
        ("He walked into the room. It was very dark.", "en"),
        ("Il est entré dans la pièce. C'était très sombre.", "fr"),
        ("", "other"),
        ("12345 !!!", "other"),
    ],
)
def test_detect_source_language_priority_set(text: str, expected: str) -> None:
    assert detect_source_language(text) == expected


def test_script_counts_view_keeps_historical_keys() -> None:
    """Le comptage consommé par l'ingestion garde ses clés (pas d'effet de bord)."""
    counts = script_counts("안녕하세요 नमस्ते مرحبا")
    assert set(counts) == {"latin", "cjk", "kana", "cyrillique", "arabe"}
    assert counts["latin"] == 0


# ---------------------------------------------------------------------------
# Typographie : guillemets, dialogues, pourcentages, nombres.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", sorted(_QUOTE_EXPECTATIONS))
def test_quote_conversion_per_profile(code: str) -> None:
    assert typ.apply_typography('"x"', language=code) == _QUOTE_EXPECTATIONS[code]


@pytest.mark.parametrize("code", ["es", "ru"])
def test_dialogue_dash_conversion(code: str) -> None:
    out = typ.apply_typography("-Bonjour.", language=code)
    assert out.startswith(EM)
    assert typ.apply_typography(out, language=code) == out


@pytest.mark.parametrize("code", sorted(_PERCENT_EXPECTATIONS))
def test_percent_formatting_per_profile(code: str) -> None:
    expected = _PERCENT_EXPECTATIONS[code]
    assert typ.apply_typography("50 %", language=code) == expected
    assert typ.apply_typography(expected, language=code) == expected


@pytest.mark.parametrize("code", sorted(_NUMBER_EXPECTATIONS))
def test_number_grouping_per_profile(code: str) -> None:
    expected = _NUMBER_EXPECTATIONS[code]
    assert typ.apply_typography("1,234,567", language=code) == expected
    assert typ.apply_typography(expected, language=code) == expected


@pytest.mark.parametrize("code", ["en", "de", "ru", "ar", "hi"])
def test_ambiguous_or_decimal_numbers_are_untouched(code: str) -> None:
    for source in ("1,234", "1.234,56", "1,234,567.89", "1,234,567\u066b89", "3.14"):
        assert typ.apply_typography(source, language=code) == source, (code, source)


def test_fr_legacy_number_and_percent_behaviour_is_frozen() -> None:
    """Non-régression : le profil de référence ne reçoit aucune règle nouvelle.

    ``fr`` conserve son pipeline historique : groupement par virgules seulement,
    règle pourcentage inactive, ``1,234,567.89`` reste réécrit comme avant.
    """
    typo = TYPOGRAPHY_REGISTRY[get_profile("fr").typography]
    assert typo.format_numbers is True
    assert typo.percent_space is None
    assert typo.number_thousands_sep is None
    assert typ.apply_typography("50 %", language="fr") == "50 %"
    assert typ.apply_typography("50%", language="fr") == "50%"
    assert typ.apply_typography("1 234 567", language="fr") == "1 234 567"
    assert typ.apply_typography("1,234", language="fr") == "1,234"
    assert typ.apply_typography("3.14", language="fr") == "3.14"
    assert typ.apply_typography("1,234,567.89", language="fr") == f"1{NNBSP}234{NNBSP}567.89"


# ---------------------------------------------------------------------------
# Idempotence, fuites entre profils, RTL.
# ---------------------------------------------------------------------------


_IDEMPOTENCE_SAMPLES = (
    '"Il dit : l\'épée--trancha."',
    '"A" "B"',
    "1,234,567 pièces",
    "50 % de 1,234,567",
    "« déjà typographié »",
    '"مرحبا" 50 %',
    '"नमस्ते" 1 234 567',
    "-Hola.",
    "-Привет!",
)


@pytest.mark.parametrize("code", [*PRIORITY_LANGUAGES, "fr", "other"])
def test_typography_is_idempotent_per_profile(code: str) -> None:
    for source in _IDEMPOTENCE_SAMPLES:
        once = typ.apply_typography(source, language=code)
        assert typ.apply_typography(once, language=code) == once, (code, source)


def test_no_cross_profile_leakage_of_spacing_or_quotes() -> None:
    assert typ.apply_typography("a : b", language="fr") == f"a{NBSP}: b"
    for code in ("en", "es", "de", "it", "pt", "ru", "ja", "zh-t", "ko", "ar", "hi"):
        out = typ.apply_typography("a : b", language=code)
        assert NBSP not in out, code
        assert out == "a: b", code

    assert "\u201e" not in typ.apply_typography('"x"', language="en")
    assert "\u300c" not in typ.apply_typography('"x"', language="fr")
    assert "\u00ab" not in typ.apply_typography('"x"', language="de")
    assert "\u201c" not in typ.apply_typography('"x"', language="ar")


def test_arabic_rtl_handling_preserves_text_semantics() -> None:
    source = '"مرحبا بالعالم، ١٢٣٤"'
    out = typ.apply_typography(source, language="ar")
    assert out == "\u00abمرحبا بالعالم، ١٢٣٤\u00bb"
    assert _alnum(out) == _alnum(source)
    assert out != "".join(reversed(source))
    assert typ.apply_typography(out, language="ar") == out
    for mark in ("\u200e", "\u200f", "\u061c", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e"):
        assert mark not in out


def test_arabic_glued_quote_role_is_scoped_to_arabic_profiles() -> None:
    """Le rôle de guillemet collé aux lettres arabes n'altère pas le legacy `fr`."""
    from factory.export.typography import _straight_quote_role

    text = 'قال"'
    assert _straight_quote_role(text, 3) is False
    assert _straight_quote_role(text, 3, glued_scripts=True) is None


def test_unknown_language_falls_back_to_explicit_identity() -> None:
    source = '"x" 50 % 1,234,567'
    profile = get_profile("sv")
    assert profile.code == "other"
    assert profile.status is ProfileStatus.IDENTITY
    assert profile.typography == "none"
    assert profile.direction == DIRECTION_LTR
    assert typ.apply_typography(source, language="sv") == source
    assert typ.apply_typography(source, language="xx-unknown") == source


# ---------------------------------------------------------------------------
# Chapitrage du jeu prioritaire (source).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "line", "number"),
    [
        ("ar", "الفصل 12: البداية", 12),
        ("hi", "अध्याय 7 - शुरुआत", 7),
        ("ru", "Глава 9. Возвращение", 9),
        ("ko", "제12장 돌아온 날", 12),
    ],
)
def test_priority_chapter_rules(code: str, line: str, number: int) -> None:
    profile = get_profile(code)
    matched = []
    for rule in profile.chapter_rules:
        match = rule.pattern.match(line)
        if match:
            matched.append(rule.parse_number(match.group(1)))
    assert number in matched, (code, matched)


# ---------------------------------------------------------------------------
# Golden de non-régression du profil de référence fr.
# ---------------------------------------------------------------------------


_FR_GOLDEN: tuple[tuple[str, str], ...] = (
    ('"Il dit : l\'épée--trancha."', f"\u00ab{NBSP}Il dit{NBSP}: l\u2019épée {EM} trancha.{NBSP}\u00bb"),
    ('"A" "B"', f"\u00ab{NBSP}A{NBSP}\u00bb \u00ab{NBSP}B{NBSP}\u00bb"),
    ("fin ! et puis ; enfin", f"fin{NNBSP}! et puis{NNBSP}; enfin"),
    ("Attends...", "Attends\u2026"),
    ("1,234,567", f"1{NNBSP}234{NNBSP}567"),
    ("1 234 567", "1 234 567"),
    ("50 %", "50 %"),
    ("50%", "50%"),
    ("3.14", "3.14"),
)


@pytest.mark.parametrize(("source", "expected"), _FR_GOLDEN)
def test_fr_golden_non_regression(source: str, expected: str) -> None:
    assert typ.apply_typography(source, language="fr") == expected
    assert typ.apply_typography(expected, language="fr") == expected


def test_fr_export_heading_golden_non_regression() -> None:
    """Golden du chemin d'export : le titre de chapitre fr passe par la typographie."""
    from factory.export.epub import _chapter_heading
    from factory.models.ir import Chapter

    chapter = Chapter(index=1, title='"Chute"', segments=[])
    assert _chapter_heading(chapter, {}, "fr") == f"\u00ab{NBSP}Chute{NBSP}\u00bb"


def test_fr_title_case_golden_non_regression() -> None:
    assert typ.apply_typography("le retour du roi", language="fr", is_title=True) == (
        "Le Retour du Roi"
    )
