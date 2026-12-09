"""Language-agnostic deterministic QA: synthetic pairs and non-regression.

Each check is exercised on pairs that are not the reference pair
`zh->fr`: `en->fr`, `es->de`, `ja->fr`, `ar->en`. The `zh->fr` non-regression
cases freeze the historical behavior (calibrated pair bounds, residual
CJK, Chinese numerals, quotes). The checks stay pure, deterministic and
idempotent: no LLM, no profile mutation.
"""

from __future__ import annotations

import pytest

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import Bible, Entity, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType
from factory.qa import deterministic as det
from factory.qa.scripts import source_dialogue_quotes


def _seg(
    seg_id: str, text: str, seg_type: SegmentType = SegmentType.NARRATION
) -> Segment:
    return Segment(
        id=seg_id,
        chapter_index=1,
        index=1,
        source_text=text,
        source_hash="h" * 64,
        char_count=len(text),
        type=seg_type,
    )


def _window(*segments: Segment) -> Window:
    return Window(work_id="w1", chapter_index=1, segments=tuple(segments))


#: Clean pairs: (source, target, source text, target text). No script,
#: ratio, number or alignment check must flag a false
#: positive on a healthy translation.
_CLEAN_PAIRS = [
    (
        "en",
        "fr",
        "Ariane walked into the garden and smiled at the old gardener.",
        "Ariane entra dans le jardin et sourit au vieux jardinier.",
    ),
    (
        "es",
        "de",
        "El caballero caminó por el jardín y saludó al viejo jardinero.",
        "Der Ritter ging durch den Garten und grüßte den alten Gärtner.",
    ),
    (
        "ja",
        "fr",
        "田中は庭を歩いて、老いた庭師に微笑んだ。",
        "Tanaka traversa le jardin et sourit au vieux jardinier.",
    ),
    (
        "ar",
        "en",
        "مشى الفارس في الحديقة وابتسم للبستاني العجوز.",
        "The knight walked through the garden and smiled at the old gardener.",
    ),
    (
        "zh-s",
        "fr",
        "艾琳走进花园，向老园丁微笑。",
        "Ariane entra dans le jardin et sourit au vieux jardinier.",
    ),
]


@pytest.mark.parametrize(("source", "target", "source_text", "target_text"), _CLEAN_PAIRS)
def test_clean_text_has_no_false_positive(
    source: str, target: str, source_text: str, target_text: str
) -> None:
    """Healthy text: alignment, residual, ratio and numbers pass for each pair."""
    window = _window(_seg("s1", source_text))
    translations = {"s1": target_text}
    assert det.check_alignment(window, translations).passed
    assert det.check_cjk_residual(window, translations, source, target).passed
    ratio = det.check_ratio(window, translations, source, target)
    assert ratio.passed, ratio.details
    assert ratio.calibration is not None
    assert det.check_numbers(window, translations, source, target).passed


@pytest.mark.parametrize(
    ("source", "target", "source_text", "target_text"),
    [
        ("ja", "fr", "田中は剣を抜いた。", "Il cria ドン !"),
        ("ar", "en", "مشى الفارس في الحديقة.", "The knight said مشى."),
        ("zh-s", "fr", "艾琳走进花园。", "Ariane 琳 entra dans le jardin."),
    ],
)
def test_residual_comes_from_source_profile(
    source: str, target: str, source_text: str, target_text: str
) -> None:
    """The residual script is that of the source profile (kana/arabic/han)."""
    check = det.check_cjk_residual(_window(_seg("s1", source_text)), {"s1": target_text}, source, target)
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_residual_is_inert_for_latin_source() -> None:
    """Latin source without `residual_re` (en/es): the check is inert, never invented."""
    window = _window(_seg("s1", "The knight walked into the garden."))
    # Even an output containing a CJK character is not a residual of a Latin
    # *source*: `target_script` covers the wrong output script.
    assert det.check_cjk_residual(window, {"s1": "Le chevalier 剑."}, "en", "fr").passed


