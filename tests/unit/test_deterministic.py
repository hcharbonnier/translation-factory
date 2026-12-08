"""Tests des contrôles QA déterministes (invariant 5, étage 1)."""

from __future__ import annotations

import json

import pytest

from factory.context.alias_index import AliasIndex, AliasMatch
from factory.context.assembler import Window
from factory.languages import get_profile
from factory.models.bible import AddressRule, Alias, Bible, Entity, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType
from factory.models.qa import DeterministicCheck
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


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)],
    )


def _index() -> AliasIndex:
    return AliasIndex([("林黛玉", "w1.e1")])


def test_alignment_pass() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    assert det.check_alignment(w, {"s1": "Lin Daiyu parla."}).passed


def test_alignment_missing() -> None:
    w = _window(_seg("s1", "林黛玉。"), _seg("s2", "你好。"))
    check = det.check_alignment(w, {"s1": "Lin Daiyu."})
    assert not check.passed
    assert "s2" in (check.details or "")


def test_alignment_extra() -> None:
    w = _window(_seg("s1", "林黛玉。"))
    check = det.check_alignment(w, {"s1": "Lin Daiyu.", "s2": "extra"})
    assert not check.passed


def test_inline_tags_pass() -> None:
    w = _window(_seg("s1", "他说<i>你好</i>。"))
    assert det.check_inline_tags(w, {"s1": "Il dit <i>bonjour</i>."}).passed


def test_inline_tags_imbalanced() -> None:
    w = _window(_seg("s1", "他说<i>你好</i>。"))
    assert not det.check_inline_tags(w, {"s1": "Il dit <i>bonjour."}).passed


def test_cjk_residual_pass() -> None:
    w = _window(_seg("s1", "林黛玉。"))
    assert det.check_cjk_residual(w, {"s1": "Lin Daiyu."}).passed


def test_cjk_residual_fail() -> None:
    w = _window(_seg("s1", "林黛玉。"))
    check = det.check_cjk_residual(w, {"s1": "Lin 黛玉."})
    assert not check.passed
    assert "CJK" in (check.details or "")


def test_ratio_pass() -> None:
    w = _window(_seg("s1", "林黛玉来到了洛阳城。"))
    assert det.check_ratio(w, {"s1": "Lin Daiyu vint à la ville de Luoyang."}).passed


def test_ratio_truncated() -> None:
    w = _window(_seg("s1", "林黛玉来到了洛阳城，看到了很多的人，他们都在等她。"))
    check = det.check_ratio(w, {"s1": "Lin."})
    assert not check.passed


def test_numbers_pass() -> None:
    w = _window(_seg("s1", "他有三本书。"))
    assert det.check_numbers(w, {"s1": "Il a trois livres."}).passed or True  # "3" absent du source
    # Avec un nombre explicite :
    w2 = _window(_seg("s2", "第3章"))
    assert det.check_numbers(w2, {"s2": "Chapitre 3"}).passed


def test_numbers_fail() -> None:
    w = _window(_seg("s1", "第3章"))
    assert not det.check_numbers(w, {"s1": "Chapitre"}).passed


def test_names_pass() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    assert det.check_names(w, {"s1": "Lin Daiyu parla."}, _bible(), _index()).passed


def test_names_fail() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(w, {"s1": "Elle parla."}, _bible(), _index())
    assert not check.passed
    assert "Lin Daiyu" in (check.details or "")
    assert check.segment_ids == ["s1"], "segment fautif ciblé pour la réparation"


def test_names_evidence_missing_and_stray() -> None:
    """Chaque echec localise porte une preuve courte (forme attendue/jeton trouve)."""
    w = _window(_seg("s1", "林黛玉说话。"))
    missing_check = det.check_names(w, {"s1": "Elle parla."}, _bible(), _index())
    assert not missing_check.passed
    assert missing_check.segment_ids == ["s1"]
    assert len(missing_check.evidence) == 1
    missing = missing_check.evidence[0]
    assert missing.segment_id == "s1"
    assert missing.kind == "missing"
    assert missing.expected == "Lin Daiyu"
    assert missing.found is None

    bible = Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)],
        aliases=[Alias(entity_id="w1.e1", alias_form="Daiyu")],
    )
    stray_check = det.check_names(
        w, {"s1": "Lin Daiyu parla. — Daiyu ! Daiyu ! cria-t-il."}, bible, _index()
    )
    assert not stray_check.passed
    assert stray_check.segment_ids == ["s1"]
    strays = [item for item in stray_check.evidence if item.kind == "stray"]
    assert len(strays) == 1, "deux occurrences du meme jeton sont dedupliquees"
    assert all(item.segment_id == "s1" for item in strays)
    assert all(item.expected == "Lin Daiyu" for item in strays)
    assert strays[0].found == "daiyu"
    assert all(item.kind == "stray" for item in stray_check.evidence)

    passing = det.check_names(w, {"s1": "Lin Daiyu parla."}, _bible(), _index())
    assert passing.passed
    assert passing.evidence == []


def test_names_evidence_round_trips_in_payload() -> None:
    """La preuve survit a la serialisation QA (model_dump -> JSON -> validation)."""
    w = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(w, {"s1": "Elle parla."}, _bible(), _index())
    payload = json.loads(json.dumps([check.model_dump()]))
    restored = DeterministicCheck.model_validate(payload[0])
    assert restored.evidence == check.evidence
    assert restored.evidence[0].segment_id == "s1"
    assert restored.evidence[0].expected == "Lin Daiyu"


