"""Assistant LLM « proposant de règle » de titres de chapitre (E8).

Un petit modèle rapide (rôle ``chapter_suggester`` de ``models.yaml``, appel
distant via la passerelle — le projet n'héberge aucun LLM) analyse un
**échantillon** du texte et propose une **regex** de titre de chapitre (groupes
``(numéro, titre)``). Ce n'est PAS un segmenteur : la règle est ensuite
appliquée par le parser, de façon purement déterministe.

Garde-fous (plan ingestion TXT, D-T6) :
- **hors** ``ingest_file`` : l'ingestion reste sans appel LLM ;
- la règle proposée passe une **validation déterministe** (compilation bornée,
  ≥ 2 titres, numéros contigus croissants, aucun match dans le corps du texte,
  découpage réparti) — échec → rejet, la valeur reste consultable mais n'est
  jamais appliquée automatiquement ;
- appel LLM **tracé** via la passerelle (``llm_calls`` : rôle, modèle, coût,
  latence, version de prompt — invariant observabilité) ; la clé
  d'idempotence/cache suit la convention des assistants webui (IDs + versions +
  digest du contexte, jamais le texte brut dans la clé) ;
- le JSON reçu n'est ni exécuté ni injecté tel quel : schéma pydantic strict
  (longueurs bornées) puis compilation validée par le parser.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.ingestion.parser import compile_chapter_regex
from factory.languages import parse_chapter_number
from factory.llm.gateway import LlmError, LlmGateway

SUGGEST_ROLE = "chapter_suggester"
CHAPTER_RULE_PROMPT_FILE = "chapter_rule.md"

# Échantillon envoyé au modèle : quelques dizaines de Ko suffisent à reconnaître
# le format des titres — le coût est négligeable (quelques appels par fichier).
SAMPLE_CHARS = 24_000

# Seuils de validation déterministe de la règle (E8).
MIN_MATCHES = 2
MAX_MATCHED_LINE_CHARS = 100
MIN_LAST_MATCH_RATIO = 0.25
MAX_EXAMPLES = 10


class ChapterRuleSuggestion(BaseModel):
    """Sortie structurée du modèle : la règle, pas le découpage."""

    pattern: str = Field(min_length=1, max_length=200)
    examples: list[str] = Field(default_factory=list, max_length=10)


@dataclass(frozen=True)
class ChapterRuleValidation:
    """Résultat de la validation déterministe d'une règle sur un texte."""

    pattern: str
    ok: bool
    reason: str | None
    match_count: int
    examples: tuple[str, ...] = ()


@dataclass(frozen=True)
class SuggestionOutcome:
    """Résultat de l'assistant : règle retenue ou motif de rejet."""

    pattern: str | None
    examples: tuple[str, ...]
    valid: bool
    reason: str | None
    match_count: int
    llm_call_id: int | None = None


def load_chapter_rule_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / CHAPTER_RULE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def chapter_rule_idempotency_key(sample: str, prompt_version: str) -> str:
    """Clé d'idempotence/cache : version de prompt + digest du contexte.

    Convention des assistants webui (synonymes) : le digest remplace le texte
    brut dans la clé (invariant 1). Un même fichier re-proposé ne relance pas
    le modèle.
    """
    digest = hashlib.sha256(sample.encode("utf-8")).hexdigest()[:16]
    return f"chapter-rule:{prompt_version}:{digest}"


