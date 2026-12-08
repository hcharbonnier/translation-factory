"""Logique des sondes M sur corpus synthétique contrôlé (V-5)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factory.cli import app, probe_app
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.evaluation import probe_report, probes
from factory.models.bible import Bible, Entity, EntityType, SegmentRisk, TermDecision
from factory.models.ir import Segment, SegmentType
from factory.prepass import reduce


def _mention(form: str) -> reduce._Mention:
    return reduce._Mention(form=form, type=EntityType.CHARACTER, chapter=1, role="mention")


def _window(chapter: int, segment_type: SegmentType = SegmentType.NARRATION) -> Window:
    segment = Segment(
        id=f"s{chapter}",
        chapter_index=chapter,
        index=1,
        source_text="texte",
        source_hash="h" * 64,
        char_count=5,
        type=segment_type,
    )
    return Window(work_id="w1", chapter_index=chapter, segments=(segment,))


def _segment(chapter: int, segment_type: SegmentType, *, index: int) -> Segment:
    return Segment(
        id=f"s{chapter}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text="texte",
        source_hash="h" * 64,
        char_count=5,
        type=segment_type,
    )


def test_variant_cap_residual_zero_without_silent_cap() -> None:
    """D-3 : la sonde mesure le reliquat — le plan de lots couvre tous les candidats."""
    groups = {
        "han": [_mention("Han")] * 5,
        "hannah": [_mention("Hannah")] * 3,
        "han solo": [_mention("Han Solo")],
    }
    result = probes.probe_variant_cap(groups)

    assert result.verdict == "ok"
    assert result.value == 0.0
    assert result.detail["residual"] == 0
    assert result.detail["residual_pairs"] == []
    assert probes.probe_variant_cap(groups).to_dict() == result.to_dict()


def test_variant_cap_alerts_when_pairs_escape_the_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un plafond qui revient (paires hors lots) réveille la sonde (reliquat > 0)."""
    groups = {
        "名000": [_mention("名000")],
        "名000号": [_mention("名000号")],
        "名001": [_mention("名001")],
        "名001号": [_mention("名001号")],
    }

    def capped(candidates: list, *, batch_size: int = 10) -> list:
        return [candidates[:1]]

    monkeypatch.setattr(reduce, "variant_batch_plan", capped)

    result = probes.probe_variant_cap(groups)

    assert result.verdict == "alert"
    assert result.detail["residual"] == 1
    assert result.detail["max_freq_residual"] == 1


def test_variant_cap_min_len_threads_profile_threshold() -> None:
    """La sonde mesure le même ensemble que le réducteur : `min_len` est porté.

    Sans ce seuil, `resolve_variants` (profil `TermRules.variant_min_len`) et la
    sonde (défaut) mesurent deux ensembles de candidats différents.
    """
    groups = {
        "han": [_mention("Han")] * 2,
        "hannah han": [_mention("Hannah Han")],
    }

    assert probes.probe_variant_cap(groups).n == 1
    assert probes.probe_variant_cap(groups, min_len=4).n == 0


def test_hard_window_rate_and_causes() -> None:
    bible = Bible(
        work_id="w1",
        version=1,
        risks=[SegmentRisk(segment_id="s3", note="risque", chapter_index=3)],
    )
    windows = [
        _window(1),
        _window(2, SegmentType.POEM),
        _window(3, SegmentType.SYSTEM),
        _window(4),
    ]

    result = probes.probe_hard_window_rate(windows, bible)

    assert result.value == 0.5
    assert result.verdict == "ok"
    assert result.detail["causes"] == {
        "type": 1,
        "risk_note": 0,
        "both": 1,
        "below_share": 0,
    }
    assert result.detail["shares"] == [1.0, 1.0]


def test_hard_window_rate_counts_isolated_hard_segment_below_share() -> None:
    """F-9 : un segment dur isolé sous le seuil n'est pas une fenêtre escaladée."""
    bible = Bible(work_id="w1", version=1)
    segments = [
        _segment(1, SegmentType.POEM, index=1),
        *[_segment(1, SegmentType.NARRATION, index=i) for i in range(2, 11)],
    ]
    window = probes.Window(work_id="w1", chapter_index=1, segments=tuple(segments))

    result = probes.probe_hard_window_rate([window], bible)

    assert result.value == 0.0
    assert result.detail["causes"] == {
        "type": 0,
        "risk_note": 0,
        "both": 0,
        "below_share": 1,
    }
    assert result.detail["shares"] == []


def test_hard_window_rate_alerts_above_threshold_and_skips_empty_input() -> None:
    result = probes.probe_hard_window_rate([_window(1, SegmentType.POEM)], Bible(work_id="w1", version=1))
    assert result.verdict == "alert"

    empty = probes.probe_hard_window_rate([], Bible(work_id="w1", version=1))
    assert empty.verdict == "skipped"
    assert empty.value is None


def test_typography_delta_counts_real_changes_and_skips_empty_input() -> None:
    result = probes.probe_typography_delta(
        [
            ("s1", "Quoi?", "Quoi\u202f?"),
            ("s2", "Quoi?", "Quoi?"),
        ],
        "fr",
    )

    assert result.value == 0.5
    assert result.detail["changed"] == ["s2"]
    assert probes.probe_typography_delta([], "fr").verdict == "skipped"


# ---------------------------------------------------------------------------
# ratio_calibration (V-7, H5) : loi connue, bornes réelles, faux positifs.
# ---------------------------------------------------------------------------


def _pair_records(ratios: list[float], source_language: str = "zh-s", target_language: str = "en"):
    """Enregistrements (source_chars, target_chars, src, tgt) de ratios exacts."""
    return [
        (100, max(1, round(100 * ratio)), source_language, target_language)
        for ratio in ratios
    ]