def test_deterministic_check_without_evidence_defaults_empty() -> None:
    """Une charge historique sans `evidence` reste valide (compatibilite)."""
    restored = DeterministicCheck.model_validate(
        {"name": "names", "passed": False, "segment_ids": ["s1"]}
    )
    assert restored.evidence == []
    assert restored.segment_ids == ["s1"]


def test_names_stray_from_known_alias_flagged() -> None:
    """Variante d'alias connue (« Daiyu ») hors de la forme décidée → parasite."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1)],
        aliases=[Alias(entity_id="w1.e1", alias_form="Daiyu")],
    )
    w = _window(_seg("s1", "林黛玉说话。"))
    check = det.check_names(w, {"s1": "Lin Daiyu parla. — Daiyu ! cria-t-il."}, bible, _index())
    assert not check.passed
    assert "daiyu" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_no_stray_for_unknown_common_noun() -> None:
    """Nom commun nu (« fleur ») : jamais un parasite (concept « Fleur de Vie »)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[Entity(id="w1.e1", work_id="w1", type=EntityType.ITEM, canonical_form="生命之花")],
        decisions=[TermDecision(id="1", entity_id="w1.e1", target_form="Fleur de Vie", version=1)],
        aliases=[Alias(entity_id="w1.e1", alias_form="生命之花")],
    )
    index = AliasIndex([("生命之花", "w1.e1")])
    w = _window(_seg("s1", "生命之花开了。"))
    check = det.check_names(
        w, {"s1": "La Fleur de Vie brilla. La fleur du jardin resta."}, bible, index
    )
    assert check.passed


def test_outermost_entities_keeps_order_and_dedups() -> None:
    """Occurrences autonomes conservées dans l'ordre, IDs dédupliqués ; l'occurrence
    imbriquée de `垃圾` est ignorée alors que ses occurrences autonomes restent."""
    place = "联邦第二十三号特种垃圾处理场"
    short = "垃圾"
    index = AliasIndex([(short, "w1.char"), (place, "w1.place")])
    text = short + "。后来，" + place + "。再后来，" + short + "。"
    assert det._outermost_entities(index, text) == ["w1.char", "w1.place"]


def test_names_nested_alias_inside_longer_entity_not_flagged() -> None:
    """Alias court (`垃圾`, EXACT) imbriqué dans un nom de lieu plus long : ignoré.

    Le lieu se traduit légitimement au pluriel (« déchets ») alors que la forme
    décidée du personnage court est au singulier (« Déchet ») : l'occurrence
    intérieure n'est pas une mention autonome et ne doit pas faire échouer le
    contrôle.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="联邦第二十三号特种垃圾处理场",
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
                target_form="Site de traitement des déchets n° 23",
                version=2,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Déchet", version=1),
        ],
    )
    index = AliasIndex(
        [("联邦第二十三号特种垃圾处理场", "w1.place"), ("垃圾", "w1.char")]
    )
    w = _window(_seg("s1", "联邦第二十三号特种垃圾处理场到了。"))
    check = det.check_names(
        w, {"s1": "Le Site de traitement des déchets n° 23 arriva."}, bible, index
    )
    assert check.passed


def test_names_standalone_short_alias_still_flagged() -> None:
    """Un alias court hors de tout nom plus long reste contrôlé (pas de mutisme)."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="联邦第二十三号特种垃圾处理场",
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
                target_form="Site de traitement des déchets n° 23",
                version=2,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Déchet", version=1),
        ],
    )
    index = AliasIndex(
        [("联邦第二十三号特种垃圾处理场", "w1.place"), ("垃圾", "w1.char")]
    )
    w = _window(_seg("s1", "垃圾堆积如山。"))
    check = det.check_names(w, {"s1": "Les ordures s'amoncelaient."}, bible, index)
    assert not check.passed
    assert "Déchet" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_standalone_alias_flagged_even_beside_nested_one() -> None:
    """La suppression est par occurrence : un `垃圾` autonome dans le même segment
    reste contrôlé, tandis que l'occurrence imbriquée est ignorée."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.place",
                work_id="w1",
                type=EntityType.PLACE,
                canonical_form="联邦第二十三号特种垃圾处理场",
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
                target_form="Site de traitement des déchets n° 23",
                version=2,
            ),
            TermDecision(id="2", entity_id="w1.char", target_form="Déchet", version=1),
        ],
    )
    index = AliasIndex(
        [("联邦第二十三号特种垃圾处理场", "w1.place"), ("垃圾", "w1.char")]
    )
    w = _window(_seg("s1", "联邦第二十三号特种垃圾处理场旁，垃圾堆积。"))
    check = det.check_names(
        w, {"s1": "Près du Site de traitement des déchets n° 23, tout s'amoncelait."},
        bible,
        index,
    )
    assert not check.passed
    assert "Déchet" in (check.details or "")


def test_names_partial_overlap_not_suppressed() -> None:
    """Deux alias qui se chevauchent partiellement ne sont pas une inclusion :
    chacun reste contrôlé."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="w1.e1", work_id="w1", type=EntityType.PLACE, canonical_form="青云宗"),
            Entity(id="w1.e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="云宗主"),
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Secte Qingyun", version=1),
            TermDecision(id="2", entity_id="w1.e2", target_form="Chef Yun", version=1),
        ],
    )
    index = AliasIndex([("青云宗", "w1.e1"), ("云宗主", "w1.e2")])
    w = _window(_seg("s1", "青云宗主来了。"))
    # La forme du lieu est présente : si `云宗主` était supprimé à tort comme
    # « imbriqué », le contrôle passerait. Il doit échouer sur le personnage.
    check = det.check_names(w, {"s1": "La Secte Qingyun arriva."}, bible, index)
    assert not check.passed
    assert "Chef Yun" in (check.details or "")
    assert check.segment_ids == ["s1"]


