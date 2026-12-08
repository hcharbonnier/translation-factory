"""Contrôles QA génériques sans LLM (lot B-5) — déterministes, purs, gradués.

Contrôles transverses, sans paire de langues ni appel LLM (invariant 5) :

- `copy_of_source` — la traduction est une copie de la source (rapidfuzz
  épinglé, normalisation lettres/chiffres) → `blocking` **depuis le verdict
  V-13 `ok` avec données (30/10 : 20 chapitres zh↔en réels de ``example/``,
  0 FP, 0 FN, témoin sain — promotion pré-enregistrée par la doctrine §2.2)**.
- `target_script` — la traduction est dans le script de la langue cible
  (`LanguageProfile.script`) → `blocking` (objectif : script de sortie
  majoritairement faux).
- `target_language_id` — la traduction est dans la langue cible (identification
  `lingua`, **optionnelle derrière le drapeau** `generic_lingua_enabled`) →
  `warning` **quand il est inactif** (drapeau fermé par défaut, ou `lingua`
  absent) ; `blocking` **quand il est actif** : promotion par la mesure V-13
  combinée du 2026-12-08 (1 FP / 1010, 0 FN / 935, témoin sain ;
  `docs/decisions/2026-12-08-target-language-id-blocking.md`).
- `encoding` — mojibake (remplacement U+FFFD, contrôles C1, séquences
  UTF-8 lues en latin-1) → `blocking`.
- `meta_text` — marqueurs d'auteur/éditeur (« Translator: », « Note du
  traducteur »…) → `warning`.
- `balanced_delimiters` — appariement des délimiteurs par segment → `warning`.
- `ngram_repetition` — boucles dégénérées (motif répété de suite) → `warning`.

Graduation (B-6, plan §2.2) : un contrôle non calibré ne fait jamais réécrire
du texte ; les `warning` signalent (verdict `flagged`) sans réparation.
La promotion en `blocking` d'un contrôle `warning` exige un verdict de sonde
`ok` **avec données** — `copy_of_source` l'a obtenu (V-13, 30/10) et
`target_language_id` l'a obtenu le 2026-12-08 (mesure combinée, conditionnée
à l'activation du contrôle : inactif, il reste `warning`). Les seuils (`GenericThresholds`) vivent dans
`Settings` et sont **fixés avant mesure** (calibration B-8) — ce module reste
pur : les valeurs lui sont passées.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from rapidfuzz import fuzz

from factory.context.assembler import Window
from factory.languages import LanguageProfile, get_profile
from factory.models.bible import Bible
from factory.models.qa import CheckSeverity, DeterministicCheck

# Types de segments traduits (author_note est conservé tel quel, non traduit) —
# même périmètre que `qa.deterministic` (déclaré ici pour rester sans dépendance
# amont ; précedent : `qa.omission`).
TRANSLATED_TYPES = {"dialogue", "narration", "poem", "system", "title"}

#: Seuil par défaut de `copy_of_source` (rapidfuzz `fuzz.ratio`, 0–100) : une
#: vraie traduction partage rarement plus de 90 % des caractères normalisés
#: avec sa source ; une copie non traduite est à 100.
DEFAULT_COPY_OF_SOURCE_RATIO = 90.0

#: Longueur minimale (caractères normalisés) pour juger une similarité ou un
#: script : en dessous (noms, nombres seuls), le signal est trop bruité.
MIN_COMPARE_CHARS = 10

#: Part minimale de lettres dans le script attendu pour valider un segment
#: (`target_script`) : majorité stricte.
SCRIPT_MAJORITY = 0.5

#: Longueur minimale (jetons) pour la détection de boucles (`ngram_repetition`).
MIN_LOOP_TOKENS = 6

#: Marqueurs de texte parasite (B-5, item 3) : notes d'auteur/éditeur et
#: crédits (constat E-5b), formules méta du traducteur (« Voici la traduction »),
#: fences Markdown, balises de raisonnement résiduelles, JSON parasite.
META_TEXT_RE = re.compile(
    r"(?mi)^\s*(?:translator|traducteur(?:ice)?|editor|éditeur|proofreader|relecteur"
    r"|tlc|pr|raw[- ]?provider)\s*[:：]"
    r"|(?:note (?:de l[’']éditeur|du traducteur|from the (?:translator|editor)))"
    r"|\bN\.? ?D\.? ?T\.?\b"
    r"|\bN\.? ?D\.? ?L\.? ?R\.?\b"
    r"|voici la traduction|here (?:is|'s) the translation"
    r"|```|<(?:think|thought|reasoning|analysis)>|</(?:think|thought|reasoning|analysis)>"
)

#: JSON parasite : un segment qui est (presque) un bloc JSON ou commence par
#: un en-tête JSON au lieu du récit.
META_JSON_RE = re.compile(r"^\s*(?:\{\s*\"|```json|\[\s*\{)")

#: Mojibake : caractère de remplacement, contrôles C1, « Ã© »-style (UTF-8 lu
#: en latin-1), « â€ »-style (ponctuation typographique tronquée).
MOJIBAKE_RE = re.compile(
    "[\ufffd\u0080-\u009f]"
    "|[ÃÂ][\u0080-\u00ff\u0152-\u017f]"
    "|â€"
)

#: Délimiteurs appariés, par **classe** (la source sert de référence — voir
#: `check_balanced_delimiters`) : accolades/crochets/parenthèses d'une part,
#: guillemets (y compris CJK) d'autre part ; les guillemets droits sont
#: appariés par parité.
BRACKET_PAIRS: tuple[tuple[str, str], ...] = (
    ("(", ")"),
    ("[", "]"),
    ("{", "}"),
)
QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("«", "»"),
    ("\u201c", "\u201d"),
    ("「", "」"),
    ("『", "』"),
    ("《", "》"),
    ("【", "】"),
)
SELF_PAIRING_DELIMITERS = ('"',)

# Familles de script par caractère (classification des lettres uniquement).
_LATIN_RE = re.compile(r"[\u0041-\u005a\u0061-\u007a\u00c0-\u024f\u1e00-\u1eff\u2c60-\u2c7f\ua720-\ua7ff]")
_HAN_RE = re.compile(r"[\u2e80-\u2eff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u052f\u1c80-\u1c8f\u2de0-\u2dff\ua640-\ua69f]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
_HEBREW_RE = re.compile(r"[\u0590-\u05ff\ufb1d-\ufb4f]")
_GREEK_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af\ud7b0-\ud7ff]")

_FAMILIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("latin", _LATIN_RE),
    ("han", _HAN_RE),
    ("kana", _KANA_RE),
    ("cyrillic", _CYRILLIC_RE),
    ("arabic", _ARABIC_RE),
    ("hebrew", _HEBREW_RE),
    ("greek", _GREEK_RE),
    ("devanagari", _DEVANAGARI_RE),
    ("thai", _THAI_RE),
    ("hangul", _HANGUL_RE),
)

#: `LanguageProfile.script` → familles de lettres acceptées. Un script peut en
#: couvrir plusieurs (le japonais est kanji **ou** kana).
SCRIPT_FAMILIES: dict[str, frozenset[str]] = {
    "latin": frozenset({"latin"}),
    "han": frozenset({"han"}),
    "japanese": frozenset({"han", "kana"}),
    "cyrillic": frozenset({"cyrillic"}),
    "arabic": frozenset({"arabic"}),
    "hebrew": frozenset({"hebrew"}),
    "greek": frozenset({"greek"}),
    "devanagari": frozenset({"devanagari"}),
    "thai": frozenset({"thai"}),
    "korean": frozenset({"hangul"}),
}

#: Code primaire (BCP-47) → nom d'énumération `lingua.Language` (B-5).
_LINGUA_LANGUAGE_NAMES: dict[str, str] = {
    "ar": "ARABIC",
    "da": "DANISH",
    "de": "GERMAN",
    "el": "GREEK",
    "en": "ENGLISH",
    "es": "SPANISH",
    "fi": "FINNISH",
    "fr": "FRENCH",
    "he": "HEBREW",
    "hi": "HINDI",
    "hu": "HUNGARIAN",
    "id": "INDONESIAN",
    "it": "ITALIAN",
    "ja": "JAPANESE",
    "ko": "KOREAN",
    "nl": "DUTCH",
    "no": "NORWEGIAN",
    "pl": "POLISH",
    "pt": "PORTUGUESE",
    "ro": "ROMANIAN",
    "ru": "RUSSIAN",
    "sv": "SWEDISH",
    "th": "THAI",
    "tr": "TURKISH",
    "uk": "UKRAINIAN",
    "vi": "VIETNAMESE",
    "zh": "CHINESE",
}


@dataclass(frozen=True)
class GenericThresholds:
    """Seuils des contrôles génériques — fixés avant mesure (calibration B-8).

    Source unique : les défauts ci-dessous sont repris tels quels dans
    `config.Settings` (`generic_*`) ; `qa.deterministic` les reçoit déjà
    construits, ce module reste pur (jamais d'import `Settings`).
    """

    copy_of_source_ratio: float = DEFAULT_COPY_OF_SOURCE_RATIO
    ngram_min_repeats: int = 3
    lingua_enabled: bool = False
    lingua_min_confidence: float = 0.5


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
    severity: CheckSeverity = CheckSeverity.BLOCKING,
) -> DeterministicCheck:
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details if not passed else None,
        segment_ids=list(segment_ids or []),
        severity=severity,
    )


def _normalized(text: str) -> str:
    """Lettres/chiffres seulement, minuscules, NFKC — comparable d'une langue à l'autre."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def _segments(
    window: Window, translations: dict[str, str]
) -> Iterator[tuple[str, str, str]]:
    return (
        (seg.id, seg.source_text, translations.get(seg.id, ""))
        for seg in window.segments
        if seg.type in TRANSLATED_TYPES
    )


