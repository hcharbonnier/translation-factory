"""Tests des contrôles QA génériques sans LLM (B-5, `qa/generic.py`).

Chaque contrôle est pur : fenêtre + traductions + seuils, aucun appel.
Graduation (plan §2.2) : `encoding`/`target_script`/`copy_of_source` bloquants
(objectifs ou promus par verdict V-13 `ok` avec données, 30/10) ;
`target_language_id` est `blocking` **quand actif** (mesure V-13 combinée du
2026-12-08 : 1 FP/1010, 0 FN) et reste `warning` **inactif** (drapeau fermé par
défaut, ou `lingua` absent) ; `meta_text`/`balanced_delimiters`/
`ngram_repetition` en `warning` (jamais réparés seuls).
"""

from __future__ import annotations

import sys
import types
from collections.abc import Iterator

import pytest

from factory.context.assembler import Window
from factory.languages import get_profile
from factory.models.bible import Bible, TermDecision
from factory.models.ir import Segment, SegmentType
from factory.models.qa import RoutingDecision
from factory.qa import generic as gen
from factory.qa import routing


def _seg(seg_id: str, text: str, seg_type: SegmentType = SegmentType.NARRATION) -> Segment:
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


def test_copy_of_source_detects_untranslated() -> None:
    source = "林黛玉说话。今天天气很好，我们出去走走吧，看看花园里的花。"
    w = _window(_seg("s1", source))
    check = gen.check_copy_of_source(w, {"s1": source})
    assert not check.passed and check.severity.value == "blocking", (
        "promué blocking par verdict V-13 ok avec données (30/10)"
    )
    assert check.segment_ids == ["s1"]

    translated = "Lin Daiyu parla. Le temps est superbe aujourd'hui, sortons nous promener dans le jardin."
    assert gen.check_copy_of_source(w, {"s1": translated}).passed


def test_copy_of_source_skips_short_segments() -> None:
    w = _window(_seg("s1", "好的。"))
    assert gen.check_copy_of_source(w, {"s1": "好的。"}).passed, "segment trop court : non jugé"


def test_copy_of_source_excludes_keep_forms() -> None:
    """Les formes conservées par décision (`strategie="keep"`) sont identiques par
    conception : exclues de la similarité, jamais un signal de non-traduction."""
    w = _window(_seg("s1", "SuperLongKeptName"))
    bible = Bible(
        work_id="w1",
        version=1,
        decisions=[
            TermDecision(
                id="d1", entity_id="w1.e1", target_form="SuperLongKeptName", strategie="keep"
            )
        ],
    )
    assert not gen.check_copy_of_source(w, {"s1": "SuperLongKeptName"}).passed, (
        "sans décision : copie flagrée"
    )
    assert gen.check_copy_of_source(w, {"s1": "SuperLongKeptName"}, bible=bible).passed, (
        "forme keep : exclue de la similarité"
    )
    story = _window(_seg("s1", "Il rencontra SuperLongKeptName hier soir dans le jardin."))
    copied = "Il rencontra SuperLongKeptName hier soir dans le jardin."
    assert not gen.check_copy_of_source(story, {"s1": copied}, bible=bible).passed, (
        "le reste du segment copié reste signalé"
    )


def test_copy_of_source_threshold_is_configurable() -> None:
    source = "Lin Daiyu parla doucement dans le jardin en fleurs du domaine."
    w = _window(_seg("s1", source))
    near_copy = "Lin Daiyu parla doucement dans le jardin en fleurs du grand domaine."
    assert not gen.check_copy_of_source(w, {"s1": near_copy}, threshold=90.0).passed
    assert gen.check_copy_of_source(w, {"s1": near_copy}, threshold=99.0).passed, (
        "seuil relevé : la copie quasi identique passe sous le seuil"
    )