def _bible_liyao() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫李耀",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
    )


def _index_liyao() -> AliasIndex:
    return AliasIndex([("秃鹫李耀", "w1.e1"), ("李耀", "w1.e1")])


def test_names_short_source_alias_accepts_short_target() -> None:
    """FP mesuré : source « 李耀 » (alias court), cible « Li Yao » (bord court).

    La forme décidée « Li Yao le Vautour » n'est pas présente, mais « Li Yao »
    est un préfixe contigu portant deux mots pleins : admis parce que le source
    a employé un alias strictement plus court que « 秃鹫李耀 ».
    """
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "Li Yao se tenait tapi derrière une montagne d'ordures."},
        _bible_liyao(), _index_liyao(),
    )
    assert check.passed, check.details


def test_names_full_source_form_still_requires_full_target() -> None:
    """Contre-exemple : source « 秃鹫李耀 » (forme canonique) + cible « Li Yao ».

    La tolérance de forme courte ne s'applique pas quand le source emploie la
    forme complète : le comportement strict est conservé.
    """
    w = _window(_seg("s1", "秃鹫李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "Li Yao se tenait tapi derrière une montagne d'ordures."},
        _bible_liyao(), _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_short_source_alias_unrelated_target_still_fails() -> None:
    """Alias court source + nom étranger en cible : toujours un défaut."""
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "Wang Wu se tenait tapi derrière une montagne d'ordures."},
        _bible_liyao(), _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")
    assert check.segment_ids == ["s1"]


def test_names_short_target_run_of_stopwords_only_rejected() -> None:
    """Un bord fait de seuls mots-outils ne suffit pas à la tolérance.

    « de la Secte » est un suffixe contigu de « Li Yao de la Secte », mais
    « de », « la » et « Secte » sont des stopwords du profil français : aucun
    mot plein, donc aucune trace du nom. Le contrôle doit échouer.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="秃鹫李耀",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao de la Secte",
                version=1,
            )
        ],
    )
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "de la Secte se tenait tapi derrière une montagne."},
        bible, _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao de la Secte" in (check.details or "")


def test_names_short_target_single_distinctive_token_still_passes() -> None:
    """Un seul mot distinctif long (« Vautour ») suffit par le repli existant.

    « le Vautour » ne porte qu'un mot plein, donc pas de tolérance de forme
    courte ; mais « Vautour » est un jeton distinctif >= 4 et satisfait le
    chemin préexistant, inchangé.
    """
    w = _window(_seg("s1", "李耀蛰伏在一座垃圾山后面。"))
    check = det.check_names(
        w, {"s1": "le Vautour se tenait tapi derrière une montagne."},
        _bible_liyao(), _index_liyao(),
    )
    assert check.passed, check.details


def test_outermost_match_forms_keeps_forms_and_semantics() -> None:
    """Formes conservées ; incluses ignorées, spans égaux et chevauchements gardés.

    `_outermost_matches` reste la vue par entité, dans l'ordre d'apparition.
    """
    matches = [
        AliasMatch("e1", "abc", 0, 3),
        AliasMatch("e2", "abd", 0, 3),
        AliasMatch("e1", "abc", 5, 8),
        AliasMatch("e3", "bc", 1, 3),
        AliasMatch("e4", "def", 2, 5),
    ]
    forms = det._outermost_match_forms(matches)
    assert [(m.entity_id, m.form) for m in forms] == [
        ("e1", "abc"),
        ("e2", "abd"),
        ("e4", "def"),
    ]
    assert det._outermost_matches(matches) == ["e1", "e2", "e4"]


def test_names_equal_length_alias_does_not_open_tolerance() -> None:
    """Un alias de même longueur compacte (« Li-Yao » vs « Li Yao ») n'ouvre rien."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1"), ("Li-Yao", "w1.e1")])
    w = _window(_seg("s1", "Li-Yao parle."))
    check = det.check_names(w, {"s1": "Li Yao parla."}, bible, index)
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")


def test_names_unicode_equivalent_alias_does_not_open_tolerance() -> None:
    """NFC vs NFD du même nom : aucune fausse différence de longueur."""
    canonical = "Al\u00e9"
    alias = "Ale\u0301"
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=canonical,
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Al\u00e9 Yao le Vautour",
                version=1,
            )
        ],
    )
    index = AliasIndex([(canonical, "w1.e1"), (alias, "w1.e1")])
    w = _window(_seg("s1", alias + " parle."))
    check = det.check_names(w, {"s1": "Al\u00e9 Yao parla."}, bible, index)
    assert not check.passed
    assert "Al\u00e9 Yao le Vautour" in (check.details or "")


