"""Early consensus is local to one live stream and resets between utterances."""
from os.path import commonprefix
from functools import lru_cache
import json
import re
from pathlib import Path
from .draft import StableDraft

_END = " \n\t、。？！…,.!?「」『』"
_PARTICLES = ("を", "は", "の", "も", "に", "が", "て", "で", "と")


def _usable(s):
    if len(s) < 2 or s.endswith(("っ", "ッ", "、", "・", "「")):
        return False
    if len(s) == 2:
        return not (all("ぁ" <= c <= "ん" for c in s) or all("ァ" <= c <= "ヶ" for c in s))
    return True


@lru_cache(maxsize=1)
def _readings():
    # The optional installed JMdict subset contains dictionary forms only.
    # No user phrases, caption strings or audio enter this process cache.
    try:
        path = Path(__file__).resolve().parents[1] / "assets" / "yomi.json"
        return json.loads(path.read_text("utf8"))
    except (OSError, ValueError):
        return {}


def _kana(text):
    return "".join(chr(ord(x) - 96) if "ァ" <= x <= "ヶ" else x for x in text)


def _phonetic_pair(full, quick):
    """Different script for the same whole word, never two different kanji."""
    if not full or not quick or full == quick or max(len(quick), len(full)) > 8:
        return False
    if full[-1:] == quick[-1:] and full[-1:] in _PARTICLES:
        full, quick = full[:-1], quick[:-1]
    if re.fullmatch("[ぁ-んァ-ヶー]{3,7}", quick) and re.fullmatch("[一-龥]{1,4}", full):
        return any(_kana(v) == _kana(quick) for v in _readings().get(full, ()))
    if re.fullmatch("[ぁ-んァ-ヶー]{3,7}", full) and re.fullmatch("[一-龥]{2,4}", quick):
        return any(_kana(v) == _kana(full) for v in _readings().get(quick, ()))
    return False


def _score(p):
    return sum(p) / max(1, len(p))


def _shared(x, y):
    return commonprefix([x, y]).strip(_END)


