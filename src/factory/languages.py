"""Registre de profils de langue : la généralisation multilingue passe par ici.

Un ``LanguageProfile`` regroupe, pour un code BCP-47 donné, les règles linguistiques
dont dépend le pipeline : normalisation, découpage en chapitres, nettoyage,
segmentation, frontières d'arc, nomenclature, typographie, contrôle de résiduel et
vouvoiement. Les modules d'ingestion / QA / export consultent le profil au lieu de
constantes durcies (invariants 1 et 7 préservés : déterminisme et idempotence).

Les profils ``zh-s`` / ``zh-t`` reproduisent exactement le comportement historique
zh→fr ; le profil ``fr`` reste la référence figée (non-régression octet pour
octet). Le jeu prioritaire multilingue (``en``, ``es``, ``de``, ``it``, ``pt``,
``ru``, ``ja``, ``ko``, ``zh-t``, ``ar``, ``hi``) porte des profils déterministes
complets (script, sens d'écriture, chapitrage, typographie, pourcentage,
groupement des nombres). Chaque profil déclare un ``status`` explicite
(``implemented`` ou ``identity``) et sa raison ; ``other`` est l'identité
déclarée, jamais un silence.

Aucune dépendance lourde n'est importée ici (``opencc`` / ``pypinyin`` sont chargés
à la demande par les modules qui en ont besoin), de sorte qu'un environnement sans
ces dépendances puisse traiter d'autres paires de langues.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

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

# Titres de chapitre chinois : 第N章/节/回 (numéros arabes — y compris pleine
# largeur ０-９ — ou chinois). Groupe 1 = numéro, groupe 2 = titre optionnel.
# - `卷` (volume) n'est PAS une unité de chapitre : les en-têtes de volume
#   relèvent de la couche `volume_rules` (frontière d'arc, jamais de numéro) ;
# - `回` est refusé devant `合` (回合 = manche/round, pas un chapitre) ;
# - séparateur optionnel entre numéro et titre (« 第1章-归来 », « 第3章：归来 »).
_ZH_CHAPTER_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*"
    r"(?:[章节]|回(?!合))\s*[.:：、—–\-]*\s*(.*?)\s*$"
)

# Titres de chapitre japonais : 第N話/章/回 (numéros arabes ou kanji, web-novels
# type Syosetu/Kakuyomu). Même convention de groupes que le pattern chinois.
_JA_CHAPTER_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*"
    r"(?:[話章]|回(?!合))\s*[.:：、—–\-]*\s*(.*?)\s*$"
)

# En-têtes de volume (couche `volume_rules`) : frontière d'arc, jamais un chapitre
# numéroté. Les notes type « 第四卷预告： » matchent aussi — sans conséquence : le
# marqueur en attente est remplacé par le suivant avant le prochain chapitre.
_ZH_VOLUME_RULE_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*卷\s*(.*?)\s*$"
)
_JA_VOLUME_RULE_RE = re.compile(
    r"^\s*第\s*([0-9０-９一二三四五六七八九十百千零两〇]+)\s*巻\s*(.*?)\s*$"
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

# Paratexte de traducteur/éditeur (E-5b) : crédits ancrés en début de ligne,
# ligne courte (garde de longueur dans `ingestion/cleaner.py`). Deux formes :
# le nom de rôle exige les deux-points (« Editor: … » — jamais « The editor
# looked up. »), les formes « …ed by » n'en ont pas (« Translated by … »).
# Chaque profil porte SES mots-clés : jamais un mot-clé d'une langue dans le
# chemin par défaut de `other` (le repli structurel y fait le travail).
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

# Notes d'auteur/traducteur par profil source (E-5) : ancrées en début de ligne
# comme le marqueur chinois, et terminées par deux-points ou fin de ligne —
# jamais « Author's note was harsh. » (phrase du récit). Le bloc est consommé
# jusqu'à la ligne vide suivante (`ingestion/cleaner.py`, régime `author_note`).
# Pas de mot-clé dans `other` (n'élargir aucun profil sans mesure).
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

# Segmentation : patterns système / poésie (typage de segment).
# w002 (point 4) : les messages système web-novel vont au-delà de `系统`/`叮` —
# crochets pleine largeur, « 任务 », « 恭喜 », gains de récompense. Les motifs
# restent ancrés sur des formules de jeu, jamais sur des mots narratifs isolés.
_ZH_SYSTEM_RE = re.compile(
    r"系统|【.*?】|叮[！!，,：:]|任务(?:完成|失败|发布|提示)|恭喜宿主"
)
_ZH_POEM_HINT_RE = re.compile(r"吟|诗|词牌|歌行|赋")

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
# Les possessifs « ton/ta/tes » sont écartés du marqueur automatique : sans
# attribution grammaticale, ils produisent trop de faux positifs (« un ton »).
_FR_TU_RE = re.compile(r"\b(?:tu|te|toi|t'\w+)\b", re.IGNORECASE)
_FR_VOUS_RE = re.compile(r"\b(vous|votre|vos|vôtre)\b", re.IGNORECASE)
# C-4 : marqueurs d'accord de genre français — pronoms sujets et participes au
# verbe être (« est tombé » / « est tombée »). Heuristique volontairement
# étroite : le contrôle d'accord ne signale qu'une contradiction franche, les
# déterminants et adjectifs (accord avec le nom, pas avec la personne) sont
# exclus du signal. À calibrer sur le banc contrastif V-15.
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
#: Pronoms **sujets** français, par genre : seuls ceux-là attribuent un accord au
#: sujet de la phrase. « le/la/lui » (objets) sont volontairement exclus — ils
#: n'attribuent pas le participe au sujet et produiraient des faux positifs.
_FR_GENDER_SUBJECT_PRONOUNS: dict[str, tuple[str, ...]] = {
    "masculine": ("il", "ils"),
    "feminine": ("elle", "elles"),
}
#: Groupe nominal « déterminant + nom » : détecte un **autre** référent auquel un
#: marqueur d'accord peut se rattacher (« La salle était éclairée »). Le contrôle
#: n'exclut que ce qu'il peut attribuer à un nom distinct de l'entité ; sans
#: candidat, il reste conservateur (attribue à l'entité du segment).
_FR_GENDER_NOUN_PHRASE_RE = re.compile(
    r"\b(?:"
    r"(?:le|la|les|un|une|des|du|de la|ce|cet|cette|ces|"
    r"mon|ma|mes|ton|ta|tes|son|sa|ses|notre|nos|votre|vos|leur|leurs)\s+"
    r"|(?:l|d)['’]"
    r")[A-Za-zÀ-ÖØ-öø-ÿ'’\-]+\b",
    re.IGNORECASE,
)
#: Tournures impersonnelles où « il » ne désigne aucune personne : jamais un
#: marqueur de genre attribué à l'entité du segment.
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
#: Introducteurs non sujet du français : une entité qui les suit est un complément
#: (agent, possesseur), jamais le sujet auquel un pronom sujet se rattache
#: (« après modification par Li Yao, elle ... » : « elle » ne reprend pas Li Yao).
_FR_NON_SUBJECT_INTRODUCERS: tuple[str, ...] = (
    "de", "du", "des", "d'", "par", "pour", "à", "au", "aux", "avec",
    "chez", "selon", "malgré", "sans", "vers", "envers", "contre",
)
#: Réécritures de radical au pluriel du français, par composant d'une forme
#: composée (« cristal-cerveau » -> « cristaux-cerveaux »).
_FR_TERM_PLURAL_ALTERNATIONS: tuple[tuple[str, str], ...] = (
    ("al", "aux"),
    ("eau", "eaux"),
)
#: Contractions d'article définie admises en tête d'un terme cible (« le Vieux »
#: reconnu dans « du Vieux » / « au Vieux », « les Anciens » dans « des Anciens »).
_FR_ARTICLE_CONTRACTIONS: tuple[tuple[str, str], ...] = (
    ("le", "du"),
    ("le", "au"),
    ("les", "des"),
    ("les", "aux"),
    ("la", "de la"),
    ("la", "à la"),
)

#: Mots-outils / noms de classe non distinctifs pour le contrôle `names` : un
#: nom composé « Secte Qingyun » reste vérifié sur « Qingyun », pas sur le nom
#: commun. Un profil sans liste garde le repli générique (jetons longs).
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

#: Marqueurs d'approximation/idiome **sources** : un numéral qui les jouxte ne
#: porte pas une quantité exacte (十几 ≈ « une dizaine », 三百多 ≈ « plus de
#: trois cents », 约三百 ≈ « environ trois cents », 九十年代 ≈ « les années 90 »).
#: Les ordinaux (第…) ne sont **pas** ignorés : la cible les rend par des mots
#: ordinaux déclarés dans son lexique (`_FR_NUMBER_WORDS`), ce qui évite le faux
#: positif « la vingtième année » sans perdre les numéros de chapitre.
#: Data du profil `zh` ; jamais une liste dans le contrôle générique.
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
    # Idiomes approximatifs (w005) : `万儿八千` / `千儿八百` (et traditionnels
    # `萬兒八千` / `千兒八百`) signifient « huit ou dix mille » / « quelques
    # centaines », pas une valeur exacte. Sans ces marqueurs, `八千` était lu
    # comme 8000 exact et une traduction légitime par ellipse (« huit ou dix
    # mille ») était signalée « 8000 absent ». Liste fermée et datée : seules
    # les formes en `儿`/`兒` porteuses d'approximation sont neutralisées.
    "万儿",
    "萬兒",
    "千儿",
    "千兒",
)
#: Unités de mesure chinoises convertibles : facteur vers l'unité canonique
#: (ici le kilomètre pour 里). Le contrôle accepte la valeur **brute** ou la
#: valeur **convertie** — une traduction « 1 500 km » satisfait « 三千里 ».
_ZH_NUMBER_UNIT_FACTORS: dict[str, float] = {
    "里": 0.5,
}

#: Suffixes qui, collés à un nombre, en font un **identifiant** (millésime,
#: modèle, version) et non une quantité : « 11款 » est un modèle de l'année, pas
#: onze unités. Liste **fermée et datée** (07/12/2026, constat w003), portée par
#: les profils sources chinois ; le contrôle QA reste générique et lit la donnée
#: du profil. Compromis assumé : une quantité réelle suivie de l'un de ces
#: suffixes (« 11款 » = onze variétés) n'est plus exigée en cible (contrôle
#: `warning` seulement).
_ZH_NUMBER_IDENTIFIER_SUFFIXES: frozenset[str] = frozenset({"款"})

#: Grammaire des numéraux **idéographiques** (scripts han/kana) : données de
#: script portées par les profils `zh-s`, `zh-t` et `ja`, jamais par le contrôle
#: générique. Seuls les nombres **structurés** (portant une unité 十/百/千/万)
#: sont lus : un chiffre han nu (一, 三, 五…) est grammatical en prose
#: (« 一个人 », « 第一 ») et ne porte pas de signal exploitable.
_IDEOGRAPHIC_NUMERAL_DIGITS: frozenset[str] = frozenset("零〇一二三四五六七八九两")
_IDEOGRAPHIC_NUMERAL_UNITS: frozenset[str] = frozenset("十百千万")
#: Composés figés où le numéral est lexicalisé (adverbe, idiomatique — jamais
#: une quantité) : « 十分 » (très), « 千万 » (impératif), « 万千 » (myriade —
#: 感慨万千), « 万岁 » (vive). La liste reste fermée et datée.
_IDEOGRAPHIC_NUMERAL_STOPLIST: frozenset[str] = frozenset(
    {"十分", "千万", "万分", "万一", "百般", "千金", "万千", "万岁", "千岁"}
)

#: Suffixes nominaux CJK qui, colles a un alias, forment un **autre mot** :
#: « 小黑 » (surnom) n'est pas une mention autonome dans « 小黑点 ». Liste
#: **fermee et datee** (07/12/2026, constat w002), portee par les profils
#: **source** qui l'utilisent ; le controle QA reste generique et lit la donnee
#: du profil. Compromis assume : un alias suivi d'un de ces caracteres comme
#: **continuation grammaticale autonome** (« 李耀事件 ») devient un faux negatif
#: (controle `warning` seulement) ; en contrepartie, les composes nominaux
#: (« 小黑点 », « 垃圾处理场 ») ne sont plus lus comme des mentions du nom.
_CJK_ALIAS_COMPOUND_SUFFIXES: frozenset[str] = frozenset(
    {
        "点", "子", "儿", "们", "者",
        "处", "场", "部", "局", "所",
        "员", "物", "事", "件", "品", "类", "型",
    }
)

#: Bornes de ratio calibrées du couple de référence `zh→fr` (J2-bis, 30/10),
#: portées par le profil **cible** `fr` (section QA), plus par le code générique.
#: Les entrées `poem`/`author_note` sont **conservées pour l'historique du
#: registre** mais ne sont pas appliquées : `QaRatioRules.uncalibrated_types` les
#: neutralise (échantillon insuffisant, jamais une borne inventée).
_ZH_FR_RATIO_BOUNDS: dict[str, tuple[float, float]] = {
    "dialogue": (0.9, 6.2),
    "narration": (1.58, 6.53),
    "poem": (0.3, 5.0),
    "system": (0.4, 4.0),
    "author_note": (0.0, 10.0),
}

# Pseudonymes de substitution (sondes de contamination) : listes stables par
# langue, indexées par ordre d'entité trié (déterminisme, invariant 1).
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
# Repli neutre (profils sans liste) : jetons ASCII stricts.
_GENERIC_PSEUDONYMS: tuple[str, ...] = tuple(f"N{i:02d}" for i in range(1, 23))

# Titres de chapitre latins (profils fr/en) : mot-clé (sensible à la casse pour
# le mot, insensible via groupe inline), numéro arabe — y compris pleine
# largeur — ou romain MAJUSCULE (borné par \b pour éviter « Chapter MIXED »),
# titre optionnel. Décorations (#, *, …) et séparateurs tolérés.
_LATIN_CHAPTER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^\s*(?:[\#*>~=_-]\s*)*"
        r"(?i:Chapter|Chapitre|Cap[ií]tolo|Cap[ií]tulo|Kapitel)"
        r"\s+([0-9０-９]+|[IVXLCDM]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
    ),
)

# En-têtes de volume latins (couche `volume_rules`) : Partie/Livre/Tome (fr),
# Part/Book/Volume (en) — frontière d'arc, jamais un chapitre numéroté.
_LATIN_VOLUME_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^\s*(?:[\#*>~=_-]\s*)*"
        r"(?i:Partie|Livre|Tome|Part|Book|Volume)"
        r"\s+([0-9０-９]+|[IVXLCDM]+)\b\s*[.:—–\-]?\s*(.*?)\s*$"
    ),
)

# Titres non numérotés connus par profil (front_rules) : reconnus par
# l'heuristique de repli du parser comme titres de chapitre à index séquentiel.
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

# --- E-6 : profils déclaratifs de/es/it/pt/ru/ko ------------------------------
# Chapitrage : les langues latines partagent `_LATIN_CHAPTER_RES` (Kapitel,
# Capítulo, Capitolo y sont déjà) ; le russe et le coréen ont leurs marqueurs.
# Le numéro reste arabe (romain accepté pour les latins via `_latin_to_int`) :
# jamais de numéral écrit à reconnaître sans mesure.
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

# --- Profils arabes et hindi (jeu prioritaire multilingue) --------------------
# Chapitrage : numéros arabes/arabes-indiens et latins/devanagari. Les chiffres
# Unicode décimaux sont acceptés par `_latin_to_int` (`str.isdigit` + `int`).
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

# Script résiduel arabe / devanagari (source `ar` / `hi`) : même régime que les
# autres profils non latins — caractères du script source restés dans la cible.
_AR_RESIDUAL_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff]")
_HI_RESIDUAL_RE = re.compile(r"[\u0900-\u097f]")

# Vouvoiement T-V (E-6) par profil cible. Règles de sélectivité :
# - les possessifs homographes sont écartés (es : « tu casa » ≠ « tú ») ;
# - les formes allemandes de politesse restent capitalisées (Sie/Ihr),
#   insensibles à la casse seulement pour les formes informelles ;
# - le coréen marque la politesse par les désinences (pas de pronom T-V) :
#   sans frontières de mots (particules attachées), jetons distinctifs.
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

# Script résiduel cyrillique (source `ru`) et hangul (source `ko`) : même régime
# que les profils CJK — caractères du script source restés dans la cible.
_RU_RESIDUAL_RE = re.compile(r"[\u0400-\u04ff]")
_KO_RESIDUAL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


_CN_ZERO_CHARS = frozenset("零〇")

# Tables « nombre en lettres » (B-9, pré-enregistrées 30/10) : mots simples et
# locutions composées figées du français/de l'anglais. Les valeurs ≥ 100
# (`cent`, `mille`, `hundred`, `thousand`) servent de multiplicateurs ; les
# chaînes adjacentes se composent dans ``check_numbers`` (« trois cents » = 3
# × 100, « quatre cent vingt » = 4 × 100 + 20, « vingt-trois » = 20 + 3).
_FR_NUMBER_WORDS: dict[str, int] = {
    "zéro": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4,
    "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
    "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15,
    "seize": 16, "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50,
    "soixante": 60, "soixante-dix": 70, "quatre-vingts": 80,
    "quatre-vingt": 80, "quatre-vingt-dix": 90,
    "cent": 100, "cents": 100, "mille": 1000,
    # Ordinaux (années, rangs) : une cible peut rendre « 第20年 » par « la
    # vingtième année » — même valeur, pas de faux positif.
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
    # Ordinaux (années, rangs) : « the twentieth year » satisfait 20.
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
    "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19, "twentieth": 20, "thirtieth": 30, "fortieth": 40,
    "fiftieth": 50, "sixtieth": 60, "seventieth": 70, "eightieth": 80,
    "ninetieth": 90, "hundredth": 100, "thousandth": 1000,
}


def chinese_to_int(value: str) -> int | None:
    """Convertit un numéro de chapitre arabe ou chinois en entier (None si illisible).

    Formes complètes **et** raccourcies courantes : la dernière unité peut être
    élidée (一百三 = 130, 二万三 = 23000, 二百三万 = 2 300 000) ; un 零 explicite
    force la position des unités (一千零五 = 1005).
    """
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    total = 0
    current = 0
    last_unit = 0  # dernière unité traitée : échelle de la position suivante
    zero_seen = False  # 零 explicite : le chiffre qui suit est aux unités

    def pending() -> int:
        # Chiffre sans unité explicite : la dernière unité est sous-entendue
        # (facteur last_unit // 10), sauf après 零 ou sans unité précédente.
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
            # Unité supérieure : tout l'accumulé est multiplié (二十三万 = 230000) ;
            # « 万 » seul vaut 10000.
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
                amount = 1  # « 十 » seul = 10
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
    """Numéro romain canonique (majuscules) → entier ; None sinon.

    La forme doit être canonique (``MIX`` = 1009 accepté, ``VX`` ou ``IIII``
    refusés) : une simple somme de valeurs accepterait n'importe quel
    assemblage de lettres I/V/X/L/C/D/M.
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
    """Numéro arabe (y compris pleine largeur) ou romain majuscule → entier."""
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    return roman_to_int(value)