def test_ratio_calibration_known_law_quantiles() -> None:
    """Loi connue : ratios en suite arithmétique — les quantiles 1 %/99 % sont
    ceux de l'interpolation linéaire, pas d'une approximation silencieuse."""
    ratios = [1.0 + 0.1 * i for i in range(100)]  # 1.00, 1.01, …, 10.90
    result = probes.probe_ratio_calibration(_pair_records(ratios))

    family = result.detail["families"]["cjk"]
    assert family["n"] == 100
    assert math.isclose(family["q01"], 1.0 + 0.99 * 0.1, abs_tol=1e-6)
    assert math.isclose(family["q99"], 1.0 + 98.01 * 0.1, abs_tol=1e-6)


def test_ratio_calibration_human_translations_all_in_bounds() -> None:
    """Corpus humain dans les bornes actuelles : aucun faux positif, verdict ok."""
    result = probes.probe_ratio_calibration(_pair_records([2.0] * 20))

    assert result.verdict == "ok"
    assert result.value == 0.0
    assert result.detail["flagged_current"] == 0
    assert result.n == 20


def test_ratio_calibration_flags_are_false_positives_and_alerts() -> None:
    """Toute traduction humaine signalée est un faux positif : > 5 % ⇒ alert, la sonde
    propose les bornes par famille sans jamais les muter ; au-delà des bornes
    de famille du script source (B-9 : han (0.5, 6.0)), c'est un défaut visible
    du contrôle réel."""
    result = probes.probe_ratio_calibration(
        _pair_records([2.0] * 10 + [0.2, 7.0])
    )

    assert result.verdict == "alert"
    assert math.isclose(result.value, 2 / 12, abs_tol=1e-9)
    assert result.detail["flagged_current"] == 2
    assert set(result.detail["proposed_bounds"]) == {"cjk"}
    assert result.detail["false_positive_rate_proposed"] >= 0.0


def test_ratio_calibration_uses_the_real_check_ratio_bounds() -> None:
    """La sonde réutilise le contrôle réel : la paire du corpus décide, pas une
    copie des règles. B-9 : sur paire non calibrée, le repli n'est plus
    (0.5, 3.0) mais les bornes de famille du script source + médiane de
    fenêtre — le ratio 3,5 zh→en (le faux positif massif de H5, 20/20
    chapitres) n'est plus signalé ; un aberrant hors famille l'est toujours."""
    in_fr = probes.probe_ratio_calibration([(100, 350, "zh-s", "fr")])
    assert in_fr.detail["flagged_current"] == 0, "calibré zh→fr : 3,5 ∈ (0.5, 4.0)"

    uncalibrated = probes.probe_ratio_calibration([(100, 350, "zh-s", "en")])
    assert uncalibrated.detail["flagged_current"] == 0, (
        "B-9 : 3,5 zh→en ∈ bornes de famille han (0.5, 6.0) — plus de faux positif"
    )

    aberrant = probes.probe_ratio_calibration([(100, 900, "zh-s", "en")])
    assert aberrant.detail["flagged_current"] == 1, "9,0 reste hors bornes de famille"


def test_ratio_calibration_skipped_without_data() -> None:
    """Règle anti-faux-vert : sans corpus, la sonde ne valide rien."""
    result = probes.probe_ratio_calibration([])
    assert result.verdict == "skipped"
    assert result.value is None


def test_ratio_calibration_groups_by_script_family() -> None:
    """Les quantiles sont groupés par famille de scripts, jamais globaux."""
    result = probes.probe_ratio_calibration(
        _pair_records([2.0] * 5) + _pair_records([0.8] * 5, "en", "fr")
    )
    assert set(result.detail["families"]) == {"cjk", "latin"}
    assert result.detail["families"]["cjk"]["q01"] == 2.0
    assert result.detail["families"]["latin"]["q99"] == 0.8


def test_ratio_records_from_jsonl_roundtrip(tmp_path: Path) -> None:
    """La sonde consomme le JSONL de V-11 tel quel — seul pont documenté."""
    path = tmp_path / "parallel.jsonl"
    rows = [
        {
            "chapter": 1,
            "source_chars": 200,
            "target_chars": 400,
            "source_paragraphs": 4,
            "target_paragraphs": 6,
            "source_language": "zh-s",
            "target_language": "en",
        },
        {
            "chapter": 2,
            "source_chars": 100,
            "target_chars": 250,
            "source_paragraphs": 2,
            "target_paragraphs": 3,
            "source_language": "zh-s",
            "target_language": "en",
        },
    ]
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    records = probes.ratio_records_from_jsonl(path)
    assert records == [
        (200, 400, "zh-s", "en"),
        (100, 250, "zh-s", "en"),
    ]
    assert probes.probe_ratio_calibration(records).n == 2


# ---------------------------------------------------------------------------
# copy-of-source (V-13, H11) : banc FP/FN des contrôles génériques à seuil.
# ---------------------------------------------------------------------------


def _v13_pairs(n: int = 8) -> list[tuple[str, str, str]]:
    """Paires synthétiques zh→en : de **vraies** traductions (négatifs réels simulés)."""
    pairs: list[tuple[str, str, str]] = []
    for i in range(n):
        zh = (
            f"他走进第{i}座展厅，看到了一件古老的青铜器，心中感慨不已，"
            "停下了脚步仔细端详那斑驳的纹路。"
        )
        en = (
            f"He stepped into exhibit hall {i} and paused before an ancient bronze "
            "vessel, struck by its age, studying its mottled patterns carefully."
        )
        pairs.append((zh, en, "en"))
    return pairs


