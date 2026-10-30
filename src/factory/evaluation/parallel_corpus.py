"""Corpus parallèle (V-11) : appariement par chapitre de deux EPUB.

Réutilise ``ingestion.parser.parse_epub`` — pas de second parseur. Le
paratexte de crédits des traductions de fans (« Translator: … », « 翻译：… »)
est retiré de façon **configurable** (motifs en paramètre, jamais une
formulation unique codée en dur). L'appariement se fait par **index de
chapitre** résolu par le parseur — jamais par l'ordre d'arrivée des fichiers ;
un chapitre sans pendant de l'autre côté est ignoré (le décompte de lignes le
rend visible). La sortie est un JSONL ``{chapter, source_chars, target_chars,
source_paragraphs, target_paragraphs}`` — tout ce dont la sonde
``ratio_calibration`` (V-7) a besoin au niveau chapitre, **sans aligneur**
(V-12 différé : la décision se prend sur ces données, pas avant).

Droits (plan validation §3.6) : le corpus ``example/`` est une œuvre protégée —
mesure **locale**, jamais publiée ni envoyée à un tiers ; le dossier est ignoré
par git, donc **aucun test n'en dépend** (la CI n'utilise que des extraits
minimaux synthétiques, versionnés).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from factory.ingestion.parser import parse_epub

#: Paratexte de crédits retiré par défaut : une ligne de générique de
#: traduction de fans (en-tête de chapitre). Configurable via
#: ``load_parallel(..., credit_patterns=...)`` — n'importe quel tuple de
#: motifs compilés, une ligne est retirée si l'un d'eux la matche **entière**.
DEFAULT_CREDIT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^translator\s*[:：]",
        r"^translation\s+by\b",
        r"^translated\s+by\b",
        r"^editor\s*[:：]",
        r"^edited\s+by\b",
        r"^proofread(er)?\b",
        r"^翻译\s*[:：]",
        r"^译者\s*[:：]",
        r"^译\s*[:：]",
        r"^校对\s*[:：]",
        r"^扫描\s*[:：]",
        r"^来源\s*[:：]",
    )
)


def strip_paratext(
    text: str, patterns: tuple[re.Pattern[str], ...] = DEFAULT_CREDIT_PATTERNS
) -> str:
    """Retire les lignes de crédits (paratexte) du texte d'un chapitre.

    Le paratexte n'est pas du récit : compté dans les caractères, il ferait
    dériver le ratio de longueur mesuré par la sonde (H5).
    """
    kept = [
        line
        for line in text.split("\n")
        if not any(pattern.match(line.strip()) for pattern in patterns)
    ]
    return "\n".join(kept)


def _stats(text: str) -> tuple[int, int]:
    """(caractères, paragraphes non vides) du texte nettoyé."""
    paragraphs = [line for line in text.split("\n") if line.strip()]
    return sum(len(line) for line in paragraphs), len(paragraphs)


def load_parallel(
    source_path: str | Path,
    target_path: str | Path,
    *,
    target_language: str | None = None,
    credit_patterns: tuple[re.Pattern[str], ...] = DEFAULT_CREDIT_PATTERNS,
) -> list[dict[str, Any]]:
    """Apparie deux EPUB par index de chapitre et produit les lignes JSONL.

    ``target_language`` : langue de l'EPUB cible si sa métadonnée ne la résout
    pas (un EPUB de traduction de fans la porte rarement) — ``None`` laisse le
    parseur décider (déclaration vérifiée par le script réel). Chaque ligne
    porte les langues résolues : la sonde groupe les ratios par famille de
    scripts et un verdict sur une paire ne s'étend pas aux autres (§8).
    """
    source = parse_epub(str(source_path))
    target = parse_epub(str(target_path), language=target_language)
    target_chapters = {chapter.index: chapter for chapter in target.chapters}
    rows: list[dict[str, Any]] = []
    for chapter in source.chapters:
        other = target_chapters.get(chapter.index)
        if other is None:
            continue
        source_chars, source_paragraphs = _stats(
            strip_paratext(chapter.text, credit_patterns)
        )
        target_chars, target_paragraphs = _stats(
            strip_paratext(other.text, credit_patterns)
        )
        rows.append(
            {
                "chapter": chapter.index,
                "source_chars": source_chars,
                "target_chars": target_chars,
                "source_paragraphs": source_paragraphs,
                "target_paragraphs": target_paragraphs,
                "source_language": source.language or "",
                "target_language": target.language or "",
            }
        )
    return rows


def parallel_chapter_texts(
    source_path: str | Path,
    target_path: str | Path,
    *,
    target_language: str | None = None,
    credit_patterns: tuple[re.Pattern[str], ...] = DEFAULT_CREDIT_PATTERNS,
) -> list[tuple[int, str, str, str]]:
    """Textes réels des chapitres appariés — le banc V-13 en a besoin.

    Contrairement à ``load_parallel`` (compteurs pour la sonde ratio), le banc
    ``copy-of-source`` fait tourner les **contrôles réels** sur les textes :
    il lui faut le contenu, pas les longueurs. Même appariement par index de
    chapitre, même retrait de paratexte ; retourne
    ``(index, texte_source, texte_cible, langue cible résolue)``.
    """
    source = parse_epub(str(source_path))
    target = parse_epub(str(target_path), language=target_language)
    resolved_target = target.language or target_language or ""
    target_chapters = {chapter.index: chapter for chapter in target.chapters}
    rows: list[tuple[int, str, str, str]] = []
    for chapter in source.chapters:
        other = target_chapters.get(chapter.index)
        if other is None:
            continue
        rows.append(
            (
                chapter.index,
                strip_paratext(chapter.text, credit_patterns),
                strip_paratext(other.text, credit_patterns),
                resolved_target,
            )
        )
    return rows


def write_jsonl(rows: list[dict[str, Any]], path: str | Path) -> int:
    """Écrit les lignes (une par chapitre apparié) ; retourne le nombre écrit."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(rows)
