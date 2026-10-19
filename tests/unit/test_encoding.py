"""Tests du décodage déterministe des TXT (E1 du plan ingestion TXT).

Invariant : mêmes octets → même texte, quelle que soit la machine ; aucun
succès silencieux sur des déchets (IngestionError), jamais de mojibake accepté
sur les cas nominaux (CJK, cyrillique, latin).
"""

from __future__ import annotations

import pytest

from factory.ingestion.encoding import decode_text
from factory.ingestion.report import IngestionError

# Échantillons réalistes (≈ 0,5 à 2 ko) : en deçà, l'ambiguïté entre codecs
# mono-octet frères est un résidu connu et documenté.
FR = (
    "Chapitre 1 - L'éveil\n"
    + "Il ouvrit les yeux, très étonné par la lumière du matin. "
    "La chambre était petite, mais la fenêtre laissait passer un soleil doux, et il se "
    "demanda longtemps ce qu'il faisait là, tout éveillé si tôt. " * 8
)
RU = (
    "Глава 1 Начало\n"
    + "Он проснулся рано утром и выглянул в окно. Улица была пуста, "
    "лишь ветер гнал по мостовой сухие листья. " * 8
)
JA = "第一章 醒来\n" + "彼は目を覚ました。窓の外では、朝の光が静かに差し込んでいた。" * 8
ZH = "第一章 醒来\n" + "他睁开眼睛，发现自己躺在一张陌生的床上。窗外的光线很柔和。" * 8
ZHT = "第一章 醒來\n" + "他睜開眼睛，發現自己躺在一張陌生的床上。窗外的光線很柔和。" * 8


@pytest.mark.parametrize(
    ("text", "codec"),
    [
        (ZH, "gb18030"),
        (ZHT, "big5"),
        (JA, "shift_jis"),
        (JA, "euc_jp"),
        (RU, "cp1251"),
        (FR, "cp1252"),
    ],
)
def test_round_trip_exact(text: str, codec: str) -> None:
    """Chaque encodage source nominal est décodé sans aucune perte."""
    result = decode_text(text.encode(codec))
    assert result.text == text


def test_utf16_bom_round_trip() -> None:
    result = decode_text(ZH.encode("utf-16"))
    assert result.text == ZH


def test_utf8_sig_strips_bom() -> None:
    result = decode_text(FR.encode("utf-8-sig"))
    assert result.text == FR
    assert result.encoding == "utf-8-sig"


def test_utf8_plain() -> None:
    result = decode_text(FR.encode("utf-8"))
    assert result.text == FR
    assert result.encoding == "utf-8"


def test_empty_bytes() -> None:
    assert decode_text(b"").text == ""


def test_deterministic() -> None:
    raw = RU.encode("cp1251")
    first = decode_text(raw)
    second = decode_text(raw)
    assert first == second


def test_undecodable_bytes_raise() -> None:
    """Des octets indéchifbrables lèvent une erreur explicite (D-T4).

    Jamais un « chapitre de déchets » présenté comme un succès.
    """
    garbage = bytes(range(256)) * 4
    with pytest.raises(IngestionError):
        decode_text(garbage)


def test_corrupted_utf8_stays_exploitable() -> None:
    """Un UTF-8 légèrement corrompu reste exploitable (dernier recours).

    Branche « avertissement » : le texte reste lisible malgré quelques octets
    invalides — l'important est l'absence d'exception et l'absence de mojibake
    de masse.
    """
    raw = ("Chapitre 1\n" + "Texte parfaitement lisible. " * 30).encode("utf-8") + b"\x81\x8d"
    result = decode_text(raw)
    assert "Texte parfaitement lisible." in result.text
    assert result.text.count("\ufffd") <= 2
