"""Estimation de tokens par octets UTF-8 (modèle `plan_judge_batches`).

Deux octets UTF-8 par token — couvre le CJK mieux qu'un ratio en caractères.
Partagé par le découpage en sous-fenêtres de traduction (F-7) et le budget de
préfixe stable (D-8) : une seule estimation, jamais deux implémentations qui
divergeraient.
"""

from __future__ import annotations

#: Octets UTF-8 par token estimé.
UTF8_BYTES_PER_TOKEN = 2


def estimate_tokens(text: str) -> int:
    """Tokens estimés d'un texte (octets UTF-8 / 2, arrondi supérieur)."""
    if not text:
        return 0
    size = len(text.encode("utf-8"))
    return (size + UTF8_BYTES_PER_TOKEN - 1) // UTF8_BYTES_PER_TOKEN