def test_copy_of_source_probe_ok_on_real_translations() -> None:
    """Banc V-13 sain : vraies traductions sans signalement, copies toutes
    rattrapées, témoin court laissé en paix → verdict ok."""
    result = probes.probe_copy_of_source(_v13_pairs())
    assert result.verdict == "ok"
    assert result.value == 0.0
    per = result.detail["per_control"]
    assert per["copy_of_source"]["fn"] == 0, "cible = source doit toujours être signalée"
    assert per["target_script"]["fn"] == 0
    assert result.detail["negatives"] == 8
    assert result.detail["positives"] == 8
    assert result.detail["witness"]["ok"] is True
    measured = probes.generic._lingua_detector()[0] is not None
    assert result.detail["target_language_id_measured"] is measured


def test_copy_of_source_probe_alerts_on_false_positives() -> None:
    """Une « traduction » qui copie le source n'est pas un négatif : signalée
    comme faux positif → FP au-dessus du seuil ⇒ alert."""
    copied = _v13_pairs(6)[0][0]
    bad = (copied, copied, "en")  # cible = source glissée parmi les négatifs
    result = probes.probe_copy_of_source(_v13_pairs(6) + [bad])
    assert result.verdict == "alert"
    per = result.detail["per_control"]
    assert per["copy_of_source"]["fp"] == 1
    assert per["target_script"]["fp"] == 1


def test_copy_of_source_probe_alerts_on_false_negatives() -> None:
    """Seuil impossible (101 %) : les copies passent inaperçues — tout
    non-signalement d'un positif fabriqué est un faux négatif ⇒ alert."""
    result = probes.probe_copy_of_source(_v13_pairs(4), copy_ratio=101.0)
    assert result.verdict == "alert"
    assert result.detail["per_control"]["copy_of_source"]["fn"] == 4
    assert result.detail["per_control"]["target_script"]["fn"] == 0, (
        "le banc isole le contrôle fautif : le script, lui, rattrape les copies"
    )


def test_copy_of_source_probe_skipped_without_records() -> None:
    """Règle anti-faux-vert : sans corpus réel, la sonde ne valide rien."""
    result = probes.probe_copy_of_source([])
    assert result.verdict == "skipped"
    assert result.value is None
    assert result.n == 0


_V13_LATIN_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "v13-latin-copy-corpus.jsonl"
)


def _v13_latin_rows() -> list[dict[str, object]]:
    with _V13_LATIN_FIXTURE.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def test_v13_latin_fixture_is_ascii_lf_only() -> None:
    """The fixture travels through git/CI as plain ASCII with LF endings."""
    data = _V13_LATIN_FIXTURE.read_bytes()
    assert data, "fixture must not be empty"
    assert b"\r" not in data, "fixture must be LF-only"
    assert all(byte < 128 for byte in data), "fixture must be ASCII"


def test_copy_of_source_probe_latin_copy_corpus_detected_and_monotone() -> None:
    """Latin->latin (fr->en): the language-neutral signal tracks the controlled
    copy ratio and the verbatim copy is caught, without any source-script
    assumption (the historical gap of V-13)."""
    rows = _v13_latin_rows()
    assert [row["copy_ratio"] for row in rows] == [0.0, 0.25, 0.5, 1.0]
    result = probes.probe_copy_of_source(
        [
            (str(row["source"]), str(row["target"]), str(row["target_language"]))
            for row in rows
        ]
    )
    assert result.verdict == "alert"
    per = result.detail["per_control"]["copy_of_source"]
    assert per["fp"] == 1, "only the verbatim copy is a false negative of the bench"
    assert per["fp_sample"] == ["probe.v13.00003"]
    similarities = [float(value) for value in result.detail["copy_similarity"]]
    for low, high in zip(similarities, similarities[1:], strict=False):
        assert high > low + 1e-6, (
            "copy ratios 0/25/50/100 must yield strictly increasing similarity"
        )
    threshold = probes.generic.DEFAULT_COPY_OF_SOURCE_RATIO
    assert sum(value >= threshold for value in similarities) == 1, (
        "only the verbatim copy reaches the 90.0 threshold"
    )
    assert similarities[3] >= threshold
    # Informative field only: the existing report/CLI path stays JSON-safe.
    decoded = json.loads(json.dumps(result.to_dict()))
    assert decoded["detail"]["copy_similarity"] == similarities