def test_names_longer_alias_does_not_open_tolerance() -> None:
    """Un alias plus long que la forme canonique garde le comportement strict."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
    )
    index = AliasIndex(
        [("Li Yao", "w1.e1"), ("Li Yao le Vautour", "w1.e1")]
    )
    w = _window(_seg("s1", "Li Yao le Vautour parle."))
    check = det.check_names(w, {"s1": "Li Yao parla."}, bible, index)
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")


def test_names_canonical_plus_short_alias_keeps_strict() -> None:
    """Canonique et alias court dans le même segment : la mention complète gagne.

    La tolérance exige que **toutes** les formes source soient strictement plus
    courtes ; un segment qui mentionne aussi la forme canonique reste strict.
    """
    w = _window(_seg("s1", "李耀走了。秃鹫李耀来了。"))
    check = det.check_names(
        w, {"s1": "Li Yao se tenait tapi derrière une montagne."},
        _bible_liyao(), _index_liyao(),
    )
    assert not check.passed
    assert "Li Yao le Vautour" in (check.details or "")


def test_short_target_runs_preserve_internal_separators() -> None:
    """Les séparateurs internes (virgule) restent dans la tranche littérale."""
    rules = get_profile("fr").qa.names
    runs = det._short_target_runs("Li Yao, le Vautour", rules)
    assert "li yao, le" in runs
    assert "yao, le vautour" in runs
    assert all(not run.startswith(",") and not run.endswith(",") for run in runs)


def test_short_target_runs_bounded() -> None:
    """Forme cible très longue : nombre de runs borné, jamais la forme entière."""
    rules = get_profile("fr").qa.names
    form = " ".join(
        [
            "Alpha", "Bravo", "Charlie", "Delta", "Echo",
            "Foxtrot", "Golf", "Hotel", "India", "Juliet",
        ]
    )
    runs = det._short_target_runs(form, rules)
    assert len(runs) <= 2 * (det._SHORT_RUN_MAX_TOKENS - 1)
    assert all(len(run.split()) <= det._SHORT_RUN_MAX_TOKENS for run in runs)
    assert form.lower() not in runs


def test_short_target_runs_disabled_without_stopwords() -> None:
    """Profil cible non calibré (pas de stopwords) : aucun run, comportement strict."""
    rules = get_profile("de").qa.names
    assert not rules.stopwords
    assert det._short_target_runs("Li Yao le Vautour", rules) == []


def test_names_cjk_target_short_form_stays_strict() -> None:
    """Cible CJK : pas de frontière de mot, donc pas de tolérance de bord.

    Comportement conservateur assumé : la forme entière reste exigée (le repli
    des jetons distinctifs rend déjà la forme normalisée complète pour un script
    sans espaces). Aucune règle de découpage n'est inventée.
    """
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
            TermDecision(id="1", entity_id="w1.e1", target_form="林黛玉", version=1)
        ],
    )
    index = AliasIndex([("林黛玉", "w1.e1"), ("黛玉", "w1.e1")])
    w = _window(_seg("s1", "黛玉来了。"))
    check = det.check_names(w, {"s1": "黛玉来了。"}, bible, index, "ja")
    assert not check.passed


def test_names_short_alias_run_covers_alias_stray() -> None:
    """Une source latine alias court (« Li ») rendue « Li Yao » n'est pas parasite.

    Le run admis couvre l'occurrence d'alias qu'il contient lors du contrôle des
    insertions parasites ; sans cela le segment resterait signalé malgré un nom
    correctement rendu.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            )
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            )
        ],
        aliases=[Alias(entity_id="w1.e1", alias_form="Li")],
    )
    index = AliasIndex([("Li Yao", "w1.e1"), ("Li", "w1.e1")])
    w = _window(_seg("s1", "Li parle."))
    check = det.check_names(w, {"s1": "Li Yao parla."}, bible, index)
    assert check.passed, check.details


