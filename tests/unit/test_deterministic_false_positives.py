"""Regressions des faux positifs du QA deterministe mesures sur w002 puis w003.

Chaque test reproduit un cas reel (alias en sous-chaine, idiome numerique,
pronom reprenant un objet, terme generique nu, matrice T-V dirigee, groupement
par espace, identifiants 4S/11款, pluriel d'un terme) et fixe le comportement
attendu. Les contre-exemples conservent les vrais positifs. Hermetique : aucun
LLM, aucune base, aucun pipeline.
"""

from __future__ import annotations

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


def test_names_alias_inside_compound_word_is_not_a_mention() -> None:
    """FP w002 : `小黑` (surnom) ne matche pas dans `小黑点` (`Point noir`)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑点落在地上。"))
    check = det.check_names(
        window,
        {"s1": "Un petit point noir tomba au sol."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_names_compound_guard_keeps_standalone_mentions() -> None:
    """Contre-exemple : une mention autonome suivie d'un verbe reste controlee."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑笑了。"))
    check = det.check_names(
        window,
        {"s1": "Le garcon sourit."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_idiom_is_not_a_quantity() -> None:
    """FP w002 : `三七二十一` (idiome) n'est pas le nombre 21."""
    window = _window(_seg("s1", "不管三七二十一，他冲了进去。"))
    check = det.check_numbers(
        window,
        {"s1": "Quoi qu'il arrive, il se precipita a l'interieur."},
    )
    assert check.passed, check.details


def test_numbers_valid_structured_numeral_still_required() -> None:
    """Contre-exemple : `三百二十一` reste une quantite exacte (321)."""
    window = _window(_seg("s1", "他带了三百二十一人。"))
    assert not det.check_numbers(
        window, {"s1": "Il vint avec des gens."}
    ).passed


def test_numbers_explicit_zero_stays_valid() -> None:
    """Une sequence avec zero explicite (`一千零五`) n'est pas un idiome (1005)."""
    window = _window(_seg("s1", "他买了一千零五本书。"))
    assert not det.check_numbers(
        window, {"s1": "Il acheta des livres."}
    ).passed


def test_gender_pronoun_referring_to_object_is_not_attributed() -> None:
    """FP w002 : `Elle` reprend `l'epee`, pas Li Yao (masculin)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Li Yao", version=1)
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1")])
    window = _window(_seg("s1", "Li Yao regarda l'epee."))
    check = det.check_gender_agreement(
        window,
        {"s1": "Li Yao regarda l'epee. Elle scintillait."},
        bible,
        index,
        "fr",
    )
    assert check.passed, check.details


def test_gender_real_contradiction_still_reported() -> None:
    """Contre-exemple : un marqueur sans nom concurrent reste attribue a l'entite."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Li Yao", version=1)
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1")])
    window = _window(_seg("s1", "Li Yao"))
    check = det.check_gender_agreement(
        window, {"s1": "Li Yao entra. Elle etait la."}, bible, index, "fr"
    )
    assert not check.passed


def test_names_generic_term_does_not_require_specific_variant() -> None:
    """FP w002 : `联邦` generique rendu `la Federation` (decision = nom complet)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.FACTION,
                canonical_form="星耀联邦",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Federation de Xingyao",
                version=1,
            )
        ],
        aliases=[
            Alias(entity_id="w1.e1", alias_form="联邦"),
            Alias(entity_id="w1.e1", alias_form="Federation"),
        ],
    )
    index = AliasIndex([("星耀联邦", "w1.e1"), ("联邦", "w1.e1")])
    window = _window(_seg("s1", "联邦的人来了。"))
    check = det.check_names(
        window,
        {"s1": "Les gens de la Federation arriverent."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def _bible_tu_vous(*rules: AddressRule) -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id=entity_id,
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=entity_id,
            )
            for entity_id in ("A", "B")
        ],
        address_rules=list(rules),
    )


def test_tu_vous_applies_the_directed_address_matrix() -> None:
    """FP w002 : A->B « tu » ne doit pas subir la regle symetrique B->A « vous »."""
    window = _window(_seg("s1", "A B", SegmentType.DIALOGUE))
    check = det.check_tu_vous(
        window,
        {"s1": "Tu pars."},
        _bible_tu_vous(
            AddressRule(entity_a="A", entity_b="B", form="tu"),
            AddressRule(entity_a="B", entity_b="A", form="vous"),
        ),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=SceneAnalysis(
            speakers=[Speaker(segment_id="s1", entity="A", addressed_to="B")]
        ),
    )
    assert check.passed, check.details


def test_tu_vous_directed_matrix_still_reports_the_reverse_violation() -> None:
    """Contre-exemple : B->A « vous » rendu « tu » reste une violation."""
    window = _window(_seg("s1", "A B", SegmentType.DIALOGUE))
    check = det.check_tu_vous(
        window,
        {"s1": "Tu pars."},
        _bible_tu_vous(
            AddressRule(entity_a="A", entity_b="B", form="tu"),
            AddressRule(entity_a="B", entity_b="A", form="vous"),
        ),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
        scene=SceneAnalysis(
            speakers=[Speaker(segment_id="s1", entity="B", addressed_to="A")]
        ),
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_tu_vous_single_rule_not_applied_to_unrelated_segments() -> None:
    """FP w002 : sans scene, une regle unique ne couvre pas la narration."""
    window = _window(
        _seg("s1", "A B", SegmentType.DIALOGUE),
        _seg("s2", "城门开了。"),
    )
    check = det.check_tu_vous(
        window,
        {"s1": "Tu pars.", "s2": "Vous etes ici."},
        _bible_tu_vous(AddressRule(entity_a="A", entity_b="B", form="vous")),
        AliasIndex([("A", "A"), ("B", "B")]),
        "fr",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


# --- w003 : nombres formates et identifiants ---------------------------------


def test_numbers_space_grouped_source_is_one_value() -> None:
    """FP w003 : `8 000` (groupement par espace) est une seule valeur, cote source."""
    window = _window(_seg("s1", "他有8 000名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 8 000 soldats."})
    assert check.passed, check.details
    # Espace figure Unicode (hors separateurs declares du profil) : meme lecture.
    window_figure = _window(_seg("s2", "他有8\u2007000名士兵。"))
    check_figure = det.check_numbers(window_figure, {"s2": "Il avait 8 000 soldats."})
    assert check_figure.passed, check_figure.details


def test_numbers_space_grouped_real_error_still_flagged() -> None:
    """Contre-exemple : `8 000` source et `800` cible restent une vraie erreur."""
    window = _window(_seg("s1", "他有8 000名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 800 soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_grouping_accepts_every_space_type() -> None:
    """w005 : le groupement entre chiffres accepte tous les blancs.

    Espace insecable U+00A0 (typographie d'export `fr`), fine insecable U+202F,
    fine U+2009, figure U+2007, tabulation et espace invisible U+200B : la
    valeur reste une seule, jamais « 8000 absent ». Le test couvre aussi le
    formatage export (NBSP) sans faux positif.
    """
    separators = ("\u00a0", "\u202f", "\u2009", "\u2007", "\t", "\u200b")
    for index, separator in enumerate(separators):
        seg_id = f"s{index}"
        window = _window(_seg(seg_id, "他有8 000名士兵。"))
        grouped = f"Il avait 8{separator}000 soldats."
        check = det.check_numbers(window, {seg_id: grouped})
        assert check.passed, (repr(separator), check.details)


def test_numbers_grouping_multiple_groups() -> None:
    """Plusieurs groupes de trois chiffres restent une seule valeur."""
    window = _window(_seg("s1", "共有8 000 000人。"))
    check = det.check_numbers(window, {"s1": "8\u00a0000\u202f000 personnes."})
    assert check.passed, check.details


def test_numbers_grouping_does_not_merge_enumeration() -> None:
    """`8 9 10` (meme espace insecable) reste une enumeration, jamais 8910."""
    window = _window(_seg("s1", "他数着8\u00a09\u00a010。"))
    check = det.check_numbers(window, {"s1": "Il compta 8, 9 et 10."})
    assert check.passed, check.details


def test_numbers_grouped_omission_still_flagged() -> None:
    """Une vraie omission (`8 000` -> `800`) reste bloquante, meme en NBSP."""
    window = _window(_seg("s1", "他有8\u00a0000名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 800 soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_grouping_does_not_cross_line_breaks() -> None:
    """Un saut de ligne n'est pas un groupement : `8\\n000` ne vaut pas 8000."""
    window = _window(_seg("s1", "Il y avait 8 000 soldats."))
    check = det.check_numbers(window, {"s1": "Il y avait 8\n000 soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_approximate_idiom_not_exact_value() -> None:
    """FP w005 : `万儿八千` (approximatif) n'exige pas la valeur exacte 8000.

    La traduction `huit ou dix mille` (ellipse de `mille`) est légitime ; un
    nombre exact hors idiome reste contrôlé (contre-exemple).
    """
    window = _window(_seg("s1", "怎么着也卖个万儿八千的。"))
    check = det.check_numbers(window, {"s1": "J'en tire huit ou dix mille."})
    assert check.passed, check.details
    check_digits = det.check_numbers(window, {"s1": "8 000 ou 10 000."})
    assert check_digits.passed, check_digits.details
    # Contre-exemple : sans le marqueur approximatif, 8000 reste exigé.
    exact = _window(_seg("s2", "他有八千名士兵。"))
    check_exact = det.check_numbers(exact, {"s2": "Il avait huit soldats."})
    assert not check_exact.passed
    assert check_exact.segment_ids == ["s2"]


def test_numbers_model_year_suffix_is_not_a_quantity() -> None:
    """FP w003 : `11款` (millesime/modele) n'est pas la quantite 11."""
    window = _window(_seg("s1", "这是11款新车。"))
    check = det.check_numbers(window, {"s1": "C'etait un nouveau modele."})
    assert check.passed, check.details
    # Meme regle pour le numeral ideographique (`十一款`).
    window_ideo = _window(_seg("s2", "这是十一款新车。"))
    check_ideo = det.check_numbers(window_ideo, {"s2": "C'etait un nouveau modele."})
    assert check_ideo.passed, check_ideo.details


def test_numbers_classifier_count_still_required() -> None:
    """Contre-exemple : `11辆` (onze vehicules) reste une quantite exigee."""
    window = _window(_seg("s1", "他买了11辆车。"))
    check = det.check_numbers(window, {"s1": "Il acheta une voiture."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_alphanumeric_identifier_is_not_a_quantity() -> None:
    """FP w003 : `4S` (terme) n'est pas la quantite 4."""
    window = _window(_seg("s1", "他去4S店买车。"))
    check = det.check_numbers(
        window, {"s1": "Il alla a la concession acheter une voiture."}
    )
    assert check.passed, check.details


def test_numbers_plain_count_still_required() -> None:
    """Contre-exemple : `4辆` reste la quantite 4, meme sans identifiant latin."""
    window = _window(_seg("s1", "他买了4辆车。"))
    check = det.check_numbers(window, {"s1": "Il acheta trois voitures."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_quantity_error_300k_vs_30k_still_flagged() -> None:
    """La vraie erreur de quantite `三十万` -> `trente mille` reste signalee."""
    window = _window(_seg("s1", "他有三十万大军。"))
    check = det.check_numbers(window, {"s1": "Il avait trente mille soldats."})
    assert not check.passed
    assert check.segment_ids == ["s1"]
    # La valeur correcte (trois cent mille = 300 000) satisfait.
    assert det.check_numbers(
        window, {"s1": "Il avait trois cent mille soldats."}
    ).passed


# --- w003 : noms -------------------------------------------------------------


def test_names_plural_of_single_token_term_is_accepted() -> None:
    """FP w003 : `charognards` est le pluriel du terme decide `Charognard`."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Charognard", version=1)
        ],
    )
    index = AliasIndex([("秃鹫", "w1.e1")])
    window = _window(_seg("s1", "秃鹫来了。"))
    check = det.check_names(
        window,
        {"s1": "Les charognards arriverent."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_names_plural_tolerance_keeps_missing_flagged() -> None:
    """Contre-exemple : le terme absent (aucune forme ni pluriel) reste signale."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Charognard", version=1)
        ],
    )
    index = AliasIndex([("秃鹫", "w1.e1")])
    window = _window(_seg("s1", "秃鹫来了。"))
    check = det.check_names(
        window,
        {"s1": "Les vautours arriverent."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_names_plural_does_not_borrow_another_entity_form() -> None:
    """FP inverse : un pluriel present dans le nom d'une autre entite ne compte pas."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="垃圾处理场",
            ),
            Entity(
                id="w1.char",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="垃圾",
            ),
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.place",
                target_form="Site de traitement des dechets",
                version=1,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Dechet", version=1),
        ],
    )
    index = AliasIndex([("垃圾处理场", "w1.place"), ("垃圾", "w1.char")])
    window = _window(_seg("s1", "垃圾处理场旁，垃圾堆积。"))
    check = det.check_names(
        window,
        {"s1": "Pres du Site de traitement des dechets, tout s'amoncelait."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_names_missing_le_vieux_still_flagged() -> None:
    """FP w003 inverse : `le Vieux` reellement absent reste signale (forme composee)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.TITLE,
                canonical_form="老教官",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="le Vieux", version=1)
        ],
    )
    index = AliasIndex([("老教官", "w1.e1")])
    window = _window(_seg("s1", "老教官来了。"))
    check = det.check_names(
        window,
        {"s1": "L'homme arriva."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]
    # La forme presente reste satisfaite.
    assert det.check_names(
        window,
        {"s1": "Le Vieux arriva."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    ).passed


def test_names_multi_token_plural_stays_strict() -> None:
    """La tolerance de pluriel est bornee : un nom propre compose reste strict."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="林黛玉",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)
        ],
    )
    index = AliasIndex([("林黛玉", "w1.e1")])
    window = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(window, {"s1": "Lin Daiyus parla."}, bible, index)
    assert not check.passed


# --- w003 : genre ------------------------------------------------------------


def test_gender_compound_alias_does_not_attribute() -> None:
    """FP w003 : `小黑` dans `小黑点` n'attribue pas l'accord de Xiao Hei."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑点落在地上。"))
    check = det.check_gender_agreement(
        window,
        {"s1": "Elle tomba au sol."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details


def test_gender_standalone_alias_still_attributes() -> None:
    """Contre-exemple : une mention autonome garde la contradiction de genre."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="小黑",
                gender="masculine",
            )
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Xiao Hei", version=1)
        ],
    )
    index = AliasIndex([("小黑", "w1.e1")])
    window = _window(_seg("s1", "小黑走了进来。"))
    check = det.check_gender_agreement(
        window,
        {"s1": "Elle entra."},
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_space_grouping_not_enumeration() -> None:
    """`8 9 10` reste une enumeration, pas un nombre groupe."""
    window = _window(_seg("s1", "他有8 9 10名士兵。"))
    check = det.check_numbers(window, {"s1": "Il avait 8, 9 et 10 soldats."})
    assert check.passed, check.details


def test_numbers_space_grouping_at_text_edges() -> None:
    """Le groupement par espace fonctionne en debut et fin de segment."""
    window = _window(
        _seg("s1", "8 000 soldats avancaient."),
        _seg("s2", "Il en restait 8 000."),
    )
    check = det.check_numbers(
        window,
        {"s1": "8 000 soldats avancaient.", "s2": "Il en restait 8 000."},
    )
    assert check.passed, check.details


def test_numbers_lowercase_unit_still_required() -> None:
    """`100km` (minuscule) reste une quantite 100 exigee."""
    window = _window(_seg("s1", "他跑了100km。"))
    check = det.check_numbers(window, {"s1": "Il courut dix kilometres."})
    assert not check.passed
    assert check.segment_ids == ["s1"]


def test_numbers_uppercase_alphanumeric_identifiers_skipped() -> None:
    """`A4`, `3D`, `5G` sont des identifiants, pas des quantites."""
    window = _window(_seg("s1", "他用A4纸、3D打印机和5G网络。"))
    check = det.check_numbers(
        window, {"s1": "Il utilisa du papier, une imprimante et un reseau."}
    )
    assert check.passed, check.details


def test_names_plural_free_occurrence_after_covered_one() -> None:
    """Une occurrence libre de pluriel suffit meme si la premiere est couverte."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="垃圾处理场",
            ),
            Entity(
                id="w1.char",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="垃圾",
            ),
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.place",
                target_form="Site de traitement des dechets",
                version=1,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Dechet", version=1),
        ],
    )
    index = AliasIndex([("垃圾处理场", "w1.place"), ("垃圾", "w1.char")])
    window = _window(_seg("s1", "垃圾处理场旁，垃圾堆积。垃圾很多。"))
    check = det.check_names(
        window,
        {
            "s1": (
                "Pres du Site de traitement des dechets, tout s'amoncelait. "
                "Les dechets etaient partout."
            )
        },
        bible,
        index,
        "fr",
        source_language="zh-s",
    )
    assert check.passed, check.details
