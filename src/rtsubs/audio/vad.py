"""Voice activity detection.

Two engines with the same interface:

``SileroVad``
    ONNX Silero VAD v5. Far better at ignoring music and background noise,
    which matters a lot when the source is system loopback audio. Needs
    ``models/silero_vad.onnx`` (~2 MB) and ``onnxruntime``.

``EnergyVad``
    RMS threshold with hysteresis. No model file, no extra dependency. Good
    enough for clean speech, poor on noisy or musical sources.

Both consume fixed 32 ms frames (512 samples at 16 kHz) and return a speech
probability in [0, 1].
"""

from __future__ import annotations

import logging
import threading
from functools import lru_cache
from abc import ABC, abstractmethod
from pathlib import Path

import numpy as np

from ..config import ENGINE, SAMPLE_RATE, VadConfig
from . import dsp

log = logging.getLogger(__name__)

#: Silero v5 requires exactly 512 samples per call at 16 kHz.
FRAME_SAMPLES = 512
FRAME_MS = FRAME_SAMPLES * 1000 // SAMPLE_RATE  # 32 ms
#: Trailing samples of the previous frame that Silero v5 expects prepended.
_CONTEXT_SAMPLES = 64

SILERO_MODEL_PATH = ENGINE / "silero_vad.onnx"


class Vad(ABC):
    name = "vad"

    @abstractmethod
    def probability(self, frame: np.ndarray) -> float:
        """Speech probability for one ``FRAME_SAMPLES``-long frame."""

    def reset(self) -> None:
        """Clear any recurrent state between utterances."""


class EnergyVad(Vad):
    """RMS threshold with a hysteresis band to avoid chattering."""

    name = "energy"

    def __init__(self, threshold_dbfs: float = -42.0, hysteresis_db: float = 6.0):
        self.threshold_dbfs = threshold_dbfs
        self.hysteresis_db = hysteresis_db
        self._active = False
        # Tracks the noise floor so the VAD adapts to quiet or loud sources.
        self._floor_dbfs = threshold_dbfs - 10.0

    def probability(self, frame: np.ndarray) -> float:
        level = dsp.dbfs(frame)

        # Slowly track the floor upward, quickly downward.
        if level < self._floor_dbfs:
            self._floor_dbfs += (level - self._floor_dbfs) * 0.25
        else:
            self._floor_dbfs += (level - self._floor_dbfs) * 0.002

        gate = max(self.threshold_dbfs, self._floor_dbfs + 8.0)
        on_threshold = gate
        off_threshold = gate - self.hysteresis_db

        if self._active:
            self._active = level > off_threshold
        else:
            self._active = level > on_threshold
        return 1.0 if self._active else 0.0

    def reset(self) -> None:
        self._active = False


_session_lock = threading.Lock()


@lru_cache(maxsize=2)
def _shared_silero(path, modified_ns, size):
    # ORT Run is thread-safe. Only the static graph is shared; VAD history,
    # input/output tensors, context and gain all belong to one audio stream.
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
    log.info("Silero VAD graph loaded from %s", path)
    return session


class SileroVad(Vad):
    """Silero VAD v5 through onnxruntime (CPU -- the model is tiny)."""

    name = "silero"

    def __init__(self, model_path: Path | None = None):
        model_path = model_path or SILERO_MODEL_PATH
        try:
            stat = model_path.stat()
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Silero VAD model not found at {model_path}. "
                "Run scripts/download_models.ps1 -VadOnly, or set vad.engine "
                'to "energy".'
            )

        with _session_lock:
            self._session = _shared_silero(model_path.absolute(), stat.st_mtime_ns, stat.st_size)
        self._input_names = {i.name for i in self._session.get_inputs()}
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT_SAMPLES, dtype=np.float32)

    def probability(self, frame: np.ndarray) -> float:
        x = np.asarray(frame, dtype=np.float32).reshape(-1)
        if x.size != FRAME_SAMPLES:
            # Pad or trim so a partial trailing frame is still usable.
            padded = np.zeros(FRAME_SAMPLES, dtype=np.float32)
            n = min(FRAME_SAMPLES, x.size)
            padded[:n] = x[:n]
            x = padded

        # Silero v5 must see the last 64 samples of the previous frame in
        # front of the current one (576 samples in total), exactly as the
        # reference OnnxWrapper does. Without it the model still runs, but
        # scores real speech at ~0.1 -- so nothing is ever detected.
        model_input = np.concatenate([self._context, x]).reshape(1, -1)
        self._context = x[-_CONTEXT_SAMPLES:].copy()

        feeds: dict[str, np.ndarray] = {"input": model_input, "sr": self._sr}
        if "state" in self._input_names:
            feeds["state"] = self._state

        outputs = self._session.run(None, feeds)
        if len(outputs) > 1:
            self._state = outputs[1]
        return float(np.asarray(outputs[0]).reshape(-1)[0])

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT_SAMPLES, dtype=np.float32)


class AdaptiveSpeechVad(Vad):
    """Lift soft sources on the Silero branch only. Do not touch playback or ASR."""
    name = "silero"

    def __init__(self, inner, boost=32):
        self.inner = inner
        self.boost = boost
        self._peak = self._recent = 0.0
        self._best = self._run = self._best_run = 0

    def probability(self, frame):
        # For dialogue recover smoothly from a loud syllable or breath
        # in about 250 ms. A two-speed switch can miss the following words
        # or bring up the noise floor abruptly. Other profiles are unchanged.
        peak = float(np.max(np.abs(frame)))
        if self.boost == 128:
            self._peak = level = max(peak, self._peak * .88)
        else:
            self._peak = max(peak, self._peak * .96)
            self._recent = max(peak, self._recent * .49)
            level = self._peak
            if self._recent < .0032 and self._recent < .10 * self._peak:
                level = self._recent
        if 1e-5 < level < .12:
            limit = 384 if self.boost == 128 and level < .001 else self.boost
            frame = frame * min(limit, .12 / level)
        p = self.inner.probability(frame)
        self._run = self._run + 1 if p >= .36 else 0
        self._best_run = max(self._best_run, self._run)
        self._best = max(self._best, p)
        return p

    def short_speech(self):
        return ((self._best >= .72 and self._best_run >= 3)
                or (self._best >= .55 and self._best_run >= 5))

    def reset_evidence(self):
        self._best = self._run = self._best_run = 0

    def reset(self):
        self._peak = self._recent = 0.0
        self.reset_evidence()
        self.inner.reset()




def create_vad(cfg: VadConfig) -> Vad:
    """Build the configured VAD, falling back to energy when Silero is absent."""
    if cfg.engine in ("silero", "auto"):
        try:
            vad = SileroVad()
            return AdaptiveSpeechVad(vad, getattr(cfg, "boost", 32)) if getattr(cfg, "adapt_quiet_ja", False) else vad
        except Exception as exc:
            if cfg.engine == "silero":
                raise
            log.warning("Silero VAD unavailable (%s); using energy VAD", exc)
    return EnergyVad(threshold_dbfs=cfg.energy_dbfs)