def parse_chapter_number(value: str) -> int | None:
    """Numéro de chapitre quel que soit le script : arabe, romain, chinois/kanji.

    Utilisé par la règle de titre fournie par l'utilisateur (``--chapter-regex``)
    et par l'heuristique de repli, qui ne savent pas de quel profil relève le
    numéro capturé.
    """
    latin = _latin_to_int(value)
    return latin if latin is not None else chinese_to_int(value)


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


class ProfileStatus(StrEnum):
    """Statut explicite d'un profil de langue (jamais implicite).

    ``implemented`` : le profil porte des règles déterministes propres (script,
    typographie, chapitrage, QA). ``identity`` : le profil est un repli déclaré
    — aucune transformation n'est appliquée, la raison est portée par
    ``LanguageProfile.status_reason``. Ce statut rend la dégradation visible
    (D-Q9) et évite de confondre « identité par choix » et « profil manquant ».
    """

    IMPLEMENTED = "implemented"
    IDENTITY = "identity"


DIRECTION_LTR = "ltr"
DIRECTION_RTL = "rtl"


@dataclass(frozen=True)
class ChapterRule:
    """Pattern de titre de chapitre : groupe 1 = numéro, groupe 2 = titre optionnel."""

    pattern: re.Pattern[str]
    parse_number: Callable[[str], int | None]


