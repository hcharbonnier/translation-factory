"""Dégradations visibles (A-8, D-Q9) : plafond de variantes, formes introuvables,
repli de profil de langue, couture sautée — fonctions pures du bilan du job.
"""

from __future__ import annotations

from factory.languages import fallback_language_codes
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Segment, Work
from factory.models.prepass import ChapterExtraction, ExtractedEntity, RegisterInfo
from factory.prepass import reduce as reduce_mod


def _seg(work_id: str, chapter: int, index: int, text: str) -> Segment:
    return Segment(
        id=f"{work_id}.c{chapter:04d}.p{index:05d}",
        chapter_index=chapter,
        index=index,
        source_text=text,
        source_hash="h",
        char_count=len(text),
    )


def _work_with_chapter(texts: list[str]) -> Work:
    segments = [_seg("w1", 1, i, text) for i, text in enumerate(texts, start=1)]
    chapter = Chapter(index=1, char_count=sum(len(t) for t in texts), segments=segments)
    return Work(id="w1", title="T", chapters=[chapter])


def _ext(entities: list[ExtractedEntity]) -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        register_info=RegisterInfo(dominant="martial"),
        summary="Résumé.",
    )


def _char(form: str) -> ExtractedEntity:
    return ExtractedEntity(form=form, type=EntityType.CHARACTER, role="protagonist")


def test_unfound_forms_reports_hallucinations_only() -> None:
    """Une forme hallucinée est rapportée ; une forme réelle ne l'est jamais."""
    work = _work_with_chapter(["林黛玉 arrives at 洛阳城.", "She waits."])
    extractions = {
        1: _ext([_char("林黛玉"), _char("神秘人")]),
        2: _ext([_char("神秘人")]),
    }
    assert reduce_mod.unfound_forms(work, extractions) == ["神秘人"]


def test_unfound_forms_strips_segment_id_prefix() -> None:
    """Une forme rendue avec le préfixe d'ID de segment reste une forme réelle."""
    work = _work_with_chapter(["Lin Daiyu bows."])
    extractions = {1: _ext([_char("[w1.c0001.p00001]Lin Daiyu")])}
    assert reduce_mod.unfound_forms(work, extractions) == []


def test_unfound_forms_deterministic_order() -> None:
    """Formes distinctes, triées : le bilan est déterministe."""
    work = _work_with_chapter(["Alpha walks."])
    extractions = {1: _ext([_char("Zeta"), _char("Beta"), _char("Alpha")])}
    assert reduce_mod.unfound_forms(work, extractions) == ["Beta", "Zeta"]


def test_variant_pairs_dropped_zero_under_cap() -> None:
    """Sous le plafond : aucune paire coupée, le bilan est à zéro."""
    extractions = {
        1: _ext([_char("林黛玉")]),
        2: _ext([_char("黛玉")]),
    }
    groups = reduce_mod.mention_groups(extractions)
    assert reduce_mod.variant_pairs_dropped(groups) == 0


def test_variant_pairs_dropped_counts_above_cap() -> None:
    """Au-delà du plafond de fusions : le bilan porte le nombre exact de paires
    jamais examinées (la longue traîne coupée par fréquence décroissante).

    Formes `a000`…`a104` ⊂ `a000zz`…`a104zz` : exactement 105 paires, sans
    appariement croisé (indices à zéro non significatif).
    """
    entities = [_char(f"a{i:03d}") for i in range(105)]
    entities += [_char(f"a{i:03d}zz") for i in range(105)]
    extractions = {1: _ext(entities)}
    groups = reduce_mod.mention_groups(extractions)
    assert reduce_mod.variant_pairs_dropped(groups) == 5


def test_fallback_language_codes_reports_unregistered_only() -> None:
    """Seules les langues hors registre sont rapportées (repli `other`)."""
    assert fallback_language_codes(source="sv", target="fr") == {"source": "sv"}
    assert fallback_language_codes(source="zh-s", target="fr") == {}
    # E-6 : ko/ru/de/es/it/pt sont des profils déclarés — plus de repli.
    assert fallback_language_codes(source="ko", target="pt") == {}
    # Normalisation appliquée avant confrontation au registre.
    assert fallback_language_codes(source="en_US", target="fr-CA") == {}
    assert fallback_language_codes(source="eng", target="fra") == {}
    # Chinois sans variante résolue : clé `zh` absente du registre = repli réel.
    assert fallback_language_codes(source="zh") == {"source": "zh"}


def test_fallback_language_codes_ignores_missing_values() -> None:
    """Un code absent n'est pas un repli : c'est une donnée manquante (import)."""
    assert fallback_language_codes(source=None, target="") == {}
