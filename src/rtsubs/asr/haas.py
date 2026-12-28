"""Japanese browser recognizer. One resident Vulkan model or the prior CPU path."""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass

import numpy as np
from ..config import MODELS_DIR
from .speechgpu import SpeechGpu

log = logging.getLogger(__name__)
MODEL_DIR = MODELS_DIR / "haas-ja-mixed"
FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.onnx", "tokens.txt")
_load = threading.Lock()
_run = threading.Lock()
_model = None
_loading = False
_failed = False
_done = threading.Event()
_stopping = threading.Event()
_retry_after = 0.0
_STOP = re.compile(r"[。！？!?]+")
_TEXT = re.compile(r"[\wぁ-んァ-ヶ一-龥]", re.UNICODE)


@dataclass
class Reading:
    text: str
    probs: list[float]
    cuts: list[tuple[int, int]]  # character index and original sample position

    accelerated: bool = False

    def pieces(self, size):
        # Decode in context first. Then time complete sentences from token
        # boundaries. The final segment retains its original audio endpoint.
        out = []
        at = prev = 0
        for index, pos in self.cuts:
            left, right = self.text[at:index].strip(), self.text[index:].strip()
            if (pos - prev < 9600 or size - pos < 6400 or
                    not _TEXT.search(left) or not _TEXT.search(right)):
                continue
            out.append((pos, left))
            at, prev = index, pos
        if self.text[at:].strip():
            out.append((size, self.text[at:].strip()))
        return out


def _initialize():
    """Use the same Q5 acoustic model on the GPU and on CPU when possible."""
    from ..profiles import active, Plan
    global _model, _failed
    plan = active() or Plan()
    try:
        if plan.tier != "lite":
            devices = [plan.device] + (["cpu"] if plan.device != "cpu" else [])
            for device in devices:
                try:
                    worker = SpeechGpu(device=device)
                    try:
                        worker.decode(np.zeros(24000, np.float32))
                    except Exception:
                        worker.close()
                        raise
                    _model = worker
                    log.info("Haas-ja Q5 ready (%s)", device)
                    return
                except Exception as exc:
                    log.warning("Haas %s unavailable (%s)", device, type(exc).__name__)
        _failed = True  # The caller uses the bundled ReazonSpeech CPU path.
    finally:
        _done.set()


def accelerated():
    return isinstance(_model, SpeechGpu) and not _failed


def _revive(stale):
    """One fresh worker after a lost device, without blocking the live K2 path."""
    global _model
    fresh = None
    try:
        stale.close()
        if _stopping.is_set():
            return
        opts = {"device": stale.device} if hasattr(stale, "device") else {}
        fresh = SpeechGpu(**opts)
        fresh.decode(np.zeros(24000, np.float32))
        with _run:
            if _model is None and not _failed and not _stopping.is_set():
                _model, fresh = fresh, None
                log.info("Restored Japanese speech worker")
    except Exception as exc:
        log.warning("Speech recovery unavailable (%s), using local K2", type(exc).__name__)
    finally:
        if fresh is not None:
            fresh.close()


def _recover(exc):
    # Called under _run. Keep the normal CPU fallback after repeated failures.
    global _model, _retry_after
    now = time.monotonic()
    if (not isinstance(exc, (OSError, TimeoutError, RuntimeError)) or _stopping.is_set()
            or now < _retry_after or not isinstance(_model, SpeechGpu)):
        return False
    stale, _model = _model, None
    _retry_after = now + 60
    try:
        threading.Thread(target=_revive, args=(stale,), name="rtsubs-recover", daemon=True).start()
    except RuntimeError:
        _model = stale
        return False
    log.warning("Lost speech worker (%s), local K2 during recovery", type(exc).__name__)
    return True


def shutdown():
    global _model
    _stopping.set()
    with _run:
        if isinstance(_model, SpeechGpu):
            _model.close()
            _model = None


def prewarm():
    global _loading
    if _loading:
        return
    with _load:
        if not _loading:
            _loading = True
            threading.Thread(target=_initialize, name="rtsubs-haas", daemon=True).start()