class Consensus:
    def __init__(self):
        self.uid = None
        self.quick = self.full = self.visible = ""
        self.quick_prev = self.full_prev = ""
        self.steps = 0
        self.anchor = ''
        self.fallback = StableDraft()

    def update(self, uid, a, pa, b, pb, duration, quiet=0):
        if uid != self.uid:
            self.__init__()
            self.uid = uid
        if b is None:
            text = self.fallback.next(uid, a, duration, pa)
            if len(text) <= len(self.visible):
                return ""
            self.visible = text
            return text

        a, b = a.strip(_END), b.strip(_END)
        same = _shared(a, b)
        stable = _shared(self.full, b)
        fast = _shared(self.quick, a)
        triple = _shared(stable, self.full_prev)
        k3 = _shared(fast, self.quick_prev)
        self.full_prev, self.full = self.full, b
        self.quick_prev, self.quick = self.quick, a
        self.steps += 1
        candidate = ""

        # Two different acoustic models agree. Do not need to wait a
        # complete extra 96 ms for an independent reading here.
        if (_usable(same) and (len(same) >= 3 or same == a or same == b) and (
                (_score(pa[:len(same)]) >= .63 and _score(pb[:len(same)]) >= .74) or
                stable.startswith(same) or fast.startswith(same))):
            if not self.visible and _score(pa[:len(same)]) >= .75 and _score(pb[:len(same)]) >= .8:
                self.anchor = same[:2]
            if len(same) == 2 and same[1] in "はのをも" and "\u4e00" <= same[0] <= "\u9fff":
                candidate = same[0]
            else:
                candidate = same

        # On disagreement, prefer consistent readings across audio updates.
        # Beyond 1.85s we use a single model with the whole context.
        if not candidate and (duration >= 1.08 or quiet >= 128 or self.steps >= 3):
            if (_usable(stable) and (stable == triple or quiet >= 128 or duration >= 1.85)
                    and _score(pb[:len(stable)]) >= .68):
                candidate = stable
            elif (_usable(fast) and (fast == k3 or (not self.visible and min(pa[:len(fast)] or [0]) >= .56))
                    and _score(pa[:len(fast)]) >= .72):
                candidate = fast
        if not candidate and _usable(triple) and duration >= 1.4 and _score(pb[:len(triple)]) >= .55:
            candidate = triple
        if not candidate or candidate == self.visible:
            return ""
        if self.visible:
            # Avoid replacing an agreed opening with a new guessed name or
            # homophone mid-word. A final never passes through this filter.
            if (self.anchor and not candidate.startswith(self.anchor) and quiet < 160
                    and (duration < 2.4 or len(triple) < 5 or _score(pb[:len(triple)]) < .9)):
                return ""
            if len(candidate) == len(self.visible)+1 and candidate[-1] in _PARTICLES:
                return ""
            if not candidate.startswith(self.visible) and not (
                    len(candidate) > len(self.visible) and
                    (same == candidate or triple == candidate or duration > 1.85)):
                return ""
        self.visible = candidate
        return candidate

    def flow(self, uid, text, duration, quiet=0, quick="", scores=()):
        """Stability over time, for an engine that exposes no token probabilities."""
        if uid != self.uid:
            self.__init__()
            self.uid = uid
        text = text.strip(_END)
        stable = _shared(self.full, text)
        triple = _shared(stable, self.full_prev)
        four = _shared(triple, getattr(self, "_older", ""))
        five = _shared(four, getattr(self, "_before", ""))
        six = _shared(five, getattr(self, "_earliest", ""))
        self._earliest = getattr(self, "_before", "")
        self._before = getattr(self, "_older", "")
        self._older = self.full_prev
        self.full_prev, self.full = self.full, text
        self.steps += 1
        if not text:
            return ""
        quick = quick.strip(_END)
        same = _shared(quick, text)
        if (not self.visible and _usable(same) and (len(same) >= 3 or same in (quick, text))
                and _score(scores[:len(same)]) >= .75):
            candidate = same
        elif quiet >= 160 and (_usable(text) or text in ("はい", "いいえ", "うん", "いや", "ええ")):
            candidate = text
        elif (not self.visible and quiet >= 96 and
              _kana(text) in ("ああ", "うわ", "わあ", "おお", "ええ", "うん", "いや", "はい", "あれ", "やっほ", "やっほー") and
              _kana(quick).rstrip("ー") == _kana(text).rstrip("ー") and
              (stable == text or quiet >= 160) and _score(scores) >= .68):
            candidate = text
        elif (not self.visible and quick and _usable(stable) and
              len(stable) >= 2 and stable == text and
              _score(scores) >= .68 and _phonetic_pair(text, quick)):
            candidate = quick if re.fullmatch("[一-龥]{1,4}", quick) and len(quick) >= 2 else text
        elif (not self.visible and _usable(same) and stable.startswith(same)
              and _score(scores[:len(same)]) >= .52 and
              (len(same) >= 3 or same == text == quick) and not same.endswith(("た", "て", "だ", "な", "い", "と"))):
            candidate = same
        elif (not self.visible and _usable(triple) and len(triple) >= 3 and
              triple.endswith(_PARTICLES) and any("一" <= v <= "龥" for v in triple)):
            candidate = triple
        elif (not self.visible and duration < 1.9 and quick):
            if not _usable(five) or (len(five) == 2 and five != six):
                return ""
            candidate = five
        elif _usable(triple) and (len(triple) >= 3 or triple == four or self.visible):
            candidate = triple
        elif self.visible and len(stable) >= len(self.visible) + 2 and stable.startswith(self.visible):
            candidate = stable
        else:
            return ""
        if candidate == self.visible:
            return ""
        if self.visible:
            if (quiet < 160 and candidate.startswith(self.visible) and
                    len(candidate) == len(self.visible) + 1 and
                    "ァ" <= candidate[-1] <= "ヺ"):
                # Translating a new loanword after just its first kana often
                # invents a proper name and also throttles the next full word.
                if not (len(stable) > len(candidate) and stable.startswith(candidate) and _usable(stable)):
                    return ""
                candidate = stable
            if not candidate.startswith(self.visible) and (len(candidate) <= len(self.visible) or
                    (candidate != triple and quiet < 160)):
                return ""
            # Wait for a whole next word when the added character is still
            # the unstable tail. Preserve short endings and negation.
            if (quiet < 160 and candidate.startswith(self.visible) and
                    len(candidate) == len(self.visible) + 1 and candidate != text and
                    not candidate.endswith(("。", "！", "？", "ない", "です", "ます", "した", "ません", "たい"))):
                return ""
            if len(candidate) == len(self.visible) + 1 and candidate[-1] in _PARTICLES:
                return ""
        self.visible = candidate
        return candidate
