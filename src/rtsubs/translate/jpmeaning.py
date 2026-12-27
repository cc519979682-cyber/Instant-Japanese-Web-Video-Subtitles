"""Give a translation-only spelling hint for an ambiguous hiragana word.

The original Japanese caption, model confidence, timings and partials never
change here. Index the dictionary only. Do not memoize user transcripts.
"""
from functools import lru_cache
import logging
import re
import numpy as np
from ..asr import rescore

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _index(engine):
    by_sound = {}
    for word, sounds in engine.dic.items():
        if not re.fullmatch(r"[一-龥]{1,3}", word):
            continue
        for sound in sounds:
            if re.fullmatch(r"[ぁ-んァ-ヶ]{2,5}", sound):
                by_sound.setdefault(rescore._fold(sound), set()).add(word)
    return {sound: words for sound, words in by_sound.items() if len(words) > 1}


def _resolve(text, engine):
    words = _index(engine)
    e = engine.tok.encode(text)
    if len(e.ids) > 64 or engine.mask in e.ids:
        return text
    tested = 0
    for i, (lo, hi) in enumerate(e.offsets):
        sound = text[lo:hi]
        if (not sound or sound not in words or sound != e.tokens[i] or hi == len(text)
                or re.match(r"ちゃん|くん|君|さん|様|氏|[ぁぃぅぇぉっゃゅょ]", text[hi:])):
            continue
        ids = list(e.ids)
        original = ids[i]
        ids[i] = engine.mask
        logits = engine.net.run(["scores"], {
            "ids": np.array([ids], np.int64),
            "mask_index": np.array([i], np.int64)})[0][0]
        prob = np.exp(logits-logits.max())
        prob /= prob.sum()
        # The top result across the entire vocabulary must have precisely
        # this reading, be much better than the next homophone and beat
        # the original. A different pronunciation is never permitted.
        k = int(prob.argmax())
        best = engine.tok.id_to_token(k)
        if best in words[sound] and prob[k] >= .10 and prob[k] > 1.2*prob[original]:
            alt = max(prob[engine.tok.token_to_id(w)] for w in words[sound] if w != best)
            if prob[k] > 20*alt:
                return text[:lo] + best + text[hi:]
        tested += 1
        if tested >= 4:
            break
    return text


def resolve(text):
    if rescore._engine is None or len(text) < 6 or len(text) > 128:
        return text
    try:
        return _resolve(text, rescore._engine)
    except Exception:
        log.exception("Skipping unavailable Japanese word-sense scoring")
        return text