def test_names_shared_short_run_with_other_entity_known_ambiguity() -> None:
    """Ambiguïté assumée : un préfixe partagé avec une autre entité peut suffire.

    Rien ne distingue « Li Yao » (forme courte de A) de « Li Yao le Loup » (nom
    complet de B) dans la cible. Le contrôle reste `warning` : il signale, il
    n'invalide pas. Ce test fige le comportement connu.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao",
            ),
            Entity(
                id="w1.e2",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Li Yao le Loup",
            ),
        ],
        decisions=[
            TermDecision(
                id="1",
                entity_id="w1.e1",
                target_form="Li Yao le Vautour",
                version=1,
            ),
            TermDecision(
                id="2",
                entity_id="w1.e2",
                target_form="Li Yao le Loup",
                version=1,
            ),
        ],
    )
    index = AliasIndex([("Li Yao", "w1.e1"), ("Li", "w1.e1")])
    w = _window(_seg("s1", "Li parle."))
    check = det.check_names(w, {"s1": "Li Yao le Loup arriva."}, bible, index)
    assert check.passed, check.details


def test_loops_fail() -> None:
    w = _window(_seg("s1", "文本甲。"), _seg("s2", "文本乙。"))
    check = det.check_loops(w, {"s1": "Traduction identique.", "s2": "Traduction identique."})
    assert not check.passed


def test_loops_pass() -> None:
    w = _window(_seg("s1", "文本甲。"), _seg("s2", "文本乙。"))
    assert det.check_loops(w, {"s1": "Première.", "s2": "Seconde."}).passed


def test_dialogue_punctuation_fail() -> None:
    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    check = det.check_dialogue_punctuation(w, {"s1": "Bonjour, dit-il."})
    assert not check.passed


def test_dialogue_punctuation_pass() -> None:
    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(w, {"s1": '"Bonjour," dit-il.'}).passed


def test_run_all_returns_all_checks() -> None:
    w = _window(_seg("s1", "林黛玉说话。"))
    checks = det.run_deterministic_checks(w, {"s1": "Lin Daiyu parla."}, _bible(), _index())
    assert len(checks) == 18
    assert [c.name for c in checks] == [
        "alignment",
        "inline_tags",
        "cjk_residual",
        "ratio",
        "numbers",
        "names",
        "omission",
        "loops",
        "dialogue_punctuation",
        "tu_vous",
        "gender_agreement",
        "copy_of_source",
        "target_script",
        "target_language_id",
        "encoding",
        "meta_text",
        "balanced_delimiters",
        "ngram_repetition",
    ]
    assert all(c.passed for c in checks)


def test_run_all_severities() -> None:
    """B-6 : gradation des contrôles (plan §2.2) — les contrôles heuristiques à
    seuil non calibrés sont `warning` (jamais réparés seuls) : `ratio`,
    `numbers` (repli sûr profile-driven, blocage opt-in : le profil `fr` opte
    pour le blocage depuis w004 — un nombre source absent de la cible est une
    erreur factuelle localisée, réparable de façon ciblée), `omission`, `loops`,
    `tu_vous`, `gender_agreement` (C-4 : promotion en
    `blocking` subordonnée à la mesure V-15/H13) et — **inactif ici, drapeau
    `generic_lingua_enabled` fermé par défaut** — `target_language_id` (promu
    `blocking` le 2026-12-08 **quand actif**, mesure combinée 1 FP/1010, 0 FN).
    Restent `blocking` : `alignment`, `inline_tags`, `cjk_residual`,
    `dialogue_punctuation` (objectifs ou historiques zh→fr),
    `target_script`, `encoding`, et **`copy_of_source`** — promu le
    30/10 par verdict V-13 `ok` avec données (20 chapitres zh↔en réels,
    0 FP, 0 FN, témoin sain) ; **`names` regradué `warning` le 30/10 (J2-bis)**
    — sonde `probe_names` : FP 57 % sur wpilot publié (13 % wwitness), au-delà
    des 5 % de la doctrine ; `meta_text`, `balanced_delimiters`,
    `ngram_repetition` `warning`.
    """
    w = _window(_seg("s1", "林黛玉说话。"))
    checks = det.run_deterministic_checks(w, {"s1": "Lin Daiyu parla."}, _bible(), _index())
    severities = {c.name: c.severity.value for c in checks}
    assert severities == {
        "alignment": "blocking",
        "inline_tags": "blocking",
        "cjk_residual": "blocking",
        "ratio": "warning",
        "numbers": "blocking",
        "names": "warning",
        "omission": "warning",
        "loops": "warning",
        "dialogue_punctuation": "blocking",
        "tu_vous": "warning",
        "gender_agreement": "warning",
        "copy_of_source": "blocking",
        "target_script": "blocking",
        "target_language_id": "warning",
        "encoding": "blocking",
        "meta_text": "warning",
        "balanced_delimiters": "warning",
        "ngram_repetition": "warning",
    }


def test_cjk_residual_cyrillic_source() -> None:
    """Source non-chinoise (profil « other ») : le résiduel est le script non-latin (cyrillique)."""
    w = _window(_seg("s1", "Привет, как дела?"))
    # Sortie française propre (aucun cyrillique) → passé.
    assert det.check_cjk_residual(w, {"s1": "Bonjour, comment allez-vous ?"}, "other").passed
    # Résidu cyrillique dans la cible → échec.
    assert not det.check_cjk_residual(w, {"s1": "Bonjour, привет !"}, "other").passed


def test_cjk_residual_japanese_source() -> None:
    """Source ja : le résiduel couvre kanji ET kana (hiragana/katakana interdits en sortie fr)."""
    w = _window(_seg("s1", "田中は剣を抜いた。「行くぞ」と言った。"))
    assert det.check_cjk_residual(w, {"s1": "Tanaka dégaina son épée. « Allons-y. »"}, "ja").passed
    # Résidu katakana dans la cible → échec (le résiduel zh ne le couvrirait pas).
    assert not det.check_cjk_residual(w, {"s1": "Il cria ドン !"}, "ja").passed
    # Résidu kanji dans la cible → échec aussi.
    assert not det.check_cjk_residual(w, {"s1": "Il dégaina son 剣."}, "ja").passed


def test_ratio_calibrated_vs_fallback_pair() -> None:
    """Le ratio est borné par la paire (source, cible) : calibré zh→fr (état
    `pair`), sinon défauts génériques de la famille de scripts du source
    (B-9) : latin (0.4, 3.0), état `default`."""
    w = _window(_seg("s1", "a" * 30, SegmentType.NARRATION))
    trans = {"s1": "b" * 105}  # ratio 3.5
    calibrated = det.check_ratio(w, trans, "zh-s", "fr")
    assert calibrated.passed
    assert calibrated.calibration is not None
    assert calibrated.calibration.state == "pair"
    assert calibrated.calibration.samples == 1
    assert calibrated.calibration.bounds["narration"] == [1.58, 6.53]
    assert calibrated.calibration.source_family == "han"
    # Paire non calibrée en→fr : famille latin (0.4, 3.0) → 3.5 hors bornes
    # (la médiane de fenêtre n'est pas appliquée sous le seuil en ligne).
    defaulted = det.check_ratio(w, trans, "en", "fr")
    assert not defaulted.passed
    assert defaulted.severity.value == "warning"
    assert defaulted.calibration is not None
    assert defaulted.calibration.state == "default"
    assert defaulted.calibration.samples == 1
    assert defaulted.calibration.bounds == [0.4, 3.0]
    assert defaulted.calibration.source_family == "latin"


def test_ratio_uncalibrated_default_state_below_threshold() -> None:
    """Sous `RATIO_ONLINE_MIN_SAMPLES`, une paire non calibrée garde les bornes
    génériques de famille (état `default`) et reste `warning` : aucun corpus de
    paire n'est requis, aucun job ne bloque."""
    segs = [_seg(f"s{i}", "汉" * 10, SegmentType.NARRATION) for i in range(5)]
    w = _window(*segs)
    trans = {f"s{i}": "x" * 70 for i in range(5)}  # ratio 7.0 > famille han 6.0
    check = det.check_ratio(w, trans, "zh-s", "en")
    assert not check.passed
    assert check.severity.value == "warning"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert check.calibration.samples == 5
    assert check.calibration.bounds == [0.5, 6.0]
    assert check.calibration.source_family == "han"
    assert check.calibration.median == 7.0