def test_residual_is_target_aware() -> None:
    """Characters shared by both scripts are not residuals.

    `zh->ja`: kanji are legitimate in Japanese; `ja->zh`: only kana
    remain residual, kanji are legitimate in Chinese.
    """
    zh_source = _window(_seg("s1", "艾琳走进花园。"))
    assert det.check_cjk_residual(
        zh_source, {"s1": "彼は艾琳に会った。"}, "zh-s", "ja"
    ).passed

    ja_source = _window(_seg("s1", "田中は剣を抜いた。"))
    assert det.check_cjk_residual(
        ja_source, {"s1": "田中拔剑。"}, "ja", "zh-s"
    ).passed, "kanji accepté en cible chinoise"
    check = det.check_cjk_residual(ja_source, {"s1": "田中は剑。"}, "ja", "zh-s")
    assert not check.passed, "le kana reste un résidu en cible chinoise"


def test_residual_unknown_target_is_inert() -> None:
    """Unknown target script: no character can be declared residual."""
    window = _window(_seg("s1", "مشى الفارس في الحديقة."))
    assert det.check_cjk_residual(window, {"s1": "текст"}, "ar", "xx").passed


def test_ratio_bounds_are_configurable() -> None:
    """An injected registry replaces `RATIO_BOUNDS` without global mutation."""
    assert set(det.RATIO_BOUNDS) == {("zh-s", "fr"), ("zh-t", "fr")}, (
        "le registre par défaut ne contient que la paire de référence calibrée"
    )
    registry_before = dict(det.RATIO_BOUNDS)
    segments = [_seg(f"s{i}", "x" * 100) for i in range(3)]
    window = _window(*segments)
    translations = {f"s{i}": "y" * 350 for i in range(3)}  # ratio 3.5

    defaulted = det.check_ratio(window, translations, "en", "fr")
    assert not defaulted.passed
    assert defaulted.calibration is not None
    assert defaulted.calibration.state == "default"
    assert defaulted.calibration.bounds == [0.4, 3.0]

    injected = det.check_ratio(
        window,
        translations,
        "en",
        "fr",
        ratio_bounds={("en", "fr"): {"narration": (0.1, 4.0)}},
    )
    assert injected.passed, injected.details
    assert injected.calibration is not None
    assert injected.calibration.state == "pair"
    assert injected.calibration.bounds == {"narration": [0.1, 4.0]}
    assert dict(det.RATIO_BOUNDS) == registry_before, "aucune mutation du registre global"

    # The injected registry does not leak to the next call.
    after = det.check_ratio(window, translations, "en", "fr")
    assert not after.passed
    assert after.calibration is not None
    assert after.calibration.state == "default"

    # The injected registry also goes through the full run of the checks.
    checks = det.run_deterministic_checks(
        window,
        translations,
        Bible(work_id="w1", version=1),
        AliasIndex([]),
        "en",
        "fr",
        ratio_bounds={("en", "fr"): {"narration": (0.1, 4.0)}},
    )
    ratio_check = next(check for check in checks if check.name == "ratio")
    assert ratio_check.passed
    assert ratio_check.calibration is not None
    assert ratio_check.calibration.state == "pair"


def test_ratio_unknown_pair_falls_back_safely() -> None:
    """Unknown pair: `other` family defaults, `warning`, no failure."""
    segments = [_seg(f"s{i}", "a" * 100) for i in range(3)]
    window = _window(*segments)
    translations = {f"s{i}": "b" * 100 for i in range(3)}
    check = det.check_ratio(window, translations, "xx", "yy")
    assert check.passed
    assert check.severity.value == "warning"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert check.calibration.source_family == "other"
    assert check.calibration.bounds == [0.3, 4.0]


