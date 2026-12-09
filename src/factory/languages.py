"""Language profile registry: multilingual generalization goes through here.

A ``LanguageProfile`` groups, for a given BCP-47 code, the linguistic rules
the pipeline depends on: normalization, chapter splitting, cleaning,
segmentation, arc boundaries, naming, typography, residual check and
T-V address. The ingestion / QA / export modules consult the profile instead of
hardened constants (invariants 1 and 7 preserved: determinism and idempotence).

The ``zh-s`` / ``zh-t`` profiles reproduce exactly the historical zh->fr
behavior; the ``fr`` profile remains the frozen reference (byte-for-byte
non-regression). The priority multilingual set (``en``, ``es``, ``de``, ``it``, ``pt``,
``ru``, ``ja``, ``ko``, ``zh-t``, ``ar``, ``hi``) carries complete deterministic
profiles (script, writing direction, chaptering, typography, percentage,
number grouping). Each profile declares an explicit ``status``
(``implemented`` or ``identity``) and its reason; ``other`` is the declared
identity, never a silence.

No heavy dependency is imported here (``opencc`` / ``pypinyin`` are loaded
on demand by the modules that need them), so that an environment without
these dependencies can handle other language pairs.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

# ---------------------------------------------------------------------------
# Base rules (Chinese): kept as is (zh->fr non-regression).
# ---------------------------------------------------------------------------

# Full-width CJK punctuation -> half-width equivalents (QA and downstream typography).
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

# Chinese chapter titles: 第N章/节/回 (Arabic numbers -- including full-width
# ０-９ -- or Chinese). Group 1 = number, group 2 = optional title.
# - `卷` (volume) is NOT a chapter unit: volume headers
#   belong to the `volume_rules` layer (arc boundary, never a number);
# - `回` is refused before `合` (回合 = round, not a chapter);
# - optional separator between number and title ("第1章-归来", "第3章：归来").
_ZH_CHAPTER_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*"
    r"(?:[章节]|回(?!合))\s*[.:：、—–\-]*\s*(.*?)\s*$"
)

# Japanese chapter titles: 第N話/章/回 (Arabic or kanji numbers, web-novels
# like Syosetu/Kakuyomu). Same group convention as the Chinese pattern.
_JA_CHAPTER_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*"
    r"(?:[話章]|回(?!合))\s*[.:：、—–\-]*\s*(.*?)\s*$"
)

# Volume headers (`volume_rules` layer): arc boundary, never a numbered
# chapter. Notes like "第四卷预告：" also match -- without consequence: the
# pending marker is replaced by the next one before the next chapter.
_ZH_VOLUME_RULE_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*卷\s*(.*?)\s*$"
)
_JA_VOLUME_RULE_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*巻\s*(.*?)\s*$"
)

# Cleaning: ads / watermarks / author notes of Chinese web-novels.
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

# Translator/editor paratext (E-5b): credits anchored at line start,
# short line (length guard in `ingestion/cleaner.py`). Two forms:
# the role name requires the colon ("Editor: ..." -- never "The editor
# looked up."), the "...ed by" forms do not ("Translated by ...").
# Each profile carries ITS keywords: never a language keyword in the
# default path of `other` (the structural fallback does the work there).
_EN_CREDIT_RE = re.compile(
    r"^(?:translat(?:ed|ion|or|ors)|edit(?:ed|or|ors)|proofread(?:er|ers|ing)?|"
    r"typeset(?:ter|by)?|tlc|qc)\s*(?:by)?\s*[:：]|^(?:translated|edited|proofread|"
    r"typeset|revised)\s+by\b",
    re.IGNORECASE,
)
_FR_CREDIT_RE = re.compile(
    r"^(?:traduction|traducteur(?:trice)?|éditeur(?:trice)?|relecture)\s*[:：]"
    r"|^(?:traduit(?:e)?|édité(?:e)?|relu(?:e)?)\s+par\b"
    r"|^relecture\s+par\b",
    re.IGNORECASE,
)

# Author/translator notes per source profile (E-5): anchored at line start
# like the Chinese marker, and ended by a colon or end of line --
# never "Author's note was harsh." (a narrative sentence). The block is consumed
# up to the next empty line (`ingestion/cleaner.py`, `author_note` regime).
# No keyword in `other` (widen no profile without measurement).
_EN_AUTHOR_NOTE_RE = re.compile(
    r"^(?:(?:author|editor|translator)s?[’']?s?\s+notes?|a note from the author"
    r"|notes? from the (?:author|translator))\s*(?:[:：]\s*|$)",
    re.IGNORECASE,
)
_FR_AUTHOR_NOTE_RE = re.compile(
    r"^(?:notes? de l[’'](?:auteur|autrice|éditeur|éditrice)|notes? du traducteur"
    r"|notes? de la traductrice|mot de l[’']auteur)\s*(?:[:：]\s*|$)",
    re.IGNORECASE,
)

# Segmentation: system / poetry patterns (segment typing).
# w002 (point 4): web-novel system messages go beyond `系统`/`叮` --
# full-width brackets, "任务", "恭喜", reward gains. The patterns
# stay anchored on game formulas, never on isolated narrative words.
_ZH_SYSTEM_RE = re.compile(
    r"系统|【.*?】|叮[！!，,：:]|任务(?:完成|失败|发布|提示)|恭喜宿主"
)
_ZH_POEM_HINT_RE = re.compile(r"吟|诗|词牌|歌行|赋")

# Chinese residual script (QA: source-script characters left in the target).
_ZH_RESIDUAL_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

# Japanese residual script: kanji + kana (hiragana ゠-ゟ, katakana ぀-ヿ).
_JA_RESIDUAL_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿぀-ヿ]")

# Kana (hiragana + katakana): Japanese vs Chinese discriminator -- a Japanese text
# always contains kana, a Chinese text never does.
_KANA_RE = re.compile(r"[぀-ヿ]")

# Residual script for non-Latinized sources outside Chinese ("other" profile:
# Cyrillic, Arabic, Hebrew, Devanagari, kana, ...): non-Latin characters left in
# the target language. Lets QA detect a script residual for these sources.
_NONLATIN_RESIDUAL_RE = re.compile(
    "[\u0400-\u04ff"  # Cyrillic
    "\u0530-\u058f"  # Armenian
    "\u0590-\u05ff"  # Hebrew
    "\u0600-\u06ff"  # Arabic
    "\u0900-\u097f"  # Devanagari
    "\u0e00-\u0e7f"  # Thai
    "\u3040-\u30ff"  # kana
    "\u3400-\u4dbf"
    "\u4e00-\u9fff"  # CJK
    "\uf900-\ufaff]"
)

# French T-V address (QA + prompt): markers per form.
# The possessives "ton/ta/tes" are excluded from the automatic marker: without
# grammatical attribution, they produce too many false positives ("un ton").
_FR_TU_RE = re.compile(r"\b(?:tu|te|toi|t'\w+)\b", re.IGNORECASE)
_FR_VOUS_RE = re.compile(r"\b(vous|votre|vos|vôtre)\b", re.IGNORECASE)
# C-4: French gender agreement markers -- subject pronouns and participles with
# the verb to be ("est tombé" / "est tombée"). Deliberately narrow
# heuristic: the agreement check flags only a clear contradiction; determiners
# and adjectives (agreement with the noun, not the person) are
# excluded from the signal. To calibrate on the V-15 contrastive bench.
_FR_GENDER_MARKERS: dict[str, re.Pattern[str]] = {
    "masculine": re.compile(
        r"\b(?:il|ils)\b"
        r"|\b(?:est|était|sont|étaient)\s+\w+(?:é|és|is|us|u)\b",
        re.IGNORECASE,
    ),
    "feminine": re.compile(
        r"\b(?:elle|elles)\b"
        r"|\b(?:est|était|sont|étaient)\s+\w+(?:ée|ées|ie|ies|ue|ues)\b",
        re.IGNORECASE,
    ),
}
_FR_GENDER_PRONOUNS: dict[str, tuple[str, ...]] = {
    "masculine": ("il", "le", "lui"),
    "feminine": ("elle", "la", "lui"),
    "plural": ("ils", "elles", "les"),
    "neuter": (),
}
#: French **subject** pronouns, by gender: only these attribute agreement to the
#: subject of the sentence. "le/la/lui" (objects) are deliberately excluded -- they
#: do not attribute the participle to the subject and would produce false positives.
_FR_GENDER_SUBJECT_PRONOUNS: dict[str, tuple[str, ...]] = {
    "masculine": ("il", "ils"),
    "feminine": ("elle", "elles"),
}
#: Noun phrase "determiner + noun": detects **another** referent to which an
#: agreement marker can attach ("La salle était éclairée"). The check
#: excludes only what it can attribute to a noun distinct from the entity; without a
#: candidate, it stays conservative (attributes to the segment entity).
_FR_GENDER_NOUN_PHRASE_RE = re.compile(
    r"\b(?:"
    r"(?:le|la|les|un|une|des|du|de la|ce|cet|cette|ces|"
    r"mon|ma|mes|ton|ta|tes|son|sa|ses|notre|nos|votre|vos|leur|leurs)\s+"
    r"|(?:l|d)['’]"
    r")[A-Za-zÀ-ÖØ-öø-ÿ'’\-]+\b",
    re.IGNORECASE,
)
#: Impersonal constructions where "il" designates no person: never a
#: gender marker attributed to the segment entity.
_FR_GENDER_EXCLUSIONS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bil\s+était\s+une\s+fois\b", re.IGNORECASE),
    re.compile(r"\bil\s+y\s+a\b", re.IGNORECASE),
    re.compile(r"\bil\s+faut\b", re.IGNORECASE),
    re.compile(r"\bil\s+s['’]agit\b", re.IGNORECASE),
    re.compile(r"\bil\s+est\s+(?:vrai|possible|necessaire|nécessaire|important)\b", re.IGNORECASE),
    re.compile(
        r"\bil\s+(?:pleut|neige|vente|grêle|tonne|fait\s+(?:beau|mauvais|chaud|froid|nuit|jour))\b",
        re.IGNORECASE,
    ),
)
#: French non-subject introducers: an entity that follows them is a complement
#: (agent, possessor), never the subject to which a subject pronoun attaches
#: ("après modification par Li Yao, elle ...": "elle" does not refer back to Li Yao).
_FR_NON_SUBJECT_INTRODUCERS: tuple[str, ...] = (
    "de", "du", "des", "d'", "par", "pour", "à", "au", "aux", "avec",
    "chez", "selon", "malgré", "sans", "vers", "envers", "contre",
)
#: French plural stem rewrites, per component of a compound
#: form ("cristal-cerveau" -> "cristaux-cerveaux").
_FR_TERM_PLURAL_ALTERNATIONS: tuple[tuple[str, str], ...] = (
    ("al", "aux"),
    ("eau", "eaux"),
)
#: Definite article contractions allowed at the head of a target term ("le Vieux"
#: recognized in "du Vieux" / "au Vieux", "les Anciens" in "des Anciens").
_FR_ARTICLE_CONTRACTIONS: tuple[tuple[str, str], ...] = (
    ("le", "du"),
    ("le", "au"),
    ("les", "des"),
    ("les", "aux"),
    ("la", "de la"),
    ("la", "à la"),
)

#: Function words / non-distinctive class nouns for the `names` check: a
#: compound name "Secte Qingyun" is still checked on "Qingyun", not on the
#: common noun. A profile without a list keeps the generic fallback (long tokens).
_FR_NAME_STOPWORDS: frozenset[str] = frozenset(
    {
        "de",
        "des",
        "du",
        "la",
        "le",
        "les",
        "l",
        "d",
        "un",
        "une",
        "et",
        "à",
        "au",
        "aux",
        "en",
        "sur",
        "sous",
        "dans",
        "par",
        "pour",
        "avec",
        "sans",
        "chez",
        "vers",
        "entre",
        "n",
        "n°",
        "secte",
        "clan",
        "ordre",
        "maison",
        "famille",
        "royaume",
        "empire",
        "ville",
        "mont",
        "fleuve",
        "pavillon",
        "palais",
        "école",
        "tour",
        "dieu",
        "déesse",
        "seigneur",
        "maître",
        "maitresse",
    }
)
_EN_NAME_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "a",
        "an",
        "of",
        "and",
        "in",
        "on",
        "at",
        "to",
        "for",
        "with",
        "from",
        "by",
        "sect",
        "clan",
        "order",
        "house",
        "family",
        "kingdom",
        "empire",
        "city",
        "mount",
        "river",
        "palace",
        "school",
        "tower",
        "god",
        "goddess",
        "lord",
        "master",
        "lady",
    }
)

#: **Source** approximation/idiom markers: a numeral next to them does not
#: carry an exact quantity (十几 ~ "about ten", 三百多 ~ "more than
#: three hundred", 约三百 ~ "about three hundred", 九十年代 ~ "the 90s").
#: Ordinals (第...) are **not** ignored: the target renders them with ordinal
#: words declared in its lexicon (`_FR_NUMBER_WORDS`), which avoids the false
#: positive "la vingtième année" without losing chapter numbers.
#: Data of the `zh` profile; never a list in the generic check.
_ZH_NUMBER_SKIPPABLE_MARKERS: tuple[str, ...] = (
    "几",
    "余",
    "餘",
    "多",
    "约",
    "約",
    "近",
    "左右",
    "上下",
    "前后",
    "前後",
    "来",
    "來",
    "年代",
    "世纪",
    "世紀",
    # Approximate idioms (w005): `万儿八千` / `千儿八百` (and traditional
    # `萬兒八千` / `千兒八百`) mean "eight or ten thousand" / "a few
    # hundred", not an exact value. Without these markers, `八千` was read
    # as exactly 8000 and a legitimate elliptical translation ("eight or ten
    # thousand") was flagged "8000 absent". Closed and dated list: only
    # the `儿`/`兒` forms carrying approximation are neutralized.
    "万儿",
    "萬兒",
    "千儿",
    "千兒",
)
#: Convertible Chinese units of measure: factor to the canonical unit
#: (here the kilometer for 里). The check accepts the **raw** value or the
#: **converted** value -- a "1 500 km" translation satisfies "三千里".
_ZH_NUMBER_UNIT_FACTORS: dict[str, float] = {
    "里": 0.5,
}

#: Suffixes that, glued to a number, make it an **identifier** (year model,
#: model, version) and not a quantity: "11款" is a model of the year, not
#: eleven units. **Closed and dated** list (07/12/2026, finding w003), carried by
#: the Chinese source profiles; the QA check stays generic and reads the profile
#: data. Accepted compromise: a real quantity followed by one of these
#: suffixes ("11款" = eleven varieties) is no longer required in the target (`warning`
#: check only).
_ZH_NUMBER_IDENTIFIER_SUFFIXES: frozenset[str] = frozenset({"款"})

#: Grammar of **ideographic** numerals (han/kana scripts): script data
#: carried by the `zh-s`, `zh-t` and `ja` profiles, never by the generic
#: check. Only **structured** numbers (carrying a 十/百/千/万 unit)
#: are read: a bare han digit (一, 三, 五...) is grammatical in prose
#: ("一个人", "第一") and carries no exploitable signal.
_IDEOGRAPHIC_NUMERAL_DIGITS: frozenset[str] = frozenset("零〇一二三四五六七八九两")
_IDEOGRAPHIC_NUMERAL_UNITS: frozenset[str] = frozenset("十百千万")
#: Fixed compounds where the numeral is lexicalized (adverb, idiomatic -- never
#: a quantity): "十分" (very), "千万" (imperative), "万千" (myriad --
#: 感慨万千), "万岁" (long live). The list stays closed and dated.
_IDEOGRAPHIC_NUMERAL_STOPLIST: frozenset[str] = frozenset(
    {"十分", "千万", "万分", "万一", "百般", "千金", "万千", "万岁", "千岁"}
)

#: CJK nominal suffixes that, glued to an alias, form **another word**:
#: "小黑" (nickname) is not a standalone mention in "小黑点". **Closed and
#: dated** list (07/12/2026, finding w002), carried by the **source** profiles
#: that use it; the QA check stays generic and reads the profile
#: data. Accepted compromise: an alias followed by one of these characters as
#: **standalone grammatical continuation** ("李耀事件") becomes a false negative
#: (`warning` check only); in exchange, nominal compounds
#: ("小黑点", "垃圾处理场") are no longer read as mentions of the name.
_CJK_ALIAS_COMPOUND_SUFFIXES: frozenset[str] = frozenset(
    {
        "点", "子", "儿", "们", "者",
        "处", "场", "部", "局", "所",
        "员", "物", "事", "件", "品", "类", "型",
    }
)

#: Calibrated ratio bounds of the reference pair `zh->fr` (J2-bis, 30/10),
#: carried by the **target** profile `fr` (QA section), not by the generic code.
#: The `poem`/`author_note` entries are **kept for registry history**
#: but are not applied: `QaRatioRules.uncalibrated_types` neutralizes them
#: (insufficient sample, never an invented bound).
_ZH_FR_RATIO_BOUNDS: dict[str, tuple[float, float]] = {
    "dialogue": (0.9, 6.2),
    "narration": (1.58, 6.53),
    "poem": (0.3, 5.0),
    "system": (0.4, 4.0),
    "author_note": (0.0, 10.0),
}

# Substitution pseudonyms (contamination probes): stable lists per
# language, indexed by sorted entity order (determinism, invariant 1).
_ZH_PSEUDONYMS: tuple[str, ...] = (
    "安澄", "白栩", "岑朔", "杜蘅", "樊笙", "顾岚", "杭煜", "纪棠",
    "孔衍", "黎笙", "穆洄", "宁珂", "裴昀", "戚澜", "商羽", "谈夙",
    "温砚", "薛珩", "殷策", "钟离序", "沈砚", "陆栖",
)
_JA_PSEUDONYMS: tuple[str, ...] = (
    "青柳澪", "白峰凑", "千原遥", "遠野凪", "藤宮藍", "羽倉紬", "伊織悠",
    "久世灯", "霧島朔", "水無瀬栞", "野々村澪", "榊原奏", "高梨雫",
)
_FR_PSEUDONYMS: tuple[str, ...] = (
    "Aldéric", "Bérénice", "Célestin", "Dorothée", "Eudore", "Fleurine",
    "Gaspard", "Héloïse", "Isembard", "Juliette", "Léandre", "Mélisande",
    "Nicaise", "Ombeline", "Perceval", "Rosalinde", "Séraphin", "Théodose",
    "Ursule", "Valérien", "Ysabeau", "Zacharie",
)
_EN_PSEUDONYMS: tuple[str, ...] = (
    "Aldric", "Berenice", "Celestin", "Dorothee", "Eudore", "Fleurine",
    "Gaspard", "Heloise", "Isembard", "Juliette", "Leander", "Melisande",
    "Nicaise", "Ombeline", "Perceval", "Rosalind", "Seraphin", "Theodose",
    "Ursula", "Valerian", "Ysabeau", "Zachary",
)
# Neutral fallback (profiles without a list): strict ASCII tokens.
_GENERIC_PSEUDONYMS: tuple[str, ...] = tuple(f"N{i:02d}" for i in range(1, 23))

# Latin chapter titles (fr/en profiles): keyword (case-sensitive for
# the word, case-insensitive via an inline group), Arabic number -- including full
# width -- or UPPERCASE Roman (bounded by \b to avoid "Chapter MIXED"),
# optional title. Decorations (#, *, ...) and separators tolerated.
_LATIN_CHAPTER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^\s*(?:[\#*>~=_-]\s*)*"
        r"(?i:Chapter|Chapitre|Cap[ií]tolo|Cap[ií]tulo|Kapitel)"
        r"\s+([0-9０-９]+|[IVXLCDM]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
    ),
)

# Latin volume headers (`volume_rules` layer): Partie/Livre/Tome (fr),
# Part/Book/Volume (en) -- arc boundary, never a numbered chapter.
_LATIN_VOLUME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^\s*(?:[\#*>~=_-]\s*)*"
        r"(?i:Partie|Livre|Tome|Part|Book|Volume)"
        r"\s+([0-9０-９]+|[IVXLCDM]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
    ),
)

# Known unnumbered titles per profile (front_rules): recognized by
# the parser fallback heuristic as chapter titles with sequential index.
_ZH_FRONT_RE = re.compile(r"^\s*(序章|楔子|前言|引子|尾声|终章|番外|后记|终卷)\s*(.*?)\s*$")
_JA_FRONT_RE = re.compile(
    r"^\s*(プロローグ|エピローグ|序章|終章|楔子|あとがき|おわりに)\s*(.*?)\s*$"
)
_FR_FRONT_RE = re.compile(
    r"^\s*(?i:Prologue|Épilogue|Epilogue|Avant-propos|Postface|Intermède)\s*(.*?)\s*$"
)
_EN_FRONT_RE = re.compile(
    r"^\s*(?i:Prologue|Epilogue|Foreword|Afterword|Interlude)\s*(.*?)\s*$"
)

# --- E-6: declarative profiles de/es/it/pt/ru/ko ------------------------------
# Chaptering: Latin languages share `_LATIN_CHAPTER_RES` (Kapitel,
# Capítulo, Capitolo are already there); Russian and Korean have their markers.
# The number stays Arabic (Roman accepted for Latin via `_latin_to_int`):
# never a written numeral to recognize without measurement.
_DE_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?i:Band|Buch)\s+([0-9０-９]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
)
_ES_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?i:Volumen|Tomo)\s+([0-9０-９]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
)
_IT_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?i:Volume|Tomo)\s+([0-9０-９]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
)
_PT_VOLUME_RULE_RE = _ES_VOLUME_RULE_RE
_RU_CHAPTER_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*Глава\s+([0-9０-９]+)\.?\s*[.:—–\-]?\s*(.*?)\s*$"
)
_RU_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*Том\s+([0-9０-９]+)\.?\s*(.*?)\s*$"
)
_KO_CHAPTER_RE = re.compile(
    r"^\s*(?:제\s*)?([0-9０-９]+)\s*(?:장|화)\s*[.:—–\-]?\s*(.*?)\s*$"
)
_KO_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:제\s*)?([0-9０-９]+)\s*(?:권|부)\s*(.*?)\s*$"
)
_DE_FRONT_RE = re.compile(
    r"^\s*(?i:Prolog|Epilog|Vorwort|Nachwort|Anhang)\s*(.*?)\s*$"
)
_ES_FRONT_RE = re.compile(
    r"^\s*(?i:Pr[oó]logo|Ep[ií]logo|Ap[eé]ndice|Posfacio)\s*(.*?)\s*$"
)
_IT_FRONT_RE = re.compile(
    r"^\s*(?i:Prologo|Epilogo|Appendice|Posfazione)\s*(.*?)\s*$"
)
_PT_FRONT_RE = re.compile(
    r"^\s*(?i:Pr[oó]logo|Ep[ií]logo|Ap[eê]ndice|P[oó]sfacio)\s*(.*?)\s*$"
)
_RU_FRONT_RE = re.compile(
    r"^\s*(Пролог|Эпилог|Предисловие|Послесловие|Приложение)\s*(.*?)\s*$"
)
_KO_FRONT_RE = re.compile(
    r"^\s*(프롤로그|에필로그|에피로그|부록|서문|후기|작가의 말)\s*(.*?)\s*$"
)

# --- Arabic and Hindi profiles (multilingual priority set) ---------------------
# Chaptering: Arabic/Arabic-Indic and Latin/Devanagari numbers. Unicode
# decimal digits are accepted by `_latin_to_int` (`str.isdigit` + `int`).
_AR_CHAPTER_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?:الفصل|الباب)\s+([0-9٠-٩]+)\s*[.:—–\-]?\s*(.*?)\s*$"
)
_AR_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?:الجزء|المجلد)\s+([0-9٠-٩]+)\s*[.:—–\-]?\s*(.*?)\s*$"
)
_AR_FRONT_RE = re.compile(
    r"^\s*(المقدمة|مقدمة|الخاتمة|خاتمة|تمهيد|ملحق)\s*(.*?)\s*$"
)
_HI_CHAPTER_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?:अध्याय|अधयाय)\s+([0-9०-९]+)\s*[.:—–\-]?\s*(.*?)\s*$"
)
_HI_VOLUME_RULE_RE = re.compile(
    r"^\s*(?:[\#*>~=_-]\s*)*(?:खंड|भाग)\s+([0-9०-९]+)\s*[.:—–\-]?\s*(.*?)\s*$"
)
_HI_FRONT_RE = re.compile(
    r"^\s*(प्रस्तावना|प्राक्कथन|उपसंहार|परिशिष्ट|अनुबंध)\s*(.*?)\s*$"
)

# Arabic / Devanagari residual script (`ar` / `hi` source): same regime as the
# other non-Latin profiles -- source-script characters left in the target.
_AR_RESIDUAL_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff]")
_HI_RESIDUAL_RE = re.compile(r"[\u0900-\u097f]")

# T-V address (E-6) per target profile. Selectivity rules:
# - homograph possessives are excluded (es: "tu casa" != "tú");
# - German politeness forms stay capitalized (Sie/Ihr),
#   case-insensitive only for the informal forms;
# - Korean marks politeness through endings (no T-V pronoun):
#   without word boundaries (attached particles), distinctive tokens.
_DE_TU_RE = re.compile(
    r"\b(?:du|dich|dir|dein|deine|deinen|deinem|deiner|deines)\b", re.IGNORECASE
)
_DE_VOUS_RE = re.compile(r"\b(?:Sie|Ihnen|Ihr|Ihre|Ihren|Ihrem|Ihrer|Ihres)\b")
_ES_TU_RE = re.compile(r"\b(?:tú|te|ti|contigo)\b", re.IGNORECASE)
_ES_VOUS_RE = re.compile(r"\b(?:usted|ustedes)\b", re.IGNORECASE)
_IT_TU_RE = re.compile(r"\b(?:tu|te|ti|tuo|tua|tuoi|tue)\b", re.IGNORECASE)
_IT_VOUS_RE = re.compile(r"\b(?:Lei|Suo|Sua|Suoi|Sue)\b")
_RU_TU_RE = re.compile(r"\b(?:ты|тебя|тебе|тобой|твой|твоя|твоё|твои)\b", re.IGNORECASE)
_RU_VOUS_RE = re.compile(r"\b(?:вы|вас|вам|вами|ваш|ваша|ваше|ваши)\b", re.IGNORECASE)
_PT_TU_RE = re.compile(r"\b(?:tu|te|ti|contigo|teu|tua)\b", re.IGNORECASE)
_PT_VOUS_RE = re.compile(r"\b(?:você|vocês)\b", re.IGNORECASE)
_KO_TU_RE = re.compile(r"(?:했어|해라|잖아|이야|거든)")
_KO_VOUS_RE = re.compile(r"(?:습니다|습니까|해요|하세요|드려요|시죠)")

# Cyrillic (`ru` source) and hangul (`ko` source) residual script: same regime
# as the CJK profiles -- source-script characters left in the target.
_RU_RESIDUAL_RE = re.compile(r"[\u0400-\u04ff]")
_KO_RESIDUAL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


_CN_ZERO_CHARS = frozenset("零〇")

# "Number in words" tables (B-9, pre-registered 30/10): simple words and
# fixed compound phrases of French/English. Values >= 100
# (`cent`, `mille`, `hundred`, `thousand`) serve as multipliers; adjacent
# strings compose in ``check_numbers`` ("trois cents" = 3
# x 100, "quatre cent vingt" = 4 x 100 + 20, "vingt-trois" = 20 + 3).
_FR_NUMBER_WORDS: dict[str, int] = {
    "zéro": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4,
    "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
    "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15,
    "seize": 16, "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50,
    "soixante": 60, "soixante-dix": 70, "quatre-vingts": 80,
    "quatre-vingt": 80, "quatre-vingt-dix": 90,
    "cent": 100, "cents": 100, "mille": 1000,
    # Ordinals (years, ranks): a target can render "第20年" by "la
    # vingtième année" -- same value, no false positive.
    "premier": 1, "première": 1, "second": 2, "seconde": 2,
    "deuxième": 2, "troisième": 3, "quatrième": 4, "cinquième": 5,
    "sixième": 6, "septième": 7, "huitième": 8, "neuvième": 9, "dixième": 10,
    "onzième": 11, "douzième": 12, "treizième": 13, "quatorzième": 14,
    "quinzième": 15, "seizième": 16, "dix-septième": 17, "dix-huitième": 18,
    "dix-neuvième": 19, "vingtième": 20, "trentième": 30, "quarantième": 40,
    "cinquantième": 50, "soixantième": 60, "soixante-dixième": 70,
    "quatre-vingtième": 80, "quatre-vingt-dixième": 90,
    "centième": 100, "millième": 1000,
}
_EN_NUMBER_WORDS: dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
    "hundred": 100, "thousand": 1000,
    # Ordinals (years, ranks): "the twentieth year" satisfies 20.
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
    "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19, "twentieth": 20, "thirtieth": 30, "fortieth": 40,
    "fiftieth": 50, "sixtieth": 60, "seventieth": 70, "eightieth": 80,
    "ninetieth": 90, "hundredth": 100, "thousandth": 1000,
}


def chinese_to_int(value: str) -> int | None:
    """Converts an Arabic or Chinese chapter number to an integer (None if unreadable).

    Common full **and** shortened forms: the last unit can be
    elided (一百三 = 130, 二万三 = 23000, 二百三万 = 2 300 000); an explicit 零
    forces the units position (一千零五 = 1005).
    """
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    total = 0
    current = 0
    last_unit = 0  # last processed unit: scale of the next position
    zero_seen = False  # explicit 零: the following digit is in units

    def pending() -> int:
        # Digit without an explicit unit: the last unit is implied
        # (factor last_unit // 10), except after 零 or without a previous unit.
        if current and last_unit and not zero_seen:
            return current * (last_unit // 10)
        return current

    for ch in value:
        if ch in _CN_DIGITS:
            if ch in _CN_ZERO_CHARS:
                current = 0
                zero_seen = True
            else:
                current = _CN_DIGITS[ch]
        elif ch == "万":
            # Higher unit: everything accumulated is multiplied (二十三万 = 230000);
            # "万" alone is worth 10000.
            total += pending()
            if total == 0 and not zero_seen:
                total = 1
            total *= 10000
            current = 0
            last_unit = 10000
            zero_seen = False
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            amount = current
            if amount == 0 and not zero_seen:
                amount = 1  # "十" alone = 10
            total += amount * unit
            current = 0
            last_unit = unit
            zero_seen = False
        else:
            return None
    return total + pending()


_ROMAN_VALUES: dict[str, int] = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def _to_roman(number: int) -> str:
    table = (
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
        (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    )
    out: list[str] = []
    for value, numeral in table:
        while number >= value:
            out.append(numeral)
            number -= value
    return "".join(out)


def roman_to_int(value: str) -> int | None:
    """Canonical Roman numeral (uppercase) -> integer; None otherwise.

    The form must be canonical (``MIX`` = 1009 accepted, ``VX`` or ``IIII``
    refused): a simple sum of values would accept any
    assembly of letters I/V/X/L/C/D/M.
    """
    token = value.strip().upper()
    if not token or any(ch not in _ROMAN_VALUES for ch in token):
        return None
    total = 0
    previous = 0
    for ch in reversed(token):
        current = _ROMAN_VALUES[ch]
        if current < previous:
            total -= current
        else:
            total += current
            previous = current
    if total <= 0:
        return None
    return total if _to_roman(total) == token else None


def _latin_to_int(value: str) -> int | None:
    """Arabic number (including full width) or uppercase Roman -> integer."""
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    return roman_to_int(value)


def parse_chapter_number(value: str) -> int | None:
    """Chapter number whatever the script: Arabic, Roman, Chinese/kanji.

    Used by the user-provided title rule (``--chapter-regex``)
    and by the fallback heuristic, which do not know which profile the
    captured number belongs to.
    """
    latin = _latin_to_int(value)
    return latin if latin is not None else chinese_to_int(value)


def convert_fullwidth(text: str) -> str:
    """Full-width characters (letters/digits U+FF01-U+FF5E) -> half-width."""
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
    """Full-width CJK punctuation -> half-width equivalents."""
    return text.translate(_PUNCT_TABLE)


def detect_zh_variant(text: str) -> str:
    """Simplified/traditional sub-detection on a sample (frequency of
    typically traditional characters)."""
    sample = text[:20_000]
    traditional_markers = "為國學時書長門問話語說發點對開關後會機發變讓問讀寫聽話讓進遠"
    simplified_markers = "为国学时书长门问话语说发点对开关后会机发变让问读写听话让进远"
    t_score = sum(sample.count(c) for c in set(traditional_markers))
    s_score = sum(sample.count(c) for c in set(simplified_markers))
    return "zh-t" if t_score > s_score else "zh-s"


# ---------------------------------------------------------------------------
# Profile structure.
# ---------------------------------------------------------------------------


class ProfileStatus(StrEnum):
    """Explicit status of a language profile (never implicit).

    ``implemented``: the profile carries its own deterministic rules (script,
    typography, chaptering, QA). ``identity``: the profile is a declared fallback
    -- no transformation is applied, the reason is carried by
    ``LanguageProfile.status_reason``. This status makes degradation visible
    (D-Q9) and avoids confusing "identity by choice" and "missing profile".
    """

    IMPLEMENTED = "implemented"
    IDENTITY = "identity"


DIRECTION_LTR = "ltr"
DIRECTION_RTL = "rtl"


@dataclass(frozen=True)
class ChapterRule:
    """Chapter title pattern: group 1 = number, group 2 = optional title."""

    pattern: re.Pattern[str]
    parse_number: Callable[[str], int | None]


@dataclass(frozen=True)
class CleanerRules:
    """Cleaning patterns (ads / watermarks / author notes / credits). URLs
    are removed whatever the profile (universal rule).

    ``credit`` (E-5b): translator/editor paratext, anchored at line start
    -- **only** on profiles carrying the keywords (`en`, `fr`);
    never a language keyword in the default path of `other` (including
    via `detect_source_language`, which resolves Latin -> `en`/`fr`).
    """

    ad_line: re.Pattern[str] | None = None
    watermark: re.Pattern[str] | None = None
    author_note: re.Pattern[str] | None = None
    credit: re.Pattern[str] | None = None


@dataclass(frozen=True)
class SegmentRules:
    """Segment typing patterns (system / poetry). Default: narration/dialogue.

    The profile carries **all** the typing heuristic (F-9, T9): `system`/`poem_hint`
    patterns specific to the script and maximum length of a poetry
    line (`poem_max_chars`, 20 by default -- a short verse, never a
    paragraph containing a poetic word). A profile without a rule types only
    dialogue (quotes) and narration.
    """

    system: re.Pattern[str] | None = None
    poem_hint: re.Pattern[str] | None = None
    poem_max_chars: int = 20


@dataclass(frozen=True)
class PolitenessRules:
    """T-V address markers per form (target language profile, e.g. fr).

    The keys of ``markers`` are the canonical T-V labels (``tu`` = informal,
    ``vous`` = formal) carried by `ExtractedAddress.form`; the call matrix
    stores these labels, independent of the language. A profile without
    ``politeness`` (e.g. en: no morphological T-V distinction) renders no
    marker: address extraction is ignored there.

    ``forms`` (E-6): labels **displayed** per role in the prompts
    (de: ``du`` / ``Sie``) -- default: the keys themselves (fr unchanged).
    """

    markers: dict[str, re.Pattern[str]] = field(default_factory=dict)
    forms: dict[str, str] = field(default_factory=dict)

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(self.markers)


@dataclass(frozen=True)
class GenderRules:
    """Gender markers of the **target** profile (C-3 rendering, C-4 agreement QA).

    The keys are the canonical gender labels of the extraction
    (`masculine`, `feminine`, `neuter`, `plural`) -- never a guess on the
    value. ``pronouns``: expected pronouns per gender, rendered in the prompt
    (C-3 "expected pronouns"); ``markers``: agreement markers (subject
    pronouns, participles with the verb to be) feeding the agreement check
    `check_gender_agreement` (C-4) -- which flags only a clear
    contradiction (markers of the opposite gender present **and** no marker of the
    expected gender). An empty ``markers`` dictionary makes the check inert: the
    other targets await their calibration (V-15), not an approximation.

    Attribution (QA contract, C-4): ``subject_pronouns`` and ``noun_phrase``
    let the generic check attach a marker to its subject. A
    marker of the opposite gender that attaches to **another noun** (noun phrase
    distinct from the entity) is excluded; ``exclusions`` covers impersonal
    constructions ("il était une fois"). These data are specific to the profile
    (French carries them) -- no language pattern is coded in the check.
    """

    pronouns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    markers: dict[str, re.Pattern[str]] = field(default_factory=dict)
    #: **Subject** pronouns per gender, to attribute agreement to the subject.
    subject_pronouns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Noun phrase (determiner + noun): "other referent" candidate.
    noun_phrase: re.Pattern[str] | None = None
    #: Non-subject introducers (prepositions, possessives): an entity cited
    #: behind them ("par Li Yao", "de Li Yao") is not the subject of the
    #: sentence and cannot be the antecedent of a subject pronoun.
    non_subject_introducers: tuple[str, ...] = ()
    #: Constructions where the marker is never attributed to the entity (impersonal).
    exclusions: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True)
class NameQaRules:
    """Contract of the `names` check (**target** language profile).

    The check verifies that an entity detected in the source leaves a trace
    in the translation. The matching stays generic: full decided form,
    then **distinctive tokens** (content words of the target form, outside
    ``stopwords`` and beyond ``min_distinctive_len``) -- a short form
    ("Daiyu") or a plural declared by `TermRules.inflections` then suffices.
    ``synonyms`` declares the lexical variants allowed by the target language
    (key = decided form, value = variants). A profile without a list (unknown
    language) keeps the generic fallback: long alphabetic tokens, without
    synonyms -- never an invented language rule.
    """

    stopwords: frozenset[str] = frozenset()
    min_distinctive_len: int = 4
    synonyms: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class NumberQaRules:
    """Contract of the `numbers` check (**source** and target profile).

    The generic extraction compares **numeric values** (decimals,
    Unicode digits, profile groupings). The extraction rules
    (approximations, units, ideographic grammar) are read on the **source**
    profile; the word lexicon and the severity on the **target** profile.
    Numbers in words are read only if the target profile provides a
    lexicon (``words`` or ``LanguageProfile.number_words``); without a lexicon, they
    are **ignored** (never a false positive on an unequipped language).

    - ``skippable_markers``: approximation/idiom markers of the **source**
      (十几, 约三百, 九十年代) -- the numeral is not an exact quantity;
    - ``identifier_suffixes``: suffixes that, glued to a number, make it an
      identifier (year model/model: ``11款``) -- never a quantity;
    - ``unit_factors``: convertible source units (factor to the canonical
      unit) -- the raw **or** converted value satisfies the check;
    - ``blocking``: default **false** (warning). A profile enables blocking
      only by explicit and measured choice;
    - ``ideographic_digits`` / ``ideographic_units`` / ``ideographic_stoplist``:
      grammar of ideographic numerals (han/kana scripts). Empty = no
      reading of these numerals; no script data is coded in the
      generic check.
    """

    blocking: bool = False
    skippable_markers: tuple[str, ...] = ()
    identifier_suffixes: frozenset[str] = frozenset()
    unit_factors: dict[str, float] = field(default_factory=dict)
    words: dict[str, int] = field(default_factory=dict)
    ideographic_digits: frozenset[str] = frozenset()
    ideographic_units: frozenset[str] = frozenset()
    ideographic_stoplist: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RatioQaRules:
    """Contract of the `ratio` check (**target** language profile).

    ``bounds_by_source``: bounds measured per normalized source code and per segment
    type (the reference pair therefore lives in the profile, not in the
    generic check). ``uncalibrated_types``: types whose bounds are not
    measured (poetry, author note) -- **neutralized**, never compared to
    an invented bound. ``enumeration_separators``: a compact enumeration
    (list) is not prose and carries no ratio signal.
    """

    bounds_by_source: dict[str, dict[str, tuple[float, float]]] = field(
        default_factory=dict
    )
    uncalibrated_types: frozenset[str] = frozenset({"poem", "author_note"})
    enumeration_separators: tuple[str, ...] = ()
    enumeration_min_separators: int = 3


@dataclass(frozen=True)
class QaProfile:
    """QA section of a language profile (minimal contract, safe fallback).

    Groups the **linguistic** rules of the deterministic checks:

    - ``names``: name morphology/lexicon (distinctive tokens, synonyms);
    - ``numbers``: number lexicon, approximations, units, severity;
    - ``ratio``: bounds per pair/type, uncalibrated types, lists.

    Agreement gender remains carried by `LanguageProfile.gender_rules` (same
    logical section). Empty default = **safe fallback**: generic tokens for
    names, numbers in warning and numbers in words ignored, no pair bound
    (script family only), no gender check. A language
    without a profile (`other`) therefore never produces an invented false positive.
    """

    names: NameQaRules = field(default_factory=NameQaRules)
    numbers: NumberQaRules = field(default_factory=NumberQaRules)
    ratio: RatioQaRules = field(default_factory=RatioQaRules)


@dataclass(frozen=True)
class TranslateRules:
    """Translation instructions per subject, parameterized by target profile (F-1).

    Blocks injected into `prompts/{version}/translate-constraints.md` -- fragment
    shared by `translate.md` and `repair.md` (R7/F2: repair follows the
    same rules as the translation pass) -- via the placeholders
    `__..._RULES__` / `__NARRATIVE_TENSE__`, filled by `translate_rule_blocks`.

    Each field is the block rendered as is (lines `# - ...`); empty string =
    absent block (the placeholder is removed). The defaults carry the
    **generic** instructions, valid for any target; a profile overrides them with its
    conventions (French is the reference profile).

    Dialogues and gender are not fields: they are **derived** from the profile
    (`dialogue_rules_block` <- `TypographyProfile`, `gender_rules_block` <-
    `has_grammatical_gender`).
    """

    fidelity: str = (
        "# - Arbitrage fidélité/naturalité : la fidélité au sens prime ; viser\n"
        "#   une lecture naturelle dans la langue cible, sans trahir le sens,\n"
        "#   les connotations ni le registre."
    )
    narrative_tense: str = (
        "# - Voix et temps : conserver la voix (active/passive) et le temps du\n"
        "#   récit ; ne pas moderniser ni déplacer le temps sans raison\n"
        "#   textuelle ; si le style guide fixe voix et temps, ils priment."
    )
    idioms: str = (
        "# - Idiomes et expressions figées : traiter selon l'intention `intent`\n"
        "#   de l'analyse de scène (définition unique dans la consigne « Analyse\n"
        "#   de scène » du prompt). Sans intention marquée : adapter si un\n"
        "#   équivalent existe, gloser sinon. Les expressions figées imposées\n"
        "#   par le style guide priment."
    )
    onomatopoeia: str = (
        "# - Onomatopées : les rendre par une onomatopée naturelle de la cible\n"
        "#   quand elle existe, sinon les transcrire ; ne jamais les laisser\n"
        "#   dans la langue source."
    )
    humor: str = (
        "# - Humour : préserver l'effet comique (jeu de mots, ironie, décalage)\n"
        "#   plutôt que la lettre ; adapter plutôt que commenter ou gloser."
    )
    poetry: str = (
        "# - Poésie et vers : conserver la structure (vers, strophes,\n"
        "#   répétitions) et la densité ; privilégier l'effet poétique sur la\n"
        "#   littéralité."
    )
    system_messages: str = (
        "# - Messages système : registre neutre et technique (interfaces,\n"
        "#   notifications, mentions de système) ; concision, aucune\n"
        "#   coloration littéraire."
    )
    thoughts: str = (
        "# - Pensées et monologue intérieur : conserver la fluidité et la voix\n"
        "#   intérieure ; ne pas ajouter de guillemets de citation là où le\n"
        "#   source n'en porte pas."
    )
    titles: str = (
        "# - Titres et segments courts : rester concis et idiomatiques ; ne pas\n"
        "#   développer un titre en phrase, ne pas remplir un segment court de\n"
        "#   remplissage."
    )
    repetitions: str = (
        "# - Répétitions voulues : conserver les répétitions du source\n"
        "#   (anaphores, insistance, effets de style) ; ne pas les lisser par\n"
        "#   souci de variété."
    )


@dataclass(frozen=True)
class TermRules:
    """Bible term verification in the target text (target language profile).

    - ``word_boundaries``: false for CJK targets (no word boundaries) --
      matching there is a normalized substring;
    - ``inflections``: inflection suffixes tolerated in ``inflectable`` mode
      (fr: plurals; en: plural; CJK: none);
    - ``plural_alternations``: plural stem rewrites, applied
      **per component** of a compound target form ("cristal-cerveau" ->
      "cristaux-cerveaux"): pair (ending, replacement), e.g.
      ``("al", "aux")``, ``("eau", "eaux")`` for French;
    - ``article_contractions``: definite article contractions allowed at the head
      of a target form ("le Vieux" recognized in "du Vieux", "au Vieux"):
      pair (head form, contracted surface);
    - ``min_core_len``: minimum length of a word to carry an inflection or
      serve as a core for parasite insertion detection.
    """

    word_boundaries: bool = True
    inflections: tuple[str, ...] = ()
    plural_alternations: tuple[tuple[str, str], ...] = ()
    article_contractions: tuple[tuple[str, str], ...] = ()
    min_core_len: int = 4
    # Length threshold per script (D-3): minimum short form of a variant
    # merge pair. Two hanzi are the shortest credible Chinese name;
    # two Latin letters ("Ma") are noise. Pre-registered starting
    # values, to calibrate like the other thresholds (plan section 2.1).
    variant_min_len: int = 2


@dataclass(frozen=True)
class TypographyProfile:
    """Declarative typographic conventions of a target (E-1).

    The key remains carried by ``LanguageProfile.typography`` for compatibility;
    this separate registry makes identity explicit and avoids a dispatch on the
    language code. The effective rules remain pure functions of the export.

    ``dialogue_quotes`` (B-9): quotes accepted in a **translation**
    whose source carried quotes -- consultation of the **target**
    profile by ``check_dialogue_punctuation``. History (pre-B-9) covered
    by ``none``: `"` and `«`; ``fr`` adds `”` (the models output
    typographic quotes that formatting will normalize to `« »`).
    The E-1 profiles carry their quote set; a target without a registered
    typography profile leaves the check inert.
    """

    code: str
    nbsp_before: tuple[str, ...] = ()
    thin_space_before: tuple[str, ...] = ()
    #: Acceptable quotes on output of a quoted source dialogue (B-9).
    dialogue_quotes: tuple[str, ...] = ()
    title_case: str = "title"  # "title" | "sentence"
    dialogue_style: str = "quotes"  # "quotes" | "dash"
    identity: bool = False
    # --- E-1: output quotes (level-0 pair, nested pair) and
    # their internal spacing (fr: U+00A0 / U+202F; the others: glued).
    quote_open: str = ""
    quote_close: str = ""
    nested_open: str = ""
    nested_close: str = ""
    quote_space: str = ""
    nested_space: str = ""
    # --- E-2: dialogue dash, profile decision: "spaced" (space
    # around the dash, fr/ru/de) or "glued" (Spanish raya, CJK) -- the
    # post-processing converts the forms (``--``, leading dialogue
    # dash) to the target convention.
    dash_spacing: str = "spaced"  # "spaced" | "glued"
    # --- E-2: `1,234` kept outside fr (documented decimal ambiguity);
    # residual English ordinals: fr only (`1st` -> `1er`).
    format_numbers: bool = False
    format_ordinals: bool = False
    # --- Multilingual: number and percentage formatting (deterministic).
    # ``percent_space``: canonical space before ``%`` -- ``None`` = inactive
    # rule (the text is left as is, historical `fr` behavior),
    # ``""`` = glued (``50%``), ``" "``/NBSP = inserted and normalized space.
    # ``number_thousands_sep``: target grouping separator -- ``None`` =
    # no generic grouping (the profile can keep ``format_numbers``
    # for a historical behavior, like `fr`). Grouping acts only
    # on unambiguous numbers (at least two groups of three digits,
    # homogeneous separator, no adjacent decimal separator).
    percent_space: str | None = None
    number_thousands_sep: str | None = None
    number_decimal_sep: str = "."


TYPOGRAPHY_REGISTRY: dict[str, TypographyProfile] = {
    "fr": TypographyProfile(
        code="fr",
        nbsp_before=(":", "»"),
        thin_space_before=(";", "!", "?", "”"),
        dialogue_quotes=("«", '"', "\u201d"),
        quote_open="\u00ab",
        quote_close="\u00bb",
        nested_open="\u201c",
        nested_close="\u201d",
        quote_space="\u00a0",
        nested_space="\u202f",
        format_numbers=True,
        format_ordinals=True,
    ),
    "en": TypographyProfile(
        code="en",
        title_case="sentence",
        dialogue_quotes=("\u201c", "\u201d", "\u2018", "\u2019", '"', "\u00ab", "\u00bb"),
        quote_open="\u201c",
        quote_close="\u201d",
        nested_open="\u2018",
        nested_close="\u2019",
        percent_space="",
        number_thousands_sep=",",
    ),
    "es": TypographyProfile(
        code="es",
        title_case="sentence",
        dialogue_style="dash",
        dialogue_quotes=("\u2014", "\u00ab", "\u00bb", "\u201c", "\u201d", '"'),
        quote_open="\u00ab",
        quote_close="\u00bb",
        nested_open="\u201c",
        nested_close="\u201d",
        dash_spacing="glued",
        percent_space="\u00a0",
        number_thousands_sep=".",
        number_decimal_sep=",",
    ),
    "de": TypographyProfile(
        code="de",
        title_case="sentence",
        dialogue_quotes=("\u201e", "\u201c", "\u201d", "\u00ab", "\u00bb", '"'),
        quote_open="\u201e",
        quote_close="\u201c",
        nested_open="\u201a",
        nested_close="\u2018",
        percent_space="\u00a0",
        number_thousands_sep=".",
        number_decimal_sep=",",
    ),
    "it": TypographyProfile(
        code="it",
        title_case="sentence",
        dialogue_quotes=("\u00ab", "\u00bb", "\u201c", "\u201d", '"'),
        quote_open="\u00ab",
        quote_close="\u00bb",
        nested_open="\u201c",
        nested_close="\u201d",
        percent_space="",
        number_thousands_sep=".",
        number_decimal_sep=",",
    ),
    "ru": TypographyProfile(
        code="ru",
        title_case="sentence",
        dialogue_style="dash",
        dialogue_quotes=("\u2014", "\u00ab", "\u00bb", "\u201c", "\u201d", '"'),
        quote_open="\u00ab",
        quote_close="\u00bb",
        nested_open="\u201c",
        nested_close="\u201d",
        percent_space="\u00a0",
        number_thousands_sep="\u00a0",
        number_decimal_sep=",",
    ),
    "pt": TypographyProfile(
        code="pt",
        title_case="sentence",
        dialogue_quotes=("\u00ab", "\u00bb", "\u201c", "\u201d", '"'),
        quote_open="\u00ab",
        quote_close="\u00bb",
        nested_open="\u201c",
        nested_close="\u201d",
        percent_space="",
        number_thousands_sep=".",
        number_decimal_sep=",",
    ),
    "ja": TypographyProfile(
        code="ja",
        title_case="sentence",
        dialogue_quotes=("\u300c", "\u300d", "\u300e", "\u300f", "\u201c", "\u201d", '"'),
        quote_open="\u300c",
        quote_close="\u300d",
        nested_open="\u300e",
        nested_close="\u300f",
        dash_spacing="glued",
        percent_space="",
        number_thousands_sep=",",
    ),
    "zh": TypographyProfile(
        code="zh",
        title_case="sentence",
        dialogue_quotes=("\u201c", "\u201d", "\u300c", "\u300d", '"'),
        quote_open="\u201c",
        quote_close="\u201d",
        nested_open="\u2018",
        nested_close="\u2019",
        dash_spacing="glued",
        percent_space="",
        number_thousands_sep=",",
    ),
    "ko": TypographyProfile(
        code="ko",
        title_case="sentence",
        dialogue_quotes=("\u201c", "\u201d", "\u300c", "\u300d", '"'),
        quote_open="\u201c",
        quote_close="\u201d",
        nested_open="\u2018",
        nested_close="\u2019",
        dash_spacing="glued",
        percent_space="",
        number_thousands_sep=",",
    ),
    # Arabic: French quotes (common editorial usage), nesting
    # ``‹ ›``. Arabic text is never reordered: the RTL direction is carried
    # by ``LanguageProfile.direction`` and the rendering, not by typography.
    "ar": TypographyProfile(
        code="ar",
        title_case="sentence",
        dialogue_quotes=("\u00ab", "\u00bb", "\u2039", "\u203a", "\u201c", "\u201d", '"'),
        quote_open="\u00ab",
        quote_close="\u00bb",
        nested_open="\u2039",
        nested_close="\u203a",
        dash_spacing="spaced",
        percent_space="",
        number_thousands_sep="\u066c",
        number_decimal_sep="\u066b",
    ),
    # Hindi: English curly quotes (``“ ”``), nesting ``‘ ’``.
    "hi": TypographyProfile(
        code="hi",
        title_case="sentence",
        dialogue_quotes=("\u201c", "\u201d", "\u2018", "\u2019", '"'),
        quote_open="\u201c",
        quote_close="\u201d",
        nested_open="\u2018",
        nested_close="\u2019",
        dash_spacing="spaced",
        percent_space="",
        number_thousands_sep=",",
    ),
    "none": TypographyProfile(
        code="none",
        identity=True,
        dialogue_quotes=('"', "\u00ab", "\u201d"),
    ),
}


@dataclass(frozen=True)
class LanguageProfile:
    code: str  # BCP-47, e.g. "zh-s", "fr", "en"
    name: str  # label for prompts
    # Writing family (B-5): "latin", "han", "japanese" (kanji or
    # kana), "cyrillic", ...; `None` = unknown script ("other" profile), the
    # `target_script` check is then inert. Vocabulary: qa.generic.
    script: str | None = None
    # Expected scripts in a **target form** (profile data, never a
    # language rule coded in the bible audit). Empty = inert check
    # (unknown profile, no invented expectation). The families are the keys of
    # `SCRIPT_CHAR_CLASSES`; a bilingual profile can declare several.
    expected_scripts: tuple[str, ...] = ()
    # Writing direction: ``ltr`` by default, ``rtl`` for Arabic (and Hebrew
    # if a profile is added). Declarative metadata: typography never
    # reorders the text -- RTL rendering is up to the output format.
    direction: str = DIRECTION_LTR
    # Explicit status (never implicit): ``implemented`` or ``identity``,
    # with the reason carried by ``status_reason``.
    status: ProfileStatus = ProfileStatus.IMPLEMENTED
    status_reason: str = "profil déterministe enregistré"
    is_cjk: bool = False  # opencc / full width / CJK punctuation
    space_aware: bool = False  # True = spaced language (preserve spaces)
    chapter_rules: tuple[ChapterRule, ...] = ()
    # Known unnumbered titles (prologue, epilogue, afterword...): consumed
    # by the parser fallback heuristic, which assigns them a sequential index.
    front_rules: tuple[re.Pattern[str], ...] = ()
    # Numbered volume/section headers (第N巻, Partie N...): structural
    # layer, arc boundary -- never a numbered chapter. Parser fallback
    # (before the heuristic) if no chapter line exists.
    volume_rules: tuple[ChapterRule, ...] = ()
    cleaner: CleanerRules | None = None
    segment_rules: SegmentRules | None = None
    nomenclature: str = "identity"  # "pinyin" | "hepburn" | "identity"
    # Typography registry key (E-1): fr, en, es, de, it, ru, pt, ja,
    # zh, ko -- "none" = declared identity (`other` profile).
    typography: str = "none"
    residual_re: re.Pattern[str] | None = None
    politeness: PolitenessRules | None = None
    term_rules: TermRules = field(default_factory=TermRules)
    #: Nominal suffixes of a spaceless script that turn an alias into
    #: **another word** when they directly follow it ("小黑点"). Script
    #: data of the **source** profile (empty = no filtering, historical
    #: behavior); the QA check stays generic and reads this data.
    alias_compound_suffixes: frozenset[str] = frozenset()
    dialog_quotes: tuple[str, ...] = ('"',)
    # --- B-9: bounds and numbers per script family (pre-registered 30/10) ---
    # Static bounds of the target/source length ratio, per **source**
    # script, for uncalibrated pairs: wide net (han explodes
    # toward an alphabetic target and stays ~1 toward a CJK target), the fine
    # work is done by the robust bound by window median
    # (``check_ratio``). To calibrate from the ``ratio_calibration`` probe
    # (V-7) -- the probe proposes, the operator reports.
    ratio_bounds: tuple[float, float] = (0.3, 4.0)
    # Source length floor: below it, the segment ratio is too
    # noisy to carry a signal (2 hanzi -> 8 Latin letters).
    ratio_min_source_chars: int = 30
    # Number **grouping** separators: these characters between two
    # digits reform a single number ("10 000", "10,000"). Never the
    # decimal separators (the "1,234" ambiguity is documented E-2: the meaning
    # is up to the LLM + ``check_numbers``).
    number_separators: tuple[str, ...] = ()
    # Optional "number in words" table: word/phrase -> value. The target
    # satisfies a source number by writing it in words ("trois
    # cents"); the compound phrases are their own entries
    # ("quatre-vingts": 80). Empty by default: each language decides.
    number_words: dict[str, int] = field(default_factory=dict)
    # Omission threshold: below it, the source/target ratio is too noisy
    # (script-dependent: ~4 words, i.e. 20 Latin characters vs ~10 CJK).
    min_omission_chars: int = 20
    # Substitution pseudonyms (contamination probes), in the profile
    # language; empty tuple = neutral fallback on the evaluation side.
    pseudonyms: tuple[str, ...] = ()
    # Name masking hole (probes), placeholder of the profile language.
    name_mask: str = "[NAME]"
    # --- E-4: export labels of the **target** profile -------------------------
    # Chapter label: template `{n}` ("Chapitre {n}", "제{n}장");
    # `None` = generic fallback "#N". Glossary/notes: `None` = historical
    # labels of the export module. DC description: template `{title}`.
    chapter_label: str | None = None
    glossary_label: str | None = None
    notes_label: str | None = None
    description_template: str = "Traduction automatique : {title}"
    # --- C-1 (D-Q1): gender flags, never the language pair ----------
    # `gendered_source`: the source marks gender (written pronoun, ending) --
    # the extraction there collects gender evidence instead of guessing.
    # `has_grammatical_gender`: the target agrees gender (determiners,
    # participles) -- QA there checks agreement (C-4/V-15). Both start
    # false: `other` guesses nothing ("unknown rather than invent").
    gendered_source: bool = False
    has_grammatical_gender: bool = False
    # C-3/C-4: expected pronouns and agreement markers of the **target**.
    gender_rules: GenderRules | None = None
    # --- Deterministic QA contract (names/numbers/ratio checks) --------------
    # Linguistic section of the checks: name morphology/lexicon,
    # numbers (words/units/approximations), ratio bounds per pair/type.
    # Empty default = safe fallback (no invented language rule), see `QaProfile`.
    qa: QaProfile = field(default_factory=QaProfile)
    # Default time convention of the **target** (resolved by the translation
    # policy when it is `auto`). Declarative: English is 12 h,
    # all other targets (including `other`/unknown) are 24 h. A value
    # outside `12h`/`24h` falls back to 24 h on the policy side (safe fallback).
    time_format: str = "24h"
    # --- F-1: translation instructions per subject (prompt blocks) -----------
    # **Written** rules of the translator/repair prompt, per subject (fidelity/naturalness
    # arbitration, voice and tense, idioms, onomatopoeia, humor, poetry,
    # system messages, thoughts, titles, intended repetitions). Generic
    # defaults in `TranslateRules`; each profile overrides with its
    # conventions. Dialogues and gender are derived (TypographyProfile,
    # GenderRules) -- never duplicated here.
    translate_rules: TranslateRules = field(default_factory=TranslateRules)


def dialogue_rules_block(target: LanguageProfile) -> str:
    """Dialogue instruction block of the prompt, derived from the typography profile.

    F-1 (`__DIALOGUE_RULES__`, filled by the profile): the reply convention of
    the **target** comes from `TypographyProfile.dialogue_style`
    (quotes or em dash) -- never a hard-coded convention. Quoted targets
    output neutral straight quotes (typography is applied
    in post-processing); dashed targets output an em dash; an identity
    target (`TypographyProfile.identity`) has no post-processing -- never
    source-script punctuation.
    """
    typo = TYPOGRAPHY_REGISTRY.get(target.typography)
    if typo is None or typo.identity:
        return (
            "# - Dialogues : conserver la structure de réplique du source\n"
            "#   (guillemets ou tirets) sans jamais garder la ponctuation du\n"
            "#   script source ; les guillemets sortent en guillemets droits\n"
            "#   neutres — aucune typographie de cible déclarée, aucun post-traitement."
        )
    if typo.dialogue_style == "dash":
        return (
            f"# - Dialogues ({target.name}) : chaque réplique est introduite par\n"
            "#   un tiret de dialogue cadratin (—), sans guillemets de réplique ;\n"
            "#   toute citation enchâssée sort en guillemets droits neutres, la\n"
            "#   typographie est appliquée en post-traitement."
        )
    quotes = f"{typo.quote_open}…{typo.quote_close}" if typo.quote_open else "« … »"
    return (
        f"# - Dialogues ({target.name}) : les répliques sont encadrées de\n"
        f"#   guillemets (convention {quotes} en sortie normalisée) ; sortir en\n"
        "#   guillemets droits neutres, la typographie est appliquée en\n"
        "#   post-traitement."
    )


def gender_rules_block(target: LanguageProfile) -> str:
    """Gender instruction block of the prompt, derived from the target profile (F-1).

    `__GENDER_RULES__`, filled by the profile: the agreement rule only makes
    sense for a target with grammatical gender (`has_grammatical_gender`);
    otherwise it reduces to respecting the provided pronouns.
    """
    if target.has_grammatical_gender:
        return (
            "# - Respecter le genre fourni (si présent) : quand une entité porte\n"
            "#   `genre :` et `pronoms attendus`, accorder pronoms, déterminants et\n"
            "#   participes en conséquence ; ne jamais imposer d'accord de genre\n"
            "#   là où aucun n'est fourni."
        )
    return (
        "# - Respecter les pronoms fournis (si présent) : employer les pronoms\n"
        "#   indiqués (`pronoms attendus`) ; ne pas introduire de distinction de\n"
        "#   genre là où la cible n'en porte pas."
    )


def translate_rule_blocks(target: LanguageProfile) -> dict[str, str]:
    """Translation rule blocks per placeholder, for a target profile (F-1).

    Fills the `__..._RULES__` / `__NARRATIVE_TENSE__` tokens of
    `prompts/{version}/translate-constraints.md` -- fragment shared by
    `translate.md` and `repair.md` (R7/F2: repair follows the same
    rules) -- from the profile: `TranslateRules` fields for the written
    subjects, **derived** blocks for dialogues (`TypographyProfile`) and
    gender (`has_grammatical_gender`). An empty field yields an empty block (the
    token is removed), like `__POLITENESS_RULES__`.
    """
    rules = target.translate_rules
    return {
        "__FIDELITY_RULES__": rules.fidelity,
        "__NARRATIVE_TENSE__": rules.narrative_tense,
        "__DIALOGUE_RULES__": dialogue_rules_block(target),
        "__ONOMATOPOEIA_RULES__": rules.onomatopoeia,
        "__IDIOM_RULES__": rules.idioms,
        "__HUMOR_RULES__": rules.humor,
        "__POETRY_RULES__": rules.poetry,
        "__SYSTEM_RULES__": rules.system_messages,
        "__THOUGHTS_RULES__": rules.thoughts,
        "__TITLE_RULES__": rules.titles,
        "__REPETITION_RULES__": rules.repetitions,
        "__GENDER_RULES__": gender_rules_block(target),
    }


def _make_zh_profile(code: str, name: str) -> LanguageProfile:
    """Builds a complete Chinese profile (zh-s / zh-t)."""
    return LanguageProfile(
        code=code,
        name=name,
        script="han",
        expected_scripts=("han",),
        is_cjk=True,
        space_aware=False,
        chapter_rules=(ChapterRule(_ZH_CHAPTER_RE, chinese_to_int),),
        front_rules=(_ZH_FRONT_RE,),
        volume_rules=(ChapterRule(_ZH_VOLUME_RULE_RE, chinese_to_int),),
        cleaner=CleanerRules(
            ad_line=_ZH_AD_LINE_RE, watermark=_ZH_WATERMARK_RE, author_note=_ZH_AUTHOR_NOTE_RE
        ),
        segment_rules=SegmentRules(system=_ZH_SYSTEM_RE, poem_hint=_ZH_POEM_HINT_RE),
        # w002 (point 4): Chinese web-novels use curly quotes
        # and dialogue brackets, not only the ASCII quote;
        # without them, a `“…”`/`「…」` dialogue fell into narration.
        dialog_quotes=("“", "”", "‘", "’", "「", "」", "『", "』", '"'),
        nomenclature="pinyin",
        typography="zh",
        residual_re=_ZH_RESIDUAL_RE,
        politeness=None,
        # CJK target: no word boundaries and no inflection.
        term_rules=TermRules(word_boundaries=False, inflections=(), min_core_len=2),
        alias_compound_suffixes=_CJK_ALIAS_COMPOUND_SUFFIXES,
        # B-9: han -> alphabetic target (x3-5) or CJK (~1): wide net, the
        # window median does the fine work; grouping "," (web-novels).
        ratio_bounds=(0.5, 6.0),
        ratio_min_source_chars=10,
        number_separators=(",",),
        min_omission_chars=10,
        pseudonyms=_ZH_PSEUDONYMS,
        chapter_label="第{n}章",
        glossary_label="术语表",
        notes_label="注释",
        description_template="自动翻译：{title}",
        gendered_source=True,
        # Chinese QA contract: approximations/idioms, convertible units and
        # ideographic numeral grammar (script data).
        qa=QaProfile(
            numbers=NumberQaRules(
                skippable_markers=_ZH_NUMBER_SKIPPABLE_MARKERS,
                identifier_suffixes=_ZH_NUMBER_IDENTIFIER_SUFFIXES,
                unit_factors=_ZH_NUMBER_UNIT_FACTORS,
                ideographic_digits=_IDEOGRAPHIC_NUMERAL_DIGITS,
                ideographic_units=_IDEOGRAPHIC_NUMERAL_UNITS,
                ideographic_stoplist=_IDEOGRAPHIC_NUMERAL_STOPLIST,
            ),
        ),
    )


REGISTRY: dict[str, LanguageProfile] = {
    "zh-s": _make_zh_profile("zh-s", "chinois simplifié"),
    "zh-t": _make_zh_profile("zh-t", "chinois traditionnel"),
    # Japanese: shares full width and CJK punctuation with Chinese;
    # chapters 第N話/章/回 (web-novels like Syosetu/Kakuyomu); dialogues 「…」;
    # Hepburn romanization (pykakasi, lazy import on the naming side).
    "ja": LanguageProfile(
        code="ja",
        name="japonais",
        script="japanese",
        expected_scripts=("han", "kana"),
        is_cjk=True,
        space_aware=False,
        chapter_rules=(ChapterRule(_JA_CHAPTER_RE, chinese_to_int),),
        front_rules=(_JA_FRONT_RE,),
        volume_rules=(ChapterRule(_JA_VOLUME_RULE_RE, chinese_to_int),),
        cleaner=None,
        segment_rules=None,
        nomenclature="hepburn",
        typography="ja",
        residual_re=_JA_RESIDUAL_RE,
        politeness=None,
        term_rules=TermRules(word_boundaries=False, inflections=(), min_core_len=2),
        alias_compound_suffixes=_CJK_ALIAS_COMPOUND_SUFFIXES,
        dialog_quotes=("「", "」", '"'),
        ratio_bounds=(0.5, 6.0),
        ratio_min_source_chars=10,
        number_separators=(",",),
        min_omission_chars=10,
        pseudonyms=_JA_PSEUDONYMS,
        chapter_label="第{n}章",
        glossary_label="用語集",
        notes_label="注釈",
        description_template="自動翻訳：{title}",
        gendered_source=True,
        # Ideographic numerals (kanji): same script grammar as zh.
        qa=QaProfile(
            numbers=NumberQaRules(
                ideographic_digits=_IDEOGRAPHIC_NUMERAL_DIGITS,
                ideographic_units=_IDEOGRAPHIC_NUMERAL_UNITS,
                ideographic_stoplist=_IDEOGRAPHIC_NUMERAL_STOPLIST,
            ),
        ),
    ),
    "fr": LanguageProfile(
        code="fr",
        name="français",
        script="latin",
        expected_scripts=("latin",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        front_rules=(_FR_FRONT_RE,),
        volume_rules=tuple(ChapterRule(p, _latin_to_int) for p in _LATIN_VOLUME_RES),
        cleaner=CleanerRules(credit=_FR_CREDIT_RE, author_note=_FR_AUTHOR_NOTE_RE),
        segment_rules=SegmentRules(),
        nomenclature="identity",
        typography="fr",
        residual_re=None,
        politeness=PolitenessRules(markers={"tu": _FR_TU_RE, "vous": _FR_VOUS_RE}),
        term_rules=TermRules(
            inflections=("es", "s", "x", "e"),
            plural_alternations=_FR_TERM_PLURAL_ALTERNATIONS,
            article_contractions=_FR_ARTICLE_CONTRACTIONS,
        ),
        # B-9: Latin -> Latin ~1.1; exempt short segments from the ratio;
        # space grouping (thin); numbers in words assumed.
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(" ", "\u00a0", "\u202f", "\u2009", "'"),
        number_words=_FR_NUMBER_WORDS,
        pseudonyms=_FR_PSEUDONYMS,
        name_mask="«[NOM]»",
        chapter_label="Chapitre {n}",
        glossary_label="Glossaire",
        notes_label="Notes",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns=_FR_GENDER_PRONOUNS,
            markers=_FR_GENDER_MARKERS,
            subject_pronouns=_FR_GENDER_SUBJECT_PRONOUNS,
            noun_phrase=_FR_GENDER_NOUN_PHRASE_RE,
            non_subject_introducers=_FR_NON_SUBJECT_INTRODUCERS,
            exclusions=_FR_GENDER_EXCLUSIONS,
        ),
        # French QA contract: name tokens (stopwords + target morphology),
        # measured ratio bounds of the reference pair, neutralized lists.
        qa=QaProfile(
            names=NameQaRules(stopwords=_FR_NAME_STOPWORDS, min_distinctive_len=4),
            # w004: a number present in the source and absent from the target is
            # a localized factual error (九千五 -> "neuf mille cinq"):
            # the fr profile opts for blocking and targeted repair.
            numbers=NumberQaRules(blocking=True),
            ratio=RatioQaRules(
                bounds_by_source={
                    "zh-s": _ZH_FR_RATIO_BOUNDS,
                    "zh-t": _ZH_FR_RATIO_BOUNDS,
                },
                uncalibrated_types=frozenset({"poem", "author_note"}),
                enumeration_separators=(",", "，", "、", ";", "；"),
                enumeration_min_separators=3,
            ),
        ),
        # F-1: literary French aligns with past tenses (Chinese
        # does not mark tense: the target fixes the narrative tense).
        translate_rules=TranslateRules(
            narrative_tense=(
                "# - Voix et temps : narration aux temps du passé — imparfait\n"
                "#   pour la description, passé simple ou passé composé pour\n"
                "#   l'action selon le registre ; conserver la voix (active/\n"
                "#   passive) du récit ; si le style guide fixe voix et temps,\n"
                "#   ils priment."
            ),
        ),
    ),
    "en": LanguageProfile(
        code="en",
        name="anglais",
        script="latin",
        expected_scripts=("latin",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        front_rules=(_EN_FRONT_RE,),
        volume_rules=tuple(ChapterRule(p, _latin_to_int) for p in _LATIN_VOLUME_RES),
        cleaner=CleanerRules(credit=_EN_CREDIT_RE, author_note=_EN_AUTHOR_NOTE_RE),
        segment_rules=SegmentRules(),
        nomenclature="identity",
        typography="en",
        time_format="12h",
        residual_re=None,
        politeness=None,
        term_rules=TermRules(inflections=("es", "s")),
        # B-9: Latin -> Latin ~1.0; grouping ","; numbers in words assumed.
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(",",),
        number_words=_EN_NUMBER_WORDS,
        pseudonyms=_EN_PSEUDONYMS,
        chapter_label="Chapter {n}",
        glossary_label="Glossary",
        notes_label="Notes",
        description_template="Automatic translation: {title}",
        gendered_source=True,
        # English QA contract: name tokens; numbers in warning by default.
        qa=QaProfile(
            names=NameQaRules(stopwords=_EN_NAME_STOPWORDS, min_distinctive_len=4),
        ),
    ),
    # --- E-6: declarative profiles (shared Latin chaptering, T-V, inflections) ---
    # `cleaner` and `segment_rules` stay empty: no keyword without measurement
    # (cleaning block rule). The `ratio_bounds` are provisional (script
    # family), to calibrate from the `ratio_calibration` probe (V-7).
    "de": LanguageProfile(
        code="de",
        name="allemand",
        script="latin",
        expected_scripts=("latin",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        front_rules=(_DE_FRONT_RE,),
        volume_rules=tuple(
            ChapterRule(p, _latin_to_int)
            for p in (*_LATIN_VOLUME_RES, _DE_VOLUME_RULE_RE)
        ),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="de",
        residual_re=None,
        politeness=PolitenessRules(
            markers={"tu": _DE_TU_RE, "vous": _DE_VOUS_RE},
            forms={"tu": "du", "vous": "Sie"},
        ),
        # Case inflections ("Arthasen", "Arthasens"): tolerated suffixes on
        # the entity core.
        term_rules=TermRules(inflections=("en", "es", "em", "er", "e", "n", "s")),
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(".", " ", "\u00a0", "\u202f"),
        chapter_label="Kapitel {n}",
        glossary_label="Glossar",
        notes_label="Anmerkungen",
        description_template="Automatische Übersetzung: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        # Rendered pronouns (C-3); empty `markers` = agreement QA inert pending
        # calibration (V-15) -- never an approximate marker.
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("er", "ihn", "ihm"),
                "feminine": ("sie", "ihr"),
                "neuter": ("es", "ihm"),
                "plural": ("sie", "ihnen"),
            }
        ),
    ),
    "es": LanguageProfile(
        code="es",
        name="espagnol",
        script="latin",
        expected_scripts=("latin",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        front_rules=(_ES_FRONT_RE,),
        volume_rules=tuple(
            ChapterRule(p, _latin_to_int)
            for p in (*_LATIN_VOLUME_RES, _ES_VOLUME_RULE_RE)
        ),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="es",
        residual_re=None,
        politeness=PolitenessRules(
            markers={"tu": _ES_TU_RE, "vous": _ES_VOUS_RE},
            forms={"tu": "tú", "vous": "usted"},
        ),
        term_rules=TermRules(inflections=("es", "s", "a", "o")),
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(".", " ", "\u00a0", "\u202f"),
        chapter_label="Capítulo {n}",
        glossary_label="Glosario",
        notes_label="Notas",
        description_template="Traducción automática: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("él", "lo", "le"),
                "feminine": ("ella", "la", "le"),
                "plural": ("ellos", "ellas", "los", "las"),
            }
        ),
    ),
    "it": LanguageProfile(
        code="it",
        name="italien",
        script="latin",
        expected_scripts=("latin",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        front_rules=(_IT_FRONT_RE,),
        volume_rules=tuple(
            ChapterRule(p, _latin_to_int)
            for p in (*_LATIN_VOLUME_RES, _IT_VOLUME_RULE_RE)
        ),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="it",
        residual_re=None,
        politeness=PolitenessRules(
            markers={"tu": _IT_TU_RE, "vous": _IT_VOUS_RE},
            forms={"tu": "tu", "vous": "Lei"},
        ),
        term_rules=TermRules(inflections=("i", "e", "a", "o")),
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(".", " ", "\u00a0", "\u202f"),
        chapter_label="Capitolo {n}",
        glossary_label="Glossario",
        notes_label="Note",
        description_template="Traduzione automatica: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("lui", "lo"),
                "feminine": ("lei", "la"),
                "plural": ("loro", "li", "le"),
            }
        ),
    ),
    "pt": LanguageProfile(
        code="pt",
        name="portugais",
        script="latin",
        expected_scripts=("latin",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        front_rules=(_PT_FRONT_RE,),
        volume_rules=tuple(
            ChapterRule(p, _latin_to_int)
            for p in (*_LATIN_VOLUME_RES, _PT_VOLUME_RULE_RE)
        ),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="pt",
        residual_re=None,
        politeness=PolitenessRules(
            markers={"tu": _PT_TU_RE, "vous": _PT_VOUS_RE},
            forms={"tu": "tu", "vous": "você"},
        ),
        term_rules=TermRules(inflections=("es", "s", "a", "o")),
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(".", " ", "\u00a0", "\u202f"),
        chapter_label="Capítulo {n}",
        glossary_label="Glossário",
        notes_label="Notas",
        description_template="Tradução automática: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("ele", "o", "lhe"),
                "feminine": ("ela", "a", "lhe"),
                "plural": ("eles", "elas", "os", "as"),
            }
        ),
    ),
    "ru": LanguageProfile(
        code="ru",
        name="russe",
        script="cyrillic",
        expected_scripts=("cyrillic",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=(ChapterRule(_RU_CHAPTER_RE, _latin_to_int),),
        front_rules=(_RU_FRONT_RE,),
        volume_rules=(ChapterRule(_RU_VOLUME_RULE_RE, _latin_to_int),),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="ru",
        residual_re=_RU_RESIDUAL_RE,
        politeness=PolitenessRules(
            markers={"tu": _RU_TU_RE, "vous": _RU_VOUS_RE},
            forms={"tu": "ты", "vous": "вы"},
        ),
        # Russian cases: the entity core accepts the endings ("Артасом").
        term_rules=TermRules(
            inflections=("а", "я", "ы", "и", "е", "у", "ю", "ой", "ей", "ом", "ем", "ов", "ев")
        ),
        ratio_bounds=(0.3, 3.5),
        ratio_min_source_chars=30,
        # The dot is decimal in Russian: never a grouping separator.
        number_separators=(" ", "\u00a0", "\u202f"),
        chapter_label="Глава {n}",
        glossary_label="Словарь",
        notes_label="Примечания",
        description_template="Автоматический перевод: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("он", "его", "ему"),
                "feminine": ("она", "её", "ей"),
                "neuter": ("оно", "его"),
                "plural": ("они", "их"),
            }
        ),
    ),
    "ko": LanguageProfile(
        code="ko",
        name="coréen",
        script="korean",
        expected_scripts=("hangul",),
        is_cjk=False,
        space_aware=True,
        chapter_rules=(ChapterRule(_KO_CHAPTER_RE, _latin_to_int),),
        front_rules=(_KO_FRONT_RE,),
        volume_rules=(ChapterRule(_KO_VOLUME_RULE_RE, _latin_to_int),),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="ko",
        residual_re=_KO_RESIDUAL_RE,
        politeness=PolitenessRules(
            markers={"tu": _KO_TU_RE, "vous": _KO_VOUS_RE},
            forms={"tu": "반말", "vous": "존댓말"},
        ),
        # Attached particles ("아서스는"): short inflections, short core.
        term_rules=TermRules(
            inflections=(
                "은", "는", "이", "가", "을", "를", "의", "에", "에서",
                "도", "만", "로", "으로", "와", "과", "에게", "한테", "께서",
            ),
            min_core_len=2,
        ),
        ratio_bounds=(0.3, 3.5),
        ratio_min_source_chars=15,
        number_separators=(",", " ", "\u00a0"),
        chapter_label="제{n}장",
        glossary_label="용어집",
        notes_label="메모",
        description_template="자동 번역: {title}",
        gendered_source=True,
    ),
    "ar": LanguageProfile(
        code="ar",
        name="arabe",
        script="arabic",
        expected_scripts=("arabic",),
        direction=DIRECTION_RTL,
        is_cjk=False,
        space_aware=True,
        dialog_quotes=("\u00ab", "\u00bb", "\u2039", "\u203a", '"'),
        chapter_rules=(ChapterRule(_AR_CHAPTER_RE, _latin_to_int),),
        front_rules=(_AR_FRONT_RE,),
        volume_rules=(ChapterRule(_AR_VOLUME_RULE_RE, _latin_to_int),),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="ar",
        residual_re=_AR_RESIDUAL_RE,
        politeness=None,
        term_rules=TermRules(
            inflections=("ة", "ات", "ين", "ون", "ها", "هم", "ه", "ك", "ي"),
            min_core_len=3,
        ),
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=("\u066c", ",", " ", "\u00a0"),
        chapter_label="الفصل {n}",
        glossary_label="المصطلحات",
        notes_label="ملاحظات",
        description_template="ترجمة آلية: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("هو", "ه", "له"),
                "feminine": ("هي", "ها", "لها"),
                "plural": ("هم", "هن", "لهم"),
            }
        ),
    ),
    "hi": LanguageProfile(
        code="hi",
        name="hindi",
        script="devanagari",
        expected_scripts=("devanagari",),
        is_cjk=False,
        space_aware=True,
        dialog_quotes=("\u201c", "\u201d", "\u2018", "\u2019", '"'),
        chapter_rules=(ChapterRule(_HI_CHAPTER_RE, _latin_to_int),),
        front_rules=(_HI_FRONT_RE,),
        volume_rules=(ChapterRule(_HI_VOLUME_RULE_RE, _latin_to_int),),
        cleaner=None,
        segment_rules=None,
        nomenclature="identity",
        typography="hi",
        residual_re=_HI_RESIDUAL_RE,
        politeness=None,
        term_rules=TermRules(
            inflections=("ा", "े", "ी", "ों", "ें", "ने", "को", "का", "की", "के"),
            min_core_len=3,
        ),
        ratio_bounds=(0.4, 3.0),
        ratio_min_source_chars=30,
        number_separators=(",", " ", "\u00a0"),
        chapter_label="अध्याय {n}",
        glossary_label="शब्दावली",
        notes_label="टिप्पणियाँ",
        description_template="स्वचालित अनुवाद: {title}",
        gendered_source=True,
        has_grammatical_gender=True,
        gender_rules=GenderRules(
            pronouns={
                "masculine": ("वह", "उसे", "उसका"),
                "feminine": ("वह", "उसे", "उसकी"),
                "plural": ("वे", "उन्हें", "उनका"),
            }
        ),
    ),
    "other": LanguageProfile(
        code="other",
        name="autre",
        status=ProfileStatus.IDENTITY,
        status_reason=(
            "aucun profil enregistré : typographie et règles de script en "
            "identité explicite (repli visible, jamais silencieux)"
        ),
        is_cjk=False,
        space_aware=True,
        # Safety net only: for this profile the parser tests the
        # script-agnostic detector (heuristic, any language) FIRST,
        # and these Latin patterns only as a fallback (EPUB "Chapter N" classified
        # other, undetected Latin text). No non-Latin keyword here: a
        # title "Глава 1" / "الفصل 12" is covered by the heuristic.
        chapter_rules=tuple(
            ChapterRule(p, _latin_to_int) for p in _LATIN_CHAPTER_RES
        ),
        cleaner=None,
        segment_rules=SegmentRules(),
        nomenclature="identity",
        typography="none",
        time_format="24h",
        residual_re=_NONLATIN_RESIDUAL_RE,
        politeness=None,
        # B-9: unknown family: widest bounds, usual groupings.
        ratio_bounds=(0.3, 4.0),
        ratio_min_source_chars=30,
        number_separators=(",", " ", "\u00a0", "\u202f"),
    ),
}

_FALLBACK_CODE = "other"

#: Defended priority set (source or target): complete deterministic profiles.
#: ``zh-Hant`` normalizes to ``zh-t`` (see ``normalize_language_code``).
PRIORITY_LANGUAGES: tuple[str, ...] = (
    "en",
    "es",
    "de",
    "it",
    "pt",
    "ru",
    "ja",
    "ko",
    "zh-t",
    "ar",
    "hi",
)

#: Reference profile: frozen historical zh->fr behavior (non-regression).
REFERENCE_LANGUAGE = "fr"


@dataclass(frozen=True)
class ProfileInventoryEntry:
    """Synthetic view of a profile (explicit, testable inventory).

    The schema exposes what ingestion, QA and export depend on: script,
    writing direction, status, quote pair, dialogue convention,
    percentage spacing and thousands separator. The values come
    from the `LanguageProfile` and its `TypographyProfile` -- never duplicated.
    """

    code: str
    name: str
    script: str | None
    direction: str
    status: ProfileStatus
    status_reason: str
    typography: str
    typography_identity: bool
    dialogue_style: str
    quote_open: str
    quote_close: str
    percent_space: str | None
    number_thousands_sep: str | None


def language_inventory() -> tuple[ProfileInventoryEntry, ...]:
    """Ordered inventory of the registered profiles (registry order)."""
    entries: list[ProfileInventoryEntry] = []
    for profile in REGISTRY.values():
        typo = TYPOGRAPHY_REGISTRY[profile.typography]
        entries.append(
            ProfileInventoryEntry(
                code=profile.code,
                name=profile.name,
                script=profile.script,
                direction=profile.direction,
                status=profile.status,
                status_reason=profile.status_reason,
                typography=profile.typography,
                typography_identity=typo.identity,
                dialogue_style=typo.dialogue_style,
                quote_open=typo.quote_open,
                quote_close=typo.quote_close,
                percent_space=typo.percent_space,
                number_thousands_sep=typo.number_thousands_sep,
            )
        )
    return tuple(entries)


def is_rtl(code: str | None) -> bool:
    """True if the language profile is right-to-left (Arabic)."""
    return get_profile(code).direction == DIRECTION_RTL

# ISO 639-2/3 codes found in metadata (EPUB, Calibre, exports)
# -> primary BCP-47 code (profile key).
_ISO3_TO_PRIMARY = {
    "chi": "zh",
    "zho": "zh",
    "eng": "en",
    "fra": "fr",
    "fre": "fr",
    "jpn": "ja",
    "kor": "ko",
    "rus": "ru",
    "deu": "de",
    "ger": "de",
    "spa": "es",
    "ita": "it",
    "por": "pt",
    "ara": "ar",
    "hin": "hi",
    "nld": "nl",
    "dut": "nl",
    "vie": "vi",
    "tha": "th",
    "tur": "tr",
    "pol": "pl",
}
# Script / region subtags that distinguish Chinese.
# `s`/`t`: the internal `zh-s`/`zh-t` keys (variant already resolved).
_ZH_SCRIPT_TAGS = {"hans": "zh-s", "hant": "zh-t", "s": "zh-s", "t": "zh-t"}
_ZH_REGION_TAGS = {"cn": "zh-s", "sg": "zh-s", "my": "zh-s", "tw": "zh-t", "hk": "zh-t", "mo": "zh-t"}


def normalize_language_code(raw: str | None) -> str | None:
    """Normalizes a language code into a profile key (``zh-s``, ``en``, ``fr``...).

    Metadata and input write the same language in several ways:
    ``en_US`` (underscore, Calibre), ``en-GB`` (BCP-47 with region), ``eng``
    (ISO 639-2), ``zh-Hans`` / ``zh-CN`` (Chinese with script or region). Without
    normalization, the code is **unknown** and falls on the fallback profile
    ``other`` -- or on script detection, which can be diverted.

    Measured (21/10): an English EPUB declared ``en_US``, containing a single residual
    hanzi in the narrative, was classified ``zh-s`` -- Chinese profile, no title
    "Chapter N" recognized, 0 chapters at ingestion.

    Returns the profile key, or ``None`` if the code is absent/unreadable. A
    Chinese without a subtag stays ``zh`` (ambiguous): it is up to the variant
    resolver (``detect_zh_variant``, on the text) to decide.
    """
    if not raw:
        return None
    parts = [part for part in raw.strip().lower().replace("_", "-").split("-") if part]
    if not parts:
        return None
    primary = _ISO3_TO_PRIMARY.get(parts[0], parts[0])
    if primary == "zh":
        for tag in parts[1:]:
            if tag in _ZH_SCRIPT_TAGS:
                return _ZH_SCRIPT_TAGS[tag]
            if tag in _ZH_REGION_TAGS:
                return _ZH_REGION_TAGS[tag]
        return "zh"
    return primary


def get_profile(code: str | None) -> LanguageProfile:
    """Profile for a language code (BCP-47, ISO 639, ``en_US``...); ``other`` fallback."""
    normalized = normalize_language_code(code)
    if not normalized:
        return REGISTRY[_FALLBACK_CODE]
    return REGISTRY.get(normalized, REGISTRY[_FALLBACK_CODE])


def ratio_bounds_registry() -> dict[
    tuple[str, str], dict[str, tuple[float, float]]
]:
    """Calibrated ratio bounds, built from the **target** profiles.

    Each target profile carries its bounds per normalized source code
    (`QaProfile.ratio.bounds_by_source`); this function exposes the registry
    `(source, target) -> {type: bounds}` consumed by `check_ratio`, without a
    pair constant in the generic code. A profile without bounds
    contributes nothing (script family fallback).
    """
    registry: dict[tuple[str, str], dict[str, tuple[float, float]]] = {}
    for target in REGISTRY.values():
        for source, bounds in target.qa.ratio.bounds_by_source.items():
            registry[(source, target.code)] = bounds
    return registry


def fallback_language_codes(**languages: str | None) -> dict[str, str]:
    """Languages resolved to the ``other`` fallback profile (D-Q9: visible degradation).

    Each named argument (``source="ko"``, ``target="pt"``) is normalized then
    compared to the registry: a code absent from the registry serves the ``other``
    profile (identity typography, no T-V rule, no word boundary). The
    degradation is no longer silent: the job summary carries the result.
    Returns ``{role: normalized code}`` -- empty dictionary = no active
    fallback. An unreadable code (``None``) is not reported: it is a missing
    datum (sheet at import), not a profile fallback.
    """
    fallbacks: dict[str, str] = {}
    for role, code in languages.items():
        normalized = normalize_language_code(code)
        if normalized and normalized not in REGISTRY:
            fallbacks[role] = normalized
    return fallbacks


def pseudonyms_for(code: str | None) -> tuple[str, ...]:
    """Substitution pseudonyms for a profile; neutral fallback if not listed."""
    profile = get_profile(code)
    return profile.pseudonyms or _GENERIC_PSEUDONYMS


# ---------------------------------------------------------------------------
# Spelling variants and alias index (D-2: rules per script).
# ---------------------------------------------------------------------------

# Script data (not a language rule): Unicode character class
# per declared family. The bible quality audit uses it to verify
# that a target form does not borrow a script other than those expected by the
# target language profile (see `LanguageProfile.expected_scripts`). An unknown
# family is never invented: the profile declares it or the check abstains.
SCRIPT_CHAR_CLASSES: dict[str, str] = {
    "latin": "A-Za-z\u00c0-\u024f\u1e00-\u1eff",
    "han": "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff",
    "kana": "\u3040-\u30ff",
    "hangul": "\u1100-\u11ff\u3130-\u318f\uac00-\ud7af",
    "cyrillic": "\u0400-\u04ff",
    "arabic": "\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff",
    "devanagari": "\u0900-\u097f",
}

# **Spaceless** scripts (han + kana): words stick together there, matching
# stays a substring there and the compaction key erases spaces there
# ("林 黛 玉" == "林黛玉"). Spaced scripts (Latin, Cyrillic, Greek,
# hangul, Arabic, Hebrew...) keep word boundaries, apostrophes and internal
# spaces: "Ma Ry" != "Mary", "Han" != "Hannah", "l'Ordre" != "lOrdre".
_SPACELESS_SCRIPT_RE = re.compile(
    r"[\u3005\u3007\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]"
)
#: Word boundary: letter/digit (Unicode) or word joiner mark.
_WORD_EDGE_RE = re.compile(r"\w", re.UNICODE)


def form_uses_spaces(form: str) -> bool:
    """True if the form belongs to a spaced script (Latin, Cyrillic...)."""
    return _SPACELESS_SCRIPT_RE.search(form) is None


def compact_form_key(form: str) -> str:
    """Spelling variant key (D-2), language-neutral.

    Case-insensitive everywhere; curly/straight apostrophes
    normalized. **Spaced** scripts (Latin...): internal spaces and
    apostrophes **kept** ("Ma Ry" != "Mary") -- only runs
    of spaces are tightened. Spaceless scripts (han, kana): spaces and
    apostrophes removed ("林 黛 玉" == "林黛玉").
    """
    normalized = form.replace("\u2019", "'").replace("\u02bc", "'")
    if form_uses_spaces(normalized):
        return re.sub(r"\s+", " ", normalized).casefold().strip()
    return re.sub(r"[\s']+", "", normalized).casefold()


def alias_match_word_bounded(form: str, *, word_boundaries: bool | None = None) -> bool:
    """Does an alias match of this form require word boundaries?

    `word_boundaries` carries the **source profile** rule
    (`TermRules.word_boundaries`); without a profile (fallback), the decision is made
    by the form script: spaced-script forms are bounded, spaceless-script
    forms remain substrings.
    """
    if word_boundaries is not None:
        return word_boundaries
    return form_uses_spaces(form)


def alias_form_word_bounded(text: str, form: str, start: int) -> bool:
    """True if the occurrence `text[start:start+len(form)]` respects the boundaries.

    The immediate neighbor must not be a word character (`\\w` Unicode):
    "Han" in "Hannah" is refused, "Han" in "Han Solo" accepted.
    """
    end = start + len(form)
    if start > 0 and _WORD_EDGE_RE.match(text[start - 1]):
        return False
    return not (end < len(text) and _WORD_EDGE_RE.match(text[end]))


def alias_form_word_bounded_anywhere(text: str, form: str) -> bool:
    """True if **one** occurrence of `form` in `text` respects the boundaries.

    The first occurrence may be drowned in a longer word
    ("han" in "hannah han"): only the existence of a whole occurrence
    counts for the merge candidacy (D-2) -- otherwise the pair disappears
    silently, without even joining the remainder.
    """
    start = text.find(form)
    while start >= 0:
        if alias_form_word_bounded(text, form, start):
            return True
        start = text.find(form, start + 1)
    return False


# ---------------------------------------------------------------------------
# Source language detection (by script, robust, dependency-free).
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_LATIN_RE = re.compile(r"[A-Za-z]")
# Strong French markers (diacritics + invariant words) to decide Latin.
_FR_MARKERS_RE = re.compile(r"[àâéèêëîïôûç]|(?:\ble\b|\bla\b|\bdes\b|\bune\b|\best\b|\bet\b)", re.IGNORECASE)


def script_counts(text: str) -> dict[str, int]:
    """Number of characters per script on a sample (50k).

    Serves as a guard for a language declaration: a declared language
    contradicted by the text evidence (e.g. EPUB declared ``en`` but 99% hanzi,
    or conversely a single residual hanzi in a Latin text) falls back on
    script detection.

    The dictionary keeps its historical keys (``latin``, ``cjk``, ``kana``,
    ``cyrillique``, ``arabe``): the ingestion codecs depend on them. The hangul
    and devanagari scripts are counted by ``_script_family_counts`` for
    source detection, without widening this view consumed elsewhere.
    """
    sample = text[:50_000]
    return {
        "latin": len(_LATIN_RE.findall(sample)),
        "cjk": len(_CJK_RE.findall(sample)),
        "kana": len(_KANA_RE.findall(sample)),
        "cyrillique": len(_CYRILLIC_RE.findall(sample)),
        "arabe": len(_ARABIC_RE.findall(sample)),
    }


def _script_family_counts(text: str) -> dict[str, int]:
    """Extended counting for source detection (hangul, devanagari included)."""
    sample = text[:50_000]
    counts = script_counts(sample)
    counts["hangul"] = len(_HANGUL_RE.findall(sample))
    counts["devanagari"] = len(_DEVANAGARI_RE.findall(sample))
    return counts


def detect_source_language(text: str) -> str:
    """Source language detection by script (robust, dependency-free).

    - kana present -> ``ja`` (Japanese always contains kana, Chinese
      never; tested before the CJK branch because Japanese also uses kanji);
    - otherwise the **dominant** script decides: CJK -> ``zh-s``/``zh-t`` sub-detection;
      hangul -> ``ko``; Cyrillic -> ``ru``; Arabic -> ``ar``; Devanagari -> ``hi``;
      Latin -> ``fr`` if French markers, otherwise ``en``; unknown or empty script
      -> ``other``.

    The **dominant** script, never the first found: an isolated hanzi (gloss, name,
    glyph quoted in the narrative) in a massively Latin text does not make a
    Chinese work. Measured (21/10): a single hanzi for 39 687 Latin letters
    classified an English EPUB as ``zh-s``, which destroyed the chapter
    splitting (wrong profile -> 0 chapters). In case of a count tie, the
    non-Latin script wins (Latin carries credits, metadata and glosses
    even in a Chinese work).

    Degenerate case: a 100% kanji Japanese fragment (short title, no kana) is
    classified ``zh-s``/``zh-t`` -- acceptable false positive, lifted as soon as a kana appears.
    """
    sample = text[:50_000]
    if _KANA_RE.search(sample):
        return "ja"
    counts = _script_family_counts(sample)
    dominant = max(
        ("cjk", "hangul", "cyrillique", "arabe", "devanagari", "latin"),
        key=lambda k: counts[k],
    )
    if counts[dominant] == 0:
        return _FALLBACK_CODE
    if dominant == "cjk":
        return detect_zh_variant(sample)
    if dominant == "hangul":
        return "ko"
    if dominant == "cyrillique":
        return "ru"
    if dominant == "arabe":
        return "ar"
    if dominant == "devanagari":
        return "hi"
    if dominant == "latin":
        return "fr" if _FR_MARKERS_RE.search(sample) else "en"
    return _FALLBACK_CODE

    if dominant == "cjk":
        return detect_zh_variant(sample)
    if dominant == "latin":
        return "fr" if _FR_MARKERS_RE.search(sample) else "en"
    return _FALLBACK_CODE


#: Sentence-end separators for deterministic summary truncation --
#: sentence-ending punctuation per script (Latin + CJK).
_SENTENCE_ENDS: tuple[str, ...] = (". ", ".\n", "。", "！", "？", " !", " ?", "…")


def truncate_head(text: str, limit: int, *, min_chars: int = 0) -> tuple[str, int]:
    """Truncates **from the head** (D-7): the end is kept, the beginning yields.

    Never the end of an arc: the summary tail -- which leads to the next
    entry point -- is kept as is; it is the distant context that yields. The
    head is realigned **after** the first sentence end of the truncated
    window (never a cut word), failing that on the first space. Returns
    `(kept text, removed characters)` -- the degradation is never
    silent (A-8).

    `min_chars` bounds the floor: when realigning on a sentence end
    would leave less than this minimum, a hard tail of `min_chars` characters
    is kept (explicit fallback, never an emptied summary). The floor is
    bounded by `limit`; it applies only in case of actual truncation.

    Shared by the stable prefix truncation (`context.assembler`) and the
    fallback bound of folds (`prepass.summaries.bound_summary`): a single
    implementation, never two that would diverge.
    """
    if limit < 1:
        raise ValueError(f"limite de troncature invalide : {limit}")
    if min_chars < 0:
        raise ValueError(f"plancher de troncature invalide : {min_chars}")
    min_chars = min(min_chars, limit)
    if len(text) <= limit:
        return text, 0
    cut = text[-limit:]
    starts = [
        index + len(sep.rstrip())
        for sep in _SENTENCE_ENDS
        if (index := cut.find(sep)) >= 0
    ]
    if starts:
        kept = cut[min(starts) :].strip()
    else:
        space = cut.find(" ")
        kept = (cut[space + 1 :] if space >= 0 else cut).strip()
    kept = kept or cut.strip()
    if len(kept) < min_chars:
        tail = cut[-min_chars:]
        trimmed = tail.strip()
        kept = trimmed if len(trimmed) >= min_chars else tail
    return kept, len(text) - len(kept)