@dataclass(frozen=True)
class CleanerRules:
    """Patterns de nettoyage (pubs / filigranes / notes d'auteur / crédits). Les
    URLs sont retirées quel que soit le profil (règle universelle).

    ``credit`` (E-5b) : paratexte de traducteur/éditeur, ancré en début de
    ligne — **uniquement** sur les profils portant les mots-clés (`en`, `fr`) ;
    jamais de mot-clé d'une langue dans le chemin par défaut de `other` (y
    compris via `detect_source_language`, qui résout latin → `en`/`fr`).
    """

    ad_line: re.Pattern[str] | None = None
    watermark: re.Pattern[str] | None = None
    author_note: re.Pattern[str] | None = None
    credit: re.Pattern[str] | None = None


@dataclass(frozen=True)
class SegmentRules:
    """Patterns de typage de segment (système / poésie). Défaut : narration/dialogue.

    Le profil porte **toute** l'heuristique de typage (F-9, T9) : motifs
    `system`/`poem_hint` propres au script et longueur maximale d'une ligne de
    poésie (`poem_max_chars`, 20 par défaut — un vers court, jamais un
    paragraphe qui contient un mot poétique). Un profil sans règle ne type que
    le dialogue (guillemets) et la narration.
    """

    system: re.Pattern[str] | None = None
    poem_hint: re.Pattern[str] | None = None
    poem_max_chars: int = 20


@dataclass(frozen=True)
class PolitenessRules:
    """Marqueurs de vouvoiement par forme (profil de langue cible, ex. fr).

    Les clés de ``markers`` sont les étiquettes T-V canoniques (``tu`` = informel,
    ``vous`` = formel) portées par `ExtractedAddress.form` ; la matrice d'appel
    stocke ces étiquettes, indépendantes de la langue. Un profil sans
    ``politeness`` (ex. en : pas de distinction T-V morphologique) ne rend aucun
    marqueur : l'extraction d'adressage y est ignorée.

    ``forms`` (E-6) : libellés **affichés** par rôle dans les prompts
    (de : ``du`` / ``Sie``) — défaut : les clés elles-mêmes (fr inchangé).
    """

    markers: dict[str, re.Pattern[str]] = field(default_factory=dict)
    forms: dict[str, str] = field(default_factory=dict)

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(self.markers)


