"""Adaptateur QA agnostique en langue (lecture seule de `factory.languages`).

`factory/languages.py` reste la source unique des profils : ce module ne fait que
**composer** ses données pour les contrôles déterministes, quand la seule paire
(source, cible) demande une décision que le profil isolé ne porte pas. Aucune
règle n'est codée par paire de langues ; tout vient de `get_profile` et de
`TYPOGRAPHY_REGISTRY`, lus en lecture seule.

Trois décisions transverses vivent ici (B-9, audit multilingue) :

- **résiduel de script ciblé** : un caractère du script source n'est un résidu
  que s'il n'appartient pas aussi au script accepté par la cible. `zh->ja` ne
  signale donc pas les kanji légitimes, `ja->zh` ne signale que les kana, et une
  cible de script inconnu (profil `other`) rend le contrôle inerte — jamais un
  faux positif sur une paire non couverte ;
- **guillemets source** : le jeu du profil source est élargi aux guillemets
  déclarés par son `TypographyProfile` (`es`/`ru` « », `en` “ ”, `de` „ “) ; la
  branche `zh` garde son jeu historique pour ne pas changer `zh->fr` ;
- **nombres** : romains acceptés dès que la cible est de script latin (le
  contrôle ne dépend plus de la présence d'une table « nombre en lettres ») et
  séparateur de milliers arabe U+066C reconnu comme groupement universel.

`DeterministicCheck` reste pur et déterministe : ces helpers ne lisent que des
profils immuables.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from factory.languages import (
    TYPOGRAPHY_REGISTRY,
    LanguageProfile,
    get_profile,
    normalize_language_code,
)
from factory.qa.generic import SCRIPT_FAMILIES, letter_script_family

#: Séparateurs de groupement sans ambiguïté décimale, valables pour tout profil :
#: U+066C (ARABIC THOUSANDS SEPARATOR). Les autres séparateurs (espace fine,
#: virgule, point) restent pilotés par le profil de langue.
UNIVERSAL_NUMBER_SEPARATORS: tuple[str, ...] = ("\u066c",)

#: Jeu de guillemets historiquement reconnu pour un source chinois (B-9) :
#: guillemets courbes et crochets CJK, **sans** le guillemet droit (comportement
#: `zh->fr` inchangé).
_ZH_SOURCE_QUOTES: tuple[str, ...] = (
    "\u201c",
    "\u201d",
    "\u300c",
    "\u300d",
    "\u300e",
    "\u300f",
)


def _dedup(values: Iterable[str]) -> tuple[str, ...]:
    """Ordre d'apparition conservé, doublons retirés (déterminisme)."""
    return tuple(dict.fromkeys(value for value in values if value))


def is_chinese_language(language: str) -> bool:
    """Vrai pour un code chinois normalisé (`zh-s`, `zh-t`, `zh-Hans`, `ZH-S`).

    Le test porte sur le code **normalisé** : `startswith` brut laissait passer
    une casse ou une sous-étiquette et changeait le jeu de guillemets.
    """
    normalized = normalize_language_code(language)
    return normalized is not None and normalized.startswith("zh")


def source_dialogue_quotes(source_language: str) -> tuple[str, ...]:
    """Guillemets à reconnaître dans le **source** d'un segment de dialogue.

    Le profil source porte son jeu (`dialog_quotes`) ; son `TypographyProfile`
    en déclare un plus large pour la typographie de la langue. On réunit les
    deux pour ne pas manquer un dialogue `« … »` espagnol ou `“ … ”` anglais.
    La branche chinoise reste le jeu historique (non-régression `zh->fr`).
    """
    if is_chinese_language(source_language):
        return _ZH_SOURCE_QUOTES
    profile = get_profile(source_language)
    typography = TYPOGRAPHY_REGISTRY.get(profile.typography)
    quotes = list(profile.dialog_quotes)
    if typography is not None:
        quotes.extend(typography.dialogue_quotes)
    return _dedup(quotes)


def residual_matches(
    pattern: re.Pattern[str],
    text: str,
    target_language: str,
) -> list[str]:
    """Caractères du script source réellement résiduels dans la cible.

    Un match du motif de résiduel source est écarté quand son script est aussi
    accepté par la cible (`SCRIPT_FAMILIES` du profil cible) : le kanji de
    `zh->ja` est légitime, seul le kana de `ja->zh` reste un résidu. Cible de
    script inconnu (`other`) : contrôle inerte, aucun caractère ne peut être
    déclaré résiduel sans connaître le script attendu.
    """
    accepted = SCRIPT_FAMILIES.get(get_profile(target_language).script or "")
    if accepted is None:
        return []
    residual: list[str] = []
    for match in pattern.finditer(text):
        char = match.group(0)
        if letter_script_family(char) not in accepted:
            residual.append(char)
    return residual


def augment_number_separators(profile: LanguageProfile) -> tuple[str, ...]:
    """Séparateurs de groupement du profil, complétés des universels (U+066C)."""
    return _dedup((*profile.number_separators, *UNIVERSAL_NUMBER_SEPARATORS))


def roman_numerals_for_target(target_language: str) -> bool:
    """Vrai si la cible est de script latin (romains canoniques acceptés).

    Les cibles CJK ou de script inconnu ne reçoivent pas cette tolérance : un
    « XII » isolé n'y est pas une convention de numérotation.
    """
    return get_profile(target_language).script == "latin"
