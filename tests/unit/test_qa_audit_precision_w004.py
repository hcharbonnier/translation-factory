"""Précision QA/audit du run w004 : faux positifs réels et vrais positifs.

Chaque fixture reprend un segment exact du run w004 (`w004.c0001/2/3`) et fige
le comportement attendu :

- `小黑点` n'est pas une mention de Xiao Hei (alias imbriqué dans un composé) ;
- `le Vieux` est reconnu dans ses contractions françaises (`du Vieux`,
  `au Vieux`) mais reste absent de « mon garçon » (vrai positif bloquant) ;
- `cristal-cerveau` est reconnu au pluriel irrégulier (`cristaux-cerveaux`) ;
- la matrice T-V asymétrique 李耀 -> 肥龙 (`vous`) n'est pas appliquée à
  l'envers : le registre explicite du source (`你` = tu) tranche, sans
  oscillation ;
- « par Li Yao » n'est pas l'antécédent de « elle » (l'appareil, pas Li Yao),
  alors qu'un « Elle » attribuable à une entité seule reste signalé ;
- `九千五` (9500) rendu « neuf mille cinq » (9005) est une erreur bloquante.

Hermétique : aucun LLM, aucune base, aucun pipeline.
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
    """`小黑点` (petits points) n'est pas la mention de l'entité Xiao Hei."""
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
    """`le Vieux` est présent dans « du Vieux » / « au Vieux »."""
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
    """`老爹` rendu « mon garçon » : le terme imposé manque, blocage conservé."""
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
    """`cristal-cerveau` est reconnu dans « cristaux-cerveaux »."""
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
    """`du/au` ne sont admis que pour une forme décidée avec article définie."""
    assert term_check.term_present("le Vieux", "du Vieux", MatchMode.EXACT)
    assert term_check.term_present("le Vieux", "au Vieux", MatchMode.EXACT)
    assert term_check.term_present("les Anciens", "des Anciens", MatchMode.EXACT)
    # Sans article dans la forme décidée, aucune contraction n'est fabriquée :
    # la forme nue reste exigée.
    assert not term_check.term_present("le Vieux", "vieux", MatchMode.EXACT)


def test_term_plural_alternation_does_not_accept_another_word() -> None:
    """La tolérance de pluriel ne reconnaît pas un autre composé."""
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
    """Matrice 李耀->肥龙 « vous » + source `你` : conflit, aucune règle inverse.

    p00076 (李耀 parle) : la règle dirigée « vous » contredit le registre source
    « tu » ; sans scène, on s'abstient au lieu d'appliquer la règle inverse ou de
    trancher au hasard. p00077 (肥龙 parle) suit la règle inverse « tu », donc
    cohérent.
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
    """L'audit ne signale ni p00076 (conflit) ni p00077 (règle inverse cohérente)."""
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
    """Conflit matrice « vous » / source `你` : les deux sorties passent.

    Sans scène, trancher au hasard produirait un faux positif (tu) ou une
    oscillation (vous). L'abstention est le compromis documenté.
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
    """Source `您` (vous) rendu « tu » : la règle dirigée reste appliquée."""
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
    """p00035 : 李耀 -> 老王 (« vous ») mais source `你` ; « tu » n'est pas un FP."""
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
    """Sans marqueur source, le locuteur est attribué : seule sa règle s'applique.

    `李耀` parle à `肥龙` (règle 李耀 -> 肥龙 « vous ») ; la règle inverse
    (肥龙 -> 李耀 « tu ») ne doit pas être appliquée.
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
    """Avec une scène, la matrice datée prime : `您` n'est pas un raccourci.

    La source dit `你` (tu) mais la scène établit 李耀 -> 肥龙 (« vous ») :
    une traduction tutoyante reste signalée. Sans scène, le registre source
    aurait tranché ; c'est le compromis documenté, limité au repli sans scène.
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
    """Deux règles symétriques contradictoires, aucun registre, aucune scène.

    Le récit cite deux noms autour de guillemets mais n'est pas un dialogue :
    la direction ne doit pas être inventée, le segment n'est pas jugé.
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
    """`小黑点` ne rend pas Xiao Hei présent dans un couple T-V."""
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


# --- Genre ------------------------------------------------------------------


def test_gender_agent_phrase_is_not_the_antecedent() -> None:
    """p00024 : « elle » reprend l'appareil, pas Li Yao (« par Li Yao »)."""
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
    """Vrai positif conservé : entité masculine seule reprise par « Elle »."""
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


# --- Nombres ----------------------------------------------------------------


def test_numbers_jiuqianwu_is_blocking_and_localized() -> None:
    """`九千五` (9500) rendu « neuf mille cinq » (9005) : erreur bloquante."""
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
    """La même valeur rendue « neuf mille cinq cents » (9500) passe."""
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