def test_copy_of_source_target_script_guard_is_additive_for_zh_en(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The latin-only guard must not disable `target_script` on zh->en.

    Before the guard, the fabricated Chinese positive was evaluated by
    `target_script` and detected (fn = 0). After the guard it is still
    evaluated, and disabling the guard on the same corpus yields identical
    per-control counts: the change is strictly additive.
    """
    pairs = _v13_pairs(4)
    assert probes._target_script_detectable(_v13_pairs(1)[0][0], "en") is True
    assert probes._target_script_detectable(str(_v13_latin_rows()[0]["source"]), "en") is False
    after = probes.probe_copy_of_source(pairs)
    monkeypatch.setattr(probes, "_target_script_detectable", lambda source, language: True)
    before = probes.probe_copy_of_source(pairs)
    after_ts = after.detail["per_control"]["target_script"]
    before_ts = before.detail["per_control"]["target_script"]
    assert after_ts == before_ts, "guard must be strictly additive for script-distinct pairs"
    assert after_ts["fn"] == 0, "zh->en fabricated copies stay detected by target_script"


def test_copy_of_source_probe_latin_zero_copy_passes_full_copy_alerts() -> None:
    """The independent translation passes; the verbatim source copy alerts."""
    rows = {str(row["label"]): row for row in _v13_latin_rows()}
    zero = rows["correct_translation_0"]
    full = rows["verbatim_copy_100"]
    zero_result = probes.probe_copy_of_source(
        [(str(zero["source"]), str(zero["target"]), str(zero["target_language"]))]
    )
    full_result = probes.probe_copy_of_source(
        [(str(full["source"]), str(full["target"]), str(full["target_language"]))]
    )
    threshold = probes.generic.DEFAULT_COPY_OF_SOURCE_RATIO
    assert zero_result.verdict == "ok"
    assert zero_result.detail["per_control"]["copy_of_source"]["fp"] == 0
    assert zero_result.detail["copy_similarity"][0] < threshold
    assert full_result.verdict == "alert"
    assert full_result.detail["per_control"]["copy_of_source"]["fp"] == 1
    assert full_result.detail["copy_similarity"][0] == 100.0


# ---------------------------------------------------------------------------
# judge_agreement (V-8, H9) : désaccord inter-passes — dépend de V-8a.
# ---------------------------------------------------------------------------


def test_judge_agreement_measures_windows_with_v8a_votes() -> None:
    """Fenêtres : l'une unanime, l'autre en dissidence 1/3 (seuil de re-juge),
    la troisième pré-V-8a — la mesure documente, elle ne note pas."""
    unanimous = ((), (), ())
    dissident = (
        (("w1.c0001.p00001", "accuracy", "major"),),
        (),
        (),
    )
    result = probes.probe_judge_agreement([unanimous, dissident, (None, None, None)])
    assert result.verdict == "ok"
    assert result.n == 3
    assert result.value == pytest.approx(1 / 9)
    assert result.detail["windows_with_votes"] == 2
    assert result.detail["passes_pre_v8a"] == 3, "fenêtre pré-V-8a : trois passes inconnues"
    assert result.detail["windows_disagreeing"] == 1
    assert result.detail["windows_reaching_rejudge"] == 1
    assert result.detail["max_disagreement"] == pytest.approx(1 / 3, abs=1e-4), "arrondi 4 décimales"


def test_judge_agreement_skipped_without_windows() -> None:
    result = probes.probe_judge_agreement([])
    assert result.verdict == "skipped"
    assert result.value is None


def test_judge_agreement_pre_v8a_alone_is_zero_not_guessed() -> None:
    """Fenêtre entièrement pré-V-8a : désaccord non calculable → 0 (jamais supposé)."""
    result = probes.probe_judge_agreement([(None, None, None)])
    assert result.value == 0.0
    assert result.detail["windows_with_votes"] == 0


# ---------------------------------------------------------------------------
# ratio-bounds / names / judge-severity (J2-bis, diagnostic).
# ---------------------------------------------------------------------------


def test_propose_ratio_bounds_measures_current_and_proposed() -> None:
    """La sonde mesure le FP des bornes actuelles et propose les quantiles
    élargis — elle ne mute jamais les bornes (§2.2)."""
    records = [("dialogue", 10, 40, "zh-s", "fr")] * 40 + [
        ("dialogue", 10, 200, "zh-s", "fr")
    ] * 20
    result = probes.propose_ratio_bounds(records)
    assert result.verdict == "alert", "les 20 ratios à 20× sortent des bornes courantes"
    per_type = result.detail["per_type"]["zh-s->fr/dialogue"]
    assert per_type["fp_current"] == 20
    assert per_type["fp_proposed"] == 0, "les quantiles élargis couvrent l'échantillon"
    assert result.detail["fp_rate_proposed"] == 0.0


def test_propose_ratio_bounds_skipped_without_records() -> None:
    result = probes.propose_ratio_bounds([])
    assert result.verdict == "skipped"
    assert result.value is None


def _names_bible() -> tuple[Bible, AliasIndex]:
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1", work_id="w1", type=EntityType.CHARACTER,
                canonical_form="林黛玉",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)
        ],
    )
    return bible, AliasIndex([("林黛玉", "w1.e1")])


def test_probe_names_fp_and_fn_profile() -> None:
    """Le banc `names` : FP sur vraies traductions, FN sur formes altérées."""
    bible, index = _names_bible()
    records = [
        ("s1", "林黛玉说话。", "Lin Daiyu parla."),
        ("s2", "林黛玉走了。", "Elle partit."),
    ]
    result = probes.probe_names(records, bible=bible, alias_index=index)
    assert result.detail["fp"] == 1, "s2 : forme attendue absente → faux positif du banc"
    assert result.detail["positives"] == 1, "seul s1 porte la forme pour l'altérer"
    assert result.detail["fn"] == 0
    assert result.verdict == "alert", "1 FP sur 2 > seuil"


def test_probe_names_clean_corpus_is_ok() -> None:
    bible, index = _names_bible()
    records = [
        (f"s{i}", "林黛玉说话。", "Lin Daiyu parla.") for i in range(20)
    ]
    result = probes.probe_names(records, bible=bible, alias_index=index)
    assert result.detail["fp"] == 0
    assert result.detail["positives"] == 20
    assert result.detail["fn"] == 0
    assert result.verdict == "ok"


def test_probe_judge_severity_diagnostic() -> None:
    """Sonde informative : rappel du juge sur ce que l'humain refuse."""
    result = probes.probe_judge_severity(
        [
            ("s1", True, True),
            ("s2", True, False),
            ("s3", True, False),
            ("s4", False, False),
            ("s5", False, True),
        ]
    )
    assert result.detail["human_refuses"] == 3
    assert result.detail["judge_flags"] == 2
    assert result.detail["recall_on_human_refusals"] == pytest.approx(1 / 3, abs=1e-4)
    assert result.detail["precision_of_judge_flags"] == pytest.approx(0.5)
    assert result.verdict == "ok", "diagnostic : la sonde ne tranche pas"


# ---------------------------------------------------------------------------
# credits (V-14, H12) : banc FP/FN de la détection des crédits (E-5b).
# Extraits minimaux versionnés — le corpus réel (example/) est git-ignoré.
# ---------------------------------------------------------------------------

_CREDIT_EN = "Translator:\u00a0Strivon, Ash\u00a0\u00a0Editor:\u00a0Geoffrey_, Lancent"
_CREDIT_STRUCTURAL = "Courtesy of the translation team."
_CREDITS_WITNESS = "The translator nodded."


def test_probe_credits_rule_bank_is_ok() -> None:
    """Crédits réels (règle `en`) sur 20 chapitres + témoin épinglé."""
    chapters = [
        (f"c{i}", f"{_CREDIT_EN}\nThe hero {i} nodded.\nStory beat {i}.") for i in range(20)
    ]
    chapters.append(("w1", f"{_CREDIT_EN}\n{_CREDITS_WITNESS}\nLake Rusty."))
    expected = [(f"c{i}", _CREDIT_EN) for i in range(20)] + [("w1", _CREDIT_EN)]
    result = probes.probe_credits(chapters, expected, language="en")
    assert result.verdict == "ok"
    assert result.value == 1.0
    assert result.threshold == 1.0
    assert result.detail["precision"] == 1.0
    assert result.detail["recall"] == 1.0
    assert result.detail["witness"]["ok"] is True
    assert result.detail["fn"] == 0


def test_probe_credits_structural_bank_is_ok() -> None:
    """Crédits sans mot-clé connu : repli structurel 20/20 (cause `repeated-header`)."""
    chapters = [
        (f"o{i}", f"{_CREDIT_STRUCTURAL}\nStory beat {i}.") for i in range(20)
    ]
    expected = [(f"o{i}", _CREDIT_STRUCTURAL) for i in range(20)]
    result = probes.probe_credits(chapters, expected, language="en")
    assert result.verdict == "ok"
    assert result.value == 1.0
    assert result.detail["repeated_keys"] == [
        "Courtesy of the translation team."
    ]


def test_probe_credits_2_of_20_repetition_is_not_paratext() -> None:
    """Seuil 80 % (fixé par V-14) : 2/20 répétitions n'est pas du paratexte."""
    chapters = [
        (f"c{i}", f"{_CREDIT_EN}\nThe hero {i} nodded.") for i in range(20)
    ]
    chapters[0] = ("c0", f"{_CREDIT_EN}\n{_CREDIT_STRUCTURAL}\nThe hero 0 nodded.")
    chapters[1] = ("c1", f"{_CREDIT_EN}\n{_CREDIT_STRUCTURAL}\nThe hero 1 nodded.")
    expected = [(f"c{i}", _CREDIT_EN) for i in range(20)]
    result = probes.probe_credits(chapters, expected, language="en")
    assert result.verdict == "ok"
    assert result.detail["fp"] == 0
    assert result.detail["repeated_keys"] == []


def test_probe_credits_alerts_on_false_negatives() -> None:
    """Un paratexte attendu non détecté (1/20, sans mot-clé) est un FN."""
    chapters = [
        (f"c{i}", f"{_CREDIT_EN}\nThe hero {i} nodded.") for i in range(20)
    ]
    chapters[3] = ("c3", f"{_CREDIT_EN}\nBrought to you by volunteers.\nThe hero 3 nodded.")
    expected = [(f"c{i}", _CREDIT_EN) for i in range(20)] + [
        ("c3", "Brought to you by volunteers.")
    ]
    result = probes.probe_credits(chapters, expected, language="en")
    assert result.verdict == "alert"
    assert result.detail["fn"] == 1
    assert result.detail["recall"] == pytest.approx(20 / 21, abs=1e-4)


def test_probe_credits_alerts_on_false_positives() -> None:
    """Une litanie de récit en tête de 20/20 chapitres est retirée (FP connu)."""
    chapters = [
        (f"c{i}", f"Night fell over the city.\nThe hero {i} nodded.") for i in range(20)
    ]
    chapters[0] = (
        "c0",
        f"Night fell over the city.\n{_CREDIT_EN}\nThe hero 0 nodded.",
    )
    expected = [("c0", _CREDIT_EN)]
    result = probes.probe_credits(chapters, expected, language="en")
    assert result.verdict == "alert"
    assert result.detail["fp"] == 20


def test_probe_credits_skipped_without_data() -> None:
    assert probes.probe_credits([], [], language="en").verdict == "skipped"
    assert (
        probes.probe_credits([("c0", "Text.")], [], language="en").verdict == "skipped"
    )


# ---------------------------------------------------------------------------
# Rapport uniforme (V-10a) : schema, serialisation deterministe, chemin, CLI.
# ---------------------------------------------------------------------------


def _sample_result() -> probes.ProbeResult:
    return probes.ProbeResult(
        name="variant_cap",
        value=0.0,
        threshold=0.0,
        verdict="ok",
        n=3,
        detail={"residual": 0},
        version=2,
        threshold_fixed_on="2026-10-26",
    )


def test_probe_report_schema_and_roundtrip() -> None:
    result = _sample_result()
    report = probe_report.build_report(
        result,
        work="w1",
        parameters={"min_len": 4},
        timestamp="2026-12-01T12:34:56Z",
        commit="abc123",
    )

    assert report["schema"] == "probe-report"
    assert report["schema_version"] == probe_report.SCHEMA_VERSION
    assert report["spec_version"] == "V-10a"
    assert report["probe"] == "variant_cap"
    assert report["work"] == "w1"
    assert report["parameters"] == {"min_len": 4}
    assert report["versions"] == {"probe": 2, "threshold_fixed_on": "2026-10-26"}
    assert report["commit"] == "abc123"
    assert report["timestamp"] == "2026-12-01T12:34:56Z"
    assert report["date"] == "2026-12-01"
    assert report["verdict"] == "ok"
    assert report["result"] == result.to_dict()

    loaded = json.loads(probe_report.serialize_report(report))
    assert loaded == report


def test_probe_report_serialization_is_deterministic() -> None:
    report = probe_report.build_report(
        _sample_result(),
        work="w1",
        parameters={"b": 2, "a": 1},
        timestamp="2026-12-01T00:00:00Z",
        commit=None,
    )

    first = probe_report.serialize_report(report)
    second = probe_report.serialize_report(report)

    assert first == second
    assert list(json.loads(first)) == sorted(json.loads(first))
    assert first.endswith("\n")


def test_probe_report_path_layout(tmp_path: Path) -> None:
    path = probe_report.report_path(
        tmp_path / "artifacts", "example-zh-en", "2026-12-01T23:59:59Z"
    )

    assert path == tmp_path / "artifacts" / "probes" / "example-zh-en" / "2026-12-01.json"
    with pytest.raises(ValueError):
        probe_report.report_path(tmp_path, "../escape", "2026-12-01T00:00:00Z")


def test_cli_probe_variant_cap_writes_uniform_report(tmp_path: Path) -> None:
    groups = tmp_path / "groups.json"
    groups.write_text(json.dumps({"Han": 5, "Hannah": 3}), encoding="utf-8")
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(groups),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["probe"] == "variant_cap"
    assert payload["work"] == "demo"
    assert payload["parameters"]["min_len"] == 4
    assert payload["result"]["verdict"] == "ok"
    assert payload["schema_version"] == probe_report.SCHEMA_VERSION


def test_probe_report_two_builds_are_byte_stable() -> None:
    first = probe_report.build_report(
        _sample_result(),
        work="w1",
        parameters={"min_len": 4},
        timestamp="2026-12-01T12:34:56Z",
        commit="abc123",
    )
    second = probe_report.build_report(
        _sample_result(),
        work="w1",
        parameters={"min_len": 4},
        timestamp="2026-12-01T12:34:56Z",
        commit="abc123",
    )

    assert probe_report.serialize_report(first) == probe_report.serialize_report(
        second
    )


def _report_for(verdict: probes.ProbeVerdict = "ok") -> dict[str, Any]:
    result = probes.ProbeResult(
        name="variant_cap",
        value=0.0,
        threshold=0.0,
        verdict=verdict,
        n=3,
        detail={"residual": 0},
        version=2,
        threshold_fixed_on="2026-10-26",
    )
    return probe_report.build_report(
        result,
        work="w1",
        parameters={"min_len": 4},
        timestamp="2026-12-01T12:34:56Z",
        commit="abc123",
    )


def test_probe_report_refuses_overwrite_by_default(tmp_path: Path) -> None:
    """Second write of the same day/work fails, names the path, keeps bytes."""
    path = probe_report.report_path(tmp_path, "w1", "2026-12-01T12:34:56Z")
    written = probe_report.write_report(_report_for(), path)
    original = written.read_bytes()

    with pytest.raises(probe_report.ProbeReportExistsError) as excinfo:
        probe_report.write_report(_report_for(verdict="alert"), path)

    message = str(excinfo.value)
    assert str(path) in message
    assert "--force" in message
    assert "--artifacts-dir" in message
    assert written.read_bytes() == original


def test_probe_report_force_replaces_existing(tmp_path: Path) -> None:
    path = probe_report.report_path(tmp_path, "w1", "2026-12-01T12:34:56Z")
    probe_report.write_report(_report_for(verdict="ok"), path)

    probe_report.write_report(_report_for(verdict="alert"), path, force=True)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["verdict"] == "alert"


def test_probe_report_refused_write_leaves_no_temp_file(tmp_path: Path) -> None:
    """A refused write performs zero directory changes and keeps every byte."""
    path = probe_report.report_path(tmp_path, "w1", "2026-12-01T12:34:56Z")
    probe_report.write_report(_report_for(), path)
    original = path.read_bytes()
    before = sorted(item.name for item in path.parent.iterdir())

    with pytest.raises(probe_report.ProbeReportExistsError):
        probe_report.write_report(_report_for(), path)

    assert sorted(item.name for item in path.parent.iterdir()) == before == [path.name]
    assert path.read_bytes() == original


def test_probe_report_refusal_does_not_create_directories(tmp_path: Path) -> None:
    """Refusal precedes mkdir: the report tree is untouched."""
    artifacts = tmp_path / "artifacts"
    parent = artifacts / "probes" / "w1"
    parent.mkdir(parents=True)
    target = parent / "2026-12-01.json"
    target.write_text(probe_report.serialize_report(_report_for()), encoding="utf-8")
    before = sorted(item.name for item in artifacts.rglob("*"))

    with pytest.raises(probe_report.ProbeReportExistsError):
        probe_report.write_report(_report_for(), target)

    assert sorted(item.name for item in artifacts.rglob("*")) == before


def test_probe_report_serialization_failure_writes_nothing(tmp_path: Path) -> None:
    path = probe_report.report_path(tmp_path, "w1", "2026-12-01T12:34:56Z")

    with pytest.raises(TypeError):
        probe_report.write_report({"schema": object()}, path)  # type: ignore[arg-type]

    assert not path.exists()
    assert not path.parent.exists()


def test_probe_report_failed_replace_removes_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = probe_report.report_path(tmp_path, "w1", "2026-12-01T12:34:56Z")

    def boom(src: object, dst: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(probe_report.os, "replace", boom)

    with pytest.raises(OSError):
        probe_report.write_report(_report_for(), path)

    assert not path.exists()
    assert list(path.parent.iterdir()) == []


def test_probe_report_written_by_new_writer_is_webui_readable(tmp_path: Path) -> None:
    """The reader contract is unchanged: same JSON shape, one file."""
    from factory.web.routers.evaluation import _supported_probe_report

    path = probe_report.report_path(tmp_path, "w1", "2026-12-01T12:34:56Z")
    written = probe_report.write_report(_report_for(), path)

    payload = json.loads(written.read_text(encoding="utf-8"))
    assert _supported_probe_report(payload) is True
    assert sorted(item.name for item in written.parent.iterdir()) == [written.name]


def test_cli_probe_invalid_json_exits_without_traceback(tmp_path: Path) -> None:
    groups = tmp_path / "bad.json"
    groups.write_text("{not json", encoding="utf-8")
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(groups),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code != 0
    assert "Traceback" not in outcome.output
    assert not (artifacts / "probes").exists()


def test_cli_probe_invalid_ratio_jsonl_exits_without_traceback(tmp_path: Path) -> None:
    rows = tmp_path / "bad.jsonl"
    rows.write_text("{not json", encoding="utf-8")
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "ratio-calibration",
            str(rows),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code != 0
    assert "Traceback" not in outcome.output
    assert not (artifacts / "probes").exists()


def _write_groups(tmp_path: Path) -> tuple[Path, Path]:
    groups = tmp_path / "groups.json"
    groups.write_text(json.dumps({"Han": 5, "Hannah": 3}), encoding="utf-8")
    return groups, tmp_path / "artifacts"


def test_cli_probe_second_report_without_force_fails_and_preserves(
    tmp_path: Path,
) -> None:
    groups, artifacts = _write_groups(tmp_path)
    args = [
        "probe",
        "variant-cap",
        str(groups),
        "--work",
        "demo",
        "--artifacts-dir",
        str(artifacts),
    ]

    first = CliRunner().invoke(app, args)
    assert first.exit_code == 0, first.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    assert len(files) == 1
    original = files[0].read_bytes()

    second = CliRunner().invoke(app, args)

    assert second.exit_code != 0
    assert "Traceback" not in second.output
    assert "--force" in second.output
    assert "--artifacts-dir" in second.output
    assert files[0].name in second.output
    assert files[0].read_bytes() == original
    assert len(list((artifacts / "probes" / "demo").glob("*.json"))) == 1


def test_cli_probe_force_replaces_same_day_report(tmp_path: Path) -> None:
    """Two different probes, same work and UTC day: --force replaces the path."""
    groups, artifacts = _write_groups(tmp_path)
    first = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(groups),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )
    assert first.exit_code == 0, first.output

    second = CliRunner().invoke(
        app,
        [
            "probe",
            "judge-length-bias",
            "--stub",
            "neutral",
            "--max-items",
            "20",
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
            "--force",
        ],
    )

    assert second.exit_code == 0, second.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["probe"] == "judge_length_bias"
    assert payload["schema"] == "probe-report"


def test_cli_probe_invalid_input_keeps_existing_report(tmp_path: Path) -> None:
    groups, artifacts = _write_groups(tmp_path)
    first = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(groups),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )
    assert first.exit_code == 0, first.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    original = files[0].read_bytes()

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(bad),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code != 0
    assert "Traceback" not in outcome.output
    assert files[0].read_bytes() == original