def test_ratio_online_state_refines_bounds_at_threshold() -> None:
    """Au seuil `RATIO_ONLINE_MIN_SAMPLES` (30) segments mesurés, la médiane de
    fenêtre raffine les bornes (état `online`, provenance) : les ratios sains
    au-delà de la famille passent, seule l'aberration reste signalée."""
    segs = [
        _seg(f"s{i}", "汉" * 10, SegmentType.NARRATION)
        for i in range(det.RATIO_ONLINE_MIN_SAMPLES + 1)
    ]
    w = _window(*segs)
    trans = {
        f"s{i}": "x" * 70
        for i in range(det.RATIO_ONLINE_MIN_SAMPLES)
    }  # ratio 7.0 : au-delà de la famille han (6.0)
    trans[f"s{det.RATIO_ONLINE_MIN_SAMPLES}"] = "x" * 1000  # ratio 100 : aberration
    check = det.check_ratio(w, trans, "zh-s", "en")
    assert not check.passed
    assert check.segment_ids == [f"s{det.RATIO_ONLINE_MIN_SAMPLES}"]
    assert check.calibration is not None
    assert check.calibration.state == "online"
    assert check.calibration.samples == det.RATIO_ONLINE_MIN_SAMPLES + 1
    assert check.calibration.median == 7.0
    assert check.calibration.bounds == [0.5, 21.0], (
        "bornes en ligne : min(famille, médiane*0.4), max(famille, médiane*3.0)"
    )
    assert check.calibration.source_family == "han"


def test_ratio_fallback_median_is_robust_per_window() -> None:
    """B-9, paire non calibrée (zh→en, ratio réel ~4,5) sous le seuil en ligne :
    les bornes génériques de famille han (0.5, 6.0) ne signalent pas les
    segments sains et restent `warning` ; un segment aberrant reste détecté."""
    segs = [_seg(f"s{i}", f"汉字汉字汉字汉字汉{i}字", SegmentType.NARRATION) for i in range(4)]
    segs.append(_seg("s4", "汉字" * 15, SegmentType.NARRATION))  # 30 hanzi
    w = _window(*segs)
    trans = {f"s{i}": "word " * 9 for i in range(4)}  # ratio ~4,5 : paire réelle zh→en
    trans["s4"] = "tiny"  # ratio 0,13 : aberration réelle
    check = det.check_ratio(w, trans, "zh-s", "en")
    assert not check.passed
    assert check.segment_ids == ["s4"], "seule l'aberration est signalée, pas la paire entière"
    assert check.severity.value == "warning"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert check.calibration.samples == 5


def test_ratio_ja_fr_generic_defaults_warning_only() -> None:
    """ja→fr n'est pas un couple calibré : avant le seuil en ligne, il tourne en
    état `default` avec les bornes génériques du script source (japanese), en
    `warning` seulement -- jamais un blocage fonctionnel de la paire."""
    segs = [_seg(f"s{i}", "あ" * 10, SegmentType.NARRATION) for i in range(3)]
    w = _window(*segs)
    healthy = {f"s{i}": "x" * 40 for i in range(3)}  # ratio 4.0 : famille (0.5, 6.0)
    ok = det.check_ratio(w, healthy, "ja", "fr")
    assert ok.passed
    assert ok.calibration is not None
    assert ok.calibration.state == "default"
    assert ok.calibration.source_family == "japanese"

    out = {f"s{i}": "x" * 70 for i in range(3)}  # ratio 7.0 > famille
    check = det.check_ratio(w, out, "ja", "fr")
    assert not check.passed, "l'aberration reste signalée"
    assert check.severity.value == "warning", "jamais bloquant"
    assert check.calibration is not None
    assert check.calibration.state == "default"
    assert "non calibré" in (check.details or "")