@dataclass(frozen=True)
class GenderRules:
    """Marqueurs de genre du profil **cible** (C-3 rendu, C-4 QA d'accord).

    Les clés sont les étiquettes canoniques de genre de l'extraction
    (`masculine`, `feminine`, `neuter`, `plural`) — jamais de devinette sur la
    valeur. ``pronouns`` : pronoms attendus par genre, rendus dans le prompt
    (C-3 « pronoms attendus ») ; ``markers`` : marqueurs d'accord (pronoms
    sujet, participes au verbe être) alimentant le contrôle d'accord
    `check_gender_agreement` (C-4) — qui ne signale qu'une contradiction
    franche (marqueurs du genre opposé présents **et** aucun marqueur du genre
    attendu). Un dictionnaire ``markers`` vide rend le contrôle inerte : les
    autres cibles attendent leur calibrage (V-15), pas une approximation.

    Attribution (contrat QA, C-4) : ``subject_pronouns`` et ``noun_phrase``
    permettent au contrôle générique de rattacher un marqueur à son sujet. Un
    marqueur du genre opposé qui se rattache à **un autre nom** (groupe nominal
    distinct de l'entité) est exclu ; ``exclusions`` couvre les tournures
    impersonnelles (« il était une fois »). Ces données sont propres au profil
    (le français les porte) — aucun motif de langue n'est codé dans le contrôle.
    """

    pronouns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    markers: dict[str, re.Pattern[str]] = field(default_factory=dict)
    #: Pronoms **sujets** par genre, pour attribuer un accord au sujet.
    subject_pronouns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Groupe nominal (déterminant + nom) : candidat « autre référent ».
    noun_phrase: re.Pattern[str] | None = None
    #: Introducteurs non sujet (prépositions, possessifs) : une entité citée
    #: derrière eux (« par Li Yao », « de Li Yao ») n'est pas le sujet de la
    #: phrase et ne peut pas être l'antécédent d'un pronom sujet.
    non_subject_introducers: tuple[str, ...] = ()
    #: Tournures où le marqueur n'est jamais attribué à l'entité (impersonnel).
    exclusions: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True)
