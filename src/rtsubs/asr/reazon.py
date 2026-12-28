"""Local Japanese transducer. Fast Japanese drafts with a separate local second pass."""
from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
import logging
import re
import threading
import time
import numpy as np
from .base import AsrBackend, Transcript
from .nonverbal import sound_only
from ..lite import ASR_DIR, WEIGHTS

log = logging.getLogger(__name__)
_lock = threading.RLock()
_run = threading.Lock()
_recognizer = None
_legacy = None
_legacy_lock = threading.Lock()
_opening = ThreadPoolExecutor(1, thread_name_prefix="rtsubs-onset")
_pending = None
_pending_lock = threading.Lock()
_TERMINAL = re.compile(r"(?:です|でした|ます|ません|ました|ください|でしょう|ですね|ですよ|ますよ|だった|だよ|だね|なのか|なんだ|だろう|だろ|ますか|ですか|ないで|ありがとう|ございます|ましょう|なさい|すみません|んです|なんです|だもん|ですねえ|ませんか)$")


def recognizer():
    global _recognizer
    with _lock:
        if _recognizer is None:
            started = time.perf_counter()
            import sherpa_onnx
            enc, dec, join, tok = [str(ASR_DIR / n) for n in WEIGHTS]
            _recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=enc, decoder=dec, joiner=join, tokens=tok,
                num_threads=4, sample_rate=16000, decoding_method="modified_beam_search",
                max_active_paths=4, provider="cpu")
            log.info("Japanese INT8 recognizer ready in %.3f s", time.perf_counter() - started)
        return _recognizer


def warm_opening():
    """Prepare the small CPU model for early drafts and brief final checks."""
    global _pending
    if _recognizer is not None:
        return
    def start():
        try:
            recognizer()
            from .consensus import _readings
            _readings()
        except Exception as exc:
            log.warning("Opening check unavailable (%s)", type(exc).__name__)
    with _pending_lock:
        if _pending is None:
            _pending = _opening.submit(start)


def _check_opening(audio):
    global _pending
    def quick():
        scores = []
        return _decode(audio, scores), scores
    # A previous tab may have submitted a check. Never build an audio backlog.
    with _pending_lock:
        if _recognizer is None or (_pending and not _pending.done()):
            return None
        _pending = _opening.submit(quick)
        return _pending


def _other_language(cfg):
    """The original multilingual worker starts only on auto-detect or non-Japanese audio."""
    from ..profiles import active
    plan = active()
    if not plan or not plan.multilingual:
        raise RuntimeError("请在听幕控制台启用多语言识别包，或切回日语")
    global _legacy
    with _legacy_lock:
        if _legacy is None:
            from ..servers import ServerManager
            from ..config import AppConfig
            from .llamacpp import LlamaCppAsr
            c = AppConfig()
            c.asr = copy.deepcopy(cfg)
            c.asr.backend = "llamacpp"
            c.translate.backend = "passthrough"
            mgr = ServerManager()
            try:
                mgr.ensure(c)
                _legacy = (mgr, c, LlamaCppAsr(c.asr))
            except Exception:
                mgr.stop(c)
                raise
        return _legacy[2]


def shutdown():
    global _legacy
    from . import haas
    haas.shutdown()
    _opening.shutdown(wait=False, cancel_futures=True)
    with _legacy_lock:
        if _legacy is not None:
            mgr, c, backend = _legacy
            _legacy = None
            try:
                backend.close()
            finally:
                mgr.stop(c)


def _decode(x, scores=None):
    if x.size < 2000:
        return ""
    rec = recognizer()
    with _run:
        stream = rec.create_stream()
        stream.accept_waveform(16000, np.ascontiguousarray(x, dtype=np.float32))
        rec.decode_stream(stream)
        if scores is not None:
            scores.extend(np.exp(stream.result.ys_log_probs).tolist())
        return stream.result.text.strip(" \n\t《》〈〉「」『』")


