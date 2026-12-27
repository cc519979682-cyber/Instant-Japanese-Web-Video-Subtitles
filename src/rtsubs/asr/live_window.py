"""Small, isolated decoding state for each Japanese live stream.

Cached acoustic evidence is allowed only for a bit-identical normalized
window of this utterance. A caption draft is never used as a final result.
"""
from __future__ import annotations
import numpy as np


class AcousticWindow:
    def __init__(self):
        self.reset()
        self.hits = self.misses = 0

    def reset(self):
        self._key = self._model = None
        self._slots = []

    def begin(self, uid, model):
        if uid != self._key or model is not self._model:
            self.reset()
            self._key, self._model = uid, model
        return self

    def decode(self, audio):
        for samples, output in self._slots:
            if samples.shape == audio.shape and np.array_equal(samples, audio):
                self.hits += 1
                return output
        answer = self._model.decode(audio)
        self.misses += 1
        # First pass and four shifted alignments. The input is an immutable
        # prepared copy. Nothing survives a new utterance, seek or shutdown.
        self._slots.insert(0, (audio, answer))
        del self._slots[5:]
        return answer

