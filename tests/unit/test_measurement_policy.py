"""Conventions d'unites de la politique de traduction, par oeuvre.

La politique de noms existante est etendue d'un objet `measurements` a six
dimensions. Toutes les dimensions valent `original` par defaut : une oeuvre
existante (ou une politique stockee sans `measurements`) ne change ni de
prefixe ni de `context_hash` pour les mesures. Le bloc horaire, lui, est
toujours present (regle universelle des heures en chiffres) : il change le
prefixe et le hash de toute oeuvre, independamment des mesures.
"""


from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Continuity, Window, assemble_context
from factory.models.bible import Alias, Bible, Entity, EntityType, TermDecision
from factory.models.ir import Segment, SegmentType, source_hash
from factory.translation_policy import (
    MEASUREMENT_DIMENSIONS,
    default_measurements,
    is_explicit,
    measurement_policy_block,
    name_policy_fingerprint,
    normalize_measurements,
    normalize_policy,
    policy_fingerprint,
)


def _window() -> Window:
    text = "Alice"
    segment = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )
    return Window(work_id="w1", chapter_index=1, segments=(segment,))


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="Alice")
        ],
        aliases=[Alias(entity_id="e1", alias_form="Alice", frequency=10)],
        decisions=[TermDecision(id="d1", entity_id="e1", target_form="Alicia", version=1)],
    )


def _assemble(policy: dict[str, object] | None = None):
    return assemble_context(
        window=_window(),
        bible=_bible(),
        alias_index=AliasIndex([("Alice", "e1")]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v4",
        translation_policy=policy,
    )


def test_default_measurements_are_original() -> None:
    assert set(default_measurements()) == {dimension.value for dimension in MEASUREMENT_DIMENSIONS}
    assert all(value == "original" for value in default_measurements().values())
    assert normalize_measurements(None) == default_measurements()


def test_legacy_policy_without_measurements_normalizes_safely() -> None:
    normalized = normalize_policy({"characters": "keep"})
    assert normalized["characters"] == "keep"
    assert normalized["measurements"] == default_measurements()


def test_unknown_measurement_value_falls_back_to_original() -> None:
    normalized = normalize_policy(
        {"measurements": {"distance": "furlong", "temperature": "celsius"}}
    )
    assert normalized["measurements"]["distance"] == "original"
    assert normalized["measurements"]["temperature"] == "celsius"


def test_is_explicit_covers_names_and_measurements() -> None:
    assert not is_explicit(None)
    assert not is_explicit({"characters": "auto", "measurements": default_measurements()})
    assert is_explicit({"characters": "keep"})
    assert is_explicit({"measurements": {"weight": "imperial"}})


def test_fingerprint_includes_measurements() -> None:
    base = policy_fingerprint(None)
    assert policy_fingerprint({"measurements": {"distance": "metric"}}) != base
    assert policy_fingerprint({"measurements": default_measurements()}) == base


def test_measurement_change_does_not_replay_prepass_naming() -> None:
    """Une mesure ne doit pas changer la cle de nommage, mais change le contexte."""
    metric = {"measurements": {"distance": "metric"}}
    assert name_policy_fingerprint(metric) == name_policy_fingerprint(None)
    assert name_policy_fingerprint({"characters": "keep"}) != name_policy_fingerprint(None)
    assert _assemble(metric).context_hash != _assemble(None).context_hash


def test_measurement_block_lists_each_dimension_and_rule() -> None:
    block = measurement_policy_block(
        {"measurements": {"distance": "metric", "temperature": "celsius"}}
    )
    for label in (
        "distance et longueur",
        "poids",
        "volume",
        "surface",
        "vitesse",
        "temperature",
    ):
        assert label in block
    assert "original" in block
    assert "conversion" in block
    assert "metric" in block
    assert "celsius" in block


def test_default_policy_keeps_context_hash_and_stable_prefix() -> None:
    default = _assemble(None)
    explicit_default = _assemble({"measurements": default_measurements()})
    assert default.context_hash == explicit_default.context_hash
    assert default.stable_prefix == explicit_default.stable_prefix
    assert default.measurement_block == ""
    # Le bloc horaire est toujours present (regle universelle) : le prefixe et
    # le hash changent deliberement pour toute oeuvre, mesures ou non.
    assert default.time_block
    assert default.time_block in default.stable_prefix
    # Garde de regression : le hash de cette fenetre a bascule une fois avec
    # l'introduction du bloc horaire et la montee CONTEXT_RENDER_VERSION 6 -> 7,
    # puis reste stable tant que le rendu ne change pas.
    assert (
        default.context_hash
        == "994c5714b33e55b68fc4a9f3bf950462e91ddb900ca742896aecabe58ac2d1ab"
    )
    assert "CONVENTIONS D'UNITES" not in default.stable_prefix



def test_measurement_change_changes_hash_and_adds_block() -> None:
    default = _assemble(None)
    metric = _assemble({"measurements": {"distance": "metric"}})
    assert default.context_hash != metric.context_hash
    assert default.stable_prefix != metric.stable_prefix
    assert metric.measurement_block
    assert metric.measurement_block in metric.stable_prefix


def test_name_only_change_still_works_without_measurement_block() -> None:
    default = _assemble(None)
    names = _assemble({"characters": "keep"})
    # La politique de noms ne contraint que la pre-passe : elle n'ajoute aucun
    # bloc de mesures et ne change pas le contexte de traduction.
    assert names.measurement_block == ""
    assert names.context_hash == default.context_hash
    assert names.stable_prefix == default.stable_prefix


def test_slice_context_preserves_measurement_block() -> None:
    from factory.context.assembler import slice_context

    context = _assemble({"measurements": {"distance": "metric"}})
    sliced = slice_context(context, [context.window.segments[0].id])
    assert sliced.measurement_block == context.measurement_block
    assert sliced.measurement_block in sliced.stable_prefix

def test_confirmation_metadata_does_not_change_context_hash() -> None:
    """Une metadonnee de confirmation (meme stockee dans le JSON) est ignoree.

    Le contrat est structurel : la confirmation vit hors de la politique. Ce
    test verrouille aussi la robustesse si un jour une cle inconnue s'y glissait
    (normalisation), pour que ni l'empreinte ni le contexte ne soient rejoues.
    """
    base = {"characters": "keep", "measurements": {"distance": "metric"}}
    with_confirmation = {
        **base,
        "confirmed_at": "2026-12-05T12:00:00+00:00",
    }
    assert policy_fingerprint(with_confirmation) == policy_fingerprint(base)
    assert name_policy_fingerprint(with_confirmation) == name_policy_fingerprint(base)
    assert _assemble(with_confirmation).context_hash == _assemble(base).context_hash