class NameQaRules:
    """Contrat du contrôle `names` (profil de langue **cible**).

    Le contrôle vérifie qu'une entité détectée dans le source laisse une trace
    dans la traduction. La correspondance reste générique : forme décidée
    complète, puis **jetons distinctifs** (mots pleins de la forme cible, hors
    ``stopwords`` et au-delà de ``min_distinctive_len``) — une forme courte
    (« Daiyu ») ou un pluriel déclaré par `TermRules.inflections` suffit alors.
    ``synonyms`` déclare les variantes lexicales admises par la langue cible
    (clé = forme décidée, valeur = variantes). Un profil sans liste (langue
    inconnue) garde le repli générique : jetons alphabétiques longs, sans
    synonymes — jamais de règle de langue inventée.
    """

    stopwords: frozenset[str] = frozenset()
    min_distinctive_len: int = 4
    synonyms: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class NumberQaRules:
    """Contrat du contrôle `numbers` (profil source **et** cible).

    L'extraction générique compare des **valeurs numériques** (décimales,
    chiffres Unicode, groupements du profil). Les règles d'extraction
    (approximations, unités, grammaire idéographique) sont lues sur le profil
    **source** ; le lexique des mots et la sévérité sur le profil **cible**. Les
    nombres en toutes lettres ne sont lus que si le profil cible fournit un
    lexique (``words`` ou ``LanguageProfile.number_words``) ; sans lexique, ils
    sont **ignorés** (jamais de faux positif sur une langue non outillée).

    - ``skippable_markers`` : marqueurs d'approximation/idiome du **source**
      (十几, 约三百, 九十年代) — le numéral n'est pas une quantité exacte ;
    - ``identifier_suffixes`` : suffixes qui, collés à un nombre, en font un
      identifiant (millésime/modèle : ``11款``) — jamais une quantité ;
    - ``unit_factors`` : unités sources convertibles (facteur vers l'unité
      canonique) — la valeur brute **ou** convertie satisfait le contrôle ;
    - ``blocking`` : défaut **faux** (warning). Un profil n'active le blocage
      que par choix explicite et mesuré ;
    - ``ideographic_digits`` / ``ideographic_units`` / ``ideographic_stoplist`` :
      grammaire des numéraux idéographiques (scripts han/kana). Vide = pas de
      lecture de ces numéraux ; aucune donnée de script n'est codée dans le
      contrôle générique.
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
    """Contrat du contrôle `ratio` (profil de langue **cible**).

    ``bounds_by_source`` : bornes mesurées par code source normalisé et par type
    de segment (le couple de référence vit donc dans le profil, pas dans le
    contrôle générique). ``uncalibrated_types`` : types dont les bornes ne sont
    pas mesurées (poésie, note d'auteur) — **neutralisés**, jamais comparés à
    une borne inventée. ``enumeration_separators`` : une énumération compacte
    (liste) n'est pas de la prose et ne porte pas de signal de ratio.
    """

    bounds_by_source: dict[str, dict[str, tuple[float, float]]] = field(
        default_factory=dict
    )
    uncalibrated_types: frozenset[str] = frozenset({"poem", "author_note"})
    enumeration_separators: tuple[str, ...] = ()
    enumeration_min_separators: int = 3


@dataclass(frozen=True)
class QaProfile:
    """Section QA d'un profil de langue (contrat minimal, repli sûr).

    Regroupe les règles **linguistiques** des contrôles déterministes :

    - ``names`` : morphologie/lexique des noms (jetons distinctifs, synonymes) ;
    - ``numbers`` : lexique de nombres, approximations, unités, sévérité ;
    - ``ratio`` : bornes par paire/type, types non calibrés, listes.

    Le genre d'accord reste porté par `LanguageProfile.gender_rules` (même
    section logique). Défaut vide = **repli sûr** : jetons génériques pour les
    noms, nombres en warning et nombres en lettres ignorés, aucune borne de
    paire (famille de scripts seulement), aucun contrôle de genre. Une langue
    sans profil (`other`) ne produit donc jamais de faux positif inventé.
    """

    names: NameQaRules = field(default_factory=NameQaRules)
    numbers: NumberQaRules = field(default_factory=NumberQaRules)
    ratio: RatioQaRules = field(default_factory=RatioQaRules)


@dataclass(frozen=True)
class TranslateRules:
    """Consignes de traduction par sujet, paramétrées par profil cible (F-1).

    Blocs injectés dans `prompts/{version}/translate-constraints.md` — fragment
    partagé par `translate.md` et `repair.md` (R7/F2 : la réparation suit les
    mêmes règles que la passe de traduction) — via les placeholders
    `__…_RULES__` / `__NARRATIVE_TENSE__`, remplis par `translate_rule_blocks`.

    Chaque champ est le bloc rendu tel quel (lignes `# - …`) ; chaîne vide =
    bloc absent (le placeholder est retiré). Les défauts portent les consignes
    **génériques**, valides pour toute cible ; un profil les surcharge par ses
    conventions (le français est le profil de référence).

    Dialogues et genre ne sont pas des champs : ils sont **dérivés** du profil
    (`dialogue_rules_block` ← `TypographyProfile`, `gender_rules_block` ←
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
        "#   textuelle ; si le guide de style fixe voix et temps, ils priment."
    )
    idioms: str = (
        "# - Idiomes et expressions figées : traiter selon l'intention `intent`\n"
        "#   de l'analyse de scène (définition unique dans la consigne « Analyse\n"
        "#   de scène » du prompt). Sans intention marquée : adapter si un\n"
        "#   équivalent existe, gloser sinon. Les expressions figées imposées\n"
        "#   par le guide de style priment."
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
    """Vérification des termes de bible dans le texte cible (profil de langue cible).

    - ``word_boundaries`` : faux pour les cibles CJK (pas de frontières de mots) —
      la correspondance y est une sous-chaîne normalisée ;
    - ``inflections`` : suffixes de flexion tolérés en mode ``inflectable``
      (fr : pluriels ; en : pluriel ; CJK : aucun) ;
    - ``plural_alternations`` : réécritures de radical au pluriel, appliquées
      **par composant** d'une forme cible composée (« cristal-cerveau » ->
      « cristaux-cerveaux ») : couple (terminaison, remplacement), p. ex.
      ``("al", "aux")``, ``("eau", "eaux")`` pour le français ;
    - ``article_contractions`` : contractions d'article définie admises en tête
      de forme cible (« le Vieux » reconnu dans « du Vieux », « au Vieux ») :
      couple (forme en tête, surface contractée) ;
    - ``min_core_len`` : longueur minimale d'un mot pour porter une flexion ou
      servir de noyau de détection d'insertion parasite.
    """

    word_boundaries: bool = True
    inflections: tuple[str, ...] = ()
    plural_alternations: tuple[tuple[str, str], ...] = ()
    article_contractions: tuple[tuple[str, str], ...] = ()
    min_core_len: int = 4
    # Seuil de longueur par script (D-3) : forme courte minimale d'une paire de
    # fusion de variantes. Deux hanzi sont le plus court nom chinois crédible ;
    # deux lettres latines (« Ma ») sont du bruit. Valeurs de départ
    # pré-enregistrées, à calibrer comme les autres seuils (§2.1 du plan).
    variant_min_len: int = 2


@dataclass(frozen=True)
class TypographyProfile:
    """Conventions typographiques déclaratives d'une cible (E-1).

    La clé reste portée par ``LanguageProfile.typography`` pour compatibilité ;
    ce registre séparé rend l'identité explicite et évite un dispatch sur le code
    de langue. Les règles effectives restent des fonctions pures de l'export.

    ``dialogue_quotes`` (B-9) : guillemets acceptés dans une **traduction**
    dont le source portait des guillemets — consultation du profil de la
    **cible** par ``check_dialogue_punctuation``. Historique (pré-B-9) couvert
    par ``none`` : `"` et `«` ; ``fr`` ajoute `”` (les modèles sortent des
    guillemets typographiques que la mise en forme normalisera en `« »`).
    Les profils E-1 portent leur jeu de guillemets ; une cible sans profil de
    typographie enregistré laisse le contrôle inerte.
    """

    code: str
    nbsp_before: tuple[str, ...] = ()
    thin_space_before: tuple[str, ...] = ()
    #: Guillemets acceptable en sortie d'un dialogue source guillemeté (B-9).
    dialogue_quotes: tuple[str, ...] = ()
    title_case: str = "title"  # "title" | "sentence"
    dialogue_style: str = "quotes"  # "quotes" | "dash"
    identity: bool = False
    # --- E-1 : guillemets de sortie (paire de niveau 0, paire imbriquée) et
    # leur espacement interne (fr : U+00A0 / U+202F ; les autres : collés).
    quote_open: str = ""
    quote_close: str = ""
    nested_open: str = ""
    nested_close: str = ""
    quote_space: str = ""
    nested_space: str = ""
    # --- E-2 : tiret de dialogue, décision de profil : « spaced » (espace
    # autour du tiret, fr/ru/de) ou « glued » (raya espagnole, CJK) — le
    # post-traitement convertit les formes (``--``, tiret initial de
    # dialogue) vers la convention de la cible.
    dash_spacing: str = "spaced"  # "spaced" | "glued"
    # --- E-2 : `1,234` conservé hors fr (ambiguïté décimale documentée) ;
    # ordinaux anglais résiduels : fr seul (`1st` → `1er`).
    format_numbers: bool = False
    format_ordinals: bool = False
    # --- Multilingue : format des nombres et des pourcentages (déterministe).
    # ``percent_space`` : espace canonique avant ``%`` — ``None`` = règle
    # inactive (le texte est laissé tel quel, comportement historique `fr`),
    # ``""`` = collé (``50%``), ``" "``/NBSP = espace inséré et normalisé.
    # ``number_thousands_sep`` : séparateur de groupement cible — ``None`` =
    # pas de regroupement générique (le profil peut garder ``format_numbers``
    # pour un comportement historique, comme `fr`). Le regroupement n'agit que
    # sur des nombres non ambigus (au moins deux groupes de trois chiffres,
    # séparateur homogène, aucun séparateur décimal adjacent).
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
    # Arabe : guillemets français (usage éditorial courant), imbrication
    # ``‹ ›``. Le texte arabe n'est jamais réordonné : le sens RTL est porté
    # par ``LanguageProfile.direction`` et le rendu, pas par la typographie.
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
    # Hindi : guillemets courbes anglais (``“ ”``), imbrication ``‘ ’``.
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
    code: str  # BCP-47, ex. "zh-s", "fr", "en"
    name: str  # libellé pour les prompts
    # Famille d'écriture (B-5) : « latin », « han », « japanese » (kanji ou
    # kana), « cyrillic », … ; `None` = script inconnu (profil « other »), le
    # contrôle `target_script` est alors inerte. Vocabulaire : qa.generic.
    script: str | None = None
    # Scripts attendus dans une **forme cible** (données de profil, jamais une
    # règle de langue codée dans l'audit de bible). Vide = contrôle inerte
    # (profil inconnu, aucune attente inventée). Les familles sont les clés de
    # `SCRIPT_CHAR_CLASSES` ; un profil bilingue peut en déclarer plusieurs.
    expected_scripts: tuple[str, ...] = ()
    # Sens d'écriture : ``ltr`` par défaut, ``rtl`` pour l'arabe (et l'hébreu
    # si un profil est ajouté). Métadonnée déclarative : la typographie ne
    # réordonne jamais le texte — le rendu RTL relève du format de sortie.
    direction: str = DIRECTION_LTR
    # Statut explicite (jamais implicite) : ``implemented`` ou ``identity``,
    # avec la raison portée par ``status_reason``.
    status: ProfileStatus = ProfileStatus.IMPLEMENTED
    status_reason: str = "profil déterministe enregistré"
    is_cjk: bool = False  # opencc / pleine largeur / ponctuation CJK
    space_aware: bool = False  # True = langue espacée (préserver les espaces)
    chapter_rules: tuple[ChapterRule, ...] = ()
    # Titres non numérotés connus (prologue, épilogue, postface…) : consommés
    # par l'heuristique de repli du parser, qui leur assigne un index séquentiel.
    front_rules: tuple[re.Pattern[str], ...] = ()
    # En-têtes de volume/section numérotés (第N巻, Partie N…) : couche
    # structurelle, frontière d'arc — jamais un chapitre numéroté. Repli du
    # parser (avant l'heuristique) si aucune ligne de chapitre n'existe.
    volume_rules: tuple[ChapterRule, ...] = ()
    cleaner: CleanerRules | None = None
    segment_rules: SegmentRules | None = None
    nomenclature: str = "identity"  # "pinyin" | "hepburn" | "identity"
    # Clé du registre de typographie (E-1) : fr, en, es, de, it, ru, pt, ja,
    # zh, ko — « none » = identité déclarée (profil `other`).
    typography: str = "none"
    residual_re: re.Pattern[str] | None = None
    politeness: PolitenessRules | None = None
    term_rules: TermRules = field(default_factory=TermRules)
    #: Suffixes nominaux d'un script sans espaces qui transforment un alias en
    #: un **autre mot** lorsqu'ils le suivent directement (« 小黑点 »). Donnee
    #: de script du profil **source** (vide = aucun filtrage, comportement
    #: historique) ; le controle QA reste generique et lit cette donnee.
    alias_compound_suffixes: frozenset[str] = frozenset()
    dialog_quotes: tuple[str, ...] = ('"',)
    # --- B-9 : bornes et nombres par famille de scripts (pré-enregistrées 30/10) ---
    # Bornes statiques du ratio de longueur cible/source, par script du
    # **source**, pour les paires non calibrées : filet large (le han explose
    # vers une cible alphabétique et reste ~1 vers une cible CJK), le travail
    # fin est fait par la borne robuste par médiane de fenêtre
    # (``check_ratio``). À calibrer depuis la sonde ``ratio_calibration``
    # (V-7) — la sonde propose, l'opérateur reporte.
    ratio_bounds: tuple[float, float] = (0.3, 4.0)
    # Plancher de longueur source : en dessous, le ratio segment est trop
    # bruité pour porter un signal (2 hanzi → 8 lettres latines).
    ratio_min_source_chars: int = 30
    # Séparateurs de **groupement** des nombres : ces caractères entre deux
    # chiffres reforment un seul nombre (« 10 000 », « 10,000 »). Jamais les
    # séparateurs décimaux (l'ambiguïté « 1,234 » est documentée E-2 : le sens
    # relève du LLM + ``check_numbers``).
    number_separators: tuple[str, ...] = ()
    # Table « nombre en lettres » optionnelle : mot/locution → valeur. La cible
    # satisfait un nombre du source en l'écrivant en toutes lettres (« trois
    # cents ») ; les locutions composées sont des entrées propres
    # (« quatre-vingts » : 80). Vide par défaut : chaque langue décide.
    number_words: dict[str, int] = field(default_factory=dict)
    # Seuil d'omission : en dessous, le ratio source/cible est trop bruité
    # (script-dépendant : ~4 mots, soit 20 caractères latins vs ~10 CJK).
    min_omission_chars: int = 20
    # Pseudonymes de substitution (sondes de contamination), dans la langue du
    # profil ; tuple vide = repli neutre côté évaluation.
    pseudonyms: tuple[str, ...] = ()
    # Trou de masquage des noms (sondes), placeholder de la langue du profil.
    name_mask: str = "[NAME]"
    # --- E-4 : libellés d'export du profil **cible** -------------------------
    # Libellé de chapitre : gabarit `{n}` (« Chapitre {n} », « 제{n}장 ») ;
    # `None` = repli générique « #N ». Glossaire/notes : `None` = libellés
    # historiques du module d'export. Description DC : gabarit `{title}`.
    chapter_label: str | None = None
    glossary_label: str | None = None
    notes_label: str | None = None
    description_template: str = "Traduction automatique : {title}"
    # --- C-1 (D-Q1) : drapeaux de genre, jamais la paire de langues ----------
    # `gendered_source` : la source marque le genre (pronom écrit, désinence) —
    # l'extraction y relève les preuves de genre au lieu de deviner.
    # `has_grammatical_gender` : la cible accorde le genre (déterminants,
    # participes) — la QA y contrôle les accords (C-4/V-15). Les deux démarrent
    # faux : `other` ne devine rien (« unknown plutôt qu'inventer »).
    gendered_source: bool = False
    has_grammatical_gender: bool = False
    # C-3/C-4 : pronoms attendus et marqueurs d'accord de la **cible**.
    gender_rules: GenderRules | None = None
    # --- Contrat QA déterministe (contrôles names/numbers/ratio) --------------
    # Section linguistique des contrôles : morphologie/lexique de noms,
    # nombres (mots/unités/approximations), bornes de ratio par paire/type.
    # Défaut vide = repli sûr (aucune règle de langue inventée), voir `QaProfile`.
    qa: QaProfile = field(default_factory=QaProfile)
    # Convention horaire par défaut de la **cible** (résolue par la politique de
    # traduction quand elle vaut `auto`). Déclaratif : l'anglais est en 12 h,
    # toutes les autres cibles (y compris `other`/inconnu) en 24 h. Une valeur
    # hors `12h`/`24h` retombe sur 24 h côté politique (repli sûr).
    time_format: str = "24h"
    # --- F-1 : consignes de traduction par sujet (blocs de prompt) -----------
    # Règles **écrites** du prompt traducteur/réparation, par sujet (arbitrage
    # fidélité/naturalité, voix et temps, idiomes, onomatopées, humour, poésie,
    # messages système, pensées, titres, répétitions voulues). Défauts
    # génériques dans `TranslateRules` ; chaque profil surcharge par ses
    # conventions. Les dialogues et le genre sont dérivés (TypographyProfile,
    # GenderRules) — jamais dupliqués ici.
    translate_rules: TranslateRules = field(default_factory=TranslateRules)


def dialogue_rules_block(target: LanguageProfile) -> str:
    """Bloc de consignes de dialogue du prompt, dérivé du profil de typographie.

    F-1 (`__DIALOGUE_RULES__`, renseigné par le profil) : la convention de
    réplique de la **cible** vient de `TypographyProfile.dialogue_style`
    (guillemets ou tiret cadratin) — jamais une convention en dur. Les cibles
    guillemetées sortent en guillemets droits neutres (la typographie est
    appliquée en post-traitement) ; les cibles rayées sortent en tiret
    cadratin ; une cible d'identité (`TypographyProfile.identity`) n'a aucun
    post-traitement — jamais de ponctuation du script source.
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
    """Bloc de consignes de genre du prompt, dérivé du profil cible (F-1).

    `__GENDER_RULES__`, renseigné par le profil : la règle d'accord n'a de
    sens que pour une cible à genre grammatical (`has_grammatical_gender`) ;
    sinon elle se réduit au respect des pronoms fournis.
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
    """Blocs de règles de traduction par placeholder, pour un profil cible (F-1).

    Renseigne les jetons `__…_RULES__` / `__NARRATIVE_TENSE__` de
    `prompts/{version}/translate-constraints.md` — fragment partagé par
    `translate.md` et `repair.md` (R7/F2 : la réparation suit les mêmes
    règles) — depuis le profil : champs de `TranslateRules` pour les sujets
    écrits, blocs **dérivés** pour les dialogues (`TypographyProfile`) et le
    genre (`has_grammatical_gender`). Un champ vide rend un bloc vide (le
    jeton est retiré), comme `__POLITENESS_RULES__`.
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
    """Construit un profil chinois (zh-s / zh-t) complet."""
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
        # w002 (point 4) : les web-novels chinois emploient les guillemets
        # courbes et les crochets de dialogue, pas seulement le guillemet ASCII ;
        # sans eux, un dialogue `“…”`/`「…」` tombait en narration.
        dialog_quotes=("“", "”", "‘", "’", "「", "」", "『", "』", '"'),
        nomenclature="pinyin",
        typography="zh",
        residual_re=_ZH_RESIDUAL_RE,
        politeness=None,
        # Cible CJK : pas de frontières de mots ni de flexion.
        term_rules=TermRules(word_boundaries=False, inflections=(), min_core_len=2),
        alias_compound_suffixes=_CJK_ALIAS_COMPOUND_SUFFIXES,
        # B-9 : han → cible alphabétique (×3–5) ou CJK (~1) : filet large, la
        # médiane de fenêtre fait le travail fin ; groupement « , » (web-novels).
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
        # Contrat QA chinois : approximations/idiomes, unités convertibles et
        # grammaire des numéraux idéographiques (données de script).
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
    # Japonais : partage avec le chinois la pleine largeur et la ponctuation CJK ;
    # chapitres 第N話/章/回 (web-novels type Syosetu/Kakuyomu) ; dialogues 「…」 ;
    # romanisation Hepburn (pykakasi, import paresseux côté nomenclature).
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
        # Numéraux idéographiques (kanji) : même grammaire de script que zh.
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
        # B-9 : latin → latin ~1,1 ; exempter les segments courts du ratio ;
        # groupement par espace (fine) ; nombres en toutes lettres assumés.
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
        # Contrat QA français : jetons de noms (stopwords + morphologie cible),
        # bornes de ratio mesurées du couple de référence, listes neutralisées.
        qa=QaProfile(
            names=NameQaRules(stopwords=_FR_NAME_STOPWORDS, min_distinctive_len=4),
            # w004 : un nombre présent dans le source et absent de la cible est
            # une erreur factuelle localisée (九千五 -> « neuf mille cinq ») :
            # le profil fr opte pour le blocage et la réparation ciblée.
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
        # F-1 : le français littéraire se cale sur les temps du passé (le
        # chinois ne marque pas le temps : la cible fixe le temps du récit).
        translate_rules=TranslateRules(
            narrative_tense=(
                "# - Voix et temps : narration aux temps du passé — imparfait\n"
                "#   pour la description, passé simple ou passé composé pour\n"
                "#   l'action selon le registre ; conserver la voix (active/\n"
                "#   passive) du récit ; si le guide de style fixe voix et temps,\n"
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
        # B-9 : latin → latin ~1,0 ; groupement « , » ; nombres en lettres assumés.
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
        # Contrat QA anglais : jetons de noms ; nombres en warning par défaut.
        qa=QaProfile(
            names=NameQaRules(stopwords=_EN_NAME_STOPWORDS, min_distinctive_len=4),
        ),
    ),
    # --- E-6 : profils déclaratifs (chapitrage latin partagé, T-V, flexions) ---
    # `cleaner` et `segment_rules` restent vides : pas de mot-clé sans mesure
    # (règle du bloc de nettoyage). Les `ratio_bounds` sont provisoires (famille
    # de scripts), à calibrer depuis la sonde `ratio_calibration` (V-7).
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
        # Flexions de cas (« Arthasen », « Arthasens ») : suffixes tolérés sur
        # le noyau de l'entité.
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
        # Pronoms rendus (C-3) ; `markers` vide = QA d'accord inerte en attente
        # de calibrage (V-15) — jamais de marqueur approximatif.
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
        # Cas russes : le noyau de l'entité accepte les désinences (« Артасом »).
        term_rules=TermRules(
            inflections=("а", "я", "ы", "и", "е", "у", "ю", "ой", "ей", "ом", "ем", "ов", "ев")
        ),
        ratio_bounds=(0.3, 3.5),
        ratio_min_source_chars=30,
        # Le point est décimal en russe : jamais un séparateur de groupement.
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
        # Particules attachées (« 아서스는 ») : flexions courtes, noyau court.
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
        # Filet de sécurité uniquement : le parser teste pour ce profil le
        # détecteur agnostique de script (heuristique, toute langue) EN PREMIER,
        # et ces patterns latins seulement en repli (EPUB « Chapter N » classés
        # other, texte latin non détecté). Aucun mot-clé non-latin ici : un
        # titre « Глава 1 » / « الفصل 12 » est couvert par l'heuristique.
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
        # B-9 : famille inconnue : bornes les plus larges, groupements usuels.
        ratio_bounds=(0.3, 4.0),
        ratio_min_source_chars=30,
        number_separators=(",", " ", "\u00a0", "\u202f"),
    ),
}

_FALLBACK_CODE = "other"

#: Jeu prioritaire défendu (source ou cible) : profils déterministes complets.
#: ``zh-Hant`` se normalise en ``zh-t`` (voir ``normalize_language_code``).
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

#: Profil de référence : comportement historique zh→fr figé (non-régression).
REFERENCE_LANGUAGE = "fr"


@dataclass(frozen=True)
class ProfileInventoryEntry:
    """Vue synthétique d'un profil (inventaire explicite, testable).

    Le schéma expose ce dont dépendent l'ingestion, la QA et l'export : script,
    sens d'écriture, statut, paire de guillemets, convention de dialogue,
    espacement des pourcentages et séparateur de milliers. Les valeurs viennent
    du `LanguageProfile` et de son `TypographyProfile` — jamais dupliquées.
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
    """Inventaire ordonné des profils enregistrés (ordre du registre)."""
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
    """Vrai si le profil de langue est de sens droite-à-gauche (arabe)."""
    return get_profile(code).direction == DIRECTION_RTL

# Codes ISO 639-2/3 rencontrés dans les métadonnées (EPUB, Calibre, exports)
# → code primaire BCP-47 (clé de profil).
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
# Sous-étiquettes d'écriture / de région qui départagent le chinois.
# `s`/`t` : les clés internes `zh-s`/`zh-t` (variante déjà résolue).
_ZH_SCRIPT_TAGS = {"hans": "zh-s", "hant": "zh-t", "s": "zh-s", "t": "zh-t"}
_ZH_REGION_TAGS = {"cn": "zh-s", "sg": "zh-s", "my": "zh-s", "tw": "zh-t", "hk": "zh-t", "mo": "zh-t"}


def normalize_language_code(raw: str | None) -> str | None:
    """Normalise un code de langue en clé de profil (``zh-s``, ``en``, ``fr``…).

    Les métadonnées et les saisies écrivent une même langue de plusieurs façons :
    ``en_US`` (souligné, Calibre), ``en-GB`` (BCP-47 avec région), ``eng``
    (ISO 639-2), ``zh-Hans`` / ``zh-CN`` (chinois avec écriture ou région). Sans
    normalisation, le code est **méconnu** et tombe sur le profil de repli
    ``other`` — ou sur la détection par script, qui se laisse détourner.

    Mesuré (21/10) : un EPUB anglais déclaré ``en_US``, contenant un unique hanzi
    résiduel dans le récit, était classé ``zh-s`` — profil chinois, aucun titre
    « Chapter N » reconnu, 0 chapitre à l'ingestion.

    Retourne la clé de profil, ou ``None`` si le code est absent/illisible. Un
    chinois sans sous-étiquette reste ``zh`` (ambigu) : c'est au résolveur de
    variante (``detect_zh_variant``, sur le texte) de trancher.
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
    """Profil pour un code de langue (BCP-47, ISO 639, ``en_US``…) ; repli ``other``."""
    normalized = normalize_language_code(code)
    if not normalized:
        return REGISTRY[_FALLBACK_CODE]
    return REGISTRY.get(normalized, REGISTRY[_FALLBACK_CODE])


def ratio_bounds_registry() -> dict[
    tuple[str, str], dict[str, tuple[float, float]]
]:
    """Bornes de ratio calibrées, construites depuis les profils **cibles**.

    Chaque profil cible porte ses bornes par code source normalisé
    (`QaProfile.ratio.bounds_by_source`) ; cette fonction expose le registre
    `(source, cible) -> {type: bornes}` consommé par `check_ratio`, sans
    constante de paire dans le code générique. Un profil sans bornes ne
    contribue rien (repli famille de scripts).
    """
    registry: dict[tuple[str, str], dict[str, tuple[float, float]]] = {}
    for target in REGISTRY.values():
        for source, bounds in target.qa.ratio.bounds_by_source.items():
            registry[(source, target.code)] = bounds
    return registry


def fallback_language_codes(**languages: str | None) -> dict[str, str]:
    """Langues résolues au profil de repli ``other`` (D-Q9 : dégradation visible).

    Chaque argument nommé (``source="ko"``, ``target="pt"``) est normalisé puis
    confronté au registre : un code absent du registre sert le profil ``other``
    (typographie identité, aucune règle T-V, aucune frontière de mots). La
    dégradation n'est plus silencieuse : le bilan du job porte le résultat.
    Retourne ``{role: code normalisé}`` — dictionnaire vide = aucun repli
    actif. Un code illisible (``None``) n'est pas rapporté : c'est une absence
    de donnée (fiche à l'import), pas un repli de profil.
    """
    fallbacks: dict[str, str] = {}
    for role, code in languages.items():
        normalized = normalize_language_code(code)
        if normalized and normalized not in REGISTRY:
            fallbacks[role] = normalized
    return fallbacks


def pseudonyms_for(code: str | None) -> tuple[str, ...]:
    """Pseudonymes de substitution pour un profil ; repli neutre si non listé."""
    profile = get_profile(code)
    return profile.pseudonyms or _GENERIC_PSEUDONYMS


# ---------------------------------------------------------------------------
# Variantes orthographiques et index d'alias (D-2 : règles par script).
# ---------------------------------------------------------------------------

# Données de script (pas une règle de langue) : classe de caractères Unicode
# par famille déclarée. L'audit de qualité de bible s'en sert pour vérifier
# qu'une forme cible n'emprunte pas un autre script que ceux attendus par le
# profil de langue cible (voir `LanguageProfile.expected_scripts`). Une famille
# inconnue n'est jamais inventée : le profil la déclare ou le contrôle s'abstient.
SCRIPT_CHAR_CLASSES: dict[str, str] = {
    "latin": "A-Za-z\u00c0-\u024f\u1e00-\u1eff",
    "han": "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff",
    "kana": "\u3040-\u30ff",
    "hangul": "\u1100-\u11ff\u3130-\u318f\uac00-\ud7af",
    "cyrillic": "\u0400-\u04ff",
    "arabic": "\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff",
    "devanagari": "\u0900-\u097f",
}

# Scripts **sans espaces** (han + kana) : les mots s'y collent, la correspondance
# y reste une sous-chaîne et la clé de compaction y efface les espaces
# (« 林 黛 玉 » ≡ « 林黛玉 »). Les scripts à espaces (latin, cyrillique, grec,
# hangul, arabe, hébreu…) gardent frontières de mots, apostrophes et espaces
# internes : « Ma Ry » ≠ « Mary », « Han » ≠ « Hannah », « l'Ordre » ≠ « lOrdre ».
_SPACELESS_SCRIPT_RE = re.compile(
    r"[\u3005\u3007\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]"
)
#: Frontière de mot : lettre/chiffre (Unicode) ou marque insécable de mot.
_WORD_EDGE_RE = re.compile(r"\w", re.UNICODE)


def form_uses_spaces(form: str) -> bool:
    """Vrai si la forme relève d'un script à espaces (latin, cyrillique…)."""
    return _SPACELESS_SCRIPT_RE.search(form) is None


def compact_form_key(form: str) -> str:
    """Clé de variante orthographique (D-2), neutre en langue.

    Casse non significative partout ; apostrophe courbe/apostrophe droite
    normalisées. Scripts **à espaces** (latin…) : espaces internes et
    apostrophes **conservés** (« Ma Ry » ≠ « Mary ») — seules les suites
    d'espaces sont resserrées. Scripts sans espaces (han, kana) : espaces et
    apostrophes retirés (« 林 黛 玉 » ≡ « 林黛玉 »).
    """
    normalized = form.replace("\u2019", "'").replace("\u02bc", "'")
    if form_uses_spaces(normalized):
        return re.sub(r"\s+", " ", normalized).casefold().strip()
    return re.sub(r"[\s']+", "", normalized).casefold()


def alias_match_word_bounded(form: str, *, word_boundaries: bool | None = None) -> bool:
    """Un match d'alias de cette forme exige-t-il les frontières de mots ?

    `word_boundaries` porte la règle du **profil source**
    (`TermRules.word_boundaries`) ; sans profil (repli), la décision est prise
    par script de la forme : les formes de script à espaces sont bornées, les
    formes de script sans espaces restent des sous-chaînes.
    """
    if word_boundaries is not None:
        return word_boundaries
    return form_uses_spaces(form)


def alias_form_word_bounded(text: str, form: str, start: int) -> bool:
    """Vrai si l'occurrence `text[start:start+len(form)]` respecte les frontières.

    Le voisin immédiat ne doit pas être un caractère de mot (`\\w` Unicode) :
    « Han » dans « Hannah » est refusé, « Han » dans « Han Solo » accepté.
    """
    end = start + len(form)
    if start > 0 and _WORD_EDGE_RE.match(text[start - 1]):
        return False
    return not (end < len(text) and _WORD_EDGE_RE.match(text[end]))


def alias_form_word_bounded_anywhere(text: str, form: str) -> bool:
    """Vrai si **une** occurrence de `form` dans `text` respecte les frontières.

    La première occurrence peut être noyée dans un mot plus long
    (« han » dans « hannah han ») : seule l'existence d'une occurrence entière
    compte pour la candidature de fusion (D-2) — sinon la paire disparaît
    silencieusement, sans même rejoindre le reliquat.
    """
    start = text.find(form)
    while start >= 0:
        if alias_form_word_bounded(text, form, start):
            return True
        start = text.find(form, start + 1)
    return False


# ---------------------------------------------------------------------------
# Détection de la langue source (par script, robuste, sans dépendance).
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_LATIN_RE = re.compile(r"[A-Za-z]")
# Marqueurs français forts (diacritiques + mots invariables) pour départager latin.
_FR_MARKERS_RE = re.compile(r"[àâéèêëîïôûç]|(?:\ble\b|\bla\b|\bdes\b|\bune\b|\best\b|\bet\b)", re.IGNORECASE)


def script_counts(text: str) -> dict[str, int]:
    """Nombre de caractères par script sur un échantillon (50k).

    Sert de garde-fou à une déclaration de langue : une langue déclarée
    contredite par l'évidence du texte (ex. EPUB déclaré ``en`` mais 99 % hanzi,
    ou inversement un seul hanzi résiduel dans un texte latin) retombe sur la
    détection par script.

    Le dictionnaire garde ses clés historiques (``latin``, ``cjk``, ``kana``,
    ``cyrillique``, ``arabe``) : les codecs d'ingestion en dépendent. Les scripts
    hangul et devanagari sont comptés par ``_script_family_counts`` pour la
    détection de source, sans élargir cette vue consommée ailleurs.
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
    """Comptage étendu pour la détection de source (hangul, devanagari inclus)."""
    sample = text[:50_000]
    counts = script_counts(sample)
    counts["hangul"] = len(_HANGUL_RE.findall(sample))
    counts["devanagari"] = len(_DEVANAGARI_RE.findall(sample))
    return counts


def detect_source_language(text: str) -> str:
    """Détection de la langue source par script (robuste, sans dépendance).

    - kana présents → ``ja`` (le japonais contient toujours des kana, le chinois
      jamais ; testé avant la branche CJK car le japonais utilise aussi des kanji) ;
    - sinon le script **dominant** décide : CJK → sous-détection ``zh-s``/``zh-t`` ;
      hangul → ``ko`` ; cyrillique → ``ru`` ; arabe → ``ar`` ; devanagari → ``hi`` ;
      latin → ``fr`` si marqueurs français, sinon ``en`` ; script inconnu ou vide
      → ``other``.

    Le script **dominant**, jamais le premier trouvé : un hanzi isolé (glose, nom,
    glyphe cité dans le récit) dans un texte massivement latin ne fait pas une
    œuvre chinoise. Mesuré (21/10) : un seul hanzi pour 39 687 lettres latines
    classait un EPUB anglais en ``zh-s``, ce qui détruisait le découpage en
    chapitres (mauvais profil → 0 chapitre). En cas d'égalité de comptage, le
    script non latin l'emporte (le latin porte crédits, métadonnées et gloses
    même dans une œuvre chinoise).

    Cas dégénéré : un fragment japonais 100 % kanji (titre court, aucun kana) est
    classé ``zh-s``/``zh-t`` — faux positif acceptable, levé dès qu'un kana apparaît.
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


#: Séparateurs de fin de phrase pour la troncature déterministe des résumés —
#: ponctuation de fin de phrase par script (latin + CJK).
_SENTENCE_ENDS: tuple[str, ...] = (". ", ".\n", "。", "！", "？", " !", " ?", "…")


def truncate_head(text: str, limit: int, *, min_chars: int = 0) -> tuple[str, int]:
    """Tronque **par la tête** (D-7) : la fin est conservée, le début cède.

    Jamais la fin d'un arc : la traîne du résumé — qui mène au point d'entrée
    suivant — est gardée telle quelle, c'est le contexte lointain qui cède. La
    tête est recalée **après** la première fin de phrase de la fenêtre
    tronquée (jamais un mot coupé), à défaut sur le premier espace. Retourne
    `(texte conservé, caractères retirés)` — la dégradation n'est jamais
    silencieuse (A-8).

    `min_chars` borne le plancher : quand le recalage sur une fin de phrase
    laisserait moins que ce minimum, une queue dure de `min_chars` caractères
    est conservée (repli explicite, jamais un résumé vidé). Le plancher est
    borné par `limit` ; il ne s'applique qu'en cas de troncature réelle.

    Partagée par la troncature du préfixe stable (`context.assembler`) et la
    borne de repli des pliages (`prepass.summaries.bound_summary`) : une seule
    implémentation, jamais deux qui divergeraient.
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