def test_ratio_unknown_target_falls_back_safely() -> None:
    """Unknown target from a known source: same fallback, never an exception."""
    window = _window(_seg("s1", "a" * 100))
    check = det.check_ratio(window, {"s1": "b" * 100}, "en", "yy")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.state == "default"


def test_ratio_unknown_pair_reaches_online_state() -> None:
    """Unknown pair at the online threshold: bounds refined by the median, without corpus."""
    segments = [
        _seg(f"s{i}", "a" * 100)
        for i in range(det.RATIO_ONLINE_MIN_SAMPLES + 1)
    ]
    window = _window(*segments)
    translations = {f"s{i}": "b" * 100 for i in range(det.RATIO_ONLINE_MIN_SAMPLES + 1)}
    check = det.check_ratio(window, translations, "xx", "yy")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.state == "online"
    assert check.calibration.samples == det.RATIO_ONLINE_MIN_SAMPLES + 1
    assert check.calibration.median == 1.0
    assert check.calibration.bounds == [0.3, 4.0], (
        "bornes en ligne élargies aux bornes de famille other"
    )


def test_numbers_cross_script_pairs() -> None:
    """Numbers: digits, Latin numerals, Arabic grouping and Japanese numerals."""
    # en->fr: Arabic digits.
    window = _window(_seg("s1", "There were 12 soldiers at the gate."))
    assert det.check_numbers(window, {"s1": "Il y avait 12 soldats à la porte."}, "en", "fr").passed

    # es->de: the German target has no "number in letters" table, but
    # canonical Roman numerals remain an accepted Latin convention.
    window = _window(_seg("s1", "Capítulo 12 de la historia."))
    assert det.check_numbers(window, {"s1": "Kapitel XII der Geschichte."}, "es", "de").passed

    # ar->en: Arabic-Indic digits grouped by U+066C.
    window = _window(_seg("s1", "كان هناك ١٢٬٣٤٥ جنديًا."))
    assert det.check_numbers(window, {"s1": "There were 12,345 soldiers."}, "ar", "en").passed

    # ja->fr: structured kanji numerals read on the source side, compound words on the target side.
    window = _window(_seg("s1", "三百人の兵士が来た。"))
    assert det.check_numbers(window, {"s1": "Trois cents soldats arrivèrent."}, "ja", "fr").passed

    # CJK target: its own numerals are still read (behavior unchanged).
    window = _window(_seg("s1", "三百人の兵士が来た。"))
    assert det.check_numbers(window, {"s1": "三百人の兵士が来た。"}, "ja", "ja").passed

    # Roman numerals reserved for Latin-script targets: in Cyrillic, "XII" is
    # not a numbering convention and does not satisfy 12.
    window = _window(_seg("s1", "第12章"))
    assert not det.check_numbers(window, {"s1": "Глава XII"}, "zh-s", "ru").passed


def test_numbers_clean_text_has_no_false_positive() -> None:
    window = _window(_seg("s1", "El caballero caminó por el jardín y saludó."))
    assert det.check_numbers(window, {"s1": "Der Ritter ging durch den Garten."}, "es", "de").passed


