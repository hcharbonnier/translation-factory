"""Registre de profils de langue : la généralisation multilingue passe par ici.

Un ``LanguageProfile`` regroupe, pour un code BCP-47 donné, les règles linguistiques
dont dépend le pipeline : normalisation, découpage en chapitres, nettoyage,
segmentation, frontières d'arc, nomenclature, typographie, contrôle de résiduel et
vouvoiement. Les modules d'ingestion / QA / export consultent le profil au lieu de
constantes durcies (invariants 1 et 7 préservés : déterminisme et idempotence).

Les profils ``zh-s`` / ``zh-t`` reproduisent exactement le comportement historique
zh→fr ; les autres profils reçoivent des valeurs par défaut sûres (nomenclature
identité, typographie identité, QA résiduel par script, ratios neutres).

Aucune dépendance lourde n'est importée ici (``opencc`` / ``pypinyin`` sont chargés
à la demande par les modules qui en ont besoin), de sorte qu'un environnement sans
ces dépendances puisse traiter d'autres paires de langues.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Règles de base (chinois) : conservées telles quelles (non-régression zh→fr).
# ---------------------------------------------------------------------------

# Ponctuation CJK pleine largeur → équivalents demi-large (QA et typographie en aval).
_PUNCT_TABLE: dict[int, str] = {
    ord(k): v
    for k, v in {
        "，": ",",
        "。": ".",
        "？": "?",
        "！": "!",
        "：": ":",
        "；": ";",
        "（": "(",
        "）": ")",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "～": "~",
        "…": "...",
        "—": "-",
        "·": ".",
    }.items()
}

_CN_DIGITS: dict[str, int] = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS: dict[str, int] = {"十": 10, "百": 100, "千": 1000}

# Titres de chapitre chinois : 第N章/节/回/卷 (numéros arabes ou chinois).
# Groupe 1 = numéro, groupe 2 = titre optionnel.
_ZH_CHAPTER_RE = re.compile(
    r"^\s*第\s*([0-9一二三四五六七八九十百千零两〇]+)\s*[章节回卷]\s*(.*?)\s*$"
)

# Titres de chapitre japonais : 第N話/章/回 (numéros arabes ou kanji, web-novels
# type Syosetu/Kakuyomu). Même convention de groupes que le pattern chinois.
_JA_CHAPTER_RE = re.compile(
    r"^\s*第\s*([0-9一二三四五六七八九十百千零两〇]+)\s*[話章回]\s*(.*?)\s*$"
)

# Nettoyage : pubs / filigranes / notes d'auteur de web-novels chinois.
_ZH_AD_LINE_RE = re.compile(
    r"^(月票|推荐票|求票|求订阅|求收藏|求打赏|求鲜花|求月票|求推荐|本章完|加入书签|投推荐票"
    r"|更新最快|手机站|手机版|最新章节|天才一秒记住|请记住本站"
    r"|笔趣阁|顶点小说|顶点笔趣阁|起点中文网|起点读书|纵横中文网|17k|69书吧|书海阁"
    r"|www\.\S+|com|net|org)[!！?？.。]*$",
    re.IGNORECASE,
)
_ZH_WATERMARK_RE = re.compile(
    r"(笔趣阁|顶点小说|笔趣阁|顶点笔趣阁|天才一秒记住|请记住本站|www\.\S+\.?\S*|第\s*\d+\s*页)",
    re.IGNORECASE,
)
_ZH_AUTHOR_NOTE_RE = re.compile(r"^(作者说|作者的话|作者有话说|作者的话|后记|本章说|本章说|编后记)[:：]?\s*")

# Segmentation : patterns système / poésie (typage de segment).
_ZH_SYSTEM_RE = re.compile(r"系统|【.*?】|叮")
_ZH_POEM_HINT_RE = re.compile(r"吟|诗|词|歌|赋")

# Frontière d'arc : titre de chapitre contenant 卷.
_ZH_VOLUME_RE = re.compile(r"卷")

# Script résiduel chinois (QA : caractères du script source restés dans la cible).
_ZH_RESIDUAL_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

# Script résiduel japonais : kanji + kana (hiragana ゠-ゟ, katakana ぀-ヿ).
_JA_RESIDUAL_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿぀-ヿ]")

# Kana (hiragana + katakana) : discriminant japonais vs chinois — un texte japonais
# contient toujours des kana, un texte chinois jamais.
_KANA_RE = re.compile(r"[぀-ヿ]")

# Script résiduel pour les sources non-latinisées hors du chinois (profil « other » :
# cyrillique, arabe, hébreu, dévanagari, kana, …) : caractères non-latins restés dans
# la langue cible. Permet au QA de détecter un résiduel de script pour ces sources.
_NONLATIN_RESIDUAL_RE = re.compile(
    "[\u0400-\u04ff"  # cyrillique
    "\u0530-\u058f"  # arménien
    "\u0590-\u05ff"  # hébreu
    "\u0600-\u06ff"  # arabe
    "\u0900-\u097f"  # dévanagari
    "\u0e00-\u0e7f"  # thaï
    "\u3040-\u30ff"  # kana
    "\u3400-\u4dbf"
    "\u4e00-\u9fff"  # CJK
    "\uf900-\ufaff]"
)

# Vouvoiement français (QA + prompt) : marqueurs par forme.
_FR_TU_RE = re.compile(r"\b(tu|te|toi|tes|t'\w+|ton|ta)\b", re.IGNORECASE)
_FR_VOUS_RE = re.compile(r"\b(vous|votre|vos|vôtre)\b", re.IGNORECASE)

# Titres de chapitre latins (repli générique) : numéro arabe + titre optionnel.
_LATIN_CHAPTER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:Chapter|Chapitre|Capítulo)\s+([0-9]+)\s*[.:—–-]?\s*(.*?)\s*$", re.IGNORECASE),
)


def chinese_to_int(value: str) -> int | None:
    """Convertit un numéro de chapitre arabe ou chinois en entier (None si illisible)."""
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    total = 0
    current = 0
    for ch in value:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
        else:
            return None
    return total + current


def _arabic_to_int(value: str) -> int | None:
    value = value.strip()
    return int(value) if value.isdigit() else None


def convert_fullwidth(text: str) -> str:
    """Caractères pleine largeur (lettres/chiffres U+FF01–U+FF5E) → demi-large."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif ch == "\u3000":
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def translate_cjk_punct(text: str) -> str:
    """Ponctuation CJK pleine largeur → équivalents demi-large."""
    return text.translate(_PUNCT_TABLE)


