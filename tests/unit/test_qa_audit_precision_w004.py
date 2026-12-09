"""QA/audit precision of run w004: real false positives and true positives.

Each fixture reuses an exact segment of run w004 (`w004.c0001/2/3`) and pins
the expected behavior:

- `小黑点` is not a mention of Xiao Hei (alias nested in a compound);
- `le Vieux` is recognized in its French contractions (`du Vieux`,
  `au Vieux`) but stays absent from "mon garcon" (blocking true positive);
- `cristal-cerveau` is recognized in the irregular plural (`cristaux-cerveaux`);
- the asymmetric T-V matrix 李耀 -> 肥龙 (`vous`) is not applied in
  reverse: the explicit register of the source (`你` = tu) decides, without
  oscillation;
- "par Li Yao" is not the antecedent of "elle" (the device, not Li Yao),
  whereas an "Elle" attributable to a single entity is still flagged;
- `九千五` (9500) rendered "neuf mille cinq" (9005) is a blocking error.

Hermetic: no LLM, no database, no pipeline.
"""

from __future__ import annotations

from factory.audit.arc_audit import check_term_variants, check_tu_vous
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    Entity,
    EntityType,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType
from factory.models.translation import SceneAnalysis, Speaker
from factory.qa import deterministic as det
from factory.qa import term_check
from factory.qa.term_check import MatchMode


def _seg(
    seg_id: str,
    text: str,
    seg_type: SegmentType = SegmentType.NARRATION,
    *,
    chapter_index: int = 1,
) -> Segment:
    return Segment(
        id=seg_id,
        chapter_index=chapter_index,
        index=1,
        source_text=text,
        source_hash="h" * 64,
        char_count=len(text),
        type=seg_type,
    )


def _window(*segments: Segment, chapter_index: int = 1) -> Window:
    return Window(work_id="w004", chapter_index=chapter_index, segments=tuple(segments))


def _bible() -> Bible:
    entities = [
        Entity(
            id="w004.e_ly",
            work_id="w004",
            type=EntityType.CHARACTER,
            canonical_form="李耀",
            gender="masculine",
        ),
        Entity(
            id="w004.e_fl",
            work_id="w004",
            type=EntityType.CHARACTER,
            canonical_form="肥龙",
            gender="masculine",
        ),
        Entity(
            id="w004.e_lao",
            work_id="w004",
            type=EntityType.CHARACTER,
            canonical_form="老爹",
            gender="masculine",
        ),
        Entity(
            id="w004.e_xh",
            work_id="w004",
            type=EntityType.CHARACTER,
            canonical_form="小黑",
            gender="masculine",
        ),
        Entity(
            id="w004.e_lw",
            work_id="w004",
            type=EntityType.CHARACTER,
            canonical_form="老王头",
            gender="masculine",
        ),
        Entity(
            id="w004.e_nao",
            work_id="w004",
            type=EntityType.ITEM,
            canonical_form="晶脑",
        ),
    ]
    aliases = [
        Alias(entity_id="w004.e_ly", alias_form="李耀", frequency=100),
        Alias(entity_id="w004.e_fl", alias_form="肥龙", frequency=50),
        Alias(entity_id="w004.e_lao", alias_form="老爹", frequency=30),
        Alias(entity_id="w004.e_xh", alias_form="小黑", frequency=10),
        Alias(entity_id="w004.e_lw", alias_form="老王头", frequency=10),
        Alias(entity_id="w004.e_nao", alias_form="晶脑", frequency=40),
    ]
    decisions = [
        TermDecision(id="d1", entity_id="w004.e_ly", target_form="Li Yao", version=1),
        TermDecision(id="d2", entity_id="w004.e_fl", target_form="Fei Long", version=1),
        TermDecision(id="d3", entity_id="w004.e_lao", target_form="le Vieux", version=1),
        TermDecision(id="d4", entity_id="w004.e_xh", target_form="Xiao Hei", version=1),
        TermDecision(id="d5", entity_id="w004.e_lw", target_form="Lao Wang", version=1),
        TermDecision(
            id="d6", entity_id="w004.e_nao", target_form="cristal-cerveau", version=1
        ),
    ]
    rules = [
        AddressRule(entity_a="w004.e_ly", entity_b="w004.e_fl", form="vous", version=1),
        AddressRule(entity_a="w004.e_fl", entity_b="w004.e_ly", form="tu", version=1),
        AddressRule(entity_a="w004.e_ly", entity_b="w004.e_lw", form="vous", version=1),
        AddressRule(entity_a="w004.e_lw", entity_b="w004.e_ly", form="tu", version=1),
    ]
    return Bible(
        work_id="w004",
        version=1,
        entities=entities,
        aliases=aliases,
        decisions=decisions,
        address_rules=rules,
    )


