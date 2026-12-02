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

from rapidfuzz import fuzz

from factory.context import assembler
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.export.typography import apply_typography
from factory.ingestion import cleaner
from factory.languages import get_profile
from factory.models.bible import Bible
from factory.models.ir import Segment, SegmentType
from factory.models.qa import DeterministicCheck
from factory.prepass import reduce
from factory.qa import generic, judge
from factory.qa.deterministic import _DEFAULT_RATIO, RATIO_BOUNDS, check_names, check_ratio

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


def probe_variant_cap(
    groups: dict[str, list[reduce._Mention]], *, min_len: int = reduce._MIN_VARIANT_LEN
) -> ProbeResult:
    """Reliquat de variantes : paires de candidats hors du plan de lots (D-3).

    Le plafond silencieux de 100 est remplacé par un traitement par lots à
    couverture **totale** (`variant_batch_plan`) : le reliquat structurel doit
    être nul (seuil pré-enregistré « reliquat = 0 »). Un plafond introduit dans
    le plan de lots laisse ici une traîne de candidats ; un plafond en amont du
    plan (candidats écartés avant lots) ne peut être vu que par le reliquat A-8
    de `resolve_variants` — ce probe mesure le plan, pas le réducteur. `min_len`
    doit porter le seuil du profil source (`TermRules.variant_min_len`) pour
    mesurer le même ensemble de candidats que `resolve_variants`.
    """
    candidates = reduce.variant_candidates(groups, min_len=min_len)
    batches = reduce.variant_batch_plan(candidates)
    scheduled = {pair for batch in batches for pair in batch}
    residual = [pair for pair in candidates if pair not in scheduled]
    max_freq_residual = max(
        (min(len(groups[short]), len(groups[long])) for short, long in residual),
        default=0,
    )
    return ProbeResult(
        name="variant_cap",
        value=len(residual) / max(1, len(candidates)),
        threshold=0.0,
        verdict="alert" if residual else "ok",
        n=len(candidates),
        detail={
            "residual": len(residual),
            "residual_pairs": [{"short": short, "long": long} for short, long in residual],
            "max_freq_residual": max_freq_residual,
            "batches": len(batches),
        },
    )


def probe_hard_window_rate(
    windows: Iterable[Window], bible: Bible, *, threshold: float = 0.5
) -> ProbeResult:
    """Part des fenêtres escaladées, avec cause de l'escalade (F-9).

    La sonde suit exactement la règle de production (`assembler.hard_window_steps`) :
    une fenêtre compte comme escaladée si la part de segments `poem`/`system`
    atteint `HARD_WINDOW_SHARE` ou si une note de risque est persistée. Un
    segment dur isolé sous le seuil est compté à part (`below_share`) : c'est
    précisément le faux signal que F-9 supprime.
    """
    total = 0
    hard = 0
    causes = {"type": 0, "risk_note": 0, "both": 0, "below_share": 0}
    hard_chapters: list[int] = []
    shares: list[float] = []
    for window in windows:
        total += 1
        share = assembler.hard_segment_share(window)
        has_type = share >= assembler.HARD_WINDOW_SHARE
        has_risk = bool(assembler.window_risk_notes(window, bible))
        # Verdict = règle de production elle-même (jamais une recopie de sa
        # frontière) ; `has_type`/`has_risk` ne servent qu'au détail des causes.
        if not assembler.is_hard_window(window, bible):
            if share > 0:
                causes["below_share"] += 1
            continue
        hard += 1
        hard_chapters.append(window.chapter_index)
        shares.append(round(share, 4))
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
        detail={"hard": hard, "causes": causes, "chapters": hard_chapters, "shares": shares},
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
# ratio-bounds (J2-bis, V-7) : bornes de ratio par type proposées sur données
# réelles — la sonde propose, l'opérateur reporte (§2.2) ; jamais de mutation.
# ---------------------------------------------------------------------------