def test_target_script_detects_wrong_script() -> None:
    w = _window(_seg("s1", "Bonjour tout le monde, comment allez-vous aujourd'hui ?"))
    french = get_profile("fr")
    assert gen.check_target_script(w, {"s1": "Bonjour tout le monde, comment allez-vous ?"}, french).passed
    wrong = gen.check_target_script(w, {"s1": "大家好，你们今天怎么样？身体都还好吗？"}, french)
    assert not wrong.passed and wrong.segment_ids == ["s1"]

    japanese = get_profile("ja")
    assert gen.check_target_script(
        _window(_seg("s1", "元気ですか。")), {"s1": "お元気ですか。"}, japanese
    ).passed, "kana accepté pour le japonais"
    assert gen.check_target_script(
        _window(_seg("s1", "元気ですか。")), {"s1": "你好吗？大家都好吗？"}, japanese
    ).passed, "kanji accepté pour le japonais"

    other = get_profile("other")
    assert other.script is None
    assert gen.check_target_script(w, {"s1": "Текст на русском языке, длинный."}, other).passed, (
        "script inconnu : contrôle inerte"
    )


class _FakeLinguaLanguage:
    FRENCH = types.SimpleNamespace(name="FRENCH")
    GERMAN = types.SimpleNamespace(name="GERMAN")


class _FakeConfidence:
    def __init__(self, language: types.SimpleNamespace, value: float) -> None:
        self.language = language
        self.value = value


class _FakeDetector:
    def compute_language_confidence_values(self, text: str) -> list[_FakeConfidence]:
        language = (
            _FakeLinguaLanguage.FRENCH if text.startswith("French") else _FakeLinguaLanguage.GERMAN
        )
        return [_FakeConfidence(language, 0.99)]


class _FakeBuilder:
    @classmethod
    def from_all_languages(cls) -> _FakeBuilder:
        return cls()

    def build(self) -> _FakeDetector:
        return _FakeDetector()