def _index(bible: Bible) -> AliasIndex:
    return AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])


def _visible() -> set[str]:
    return {e.id for e in _bible().entities}


# --- Termes -----------------------------------------------------------------


def test_term_variant_compound_alias_ignored_in_audit() -> None:
    """`小黑点` (little dots) is not the mention of the entity Xiao Hei."""
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00026",
        "此时爆炸带来的遮天蔽日的烟尘仍未散去,十几个小黑点混杂其中,根本分辨不清楚.",
    )
    findings = check_term_variants(
        [seg],
        {"w004.c0001.p00026": "les petits points noirs s'y mêlaient, impossibles à distinguer."},
        bible,
        _index(bible),
        "fr",
        visible_entities=_visible(),
        source_language="zh-s",
    )
    assert findings == []


def test_term_variant_article_contraction_accepted_in_audit() -> None:
    """`le Vieux` is present in "du Vieux" / "au Vieux"."""
    bible = _bible()
    segments = [
        _seg(
            "w004.c0002.p00067",
            "如果不是\"老爹\"的出现,李耀可能会在垃圾场里一直厮混.",
        ),
        _seg(
            "w004.c0003.p00013",
            "这段梦魇是他最大的秘密,连老爹都没告诉过.",
        ),
    ]
    translations = {
        "w004.c0002.p00067": "Sans l'arrivée du Vieux, Li Yao aurait traîné dans la décharge.",
        "w004.c0003.p00013": "Il ne l'avait même jamais raconté au Vieux.",
    }
    findings = check_term_variants(
        segments,
        translations,
        bible,
        _index(bible),
        "fr",
        visible_entities=_visible(),
        source_language="zh-s",
    )
    assert findings == []


def test_term_variant_true_positive_le_vieux_absent_still_blocking() -> None:
    """`老爹` rendered "mon garcon": the imposed term is missing, blocking preserved."""
    bible = _bible()
    seg = _seg(
        "w004.c0002.p00075",
        "\"答应老爹,好好念书,争取考上大学,成为修真者!\"",
        SegmentType.DIALOGUE,
        chapter_index=2,
    )
    findings = check_term_variants(
        [seg],
        {
            "w004.c0002.p00075": (
                "\"Promets-moi, mon garçon, d'étudier sérieusement, d'entrer à l'université.\""
            )
        },
        bible,
        _index(bible),
        "fr",
        visible_entities=_visible(),
        source_language="zh-s",
    )
    assert len(findings) == 1
    assert findings[0].kind == "term_variant"
    assert findings[0].entity_id == "w004.e_lao"
    assert findings[0].severity == "blocking"


def test_term_variant_plural_hyphen_compound_accepted_in_audit() -> None:
    """`cristal-cerveau` is recognized in "cristaux-cerveaux"."""
    bible = _bible()
    segments = [
        _seg(
            "w004.c0002.p00009",
            "一进房门,首先印入眼帘的是用绳子从天花板上垂挂下来的上百台晶脑.",
        ),
        _seg(
            "w004.c0002.p00010",
            "这些晶脑大部分都是数百年前的老古董.",
        ),
    ]
    translations = {
        "w004.c0002.p00009": "on voyait une centaine de cristaux-cerveaux suspendus au plafond.",
        "w004.c0002.p00010": "La plupart de ces cristaux-cerveaux étaient de vieilles antiquités.",
    }
    findings = check_term_variants(
        segments,
        translations,
        bible,
        _index(bible),
        "fr",
        visible_entities=_visible(),
        source_language="zh-s",
    )
    assert findings == []