def detect_zh_variant(text: str) -> str:
    """Sous-détection simplifié/traditionnel sur un échantillon (fréquence de caractères
    typiquement traditionnels)."""
    sample = text[:20_000]
    traditional_markers = "為國學時書長門問話語說發點對開關後會機發變讓問讀寫聽話讓進遠"
    simplified_markers = "为国学时书长门问话语说发点对开关后会机发变让问读写听话让进远"
    t_score = sum(sample.count(c) for c in set(traditional_markers))
    s_score = sum(sample.count(c) for c in set(simplified_markers))
    return "zh-t" if t_score > s_score else "zh-s"


# ---------------------------------------------------------------------------
# Structure des profils.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChapterRule:
    """Pattern de titre de chapitre : groupe 1 = numéro, groupe 2 = titre optionnel."""

    pattern: re.Pattern[str]
    parse_number: Callable[[str], int | None]


@dataclass(frozen=True)
class CleanerRules:
    """Patterns de nettoyage (pubs / filigranes / notes d'auteur). Les URLs sont
    retirées quel que soit le profil (règle universelle)."""

    ad_line: re.Pattern[str] | None = None
    watermark: re.Pattern[str] | None = None
    author_note: re.Pattern[str] | None = None


@dataclass(frozen=True)
class SegmentRules:
    """Patterns de typage de segment (système / poésie). Défaut : narration/dialogue."""

    system: re.Pattern[str] | None = None
    poem_hint: re.Pattern[str] | None = None


