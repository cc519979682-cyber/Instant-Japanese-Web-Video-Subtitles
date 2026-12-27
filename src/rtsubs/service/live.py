"""Live captions from a browser tab's own audio.

Used where pre-generation is impossible: DRM-protected video (whose stream
the app never reads), live streams, and players that hide their stream. The
extension captures the tab's sound with the user's permission and sends it
here as 16 kHz mono PCM; the desktop app's real-time pipeline turns it into
captions exactly as it does for system audio.
"""

from __future__ import annotations

import copy
import logging
from typing import Callable

import numpy as np

from ..audio.capture import AudioSource
from ..config import AppConfig
from ..pipeline import SubtitleEvent, SubtitlePipeline

log = logging.getLogger(__name__)


class PushSource(AudioSource):
    """Audio handed in from outside (the browser tab) instead of a device."""

    def __init__(self) -> None:
        super().__init__()
        self.description = "browser tab"

    def _run(self) -> None:
        self._stop.wait()

    def push(self, pcm16: bytes, shift: int = 0) -> None:
        samples = np.frombuffer(pcm16[: len(pcm16) // 2 * 2], dtype="<i2")
        self._emit(samples.astype(np.float32) / np.float32(32768 << shift))


class LiveSession:
    def __init__(self, cfg: AppConfig, target: str, spoken: str,
                 send: Callable[[dict], None]) -> None:
        cfg = copy.deepcopy(cfg)
        cfg.asr.language = spoken
        cfg.export.enabled = False
        cfg.segmenter.min_partial_ms = min(cfg.segmenter.min_partial_ms, 500)
        cfg.segmenter.partial_interval_ms = min(cfg.segmenter.partial_interval_ms, 525)
        if (spoken == "Japanese" and target == "Chinese" and
                cfg.asr.backend == "llamacpp" and cfg.translate.backend == "llamacpp"):
            # Asking the ASR for a partial with mostly pre-roll will produce
            # a clipped word. Give the first request some speech, then keep
            # the line moving. Do not delay VAD finals or change user settings.
            cfg.segmenter.min_partial_ms = 1216
            cfg.segmenter.partial_interval_ms = min(480, cfg.segmenter.partial_interval_ms)
            cfg.translate.partial_throttle_ms = min(390, cfg.translate.partial_throttle_ms)
        if spoken == "Japanese" and cfg.asr.backend == "reazon-ja":
            # Start at 160 ms of detected speech, irrespective of pre-roll.
            from ..lite import japanese_voice
            japanese_voice(cfg.vad)
            cfg.segmenter.min_partial_ms = 160
            cfg.segmenter.partial_interval_ms = 64
            cfg.segmenter.partial_speech_ms = 160
            cfg.translate.partial_throttle_ms = 84
            # A short pause triggers a reversible review, not an irrevocable
            # cut. The full VAD pause and the non-live segmenter are unchanged.
            cfg.segmenter.review_ms = 320

        if target == "original":
            cfg.overlay.live_line = "original"
            cfg.translate.backend = "passthrough"
        else:
            cfg.overlay.live_line = "translated"
            cfg.translate.target_language = target or cfg.translate.target_language
        self.source = PushSource()

        last = None

        def on_event(event: SubtitleEvent) -> None:
            nonlocal last
            item = (event.utterance_id, event.text)
            if not event.is_final and item == last:
                return
            last = None if event.is_final else item
            send({"type": "live", "id": event.utterance_id, "text": event.text,
                  "final": event.is_final,
                  "begin": round(event.start_time, 4),
                  "end": round(event.start_time + event.duration, 4)})

        self.pipeline = SubtitlePipeline(cfg, on_event=on_event, source=self.source)

    def start(self) -> None:
        if self.pipeline.cfg.asr.backend == "reazon-ja" and self.pipeline.cfg.asr.language == "Japanese":
            from ..asr.reazon import warm_opening
            warm_opening()
        self.pipeline.start()

    def push(self, pcm16: bytes, shift: int = 0) -> None:
        self.source.push(pcm16, shift)

    def stop(self) -> None:
        self.pipeline.stop()
