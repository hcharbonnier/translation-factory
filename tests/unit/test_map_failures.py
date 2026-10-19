"""Consolidation des échecs du map : étiquettes bornées, cause racine visible."""

from __future__ import annotations

from factory.prepass.map import _failure_details


def test_cause_unique_avec_effectif() -> None:
    failed = [("c0001", "HTTP 404 : model not found"), ("c0002", "HTTP 404 : model not found")]
    out = _failure_details(failed)
    assert out.startswith("c0001, c0002 — cause(s) : ")
    assert "« HTTP 404 : model not found » ×2 (c0001)" in out


def test_causes_multiples_triees_par_effectif() -> None:
    failed = [
        ("c0001", "timeout"),
        ("c0002", "schéma non conforme"),
        ("c0003", "schéma non conforme"),
        ("c0004", "timeout"),
        ("c0005", "schéma non conforme"),
    ]
    out = _failure_details(failed)
    first = out.index("« schéma non conforme » ×3 (c0002)")
    second = out.index("« timeout » ×2 (c0001)")
    assert first < second


def test_etiquettes_bornees() -> None:
    failed = [(f"c{i:04d}", "boom") for i in range(1, 61)]
    out = _failure_details(failed)
    assert "c0050" in out
    assert "c0051" not in out.split(" — cause(s) :")[0]
    assert "… (+10 autres)" in out


def test_causes_bornees_a_trois() -> None:
    failed = [(f"c{i:04d}", f"cause {i}") for i in range(1, 6)]
    out = _failure_details(failed)
    assert "« cause 1 » ×1 (c0001)" in out
    assert "« cause 4 »" not in out
    assert "… (+2 autre(s) cause(s))" in out


def test_cause_vide_ne_crash_pas() -> None:
    out = _failure_details([("c0001", "")])
    assert "c0001" in out
    assert "cause(s)" in out