@dataclass(frozen=True)
class PolitenessRules:
    """Marqueurs de vouvoiement par forme (profil de langue cible, ex. fr)."""

    markers: dict[str, re.Pattern[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class TermRules:
    """Vérification des termes de bible dans le texte cible (profil de langue cible).

    - ``word_boundaries`` : faux pour les cibles CJK (pas de frontières de mots) —
      la correspondance y est une sous-chaîne normalisée ;
    - ``inflections`` : suffixes de flexion tolérés en mode ``inflectable``
      (fr : pluriels ; en : pluriel ; CJK : aucun) ;
    - ``min_core_len`` : longueur minimale d'un mot pour porter une flexion ou
      servir de noyau de détection d'insertion parasite.
    """

    word_boundaries: bool = True
    inflections: tuple[str, ...] = ()
    min_core_len: int = 4


@dataclass(frozen=True)
class LanguageProfile:
    code: str  # BCP-47, ex. "zh-s", "fr", "en"
    name: str  # libellé pour les prompts
    is_cjk: bool = False  # opencc / pleine largeur / ponctuation CJK
    space_aware: bool = False  # True = langue espacée (préserver les espaces)
    chapter_rules: tuple[ChapterRule, ...] = ()
    cleaner: CleanerRules | None = None
    segment_rules: SegmentRules | None = None
    volume_pattern: re.Pattern[str] | None = None
    nomenclature: str = "identity"  # "pinyin" | "hepburn" | "identity"
    typography: str = "none"  # "fr" | "none"
    residual_re: re.Pattern[str] | None = None
    politeness: PolitenessRules | None = None
    term_rules: TermRules = field(default_factory=TermRules)
    dialog_quotes: tuple[str, ...] = ('"',)


def _make_zh_profile(code: str, name: str) -> LanguageProfile:
    """Construit un profil chinois (zh-s / zh-t) complet."""
    return LanguageProfile(
        code=code,
        name=name,
        is_cjk=True,
        space_aware=False,
        chapter_rules=(ChapterRule(_ZH_CHAPTER_RE, chinese_to_int),),
        cleaner=CleanerRules(
            ad_line=_ZH_AD_LINE_RE, watermark=_ZH_WATERMARK_RE, author_note=_ZH_AUTHOR_NOTE_RE
        ),
        segment_rules=SegmentRules(system=_ZH_SYSTEM_RE, poem_hint=_ZH_POEM_HINT_RE),
        volume_pattern=_ZH_VOLUME_RE,
        nomenclature="pinyin",
        typography="none",
        residual_re=_ZH_RESIDUAL_RE,
        politeness=None,
        # Cible CJK : pas de frontières de mots ni de flexion.
        term_rules=TermRules(word_boundaries=False, inflections=(), min_core_len=2),
    )


REGISTRY: dict[str, LanguageProfile] = {
    "zh-s": _make_zh_profile("zh-s", "chinois simplifié"),
    "zh-t": _make_zh_profile("zh-t", "chinois traditionnel"),
    # Japonais : partage avec le chinois la pleine largeur et la ponctuation CJK ;
    # chapitres 第N話/章/回 (web-novels type Syosetu/Kakuyomu) ; dialogues 「…」 ;
    # romanisation Hepburn (pykakasi, import paresseux côté nomenclature).
    "ja": LanguageProfile(
        code="ja",
        name="japonais",
        is_cjk=True,
        space_aware=False,
        chapter_rules=(ChapterRule(_JA_CHAPTER_RE, chinese_to_int),),
        cleaner=None,
        segment_rules=None,
        volume_pattern=None,
        nomenclature="hepburn",
        typography="none",
        residual_re=_JA_RESIDUAL_RE,
        politeness=None,
        term_rules=TermRules(word_boundaries=False, inflections=(), min_core_len=2),
        dialog_quotes=("「", "」", '"'),
    ),
    "fr": LanguageProfile(
        code="fr",
        name="français",
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _arabic_to_int) for p in _LATIN_CHAPTER_RES
        ),
        cleaner=None,
        segment_rules=SegmentRules(),
        volume_pattern=None,
        nomenclature="identity",
        typography="fr",
        residual_re=None,
        politeness=PolitenessRules(markers={"tu": _FR_TU_RE, "vous": _FR_VOUS_RE}),
        term_rules=TermRules(inflections=("es", "s", "x", "e")),
    ),
    "en": LanguageProfile(
        code="en",
        name="anglais",
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _arabic_to_int) for p in _LATIN_CHAPTER_RES
        ),
        cleaner=None,
        segment_rules=SegmentRules(),
        volume_pattern=None,
        nomenclature="identity",
        typography="none",
        residual_re=None,
        politeness=None,
        term_rules=TermRules(inflections=("es", "s")),
    ),
    "other": LanguageProfile(
        code="other",
        name="autre",
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _arabic_to_int) for p in _LATIN_CHAPTER_RES
        ),
        cleaner=None,
        segment_rules=SegmentRules(),
        volume_pattern=None,
        nomenclature="identity",
        typography="none",
        residual_re=_NONLATIN_RESIDUAL_RE,
        politeness=None,
    ),
}

