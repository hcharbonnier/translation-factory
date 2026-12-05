"""Harnais d'ablation appariee deterministe (sans reseau, sans LLM).

Le module compare deux etats archives d'un pipeline **sur les memes IDs de
segment** et calcule, par metrique :

- les deltas apparies (candidat moins reference), moyenne et mediane ;
- un intervalle de confiance bootstrap apparie (percentiles 2,5 / 97,5) ;
- l'effet minimal detectable (MDE) annonce avant campagne ;
- les comptes de signe et de victoires/defaites selon le sens de la metrique ;
- un verdict qui distingue explicitement « non concluant » de « pas d'effet ».

Aucune valeur n'est inventee : un segment ou une metrique absente d'un cote
n'entre pas dans l'appariement et est comptee separement. Toutes les
iterations sont triees et le bootstrap utilise une graine fixe derivee par
metrique, donc deux executions sur les memes fichiers produisent exactement le
meme document.

Format d'entree (JSON) :

```json
{
  "label": "J3",
  "git_commit": "691e6f77a9861dfc290a787af488c6a9c3b9ddbe",
  "metric_directions": {"flagged": "lower_is_better"},
  "segments": {
    "work.c0001.s0001": {"flagged": 0, "ratio": 3.91},
    "work.c0001.s0002": {"flagged": 1, "ratio": 4.02}
  }
}
```

``segments`` accepte aussi une liste d'objets portant ``segment_id`` et un
objet ``metrics`` (ou les metriques directement). Une valeur ``null`` est une
metrique manquante, jamais un zero. Le sens par defaut est
``higher_is_better`` ; une metrique peut le surcharger via
``metric_directions`` ou via un bloc ``metrics`` (``{"ratio": {"direction":
"lower_is_better"}}``).

Les chemins d'entree sont consignes **tels que fournis** (relatifs ou absolus)
pour rester reproductibles depuis la ligne de commande ; l'identite forte d'un
etat reste son ``sha256``. Les sorties du harnais vivent sous ``artifacts/``
(ignore par git) et ne contiennent aucun secret.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

SCHEMA = "paired-ablation"
SCHEMA_VERSION = 1

DEFAULT_SEED = 20261205
DEFAULT_REPLICATES = 2000
DEFAULT_MIN_PAIRS = 2
DEFAULT_ALPHA = 0.05
DEFAULT_POWER = 0.80

HIGHER_IS_BETTER = "higher_is_better"
LOWER_IS_BETTER = "lower_is_better"
_DIRECTIONS = {HIGHER_IS_BETTER, LOWER_IS_BETTER}

#: Constantes normales (bilateral 5 %, puissance 80 %) pour le MDE apparie.
_Z_ALPHA = 1.959963984540054
_Z_POWER = 0.8416212335729143
MDE_METHOD = "paired_normal_approx_power_0.80_alpha_0.05"
CI_METHOD = "paired_bootstrap_percentile_2.5_97.5"


def _ci_method(alpha: float) -> str:
    return f"paired_bootstrap_percentile_{alpha / 2 * 100:g}_{(1 - alpha / 2) * 100:g}"


def _mde_method(alpha: float, power: float) -> str:
    return f"paired_normal_approx_power_{power:.2f}_alpha_{alpha:.2f}"


@dataclass(frozen=True)
class ArchivedState:
    """Etat archive charge : identite, empreinte et metriques par segment."""

    role: str
    label: str
    path: str
    sha256: str
    git_commit: str | None
    metric_directions: dict[str, str]
    segments: dict[str, dict[str, float]]


def _mapping(value: object, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{context} : objet JSON attendu, recu {type(value).__name__}")
    out: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError(f"{context} : cle non textuelle {key!r}")
        out[key] = item
    return out


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"valeur textuelle attendue, recu {type(value).__name__}")
    text = value.strip()
    return text or None


def _finite_float(value: object, context: str) -> float | None:
    """Convertit une valeur numerique ; ``null`` signifie « metrique absente »."""
    if value is None:
        return None
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"{context} : valeur non finie {value!r}")
        return number
    raise ValueError(f"{context} : valeur numerique attendue, recu {type(value).__name__}")


def _direction(value: object, metric: str) -> str:
    text = _optional_str(value)
    if text not in _DIRECTIONS:
        raise ValueError(
            f"metrique {metric!r} : sens invalide {value!r} "
            f"(attendu {sorted(_DIRECTIONS)})"
        )
    return text


def _parse_directions(payload: Mapping[str, Any]) -> dict[str, str]:
    directions: dict[str, str] = {}
    raw = payload.get("metric_directions")
    if raw is not None:
        for name, value in _mapping(raw, "metric_directions").items():
            directions[name] = _direction(value, name)
    raw_metrics = payload.get("metrics")
    if raw_metrics is not None:
        for name, spec in _mapping(raw_metrics, "metrics").items():
            if not isinstance(spec, dict):
                continue
            direction = spec.get("direction")
            if direction is not None:
                parsed = _direction(direction, name)
                if directions.get(name, parsed) != parsed:
                    raise ValueError(
                        f"metrique {name!r} : sens contradictoire entre "
                        "metric_directions et metrics"
                    )
                directions[name] = parsed
    return dict(sorted(directions.items()))


def _parse_segment_metrics(raw: object, segment_id: str) -> dict[str, float]:
    metrics = _mapping(raw, f"segments[{segment_id!r}]")
    parsed: dict[str, float] = {}
    for name, value in metrics.items():
        number = _finite_float(value, f"segments[{segment_id!r}].{name}")
        if number is not None:
            parsed[name] = number
    return dict(sorted(parsed.items()))


def _parse_segments(payload: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    raw = payload.get("segments")
    segments: dict[str, dict[str, float]] = {}
    if isinstance(raw, dict):
        for segment_id, metrics in raw.items():
            if not isinstance(segment_id, str) or not segment_id:
                raise ValueError(f"segment_id invalide : {segment_id!r}")
            if segment_id in segments:
                raise ValueError(f"segment_id duplique : {segment_id!r}")
            segments[segment_id] = _parse_segment_metrics(metrics, segment_id)
    elif isinstance(raw, list):
        for index, item in enumerate(raw):
            record = _mapping(item, f"segments[{index}]")
            segment_id = _optional_str(record.get("segment_id"))
            if segment_id is None:
                raise ValueError(f"segments[{index}] : segment_id manquant")
            if segment_id in segments:
                raise ValueError(f"segment_id duplique : {segment_id!r}")
            nested = record.get("metrics")
            metrics = (
                _mapping(nested, f"segments[{index}].metrics")
                if nested is not None
                else {key: value for key, value in record.items() if key != "segment_id"}
            )
            segments[segment_id] = _parse_segment_metrics(metrics, segment_id)
    else:
        raise ValueError("segments : objet ou liste attendu")
    return dict(sorted(segments.items()))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_state(
    path: Path | str,
    *,
    role: str,
    label: str | None = None,
    git_commit: str | None = None,
) -> ArchivedState:
    """Charge un etat archive JSON (lecture seule, aucune valeur inventee)."""
    state_path = Path(path)
    payload = _mapping(
        json.loads(state_path.read_text(encoding="utf-8")),
        f"etat {state_path}",
    )
    resolved_label = label or _optional_str(payload.get("label")) or state_path.stem
    resolved_commit = (
        git_commit
        or _optional_str(payload.get("git_commit"))
        or _optional_str(payload.get("commit"))
    )
    return ArchivedState(
        role=role,
        label=resolved_label,
        path=str(state_path),
        sha256=_sha256(state_path),
        git_commit=resolved_commit,
        metric_directions=_parse_directions(payload),
        segments=_parse_segments(payload),
    )


def _merge_directions(
    reference: ArchivedState, candidate: ArchivedState
) -> dict[str, str]:
    merged = dict(reference.metric_directions)
    for name, direction in candidate.metric_directions.items():
        if merged.get(name, direction) != direction:
            raise ValueError(f"metrique {name!r} : sens contradictoire entre les etats")
        merged[name] = direction
    return dict(sorted(merged.items()))


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _sample_stdev(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    average = sum(values) / len(values)
    variance = sum((value - average) ** 2 for value in values) / (len(values) - 1)
    return math.sqrt(variance)


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _round(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(value, digits)


def _metric_seed(seed: int, metric: str) -> int:
    digest = hashlib.sha256(f"{seed}:{metric}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def _bootstrap_ci(
    deltas: Sequence[float], *, metric: str, seed: int, replicates: int, alpha: float
) -> tuple[float | None, float | None]:
    if not deltas or replicates <= 0:
        return None, None
    rng = random.Random(_metric_seed(seed, metric))
    n = len(deltas)
    means: list[float] = []
    for _ in range(replicates):
        total = 0.0
        for _ in range(n):
            total += deltas[rng.randrange(n)]
        means.append(total / n)
    return _percentile(means, alpha / 2.0), _percentile(means, 1.0 - alpha / 2.0)


def _mde(deltas: Sequence[float], *, alpha: float, power: float) -> float | None:
    """MDE apparie : (z_{1-alpha/2} + z_power) * sd / sqrt(n)."""
    stdev = _sample_stdev(deltas)
    if stdev is None:
        return None
    # Les constantes ci-dessous valent pour alpha = 5 % et puissance = 80 %.
    # Pour une autre valeur, on derive les quantiles par une approximation
    # normale inverse suffisante pour un MDE annonce (jamais un test exact).
    if alpha == DEFAULT_ALPHA and power == DEFAULT_POWER:
        z_alpha, z_power = _Z_ALPHA, _Z_POWER
    else:
        z_alpha = _normal_quantile(1.0 - alpha / 2.0)
        z_power = _normal_quantile(power)
    return (z_alpha + z_power) * stdev / math.sqrt(len(deltas))


def _normal_quantile(p: float) -> float:
    """Approximation d'Acklam de la fonction de repartition normale inverse."""
    if not 0.0 < p < 1.0:
        raise ValueError("probabilite attendue dans (0, 1)")
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (
            ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
        ) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(
            ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
        ) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    q = p - 0.5
    r = q * q
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
    ) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)


