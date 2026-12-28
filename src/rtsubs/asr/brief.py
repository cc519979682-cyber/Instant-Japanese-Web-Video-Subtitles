"""An extra acoustic check for short, disputed Japanese utterances only."""
from __future__ import annotations
import re
import time
import numpy as np
from .alignment import normalize
from .consensus import _kana, _readings
from .nonverbal import sound_only

_ANSWER = re.compile(r"(?:[うぅ]ん|ううん|はい|ええ|いいえ|いいよ|いい|いや|嫌|いやだ|嫌だ|やだ|だめ|駄目|ちがう|違う|いえ|よし)[ぁあっー]*")
_POLAR = re.compile(r"(ない|なく|ずに|だめ|駄目|ダメ|やめ|止め|嫌|いや|やだ|禁止|しろ|するな|ません|待っ|まっ[てた]|無理|むり|ちがう|違う|止ま)")
_BREAK = re.compile(r"[。！？!?].*[\wぁ-んァ-ヶ一-龥]")


def _same(a, b):
    if a == b:
        return True
    if re.fullmatch(r"[ぁ-んー]+", b):
        return any(_kana(y) == b for y in _readings().get(a, ()))
    if re.fullmatch(r"[ぁ-んー]+", a):
        return any(_kana(y) == a for y in _readings().get(b, ()))
    return False


def begin(audio):
    """Race the small CPU check with the two usual GPU passes."""
    from .reazon import _check_opening
    start = time.monotonic()
    try:
        future = _check_opening(audio)
    except RuntimeError:
        return None
    return (start, future) if future is not None else None


def check(model, prepared, pending, data):
    """The small model can support a whole reading, never invent missing words.

    Keep token timings intact for multiple clauses and carried words. Any
    replacement is a single phrase occupying exactly the same audio interval.
    No check is queued behind a previous request, or run for a live preview.
    """
    if pending is None:
        return data
    start, future = pending
    text = data["text"]
    main = _kana(normalize(text))
    if (not 1 <= len(main) <= 5
            or _BREAK.search(text) or _ANSWER.fullmatch(main) or sound_only(text)):
        return data
    try:
        budget = max(0., min(.009, .040 - (time.monotonic() - start)))
        quick, scores = future.result(timeout=budget)
    except Exception:
        future.cancel()
        return data
    also = _kana(normalize(quick))
    if not scores or not also or _same(main, also):
        return data
    score = float(np.mean(scores))
    if not np.isfinite(score) or score < .63 or sound_only(quick) or _ANSWER.fullmatch(also) or _BREAK.search(quick):
        return data
    # Never decide a yes/no response or change negation from a guess.
    if _POLAR.findall(main) != _POLAR.findall(also) or len(also) < 2 or len(also) > 7:
        return data
    if abs(len(also)-len(main)) > 2 or (len(main) > 3 and score < .78):
        return data
    # Check one time-expanded copy. No audio, timing or partial is stretched
    # in the player. Only change text if both models support the same reading.
    from ..audio.dsp import resample
    slower = resample(prepared, 16000, 17600)
    trial = model.decode(slower)["text"].strip()
    third = _kana(normalize(trial))
    if (not third or sound_only(trial) or _BREAK.search(trial) or _same(third, main)
            or _POLAR.findall(third) != _POLAR.findall(main)
            or _ANSWER.fullmatch(third) or not _same(third, also)):
        return data
    return {"text": trial, "tokens": []}