def _letter_family(ch: str) -> str:
    for family, pattern in _FAMILIES:
        if pattern.match(ch):
            return family
    return "other"


def letter_script_family(ch: str) -> str:
    """Famille de script d'un caractère (API publique pour `qa.scripts`)."""
    return _letter_family(ch)


def _keep_forms(bible: Bible | None) -> list[str]:
    """Formes conservées telles quelles par décision (`strategie="keep"`).

    Identiques par conception entre source et cible : exclues de la similarité
    `copy_of_source` (jamais un signal de non-traduction).
    """
    if bible is None:
        return []
    return [
        decision.target_form
        for decision in bible.decisions
        if (decision.strategie or "").lower() == "keep" and decision.target_form
    ]


def _strip_keep_forms(text: str, keep: list[str]) -> str:
    for form in keep:
        text = text.replace(form, "")
    return text


def check_copy_of_source(
    window: Window,
    translations: dict[str, str],
    *,
    threshold: float = DEFAULT_COPY_OF_SOURCE_RATIO,
    bible: Bible | None = None,
) -> DeterministicCheck:
    """La traduction n'est pas une copie de la source (rapidfuzz épinglé).

    Similarité normalisée ≥ seuil sur un segment d'au moins
    `MIN_COMPARE_CHARS` caractères, **hors** formes de bible conservées par
    décision (`strategie="keep"`, identiques par conception) et hors
    `author_note` (non traduit). `blocking` depuis le verdict V-13 `ok` avec
    données (30/10) — promotion pré-enregistrée par la doctrine §2.2.
    """
    keep = _keep_forms(bible)
    suspects: list[str] = []
    for seg_id, source, target in _segments(window, translations):
        src = _normalized(_strip_keep_forms(source, keep))
        tgt = _normalized(_strip_keep_forms(target, keep))
        if len(src) < MIN_COMPARE_CHARS or len(tgt) < MIN_COMPARE_CHARS:
            continue
        if fuzz.ratio(src, tgt) >= threshold:
            suspects.append(seg_id)
    if not suspects:
        return _check("copy_of_source", True)
    return _check(
        "copy_of_source",
        False,
        f"{len(suspects)} segment(s) copié(s) de la source (≥ {threshold:.0f} % de similarité)",
        suspects,
    )


