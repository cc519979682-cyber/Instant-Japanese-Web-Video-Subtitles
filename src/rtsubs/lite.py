"""Japanese browser defaults. Each service instance owns a single model profile."""
from __future__ import annotations

import copy
import logging
import threading

from .config import MODELS_DIR
from .profiles import active, Plan

ASR_ID = "reazon-ja"
WEIGHTS = ("encoder-epoch-99-avg-1.int8.onnx", "decoder-epoch-99-avg-1.int8.onnx",
           "joiner-epoch-99-avg-1.int8.onnx", "tokens.txt")
ASR_DIR = MODELS_DIR / "k2-jp"
log = logging.getLogger(__name__)


def browser_profile(cfg, plan=None):
    plan = plan or active() or Plan()
    cfg = copy.deepcopy(cfg)
    cfg.asr.backend = ASR_ID
    cfg.asr.language = "Japanese"
    cfg.translate.backend = "llamacpp"
    cfg.translate.target_language = "Chinese"
    cfg.translate.model = plan.model
    cfg.translate.temperature = 0.0
    cfg.translate.max_tokens = 160
    cfg.vad.min_silence_ms = 1050
    cfg.vad.speech_pad_ms = 480
    return cfg


def warm_recognizer():
    def load():
        try:
            from .asr import haas
            haas.prewarm()
            from .asr.reazon import warm_opening
            warm_opening()
        except Exception:
            log.exception("Japanese recognizer prewarm failed")
    threading.Thread(target=load, name="mimicue-jp-load", daemon=True).start()


def japanese_voice(voice):
    voice.adapt_quiet_ja = True
    voice.align_carry = True
    voice.boost = 128
    if voice.threshold == .5:
        voice.threshold = .36
    if voice.min_silence_ms == 1050:
        voice.min_silence_ms = 1152
        voice.long_phrase_silence_ms = 896
    if voice.speech_pad_ms == 480:
        voice.speech_pad_ms = 544