def _sign_test_p_value(positive: int, negative: int) -> float:
    """Test du signe bilateral exact (approximation normale au-dela de 200)."""
    n = positive + negative
    if n == 0:
        return 1.0
    if n <= 200:
        tail = min(positive, negative)
        count: int = sum(math.comb(n, i) for i in range(tail + 1))
        p_value = 2.0 * count / float(2**n)
        return min(1.0, p_value)
    z = (abs(positive - negative) - 1.0) / math.sqrt(n)
    return min(1.0, math.erfc(z / math.sqrt(2.0)))


def _state_summary(state: ArchivedState) -> dict[str, Any]:
    metric_names = sorted(
        {name for metrics in state.segments.values() for name in metrics}
        | set(state.metric_directions)
    )
    return {
        "role": state.role,
        "label": state.label,
        "git_commit": state.git_commit,
        "path": state.path,
        "sha256": state.sha256,
        "segments": len(state.segments),
        "metrics": metric_names,
        "metric_directions": state.metric_directions,
    }


def _metric_report(
    metric: str,
    *,
    direction: str,
    reference: ArchivedState,
    candidate: ArchivedState,
    common: Sequence[str],
    seed: int,
    replicates: int,
    alpha: float,
    power: float,
    min_pairs: int,
) -> dict[str, Any]:
    reference_values: list[float] = []
    candidate_values: list[float] = []
    deltas: list[float] = []
    missing_reference = 0
    missing_candidate = 0
    for segment_id in common:
        before = reference.segments[segment_id].get(metric)
        after = candidate.segments[segment_id].get(metric)
        if before is None:
            if after is not None:
                missing_reference += 1
            continue
        if after is None:
            missing_candidate += 1
            continue
        reference_values.append(before)
        candidate_values.append(after)
        deltas.append(after - before)

    n_pairs = len(deltas)
    positive = sum(1 for delta in deltas if delta > 0)
    negative = sum(1 for delta in deltas if delta < 0)
    zero = n_pairs - positive - negative
    if direction == LOWER_IS_BETTER:
        candidate_wins, reference_wins = negative, positive
    else:
        candidate_wins, reference_wins = positive, negative

    ci_low, ci_high = _bootstrap_ci(
        deltas, metric=metric, seed=seed, replicates=replicates, alpha=alpha
    )
    mde = _mde(deltas, alpha=alpha, power=power)
    mean_delta = _mean(deltas)
    if n_pairs < min_pairs or ci_low is None or ci_high is None or mde is None:
        verdict = "insufficient_data"
    elif ci_low > 0.0 or ci_high < 0.0:
        verdict = (
            "below_mde"
            if mean_delta is not None and abs(mean_delta) < mde
            else "conclusive"
        )
    else:
        verdict = "non_conclusive"

    return {
        "metric": metric,
        "direction": direction,
        "n_pairs": n_pairs,
        "coverage_of_common": _round(
            n_pairs / len(common) if common else 0.0
        ),
        "missing_reference": missing_reference,
        "missing_candidate": missing_candidate,
        "reference": {
            "n": len(reference_values),
            "mean": _round(_mean(reference_values)),
            "median": _round(_median(reference_values)),
        },
        "candidate": {
            "n": len(candidate_values),
            "mean": _round(_mean(candidate_values)),
            "median": _round(_median(candidate_values)),
        },
        "delta": {
            "mean": _round(mean_delta),
            "median": _round(_median(deltas)),
            "stdev": _round(_sample_stdev(deltas)),
            "min": _round(min(deltas) if deltas else None),
            "max": _round(max(deltas) if deltas else None),
        },
        "ci95": {
            "low": _round(ci_low),
            "high": _round(ci_high),
            "method": _ci_method(alpha),
            "replicates": replicates,
        },
        "mde": _round(mde),
        "mde_method": _mde_method(alpha, power),
        "sign": {
            "positive": positive,
            "negative": negative,
            "zero": zero,
            "candidate_wins": candidate_wins,
            "reference_wins": reference_wins,
            "ties": zero,
            "sign_test_p_value": _round(_sign_test_p_value(positive, negative)),
        },
        "verdict": verdict,
    }