def prepare(audio):
    """Normalize a copy and trim only its outer margins. Keep internal pauses."""
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    if x.size < 2000 or not np.isfinite(x).all():
        return None, 0
    peak = float(np.max(np.abs(x)))
    if peak < 1e-4:
        return None, 0
    from ..audio.quiet import lift_quiet_phrases
    x = lift_quiet_phrases(x)
    frame, padding = 320, 2560
    v = x[:x.size // frame * frame].reshape(-1, frame)
    power = np.mean(v * v, axis=1)
    active = np.flatnonzero(power > power.max() * .0004)
    if not active.size:
        return None, 0
    start = max(0, int(active[0]) - 7) * frame
    y = x[start:(int(active[-1])+8)*frame].copy()
    if y.size >= 320:
        y[:160] *= np.arange(160) / 160
        y[-160:] *= np.arange(160, 0, -1) / 160
    y *= .95 / max(1e-6, float(np.max(np.abs(y))))
    return np.pad(y, padding), start - padding


def _reading(result, offset, *, refine=False):
    text = result.text.strip()
    from .nonverbal import sound_only
    if not _TEXT.search(text) or sound_only(text):
        return Reading("", [], [])
    tokens, stamps = list(result.tokens), list(result.timestamps)
    probs, cut_times = [], []
    for i, (token, p) in enumerate(zip(tokens, np.exp(result.ys_log_probs))):
        # SentencePiece leading spaces have no acoustic confidence of their own.
        t = token.replace("▁", " ").strip()
        probs.extend([float(p)] * len(t))
        if _STOP.search(t) and i + 1 < len(stamps):
            cut_times.append(offset + int(round(stamps[i+1] * 16000)))
    if refine and len(probs) == len(text):
        from . import rescore
        text = rescore.correct(text, probs)
    marks = [m.end() for m in _STOP.finditer(text) if m.end() < len(text)]
    cuts = list(zip(marks, cut_times)) if len(marks) == len(cut_times) else []
    # Byte-fallback pieces may not be one-to-one with Unicode characters.
    if len(probs) != len(text) and probs:
        probs = [sum(probs) / len(probs)] * len(text)
    spoken = [p for ch, p in zip(text, probs) if _TEXT.match(ch)]
    if 0 < len(spoken) <= 2 and sum(spoken)/len(spoken) < .32:
        # A lone uncertain syllable over hiss is often a false positive.
        return Reading("", [], [])
    return Reading(text, probs, cuts)


def read(audio, *, final, window=None, uid=None, carry=0, previous=""):
    """None means unavailable. An empty reading means no speech."""
    global _model, _failed
    prewarm()
    if final and not _done.is_set():
        _done.wait(30.)
    if _model is None or _failed:
        return None
    x, offset = prepare(audio)
    if x is None:
        return Reading("", [], [], accelerated())
    # Protect the worker and prefer skipping a stale preview over a long queue.
    if not _run.acquire(timeout=-1 if final else (.09 if accelerated() else 0)):
        return Reading("", [], [], True) if accelerated() else None
    try:
        if accelerated():
            from .alignment import recognize, cuts_for
            try:
                engine = window.begin(uid, _model) if window is not None else _model
                pending = None
                if final and not carry and not previous and x.size <= 38400 and audio.size <= 57600:
                    from . import brief
                    pending = brief.begin(audio)
                data, off = recognize(engine, x, offset, final, refine_disagreement=final)
                if pending is not None:
                    try:
                        data = brief.check(engine, x, pending, data)
                    except (TimeoutError, RuntimeError):
                        # A timed-out worker has stale data in its pipe.
                        raise
                    except Exception as exc:
                        # Optional second opinion, never a GPU health check.
                        log.debug("brief check skipped: %s", type(exc).__name__)
                if carry and previous:
                    from .alignment import strip_carried_words
                    data = strip_carried_words(data, off, previous, carry)
                text = data["text"].strip()
                from .nonverbal import sound_only
                if not _TEXT.search(text) or sound_only(text):
                    return Reading("", [], [], True)
                return Reading(text, [], cuts_for(data, off), True)
            except Exception as exc:
                if _recover(exc):
                    return None
                log.warning("Haas stopped (%s), retry with ReazonSpeech", type(exc).__name__)
                _model.close()
                _model = None
                _done.clear()
                _failed = True
                _done.set()
        if _model is None or _failed:
            return None
        stream = _model.create_stream()
        stream.accept_waveform(16000, x)
        _model.decode_stream(stream)
        return _reading(stream.result, offset, refine=final)
    except Exception:
        _failed = True
        log.exception("Haas-ja failed, keeping fast recognizer until restart")
        return None
    finally:
        _run.release()
