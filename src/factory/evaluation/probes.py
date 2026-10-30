"""Sondes de mesure pures, sans appel LLM (plan de validation, classe M).

Un verdict ``skipped`` signifie l'absence de données, jamais un succès. Les
fonctions réutilisent les fonctions réelles du pipeline plutôt que des copies de
leurs règles ; les tests sur corpus synthétique vérifient donc la mesure utile.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from factory.context import assembler
from factory.context.assembler import Window
from factory.export.typography import apply_typography
from factory.languages import get_profile
from factory.models.bible import Bible
from factory.models.ir import Segment, SegmentType
from factory.models.qa import DeterministicCheck
from factory.prepass import reduce
from factory.qa import generic, judge
from factory.qa.deterministic import check_ratio

ProbeVerdict = Literal["ok", "alert", "skipped"]


@dataclass(frozen=True)
class ProbeResult:
    name: str
    value: float | None
    threshold: float | None
    verdict: ProbeVerdict
    n: int
    detail: dict[str, object]
    version: int = 1
    threshold_fixed_on: str | None = "2026-10-26"

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "value": self.value,
            "threshold": self.threshold,
            "verdict": self.verdict,
            "n": self.n,
            "detail": self.detail,
            "version": self.version,
            "threshold_fixed_on": self.threshold_fixed_on,
        }


def probe_variant_cap(groups: dict[str, list[reduce._Mention]]) -> ProbeResult:
    """Part exacte des paires de variantes jamais examinées par le plafond."""
    candidates = reduce.variant_candidates(groups)
    cap = reduce._MAX_VARIANT_VALIDATIONS
    dropped = candidates[cap:]
    max_freq_dropped = max(
        (min(len(groups[short]), len(groups[long])) for short, long in dropped),
        default=0,
    )
    return ProbeResult(
        name="variant_cap",
        value=len(dropped) / max(1, len(candidates)),
        threshold=0.0,
        verdict="alert" if dropped else "ok",
        n=len(candidates),
        detail={
            "dropped": len(dropped),
            "dropped_pairs": [{"short": short, "long": long} for short, long in dropped],
            "max_freq_dropped": max_freq_dropped,
        },
    )


def probe_hard_window_rate(
    windows: Iterable[Window], bible: Bible, *, threshold: float = 0.5
) -> ProbeResult:
    """Part des fenêtres escaladées, avec cause de l'escalade."""
    total = 0
    hard = 0
    causes = {"type": 0, "risk_note": 0, "both": 0}
    hard_chapters: list[int] = []
    for window in windows:
        total += 1
        has_type = any(segment.type in assembler.HARD_SEGMENT_TYPES for segment in window.segments)
        has_risk = bool(assembler.window_risk_notes(window, bible))
        if not (has_type or has_risk):
            continue
        hard += 1
        hard_chapters.append(window.chapter_index)
        causes["both" if has_type and has_risk else "type" if has_type else "risk_note"] += 1
    if total == 0:
        return ProbeResult("hard_window_rate", None, threshold, "skipped", 0, {"causes": causes})
    value = hard / total
    return ProbeResult(
        name="hard_window_rate",
        value=value,
        threshold=threshold,
        verdict="alert" if value > threshold else "ok",
        n=total,
        detail={"hard": hard, "causes": causes, "chapters": hard_chapters},
    )


def probe_typography_delta(
    records: Iterable[tuple[str, str, str]], language: str
) -> ProbeResult:
    """Part de segments dont le texte publié diffère de la typographie calculée.

    Chaque entrée est ``(segment_id, texte_avant_typographie, texte_publié)``.
    La mesure est informative (H10) : elle ne pilote aucune correction.
    """
    total = 0
    changed: list[str] = []
    for segment_id, before, published in records:
        total += 1
        if apply_typography(before, language=language) != published:
            changed.append(segment_id)
    if total == 0:
        return ProbeResult("typography_delta", None, None, "skipped", 0, {"changed": []})
    return ProbeResult(
        name="typography_delta",
        value=len(changed) / total,
        threshold=None,
        verdict="ok",
        n=total,
        detail={"changed": changed},
        threshold_fixed_on=None,
    )


