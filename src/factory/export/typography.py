"""Typographie déterministe par profil de langue cible (invariant 7 : hors LLM).

Transforme la sortie brute du traducteur (guillemets droits neutres ``"..."``,
apostrophes droites) en typographie éditoriale de la cible, selon le
`TypographyProfile` déclaré (E-1/E-2 : registre des profils). Chaque fonction
est pure et testable unitairement, sans LLM. :func:`apply_typography` est
idempotent pour tout profil du registre.

Profil de référence ``fr`` :
- guillemets ``« »`` (espace insécable intérieure, U+00A0) ; niveau imbriqué ``“ „"`` (U+202F) ;
- conversion des guillemets droits, curly et chinois (``" " " " « » 「 」``) ;
- guillemet droit collé à une apostrophe : ouvrant hors paire (``l'"X"``),
  fermant dans une paire déjà ouverte (``"l'"``) ;
- espace insécable (U+00A0) avant ``:``, espace insécable fine (U+202F) avant ``; ! ?`` ;
- apostrophes typographiques U+2019 ;
- tirets : ``--``/``---`` → ``—`` ; espaces autour d'un tiret isolé entre lettres ;
- suspensions : ``...`` → ``…`` (U+2026) ;
- nombres : séparateur de milliers français (``1,234,567`` → ``1 234 567``) ;
- ordinaux anglais résiduels (``1st`` → ``1er``, ``Nth`` → ``Ne``) ;
- casse des titres (:func:`title_case`).

Règles communes aux autres profils (E-2, points tranchés) :
- espaces avant ``: ; ! ?`` et guillemets fermants = déterministe **par
  normalisation puis insertion** (gardes : ``://``, ``\\d:\\d``, nombres,
  balisage, code) — le profil insère sa propre espace (``fr``) ou **retire**
  l'espace parasite (les autres : ``« Bonjour »`` → ``«Bonjour »``) ;
- guillemets/apostrophes/suspensions/tirets = déterministe, paire de
  guillemets et espacement internes portés par le profil ;
- **casse des titres** = convention portée par le profil (``fr`` garde
  ``title``, les autres ``sentence`` : première lettre seulement) ;
- **`1,234` conservé** hors ``fr`` (ambiguïté décimale documentée) — le sens
  relève du LLM + ``check_numbers`` ; ordinaux : ``fr`` seul ;
- **tiret de dialogue** = décision de profil (``dialogue_style``) : le
  post-traitement convertit les formes (``--``, tiret initial de dialogue)
  vers la convention de la cible (``dash_spacing``) ;
- **pourcentage et groupement des milliers** = règles déclaratives du profil
  (``percent_space``, ``number_thousands_sep``) ; `fr` garde son pipeline
  historique (``format_numbers``) et n'active pas la règle pourcentage, pour
  rester octet pour octet identique.

Le balisage inline de l'IR (``<i>``, ``<b>``, ``</b>``, ``<br/>``) est préservé : aucune
de ces fonctions n'agit sur les jetons ASCII de balisage.
"""

from __future__ import annotations

import re

from factory.languages import TYPOGRAPHY_REGISTRY, TypographyProfile, get_profile

# Espaces et caractères typographiques.
NBSP = "\u00a0"  # espace insécable
NNBSP = "\u202f"  # espace insécable fine (narrow no-break)
APOSTROPHE = "\u2019"  # '
EM_DASH = "\u2014"  # —
ELLIPSIS = "\u2026"  # …

# Guillemets convertis par rôle quand ils ne sont pas canoniques pour le profil
# cible (la paire du profil est laissée telle quelle → idempotence).
_QUOTE_OPENS = "\u201c\u300c\u201e"  # " 「 „
_QUOTE_CLOSES = "\u201d\u300d"  # " 」