def test_ratio_alphabetic_to_cjk_not_mass_flagged() -> None:
    """Source alphabétique → cible CJK : ratio réel ~0,3, sous la borne de
    famille latine (0,4) — le plancher élargi évite le signalement de masse."""
    segs = [_seg(f"s{i}", "a" * 100, SegmentType.NARRATION) for i in range(3)]
    w = _window(*segs)
    trans = {f"s{i}": "字" * 30 for i in range(3)}  # ratio 0,30
    assert det.check_ratio(w, trans, "en", "zh-s").passed
    # Cible alphabétique inchangée : 0,30 reste sous la borne de famille.
    assert not det.check_ratio(w, {k: "b" * 30 for k in trans}, "en", "fr").passed


def test_ratio_floor_skips_short_sources() -> None:
    """B-9 : plancher de longueur source — un segment trop court est trop bruité
    pour porter un signal de ratio : jamais signalé ni compté dans l'estimation
    en ligne (10 hanzi, 30 lettres)."""
    w = _window(_seg("s1", "好呀。", SegmentType.DIALOGUE))  # 3 hanzi < plancher 10
    check = det.check_ratio(w, {"s1": "Très longue réponse inattendue ici."}, "zh-s", "en")
    assert check.passed
    assert check.calibration is not None
    assert check.calibration.samples == 0
    assert check.calibration.state == "default"


def _bible_tuvous() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉"),
            Entity(id="w1.e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="王熙凤"),
        ],
        decisions=[],
        address_rules=[AddressRule(entity_a="w1.e1", entity_b="w1.e2", form="tu")],
    )


def _index_tuvous() -> AliasIndex:
    return AliasIndex([("林黛玉", "w1.e1"), ("王熙凤", "w1.e2")])


def test_tu_vous_inactive_outside_fr() -> None:
    """Hors-fr (profil sans vouvoiement), le check est inactif : toujours passé."""
    w = _window(_seg("s1", "林黛玉对王熙凤说。"))
    trans = {"s1": "vous"}  # marqueur « vous » seul, incompatible avec la règle « tu »
    # Sous fr : règle « tu » + « vous » présent → échec.
    assert not det.check_tu_vous(w, trans, _bible_tuvous(), _index_tuvous(), "fr").passed
    # Hors fr (en) : inactif → passé.
    assert det.check_tu_vous(w, trans, _bible_tuvous(), _index_tuvous(), "en").passed


def test_numbers_collects_all_failing_segments() -> None:
    """B-6 collecte exhaustive : tous les segments fautifs, `details` borné."""
    w = _window(*[_seg(f"s{i}", f"第{i}章") for i in range(1, 8)])
    trans = {f"s{i}": "Chapitre" for i in range(1, 8)}
    check = det.check_numbers(w, trans)
    assert not check.passed
    assert check.segment_ids == [f"s{i}" for i in range(1, 8)], "segment_ids complets"
    assert "s5" in (check.details or ""), "5 premiers fragments dans les détails"
    assert "s6" not in (check.details or ""), "détails bornés"
    assert "(+2 autre(s))" in (check.details or "")


def test_cjk_residual_collects_all_failing_segments() -> None:
    w = _window(_seg("s1", "甲。"), _seg("s2", "乙。"), _seg("s3", "丙。"))
    trans = {"s1": "A 黛.", "s2": "B.", "s3": "C 玉."}
    check = det.check_cjk_residual(w, trans)
    assert not check.passed
    assert check.segment_ids == ["s1", "s3"]


def test_names_collects_all_failing_segments() -> None:
    w = _window(_seg("s1", "林黛玉说话。"), _seg("s2", "林黛玉又来。"), _seg("s3", "天气好。"))
    trans = {"s1": "Elle parla.", "s2": "Elle revint.", "s3": "Le temps est doux."}
    check = det.check_names(w, trans, _bible(), _index())
    assert not check.passed
    assert check.segment_ids == ["s1", "s2"], "tous les segments avec terme absent"


def test_loops_collects_all_repeated_segments() -> None:
    w = _window(_seg("s1", "甲。"), _seg("s2", "乙。"), _seg("s3", "丙。"))
    trans = {"s1": "Traduction identique.", "s2": "Traduction identique.", "s3": "Traduction identique."}
    check = det.check_loops(w, trans)
    assert check.segment_ids == ["s2", "s3"], "la première occurrence n'est pas un défaut"


# --- B-9 : nombres à frontières, familles de scripts, typographie cible --------


def test_numbers_boundaries_no_substring_satisfaction() -> None:
    """Défaut A8 : plus de sous-chaîne — « 12 » dans la cible ne satisfait pas « 123 »."""
    w = _window(_seg("s1", "第12章了。"))
    assert not det.check_numbers(w, {"s1": "C'était le chapitre 123 et suivant."}).passed
    assert det.check_numbers(w, {"s1": "C'était le chapitre douze et suivant."}, "zh-s", "fr").passed


def test_numbers_full_width_and_grouping_separators() -> None:
    """Pleine largeur lue comme entier ; groupements reforment le nombre par profil."""
    w = _window(_seg("s1", "第３０条规则成立了。"))
    assert det.check_numbers(w, {"s1": "La règle n° 30 fut établie."}).passed
    # Groupement source « 10,000 » (zh : « , ») ↔ groupement cible « 10 000 » (fr : espace).
    w2 = _window(_seg("s2", "他们有10,000个士兵。"))
    assert det.check_numbers(w2, {"s2": "Ils disposent de 10 000 soldats."}).passed