def _quantile(values: list[float], q: float) -> float:
    """Quantile par interpolation linéaire — déterministe, sans dépendance.

    Même définition que numpy (`linear`) : la valeur du quantile est connue
    par construction sur une loi choisie (test H5 « loi connue »).
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = q * (len(ordered) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


#: Familles de scripts du source : le ratio de longueur se comporte
#: différemment selon que la source est logographique ou alphabétique —
#: les bornes proposées sont groupées par famille, jamais globales.
_CJK_PRIMARIES = frozenset({"zh", "ja", "ko"})


def _script_family(source_language: str) -> str:
    primary = source_language.lower().split("-")[0].split("_")[0]
    return "cjk" if primary in _CJK_PRIMARIES else "latin"


def probe_ratio_calibration(
    records: Iterable[tuple[int, int, str, str]],
    *,
    threshold: float = 0.05,
) -> ProbeResult:
    """Calibration des bornes de ratio sur des traductions humaines (H5).

    Chaque enregistrement = ``(source_chars, target_chars, langue source,
    langue cible)`` — exactement les lignes du JSONL de
    ``parallel_corpus.load_parallel`` (V-11). Une traduction humaine n'est pas
    fautive par définition : **tout** signalement de ``check_ratio`` est un
    faux positif — la mesure est sans ambiguïté dès qu'un corpus existe.

    La sonde réutilise le contrôle **réel** (``check_ratio`` avec les bornes
    actuelles : ``RATIO_BOUNDS`` de la paire, sinon ``_DEFAULT_RATIO``) : le
    taux mesuré est celui du contrôle bloquant tel qu'il tourne. Les quantiles
    1 %/99 % par famille de scripts sont **proposés** (jamais de mutation de
    ``LanguageProfile``) ; le taux sous bornes proposées mesure ce que la
    correction vaudrait. Verdict : faux positifs > ``threshold`` ⇒ ``alert``.

    ``skipped`` sans données (règle anti-faux-vert) ; un verdict sur une paire
    ne s'étend pas aux paires non mesurées (§8).
    """
    # Passe 1 : ratios par famille de scripts + signalement sous bornes actuelles.
    ratios: list[float] = []
    by_family: dict[str, list[float]] = {}
    flagged_current: list[int] = []
    total = 0
    replay: list[tuple[int, int, str, str]] = []
    for index, (source_chars, target_chars, source_language, target_language) in enumerate(
        records
    ):
        if source_chars <= 0:
            continue
        replay.append((source_chars, target_chars, source_language, target_language))
        ratio = target_chars / source_chars
        total += 1
        ratios.append(ratio)
        by_family.setdefault(_script_family(source_language), []).append(ratio)
        window = Window(
            work_id="probe",
            chapter_index=0,
            segments=(
                Segment(
                    id=f"probe.p{index:05d}",
                    chapter_index=0,
                    index=1,
                    source_text="",
                    source_hash="h",
                    char_count=source_chars,
                    type=SegmentType.NARRATION,
                ),
            ),
        )
        if not check_ratio(
            window,
            {f"probe.p{index:05d}": "x" * target_chars},
            source_language,
            target_language,
        ).passed:
            flagged_current.append(index)
    if total == 0:
        return ProbeResult(
            "ratio_calibration",
            None,
            threshold,
            "skipped",
            0,
            {"families": {}, "note": "aucune paire parallèle mesurable"},
        )
    proposed = {
        family: (_quantile(values, 0.01), _quantile(values, 0.99))
        for family, values in by_family.items()
    }
    # Passe 2 : signalement sous bornes proposées (quantiles empiriques).
    flagged_proposed = 0
    for source_chars, target_chars, source_language, _target in replay:
        family = _script_family(source_language)
        low, high = proposed[family]
        ratio = target_chars / source_chars
        if ratio < low or ratio > high:
            flagged_proposed += 1
    fp_current = len(flagged_current) / total
    families_detail = {
        family: {
            "n": len(values),
            "q01": round(_quantile(values, 0.01), 4),
            "q99": round(_quantile(values, 0.99), 4),
            "min": round(min(values), 4),
            "max": round(max(values), 4),
        }
        for family, values in sorted(by_family.items())
    }
    return ProbeResult(
        name="ratio_calibration",
        value=fp_current,
        threshold=threshold,
        verdict="alert" if fp_current > threshold else "ok",
        n=total,
        detail={
            "families": families_detail,
            "flagged_current": len(flagged_current),
            "flagged_current_sample": [f"#{index}" for index in flagged_current[:20]],
            "flagged_proposed": flagged_proposed,
            "false_positive_rate_proposed": round(flagged_proposed / total, 4),
            "proposed_bounds": {
                family: [round(low, 4), round(high, 4)]
                for family, (low, high) in sorted(proposed.items())
            },
            "proposal_note": (
                "quantiles à reporter dans LanguageProfile par l'opérateur ; "
                "la sonde ne mutue jamais les bornes"
            ),
        },
        threshold_fixed_on="2026-10-27",
    )


def ratio_records_from_jsonl(
    path: str | Path,
) -> list[tuple[int, int, str, str]]:
    """Enregistrements ``(source_chars, target_chars, src, tgt)`` d'un JSONL V-11.

    La sonde est livrée prête à consommer le JSONL produit par
    ``parallel_corpus.write_jsonl`` : ce lecteur est le seul pont entre les
    deux, sans supposition de schéma au-delà des champs documentés.
    """
    records: list[tuple[int, int, str, str]] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            records.append(
                (
                    int(row["source_chars"]),
                    int(row["target_chars"]),
                    str(row.get("source_language", "")),
                    str(row.get("target_language", "")),
                )
            )
    return records


# ---------------------------------------------------------------------------
# copy-of-source (V-13, H11) : banc faux positifs / faux négatifs des contrôles
# génériques à seuil — conditionne leur promotion en `blocking` (doctrine §2.2).
# ---------------------------------------------------------------------------

#: Témoin épinglé (V-13) : une cible courte de noms propres n'est pas une copie
#: — la garde `MIN_COMPARE_CHARS` des trois contrôles doit la laisser passer.
_WITNESS = ("铁锈湖。", "Lake Rusty.", "en")

_CONTROLS = ("copy_of_source", "target_script", "target_language_id")


def _v13_window(index: int, text: str) -> Window:
    return Window(
        work_id="probe",
        chapter_index=0,
        segments=(
            Segment(
                id=f"probe.v13.{index:05d}",
                chapter_index=0,
                index=1,
                source_text=text,
                source_hash="h" * 64,
                char_count=len(text),
                type=SegmentType.NARRATION,
            ),
        ),
    )


def probe_copy_of_source(
    records: Iterable[tuple[str, str, str]],
    *,
    threshold: float = 0.05,
    copy_ratio: float = generic.DEFAULT_COPY_OF_SOURCE_RATIO,
    lingua_min_confidence: float = 0.5,
) -> ProbeResult:
    """Banc FP/FN de `copy_of_source`, `target_script`, `target_language_id` (V-13).

    Chaque enregistrement est ``(source, traduction, langue cible)`` — une
    **vraie** traduction (négatifs réels : chapitres appariés de deux EPUB via
    ``parallel_corpus.parallel_chapter_texts``) : une vraie traduction n'est
    jamais fautive, tout signalement est un **faux positif**. Les **positifs
    sont fabriqués** : cible = source (copie non traduite) — tout
    non-signalement est un **faux négatif**. Témoin épinglé :
    ``铁锈湖。 ↔ Lake Rusty.`` — cible courte de noms propres, jamais une
    copie ; son signalement est un défaut du banc.

    `target_language_id` n'est mesuré que si ``lingua`` est installé (sinon
    **skipped** pour ce contrôle, jamais un faux vert). Verdict ``ok`` ⟺ FP ≤
    ``threshold`` par contrôle mesuré **et** FN = 0 **et** témoin sain — c'est
    ce verdict qui conditionne la promotion de `copy_of_source` /
    `target_language_id` en `blocking` (doctrine §2.2 : sur verdict avec
    données, jamais par défaut). Le cas dur **latin→latin** (copie fr→en) n'est
    pas couvert : corpus synthétique à construire ; un ``ok`` ici ne promet
    rien sur ce cas (§8).
    """
    entries = list(records)
    if not entries:
        return ProbeResult(
            "copy-of-source",
            None,
            threshold,
            "skipped",
            0,
            {"note": "aucune traduction réelle à mesurer"},
            threshold_fixed_on="2026-10-30",
        )
    lingua_ready = generic._lingua_detector()[0] is not None
    fp = {name: 0 for name in _CONTROLS}
    fn = {name: 0 for name in _CONTROLS}
    negatives = 0
    positives = 0
    fp_samples: dict[str, list[str]] = {name: [] for name in _CONTROLS}
    fn_samples: dict[str, list[str]] = {name: [] for name in _CONTROLS}

    def run_control(
        name: str, window: Window, translation: str, target_language: str
    ) -> DeterministicCheck:
        if name == "copy_of_source":
            return generic.check_copy_of_source(
                window, {window.segment_ids[0]: translation}, threshold=copy_ratio
            )
        profile = get_profile(target_language)
        if name == "target_script":
            return generic.check_target_script(window, {window.segment_ids[0]: translation}, profile)
        return generic.check_target_language_id(
            window,
            {window.segment_ids[0]: translation},
            profile,
            enabled=True,
            min_confidence=lingua_min_confidence,
        )

    measured = tuple(
        name for name in _CONTROLS if name != "target_language_id" or lingua_ready
    )
    # Négatifs réels : toute alerte est un faux positif.
    for index, (source, target, target_language) in enumerate(entries):
        window = _v13_window(index, source)
        negatives += 1
        for name in measured:
            if not run_control(name, window, target, target_language).passed:
                fp[name] += 1
                if len(fp_samples[name]) < 10:
                    fp_samples[name].append(window.segment_ids[0])
        # Positif fabriqué : cible = source — seule une source assez longue
        # porte un signal (garde MIN_COMPARE_CHARS, pas un faux négatif).
        if len(generic._normalized(source)) >= generic.MIN_COMPARE_CHARS:
            positives += 1
            for name in measured:
                if run_control(name, window, source, target_language).passed:
                    fn[name] += 1
                    if len(fn_samples[name]) < 10:
                        fn_samples[name].append(window.segment_ids[0])
    # Témoin : cible courte de noms propres — les trois contrôles la laissent passer.
    witness_window = _v13_window(99999, _WITNESS[0])
    witness_ok = all(
        run_control(name, witness_window, _WITNESS[1], _WITNESS[2]).passed for name in measured
    )
    rates = {name: (fp[name] / negatives if negatives else 0.0) for name in _CONTROLS}
    value = max(rates.values())
    fn_total = sum(fn[name] for name in _CONTROLS)
    verdict: ProbeVerdict = (
        "ok"
        if all(rate <= threshold for rate in rates.values()) and fn_total == 0 and witness_ok
        else "alert"
    )
    return ProbeResult(
        name="copy-of-source",
        value=value,
        threshold=threshold,
        verdict=verdict,
        n=negatives,
        detail={
            "per_control": {
                name: {
                    "fp": fp[name],
                    "fn": fn[name],
                    "fp_rate": round(rates[name], 4),
                    "fp_sample": fp_samples[name],
                    "fn_sample": fn_samples[name],
                }
                for name in _CONTROLS
            },
            "negatives": negatives,
            "positives": positives,
            "target_language_id_measured": lingua_ready,
            "witness": {
                "case": "铁锈湖。 ↔ Lake Rusty.",
                "ok": witness_ok,
            },
            "positives_note": "fabriqués : cible = source",
            "known_limit": "cas dur latin→latin non couvert (copie fr→en : corpus synthétique à construire)",
            "promotion": (
                "copy_of_source / target_language_id → blocking sur verdict ok (doctrine §2.2)"
            ),
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# judge_agreement (V-8, H9) : désaccord inter-passes — dépend de V-8a.
# ---------------------------------------------------------------------------


def probe_judge_agreement(
    records: Iterable[Iterable[tuple[tuple[str, str, str], ...] | None]],
) -> ProbeResult:
    """Désaccord inter-passes du juge (V-8, H9) — matière : votes V-8a.

    Chaque enregistrement = les votes d'une fenêtre : pour chaque passe, ses
    `issue_keys` (V-8a) ou `None` (passe pré-V-8a, inconnue). Le désaccord se
    calcule par le contrôle réel (`judge.interpass_disagreement` : fraction
    maximale de passes en dissidence sur une clé `major+`, par lot). Mesure
    **informative** (comme `typography_delta`) : elle documente la stabilité
    des passes (part des fenêtres atteignant le seuil de re-juge, pré-enregistré
    le 29/10) — H9 lui-même (la confiance est-elle calibrée ?) se tranche par
    `calibration.reliability_table`/`ece` sur jeu annoté, pas ici.
    """
    windows = [list(votes) for votes in records]
    if not windows:
        return ProbeResult(
            "judge_agreement", None, None, "skipped", 0,
            {"note": "aucune fenêtre avec votes à mesurer"},
        )
    pre_v8a = sum(1 for votes in windows for v in votes if v is None)
    measurable = sum(1 for votes in windows if any(v is not None for v in votes))
    values: list[float] = []
    reaching = 0
    disagreeing = 0
    for votes in windows:
        passes = [
            judge.JudgePass(
                index=index,
                judge_model="",
                idempotency_key="",
                confidence=0.0,
                issue_count=0,
                batch_index=0,
                issue_keys=v,
            )
            for index, v in enumerate(votes)
        ]
        disagreement = judge.interpass_disagreement(passes)
        values.append(disagreement)
        if disagreement > 0:
            disagreeing += 1
        if disagreement >= judge.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT:
            reaching += 1
    n = len(windows)
    mean = sum(values) / n
    return ProbeResult(
        name="judge_agreement",
        value=mean,
        threshold=None,
        verdict="ok",
        n=n,
        detail={
            "windows": n,
            "windows_with_votes": measurable,
            "passes_pre_v8a": pre_v8a,
            "mean_disagreement": round(mean, 4),
            "max_disagreement": round(max(values), 4),
            "windows_disagreeing": disagreeing,
            "windows_reaching_rejudge": reaching,
            "rejudge_threshold": round(judge.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT, 4),
            "note": "mesure informative : H9 se tranche par reliability_table/ece (calibration)",
        },
        threshold_fixed_on="2026-10-30",
    )
