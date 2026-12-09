"""API keys encrypted at rest (D-M3) - module `factory.llm.secrets`.

Rules (plan section 4):

1. **Never in clear**: neither in the database, nor in the logs, nor in `audit_log`, nor
   in `llm_calls`, nor in backups;
2. **Encryption at rest**: Fernet (`cryptography`), master key in
   `FACTORY_SECRET_KEY` (outside the repo) - a secret string of **at least
   32 characters** is required and the example values (`changeme...`) are
   **refused** (fail closed: never encryption under a published key);
   the Fernet key is derived from it deterministically with stretching
   (PBKDF2-HMAC-SHA256, CWE-916);
3. **No master key => no stored key**: `encrypt()` refuses;
   backends without authentication (local inference) remain usable;
4. **Rotation**: `key_cipher_id` identifies the master key that encrypted
   each row; rotation re-encrypts everything without changing the `config_version`
   (D-M4): no translation invalidated;
5. **Minimal API return**: `hint()` produces `...abcd` - never a re-read of
   the value (write "new value or absent"). Additional headers
   (`seal_headers`) follow the same rule: encrypted at rest,
   returned **only** as hints (`header_hints`).
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

#: Minimum length of the master key (documented contract, `.env.example`).
MIN_MASTER_KEY_LEN = 32

#: Refused example values: published in the repo, unusable in
#: production - accepting them silently would encrypt all API keys
#: under a key known to everyone.
_PLACEHOLDER_PREFIX = "changeme"

#: States of the master key (`master_key_state`): usable, absent, example
#: value refused, or too short. The three failure cases are distinguished
#: because a wrong "master key absent" (key present but invalid)
#: is a false diagnosis: the operator does not know what to fix.
MASTER_KEY_OK = "ok"
MASTER_KEY_MISSING = "missing"
MASTER_KEY_PLACEHOLDER = "placeholder"
MASTER_KEY_TOO_SHORT = "too_short"


class SecretError(RuntimeError):
    """Master key absent, invalid, or unreadable token (wrong key)."""


def master_key_state(secret: str | None = None) -> str:
    """State of the master key: `ok`, `missing`, `placeholder` or `too_short`.

    Distinguishes an **absent** key from a **present but invalid** key (example
    value or too short): the UI must be able to warn precisely, and a
    wrong "absent" message would send the operator looking in the wrong
    place (D-M3).
    """
    resolved = secret if secret is not None else _from_env()
    if not resolved:
        return MASTER_KEY_MISSING
    if resolved.lower().startswith(_PLACEHOLDER_PREFIX):
        return MASTER_KEY_PLACEHOLDER
    if len(resolved) < MIN_MASTER_KEY_LEN:
        return MASTER_KEY_TOO_SHORT
    return MASTER_KEY_OK


def master_key_problem(state: str, *, refused: str = "impossible d'enregistrer une clé API") -> str:
    """Explicit error message for a non-`ok` state (`refused`: the refused action)."""
    if state == MASTER_KEY_MISSING:
        return (
            f"clé maîtresse absente (FACTORY_SECRET_KEY) : {refused} — "
            "les backends sans authentification restent utilisables"
        )
    if state == MASTER_KEY_PLACEHOLDER:
        return (
            "clé maîtresse refusée : valeur d'exemple (`changeme…`) — générer une "
            f"chaîne aléatoire d'au moins {MIN_MASTER_KEY_LEN} caractères puis "
            f"redémarrer le serveur ({refused})"
        )
    return (
        f"clé maîtresse trop faible : au moins {MIN_MASTER_KEY_LEN} caractères requis — "
        f"rallonger FACTORY_SECRET_KEY puis redémarrer le serveur ({refused})"
    )


def _validated(secret: str) -> str:
    state = master_key_state(secret)
    if state != MASTER_KEY_OK:
        raise SecretError(master_key_problem(state))
    return secret


#: Derivation salt (fixed, domain separation): the derivation must remain
#: deterministic without side storage; strength comes from the iterations (CWE-916) -
#: a simple hash would leave a master key "passphrase" breakable
#: offline, Fernet token in hand (its HMAC then serves as a verification oracle).
_KDF_SALT = b"factory.llm.secrets.v1"
_KDF_ITERATIONS = 600_000


@lru_cache(maxsize=8)
def _master_bytes(secret: str) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), _KDF_SALT, _KDF_ITERATIONS
    )


def fernet_key(secret: str) -> bytes:
    """Fernet key derived from the master key (deterministic, 32 urlsafe bytes)."""
    import base64

    return base64.urlsafe_b64encode(_master_bytes(secret))


def cipher_id(secret: str) -> str:
    """Master key identifier: short fingerprint, non-reversible.

    Stored in `llm_backends.key_cipher_id`: says which key encrypted the
    row without revealing anything (rotation = re-encryption of the rows whose
    fingerprint no longer matches).
    """
    return hashlib.sha256(fernet_key(secret)).hexdigest()[:12]


def master_key(secret: str | None = None) -> bytes:
    """Current Fernet key. `SecretError` if absent or invalid.

    A weak or example master key is refused: better to store nothing
    than to encrypt under a publicly known key.
    """
    resolved = secret if secret is not None else _from_env()
    if not resolved:
        raise SecretError(master_key_problem(MASTER_KEY_MISSING))
    _validated(resolved)
    return fernet_key(resolved)


def _from_env() -> str:
    from factory.config import get_settings

    return get_settings().secret_key


def has_master_key(secret: str | None = None) -> bool:
    return master_key_state(secret) == MASTER_KEY_OK


def current_cipher_id() -> str | None:
    """Fingerprint of the current master key (`None` if absent or invalid)."""
    resolved = _from_env()
    return cipher_id(resolved) if resolved and has_master_key(resolved) else None


def encrypt(plain: str, secret: str | None = None) -> tuple[str, str]:
    """Encrypt an API key -> `(encrypted token, key_cipher_id)`."""
    key = master_key(secret)
    token = Fernet(key).encrypt(plain.encode("utf-8")).decode("ascii")
    return token, cipher_id(secret if secret is not None else _from_env())


def decrypt(token: str, secret: str | None = None, *, key_cipher_id: str | None = None) -> str:
    """Decrypt a token. `SecretError` if the master key does not match.

    `key_cipher_id` is checked when provided: a rotation not followed
    by a re-encryption is detected immediately, not at the first LLM call.
    """
    resolved = secret if secret is not None else _from_env()
    key = master_key(resolved)
    if key_cipher_id is not None and key_cipher_id != cipher_id(resolved):
        raise SecretError(
            "clé API chiffrée avec une autre clé maîtresse : rechiffrer (rotation) "
            "ou ressaisir la clé"
        )
    try:
        return Fernet(key).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretError("clé API illisible : mauvaise clé maîtresse ou jeton corrompu") from exc


def hint(plain: str) -> str:
    """Key hint (`...abcd`) for the UI - never the value itself.

    A value shorter **or equal** to the hint is never returned: `...`
    alone, otherwise the hint would reveal the whole value (D-M11).
    """
    if len(plain) <= 4:
        return "…"
    return f"…{plain[-4:]}"


def needs_rotation(row_cipher_id: str | None, secret: str | None = None) -> bool:
    """Was the row encrypted with a different master key than the current one?"""
    resolved = secret if secret is not None else _from_env()
    if not resolved:
        return False
    return row_cipher_id != cipher_id(resolved)


# ---------------------------------------------------------------------------
# Additional headers (`extra_headers`, D-M21): potentially carrying
# credentials (`Authorization`, `X-API-Key`, ...) - same regime as the API key.
# ---------------------------------------------------------------------------


def seal_headers(headers: dict[str, str]) -> dict[str, dict[str, str]]:
    """Seal the header values -> `{name: {enc, hint}}` - never in clear."""
    return {
        str(name): {"enc": encrypt(str(value))[0], "hint": hint(str(value))}
        for name, value in headers.items()
    }


def open_headers(sealed: Any) -> dict[str, str]:
    """Clear values for an outgoing call - never journaled nor returned.

    `SecretError` if a value is unreadable (other master key). The historical
    format (clear value) remains readable as is.
    """
    if not sealed:
        return {}
    opened: dict[str, str] = {}
    for name, spec in sealed.items():
        if isinstance(spec, dict) and isinstance(spec.get("enc"), str):
            opened[str(name)] = decrypt(spec["enc"])
        elif isinstance(spec, str) and spec:
            opened[str(name)] = spec
    return opened


def header_hints(sealed: Any) -> dict[str, str] | None:
    """API view: `{name: hint}` - never the value (D-M11)."""
    if not sealed:
        return None
    hints: dict[str, str] = {}
    for name, spec in sealed.items():
        if isinstance(spec, dict):
            value = spec.get("hint")
            hints[str(name)] = str(value) if isinstance(value, str) else "…"
        elif isinstance(spec, str) and spec:
            hints[str(name)] = hint(spec)
    return hints or None