def test_term_contractions_require_decided_article() -> None:
    """`du/au` are only allowed for a decided form with a definite article."""
    assert term_check.term_present("le Vieux", "du Vieux", MatchMode.EXACT)
    assert term_check.term_present("le Vieux", "au Vieux", MatchMode.EXACT)
    assert term_check.term_present("les Anciens", "des Anciens", MatchMode.EXACT)
    # Without an article in the decided form, no contraction is fabricated:
    # the bare form is still required.
    assert not term_check.term_present("le Vieux", "vieux", MatchMode.EXACT)


def test_term_plural_alternation_does_not_accept_another_word() -> None:
    """Plural tolerance does not recognize another compound."""
    assert term_check.term_present(
        "cristal-cerveau", "cristaux-cerveaux", MatchMode.PREFERRED
    )
    assert not term_check.term_present(
        "cristal-cerveau", "cristal-memoire", MatchMode.PREFERRED
    )
    assert not term_check.term_present(
        "cristal-cerveau", "cristal", MatchMode.PREFERRED
    )


# --- Tu / vous --------------------------------------------------------------


def test_tu_vous_asymmetric_fallback_does_not_apply_reversed_rule() -> None:
    """Matrix 李耀->肥龙 "vous" + source `你`: conflict, no reverse rule.

    p00076 (李耀 speaks): the directed rule "vous" contradicts the source register
    "tu"; without a scene, we abstain instead of applying the reverse rule or
    deciding at random. p00077 (肥龙 speaks) follows the reverse rule "tu", so
    consistent.
    """
    bible = _bible()
    segments = [
        _seg(
            "w004.c0001.p00076",
            (
                "李耀笑眯眯道:\"肥龙,大家都是出来讨生活,不就是上次抢了你一台'星光'级晶脑,"
                "又不是杀了你老爸,至于这么不死不休吗?\""
            ),
            SegmentType.DIALOGUE,
        ),
        _seg(
            "w004.c0001.p00077",
            "\"你......\"肥龙没想到李耀会来这么一出,顿时愣了.",
            SegmentType.DIALOGUE,
        ),
    ]
    translations = {
        "w004.c0001.p00076": "Li Yao dit : \"Fei Long, je t'ai juste piqué un cristal-cerveau, ton père...\"",
        "w004.c0001.p00077": "\"Toi...\" Fei Long ne s'attendait pas à un tel coup.",
    }
    check = det.check_tu_vous(
        _window(*segments),
        translations,
        bible,
        _index(bible),
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_tu_vous_audit_asymmetric_does_not_apply_reversed_rule() -> None:
    """The audit flags neither p00076 (conflict) nor p00077 (consistent reverse rule)."""
    bible = _bible()
    segments = [
        _seg(
            "w004.c0001.p00076",
            "李耀笑眯眯道:\"肥龙,大家都是出来讨生活,不就是上次抢了你一台晶脑吗?\"",
            SegmentType.DIALOGUE,
        ),
        _seg(
            "w004.c0001.p00077",
            "\"你......\"肥龙没想到李耀会来这么一出.",
            SegmentType.DIALOGUE,
        ),
    ]
    translations = {
        "w004.c0001.p00076": "Li Yao dit : \"Fei Long, je t'ai juste piqué un cristal-cerveau.\"",
        "w004.c0001.p00077": "\"Toi...\" Fei Long ne s'attendait pas à un tel coup.",
    }
    findings = check_tu_vous(
        segments,
        translations,
        bible,
        _index(bible),
        "fr",
        chapter_index=1,
        present={"w004.e_ly", "w004.e_fl"},
        source_language="zh-s",
    )
    assert findings == []


def test_tu_vous_conflict_between_matrix_and_source_abstains() -> None:
    """Conflict matrix "vous" / source `你`: both outputs pass.

    Without a scene, deciding at random would produce a false positive (tu) or an
    oscillation (vous). Abstention is the documented compromise.
    """
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00095",
        "李耀笑眯眯道:\"肥龙,你来了。\"",
        SegmentType.DIALOGUE,
    )
    for target in (
        "Li Yao dit : \"Fei Long, tu es venu.\"",
        "Li Yao dit : \"Fei Long, vous êtes venu.\"",
    ):
        findings = check_tu_vous(
            [seg],
            {seg.id: target},
            bible,
            _index(bible),
            "fr",
            chapter_index=1,
            present={"w004.e_ly", "w004.e_fl"},
            source_language="zh-s",
        )
        assert findings == [], target