_LETTER = "A-Za-zÀ-ÖØ-öø-ÿ"
_APOS_RE = re.compile(rf"(?<=[{_LETTER}])'(?=[{_LETTER}])")
_INLINE_TAG_SPLIT_RE = re.compile(r"(</?(?:i|b)>|<br/>)")
_SPACES = (" ", NBSP, NNBSP)
_THOUSANDS_RE = re.compile(r"(?<!\d)(\d{1,3})(?:,\d{3}){2,}(?!\d)")
_ORDINAL_RE = re.compile(r"\b(\d+)(st|nd|rd|th)\b", re.IGNORECASE)
_DASH_SPAN_RE = re.compile(rf"(?<=[{_LETTER}])[–—](?=[{_LETTER}])")
_LEADING_DASH_RE = re.compile(r"^([\s\u00a0\u202f]*)[-–—](?![\s\u00a0\u202f]*\d)[\s\u00a0\u202f]*")
# Groupes de milliers non ambigus : au moins deux groupes de trois chiffres,
# séparateur homogène, et aucun séparateur décimal adjacent (``1.234,56``,
# ``1,234,567٫89`` restent intacts). Les séparateurs arabes (٬ U+066C) sont
# acceptés en entrée, le séparateur décimal arabe (٫ U+066B) est un garde-fou.
_NUMBER_GROUP_RE = re.compile(
    r"(?<![\d.,\u00a0\u202f\u066b\u066c])"
    r"(\d{1,3})((?:([.,\u00a0\u202f\u066c ])\d{3}){2,})"
    r"(?![\d.,\u066b]\d)"
)
_NUMBER_SEP_RE = re.compile(r"[.,\u00a0\u202f\u066c ]")
# Pourcentage : espace optionnel avant ``%`` (jamais ``٪`` arabe, laissé tel quel).
_PERCENT_RE = re.compile(r"(?<=\d)[ \u00a0\u202f]*(%)")

# Marques sensibles à l'espace **avant** (univers de normalisation E-2) : un
# profil qui ne les déclare pas dans `nbsp_before`/`thin_space_before` y retire
# l'espace (« Quoi ! » → « Quoi! ») — jamais pour `fr`, qui les déclare toutes.
_SPACE_BEFORE_MARKS = (":", ";", "!", "?")
# Guillemets droits : devant une lettre collée (CJK) ou une ponctuation
# d'ouverture, le rôle n'est pas déductible de la position — parité.
_CJK_LETTER_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]")
# Apostrophe collée à un guillemet droit (« l'"X" », « d’"X" », « "l'" ») :
# le rôle se déduit de la profondeur (hors paire = ouvrant, constat w004).
_APOSTROPHE_PREV_CHARS = "'\u2019"
# Lettres arabes / devanagari collées à un guillemet : même indétermination que
# le CJK (le rôle se déduit de la profondeur, jamais de la position).
_GLUED_SCRIPT_LETTER_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\u0900-\u097f]")
_PARITY_PREV_CHARS = ":：；;，,、"

_TITLE_FUNCTION_WORDS = {
    "a", "à", "au", "aux", "c", "ce", "cet", "cette", "ces", "de", "des", "du", "en",
    "dans", "sur", "sous", "par", "pour", "avec", "sans", "vers", "chez", "entre",
    "et", "ou", "ni", "le", "la", "les", "l", "d", "n", "s", "j", "y",
    "qu", "se", "son", "sa", "ses",
}


def fix_apostrophes(text: str) -> str:
    """Apostrophes droites entre deux lettres → apostrophe typographique U+2019."""
    return _APOS_RE.sub(APOSTROPHE, text)


def _straight_quote_role(text: str, i: int, *, glued_scripts: bool = False) -> bool | None:
    """Rôle d'un guillemet droit : ``True`` ouvrant, ``False`` fermant, ``None`` = à la profondeur.

    Décidé par la position (début, espace, ouverture) ou son contraire ; les
    contextes **collés** (« 他说"你好"。 », « dit :"x" ») ne sont pas déductibles
    et alternent selon la profondeur courante — les CJK n'espacent pas leurs
    guillemets. Une apostrophe collée juste avant le guillemet laisse le rôle à
    la profondeur : ouvrant hors paire (``l'"X"``, w004), fermant si une paire
    est déjà ouverte (``"l'"``). ``glued_scripts`` étend l'indétermination aux
    lettres arabes/devanagari **uniquement pour les profils concernés**
    (l'heuristique d'apostrophe, elle, est commune).
    """
    if i == 0:
        return True
    prev = text[i - 1]
    if prev.isspace() or prev in "([{":
        return True
    if prev in _APOSTROPHE_PREV_CHARS:
        # Apostrophe collée : indéterminé localement, donc à la profondeur.
        # Hors paire la citation ouvre (``l'"X"``, w004) ; dans une paire déjà
        # ouverte c'est le fermant d'un fragment cité fini par une apostrophe
        # (``"l'"``), jamais une ouverture forcée.
        return None
    if (
        _CJK_LETTER_RE.match(prev)
        or (glued_scripts and _GLUED_SCRIPT_LETTER_RE.match(prev))
        or prev in _PARITY_PREV_CHARS
    ):
        return None
    return False