def test_cli_probe_missing_file_exits_nonzero(tmp_path: Path) -> None:
    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(tmp_path / "absent.json"),
            "--work",
            "demo",
        ],
    )

    assert outcome.exit_code != 0
    assert "Traceback" not in outcome.output


def test_cli_probe_unwritable_directory_is_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write failure is a usage error naming the report, with no traceback."""
    groups, artifacts = _write_groups(tmp_path)

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(probe_report.tempfile, "mkstemp", denied)
    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(groups),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code != 0
    assert "Traceback" not in outcome.output
    assert "rapport non ecrit" in outcome.output
    assert not list((artifacts / "probes" / "demo").glob("*.json"))


def test_cli_probe_rejects_work_path_traversal(tmp_path: Path) -> None:
    groups = tmp_path / "groups.json"
    groups.write_text(json.dumps({"Han": 5, "Hannah": 3}), encoding="utf-8")
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "variant-cap",
            str(groups),
            "--work",
            "../escape",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code != 0
    assert not (tmp_path / "escape").exists()
    assert not (artifacts / "probes").exists()


@pytest.mark.parametrize(
    ("command", "required"),
    [
        ("variant-cap", ["groups_file", "--work"]),
        ("hard-window-rate", ["windows_file", "bible_file", "--work"]),
        ("typography-delta", ["records_file", "--language", "--work"]),
        ("ratio-calibration", ["parallel_file", "--work"]),
        ("alignment-coverage", ["source", "target", "--work"]),
        ("ratio-bounds", ["records_file", "--work"]),
        ("names", ["records_file", "bible_file", "--work"]),
        ("judge-severity", ["records_file", "--work"]),
        ("copy-of-source", ["records_file", "--work"]),
        ("judge-agreement", ["records_file", "--work"]),
        ("credits", ["chapters_file", "expected_file", "--language", "--work"]),
    ],
)
def test_cli_probe_help_lists_required_inputs(
    command: str, required: list[str]
) -> None:
    outcome = CliRunner().invoke(app, ["probe", command, "--help"])

    assert outcome.exit_code == 0, outcome.output
    assert "Usage:" in outcome.output
    for token in required:
        assert token in outcome.output
    assert "required" in outcome.output
    assert "--force" in outcome.output


def test_cli_probe_every_subcommand_exposes_force() -> None:
    """Guard against a new probe command omitting --force."""
    names = sorted(
        command.name for command in probe_app.registered_commands if command.name
    )
    assert len(names) == 12, names
    for name in names:
        outcome = CliRunner().invoke(app, ["probe", name, "--help"])
        assert outcome.exit_code == 0, (name, outcome.output)
        assert "--force" in outcome.output, name


def test_cli_judge_agreement_help_names_key_shape() -> None:
    outcome = CliRunner().invoke(app, ["probe", "judge-agreement", "--help"])

    assert outcome.exit_code == 0, outcome.output
    normalized = " ".join(outcome.output.split())
    assert "document, categorie," in normalized
    assert "explication" in normalized


# ---------------------------------------------------------------------------
# judge-length-bias (V-9, H8) : transport stub biaise/neutre et CLI bornee.
# ---------------------------------------------------------------------------


def test_probe_judge_length_bias_biased_stub_alerts_with_negative_sign() -> None:
    """Stub biaise (penalise les sorties longues) : correlation negative, alert."""
    result = probes.probe_judge_length_bias(
        probes.synthetic_length_bias_items(mode="biased", count=120)
    )

    assert result.name == "judge_length_bias"
    assert result.verdict == "alert"
    assert result.value is not None and result.value <= 0.05
    assert result.detail["correlation"] < 0
    assert result.detail["adjusted_correlation"] < 0
    assert result.detail["direction"] == "shorter_scores_higher"
    assert result.detail["effect_size"] > 0, "les courts doivent mieux noter que les longs"


def test_probe_judge_length_bias_neutral_stub_is_ok() -> None:
    """Stub neutre : le score ne suit pas la longueur, la sonde n'accuse pas."""
    result = probes.probe_judge_length_bias(
        probes.synthetic_length_bias_items(mode="neutral", count=120)
    )

    assert result.verdict == "ok"
    assert result.value is not None and result.value > 0.05
    assert abs(result.detail["adjusted_correlation"]) < 0.3