def _breaks(x):
    """Return candidate *internal* word breaks with speech on both sides."""
    frame = 320
    if x.size < 24000:
        return
    frames = x[:x.size // frame * frame].reshape(-1, frame)
    power = np.mean(frames * frames, axis=1)
    quiet = power < min(5e-5, power.max() * 0.0016)
    edges = np.diff(np.concatenate(([False], quiet, [False])).astype(np.int8))
    active = np.cumsum(~quiet)
    for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        if (b-a >= 12 and active[a] >= 25 and active[-1]-active[b-1] >= 14
                and np.count_nonzero(power[b:] > power.max()*0.004) >= 6):
            yield int((a+b)//2 * frame)


def _parts(x, final, depth=0):
    # Some models collapse separate sentences on either side of a long pause.
    # Split only when the preceding audio itself ends in a complete clause.
    if depth < 3:
        for pos in list(_breaks(x))[:3]:
            prior = _decode(x[:pos])
            if len(prior) >= 3 and _TERMINAL.search(prior):
                yield pos, prior + ("？" if prior.endswith("か") else "。")
                for end, text in _parts(x[pos:], final, depth+1):
                    yield pos+end, text
                return
    if final:
        # Add a short neutral tail when speech reaches the end of a packet.
        # Do not extend an existing long VAD tail. Give clipped onsets context.
        clipped = len(x) >= 4096 and np.max(np.abs(x[:4096])) > 0.06
        has_tail = len(x) > 0 and np.max(np.abs(x[-6144:])) < 0.03
        # For a clipped onset, move the padding to the front if a tail exists.
        text = _decode(np.pad(x, (1536 if clipped else 0,
                                  0 if clipped and has_tail else 3840)))
    else:
        text = _decode(x)
    if text:
        if final and len(text) >= 3 and _TERMINAL.search(text):
            text += "？" if text.endswith("か") else "。"
        yield x.size, text


class ReazonAsr(AsrBackend):
    name = "reazon-ja"

    def __init__(self, cfg):
        self.cfg = cfg
        from .live_window import AcousticWindow
        self._window = AcousticWindow()
        self._carry_text = ""

    def close(self):
        self._window.reset()
        self._carry_text = ""

    def health(self):
        from . import haas
        haas.prewarm()
        haas._done.wait(30.)
        if haas.accelerated():
            warm_opening()
            return True, "Haas-ja 1.0 Q5, " + getattr(haas._model, "device", "auto")
        recognizer()
        return True, "ReazonSpeech K2, CPU"

    def fragments(self, audio, *, previous="", carry=0):
        from . import haas
        reading = haas.read(audio, final=True, previous=previous, carry=carry)
        if reading is None:
            return [(t, s) for t, s in _parts(audio, True) if not sound_only(s)]
        return [(t, s) for t, s in reading.pieces(audio.size) if not sound_only(s)]

    def live_draft(self, segment, draft):
        from . import haas
        started = time.perf_counter()
        audio = segment.audio
        if segment.review:
            # Full alignment and translation at the short pause, still a
            # draft. Sessions never share PCM or unfinished recognitions.
            if not haas.accelerated():
                return Transcript(text="", language="Japanese")
            reading = haas.read(audio, final=True, window=self._window,
                                uid=segment.utterance_id, carry=segment.carry_samples,
                                previous=self._carry_text)
            text = reading.text if reading is not None else ""
            # Unconfirmed sighs and short fragments should not displace a
            # stable caption. The real final still examines all the audio.
            word = text.strip(" 。、!?！？")
            if len(word) < 3 and (draft.uid != segment.utterance_id or word != draft.visible):
                text = ""
            elif text and draft.uid == segment.utterance_id:
                draft.visible = word
            return Transcript(text="" if sound_only(text) else text, language="Japanese",
                              latency=time.perf_counter()-started)
        future = None
        if (haas.accelerated() and segment.duration < 1.9 and
                (draft.uid != segment.utterance_id or not draft.visible)):
            future = _check_opening(audio)
        reading = haas.read(audio, final=False, window=self._window,
                            uid=segment.utterance_id, carry=segment.carry_samples,
                            previous=self._carry_text)
        if reading is not None and reading.accelerated:
            candidate, scores = "", []
            if future is not None:
                try:
                    budget = max(0., min(.009, .033 - (time.perf_counter() - started)))
                    candidate, scores = future.result(timeout=budget)
                except Exception:
                    # A late cross-check cannot block or erase a Vulkan result.
                    future.cancel()
            text = draft.flow(segment.utterance_id, reading.text,
                              segment.duration, segment.trailing_quiet_ms,
                              candidate, scores)
            return Transcript(text="" if sound_only(text) else text, language="Japanese",
                              latency=time.perf_counter()-started)
        quick, probs = "", []
        if reading is None or segment.duration < 1.85:
            if segment.trailing_quiet_ms >= 160 and segment.duration <= 2.4:
                audio = np.pad(audio, (0, 10240))
            quick = _decode(audio, probs)
        text = draft.update(segment.utterance_id, quick, probs,
                            None if reading is None else reading.text,
                            [] if reading is None else reading.probs,
                            segment.duration, segment.trailing_quiet_ms)
        return Transcript(text="" if sound_only(text) else text, language="Japanese",
                          latency=time.perf_counter()-started)

    def finish_live(self, segment):
        try:
            out = self.transcribe(segment.audio, language="Japanese",
                                  live_id=segment.utterance_id, carry=segment.carry_samples)
            self._carry_text = out.text if segment.forced else ""
            return out
        finally:
            self._window.reset()

    def transcribe(self, audio, language="", context="", *, partial=False, live_id=None, carry=0):
        if language != "Japanese":
            return _other_language(self.cfg).transcribe(audio, language=language, context=context)
        from . import haas
        start = time.perf_counter()
        scores = []
        if live_id is None:
            reading = haas.read(audio, final=not partial)
        else:
            reading = haas.read(audio, final=True, window=self._window, uid=live_id,
                                previous=self._carry_text, carry=carry)
        if reading is not None:
            text, scores = reading.text, reading.probs
        elif partial and audio.size <= 32000:
            text = _decode(audio, scores)
        else:
            text = "".join(t for _, t in _parts(audio, not partial))
        if sound_only(text):
            text, scores = "", []
        out = Transcript(text=text, language="Japanese", latency=time.perf_counter()-start)
        out.token_probs = scores
        return out

