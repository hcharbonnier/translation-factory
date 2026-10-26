"""`llm/secrets.py` — chiffrement des clés API (D-M3, plan §4)."""

from __future__ import annotations

import hashlib

import pytest

from factory.llm import secrets as sec

MASTER = "master-secret-test-1234567890abcd"
OTHER = "another-master-secret-0987654321"


def test_encrypt_decrypt_roundtrip() -> None:
    token, cipher = sec.encrypt("sk-super-secret", MASTER)
    assert "sk-super-secret" not in token
    assert cipher == sec.cipher_id(MASTER)
    assert sec.decrypt(token, MASTER, key_cipher_id=cipher) == "sk-super-secret"


def test_token_is_not_reversible_without_key() -> None:
    token, _ = sec.encrypt("sk-super-secret", MASTER)
    assert "sk-super-secret" not in token
    assert "c2stc3VwZXItc2VjcmV0" not in token


def test_wrong_master_key_raises() -> None:
    token, _ = sec.encrypt("sk-super-secret", MASTER)
    with pytest.raises(sec.SecretError, match="illisible"):
        sec.decrypt(token, OTHER)


def test_cipher_id_identifies_the_master_key() -> None:
    assert sec.cipher_id(MASTER) == sec.cipher_id(MASTER)
    assert sec.cipher_id(MASTER) != sec.cipher_id(OTHER)
    assert len(sec.cipher_id(MASTER)) == 12


def test_decrypt_rejects_stale_cipher_id() -> None:
    token, _ = sec.encrypt("sk-super-secret", MASTER)
    with pytest.raises(sec.SecretError, match="autre clé maîtresse"):
        sec.decrypt(token, OTHER, key_cipher_id=sec.cipher_id(MASTER))
    with pytest.raises(sec.SecretError, match="autre clé maîtresse"):
        sec.decrypt(token, MASTER, key_cipher_id=sec.cipher_id(OTHER))


def test_hint_shows_only_tail() -> None:
    assert sec.hint("sk-abcdefghijklmno") == "…lmno"
    assert "sk-abcdefghijklmno" not in sec.hint("sk-abcdefghijklmno")


def test_hint_never_reveals_short_secrets() -> None:
    assert sec.hint("ab") == "…"
    assert sec.hint("") == "…"
    assert "ab" not in sec.hint("ab")
    # Une valeur de 4 caractères rendue par `…xxxx` serait la valeur entière :
    # l'indice ne se déclenche qu'au-delà de la longueur de la queue (D-M11).
    assert sec.hint("abcd") == "…"
    assert sec.hint("abcde") == "…bcde"


def test_master_key_derivation_is_stretched() -> None:
    """CWE-916 : la dérivation n'est pas un simple hachage (itérations PBKDF2)."""
    assert sec._KDF_ITERATIONS >= 600_000
    assert sec._master_bytes(MASTER) != hashlib.sha256(MASTER.encode("utf-8")).digest()


def test_encrypt_without_master_key_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: "")
    assert sec.has_master_key() is False
    with pytest.raises(sec.SecretError, match="clé maîtresse absente"):
        sec.encrypt("sk-super-secret")


def test_master_key_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)
    assert sec.has_master_key() is True
    token, cipher = sec.encrypt("sk-env")
    assert sec.decrypt(token, key_cipher_id=cipher) == "sk-env"


def test_needs_rotation() -> None:
    assert sec.needs_rotation(sec.cipher_id(MASTER), MASTER) is False
    assert sec.needs_rotation(sec.cipher_id(OTHER), MASTER) is True
    assert sec.needs_rotation(None, MASTER) is True


def test_placeholder_master_key_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: "changeme-generate-a-long-random-secret")
    assert sec.has_master_key() is False
    assert sec.current_cipher_id() is None
    with pytest.raises(sec.SecretError, match="exemple"):
        sec.encrypt("sk-super-secret")


def test_short_master_key_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: "short")
    assert sec.has_master_key() is False
    with pytest.raises(sec.SecretError, match="trop faible"):
        sec.encrypt("sk-super-secret")


def test_master_key_state_distinguishes_invalid_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un état précis par cas : l'UI doit pouvoir prévenir sans dire « absente » à tort."""
    monkeypatch.setattr(sec, "_from_env", lambda: "")
    assert sec.master_key_state() == sec.MASTER_KEY_MISSING
    monkeypatch.setattr(sec, "_from_env", lambda: "changeme-generate-a-long-random-secret")
    assert sec.master_key_state() == sec.MASTER_KEY_PLACEHOLDER
    monkeypatch.setattr(sec, "_from_env", lambda: "short-key")
    assert sec.master_key_state() == sec.MASTER_KEY_TOO_SHORT
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)
    assert sec.master_key_state() == sec.MASTER_KEY_OK
    # Une clé de 9 caractères (cas réel) est « trop courte », jamais « absente ».
    monkeypatch.setattr(sec, "_from_env", lambda: "9charkey!")
    assert sec.master_key_state() == sec.MASTER_KEY_TOO_SHORT


def test_master_key_problem_names_the_fix() -> None:
    """Chaque message d'échec dit quoi corriger — pas seulement « absente »."""
    assert "absente" in sec.master_key_problem(sec.MASTER_KEY_MISSING)
    assert "exemple" in sec.master_key_problem(sec.MASTER_KEY_PLACEHOLDER)
    short = sec.master_key_problem(sec.MASTER_KEY_TOO_SHORT)
    assert "trop faible" in short and str(sec.MIN_MASTER_KEY_LEN) in short


def test_headers_seal_open_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)
    sealed = sec.seal_headers({"Authorization": "Bearer sk-header-secret"})
    assert "sk-header-secret" not in str(sealed)
    assert sealed["Authorization"]["hint"] == "…cret"
    assert sec.open_headers(sealed) == {"Authorization": "Bearer sk-header-secret"}
    assert sec.header_hints(sealed) == {"Authorization": "…cret"}


def test_headers_hints_never_expose_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)
    sealed = sec.seal_headers({"Authorization": "Bearer sk-header-secret", "X-Org": "abc"})
    hints = sec.header_hints(sealed)
    assert hints is not None
    assert "sk-header-secret" not in str(hints)
    assert set(hints) == {"Authorization", "X-Org"}


def test_headers_legacy_plaintext_still_readable() -> None:
    assert sec.open_headers({"X-Org": "abc"}) == {"X-Org": "abc"}
    # Une valeur plus courte que l'indice n'est jamais révélée (D-M11).
    assert sec.header_hints({"X-Org": "abc"}) == {"X-Org": "…"}


def test_headers_wrong_master_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)
    sealed = sec.seal_headers({"Authorization": "Bearer sk-header-secret"})
    monkeypatch.setattr(sec, "_from_env", lambda: OTHER)
    with pytest.raises(sec.SecretError, match="illisible"):
        sec.open_headers(sealed)
