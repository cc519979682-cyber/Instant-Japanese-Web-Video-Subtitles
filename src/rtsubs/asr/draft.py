"""Publish a stable prefix while the full utterance is still being spoken."""
from __future__ import annotations
from os.path import commonprefix


class StableDraft:
    def __init__(self):
        self.uid = None
        self.previous = ""
        self.visible = ""
        self.prior = ""

    def next(self, uid, text, duration, probabilities=()):
        if uid != self.uid:
            self.uid = uid
            self.previous = self.visible = self.prior = ""
        candidate = commonprefix([self.previous, text]).strip()
        repeated = text == self.previous == self.prior
        self.prior, self.previous = self.previous, text
        if len(candidate) < 2 or candidate == self.visible:
            return ""
        if self.visible and len(candidate) <= len(self.visible):
            return ""
        # Suppress a cut-off kana or a single unconfirmed syllable.
        if candidate.endswith(("っ", "ッ")) or (candidate.endswith("ー") and candidate != text):
            return ""
        if len(candidate) == 2 and len(text) >= 3 and text[2] in "はをがにでとなのも":
            return ""
        if (len(candidate) == 2 and len(text) >= 3 and "\u4e00" <= text[2] <= "\u9fff"
                and candidate[-1] not in "はのをも"):
            return ""
        if len(candidate) < 3 and all("ぁ" <= ch <= "ん" for ch in candidate):
            return ""
        if len(candidate) == 2 and candidate[-1] in "はのをも":
            if not ("\u4e00" <= candidate[0] <= "\u9fff" and
                    (repeated or len(text) > 2) and not self.visible):
                return ""
            candidate = candidate[0]
        if (len(candidate) < 3 or candidate != text) and all("ァ" <= ch <= "ヶ" for ch in candidate):
            return ""
        observed = probabilities[:len(candidate)]
        if observed and (sum(observed)/len(observed) < (.46 if repeated else .65) or
                         (len(candidate) < 4 and candidate != text and min(observed) < .58)):
            return ""
        self.visible = candidate
        return candidate

