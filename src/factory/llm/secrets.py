"""Clés API chiffrées au repos (D-M3) — module `factory.llm.secrets`.

Règles (plan §4) :

1. **Jamais en clair** : ni en base, ni dans les logs, ni dans `audit_log`, ni
   dans `llm_calls`, ni dans les sauvegardes ;
2. **Chiffrement au repos** : Fernet (`cryptography`), clé maîtresse dans
   `FACTORY_SECRET_KEY` (hors dépôt) — une chaîne secrète d'**au moins
   32 caractères** est exigée et les valeurs d'exemple (`changeme…`) sont
   **refusées** (fail closed : jamais de chiffrement sous une clé publiée) ;
   la clé Fernet en est dérivée de façon déterministe avec étirement
   (PBKDF2-HMAC-SHA256, CWE-916) ;
3. **Pas de clé maîtresse ⇒ pas de clé stockée** : `encrypt()` refuse ;
   les backends sans authentification (inférence locale) restent utilisables ;
4. **Rotation** : `key_cipher_id` identifie la clé maîtresse ayant chiffré
   chaque ligne ; la rotation rechiffre tout sans changer la `config_version`
   (D-M4) : aucune traduction invalidée ;
5. **Retour API minimal** : `hint()` produit `…abcd` — jamais de relecture de
   la valeur (écriture « nouvelle valeur ou absent »). Les en-têtes
   additionnels (`seal_headers`) suivent la même règle : chiffrés au repos,
   rendus **uniquement** en indices (`header_hints`).
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

#: Longueur minimale de la clé maîtresse (contrat documenté, `.env.example`).
MIN_MASTER_KEY_LEN = 32

#: Valeurs d'exemple refusées : publiées dans le dépôt, inutilisables en
#: production — les accepter silencieusement chiffrerait toutes les clés API
#: sous une clé connue de tous.
_PLACEHOLDER_PREFIX = "changeme"

#: États de la clé maîtresse (`master_key_state`) : utilisable, absente, valeur
#: d'exemple refusée, ou trop courte. Les trois cas d'échec sont distingués
#: parce qu'un « clé maîtresse absente » à tort (clé présente mais invalide)
#: est un diagnostic faux : l'opérateur ne sait pas quoi corriger.
MASTER_KEY_OK = "ok"
MASTER_KEY_MISSING = "missing"
MASTER_KEY_PLACEHOLDER = "placeholder"
MASTER_KEY_TOO_SHORT = "too_short"


class SecretError(RuntimeError):
    """Clé maîtresse absente, invalide, ou jeton illisible (mauvaise clé)."""


def master_key_state(secret: str | None = None) -> str:
    """État de la clé maîtresse : `ok`, `missing`, `placeholder` ou `too_short`.

    Distingue une clé **absente** d'une clé **présente mais invalide** (valeur
    d'exemple ou trop courte) : l'UI doit pouvoir prévenir précisément, et un
    message « absente » à tort enverrait l'opérateur chercher au mauvais
    endroit (D-M3).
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
    """Message d'erreur explicite pour un état non `ok` (`refused` : l'action refusée)."""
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


#: Sel de dérivation (fixe, séparation de domaine) : la dérivation doit rester
#: déterministe sans stockage annexe, la force vient des itérations (CWE-916) —
#: un simple hachage laisserait une clé maîtresse « phrase secrète » cassable
#: hors ligne, jeton Fernet en main (son HMAC sert alors d'oracle de vérif).
_KDF_SALT = b"factory.llm.secrets.v1"
_KDF_ITERATIONS = 600_000


@lru_cache(maxsize=8)
def _master_bytes(secret: str) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), _KDF_SALT, _KDF_ITERATIONS
    )


def fernet_key(secret: str) -> bytes:
    """Clé Fernet dérivée de la clé maîtresse (déterministe, 32 octets urlsafe)."""
    import base64

    return base64.urlsafe_b64encode(_master_bytes(secret))


def cipher_id(secret: str) -> str:
    """Identifiant de la clé maîtresse : empreinte courte, non réversible.

    Stockée dans `llm_backends.key_cipher_id` : dit quelle clé a chiffré la
    ligne sans rien révéler (rotation = rechiffrement des lignes dont
    l'empreinte ne correspond plus).
    """
    return hashlib.sha256(fernet_key(secret)).hexdigest()[:12]


def master_key(secret: str | None = None) -> bytes:
    """Clé Fernet courante. `SecretError` si absente ou invalide.

    Une clé maîtresse faible ou d'exemple est refusée : mieux vaut ne rien
    stocker que de chiffrer sous une clé publiquement connue.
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
    """Empreinte de la clé maîtresse courante (`None` si absente ou invalide)."""
    resolved = _from_env()
    return cipher_id(resolved) if resolved and has_master_key(resolved) else None


def encrypt(plain: str, secret: str | None = None) -> tuple[str, str]:
    """Chiffre une clé API → `(jeton chiffré, key_cipher_id)`."""
    key = master_key(secret)
    token = Fernet(key).encrypt(plain.encode("utf-8")).decode("ascii")
    return token, cipher_id(secret if secret is not None else _from_env())


def decrypt(token: str, secret: str | None = None, *, key_cipher_id: str | None = None) -> str:
    """Déchiffre un jeton. `SecretError` si la clé maîtresse ne correspond pas.

    `key_cipher_id` est vérifié quand il est fourni : une rotation non suivie
    d'un rechiffrement est détectée immédiatement, pas au premier appel LLM.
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
    """Indice de clé (`…abcd`) pour l'UI — jamais la valeur elle-même.

    Une valeur plus courte **ou égale** à l'indice n'est jamais rendue : `…`
    seul, sinon l'indice révélerait toute la valeur (D-M11).
    """
    if len(plain) <= 4:
        return "…"
    return f"…{plain[-4:]}"


def needs_rotation(row_cipher_id: str | None, secret: str | None = None) -> bool:
    """La ligne a-t-elle été chiffrée avec une autre clé maîtresse que la courante ?"""
    resolved = secret if secret is not None else _from_env()
    if not resolved:
        return False
    return row_cipher_id != cipher_id(resolved)


# ---------------------------------------------------------------------------
# En-têtes additionnels (`extra_headers`, D-M21) : potentiellement porteurs de
# credentials (`Authorization`, `X-API-Key`, …) — même régime que la clé API.
# ---------------------------------------------------------------------------


def seal_headers(headers: dict[str, str]) -> dict[str, dict[str, str]]:
    """Scelle les valeurs d'en-têtes → `{nom: {enc, hint}}` — jamais en clair."""
    return {
        str(name): {"enc": encrypt(str(value))[0], "hint": hint(str(value))}
        for name, value in headers.items()
    }


def open_headers(sealed: Any) -> dict[str, str]:
    """Valeurs en clair pour un appel sortant — jamais journalisées ni rendues.

    `SecretError` si une valeur est illisible (autre clé maîtresse). Le format
    historique (valeur en clair) reste lisible tel quel.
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
    """Vue API : `{nom: indice}` — jamais la valeur (D-M11)."""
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