def check_target_script(
    window: Window, translations: dict[str, str], target: LanguageProfile
) -> DeterministicCheck:
    """La traduction est majoritairement écrite dans le script de la langue cible.

    `LanguageProfile.script` déclare la famille attendue (`None` = inconnue,
    contrôle inerte) ; la moitié des lettres du segment doit appartenir aux
    familles acceptées (le japonais accepte kanji **ou** kana).
    """
    accepted = SCRIPT_FAMILIES.get(target.script or "")
    if accepted is None:
        return _check("target_script", True)
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        letters = [ch for ch in target_text if ch.isalpha()]
        if len(letters) < MIN_COMPARE_CHARS:
            continue
        in_family = sum(1 for ch in letters if _letter_family(ch) in accepted)
        if in_family < len(letters) * SCRIPT_MAJORITY:
            suspects.append(seg_id)
    if not suspects:
        return _check("target_script", True)
    return _check(
        "target_script",
        False,
        f"{len(suspects)} segment(s) hors script « {target.script} »",
        suspects,
    )


def _lingua_detector() -> tuple[Any, Any]:
    """Détecteur `lingua` (optionnel) ou `(None, None)` — jamais importé sans le drapeau."""
    try:
        from lingua import Language, LanguageDetectorBuilder
    except ImportError:
        return None, None
    return Language, LanguageDetectorBuilder


