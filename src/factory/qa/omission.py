"""Détection d'omission par ratio de longueur (rapport d'audit SOTA, C2.3).

Principe (SEGALE, EMNLP 2025) : le ratio `longueur cible / longueur source` d'un
segment traduit est comparé à la **médiane de la fenêtre** — une omission laisse
une cible nettement plus courte que le rythme d'expansion observé partout ailleurs
dans la même fenêtre.

Avantage multilingue : la baseline est **auto-calibrée** par la fenêtre elle-même,
aucune table par paire de langues n'est nécessaire (contrairement à
`check_ratio`, qui garde des bornes absolues pour les extrêmes).

Deux garde-fous contre le bruit :
- les segments trop courts sont ignorés (un ratio y est volatile) ;
- un écart relatif **et** absolu est exigé (« nettement plus court »).
"""

from __future__ import annotations

from statistics import median

from factory.context.assembler import Window
from factory.models.qa import DeterministicCheck

# Ratio en deçà de `SUSPECT_FACTOR × médiane` → omission suspecte.
SUSPECT_FACTOR = 0.35
# Segments source plus courts que `MIN_SOURCE_CHARS` : ratio non exploitable.
MIN_SOURCE_CHARS = 20
# Écart absolu minimal (cible plus courte que la médiane attendue de ce seuil).
MIN_SHORTFALL_CHARS = 15

TRANSLATED_TYPES = ("dialogue", "narration", "poem", "system")


def _check(name: str, passed: bool, details: str | None = None) -> DeterministicCheck:
    return DeterministicCheck(name=name, passed=passed, details=details)


def check_omission(
    window: Window, translations: dict[str, str]
) -> DeterministicCheck:
    """Signale les segments dont la cible est anormalement courte vs la fenêtre.

    Retourne un contrôle `omission` : `passed=False` liste les segments suspects
    (omission probable — la réparation ciblée les re-traduit).
    """
    ratios: list[tuple[str, float, int, int]] = []  # (seg_id, ratio, src_len, tgt_len)
    for seg in window.segments:
        if seg.type.value not in TRANSLATED_TYPES:
            continue
        src_len = seg.char_count
        if src_len < MIN_SOURCE_CHARS:
            continue
        tgt_len = len(translations.get(seg.id, ""))
        ratios.append((seg.id, tgt_len / src_len, src_len, tgt_len))

    if len(ratios) < 2:
        return _check("omission", True)

    med = median(r for _s, r, _src, _tgt in ratios)
    if med <= 0:
        return _check("omission", True)

    suspects: list[str] = []
    for seg_id, ratio, src_len, tgt_len in ratios:
        expected = med * src_len
        shortfall = expected - tgt_len
        if ratio < SUSPECT_FACTOR * med and shortfall >= MIN_SHORTFALL_CHARS:
            suspects.append(
                f"{seg_id} (cible {tgt_len} car. vs attendu ~{expected:.0f}, "
                f"ratio {ratio:.2f} vs médiane {med:.2f})"
            )

    if suspects:
        return _check(
            "omission",
            False,
            "omission probable : " + " ; ".join(suspects[:5]),
        )
    return _check("omission", True)