def convert_quotes(text: str, profile: TypographyProfile | None = None) -> str:
    """Guillemets droits/curly/chinois → la paire canonique du profil cible.

    Niveau 0 : paire principale du profil (``fr`` : ``« »``, espace insécable
    U+00A0) ; niveau imbriqué : paire secondaire (``fr`` : ``“ ”``, espace fine
    U+202F). Les guillemets canoniques du profil déjà présents sont laissés tels
    quels (idempotence). Le balisage inline est inchangé.
    """
    profile = profile or TYPOGRAPHY_REGISTRY["fr"]
    canonical = {
        ch
        for ch in (profile.quote_open, profile.quote_close, profile.nested_open, profile.nested_close)
        if ch
    }
    out: list[str] = []
    depth = 0
    n = len(text)
    for i, ch in enumerate(text):
        if ch in canonical:
            out.append(ch)
            continue
        if ch == '"':
            role = _straight_quote_role(
                text, i, glued_scripts=profile.code in ("ar", "hi")
            )
            # Contexte collé non déductible : ouvrant au niveau 0, fermant sinon.
            opening = (depth == 0) if role is None else role
        elif ch in _QUOTE_OPENS:
            opening = True
        elif ch in _QUOTE_CLOSES:
            opening = False
        else:
            out.append(ch)
            continue

        if opening:
            if depth == 0:
                out.append(profile.quote_open)
                space = profile.quote_space
                if space and i + 1 < n and not text[i + 1].isspace():
                    out.append(space)
                depth = 1
            else:
                out.append(profile.nested_open)
                space = profile.nested_space
                if space and i + 1 < n and not text[i + 1].isspace():
                    out.append(space)
                depth = min(depth + 1, 2)
        else:
            if depth >= 2:
                if out and not out[-1].isspace() and profile.nested_space:
                    out.append(profile.nested_space)
                out.append(profile.nested_close)
                depth = max(depth - 1, 1)
            else:
                if out and not out[-1].isspace() and profile.quote_space:
                    out.append(profile.quote_space)
                out.append(profile.quote_close)
                depth = 0
    return "".join(out)


def fix_spacing(text: str, *, profile: TypographyProfile | None = None) -> str:
    """Normalise puis insère les espaces du profil, sans dépendre du modèle.

    Les URLs et les horodatages sont laissés intacts. Côté insertion, le profil
    déclare ses marques (``fr`` : U+00A0 avant ``: »``, U+202F avant ``; ! ?``)
    et l'espace interne de ses guillemets ; les marques **non** déclarées de
    l'univers ``: ; ! ?`` et les guillemets fermants du profil voient l'espace
    parasite **retiré** (normalisation puis insertion, E-2). Toutes les
    variantes ASCII/NBSP/NNBSP aboutissent à la même forme, de façon idempotente.
    """
    profile = profile or TYPOGRAPHY_REGISTRY["fr"]
    opening: dict[str, str] = {}
    if profile.quote_open:
        opening[profile.quote_open] = profile.quote_space
    if profile.nested_open and profile.nested_open not in opening:
        opening[profile.nested_open] = profile.nested_space
    close_marks = {
        mark for mark in (profile.quote_close, profile.nested_close) if mark and mark not in "'’"
    }
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in opening:
            out.append(ch)
            end = i + 1
            while end < len(text) and text[end] in _SPACES:
                end += 1
            if end < len(text) and not text[end].isspace():
                out.append(opening[ch])
            else:
                out.extend(text[i + 1 : end])
            i = end
            continue
        if ch in profile.nbsp_before:
            insert = NBSP
        elif ch in profile.thin_space_before:
            insert = NNBSP
        elif ch in _SPACE_BEFORE_MARKS or ch in close_marks:
            insert = ""  # normalisation : espace parasite retiré
        else:
            out.append(ch)
            i += 1
            continue

        run: list[str] = []
        while out and out[-1] in _SPACES:
            run.insert(0, out.pop())
        previous = out[-1] if out else ""
        following = text[i + 1] if i + 1 < len(text) else ""
        current_word = re.search(r"\S+$", "".join(out))
        in_url = current_word is not None and "://" in current_word.group(0)
        colon_guard = ch == ":" and (
            following == "/"
            or in_url
            or (previous.isdigit() and following.isdigit())
        )
        glued = previous in ("!", "?", ";", ":") and ch in ("!", "?")
        if previous and previous not in "([{«“" and not colon_guard and not glued:
            out.append(insert)
        else:
            out.extend(run)
        out.append(ch)
        i += 1
    return "".join(out)