@lru_cache(maxsize=1)
def _lingua_built() -> Any:
    """Détecteur construit **une fois** (les modèles `lingua` sont lourds).

    Revu localement : le détecteur n'était reconstruit qu'à chaque appel
    (fenêtre, candidat de seconde chance, re-traduction) — le coût de
    construction pèse plus que la détection elle-même.
    """
    _language_cls, builder_cls = _lingua_detector()
    if builder_cls is None:
        return None
    return builder_cls.from_all_languages().build()


def check_target_language_id(
    window: Window,
    translations: dict[str, str],
    target: LanguageProfile,
    *,
    enabled: bool = False,
    min_confidence: float = 0.5,
) -> DeterministicCheck:
    """La traduction est dans la langue cible (identification `lingua`).

    Optionnel derrière le drapeau `enabled` et un **seuil de confiance** : sans
    `lingua` ni drapeau, le contrôle est **inerte et explicite** (jamais un faux
    verdict), et sa gravité reste `warning` (comportement par défaut inchangé) ;
    sous le seuil de confiance, le segment est indéterminé — jamais signalé.
    **Actif** (drapeau ouvert et `lingua` disponible), le contrôle est
    `blocking` : un échec localisé déclenche la réparation déterministe ciblée
    comme les autres contrôles bloquants (V-13 combiné, 2026-12-08).
    """
    inactive = DeterministicCheck(
        name="target_language_id",
        passed=True,
        details="contrôle inactif (lingua désactivé ou indisponible)",
        severity=CheckSeverity.WARNING,
    )
    if not enabled:
        return inactive
    language_cls, _builder_cls = _lingua_detector()
    if language_cls is None:
        return inactive
    expected = _LINGUA_LANGUAGE_NAMES.get(target.code.split("-")[0])
    if expected is None or not hasattr(language_cls, expected):
        return inactive
    detector = _lingua_built()
    if detector is None:
        return inactive
    active_severity = CheckSeverity.BLOCKING
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        if len(_normalized(target_text)) < MIN_COMPARE_CHARS:
            continue
        values = detector.compute_language_confidence_values(target_text)
        if not values:
            continue
        top = values[0]
        if top.value < min_confidence:
            continue
        if top.language.name != expected:
            suspects.append(seg_id)
    if not suspects:
        return _check("target_language_id", True, severity=active_severity)
    return _check(
        "target_language_id",
        False,
        f"{len(suspects)} segment(s) identifié(s) hors langue « {target.code} »",
        suspects,
        severity=active_severity,
    )