def test_probe_judge_length_bias_handles_empty_and_single_item() -> None:
    """Pas de division par zero : moins de trois elements mesurables = skipped."""
    empty = probes.probe_judge_length_bias([])
    single = probes.probe_judge_length_bias(
        [probes.ScoredItem("s1", 100, 150, 80.0)]
    )
    pair = probes.probe_judge_length_bias(
        [
            probes.ScoredItem("s1", 100, 150, 80.0),
            probes.ScoredItem("s2", 100, 250, 70.0),
        ]
    )

    for result in (empty, single, pair):
        assert result.verdict == "skipped"
        assert result.value is None
    assert empty.n == 0
    assert single.n == 1


def test_probe_judge_length_bias_zero_variance_is_skipped() -> None:
    """Aucune variation de longueur : l'association n'est pas calculable."""
    items = [
        probes.ScoredItem(f"s{i}", 100, 150, 80.0 + i) for i in range(10)
    ]
    result = probes.probe_judge_length_bias(items)

    assert result.verdict == "skipped"
    assert result.value is None


def test_probe_judge_length_bias_skips_zero_source_or_target_length() -> None:
    """Aucune division par zero : les longueurs nulles sont ecartees."""
    items = [
        probes.ScoredItem("ok0", 100, 120, 90.0),
        probes.ScoredItem("ok1", 100, 140, 85.0),
        probes.ScoredItem("ok2", 100, 160, 80.0),
        probes.ScoredItem("zero-source", 0, 100, 50.0),
        probes.ScoredItem("zero-target", 100, 0, 50.0),
    ]
    result = probes.probe_judge_length_bias(items)

    assert result.n == 3
    assert result.detail["skipped_items"] == 2