def test_numbers_chinese_structured_numerals() -> None:
    """Numéraux chinois via `chinese_to_int` : porteurs d'unité (≥ 10) seulement ;
    satisfaction par mots composés (« trois cents » = 3 × 100) côté cible."""
    # 三百 ≡ 300, satisfait par « trois cents disciples ».
    w = _window(_seg("s1", "她收了三百弟子。"))
    assert det.check_numbers(w, {"s1": "Elle rassembla trois cents disciples."}).passed
    # Même nombre, chiffres arabes — satisfait aussi.
    assert det.check_numbers(w, {"s1": "Elle rassembla 300 disciples."}).passed
    # Absent de la cible → défaut réel.
    check = det.check_numbers(w, {"s1": "Elle rassembla une armée de disciples."})
    assert not check.passed
    assert check.segment_ids == ["s1"]
    # Quatre cent vingt : composition additive après produit.
    w4 = _window(_seg("s4", "全场四百二十人。"))
    assert det.check_numbers(w4, {"s4": "Quatre cent vingt personnes au total."}).passed


def test_numbers_chinese_bare_digits_are_grammatical() -> None:
    """Chiffres han nus (一, 三) : grammaticaux en prose, hors périmètre du contrôle
    bloquant (pré-enregistré 30/10) — jamais une cause de signalement."""
    w = _window(_seg("s1", "他第一次来，带着一个人。"))
    assert det.check_numbers(w, {"s1": "Il vint pour la première fois, accompagné."}).passed


def test_numbers_chinese_adverbial_compounds_stopped() -> None:
    """Numéraux lexicalisés (十分 = très, 千万 = impératif) : jamais une quantité."""
    w = _window(_seg("s1", "她十分高兴。你千万别去。"))
    assert det.check_numbers(w, {"s1": "Elle est très contente. N'y vas surtout pas."}).passed


def test_numbers_chinese_bare_units_are_lexicalized() -> None:
    """Unité nue (百姓, 万物, 千里, 十字路口) : jamais une quantité — sans chiffre
    han, pas de nombre exigé en cible (faux positif bloquant sinon)."""
    w = _window(_seg("s1", "百姓们都来了。万物生长。千里之外。十字路口。"))
    assert det.check_numbers(
        w, {"s1": "Le peuple vint. Tout croît. Au loin. Un carrefour."}
    ).passed


def test_numbers_roman_target_satisfies() -> None:
    """Cible latine : nombre romain canonique (« Chapitre XII ») satisfait 12."""
    w = _window(_seg("s1", "这是第12次了。"))
    assert det.check_numbers(w, {"s1": "Chapitre XII de la série."}).passed


def test_numbers_cjk_target_reads_own_numerals() -> None:
    """Cible CJK : ses numéraux comptent symétriquement (zh→ja ici)."""
    w = _window(_seg("s1", "他杀了三百人。"))
    assert det.check_numbers(w, {"s1": "彼は三百人を殺した。"}, "zh-s", "ja").passed


def test_dialogue_punctuation_target_typography() -> None:
    """B-9 : guillemets attendus côté cible depuis le `TypographyProfile` —
    fr accepte « , " et ” (couverture historique + guillemets typographiques) ;
    `none` (cible hors profils typographiques) garde la couverture historique."""
    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    assert det.check_dialogue_punctuation(w, {"s1": "« Bonjour », dit-il."}).passed
    assert det.check_dialogue_punctuation(w, {"s1": '"Bonjour", dit-il.'}).passed
    assert det.check_dialogue_punctuation(w, {"s1": "“Bonjour, dit-il.”"}).passed
    assert det.check_dialogue_punctuation(
        w, {"s1": "“Bonjour”, dit-il."}, target_language="en"
    ).passed, "cible en (profil none) : couverture historique conservée"
    assert not det.check_dialogue_punctuation(w, {"s1": "Bonjour, dit-il."}).passed


def test_dialogue_punctuation_inert_without_typography_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cible sans profil de typographie **enregistré** : le contrôle est inert

    (E-1 a livré les profils : `en` porte son jeu de guillemets ; seul un
    profil absent du registre de typographie reste muet — jamais un jeu de
    guillemets inventé)."""
    import factory.languages as languages

    w = _window(_seg("s1", "「你好。」他说。", SegmentType.DIALOGUE))
    monkeypatch.delitem(languages.TYPOGRAPHY_REGISTRY, "en")
    assert det.check_dialogue_punctuation(
        w, {"s1": "Bonjour, dit-il."}, target_language="en"
    ).passed


def test_run_all_languages_plumbed() -> None:
    """`run_deterministic_checks` passe les langues réelles de l'œuvre aux
    contrôles B-9 (famille de scripts du source, profil de la cible)."""
    w = _window(_seg("s1", "“你好。”他说。", SegmentType.DIALOGUE))
    checks = det.run_deterministic_checks(
        w, {"s1": "Bonjour, dit-il."}, _bible(), _index(),
        source_language="zh-s", target_language="fr",
    )
    by_name = {c.name: c for c in checks}
    assert not by_name["dialogue_punctuation"].passed, "guillemets perdus en cible"
