"""Quality-estimation backends for the QE-1 prototype.

The neural backend is MetricX-24-Hybrid-Large (Apache-2.0), used in its
reference-free (QE) mode. Dependencies are optional and imported lazily so the
offline heuristic backend and the tests do not need PyTorch.

COMETKiwi is deliberately not implemented: its weights are CC-BY-NC-SA-4.0,
which is not compatible with an unrestricted production pipeline. Reference-
based COMET (Apache-2.0) is not usable here because no reference translation is
available for reference-free triage.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

METRICX_MODEL_DEFAULT = "google/metricx-24-hybrid-large-v2p6-bfloat16"
METRICX_TOKENIZER_DEFAULT = "google/mt5-large"
METRICX_LICENSE = "Apache-2.0"
METRICX_SCORE_TOKEN_ID = 250089
METRICX_MODEL_SIZE_GB = 2.29

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f]")


class BackendUnavailable(RuntimeError):
    """The optional backend dependencies or model files are not available."""


class BackendExecutionError(RuntimeError):
    """The backend was loaded but inference failed (for example, OOM)."""


class QEBackend(Protocol):
    name: str
    model_id: str | None
    license: str

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]: ...


@dataclass(frozen=True)
class FixedBackend:
    """Deterministic scores, used only by tests."""

    values: tuple[float, ...]
    name: str = "fixed"
    model_id: str | None = None
    license: str = "test-only"

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        if len(pairs) != len(self.values):
            raise ValueError(
                f"fixed backend has {len(self.values)} scores for {len(pairs)} pairs"
            )
        return list(self.values)


class HeuristicBackend:
    """Offline reference-free baseline, not a neural QE instrument.

    The score is an error score in [0, 25]: 0 is a clean translation, 25 is a
    clear failure. It combines residual source-script characters, a missing
    target script, a copied source, and a broad length-ratio bound. This is a
    null baseline for the harness and for tests; it is not reported as QE-1.
    """

    name = "heuristic"
    model_id: str | None = None
    license = "project-internal"

    def score_pair(self, source: str, target: str) -> float:
        if not target.strip():
            return 25.0
        if target.strip() == source.strip():
            return 25.0
        length = max(1, len(target))
        cjk_fraction = len(CJK_RE.findall(target)) / length
        latin_fraction = len(LATIN_RE.findall(target)) / length
        missing_target_script = 1.0 if latin_fraction < 0.05 and cjk_fraction < 0.05 else 0.0
        ratio = len(target) / max(1, len(source))
        ratio_penalty = 1.0 if ratio < 0.25 or ratio > 4.0 else 0.0
        error = max(cjk_fraction, missing_target_script, ratio_penalty)
        return max(0.0, min(25.0, 25.0 * error))

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        return [self.score_pair(source, target) for source, target in pairs]


class MetricXBackend:
    """Reference-free MetricX-24 backend.

    The checkpoint is loaded lazily on the first ``score`` call. The model is a
    regression mT5: the input is ``source: ... candidate: ...`` with the EOS
    token removed, and the prediction is the logit of the ``<extra_id_10>``
    token clipped to [0, 25]. Lower scores are better.
    """

    name = "metricx"
    license = METRICX_LICENSE

    def __init__(
        self,
        *,
        model_id: str = METRICX_MODEL_DEFAULT,
        tokenizer_id: str = METRICX_TOKENIZER_DEFAULT,
        device: str = "auto",
        dtype: str = "auto",
        max_input_length: int = 512,
        batch_size: int = 4,
        cache_dir: str | None = None,
    ) -> None:
        if max_input_length < 16:
            raise ValueError("max_input_length must be at least 16")
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self.model_id: str | None = model_id
        self.tokenizer_id = tokenizer_id
        self.requested_device = device
        self.requested_dtype = dtype
        self.max_input_length = max_input_length
        self.batch_size = batch_size
        self.cache_dir = cache_dir
        self._torch: Any | None = None
        self._tokenizer: Any | None = None
        self._model: Any | None = None
        self._device: str | None = None
        self._dtype: Any | None = None
        self._vram_peak_gb: float | None = None

    @staticmethod
    def available() -> bool:
        try:
            importlib.import_module("torch")
            importlib.import_module("transformers")
            importlib.import_module("sentencepiece")
        except ImportError:
            return False
        return True

    def _resolve_device(self, torch: Any) -> str:
        if self.requested_device == "auto":
            return "cuda" if torch.cuda.is_available() else "cpu"
        if self.requested_device == "cuda" and not torch.cuda.is_available():
            raise BackendUnavailable("CUDA requested but torch.cuda.is_available() is false")
        return self.requested_device

    def _resolve_dtype(self, torch: Any) -> Any:
        if self.requested_dtype == "auto":
            if self.model_id is not None and "bfloat16" in self.model_id:
                return torch.bfloat16
            return torch.float32
        mapping = {
            "bfloat16": torch.bfloat16,
            "float16": torch.float16,
            "float32": torch.float32,
        }
        if self.requested_dtype not in mapping:
            raise ValueError(f"unknown dtype: {self.requested_dtype}")
        return mapping[self.requested_dtype]

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            torch = importlib.import_module("torch")
            transformers = importlib.import_module("transformers")
            importlib.import_module("sentencepiece")
        except ImportError as exc:
            raise BackendUnavailable(
                "MetricX needs torch, transformers and sentencepiece. Install the "
                "optional evaluation dependencies with: "
                "uv pip install -r eval/qe1/requirements-metricx.txt"
            ) from exc
        device = self._resolve_device(torch)
        dtype = self._resolve_dtype(torch)
        if self.model_id is None:
            raise BackendUnavailable("MetricX model_id is not configured")
        try:
            tokenizer = transformers.AutoTokenizer.from_pretrained(
                self.tokenizer_id, cache_dir=self.cache_dir
            )
            model = transformers.AutoModelForSeq2SeqLM.from_pretrained(
                self.model_id, torch_dtype=dtype, cache_dir=self.cache_dir
            )
        except OSError as exc:
            raise BackendUnavailable(
                f"could not load the MetricX model or tokenizer: {exc}"
            ) from exc
        model.to(device)
        model.eval()
        self._torch = torch
        self._tokenizer = tokenizer
        self._model = model
        self._device = device
        self._dtype = dtype

    def _encode_batch(self, torch: Any, texts: Sequence[str]) -> tuple[Any, Any]:
        tokenizer = self._tokenizer
        if tokenizer is None:
            raise BackendUnavailable("tokenizer is not loaded")
        rows: list[list[int]] = []
        for text in texts:
            encoded = tokenizer(
                text,
                max_length=self.max_input_length,
                truncation=True,
                padding=False,
            )
            input_ids = list(encoded["input_ids"])
            if (
                input_ids
                and tokenizer.eos_token_id is not None
                and input_ids[-1] == tokenizer.eos_token_id
            ):
                input_ids = input_ids[:-1]
            if not input_ids:
                input_ids = [tokenizer.pad_token_id or 0]
            rows.append(input_ids)
        width = max(len(row) for row in rows)
        pad_id = tokenizer.pad_token_id or 0
        input_ids_tensor = torch.tensor(
            [row + [pad_id] * (width - len(row)) for row in rows], dtype=torch.long
        )
        attention_mask = torch.tensor(
            [[1] * len(row) + [0] * (width - len(row)) for row in rows],
            dtype=torch.long,
        )
        return input_ids_tensor, attention_mask

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        if not pairs:
            return []
        self._load()
        torch = self._torch
        model = self._model
        if torch is None or model is None:
            raise BackendUnavailable("MetricX model is not loaded")
        device = self._device or "cpu"
        scores: list[float] = []
        for start in range(0, len(pairs), self.batch_size):
            batch = pairs[start : start + self.batch_size]
            texts = [
                f"source: {source} candidate: {target}" for source, target in batch
            ]
            input_ids, attention_mask = self._encode_batch(torch, texts)
            decoder_input_ids = torch.zeros(
                (len(batch), 1), dtype=torch.long, device=device
            )
            try:
                with torch.no_grad():
                    output = model(
                        input_ids=input_ids.to(device),
                        attention_mask=attention_mask.to(device),
                        decoder_input_ids=decoder_input_ids,
                    )
            except RuntimeError as exc:
                raise BackendExecutionError(
                    f"MetricX inference failed: {exc}"
                ) from exc
            logits = output.logits[:, 0, METRICX_SCORE_TOKEN_ID]
            batch_scores = torch.clamp(logits, 0, 25).float().cpu().tolist()
            scores.extend(float(value) for value in batch_scores)
        if torch.cuda.is_available():
            self._vram_peak_gb = float(torch.cuda.max_memory_allocated() / 1e9)
        return scores

    def model_info(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "model_id": self.model_id,
            "tokenizer_id": self.tokenizer_id,
            "license": self.license,
            "model_size_gb": METRICX_MODEL_SIZE_GB,
            "max_input_length": self.max_input_length,
            "batch_size": self.batch_size,
            "device": self._device or self.requested_device,
            "dtype": str(self._dtype),
            "vram_peak_gb": self._vram_peak_gb,
        }


def backend_info(backend: QEBackend) -> dict[str, Any]:
    if isinstance(backend, MetricXBackend):
        return backend.model_info()
    return {
        "backend": backend.name,
        "model_id": backend.model_id,
        "license": backend.license,
        "model_size_gb": None,
        "device": None,
        "dtype": None,
        "vram_peak_gb": None,
    }