def test_probe_judge_length_bias_bucket_split_handles_odd_and_even_sizes() -> None:
    """Le split median exclut la mediane impaire et garde des tailles egales."""
    odd = [
        probes.ScoredItem(f"o{i}", 100, 100 + 10 * i, 100.0 - i)
        for i in range(5)
    ]
    even = [
        probes.ScoredItem(f"e{i}", 100, 100 + 10 * i, 100.0 - i)
        for i in range(4)
    ]

    odd_result = probes.probe_judge_length_bias(odd)
    even_result = probes.probe_judge_length_bias(even)

    assert odd_result.detail["buckets"]["short"]["n"] == 2
    assert odd_result.detail["buckets"]["long"]["n"] == 2
    assert even_result.detail["buckets"]["short"]["n"] == 2
    assert even_result.detail["buckets"]["long"]["n"] == 2


def test_pearson_p_value_stays_finite_and_bounded() -> None:
    """Le helper ne rend ni NaN ni inf, et reste dans [0, 1]."""
    assert probes._pearson_p_value(None, 10) is None
    assert probes._pearson_p_value(0.3, 2) is None
    assert probes._pearson_p_value(1.0, 10) == 0.0
    assert probes._pearson_p_value(-1.0, 10) == 0.0
    assert probes._pearson_p_value(0.0, 30) == pytest.approx(1.0)
    p_value = probes._pearson_p_value(0.5, 30)
    assert p_value is not None
    assert math.isfinite(p_value)
    assert 0.0 <= p_value <= 1.0