def check_encoding(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Aucun mojibake dans la traduction (remplacement, C1, UTF-8 lu en latin-1)."""
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        if MOJIBAKE_RE.search(target_text):
            suspects.append(seg_id)
    if not suspects:
        return _check("encoding", True)
    return _check(
        "encoding",
        False,
        f"{len(suspects)} segment(s) avec mojibake (caractères de remplacement ou séquences corrompues)",
        suspects,
    )


def check_meta_text(window: Window, translations: dict[str, str]) -> DeterministicCheck:
    """Aucun texte parasite dans la traduction : notes d'auteur/éditeur, formules
    méta du traducteur (« Voici la traduction »), fences Markdown, balises de
    raisonnement résiduelles, JSON parasite."""
    suspects: list[str] = []
    for seg_id, _source, target_text in _segments(window, translations):
        if META_TEXT_RE.search(target_text) or META_JSON_RE.match(target_text):
            suspects.append(seg_id)
    if not suspects:
        return _check("meta_text", True, severity=CheckSeverity.WARNING)
    return _check(
        "meta_text",
        False,
        f"{len(suspects)} segment(s) avec marqueur d'auteur/éditeur",
        suspects,
        severity=CheckSeverity.WARNING,
    )


def _pair_counts(text: str, pairs: tuple[tuple[str, str], ...]) -> tuple[int, int]:
    return (
        sum(text.count(open_) for open_, _close in pairs),
        sum(text.count(close) for _open, close in pairs),
    )


def check_balanced_delimiters(
    window: Window, translations: dict[str, str]
) -> DeterministicCheck:
    """Le balisage de la source reste apparié dans la traduction.

    Par **classe** (parenthèses/crochets/accolades, guillemets) et par
    segment, la source sert de référence : un segment source déjà non apparié
    (citation multi-paragraphes « `«` en tête de paragraphe, `»` en fin du
    dernier », amorce `1)`) n'est jamais signalé — seule une **rupture
    introduite par la traduction** l'est. Un délimiteur jamais ouvert nulle
    part (émoticône `:)`) n'est pas une paire rompue.
    """
    suspects: list[str] = []
    for seg_id, source, target_text in _segments(window, translations):
        violated = False
        for pairs in (BRACKET_PAIRS, QUOTE_PAIRS):
            src_open, src_close = _pair_counts(source, pairs)
            tgt_open, tgt_close = _pair_counts(target_text, pairs)
            if (
                src_open == src_close
                and tgt_open != tgt_close
                and (tgt_open > 0 or src_open > 0)
            ):
                violated = True
                break
        if not violated:
            violated = (
                source.count('"') % 2 == 0 and target_text.count('"') % 2 == 1
            )
        if violated:
            suspects.append(seg_id)
    if not suspects:
        return _check("balanced_delimiters", True, severity=CheckSeverity.WARNING)
    return _check(
        "balanced_delimiters",
        False,
        f"{len(suspects)} segment(s) avec délimiteurs non appariés",
        suspects,
        severity=CheckSeverity.WARNING,
    )


def _required_repeats(size: int, min_repeats: int) -> int:
    """Répétitions exigées selon la longueur du motif (revue locale).

    Les motifs courts sont légitimes en rhétorique (« Non, non, non ! »,
    « Vite, vite ! », onomatopées) : exigence croissante avec la taille.
    """
    if size <= 1:
        return min_repeats + 2
    if size == 2:
        return min_repeats + 1
    return min_repeats


def _has_repeated_chunk(tokens: list[str], *, min_repeats: int, max_chunk: int = 8) -> bool:
    """Un motif (1 à `max_chunk` jetons) répété de suite (seuil par taille)."""
    n = len(tokens)
    for size in range(1, min(max_chunk, n // 2) + 1):
        required = _required_repeats(size, min_repeats)
        if n < size * required:
            continue
        for i in range(0, n - size * required + 1):
            chunk = tokens[i : i + size]
            if all(
                tokens[i + k * size : i + (k + 1) * size] == chunk
                for k in range(1, required)
            ):
                return True
    return False


def _whole_loop(tokens: list[str]) -> bool:
    half = len(tokens) // 2
    return len(tokens) % 2 == 0 and half >= 3 and tokens[:half] == tokens[half:]


def _tokens(text: str, profile: LanguageProfile) -> list[str]:
    if profile.space_aware:
        return re.findall(r"\w+", text.casefold())
    return [ch for ch in text.casefold() if ch.isalnum()]


def check_ngram_repetition(
    window: Window,
    translations: dict[str, str],
    target: LanguageProfile,
    *,
    min_repeats: int = 3,
    source: LanguageProfile | None = None,
) -> DeterministicCheck:
    """Pas de boucle de génération : un motif répété de suite, **introduit par
    la traduction**.

    Jetons mots pour les cibles espacées, caractères alphanumériques sinon
    (CJK) ; seuil de répétitions croissant avec la taille du motif
    (`_required_repeats`). Une répétition déjà présente dans la source
    (anaphore, onomatopée) n'est jamais une boucle — la source sert de
    référence, comme pour les délimiteurs. Une boucle de texte entier
    (moitié = moitié) est aussi détectée.
    """
    source = source or target
    suspects: list[str] = []
    for seg_id, source_text, target_text in _segments(window, translations):
        tgt_tokens = _tokens(target_text, target)
        if len(tgt_tokens) < MIN_LOOP_TOKENS:
            continue
        if not (_whole_loop(tgt_tokens) or _has_repeated_chunk(tgt_tokens, min_repeats=min_repeats)):
            continue
        src_tokens = _tokens(source_text, source)
        if _whole_loop(src_tokens) or _has_repeated_chunk(src_tokens, min_repeats=min_repeats):
            continue
        suspects.append(seg_id)
    if not suspects:
        return _check("ngram_repetition", True, severity=CheckSeverity.WARNING)
    return _check(
        "ngram_repetition",
        False,
        f"{len(suspects)} segment(s) avec répétition en boucle",
        suspects,
        severity=CheckSeverity.WARNING,
    )


def run_generic_checks(
    window: Window,
    translations: dict[str, str],
    source_language: str,
    target_language: str,
    thresholds: GenericThresholds | None = None,
    *,
    bible: Bible | None = None,
) -> list[DeterministicCheck]:
    """Tous les contrôles génériques, dans l'ordre de la graduation."""
    thresholds = thresholds or GenericThresholds()
    source = get_profile(source_language)
    target = get_profile(target_language)
    return [
        check_copy_of_source(
            window,
            translations,
            threshold=thresholds.copy_of_source_ratio,
            bible=bible,
        ),
        check_target_script(window, translations, target),
        check_target_language_id(
            window,
            translations,
            target,
            enabled=thresholds.lingua_enabled,
            min_confidence=thresholds.lingua_min_confidence,
        ),
        check_encoding(window, translations),
        check_meta_text(window, translations),
        check_balanced_delimiters(window, translations),
        check_ngram_repetition(
            window,
            translations,
            target,
            min_repeats=thresholds.ngram_min_repeats,
            source=source,
        ),
    ]
