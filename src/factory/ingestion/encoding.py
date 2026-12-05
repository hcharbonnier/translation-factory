"""Décodage déterministe des TXT bruts en texte unicode (E1 du plan ingestion TXT).

Règle : mêmes octets → même texte, quelle que soit la machine (invariants 6/9).
Échelle fixe, indépendante de la locale :

1. BOM (UTF-8-sig / UTF-16 / UTF-32) — déclaratif, donc prioritaire ;
2. UTF-8 strict ;
3. candidats plausibles : charset-normalizer (chaos borné, **whitelist** de
   codecs — ses exotica classés premiers sur petits échantillons sont écartés)
   + échelle de repli déterministe — multi-octets en décodage **strict**
   (gb18030, big5, shift_jis, euc_jp, euc_kr ; l'échec strict est un vrai
   signal) puis mono-octets (cp1251, koi8_r, cp1256, tis_620, cp1252, cp1250),
   qui décodent **toujours** et ne sont donc retenus que via la gate de
   plausibilité. Le meilleur candidat est choisi par (cohérence de
   charset-normalizer + bonus de famille de script, préférence fixe, nom de
   codec) : le bonus décide quand la cohérence est nulle (cas CJK, où
   charset-normalizer ne départage pas cp932 de cp949), la préférence casse les
   égalités mono-octet (cp1252 avant cp1250). Aucun candidat « total »
   (latin-1) dans la course : il gagnerait toujours et masquerait le vrai
   encodage ;
4. dernier recours : UTF-8 avec remplacement + avertissement ; si le texte
   obtenu reste incohérent → ``IngestionError`` (« encodage indéchiffrable »),
   jamais un chapitre de déchets.

La gate de plausibilité rejette un texte incohérent : taux anormal de ``�`` ou
de caractères de contrôle, trop peu de lettres, caractères exotiques en masse,
ou mélange de scripts massif (signature d'un mauvais codec : ex. du français
cp1252 décodé en gb18030 produit un mélange ASCII↔hanzi).
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from typing import Any

from factory.ingestion.report import IngestionError
from factory.languages import script_counts

# Échantillon de détection : assez pour les statistiques, borné pour les gros fichiers.
_SAMPLE_BYTES = 262_144
_SAMPLE_CHARS = 50_000

# Seuils de la gate de plausibilité.
_MAX_REPLACEMENT_RATIO = 0.02
_MAX_CONTROL_RATIO = 0.01
_MIN_LETTER_RATIO = 0.25
_MAX_EXOTIC_RATIO = 0.05
_MAX_MIXED_SCRIPT_RATIO = 0.35

# Chaos maximal accepté de charset-normalizer (0 = décodage parfait).
_MAX_NORMALIZER_CHAOS = 0.2

# BOM : UTF-32 AVANT UTF-16 (le BOM UTF-32-LE commence par le BOM UTF-16-LE).
_BOM_CODECS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

# Échelle de repli déterministe (ordre fixe).
_MULTIBYTE_LADDER: tuple[str, ...] = ("gb18030", "big5", "shift_jis", "euc_jp", "euc_kr")
_SINGLEBYTE_LADDER: tuple[str, ...] = ("cp1251", "koi8_r", "cp1256", "tis_620", "cp1252", "cp1250")

# Whitelist de codecs plausibles (noms canoniques, `-` comme séparateur).
# charset-normalizer propose aussi des exotica (hp_roman8, cp775…) qui peuvent
# grimper dans ses classements sur petits échantillons et corrompre le texte :
# hors liste = hors course.
_JA_CODECS = frozenset({"shift-jis", "cp932", "euc-jp", "iso2022-jp"})
_ZH_CODECS = frozenset({"gb18030", "gbk", "big5", "big5hkscs", "hz"})
_KO_CODECS = frozenset({"euc-kr", "cp949", "iso2022-kr"})
_CYRILLIC_CODECS = frozenset({"cp1251", "koi8-r", "koi8-u", "cp866", "iso8859-5"})
_ARABIC_CODECS = frozenset({"cp1256", "iso8859-6"})
_LATIN_CODECS = frozenset(
    {"cp1252", "iso8859-1", "iso8859-15", "cp1250", "cp1257", "iso8859-2", "iso8859-9"}
)
_MISC_CODECS = frozenset({"tis-620", "cp874"})  # thaï (script non mesuré)
_UTF_CODECS = frozenset({"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32"})
_ALLOWED_CODECS: frozenset[str] = (
    _JA_CODECS
    | _ZH_CODECS
    | _KO_CODECS
    | _CYRILLIC_CODECS
    | _ARABIC_CODECS
    | _LATIN_CODECS
    | _MISC_CODECS
    | _UTF_CODECS
)

# Préférence déterministe entre candidats de même score : multi-octet avant
# mono-octet (un codec mono-octet décodetoujours, donc « réussit » aussi sur du
# bruit), puis cp1252 avant ses cousins européens (le texte latin occidental est
# le cas le plus fréquent).
_CODEC_PREFERENCE: dict[str, int] = {
    "gb18030": 95,
    "big5": 94,
    "shift-jis": 93,
    "cp932": 93,
    "euc-jp": 92,
    "euc-kr": 91,
    "cp949": 91,
    "utf-8-sig": 90,
    "utf-16": 90,
    "utf-32": 90,
    "cp1252": 80,
    "iso8859-1": 79,
    "iso8859-15": 79,
    "cp1251": 78,
    "koi8-r": 77,
    "koi8-u": 77,
    "cp866": 76,
    "cp1256": 75,
    "tis-620": 74,
    "cp874": 74,
    "cp1250": 70,
}
_DEFAULT_PREFERENCE = 50

# Bonus de cohérence de famille de script : décisif quand la cohérence de
# charset-normalizer est inexistante (cas CJK : tout est à 0.0). Un décodage
# n'est bon que si le script du texte correspond à la famille du codec — un
# japonais décodé en cp949 produit du hangul sans kana (bonus nul), un français
# décodé en cp1251 produit des cyrilliques isolés (bonus nul).
_FAMILY_BONUS = 0.25

# Hangul (syllabes U+AC00–U+D7AF + jamo) : discriminant coréen, non mesuré par
# ``languages.script_counts`` (qui ne compte que latin/CJK/kana/cyrillique/arabe).
# Sans ce signal, un texte coréen EUC-KR/CP949 est décodé en gb18030 (les octets
# doubles sont valides dans les deux codecs) et devient du hanzi plausible : le
# bonus CJK + la préférence fixe faisaient gagner gb18030. Le bonus coréen et la
# pénalité de chaos de charset-normalizer départagent les deux lectures.
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_HANGUL_MIN_RATIO = 0.30

# Caractères de ponctuation/typographie tolérés en plus des lettres, chiffres
# et espaces (scripts latin, cyrillique, arabe, CJK, thaï…).
_ALLOWED_PUNCT = frozenset(
    "\"'`.,;:!?()[]{}<>/\\@#%&*+=_~^|$-"
    "«»…—–·‘’“”‐‑〜～"
    "。，、；：！？（）【】《》〈〉「」『』、·〜…"
)


@dataclass(frozen=True)
class DecodingResult:
    """Texte décodé + encodage retenu (provenance) + avertissements éventuels."""

    text: str
    encoding: str
    warnings: tuple[str, ...] = field(default_factory=tuple)


def decode_text(raw: bytes) -> DecodingResult:
    """Décode des octets bruts en texte selon l'échelle déterministe documentée.

    Lève ``IngestionError`` si aucun encodage connu ne produit un texte plausible
    (cas des octets indéchiffrables) — jamais un succès à texte de déchets.
    """
    if not raw:
        return DecodingResult(text="", encoding="utf-8")

    for bom, codec in _BOM_CODECS:
        if raw.startswith(bom):
            text = raw.decode(codec, errors="replace")
            if not _plausible(text):
                raise IngestionError(
                    "encodage indéchiffrable : le BOM déclare "
                    f"{codec} mais le contenu reste incohérent"
                )
            return DecodingResult(text=text, encoding=_canonical_name(codec))

    try:
        return DecodingResult(text=raw.decode("utf-8"), encoding="utf-8")
    except UnicodeDecodeError:
        pass

    best = _best_candidate(raw)
    if best is not None:
        return best

    text = raw.decode("utf-8", errors="replace")
    if _plausible(text):
        return DecodingResult(
            text=text,
            encoding="utf-8",
            warnings=("encodage indéchiffrable : décodage utf-8 avec pertes",),
        )
    raise IngestionError(
        "encodage indéchiffrable : aucun encodage connu ne produit un texte "
        "cohérent (fichier binaire ou corrompu ?)"
    )


def _best_candidate(raw: bytes) -> DecodingResult | None:
    """Candidats (charset-normalizer + échelle) → meilleur score déterministe.

    Score = cohérence (modèle de langue de charset-normalizer) − chaos + bonus
    de famille de script, puis préférence fixe, puis nom de codec (égalités :
    déterminisme total). La whitelist écarte les exotica parfois classés premiers
    par charset-normalizer sur petits échantillons (hp_roman8, cp775…).
    Le chaos compte : sur un texte coréen, gb18030 et cp949 décodent tous deux
    en caractères plausibles ; le chaos (0.0 pour cp949, > 0 pour gb18030) et le
    bonus hangul départagent. Résiduel documenté : un échantillon minuscule peut
    rester ambigu entre deux codecs mono-octet frères (cp1250/cp1252) — la
    préférence choisit alors cp1252.
    """
    quality_by_text: dict[str, tuple[float, float]] = {}  # texte → (cohérence, chaos)
    candidates: dict[str, tuple[float, int, str]] = {}

    def add(codec: str, text: str, coherence: float, chaos: float = 0.0) -> None:
        canon = _canonical_name(codec)
        if _family_key(canon) not in _ALLOWED_CODECS:
            return
        if not _plausible(text):
            return
        score = coherence - chaos + _family_bonus(canon, text)
        pref = _CODEC_PREFERENCE.get(_family_key(canon), _DEFAULT_PREFERENCE)
        current = candidates.get(canon)
        if current is None or (score, pref) > (current[0], current[1]):
            candidates[canon] = (score, pref, text)

    try:
        from charset_normalizer import from_bytes
    except ImportError:  # pragma: no cover - dépendance obligatoire
        matches: list[Any] = []
    else:
        matches = [
            m
            for m in from_bytes(raw[:_SAMPLE_BYTES])
            if m.chaos <= _MAX_NORMALIZER_CHAOS and m.encoding
        ]
    for match in matches:
        try:
            text = raw.decode(match.encoding, errors="replace")
        except LookupError:
            continue
        quality = (match.coherence, -match.chaos)
        current = quality_by_text.get(text)
        if current is None or quality > (current[0], -current[1]):
            quality_by_text[text] = (match.coherence, match.chaos)
        add(match.encoding, text, match.coherence, match.chaos)

    for codec in _MULTIBYTE_LADDER:
        try:
            text = raw.decode(codec)  # strict : l'échec est un signal
        except UnicodeDecodeError:
            continue
        coherence, chaos = quality_by_text.get(text, (0.0, 0.0))
        add(codec, text, coherence, chaos)
    for codec in _SINGLEBYTE_LADDER:
        text = raw.decode(codec, errors="replace")
        coherence, chaos = quality_by_text.get(text, (0.0, 0.0))
        add(codec, text, coherence, chaos)

    if not candidates:
        return None

    # Vote kana : le kana n'apparaît QUE dans du vrai japonais (signal
    # asymétrique). Si un candidat **japonais** en contient assez, les textes
    # sans kana sont du mojibake (ex. décodage gb18030 d'un texte shift_jis) et
    # sont pénalisés — décisif là où la cohérence est nulle des deux côtés (cas
    # CJK). Le vote est borné aux codecs japonais, à un minimum de kana et à un
    # ratio minimal : un décodage big5/euc-jp accidentel d'octets coréens ou
    # chinois peut produire un kana isolé, qui ne doit pas disqualifier le
    # hangul ou le hanzi exact.
    kana_seen = any(
        _family_key(codec) in _JA_CODECS
        and _kana_count(text) >= _KANA_MIN_COUNT
        and _kana_ratio(text) >= _KANA_RATIO
        for codec, (_, _, text) in candidates.items()
    )
    if kana_seen:
        for canon, (score, pref, text) in list(candidates.items()):
            if _kana_ratio(text) < _KANA_RATIO:
                candidates[canon] = (score - _FAMILY_BONUS, pref, text)

    codec, (_score, _pref, text) = max(
        candidates.items(),
        key=lambda item: (item[1][0], item[1][1], item[0]),
    )
    return DecodingResult(text=text, encoding=codec)


_KANA_RATIO = 0.02
_KANA_MIN_COUNT = 2


def _kana_count(text: str) -> int:
    return script_counts(text)["kana"]


def _kana_ratio(text: str) -> float:
    counts = script_counts(text)
    letters = sum(counts.values())
    return counts["kana"] / letters if letters else 0.0


def _family_key(codec: str) -> str:
    """Clé de famille de codec, normalisée (``shift_jis`` → ``shift-jis``)."""
    return codec.replace("_", "-").lower()


def _family_bonus(codec: str, text: str) -> float:
    """Bonus si le script du texte correspond à la famille du codec."""
    # Même échantillon que ``script_counts`` : un hangul compté sur tout le
    # texte alors que les lettres sont bornées aux 50 000 premiers caractères
    # fausserait le ratio (et le bonus) sur les gros fichiers.
    sample = text[:_SAMPLE_CHARS]
    counts = script_counts(sample)
    hangul = len(_HANGUL_RE.findall(sample))
    letters = sum(counts.values()) + hangul
    if letters == 0:
        return 0.0
    key = _family_key(codec)
    if key in _JA_CODECS:
        return _FAMILY_BONUS if counts["kana"] >= 0.02 * letters else 0.0
    if key in _ZH_CODECS:
        ok = counts["cjk"] >= 0.30 * letters and counts["kana"] < 0.02 * letters
        return _FAMILY_BONUS if ok else 0.0
    if key in _KO_CODECS:
        return _FAMILY_BONUS if hangul >= _HANGUL_MIN_RATIO * letters else 0.0
    if key in _CYRILLIC_CODECS:
        return _FAMILY_BONUS if counts["cyrillique"] >= 0.30 * letters else 0.0
    if key in _ARABIC_CODECS:
        return _FAMILY_BONUS if counts["arabe"] >= 0.30 * letters else 0.0
    if key in _LATIN_CODECS:
        return _FAMILY_BONUS if counts["latin"] >= 0.70 * letters else 0.0
    return 0.0


def _canonical_name(codec: str) -> str:
    """Nom canonique du codec pour la provenance (``utf-8``, ``gb18030``…)."""
    try:
        return codecs.lookup(codec).name
    except LookupError:  # pragma: no cover - codec déjà validé par le décodage
        return codec


def _plausible(text: str) -> bool:
    """Gate de plausibilité : le texte ressemble-t-il à de la prose décodée ?"""
    sample = text[:_SAMPLE_CHARS]
    n = len(sample)
    if n == 0:
        return True
    replacement = sample.count("\ufffd")
    controls = sum(1 for ch in sample if ord(ch) < 32 and ch not in "\n\r\t")
    letters = sum(1 for ch in sample if ch.isalpha())
    exotic = sum(
        1 for ch in sample if not (ch.isalnum() or ch.isspace() or ch in _ALLOWED_PUNCT)
    )
    if replacement / n > _MAX_REPLACEMENT_RATIO:
        return False
    if controls / n > _MAX_CONTROL_RATIO:
        return False
    if letters / n < _MIN_LETTER_RATIO:
        return False
    if exotic / n > _MAX_EXOTIC_RATIO:
        return False
    return _script_mix_ok(sample)


def _script_mix_ok(sample: str) -> bool:
    """Un mélange latin ↔ non-latin massif trahit un mauvais codec.

    Du français cp1252 décodé en gb18030 garde ses lettres ASCII et transforme
    les accents en hanzi : ratio latin/CJK proche de 1. De la vraie prose n'est
    jamais mélangée à ce point (quelques gloses étrangères restent marginales).
    """
    counts = script_counts(sample)
    latin = counts["latin"]
    non_latin = counts["cjk"] + counts["kana"] + counts["cyrillique"] + counts["arabe"]
    if latin == 0 or non_latin == 0:
        return True
    return min(latin, non_latin) / max(latin, non_latin) < _MAX_MIXED_SCRIPT_RATIO
