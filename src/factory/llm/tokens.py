"""Token estimation by UTF-8 bytes (model `plan_judge_batches`).

Two UTF-8 bytes per token - covers CJK better than a character ratio.
Shared by the translation sub-window splitting (F-7) and the stable-prefix
budget (D-8): a single estimate, never two implementations that
would diverge.
"""

from __future__ import annotations

#: UTF-8 bytes per estimated token.
UTF8_BYTES_PER_TOKEN = 2


def estimate_tokens(text: str) -> int:
    """Estimated tokens of a text (UTF-8 bytes / 2, rounded up)."""
    if not text:
        return 0
    size = len(text.encode("utf-8"))
    return (size + UTF8_BYTES_PER_TOKEN - 1) // UTF8_BYTES_PER_TOKEN