def normalize_dashes(text: str, *, profile: TypographyProfile | None = None) -> str:
    """Tirets : ``--``/``---`` → ``—`` ; espacement et dialogue selon le profil.

    ``dash_spacing="spaced"`` (fr, ru, de) : espace autour d'un tiret isolé
    entre lettres ; ``"glued"`` (raya espagnole, CJK) : forme laissée collée.
    Les profils ``dialogue_style="dash"`` convertissent le tiret **initial** de
    dialogue (``-``, ``–``, ``—``) vers la forme canonique de la cible — le
    post-traitement convertit, le LLM reste libre de la ponctuation (E-2).
    """
    profile = profile or TYPOGRAPHY_REGISTRY["fr"]
    text = text.replace("---", EM_DASH).replace("--", EM_DASH)
    if profile.dash_spacing == "spaced":
        text = _DASH_SPAN_RE.sub(f" {EM_DASH} ", text)
    if profile.dialogue_style == "dash":
        lead = " " if profile.dash_spacing == "spaced" else ""
        text = _LEADING_DASH_RE.sub(lambda m: f"{m.group(1)}{EM_DASH}{lead}", text, count=1)
    return text


def format_ellipsis(text: str) -> str:
    """Suspensions : ``...`` → ``…`` (U+2026)."""
    return text.replace("...", ELLIPSIS)


def format_numbers(text: str) -> str:
    """Séparateur de milliers français : ``1,234,567`` → ``1 234 567`` (U+202F)."""

    def _repl(m: re.Match[str]) -> str:
        return NNBSP.join(m.group(0).split(","))

    return _THOUSANDS_RE.sub(_repl, text)


def format_number_grouping(
    text: str, *, profile: TypographyProfile | None = None
) -> str:
    """Regroupement des milliers vers le séparateur du profil cible.

    Règle volontairement conservatrice : seuls les nombres **non ambigus** sont
    réécrits — au moins deux groupes de trois chiffres, séparateur homogène, et
    aucun séparateur décimal adjacent. ``1,234`` (ambiguïté décimale) et
    ``1.234,56`` (décimal) restent intacts. ``profile.number_thousands_sep``
    ``None`` rend la fonction identité (le profil `fr` garde son pipeline
    historique ``format_numbers``).
    """
    profile = profile or TYPOGRAPHY_REGISTRY["fr"]
    separator = profile.number_thousands_sep
    if separator is None:
        return text

    def _repl(m: re.Match[str]) -> str:
        body = m.group(2)
        separators = _NUMBER_SEP_RE.findall(body)
        if len(set(separators)) != 1:
            return m.group(0)
        # Garde-fou dynamique : le séparateur décimal du profil cible, s'il
        # n'est pas déjà couvert par l'expression, interdit la réécriture.
        decimal = profile.number_decimal_sep
        tail = m.string[m.end() : m.end() + 2]
        if decimal and len(tail) == 2 and tail[0] == decimal and tail[1].isdigit():
            return m.group(0)
        groups = re.findall(r"\d{3}", body)
        return separator.join([m.group(1), *groups])

    return _NUMBER_GROUP_RE.sub(_repl, text)


def format_percent(text: str, *, profile: TypographyProfile | None = None) -> str:
    """Normalise l'espace avant ``%`` selon le profil cible.

    ``percent_space`` : ``None`` = règle inactive (comportement historique `fr`,
    texte inchangé) ; ``""`` = collé ; ``" "``/U+00A0 = espace inséré. Le signe
    arabe ``٪`` (U+066A) n'est pas touché : sa convention ne se déduit pas du
    ``%`` ASCII.
    """
    profile = profile or TYPOGRAPHY_REGISTRY["fr"]
    space = profile.percent_space
    if space is None:
        return text
    return _PERCENT_RE.sub(lambda _m: f"{space}%", text)


