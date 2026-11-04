"""Détection d'omission par ratio de longueur (rapport d'audit SOTA, C2.3).

Principe (SEGALE, EMNLP 2025) : le ratio `longueur cible / longueur source` d'un
segment traduit est comparé à la **médiane de sa strate de type de segment**
(poème, système, dialogue, narration n'ont pas le même profil d'expansion) — une
omission laisse une cible nettement plus courte que le rythme observé ailleurs
dans la même fenêtre, même strate.

Avantage multilingue : la baseline est **auto-calibrée** par la fenêtre elle-même,
aucune table par paire de langues n'est nécessaire (contrairement à
`check_ratio`, qui garde des bornes absolues pour les extrêmes).

Garde-fous contre le bruit :
- les segments source trop courts sont ignorés (un ratio y est volatile) — seuil
  par profil de **langue source** (`LanguageProfile.min_omission_chars`) ;
- les cibles vides sont exclues du calcul de médiane et signalées **directement**
  (une cible vide est une omission certaine : elle ne doit pas déprimer la
  baseline ni faire passer la fenêtre en silence) ;
- une strate de moins de `MIN_STRATUM_SIZE` segments exploitables retombe sur la
  médiane globale (documenté : strate trop petite, médiane non fiable) ;
- un écart relatif **et** absolu est exigé (« nettement plus court »).

`segment_ids` porte les IDs stables des segments suspects (invariant 1) : la
réparation ciblée les re-traduit ; `details` reste lisible.
"""

from __future__ import annotations

from statistics import median

from factory.context.assembler import Window
from factory.languages import get_profile
from factory.models.qa import CheckSeverity, DeterministicCheck

# Ratio en deçà de `SUSPECT_FACTOR × médiane` → omission suspecte.
SUSPECT_FACTOR = 0.35
# Écart absolu minimal (cible plus courte que la médiane attendue de ce seuil).
MIN_SHORTFALL_CHARS = 15
# Taille minimale d'une strate de type de segment pour servir de baseline ;
# en deçà, repli sur la médiane globale de la fenêtre.
MIN_STRATUM_SIZE = 3

TRANSLATED_TYPES = ("dialogue", "narration", "poem", "system", "title")


def _check(
    name: str,
    passed: bool,
    details: str | None = None,
    segment_ids: list[str] | None = None,
) -> DeterministicCheck:
    # Contrôle non calibré (lot B-6) : `warning` — visible, jamais réparé seul.
    return DeterministicCheck(
        name=name,
        passed=passed,
        details=details,
        segment_ids=segment_ids or [],
        severity=CheckSeverity.WARNING,
    )


def check_omission(
    window: Window, translations: dict[str, str], source_language: str = "zh-s"
) -> DeterministicCheck:
    """Signale les segments dont la cible est anormalement courte vs la fenêtre.

    Baseline par strate de type de segment (médiane de la strate si elle compte
    au moins `MIN_STRATUM_SIZE` segments exploitables, médiane globale sinon).
    Les cibles vides sont suspectes d'emblée. Retourne un contrôle `omission` :
    `passed=False` liste les segments suspects dans `segment_ids` (IDs stables —
    réparation ciblée) et dans `details` (lisible).
    """
    min_source_chars = get_profile(source_language).min_omission_chars
    strata: dict[str, list[tuple[str, float, int, int]]] = {}
    empty_ids: list[str] = []
    for seg in window.segments:
        if seg.type.value not in TRANSLATED_TYPES:
            continue
        src_len = seg.char_count
        if src_len <= 0:
            continue
        tgt_len = len(translations.get(seg.id, ""))
        if tgt_len == 0:
            empty_ids.append(seg.id)
            continue
        if src_len < min_source_chars:
            continue
        strata.setdefault(seg.type.value, []).append((seg.id, tgt_len / src_len, src_len, tgt_len))

    items = [item for stratum in strata.values() for item in stratum]
    if len(items) < 2 and not empty_ids:
        return _check("omission", True)

    global_med = median(r for _s, r, _src, _tgt in items) if items else 0.0
    baselines = {
        stype: median(r for _s, r, _src, _tgt in stratum)
        for stype, stratum in strata.items()
        if len(stratum) >= MIN_STRATUM_SIZE
    }
    effective = {stype: baselines.get(stype, global_med) for stype in strata}
    if any(med <= 0 for med in effective.values()):
        # Jamais de passage silencieux : une baseline inexploitable est un échec
        # déterministe, pas une acceptation (segments vides majoritaires, etc.).
        return _check("omission", False, "omission : médiane de ratio non exploitable (<= 0)")

    suspects: dict[str, str] = {}
    for seg_id in empty_ids:
        suspects[seg_id] = "cible vide"
    for stype, stratum in strata.items():
        med = effective[stype]
        for seg_id, ratio, src_len, tgt_len in stratum:
            expected = med * src_len
            shortfall = expected - tgt_len
            if ratio < SUSPECT_FACTOR * med and shortfall >= MIN_SHORTFALL_CHARS:
                suspects[seg_id] = (
                    f"cible {tgt_len} car. vs attendu ~{expected:.0f}, "
                    f"ratio {ratio:.2f} vs médiane {med:.2f}"
                )

    ordered = [s.id for s in window.segments if s.id in suspects]
    if ordered:
        entries = [f"{seg_id} ({suspects[seg_id]})" for seg_id in ordered]
        details = "omission probable : " + " ; ".join(entries[:5])
        if len(entries) > 5:
            details += f" (+{len(entries) - 5} autre(s))"
        return _check(
            "omission",
            False,
            details,
            ordered,
        )
    return _check("omission", True)