_FALLBACK_CODE = "other"


def get_profile(code: str | None) -> LanguageProfile:
    """Profil pour un code BCP-47 ; repli ``other`` si inconnu/absent."""
    if not code:
        return REGISTRY[_FALLBACK_CODE]
    return REGISTRY.get(code.strip().lower(), REGISTRY[_FALLBACK_CODE])


# ---------------------------------------------------------------------------
# Détection de la langue source (par script, robuste, sans dépendance).
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
# Marqueurs français forts (diacritiques + mots invariables) pour départager latin.
_FR_MARKERS_RE = re.compile(r"[àâéèêëîïôûç]|(?:\ble\b|\bla\b|\bdes\b|\bune\b|\best\b|\bet\b)", re.IGNORECASE)


def script_counts(text: str) -> dict[str, int]:
    """Nombre de caractères par script sur un échantillon (50k).

    Sert de garde-fou à une déclaration de langue : une langue déclarée
    contredit par l'évidence du texte (ex. EPUB déclaré ``en`` mais 99 % hanzi,
    ou inversement un seul hanzi résiduel dans un texte latin) retombe sur la
    détection par script.
    """
    sample = text[:50_000]
    return {
        "latin": len(_LATIN_RE.findall(sample)),
        "cjk": len(_CJK_RE.findall(sample)),
        "kana": len(_KANA_RE.findall(sample)),
        "cyrillique": len(_CYRILLIC_RE.findall(sample)),
        "arabe": len(_ARABIC_RE.findall(sample)),
    }


def detect_source_language(text: str) -> str:
    """Détection de la langue source par script (robuste, sans dépendance).

    - kana présents → ``ja`` (le japonais contient toujours des kana, le chinois
      jamais ; testé avant la branche CJK car le japonais utilise aussi des kanji) ;
    - CJK sans kana → sous-détection ``zh-s`` / ``zh-t`` ;
    - cyrillique → ``other`` ; arabe → ``other`` ;
    - latin → ``fr`` si marqueurs français, sinon ``en``.
    Le code retourné est une clé du ``REGISTRY`` (ou résolue par ``get_profile``).

    Cas dégénéré : un fragment japonais 100 % kanji (titre court, aucun kana) est
    classé ``zh-s``/``zh-t`` — faux positif acceptable, levé dès qu'un kana apparaît.
    """
    sample = text[:50_000]
    if _KANA_RE.search(sample):
        return "ja"
    if _CJK_RE.search(sample):
        return detect_zh_variant(sample)
    if _CYRILLIC_RE.search(sample):
        return _FALLBACK_CODE
    if _ARABIC_RE.search(sample):
        return _FALLBACK_CODE
    if _LATIN_RE.search(sample):
        if _FR_MARKERS_RE.search(sample):
            return "fr"
        return "en"
    return _FALLBACK_CODE
