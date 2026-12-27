"""Conservative single-word rescoring for final Japanese ASR.

No free-form generation or file I/O on user speech. Only a low-confidence
span may be replaced. Both an independent language score and a compatible
dictionary pronunciation are required. At most one change per utterance.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)
_KANA = re.compile(r"[ぁ-んァ-ヶー]+")
_KANJI = re.compile(r"[一-龥]")
_SKIP = re.compile(r"[\d一二三四五六七八九十百千万億〇年月日時分秒]")
_HONOR = re.compile(r"(?:さん|さま|様|くん|君|氏|ちゃん|殿|県|市|駅|大学|会社)")
_GROUPS = ("あいうえお", "かきくけこ", "がぎぐげご", "さしすせそ", "ざじずぜぞ",
           "たちつてと", "だぢづでど", "なにぬねの", "はひふへほ", "ばびぶべぼ",
           "ぱぴぷぺぽ", "まみむめも", "やゆよ", "らりるれろ", "わゐゑを", "ん")
_ROW = {c: i for i, row in enumerate(_GROUPS) for c in row}
_engine = None
_starting = False
_guard = threading.Lock()
_ready = threading.Event()


def _fold(s):
    return "".join(chr(ord(c)-96) if "ァ" <= c <= "ヶ" else c for c in s)


def _distance(left, right):
    """Distinguish exact kana, a doubled consonant and a single vowel mismatch."""
    if left == right:
        return 0
    a, b = left.replace("っ", ""), right.replace("っ", "")
    if len(a) != len(b) or len(a) < 2 or abs(len(left)-len(right)) > 1:
        return 9
    mismatches = [(x, y) for x, y in zip(a, b) if x != y]
    if len(mismatches) > 1 or any(x not in _ROW or _ROW[x] != _ROW.get(y) for x,y in mismatches):
        return 9
    return 1 if len(left) == len(right) else 2


class Scorer:
    def __init__(self, folder: Path):
        from tokenizers import Tokenizer
        import onnxruntime as ort
        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.mask = self.tok.token_to_id("<mask>")
        if self.mask != 5:
            raise ValueError("Incompatible Japanese vocabulary")
        self.dic = json.loads((folder / "yomi.json").read_text("utf8"))
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 3
        opt.inter_op_num_threads = 1
        opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.net = ort.InferenceSession(str(folder / "score-q8.onnx"), opt,
                                        providers=["CPUExecutionProvider"])

    def proposals(self, text, confidence):
        if len(text) < 7 or len(text) > 128 or len(text) != len(confidence):
            return []
        if min(confidence) > .82 or max(confidence) < .9:
            return []
        enc = self.tok.encode(text)
        if len(enc.ids) > 64 or self.mask in enc.ids:
            return []
        slots = []
        for j, (lo, hi) in enumerate(enc.offsets):
            word = text[lo:hi]
            if (not word or len(word) > 5 or word != enc.tokens[j] or
                    _SKIP.search(word) or _HONOR.match(text[hi:]) or
                    not re.fullmatch("[一-龥ぁ-んァ-ヶー]+",word)):
                continue
            conf = min(confidence[lo:hi])
            if conf > .82:
                continue
            if _KANA.fullmatch(word):
                if len(word) < 2:
                    continue
                # Do not correct just one subword of a foreign name/loanword.
                if re.match("[ァ-ヶー]", word) and (
                        (lo and re.match("[ァ-ヶー]", text[lo-1])) or
                        (hi < len(text) and re.match("[ァ-ヶー]", text[hi]))):
                    continue
                sounds = [_fold(word)]
            else:
                # An isolated kanji often belongs to a longer compound, with
                # a different reading. Do not reinterpret it by itself.
                if len(word) < 2 or (lo and _KANJI.fullmatch(text[lo-1])) or (
                        hi < len(text) and _KANJI.fullmatch(text[hi])):
                    continue
                sounds = [_fold(s) for s in self.dic.get(word, ())]
            if sounds:
                slots.append((conf,j,lo,hi,sounds))
        choices = []
        for conf, j, lo, hi, sounds in sorted(slots)[:2]:
            ids = list(enc.ids)
            old = ids[j]
            ids[j] = self.mask
            logits = self.net.run(["scores"], {
                "ids": np.array([ids], np.int64),
                "mask_index": np.array([j], np.int64)})[0][0]
            mass = np.exp(logits-logits.max())
            mass /= mass.sum()
            old_p = float(mass[old])
            if not np.isfinite(old_p) or old_p > .001:
                continue
            ranked = []
            for k in np.argpartition(-mass, 16)[:16]:
                new_p = float(mass[k])
                if new_p < .015 or new_p < old_p * 80:
                    continue
                new = self.tok.id_to_token(int(k))
                if (not new or new == text[lo:hi] or not _KANJI.search(new)
                        or _SKIP.search(new) or not re.fullmatch("[一-龥ぁ-ん]+", new)):
                    continue
                ys = self.dic.get(new, ())
                dist = min((_distance(s, _fold(y)) for s in sounds for y in ys), default=9)
                # Kanji to kanji needs an exact dictionary reading. Inexact kana
                # corrections need much stronger context or acoustic uncertainty.
                if (dist > 2 or (dist and not _KANA.fullmatch(text[lo:hi])) or
                        (dist and old_p > .0001) or (dist == 2 and (conf > .58 or new_p < .05))):
                    continue
                ranked.append((new_p / (1+dist),new))
            ranked.sort(reverse=True)
            if ranked and (len(ranked) == 1 or ranked[0][0] >= 4 * ranked[1][0]):
                choices.append((ranked[0][0],lo,hi,ranked[0][1]))
        return choices

    def correct(self, text, confidence):
        options = self.proposals(text,confidence)
        if not options:
            return text
        _,lo,hi,new = max(options)
        return text[:lo] + new + text[hi:]


def prewarm(folder):
    global _starting
    with _guard:
        if _starting:
            return
        _starting = True

    def start():
        global _engine
        try:
            _engine = Scorer(folder)
            log.info("Japanese contextual scorer ready")
        except Exception:
            log.exception("Context model unavailable, using acoustic output")
        finally:
            _ready.set()
    threading.Thread(target=start,name="rtsubs-ja-context",daemon=True).start()


def correct(text, confidence):
    if _engine is None or not text:
        return text
    try:
        return _engine.correct(text, confidence)
    except Exception:
        log.exception("Japanese scoring unavailable for this segment")
        return text