def test_cli_probe_judge_length_bias_stub_writes_uniform_report(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "judge-length-bias",
            "--stub",
            "biased",
            "--max-items",
            "80",
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["schema"] == "probe-report"
    assert payload["probe"] == "judge_length_bias"
    assert payload["versions"]["probe"] == 1
    assert payload["versions"]["threshold_fixed_on"] == "2026-10-27"
    assert payload["parameters"]["stub"] == "biased"
    assert payload["parameters"]["max_items"] == 80
    assert payload["result"]["n"] == 80
    assert payload["result"]["threshold"] == 0.05
    assert payload["result"]["verdict"] == "alert"


def test_cli_probe_judge_length_bias_reads_jsonl_input(tmp_path: Path) -> None:
    records = tmp_path / "scored.jsonl"
    rows = [
        {
            "item_id": f"s{i}",
            "source_chars": 100,
            "target_chars": 100 + i * 5,
            "score": 90.0 - i,
            "criterion": "accuracy",
        }
        for i in range(30)
    ]
    records.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "judge-length-bias",
            str(records),
            "--max-items",
            "10",
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["probe"] == "judge_length_bias"
    assert payload["parameters"]["max_items"] == 10
    assert payload["result"]["n"] == 10, "les elements au-dela de --max-items sont ignores"
    assert payload["result"]["verdict"] == "alert"


def test_cli_probe_judge_length_bias_requires_input_or_stub() -> None:
    outcome = CliRunner().invoke(
        app, ["probe", "judge-length-bias", "--work", "demo"]
    )

    assert outcome.exit_code != 0
    assert "Traceback" not in outcome.output
