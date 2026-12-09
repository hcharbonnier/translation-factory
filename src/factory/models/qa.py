"""QA models: deterministic checks, judge MQM grid, routing."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema


class QaCategory(StrEnum):
    # MQM grid (B-1): the six axes of the judge. The **register** (address marks,
    # tone, voice) lives in `style` - never again in `terminology` (finding A1).
    ACCURACY = "accuracy"
    TERMINOLOGY = "terminology"
    FLUENCY = "fluency"
    STYLE = "style"
    LOCALE_CONVENTION = "locale_convention"
    AUDIENCE = "audience"


class QaSeverity(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    COSMETIC = "cosmetic"


class CheckSeverity(StrEnum):
    """Gradation of deterministic checks (batch B-6).

    `blocking`: a failure triggers targeted repair.
    `warning`: visible signal (verdict `flagged`), **never** a repair -
    an uncalibrated check must not cause text to be rewritten.
    """

    BLOCKING = "blocking"
    WARNING = "warning"


class QaIssue(BaseModel):
    segment_id: str
    category: QaCategory
    severity: QaSeverity
    description: str
    # **Structural** defect mark (judge output hygiene): `True` by
    # default to stay compatible with earlier payloads that do not carry
    # the field. The judge must emit only defects (`is_defect: true`);
    # a `false` entry ("no defect", compliant point) is removed at
    # parsing (`JudgeResult`, validator below) - never by matching
    # natural-language sentences in a given language.
    is_defect: bool = True
    # Faulty excerpt quoted by the judge (batch B-1) - `None` if not provided.
    quote: str | None = None
    # B-4: `critical` retention floor - a defect reported by a
    # minority of passes is kept and marked for the dedicated
    # confirmation pass (never lost, never repaired without arbitration). The confirmation
    # decides before repair: confirmed -> kept, the mark stays;
    # disconfirmed -> fall back to `fallback_severity` or discarded (see below).
    # Internal field outside the judge schema: the model does not fill it.
    needs_confirmation: SkipJsonSchema[bool] = False
    # Level fallback (local review): the highest severity supported by a
    # **majority** of passes, when the retained severity (max) is not.
    # If the confirmation disconfirms the escalation, the defect **stays** at this level -
    # never a loss of a defect that the majority saw ("aggregation without
    # loss"). `None` = no level majority (survival by the floor
    # alone: the disconfirmation then discards the defect).
    fallback_severity: SkipJsonSchema[QaSeverity | None] = None


class ConfirmationResult(BaseModel):
    """Structured output of the confirmation pass (B-4).

    Binary verdict on a specific defect reported by a judge pass:
    `confirmed` if the defect is verifiable in the texts, otherwise `false`.
    `quote` quotes the excerpt that proves the verdict; `rationale` explains.
    """

    confirmed: bool
    quote: str | None = None
    rationale: str | None = None


class JudgeResult(BaseModel):
    issues: list[QaIssue] = Field(default_factory=list)
    confidence: float = 0.0
    notes: str | None = None

    @field_validator("issues", mode="before")
    @classmethod
    def _coerce_stringified_list(cls, value: object) -> object:
        """**Structure** tolerance (D-J15): `issues` returned serialized as a
        string (habit observed on `qwen3.8-omni-flash`, thinking on or off)
        is re-parsed into a list. Structure coercion only - the content
        of issues is never transformed (invariant 4: structured output,
        no text reconstruction); an unusable string (invalid JSON
        or too deeply nested - `RecursionError`, outside pydantic's `ValueError`
        contract) remains a validation error (-> judge retry)."""
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (json.JSONDecodeError, RecursionError) as exc:
                raise ValueError(f"issues non exploitable : {exc}") from exc
        return value

    @model_validator(mode="after")
    def _drop_non_defects(self) -> JudgeResult:
        """Defensively removes `is_defect=false` entries (judge hygiene).

        The prompt requires emitting only defects, but a model may
        return an explicit "compliant" statement. The mark is
        **structural** (boolean), never deduced from a sentence like "no
        defect": the same rule holds for all output languages. Earlier
        payloads without the field remain valid (`True` by default).
        """
        if any(not issue.is_defect for issue in self.issues):
            return self.model_copy(
                update={"issues": [issue for issue in self.issues if issue.is_defect]}
            )
        return self


class RatioCalibration(BaseModel):
    """Provenance of the effective ratio bound (B-9, three-level policy).

    - ``pair``: measured bounds of the pair (``RATIO_BOUNDS``);
    - ``online``: robust bounds derived from the median of the current window,
      threshold of ``RATIO_ONLINE_MIN_SAMPLES`` measured segments reached;
    - ``default``: generic bounds of the source's script family,
      **uncalibrated** pair (advisory signal, never blocking).

    ``bounds``: list ``[lo, hi]`` for ``online``/``default``; dictionary
    ``type -> [lo, hi]`` for ``pair`` (bounds per segment type). No
    source text is carried here: only measurements and versions.
    """

    state: Literal["pair", "online", "default"]
    samples: int
    median: float | None = None
    bounds: list[float] | dict[str, list[float]]
    source_family: str


class CheckEvidence(BaseModel):
    """Short, localized evidence of a deterministic failure (review).

    `segment_id` localizes the evidence, `kind` distinguishes a missing target form
    (`missing`) from a stray variant (`stray`). `expected` carries the form
    decided by the bible, `found` the stray token actually found. The texts
    are **short** (target form or token), never the whole segment; historical
    payloads without `evidence` remain valid.
    """

    segment_id: str
    kind: Literal["missing", "stray"]
    expected: str | None = None
    found: str | None = None


class DeterministicCheck(BaseModel):
    name: str
    passed: bool
    details: str | None = None
    # Suspicious segments (stable IDs, invariant 1) - feeds targeted repair.
    segment_ids: list[str] = Field(default_factory=list)
    # Per-segment evidence (review): short forms only, never the
    # narrative text. Empty for historical payloads.
    evidence: list[CheckEvidence] = Field(default_factory=list)
    # Gradation (batch B-6): default `blocking` = historical behavior
    # (any deterministic failure repaired); uncalibrated checks move
    # to `warning` through batch B.
    severity: CheckSeverity = CheckSeverity.BLOCKING
    # B-9: provenance of the ratio bound (advisory, never raw text).
    calibration: RatioCalibration | None = None


class RoutingDecision(StrEnum):
    ACCEPTED = "accepted"
    FLAGGED = "flagged"
    REPAIR = "repair"


class QaVerdict(BaseModel):
    segment_id: str
    decision: RoutingDecision
    deterministic: list[DeterministicCheck] = Field(default_factory=list)
    judge: JudgeResult | None = None
    repair_attempts: int = 0
    confidence: float | None = None