@pytest.fixture
def fake_lingua(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Inject a stub `lingua` module so CI never needs the optional package."""
    module = types.ModuleType("lingua")
    module.Language = _FakeLinguaLanguage
    module.LanguageDetectorBuilder = _FakeBuilder
    monkeypatch.setitem(sys.modules, "lingua", module)
    gen._lingua_built.cache_clear()
    yield
    gen._lingua_built.cache_clear()


def test_target_language_id_is_inert_without_lingua(monkeypatch: pytest.MonkeyPatch) -> None:
    """Module absent (sys.modules -> None) : inerte et explicite, jamais un faux verdict."""
    monkeypatch.setitem(sys.modules, "lingua", None)
    gen._lingua_built.cache_clear()
    w = _window(_seg("s1", "Bonjour tout le monde, comment allez-vous aujourd'hui ?"))
    french = get_profile("fr")
    check = gen.check_target_language_id(w, {"s1": "Bonjour a tous."}, french)
    assert check.passed and check.details is not None and "inactif" in check.details
    check_on = gen.check_target_language_id(w, {"s1": "Bonjour a tous."}, french, enabled=True)
    assert check_on.passed
    assert check_on.severity.value == "warning", "lingua absent : warning inchange"
    assert check_on.details is not None and "inactif" in check_on.details, (
        "lingua absent : inactif, jamais d'echec"
    )
    assert gen._lingua_detector() == (None, None)


def test_target_language_id_detects_wrong_language(fake_lingua: None) -> None:
    """Avec `lingua` present (stub sys.modules) : la mauvaise langue est signalee,
    la bonne passe ; sous le seuil de confiance, jamais signale."""
    w = _window(
        _seg("s1", "French source segment long enough to be judged."),
        _seg("s2", "German source segment long enough to be judged."),
    )
    french = get_profile("fr")
    translations = {
        "s1": "French output segment long enough to be judged.",
        "s2": "German output segment long enough to be judged.",
    }
    check = gen.check_target_language_id(w, translations, french, enabled=True)
    assert not check.passed and check.segment_ids == ["s2"]
    assert check.severity.value == "blocking", "actif : echec bloquant (2026-12-08)"
    assert gen.check_target_language_id(
        w, {"s1": translations["s1"]}, french, enabled=True
    ).passed
    assert gen.check_target_language_id(
        w, translations, french, enabled=True, min_confidence=1.1
    ).passed, "sous le seuil de confiance (ici > 1) : indetermine, jamais signale"


def test_lingua_detector_is_built_once(fake_lingua: None) -> None:
    """Le detecteur est construit une seule fois (models `lingua` lourds)."""
    language_cls, builder_cls = gen._lingua_detector()
    assert language_cls is _FakeLinguaLanguage
    assert builder_cls is _FakeBuilder
    detector = gen._lingua_built()
    assert detector is not None
    assert gen._lingua_built() is detector


def test_target_language_id_with_real_lingua() -> None:
    """Chemin paquet reel : execute si l'extra `lingua` est installe, ignore sinon.

    Le stub ci-dessus prouve la logique sans dependance ; ce test garde la
    couverture du detecteur reel quand `uv sync --extra lingua` est utilise.
    """
    pytest.importorskip("lingua")
    gen._lingua_built.cache_clear()
    try:
        w = _window(
            _seg("s1", "Texte source suffisamment long pour etre juge."),
            _seg("s2", "Autre segment suffisamment long pour etre juge."),
        )
        french = get_profile("fr")
        translations = {
            "s1": "Il entra dans la piece sans un mot et regarda par la fenetre.",
            "s2": "Er betrat den Raum ohne ein Wort und sah aus dem Fenster hinaus.",
        }
        disabled = gen.check_target_language_id(w, translations, french)
        assert disabled.passed and disabled.details is not None and "inactif" in disabled.details
        check = gen.check_target_language_id(w, translations, french, enabled=True)
        assert not check.passed and check.segment_ids == ["s2"]
        assert gen.check_target_language_id(
            w, {"s1": translations["s1"]}, french, enabled=True
        ).passed
    finally:
        gen._lingua_built.cache_clear()


def test_generic_thresholds_keep_lingua_off_by_default() -> None:
    """Promotion is conditional: the default flag stays off (no behavior change)."""
    assert gen.GenericThresholds().lingua_enabled is False
    w = _window(_seg("s1", "Bonjour tout le monde, comment allez-vous aujourd'hui ?"))
    checks = gen.run_generic_checks(
        w, {"s1": "Bonjour a tous, comment allez-vous aujourd'hui ?"}, "fr", "fr"
    )
    language = next(c for c in checks if c.name == "target_language_id")
    assert language.passed
    assert language.severity.value == "warning", "defaut inactif : warning inchange"
    assert language.details is not None and "inactif" in language.details


def test_target_language_id_flag_off_stays_warning_even_with_lingua(
    fake_lingua: None,
) -> None:
    """The flag is the gate: a present `lingua` alone never turns the control on."""
    w = _window(_seg("s1", "German output segment long enough to be judged."))
    french = get_profile("fr")
    check = gen.check_target_language_id(w, {"s1": "German output long enough."}, french)
    assert check.passed
    assert check.severity.value == "warning"
    assert check.details is not None and "inactif" in check.details


def test_target_language_id_active_promotion_blocks(fake_lingua: None) -> None:
    """Active (flag on, lingua present): a wrong-language failure is blocking,
    and the severity is visible in the serialized check output."""
    w = _window(_seg("s1", "German output segment long enough to be judged."))
    french = get_profile("fr")
    check = gen.check_target_language_id(
        w, {"s1": "German output segment long enough."}, french, enabled=True
    )
    assert not check.passed and check.segment_ids == ["s1"]
    assert check.severity.value == "blocking"
    assert check.model_dump(mode="json")["severity"] == "blocking"


def test_target_language_id_active_pass_is_blocking_clean(fake_lingua: None) -> None:
    """Active and clean: the check passes, still graded blocking (its failure mode)."""
    w = _window(_seg("s1", "French output segment long enough to be judged."))
    french = get_profile("fr")
    check = gen.check_target_language_id(
        w, {"s1": "French output segment long enough."}, french, enabled=True
    )
    assert check.passed
    assert check.severity.value == "blocking"
    assert routing.route([check], None) == RoutingDecision.ACCEPTED


def test_target_language_id_known_wpilot_interjection_fp_is_visible(
    fake_lingua: None,
) -> None:
    """Documented FP (wpilot.c0012.p00001): a French interjection is misdetected
    and flagged. The FP is surfaced, not hidden; it is blocking when active and
    stays within the 2026-12-08 measurement bound (1/1010)."""
    w = _window(_seg("s1", "« Aïe, aïe, aïe, aïe, aïe ! »"))
    french = get_profile("fr")
    check = gen.check_target_language_id(
        w,
        {"s1": "« Aïe, aïe, aïe, aïe, aïe ! »"},
        french,
        enabled=True,
    )
    assert not check.passed and check.segment_ids == ["s1"]
    assert check.severity.value == "blocking"
    assert check.details is not None and "hors langue" in check.details


def test_target_language_id_promotion_does_not_affect_target_script(
    fake_lingua: None,
) -> None:
    """target_script stays blocking and its verdict is independent of lingua."""
    w = _window(_seg("s1", "Bonjour tout le monde, comment allez-vous aujourd'hui ?"))
    french = get_profile("fr")
    correct = gen.check_target_script(w, {"s1": "Bonjour tout le monde, bonjour ?"}, french)
    wrong = gen.check_target_script(
        w, {"s1": "大家好，你们今天怎么样？身体都还好吗？"}, french
    )
    assert correct.passed and correct.severity.value == "blocking"
    assert not wrong.passed and wrong.severity.value == "blocking"
    assert wrong.segment_ids == ["s1"]


def test_target_language_id_unsupported_target_language_is_inert(
    fake_lingua: None,
) -> None:
    """An unsupported target keeps the control inert and warning, flag or not."""
    w = _window(_seg("s1", "German output segment long enough to be judged."))
    other = get_profile("other")
    for enabled in (False, True):
        check = gen.check_target_language_id(
            w, {"s1": "German output segment long enough."}, other, enabled=enabled
        )
        assert check.passed
        assert check.severity.value == "warning"
        assert check.details is not None and "inactif" in check.details


def _active_pair_window() -> tuple[Window, dict[str, str]]:
    w = _window(
        _seg("s1", "Il entra dans la piece sans un mot et regarda par la fenetre."),
        _seg("s2", "Er betrat den Raum ohne ein Wort und sah hinaus."),
    )
    translations = {
        "s1": "French output segment one long enough to be judged.",
        "s2": "German output segment two long enough to be judged.",
    }
    return w, translations


def test_target_language_id_flag_toggles_severity(fake_lingua: None) -> None:
    """The flag alone toggles the grading: off inert warning, on blocking failure."""
    w, translations = _active_pair_window()
    off = gen.run_generic_checks(
        w, translations, "fr", "fr", gen.GenericThresholds(lingua_enabled=False)
    )
    off_check = next(c for c in off if c.name == "target_language_id")
    assert off_check.passed and off_check.severity.value == "warning"

    on = gen.run_generic_checks(
        w, translations, "fr", "fr", gen.GenericThresholds(lingua_enabled=True)
    )
    on_check = next(c for c in on if c.name == "target_language_id")
    assert not on_check.passed and on_check.segment_ids == ["s2"]
    assert on_check.severity.value == "blocking"


def test_target_language_id_active_failure_routes_only_named_segments(
    fake_lingua: None,
) -> None:
    """A blocking wrong-language failure repairs only its named segment, bounded."""
    w, translations = _active_pair_window()
    checks = gen.run_generic_checks(
        w, translations, "fr", "fr", gen.GenericThresholds(lingua_enabled=True)
    )
    language = next(c for c in checks if c.name == "target_language_id")
    assert not language.passed
    assert language.segment_ids == ["s2"], "failure is localized, never window-wide"
    assert routing.route(checks, None) == RoutingDecision.REPAIR
    targets = routing.repair_targets(w.segment_ids, [], checks)
    assert targets == ["s2"]
    assert targets == routing.repair_targets(w.segment_ids, [], checks), (
        "repair targets are deterministic: no growth or oscillation across calls"
    )


def test_target_language_id_active_promotion_leaves_other_checks_unchanged(
    fake_lingua: None,
) -> None:
    """Only target_language_id is regraded; every other generic check is identical."""
    w, translations = _active_pair_window()
    off = gen.run_generic_checks(
        w, translations, "fr", "fr", gen.GenericThresholds(lingua_enabled=False)
    )
    on = gen.run_generic_checks(
        w, translations, "fr", "fr", gen.GenericThresholds(lingua_enabled=True)
    )
    off_sev = {c.name: c.severity.value for c in off if c.name != "target_language_id"}
    on_sev = {c.name: c.severity.value for c in on if c.name != "target_language_id"}
    assert on_sev == off_sev
    assert {c.name for c in on} == {c.name for c in off}
    target_script_on = next(c for c in on if c.name == "target_script")
    assert target_script_on.severity.value == "blocking"


def test_encoding_detects_mojibake() -> None:
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    assert gen.check_encoding(w, {"s1": "Texte propre, sans mojibake ici."}).passed
    for bad in ("Texte corrompu Ã© ici, long.", "Texte avec \ufffd remplacement.", "â€™ apostrophe"):
        check = gen.check_encoding(w, {"s1": bad})
        assert not check.passed, bad
        assert check.severity.value == "blocking"


def test_meta_text_detects_author_markers() -> None:
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    assert gen.check_meta_text(w, {"s1": "Il entra dans la pièce sans un mot."}).passed
    for bad in ("Translator: John Doe\nIl entra.", "Note du traducteur : voir glossaire.", "Editor: Jane"):
        check = gen.check_meta_text(w, {"s1": bad})
        assert not check.passed, bad
        assert check.severity.value == "warning"


def test_meta_text_detects_translator_meta_fences_and_json() -> None:
    """B-5 item 3 : formules méta, fences Markdown, balises de raisonnement, JSON parasite."""
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    assert gen.check_meta_text(w, {"s1": "Il entra dans la pièce sans un mot."}).passed
    for bad in (
        "Voici la traduction :\nIl entra dans la pièce.",
        "Here is the translation of the passage.",
        "```json\n{\"target\": \"Il entra.\"}\n```",
        "<think>Il faut traduire ce segment.```",
        '{"translations": [{"id": "s1", "target": "Il entra."}]}',
        "[{\"id\": \"s1\"}]",
    ):
        check = gen.check_meta_text(w, {"s1": bad})
        assert not check.passed, bad
        assert check.severity.value == "warning"


def test_balanced_delimiters() -> None:
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    assert gen.check_balanced_delimiters(w, {"s1": "Il dit : « Bonjour (tout le monde) ! »"}).passed
    check = gen.check_balanced_delimiters(w, {"s1": "Il dit : « Bonjour (tout le monde ! »"})
    assert not check.passed and check.severity.value == "warning"
    assert not gen.check_balanced_delimiters(w, {'s1': 'Il dit : "Bonjour.'}).passed


def test_balanced_delimiters_compares_against_source() -> None:
    """Revue locale : la source sert de référence — une citation multi-paragraphes
    (`«` en tête, `»` seulement en fin du dernier paragraphe), une amorce `1)`
    ou une émoticône `:)` ne sont **jamais** des paires rompues ; seule une
    rupture introduite par la traduction est signalée (et n'entraîne donc plus
    de fausse re-traduction de seconde chance)."""
    quote_start = _window(_seg("s1", "「你好，"))
    assert gen.check_balanced_delimiters(
        quote_start, {"s1": "« Bonjour à tous,"}
    ).passed, "citation multi-paragraphes : la source est déjà ouverte"

    list_marker = _window(_seg("s1", "1) 他来了。"))
    assert gen.check_balanced_delimiters(list_marker, {"s1": "1) Il vint."}).passed

    emoticon = _window(_seg("s1", "他来了。"))
    assert gen.check_balanced_delimiters(emoticon, {"s1": "Il vint :)"}).passed

    broken = _window(_seg("s1", "Il dit (chose) ici dans la chambre."))
    check = gen.check_balanced_delimiters(broken, {"s1": "Il dit chose) ici dans la chambre."})
    assert not check.passed, "parenthèse ouverte supprimée : rupture introduite par la traduction"


def test_ngram_repetition_detects_loops() -> None:
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    french = get_profile("fr")
    assert gen.check_ngram_repetition(
        w, {"s1": "Il marcha longtemps dans la forêt sans rien rencontrer."}, french
    ).passed
    loop = gen.check_ngram_repetition(w, {"s1": "bla bla bla bla bla bla"}, french)
    assert not loop.passed and loop.severity.value == "warning"
    phrase_loop = gen.check_ngram_repetition(w, {"s1": "il revint chez lui il revint chez lui"}, french)
    assert not phrase_loop.passed, "boucle de texte entier (moitié = moitié)"


def test_ngram_repetition_spares_rhetoric_and_source_repeats() -> None:
    """Revue locale : les motifs courts exigent plus de répétitions (rhétorique
    légitime), et une répétition déjà présente dans la source n'est jamais une
    boucle de génération."""
    french = get_profile("fr")
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    assert gen.check_ngram_repetition(
        w, {"s1": "Non, non, non ! Je refuse de partir sans lui."}, french
    ).passed, "3 répétitions d'un mot : rhétorique, seuil à 5 pour les motifs courts"
    assert gen.check_ngram_repetition(
        w, {"s1": "Vite, vite ! Il faut partir avant la nuit."}, french
    ).passed

    echoed = _window(_seg("s1", "bla bla bla bla bla bla il continua."))
    assert gen.check_ngram_repetition(
        echoed,
        {"s1": "bla bla bla bla bla bla il continua."},
        french,
        source=french,
    ).passed, "anaphore déjà dans la source : jamais une boucle"

    assert not gen.check_ngram_repetition(
        w, {"s1": "bla bla bla bla bla bla"}, french, source=french
    ).passed, "introduite par la traduction (source sans répétition) : boucle"


def test_ngram_repetition_cjk_characters() -> None:
    """Cible non espacée : jetons caractères, pas de mots."""
    w = _window(_seg("s1", "Texte source suffisamment long pour être jugé."))
    chinese = get_profile("zh-s")
    assert gen.check_ngram_repetition(w, {"s1": "他走进了森林里，什么也没有遇到。"}, chinese).passed
    check = gen.check_ngram_repetition(w, {"s1": "哈哈哈哈哈哈哈哈哈哈哈哈"}, chinese)
    assert not check.passed


def test_run_generic_checks_order_and_thresholds() -> None:
    w = _window(_seg("s1", "Lin Daiyu parla doucement dans le jardin en fleurs du domaine."))
    near_copy = {"s1": "Lin Daiyu parla doucement dans le jardin en fleurs du grand domaine."}
    checks = gen.run_generic_checks(
        w,
        near_copy,
        "fr",
        "fr",
        gen.GenericThresholds(copy_of_source_ratio=100.0),
    )
    assert [c.name for c in checks] == [
        "copy_of_source",
        "target_script",
        "target_language_id",
        "encoding",
        "meta_text",
        "balanced_delimiters",
        "ngram_repetition",
    ]
    assert checks[0].passed, "seuil de similarité paramétré (100 : la copie quasi identique passe)"
    strict = gen.run_generic_checks(
        w,
        near_copy,
        "fr",
        "fr",
        gen.GenericThresholds(copy_of_source_ratio=90.0),
    )
    assert not strict[0].passed, "seuil de similarité paramétré (90 : la copie quasi identique tombe)"