def format_ordinals(text: str) -> str:
    """Ordinaux anglais résiduels → français : ``1st`` → ``1er``, ``Nth`` → ``Ne``."""

    def _repl(m: re.Match[str]) -> str:
        return f"{m.group(1)}er" if m.group(2).lower() == "st" else f"{m.group(1)}e"

    return _ORDINAL_RE.sub(_repl, text)


def title_case(title: str) -> str:
    """Casse des titres façon français (mots-outils en basse casse, tags préservés)."""
    title = title.strip()
    if not title:
        return title
    out: list[str] = []
    word_index = 0
    for part in _INLINE_TAG_SPLIT_RE.split(title):
        if not part:
            continue
        if _INLINE_TAG_SPLIT_RE.fullmatch(part):
            out.append(part)
            continue
        for token in re.split(r"(\s+)", part):
            if not token:
                continue
            if token.isspace():
                out.append(token)
                continue
            out.append(_title_word(token, word_index == 0))
            word_index += 1
    return "".join(out)


def sentence_case(title: str) -> str:
    """Casse de phrase (E-1) : première lettre en majuscule, reste inchangé.

    Un titre commençant par un chiffre ou une balise sans mot suivant est laissé
    tel quel ; idempotent. Les conventions de casse finales (noms propres,
    noms communs) relèvent du LLM — la déterministe n'impose que la première
    lettre (« comportement spécifié et testé », plan E-2).
    """
    title = title.strip()
    if not title:
        return title
    out: list[str] = []
    text_seen = False
    for part in _INLINE_TAG_SPLIT_RE.split(title):
        if not part:
            continue
        if _INLINE_TAG_SPLIT_RE.fullmatch(part):
            out.append(part)
            continue
        if text_seen:
            out.append(part)
            continue
        text_seen = True
        for i, ch in enumerate(part):
            if ch.isalpha():
                out.append(part[:i] + ch.upper() + part[i + 1 :])
                break
            if ch.isalnum():
                out.append(part)
                break
        else:
            out.append(part)
    return "".join(out)


def _title_word(word: str, first: bool) -> str:
    core = _core_after_apostrophe(word).casefold()
    is_function = (not first) and (
        core in _TITLE_FUNCTION_WORDS or core[:2] in {"l'", "d'", "n'", "s'", "c'", "j'", "y'"}
    )
    return _first_letter_lower(word) if is_function else _first_letter_upper(word)


def _core_after_apostrophe(word: str) -> str:
    """Corps après un article contracté : ``l'épée`` → ``épée`` (sinon le mot entier)."""
    if len(word) >= 2 and word[1] in "'’":
        return word[2:]
    return word


def _first_letter_upper(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalpha():
            return s[:i] + ch.upper() + s[i + 1 :]
    return s


def _first_letter_lower(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalpha():
            return s[:i] + ch.lower() + s[i + 1 :]
    return s


def _apply_profile(
    text: str, profile: TypographyProfile, *, is_title: bool = False
) -> str:
    """Pipeline de typographie du profil (invariant 7 : déterministe, idempotent).

    Ordre : apostrophes → guillemets → espaces → tirets → suspensions
    → nombres/ordinaux (profils déclarés) → casse des titres si ``is_title``.
    """
    text = fix_apostrophes(text)
    text = convert_quotes(text, profile)
    text = fix_spacing(text, profile=profile)
    text = normalize_dashes(text, profile=profile)
    text = format_ellipsis(text)
    if profile.format_numbers:
        text = format_numbers(text)
    elif profile.number_thousands_sep is not None:
        text = format_number_grouping(text, profile=profile)
    text = format_percent(text, profile=profile)
    if profile.format_ordinals:
        text = format_ordinals(text)
    if is_title and profile.title_case == "sentence":
        text = sentence_case(text)
    elif is_title:
        text = title_case(text)
    return text


def apply_typography(text: str, language: str = "fr", *, is_title: bool = False) -> str:
    """Applique le profil déclaré par la langue cible, locales normalisées.

    ``none`` est une identité déclarée (profil ``other``) ; les autres profils
    du registre exécutent le pipeline général. Un profil ajouté au registre des
    langues sans typographie enregistrée est une erreur de configuration, pas
    une dégradation silencieuse.
    """
    language_profile = get_profile(language)
    profile = TYPOGRAPHY_REGISTRY[language_profile.typography]
    if profile.identity:
        return text
    return _apply_profile(text, profile, is_title=is_title)