def test_dialogue_punctuation_uses_source_and_target_profiles() -> None:
    """Source quotes read from the profile + typography; output expected by the target."""
    es_source = _window(_seg("s1", "«Hola, dijo.»", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(
        es_source, {"s1": "„Hallo“, sagte er."}, "es", "de"
    ).passed
    assert not det.check_dialogue_punctuation(
        es_source, {"s1": "Hallo, sagte er."}, "es", "de"
    ).passed

    en_source = _window(_seg("s1", "“Hello,” he said.", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(
        en_source, {"s1": "« Bonjour », dit-il."}, "en", "fr"
    ).passed

    fr_source = _window(_seg("s1", "« Bonjour », dit-il.", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(
        fr_source, {"s1": "“Hello,” he said."}, "fr", "en"
    ).passed

    ar_source = _window(_seg("s1", "«مرحبا»، قال.", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(
        ar_source, {"s1": "“Hello,” he said."}, "ar", "en"
    ).passed


def test_zh_fr_reference_behaviour_unchanged() -> None:
    """Non-regression of the reference pair: pair bounds and checks."""
    window = _window(_seg("s1", "艾琳走进花园，向老园丁微笑。"))
    ratio = det.check_ratio(
        window,
        {"s1": "Ariane entra dans le jardin et sourit au vieux jardinier."},
        "zh-s",
        "fr",
    )
    assert ratio.passed
    assert ratio.calibration is not None
    assert ratio.calibration.state == "pair"
    assert ratio.calibration.bounds["narration"] == [1.58, 6.53]
    assert ratio.calibration.bounds["dialogue"] == [0.9, 6.2]
    assert ratio.calibration.source_family == "han"

    residual = _window(_seg("s1", "艾琳。"))
    assert not det.check_cjk_residual(
        residual, {"s1": "Ariane 琳."}, "zh-s", "fr"
    ).passed

    numbers = _window(_seg("s1", "她收了三百弟子。"))
    assert det.check_numbers(
        numbers, {"s1": "Elle rassembla trois cents disciples."}, "zh-s", "fr"
    ).passed

    dialogue = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    assert not det.check_dialogue_punctuation(
        dialogue, {"s1": "Bonjour, dit-il."}, "zh-s", "fr"
    ).passed
    assert det.check_dialogue_punctuation(
        dialogue, {"s1": "« Bonjour », dit-il."}, "zh-s", "fr"
    ).passed

    # zh historical set: the straight quote is not recognized on the source side, so
    # this segment stays inert - frozen behavior (no regression).
    straight = _window(_seg("s1", '"你好。"他说。', SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(
        straight, {"s1": "Bonjour, dit-il."}, "zh-s", "fr"
    ).passed

    # The historical set also applies to a non-normalized Chinese code.
    assert source_dialogue_quotes("ZH-S") == source_dialogue_quotes("zh-s")
    assert source_dialogue_quotes("zh-Hans") == source_dialogue_quotes("zh-s")
    upper = _window(_seg("s1", '"你好。"他说。', SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(
        upper, {"s1": "Bonjour, dit-il."}, "ZH-S", "fr"
    ).passed


def test_names_and_alignment_are_language_agnostic() -> None:
    """Bible names and alignment do not depend on any language pair."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Ariane",
            )
        ],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Ariane", version=1)],
    )
    index = AliasIndex([("Ariane", "w1.e1")])
    window = _window(
        _seg("s1", "Ariane walked into the garden."),
        _seg("s2", "The old gardener smiled."),
    )
    translations = {
        "s1": "Ariane entra dans le jardin.",
        "s2": "Le vieux jardinier sourit.",
    }
    assert det.check_names(window, translations, bible, index, "fr").passed
    assert det.check_alignment(window, translations).passed

    missing = dict(translations)
    missing.pop("s2")
    assert det.check_alignment(window, missing).segment_ids == ["s2"]

    unnamed = dict(translations)
    unnamed["s1"] = "Il entra dans le jardin."
    check = det.check_names(window, unnamed, bible, index, "fr")
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_checks_are_deterministic_and_idempotent() -> None:
    """Two identical runs produce exactly the same verdict."""
    bible = Bible(work_id="w1", version=1)
    index = AliasIndex([])
    window = _window(
        _seg("s1", "The knight walked into the garden and smiled at the old gardener."),
        _seg("s2", "“Hello,” he said.", SegmentType.DIALOGUE),
    )
    translations = {
        "s1": "Le chevalier entra dans le jardin et sourit au vieux jardinier.",
        "s2": "« Bonjour », dit-il.",
    }
    first = det.run_deterministic_checks(
        window, translations, bible, index, "en", "fr"
    )
    second = det.run_deterministic_checks(
        window, translations, bible, index, "en", "fr"
    )
    assert [check.model_dump() for check in first] == [
        check.model_dump() for check in second
    ]
