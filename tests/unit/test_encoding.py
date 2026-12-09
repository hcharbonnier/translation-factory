"""Tests of deterministic TXT decoding (E1 of the TXT ingestion plan).

Invariant: same bytes -> same text, whatever the machine; no silent
success on garbage (IngestionError), never mojibake accepted
on the nominal cases (CJK, Cyrillic, Latin).
"""

from __future__ import annotations

import pytest

from factory.ingestion.encoding import decode_text
from factory.ingestion.report import IngestionError

# Realistic samples (~0.5 to 2 KB): below that, the ambiguity between sibling
# single-byte codecs is a known and documented residue.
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
    """Each nominal source encoding is decoded without any loss."""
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
    """Undecodable bytes raise an explicit error (D-T4).

    Never a "garbage chapter" presented as a success.
    """
    garbage = bytes(range(256)) * 4
    with pytest.raises(IngestionError):
        decode_text(garbage)


def test_corrupted_utf8_stays_exploitable() -> None:
    """A slightly corrupted UTF-8 stays usable (last resort).

    "Warning" branch: the text stays readable despite a few invalid
    bytes - the important thing is the absence of exception and the absence of mass
    mojibake.
    """
    raw = ("Chapitre 1\n" + "Texte parfaitement lisible. " * 30).encode("utf-8") + b"\x81\x8d"
    result = decode_text(raw)
    assert "Texte parfaitement lisible." in result.text
    assert result.text.count("\ufffd") <= 2