def compare_states(
    reference: ArchivedState,
    candidate: ArchivedState,
    *,
    seed: int = DEFAULT_SEED,
    replicates: int = DEFAULT_REPLICATES,
    min_pairs: int = DEFAULT_MIN_PAIRS,
    alpha: float = DEFAULT_ALPHA,
    power: float = DEFAULT_POWER,
    harness_git_commit: str | None = None,
) -> dict[str, Any]:
    """Compare deux etats apparies et retourne le rapport JSON-serialisable."""
    if replicates < 1:
        raise ValueError("replicates doit etre >= 1")
    if min_pairs < 1:
        raise ValueError("min_pairs doit etre >= 1")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha doit etre dans (0, 1)")
    if not 0.0 < power < 1.0:
        raise ValueError("power doit etre dans (0, 1)")

    reference_ids = set(reference.segments)
    candidate_ids = set(candidate.segments)
    common = sorted(reference_ids & candidate_ids)
    only_reference = sorted(reference_ids - candidate_ids)
    only_candidate = sorted(candidate_ids - reference_ids)
    directions = _merge_directions(reference, candidate)

    metric_names = sorted(
        {name for metrics in reference.segments.values() for name in metrics}
        | {name for metrics in candidate.segments.values() for name in metrics}
        | set(directions)
    )
    metrics = [
        _metric_report(
            name,
            direction=directions.get(name, HIGHER_IS_BETTER),
            reference=reference,
            candidate=candidate,
            common=common,
            seed=seed,
            replicates=replicates,
            alpha=alpha,
            power=power,
            min_pairs=min_pairs,
        )
        for name in metric_names
    ]

    union = reference_ids | candidate_ids
    manifest_inputs = [
        {
            "role": state.role,
            "label": state.label,
            "path": state.path,
            "sha256": state.sha256,
            "git_commit": state.git_commit,
            "segments": len(state.segments),
        }
        for state in (reference, candidate)
    ]
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "seed": seed,
        "replicates": replicates,
        "min_pairs": min_pairs,
        "alpha": alpha,
        "power": power,
        "reference": _state_summary(reference),
        "candidate": _state_summary(candidate),
        "coverage": {
            "common_segments": len(common),
            "only_reference_count": len(only_reference),
            "only_candidate_count": len(only_candidate),
            "only_reference": only_reference,
            "only_candidate": only_candidate,
            "jaccard": _round(len(common) / len(union) if union else 0.0),
        },
        "metrics": metrics,
        "manifest": {
            "inputs": manifest_inputs,
            "seed": seed,
            "replicates": replicates,
            "alpha": alpha,
            "power": power,
            "ci_method": _ci_method(alpha),
            "mde_method": _mde_method(alpha, power),
            "path_note": (
                "paths are recorded verbatim as supplied; sha256 is the canonical "
                "identity and output artifacts are gitignored"
            ),
            "harness_git_commit": harness_git_commit,
        },
    }


