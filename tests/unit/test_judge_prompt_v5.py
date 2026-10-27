"""B-1 (lot B) : le prompt du juge v5 porte le protocole MQM explicite (D-Q3).

Définitions opérationnelles par axe (dont `locale_convention` et `audience`,
registre sorti de `terminology`), barème de sévérité avec exemples,
contre-exemples « ne pas signaler », localisation par `segment_id`, champ
`quote`, `confidence` = P(verdict correct) ancrée, et règle « `issues` vide si
aucun défaut ». Parité stricte entre les axes du prompt et `QaCategory`.
"""

from __future__ import annotations

import pathlib

from factory.models.qa import QaCategory
from factory.translation.pipeline import _format_prompts

PROMPTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "prompts"


def _judge_v5() -> str:
    return (PROMPTS_DIR / "v5" / "judge.md").read_text(encoding="utf-8")


def test_judge_v5_declares_output_language_and_placeholders() -> None:
    content = _judge_v5()
    assert "Langue de sortie" in content
    assert "__SOURCE_LANGUAGE__" in content and "__TARGET_LANGUAGE__" in content
    _, _, judge, _, _ = _format_prompts("", "", content, "", None, "zh-s", "fr")
    assert "__SOURCE_LANGUAGE__" not in judge and "__TARGET_LANGUAGE__" not in judge
    assert "chinois simplifié" in judge and "français" in judge


def test_judge_v5_covers_every_qa_category() -> None:
    """La grille du prompt et le schéma `QaCategory` portent les mêmes axes."""
    content = _judge_v5()
    for category in QaCategory:
        assert f"`{category.value}`" in content, f"axe {category.value} absent du prompt"


def test_judge_v5_moves_register_out_of_terminology() -> None:
    """Constat A1 : le registre (marques d'adresse) vit dans `style`, pas `terminology`."""
    content = _judge_v5()
    terminology = content.split("- `terminology`", 1)[1].split("- `fluency`", 1)[0]
    assert "vouvoiement" not in terminology, "le vouvoiement reste classé terminology"
    assert "n'appartiennent à cet axe" in terminology, "exclusion explicite du registre"
    style = content.split("- `style`", 1)[1].split("- `locale_convention`", 1)[0]
    assert "marques d'adresse" in style and "matrice d'appel" in style


def test_judge_v5_severity_rubric_with_examples() -> None:
    content = _judge_v5()
    for level in ("`critical`", "`major`", "`minor`", "`cosmetic`"):
        assert f"- {level} —" in content, f"barème {level} absent"
    assert "contresens" in content and "information inventée" in content
    assert "terme de bible violé" in content and "proposition entière omise" in content


def test_judge_v5_counter_examples() -> None:
    content = _judge_v5()
    assert "Ne pas signaler" in content
    for phrase in (
        "adaptation idiomatique",
        "variation de registre",
        "explicitation légitime",
        "déplacement de ponctuation",
    ):
        assert phrase in content, f"contre-exemple absent : {phrase}"


def test_judge_v5_localization_quote_and_confidence() -> None:
    content = _judge_v5()
    assert "`segment_id`" in content and "Jamais un ID inventé" in content
    assert "`quote`" in content and "extrait **exact et court**" in content
    assert "P(verdict correct)" in content, "confidence = probabilité de verdict correct"
    assert "`issues` est **vide**" in content, "règle « issues vide si aucun défaut »"


def test_judge_v5_carries_no_json_shape_echo() -> None:
    """R11 : le transport contraint la sortie — jamais la forme JSON en prose."""
    content = _judge_v5()
    assert '{ "translations"' not in content
    assert '"issues": [' not in content
    assert "de la forme" not in content


def _judge_confirm_v5() -> str:
    return (PROMPTS_DIR / "v5" / "judge_confirm.md").read_text(encoding="utf-8")


def test_confirm_v5_placeholders_and_substitution() -> None:
    content = _judge_confirm_v5()
    assert "__SOURCE_LANGUAGE__" in content and "__TARGET_LANGUAGE__" in content
    _, _, _, _, confirm = _format_prompts("", "", "", "", content, "zh-s", "fr")
    assert confirm is not None
    assert "__SOURCE_LANGUAGE__" not in confirm and "__TARGET_LANGUAGE__" not in confirm
    assert "chinois simplifié" in confirm and "français" in confirm


def test_confirm_v5_states_binary_arbitration_with_citation() -> None:
    """B-4 : « vérifie ce défaut précis : confirme ou infirme avec citation »."""
    content = " ".join(_judge_confirm_v5().split())
    assert "confirme ou infirme" in content
    assert "ce défaut précis" in content
    assert "`confirmed: true`" in content and "`confirmed: false`" in content
    assert "quote" in content and "exact et court" in content
    assert "Doute sincère et indécidable : **confirme**" in content


def test_confirm_v5_carries_no_json_shape_echo() -> None:
    """R11 : le transport contraint la sortie — jamais la forme JSON en prose."""
    content = _judge_confirm_v5()
    assert '"confirmed":' not in content
    assert "de la forme" not in content