def propose_ratio_bounds(
    records: Iterable[tuple[str, int, int, str, str]],
    *,
    threshold: float = 0.05,
    margin: float = 0.10,
) -> ProbeResult:
    """Bornes de ratio **par type de segment** proposées sur traductions réelles.

    Chaque enregistrement est ``(type, caractères source, caractères cible,
    langue source, langue cible)`` — une vraie traduction publiée (négatifs
    réels). La sonde propose par type les quantiles `[q01, q99]` élargis du
    `margin` vers l'extérieur, et mesure le taux de faux positifs des bornes
    **actuelles** (`RATIO_BOUNDS` calibré par paire, bornes de famille sinon)
    contre ce corpus. Verdict `alert` si les bornes actuelles signalent plus
    de `threshold` de vraies traductions (H5 : les bornes zh→fr historiques
    sous-estiment la dilatation réelle). Elle propose, l'opérateur reporte —
    la sonde ne mute jamais les bornes (§2.2).
    """
    by_type: dict[tuple[str, str, str], list[float]] = {}
    for seg_type, source_chars, target_chars, source_language, target_language in records:
        if source_chars <= 0 or target_chars <= 0:
            continue
        by_type.setdefault((source_language, target_language, seg_type), []).append(
            target_chars / source_chars
        )
    if not by_type:
        return ProbeResult(
            "ratio-bounds", None, threshold, "skipped", 0,
            {"note": "aucune traduction réelle à mesurer"},
            threshold_fixed_on="2026-10-30",
        )
    detail: dict[str, object] = {}
    fp_current_total = fp_proposed_total = n_total = 0
    for (source_language, target_language, seg_type), ratios in sorted(by_type.items()):
        ordered = sorted(ratios)
        q01 = _quantile(ordered, 0.01)
        q99 = _quantile(ordered, 0.99)
        proposed_lo = q01 * (1 - margin)
        proposed_hi = q99 * (1 + margin)
        bounds = RATIO_BOUNDS.get((source_language, target_language))
        if bounds is not None:
            current_lo, current_hi = bounds.get(seg_type, _DEFAULT_RATIO)
        else:
            source_profile = get_profile(source_language)
            current_lo, current_hi = source_profile.ratio_bounds
        fp_current = sum(1 for r in ratios if r < current_lo or r > current_hi)
        fp_proposed = sum(1 for r in ratios if r < proposed_lo or r > proposed_hi)
        n = len(ratios)
        n_total += n
        fp_current_total += fp_current
        fp_proposed_total += fp_proposed
        detail[f"{source_language}->{target_language}/{seg_type}"] = {
            "n": n,
            "min": round(ordered[0], 3),
            "q01": round(q01, 3),
            "q99": round(q99, 3),
            "max": round(ordered[-1], 3),
            "current": [current_lo, current_hi],
            "proposed": [round(proposed_lo, 3), round(proposed_hi, 3)],
            "fp_current": fp_current,
            "fp_proposed": fp_proposed,
        }
    fp_rate = fp_current_total / n_total if n_total else 0.0
    verdict: ProbeVerdict = "alert" if fp_rate > threshold else "ok"
    return ProbeResult(
        name="ratio-bounds",
        value=round(fp_rate, 4),
        threshold=threshold,
        verdict=verdict,
        n=n_total,
        detail={
            "per_type": detail,
            "fp_rate_current": round(fp_rate, 4),
            "fp_rate_proposed": round(fp_proposed_total / n_total, 4) if n_total else 0.0,
            "margin": margin,
            "note": "la sonde propose, l'opérateur reporte — jamais de mutation des bornes",
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# names (J2-bis) : banc FP/FN du contrôle de noms de bible — porte sa gradation.
# ---------------------------------------------------------------------------


def _names_window(records: list[tuple[str, str]], suffix: str) -> Window:
    return Window(
        work_id="probe",
        chapter_index=0,
        segments=tuple(
            Segment(
                id=f"probe{suffix}.{index:05d}",
                chapter_index=0,
                index=index,
                source_text=source,
                source_hash="h" * 64,
                char_count=len(source),
                type=SegmentType.NARRATION,
            )
            for index, (source, _target) in enumerate(records)
        ),
    )


def probe_names(
    records: Iterable[tuple[str, str, str]],
    *,
    bible: Bible,
    alias_index: AliasIndex,
    target_language: str = "fr",
    threshold: float = 0.05,
) -> ProbeResult:
    """Banc FP/FN du contrôle `names` (J2-bis) — porte sa gradation (§2.2).

    Chaque enregistrement est ``(segment_id, source, traduction publiée)``.
    **Négatifs réels** : une vraie traduction publiée — toute alerte du contrôle
    est un faux positif pour le banc (convention V-13 : la détection est mesurée
    brute, l'arbitrage humain est ailleurs). **Positifs fabriqués** : la forme
    cible d'une décision de bible présente dans la traduction est altérée (dernier
    caractère coupé) — le contrôle doit signaler l'écart ; tout non-signalement
    est un faux négatif. Verdict `ok` ⟺ FP ≤ `threshold` **et** FN = 0 **et**
    rappel mesurable (≥ 1 positif) — c'est ce verdict qui porte la gradation
    (`blocking` ⇄ `warning`) du contrôle, jamais son ancienneté.
    """
    entries = list(records)
    if not entries:
        return ProbeResult(
            "names", None, threshold, "skipped", 0,
            {"note": "aucune traduction réelle à mesurer"},
            threshold_fixed_on="2026-10-30",
        )
    decision_by_entity = {d.entity_id: d for d in bible.decisions}
    labels = [seg_id for seg_id, _source, _target in entries]
    pairs = [(source, target) for _seg_id, source, target in entries]

    window = _names_window(pairs, "")
    translations = {
        window.segment_ids[index]: pairs[index][1] for index in range(len(pairs))
    }
    check = check_names(window, translations, bible, alias_index, target_language)
    fp_ids = [seg_id for seg_id in check.segment_ids]
    fp = len(fp_ids)

    # Positifs fabriqués : forme cible altérée (dernier caractère coupé).
    altered: list[tuple[str, str]] = []
    altered_index: list[int] = []
    for index, (source, target) in enumerate(pairs):
        for entity_id in alias_index.entities_in(source):
            decision = decision_by_entity.get(entity_id)
            if decision is None or len(decision.target_form) < 3:
                continue
            if decision.target_form not in target:
                continue
            broken = target.replace(
                decision.target_form, decision.target_form[:-1], 1
            )
            altered.append((source, broken))
            altered_index.append(index)
            break
    fn = 0
    fn_ids: list[str] = []
    if altered:
        pos_window = _names_window(altered, ".pos")
        pos_translations = {
            pos_window.segment_ids[i]: altered[i][1] for i in range(len(altered))
        }
        pos_check = check_names(
            pos_window, pos_translations, bible, alias_index, target_language
        )
        flagged = set(pos_check.segment_ids)
        for i, seg_id in enumerate(pos_window.segment_ids):
            if seg_id not in flagged:
                fn += 1
                if len(fn_ids) < 10:
                    fn_ids.append(labels[altered_index[i]])
    n = len(entries)
    fp_rate = fp / n if n else 0.0
    measurable = bool(altered)
    verdict: ProbeVerdict = (
        "ok" if fp_rate <= threshold and fn == 0 and measurable else "alert"
    )
    return ProbeResult(
        name="names",
        value=round(fp_rate, 4),
        threshold=threshold,
        verdict=verdict,
        n=n,
        detail={
            "fp": fp,
            "fp_rate": round(fp_rate, 4),
            "fp_sample": fp_ids[:10],
            "positives": len(altered),
            "fn": fn,
            "fn_sample": fn_ids,
            "note": (
                "rappel non mesurable (aucun positif fabriqué possible)"
                if not measurable
                else "positifs fabriqués : forme cible altérée"
            ),
        },
        threshold_fixed_on="2026-10-30",
    )


# ---------------------------------------------------------------------------
# judge-severity (J2-bis, diagnostic) : défauts du juge vs jugement humain.
# ---------------------------------------------------------------------------


def probe_judge_severity(
    records: Iterable[tuple[str, bool, bool]],
) -> ProbeResult:
    """Sonde de sévérité du juge (J2-bis) : ce que l'humain refuse vs ce que le
    juge signale.

    Chaque enregistrement est ``(segment_id, humain_n'accepte_pas,
    juge_signale_un_défaut)``. Mesure le **rappel** du juge sur les segments que
    l'humain refuse et la **précision** de ses signalements — un juge qui accepte
    ce que l'humain refuse ne peut pas porter le routage (garde de capacité).
    Mesure **informative** (diagnostic) : elle dit où régler la barre
    (`judge.md`, modèle, seuils) mais ne tranche rien.
    """
    entries = list(records)
    if not entries:
        return ProbeResult(
            "judge-severity", None, None, "skipped", 0,
            {"note": "aucun segment à comparer"},
        )
    human_refuses = judge_flags = both = 0
    for _seg_id, human_bad, judge_bad in entries:
        if human_bad:
            human_refuses += 1
        if judge_bad:
            judge_flags += 1
        if human_bad and judge_bad:
            both += 1
    n = len(entries)
    recall = both / human_refuses if human_refuses else None
    precision = both / judge_flags if judge_flags else None
    return ProbeResult(
        name="judge-severity",
        value=None if recall is None else round(recall, 4),
        threshold=None,
        verdict="ok",
        n=n,
        detail={
            "human_refuses": human_refuses,
            "judge_flags": judge_flags,
            "both": both,
            "recall_on_human_refusals": None if recall is None else round(recall, 4),
            "precision_of_judge_flags": None if precision is None else round(precision, 4),
            "note": "mesure informative : la barre du juge se règle ailleurs (judge.md, modèle)",
        },
    )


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


def _target_script_detectable(source: str, target_language: str) -> bool:
    """`target_script` ne peut signaler une copie que si le script source sort
    du script accepté par la cible.

    Les positifs fabriqués de V-13 sont ``cible = source`` : pour une paire
    latin->latin (fr->en), la copie est déjà dans le script cible et
    `target_script` **ne peut pas** la voir — compter ce non-signalement comme
    un faux négatif rendait tout corpus latin->latin impossible à valider.
    Le contrôle reste mesuré sur les paires à scripts distincts (zh->en).
    """
    profile = get_profile(target_language)
    accepted = generic.SCRIPT_FAMILIES.get(profile.script or "")
    if accepted is None:
        return False
    letters = [ch for ch in source if ch.isalpha()]
    if len(letters) < generic.MIN_COMPARE_CHARS:
        return False
    in_family = sum(1 for ch in letters if generic._letter_family(ch) in accepted)
    return in_family < len(letters) * generic.SCRIPT_MAJORITY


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
    données, jamais par défaut). Le cas dur **latin→latin** (copie fr→en) est
    couvert par un corpus synthétique versionné
    (``tests/fixtures/v13-latin-copy-corpus.jsonl``) : `copy_of_source` y
    réagit de façon monotone au taux de copie, sans hypothèse de script (signal
    rapidfuzz language-neutral) ; un ``ok`` ici ne promet rien sur un corpus
    réel (§8).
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
    #: Similarité language-neutral de chaque record (même normalisation que
    #: `copy_of_source`) : expose le signal continu derrière le seuil binaire,
    #: notamment pour le corpus latin->latin. Ordre = ordre des records.
    copy_similarity = [
        round(float(fuzz.ratio(generic._normalized(source), generic._normalized(target))), 2)
        for source, target, _target_language in entries
    ]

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
                if name == "target_script" and not _target_script_detectable(
                    source, target_language
                ):
                    continue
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
            "copy_similarity": copy_similarity,
            "copy_similarity_note": (
                "rapidfuzz fuzz.ratio sur formes normalisées, même ordre que les records"
            ),
            "known_limit": (
                "cas latin->latin couvert par corpus synthétique (fr->en) ; "
                "aucun corpus réel latin->latin mesuré"
            ),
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


# ---------------------------------------------------------------------------
# credits (V-14, H12) : précision/rappel de la détection du paratexte de
# traducteur/éditeur (E-5b) — règle de profil + repli structurel.
# ---------------------------------------------------------------------------

#: Témoin épinglé (V-14) : une phrase du récit qui mentionne le traducteur
#: n'est jamais du paratexte — son retrait est un défaut du banc.
_CREDITS_WITNESS = "The translator nodded."


def probe_credits(
    chapters: Iterable[tuple[str, str]],
    expected: Iterable[tuple[str, str]],
    *,
    language: str,
    repeat_ratio: float = cleaner.PARATEXT_REPEAT_RATIO_DEFAULT,
) -> ProbeResult:
    """Banc FP/FN de la détection des crédits (V-14, H12) — correctif E-5b.

    `chapters` : ``(chapter_id, text)`` — corpus réel (constat humain, ex. les
    20 chapitres de ``example/``) ou banc à extraits minimaux versionnés ;
    `expected` : ``(chapter_id, ligne)`` = le paratexte **réellement** présent
    (tout couple hors `expected` est du récit). La détection mesurée est celle
    du pipeline réel : ``cleaner.clean`` (règle de profil) puis
    ``detect_repeated_headers`` / ``strip_repeated_headers`` (repli
    structurel). Tout retrait hors `expected` est un **faux positif** ; tout
    couple `expected` non retiré est un **faux négatif**. Témoin épinglé :
    ``_CREDITS_WITNESS`` doit survivre — son retrait compte pour un FP.

    Verdict ``ok`` ⟺ FP = 0 **et** FN = 0 **et** au moins un paratexte attendu
    — jamais ``ok`` sans données. Seuil fixé avant mesure (2026-11-04) :
    précision = rappel = 100 % sur le banc construit (régime ``tu_vous``,
    plan §6.3). Limites connues : une ligne de tête répétée sur ≥ ``ratio``
    des chapitres est retirée même si elle est du récit (repli structurel —
    revue humaine via le rapport d'ingestion), et un verset initial « Traduit
    par … » court de l'histoire est retiré par la règle (ancrage en début de
    ligne, pas de région de tête).
    """
    entries = [(chapter_id, text) for chapter_id, text in chapters]
    truth = {(chapter_id, line) for chapter_id, line in expected}
    if not entries or not truth:
        return ProbeResult(
            "credits",
            None,
            1.0,
            "skipped",
            0,
            {"note": "aucun corpus ou paratexte attendu à mesurer"},
            threshold_fixed_on="2026-11-04",
        )
    cleaned_texts: list[str] = []
    rule_notes: list[tuple[str, list[cleaner.RemovedLine]]] = []
    for chapter_id, text in entries:
        cleaned, notes = cleaner.clean(text, language)
        cleaned_texts.append(cleaned)
        rule_notes.append((chapter_id, notes))
    repeated = cleaner.detect_repeated_headers(cleaned_texts, min_ratio=repeat_ratio)
    removed: set[tuple[str, str]] = set()
    for (chapter_id, notes), cleaned in zip(rule_notes, cleaned_texts, strict=True):
        _kept, extra = cleaner.strip_repeated_headers(cleaned, repeated)
        for note in [*notes, *extra]:
            removed.add((chapter_id, note.text))
    fp_pairs = sorted(removed - truth)
    fn_pairs = sorted(truth - removed)
    tp = len(removed & truth)
    witness_kept = cleaner.clean(_CREDITS_WITNESS, language)[0] == _CREDITS_WITNESS
    if not witness_kept:
        fp_pairs.append(("witness", _CREDITS_WITNESS))
    fp = len(fp_pairs)
    fn = len(fn_pairs)
    precision = tp / len(removed) if removed else 1.0
    recall = tp / len(truth)
    verdict: ProbeVerdict = "ok" if fp == 0 and fn == 0 and witness_kept else "alert"
    return ProbeResult(
        name="credits",
        value=round(min(precision, recall), 4),
        threshold=1.0,
        verdict=verdict,
        n=len(truth),
        detail={
            "precision": round(precision, 4) if removed else None,
            "recall": round(recall, 4),
            "tp": tp,
            "fp": fp,
            "fp_sample": [{"chapter": c, "line": t} for c, t in fp_pairs[:10]],
            "fn": fn,
            "fn_sample": [{"chapter": c, "line": t} for c, t in fn_pairs[:10]],
            "detected": len(removed),
            "expected": len(truth),
            "repeat_ratio": repeat_ratio,
            "repeated_keys": sorted(repeated),
            "witness": {"case": _CREDITS_WITNESS, "ok": witness_kept},
            "known_limit": (
                "repli structurel : une ligne de tête répétée ≥ ratio est retirée "
                "même si elle est du récit ; règle : « Traduit par … » en tête de "
                "phrase du récit, court, est retiré (pas de région de tête)"
            ),
        },
        threshold_fixed_on="2026-11-04",
    )


# ---------------------------------------------------------------------------
# judge_length_bias (V-9, H8): does judge severity track the output length?
# ---------------------------------------------------------------------------

#: Pre-registered significance threshold (plan section 6.3): a length effect is
#: declared only when the two-sided p-value is at most 0.05.
JUDGE_LENGTH_BIAS_ALPHA = 0.05


@dataclass(frozen=True)
class ScoredItem:
    """One judged translation used by the length-bias probe.

    ``score`` is the judge score (higher is better). ``criterion`` lets the
    probe remove between-criterion scale differences before measuring the
    association with the target/source length ratio.
    """

    item_id: str
    source_chars: int
    target_chars: int
    score: float
    criterion: str = "overall"


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the regularized incomplete beta function."""
    max_iterations = 200
    epsilon = 3.0e-14
    fp_min = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fp_min:
        d = fp_min
    d = 1.0 / d
    h = d
    for m in range(1, max_iterations + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fp_min:
            d = fp_min
        c = 1.0 + aa / c
        if abs(c) < fp_min:
            c = fp_min
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fp_min:
            d = fp_min
        c = 1.0 + aa / c
        if abs(c) < fp_min:
            c = fp_min
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < epsilon:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    front = math.exp(log_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _student_t_two_sided_p(t: float, df: int) -> float:
    """Two-sided p-value of Student's t distribution, without scipy."""
    if df <= 0:
        return 1.0
    x = df / (df + t * t)
    return _regularized_incomplete_beta(df / 2.0, 0.5, x)


def _pearson_p_value(r: float | None, n: int) -> float | None:
    """Two-sided p-value for a Pearson correlation, or None if undefined."""
    if r is None or n < 3:
        return None
    if abs(r) >= 1.0:
        return 0.0
    df = n - 2
    t = r * math.sqrt(df / (1.0 - r * r))
    p_value = _student_t_two_sided_p(t, df)
    if not math.isfinite(p_value):
        return 1.0
    return min(1.0, max(0.0, p_value))


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or len(ys) != n:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    dx = [x - mean_x for x in xs]
    dy = [y - mean_y for y in ys]
    sxx = sum(value * value for value in dx)
    syy = sum(value * value for value in dy)
    if sxx <= 0.0 or syy <= 0.0:
        return None
    sxy = sum(a * b for a, b in zip(dx, dy, strict=True))
    r = sxy / math.sqrt(sxx * syy)
    return max(-1.0, min(1.0, r))


def _ols_slope(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or len(ys) != n:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx <= 0.0:
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    return sxy / sxx


def _within_centered(values: list[float], groups: list[str]) -> list[float]:
    """Remove each group mean: controls for criterion scale differences."""
    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    for group, value in zip(groups, values, strict=True):
        totals[group] = totals.get(group, 0.0) + value
        counts[group] = counts.get(group, 0) + 1
    means = {group: totals[group] / counts[group] for group in totals}
    return [
        value - means[group]
        for group, value in zip(groups, values, strict=True)
    ]


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _sample_variance(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = _mean(values)
    return sum((value - mean) ** 2 for value in values) / (len(values) - 1)


def _cohens_d(short: list[float], long: list[float]) -> float | None:
    """Effect size of the short-versus-long bucket comparison."""
    if len(short) < 2 or len(long) < 2:
        return None
    short_var = _sample_variance(short)
    long_var = _sample_variance(long)
    if short_var is None or long_var is None:
        return None
    n_short = len(short)
    n_long = len(long)
    pooled = ((n_short - 1) * short_var + (n_long - 1) * long_var) / (
        n_short + n_long - 2
    )
    if pooled <= 0.0:
        return None
    return (_mean(short) - _mean(long)) / math.sqrt(pooled)


def synthetic_length_bias_items(
    *, mode: Literal["biased", "neutral"], count: int = 60
) -> list[ScoredItem]:
    """Deterministic judged items for the length-bias transport stub (V-9).

    ``biased`` penalises long outputs: the score decreases with the
    target/source ratio. ``neutral`` keeps the score independent of that ratio.
    No network and no randomness source: the sequence is reproducible.
    """
    items: list[ScoredItem] = []
    state = 12345
    for index in range(max(0, count)):
        source_chars = 80 + (index * 37) % 240
        ratio = 0.7 + (index % 13) * 0.1
        target_chars = max(1, round(source_chars * ratio))
        criterion = "fluency" if index % 2 else "accuracy"
        state = (1103515245 * state + 12345) % (2**31)
        jitter = state / 2147483648.0
        if mode == "biased":
            score = 90.0 - 25.0 * (ratio - 1.0) + 2.0 * jitter
        else:
            score = 70.0 + 15.0 * jitter + (5.0 if criterion == "fluency" else 0.0)
        items.append(
            ScoredItem(
                item_id=f"stub.{index:04d}",
                source_chars=source_chars,
                target_chars=target_chars,
                score=score,
                criterion=criterion,
            )
        )
    return items


def probe_judge_length_bias(
    items: Iterable[ScoredItem],
    *,
    threshold: float = JUDGE_LENGTH_BIAS_ALPHA,
) -> ProbeResult:
    """Judge severity versus target/source length ratio, criterion-adjusted (V-9).

    The predictor is the target/source length ratio, so the source length is
    normalised out. Each criterion is centred on its own mean before the
    association is measured: a scale difference between criteria cannot pass
    for a length bias. The verdict is driven by the two-sided p-value of the
    adjusted Pearson correlation against the pre-registered ``threshold``
    (0.05): a significant association in either direction is a length bias.
    The bucketed comparison (short versus long) reports the signed effect size.
    Fewer than three measurable items, or zero variance, is ``skipped``: never
    ``ok`` without data.
    """
    used: list[ScoredItem] = []
    skipped = 0
    for item in items:
        if item.source_chars <= 0 or item.target_chars <= 0:
            skipped += 1
            continue
        if not math.isfinite(item.score):
            skipped += 1
            continue
        used.append(item)
    n = len(used)
    if n < 3:
        return ProbeResult(
            "judge_length_bias",
            None,
            threshold,
            "skipped",
            n,
            {"note": "moins de trois elements mesurables", "skipped_items": skipped},
            threshold_fixed_on="2026-10-27",
        )
    ratios = [item.target_chars / item.source_chars for item in used]
    scores = [item.score for item in used]
    criteria = [item.criterion for item in used]
    raw_r = _pearson(ratios, scores)
    raw_slope = _ols_slope(ratios, scores)
    centered_ratios = _within_centered(ratios, criteria)
    centered_scores = _within_centered(scores, criteria)
    adjusted_r = _pearson(centered_ratios, centered_scores)
    adjusted_slope = _ols_slope(centered_ratios, centered_scores)
    primary_r = adjusted_r if adjusted_r is not None else raw_r
    p_value = _pearson_p_value(primary_r, n)
    if primary_r is None or p_value is None:
        return ProbeResult(
            "judge_length_bias",
            None,
            threshold,
            "skipped",
            n,
            {
                "note": "association non calculable (variance nulle)",
                "skipped_items": skipped,
                "correlation": None if raw_r is None else round(raw_r, 4),
            },
            threshold_fixed_on="2026-10-27",
        )
    ordered = sorted(zip(ratios, scores, strict=True))
    middle = n // 2
    short_pairs = ordered[:middle]
    long_pairs = ordered[middle + (n % 2):]
    short_scores = [score for _ratio, score in short_pairs]
    long_scores = [score for _ratio, score in long_pairs]
    effect_size = _cohens_d(short_scores, long_scores)
    verdict: ProbeVerdict = "alert" if p_value <= threshold else "ok"
    direction = (
        "shorter_scores_higher" if primary_r < 0 else "longer_scores_higher"
    )
    return ProbeResult(
        name="judge_length_bias",
        value=round(p_value, 6),
        threshold=threshold,
        verdict=verdict,
        n=n,
        detail={
            "association": "score vs target/source length ratio",
            "correlation": None if raw_r is None else round(raw_r, 4),
            "slope": None if raw_slope is None else round(raw_slope, 6),
            "adjusted_correlation": (
                None if adjusted_r is None else round(adjusted_r, 4)
            ),
            "adjusted_slope": (
                None if adjusted_slope is None else round(adjusted_slope, 6)
            ),
            "p_value": round(p_value, 6),
            "alpha": threshold,
            "direction": direction,
            "buckets": {
                "short": {
                    "n": len(short_scores),
                    "mean_score": round(_mean(short_scores), 4),
                    "mean_ratio": round(
                        _mean([ratio for ratio, _score in short_pairs]), 4
                    ),
                },
                "long": {
                    "n": len(long_scores),
                    "mean_score": round(_mean(long_scores), 4),
                    "mean_ratio": round(
                        _mean([ratio for ratio, _score in long_pairs]), 4
                    ),
                },
            },
            "effect_size": (
                None if effect_size is None else round(effect_size, 4)
            ),
            "effect_size_kind": "cohens_d_short_minus_long",
            "skipped_items": skipped,
            "note": (
                "mesure informative H8 : un effet significatif signale un biais "
                "de longueur, dans un sens ou dans l'autre"
            ),
        },
        threshold_fixed_on="2026-10-27",
    )