def test_tu_vous_true_positive_when_source_is_formal() -> None:
    """Source `您` (vous) rendered "tu": the directed rule stays applied."""
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00090",
        "李耀对肥龙说:\"请您收下。\"",
        SegmentType.DIALOGUE,
    )
    findings = check_tu_vous(
        [seg],
        {"w004.c0001.p00090": "Li Yao dit à Fei Long : \"tu acceptes.\""},
        bible,
        _index(bible),
        "fr",
        chapter_index=1,
        present={"w004.e_ly", "w004.e_fl"},
        source_language="zh-s",
    )
    assert len(findings) == 1
    assert findings[0].kind == "tu_vous"
    assert findings[0].segment_id == "w004.c0001.p00090"


def test_tu_vous_p00035_laowang_informal_passes() -> None:
    """p00035: 李耀 -> 老王 ("vous") but source `你`; "tu" is not an FP."""
    bible = _bible()
    seg = _seg(
        "w004.c0003.p00035",
        (
            "\"少来,就算你输光了裤衩,也别想着从我这里杀价!\"李耀毫不客气地拍掉了"
            "老王头伸过来的爪子."
        ),
        SegmentType.DIALOGUE,
        chapter_index=3,
    )
    findings = check_tu_vous(
        [seg],
        {
            "w004.c0003.p00035": (
                "\"Arrête, même si tu as perdu jusqu'à ton caleçon, ne compte pas "
                "me faire baisser le prix !\" Li Yao écarta la main de Lao Wang."
            )
        },
        bible,
        _index(bible),
        "fr",
        chapter_index=3,
        present={"w004.e_ly", "w004.e_lw"},
        source_language="zh-s",
    )
    assert findings == []


def test_tu_vous_direction_inferred_without_source_register() -> None:
    """Without a source marker, the speaker is attributed: only its rule applies.

    `李耀` speaks to `肥龙` (rule 李耀 -> 肥龙 "vous"); the reverse rule
    (肥龙 -> 李耀 "tu") must not be applied.
    """
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00091",
        "\"滚开!\"李耀对肥龙吼道.",
        SegmentType.DIALOGUE,
    )
    ok = check_tu_vous(
        [seg],
        {"w004.c0001.p00091": "\"Dégage !\" Li Yao hurla à Fei Long, vous toisant."},
        bible,
        _index(bible),
        "fr",
        chapter_index=1,
        present={"w004.e_ly", "w004.e_fl"},
        source_language="zh-s",
    )
    assert ok == []
    wrong = check_tu_vous(
        [seg],
        {"w004.c0001.p00091": "\"Dégage !\" Li Yao hurla à Fei Long, tu le toisant."},
        bible,
        _index(bible),
        "fr",
        chapter_index=1,
        present={"w004.e_ly", "w004.e_fl"},
        source_language="zh-s",
    )
    assert len(wrong) == 1 and wrong[0].segment_id == "w004.c0001.p00091"


def test_tu_vous_scene_matrix_wins_over_source_register() -> None:
    """With a scene, the dated matrix wins: `您` is not a shortcut.

    The source says `你` (tu) but the scene establishes 李耀 -> 肥龙 ("vous"):
    a tutoying translation is still flagged. Without a scene, the source register
    would have decided; this is the documented compromise, limited to the no-scene fallback.
    """
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00092",
        "李耀笑眯眯道:\"肥龙,你来了。\"",
        SegmentType.DIALOGUE,
    )
    scene = SceneAnalysis(
        speakers=[Speaker(segment_id=seg.id, entity="李耀", addressed_to="肥龙")]
    )
    flagged = det.check_tu_vous(
        _window(seg),
        {seg.id: "\"Fei Long, tu es venu.\""},
        bible,
        _index(bible),
        "fr",
        scene=scene,
        source_language="zh-s",
    )
    assert not flagged.passed
    assert flagged.segment_ids == [seg.id]
    consistent = det.check_tu_vous(
        _window(seg),
        {seg.id: "\"Fei Long, vous êtes venu.\""},
        bible,
        _index(bible),
        "fr",
        scene=scene,
        source_language="zh-s",
    )
    assert consistent.passed, consistent.details