def _fmt(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def _fmt_commit(value: object) -> str:
    text = _optional_str(value)
    return f"`{text[:12]}`" if text else "-"


def render_markdown(report: Mapping[str, Any]) -> str:
    """Resume court et lisible du rapport (le JSON reste la source de verite)."""
    reference = cast(Mapping[str, Any], report["reference"])
    candidate = cast(Mapping[str, Any], report["candidate"])
    coverage = cast(Mapping[str, Any], report["coverage"])
    metrics = cast(Sequence[Mapping[str, Any]], report["metrics"])
    alpha = float(report.get("alpha", DEFAULT_ALPHA))
    power = float(report.get("power", DEFAULT_POWER))
    ci_label = f"IC{round((1.0 - alpha) * 100)}"
    lines: list[str] = [
        "# Ablation appariee deterministe",
        "",
        "Aucun appel LLM, aucun reseau : seules les metriques archivees des deux "
        "etats sont comparees, sur les memes IDs de segment.",
        "",
        "## Etats",
        "",
        "| Role | Libelle | Commit | Segments | Empreinte |",
        "|---|---|---|---:|---|",
    ]
    for state in (reference, candidate):
        lines.append(
            f"| {_fmt(state.get('role'))} | {_fmt(state.get('label'))} | "
            f"{_fmt_commit(state.get('git_commit'))} | {_fmt(state.get('segments'))} | "
            f"`{str(state.get('sha256'))[:12]}` |"
        )
    lines.extend(
        [
            "",
            f"Couverture : {_fmt(coverage.get('common_segments'))} segments communs, "
            f"{_fmt(coverage.get('only_reference_count'))} seulement reference, "
            f"{_fmt(coverage.get('only_candidate_count'))} seulement candidat "
            f"(Jaccard {_fmt(coverage.get('jaccard'))}).",
            "",
            "## Metriques appariees",
            "",
            f"Delta = candidat - reference. L'IC est un bootstrap apparie bilateral ; "
            f"le MDE est annonce avant campagne (alpha {_fmt(alpha)}, puissance "
            f"{_fmt(power)}).",
            "",
            f"| Metrique | Sens | n | Delta moyen | {ci_label} | MDE | G/P/E | "
            "Victoires/defaites | Verdict |",
            "|---|---|---:|---:|---|---:|---|---|---|",
        ]
    )
    for metric in metrics:
        sign = cast(Mapping[str, Any], metric["sign"])
        ci = cast(Mapping[str, Any], metric["ci95"])
        delta = cast(Mapping[str, Any], metric["delta"])
        lines.append(
            f"| {_fmt(metric.get('metric'))} | {_fmt(metric.get('direction'))} | "
            f"{_fmt(metric.get('n_pairs'))} | {_fmt(delta.get('mean'))} | "
            f"[{_fmt(ci.get('low'))}, {_fmt(ci.get('high'))}] | "
            f"{_fmt(metric.get('mde'))} | "
            f"{_fmt(sign.get('positive'))}/{_fmt(sign.get('negative'))}/"
            f"{_fmt(sign.get('zero'))} | "
            f"{_fmt(sign.get('candidate_wins'))}/{_fmt(sign.get('reference_wins'))} | "
            f"{_fmt(metric.get('verdict'))} |"
        )
    lines.extend(
        [
            "",
            "## Lecture",
            "",
            "- `non_conclusive` : l'IC couvre 0. Ce n'est **pas** une preuve d'absence "
            "d'effet, seulement l'absence de preuve sur cet echantillon.",
            "- `below_mde` : l'IC exclut 0 mais l'effet observe reste sous l'effet "
            "minimal detectable annonce.",
            "- `insufficient_data` : moins de paires que le minimum declare, "
            "intervalle ou MDE indisponible (par exemple une seule paire).",
            "- `conclusive` : l'IC exclut 0 et l'effet atteint le MDE.",
            "",
            "## Manifeste",
            "",
            f"- graine : {_fmt(report.get('seed'))}",
            f"- replicats bootstrap : {_fmt(report.get('replicates'))}",
            f"- alpha / puissance : {_fmt(alpha)} / {_fmt(power)}",
            f"- methode IC : {_fmt(cast(Mapping[str, Any], report['manifest']).get('ci_method'))}",
            f"- methode MDE : {_fmt(cast(Mapping[str, Any], report['manifest']).get('mde_method'))}",
            "",
            "Les chemins sont consignes tels que fournis ; le sha256 est l'identite "
            "canonique et les artefacts de sortie sont ignores par git.",
            "",
            "Entrees (chemin, sha256, commit) :",
            "",
        ]
    )
    manifest = cast(Mapping[str, Any], report["manifest"])
    for item in cast(Sequence[Mapping[str, Any]], manifest["inputs"]):
        lines.append(
            f"- **{_fmt(item.get('role'))}** `{_fmt(item.get('label'))}` : "
            f"`{_fmt(item.get('path'))}` ; sha256 `{_fmt(item.get('sha256'))}` ; "
            f"commit {_fmt_commit(item.get('git_commit'))}"
        )
    lines.append("")
    return "\n".join(lines)


def _safe_output_name(name: str) -> str:
    """Refuse tout nom qui sortirait du repertoire de sortie."""
    forbidden = set('<>:"/\\|?*\x00')
    if (
        not name
        or name in {".", ".."}
        or not name.strip()
        or any(char in forbidden for char in name)
    ):
        raise ValueError(
            "name doit etre un nom de fichier simple, sans separateur, "
            "caractere reserve ni '..'"
        )
    return name


def write_outputs(report: Mapping[str, Any], output_dir: Path | str, *, name: str) -> tuple[Path, Path]:
    """Ecrit le JSON (clefs triees, ASCII, LF) et le markdown court."""
    safe_name = _safe_output_name(name)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / f"{safe_name}.json"
    markdown_path = directory / f"{safe_name}.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    markdown_path.write_text(
        render_markdown(report) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return json_path, markdown_path


__all__ = [
    "CI_METHOD",
    "DEFAULT_ALPHA",
    "DEFAULT_MIN_PAIRS",
    "DEFAULT_POWER",
    "DEFAULT_REPLICATES",
    "DEFAULT_SEED",
    "MDE_METHOD",
    "ArchivedState",
    "compare_states",
    "load_state",
    "render_markdown",
    "write_outputs",
]