def validate_chapter_rule(pattern: str, text: str) -> ChapterRuleValidation:
    """Valide une règle de titres de façon déterministe sur le texte complet.

    Conditions (toutes exigées) :
    - regex bornée, compilable, au moins un groupe (numéro) ;
    - ≥ ``MIN_MATCHES`` titres matchés, numéros tous lisibles ;
    - numéros strictement croissants **et contigus** après fusion des fragments
      adjacents de même numéro (comme le parser) — un trou serait fatal à
      l'ingestion, la règle serait donc inutilisable ;
    - aucun match sur une ligne trop longue (corps de paragraphe) ;
    - découpage réparti : le dernier titre tombe après ``MIN_LAST_MATCH_RATIO``
      du texte (la règle couvre le fichier, pas seulement son début).
    """
    try:
        compiled = compile_chapter_regex(pattern)
    except ValueError as exc:
        return ChapterRuleValidation(pattern, False, str(exc), 0)

    lines = text.split("\n")
    offset = 0
    matched_line_numbers: list[int] = []
    matched_texts: list[str] = []
    last_match_ratio = 0.0
    for line in lines:
        match = compiled.match(line)
        line_start = offset
        offset += len(line) + 1
        if match is None:
            continue
        stripped = line.strip()
        if len(stripped) > MAX_MATCHED_LINE_CHARS:
            return ChapterRuleValidation(
                pattern,
                False,
                f"match dans le corps du texte (ligne de {len(stripped)} caractères) : "
                f"{stripped[:60]!r}",
                len(matched_texts),
            )
        number = parse_chapter_number(match.group(1))
        if number is None:
            return ChapterRuleValidation(
                pattern,
                False,
                f"numéro de chapitre illisible : {match.group(1)!r}",
                len(matched_texts),
            )
        matched_line_numbers.append(number)
        matched_texts.append(stripped)
        last_match_ratio = line_start / max(len(text), 1)

    count = len(matched_texts)
    if count < MIN_MATCHES:
        return ChapterRuleValidation(
            pattern, False, f"moins de {MIN_MATCHES} titres matchés ({count})", count
        )

    merged: list[int] = []
    for number in matched_line_numbers:
        if merged and merged[-1] == number:
            continue  # fragments adjacents de même numéro, fusionnés par le parser
        merged.append(number)
    for prev, cur in zip(merged, merged[1:], strict=False):
        if cur != prev + 1:
            return ChapterRuleValidation(
                pattern,
                False,
                f"numéros non contigus ({prev} → {cur}) : un trou serait fatal à l'ingestion",
                count,
            )

    if last_match_ratio < MIN_LAST_MATCH_RATIO:
        return ChapterRuleValidation(
            pattern,
            False,
            f"découpage concentré en début de fichier "
            f"(dernier titre à {last_match_ratio:.0%} du texte)",
            count,
        )

    return ChapterRuleValidation(
        pattern, True, None, count, tuple(matched_texts[:MAX_EXAMPLES])
    )


async def suggest_chapter_rule(
    session: AsyncSession,
    gateway: LlmGateway,
    *,
    text: str,
    prompts_dir: str | Path,
    prompt_version: str,
) -> SuggestionOutcome:
    """Propose (et valide) une règle de titres pour un texte — un seul appel.

    Le modèle propose une regex ; la **validation déterministe** décide. Une
    réponse non exploitable (JSON hors schéma) ou une règle rejetée ne lèvent
    pas : le motif est renvoyé pour affichage, l'échelle de repli du parser
    (jamais 0 chapitre) reste le filet.
    """
    sample = text[:SAMPLE_CHARS]
    messages = [
        {"role": "system", "content": load_chapter_rule_prompt(prompts_dir, prompt_version)},
        {"role": "user", "content": json.dumps({"sample": sample}, ensure_ascii=False)},
    ]
    try:
        suggestion, call = await gateway.complete(
            session=session,
            role=SUGGEST_ROLE,
            messages=messages,
            schema=ChapterRuleSuggestion,
            idempotency_key=chapter_rule_idempotency_key(sample, prompt_version),
            prompt_version=prompt_version,
        )
    except LlmError as exc:
        return SuggestionOutcome(
            pattern=None,
            examples=(),
            valid=False,
            reason=f"réponse du modèle non exploitable : {exc}",
            match_count=0,
        )

    validation = validate_chapter_rule(suggestion.pattern, text)
    return SuggestionOutcome(
        pattern=validation.pattern,
        examples=validation.examples,
        valid=validation.ok,
        reason=validation.reason,
        match_count=validation.match_count,
        llm_call_id=call.id,
    )


__all__ = [
    "ChapterRuleSuggestion",
    "ChapterRuleValidation",
    "SuggestionOutcome",
    "SUGGEST_ROLE",
    "chapter_rule_idempotency_key",
    "load_chapter_rule_prompt",
    "suggest_chapter_rule",
    "validate_chapter_rule",
]