def test_tu_vous_indeterminate_direction_is_not_judged() -> None:
    """Two contradictory symmetric rules, no register, no scene.

    The narration cites two names around quotation marks but is not a dialogue:
    the direction must not be invented, the segment is not judged.
    """
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00093",
        "\"滚开!\"李耀对肥龙吼道.",
        SegmentType.NARRATION,
    )
    findings = check_tu_vous(
        [seg],
        {seg.id: "\"Dégage !\" Li Yao hurla à Fei Long, tu le toisant."},
        bible,
        _index(bible),
        "fr",
        chapter_index=1,
        present={"w004.e_ly", "w004.e_fl"},
        source_language="zh-s",
    )
    assert findings == []


def test_tu_vous_compound_alias_is_not_a_pair_member() -> None:
    """`小黑点` does not make Xiao Hei present in a T-V pair."""
    bible = _bible()
    rule = AddressRule(
        entity_a="w004.e_ly", entity_b="w004.e_xh", form="vous", version=1
    )
    bible = bible.model_copy(update={"address_rules": [*bible.address_rules, rule]})
    seg = _seg(
        "w004.c0001.p00094",
        "李耀看着小黑点,不知道对方在说什么.",
        SegmentType.DIALOGUE,
    )
    findings = check_tu_vous(
        [seg],
        {seg.id: "Li Yao regardait les petits points noirs, tu ne comprends rien."},
        bible,
        _index(bible),
        "fr",
        chapter_index=1,
        present={"w004.e_ly", "w004.e_xh"},
        source_language="zh-s",
    )
    assert findings == []


# --- Gender -----------------------------------------------------------------


def test_gender_agent_phrase_is_not_the_antecedent() -> None:
    """p00024: "elle" refers to the device, not Li Yao ("par Li Yao")."""
    bible = _bible()
    seg = _seg(
        "w004.c0001.p00024",
        "而经过李耀的改装,却变成了提醒他垃圾船即将出现.",
    )
    check = det.check_gender_agreement(
        _window(seg),
        {
            "w004.c0001.p00024": (
                "Mais après modification par Li Yao, elle était devenue un signal "
                "lui annonçant l'arrivée imminente des vaisseaux-poubelles."
            )
        },
        bible,
        _index(bible),
        "fr",
    )
    assert check.passed, check.details


def test_gender_standalone_entity_opposite_pronoun_still_flagged() -> None:
    """True positive preserved: a lone masculine entity referred to by "Elle"."""
    bible = _bible()
    seg = _seg("w004.c0001.p00100", "小黑走了进来.", SegmentType.NARRATION)
    check = det.check_gender_agreement(
        _window(seg),
        {"w004.c0001.p00100": "Elle entra dans la pièce."},
        bible,
        _index(bible),
        "fr",
    )
    assert not check.passed


# --- Numbers ----------------------------------------------------------------


def test_numbers_jiuqianwu_is_blocking_and_localized() -> None:
    """`九千五` (9500) rendered "neuf mille cinq" (9005): blocking error."""
    seg = _seg(
        "w004.c0003.p00039",
        "老王显然识货,接过光幕仪扫了一眼,直接说道:\"一口价,九千五!\"",
        SegmentType.DIALOGUE,
        chapter_index=3,
    )
    check = det.check_numbers(
        _window(seg, chapter_index=3),
        {"w004.c0003.p00039": "Lao Wang déclara : \"Prix ferme : neuf mille cinq !\""},
        "zh-s",
        "fr",
    )
    assert not check.passed
    assert check.severity.value == "blocking"
    assert check.segment_ids == ["w004.c0003.p00039"]


def test_numbers_jiuqianwu_correct_target_passes() -> None:
    """The same value rendered "neuf mille cinq cents" (9500) passes."""
    seg = _seg(
        "w004.c0003.p00039",
        "\"一口价,九千五!\"",
        SegmentType.DIALOGUE,
        chapter_index=3,
    )
    check = det.check_numbers(
        _window(seg, chapter_index=3),
        {"w004.c0003.p00039": "\"Prix ferme : neuf mille cinq cents !\""},
        "zh-s",
        "fr",
    )
    assert check.passed, check.details