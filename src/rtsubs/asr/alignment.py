"""Recheck a final at shifted analysis frame boundaries using the same weights.

Only complete hypotheses can win. Punctuation and time marks always come from
the selected pass. The warm path does not download files, access web pages,
or learn a lexicon from the user's audio.
"""
from __future__ import annotations
import re
import unicodedata
import numpy as np
from .background import disputed_views, profile

_STOP = re.compile(r"[。！？!?]+")


def normalize(s):
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower()
                   if unicodedata.category(ch)[0] not in "PZSC")


def distance(s, t):
    if s == t:
        return 0
    if len(s) > len(t):
        s, t = t, s
    prev = list(range(len(s) + 1))
    for i, a in enumerate(t, 1):
        row = [i]
        for j, b in enumerate(s, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j - 1] + (a != b)))
        prev = row
    return prev[-1]


def cuts_for(data, offset):
    # speech.cpp may output a leading empty token and punctuation with
    # zero duration. Use the first timestamp of the NEXT spoken token.
    text = data["text"].strip()
    marks = [m.end() for m in _STOP.finditer(text) if m.end() < len(text)]
    if not marks:
        return []
    cuts = []
    pending = False
    for piece in data.get("tokens", []):
        token = piece.get("text", "").strip()
        if pending and normalize(token):
            cuts.append(offset + round(float(piece["start"]) * 16000))
            pending = False
        if _STOP.search(token):
            pending = True
    return list(zip(marks, cuts)) if len(cuts) == len(marks) else []


def recognize(model, audio, offset, final, *, refine_disagreement=False):
    # Each window has a different time alignment relative to the model's
    # 80 ms stride. Never concatenate conflicting guesses or invent scores.
    first = model.decode(audio)
    if not final:
        return first, offset
    a = normalize(first["text"])
    if not a and audio.size < 8000:
        return first, offset
    # Keep the first draft single-pass and preserve the existing alignment
    # checks on quiet recordings. Limit all policies to five predictions.
    # Only a steady noise floor can change the second pass.
    bg = profile(audio) if refine_disagreement else None
    second_shift = 0 if bg else 640
    second = model.decode(bg.variant(.25, 5.) if bg else np.pad(audio, (640, 640)))
    b = normalize(second["text"])
    if a == b:
        return first, offset
    views = disputed_views(audio) if refine_disagreement and bg is None else None
    if views:
        third = model.decode(np.pad(views[0], (640, 640)))
    else:
        third = model.decode(bg.variant(.10, 2.2) if bg else np.pad(audio, (320, 2880)))
    c = normalize(third["text"])
    if refine_disagreement:
        # Only uncertain finals reach this branch. Compare whole readings,
        # preserving the winning time base, punctuation and word order.
        fourth = model.decode(bg.variant(.35, 12.) if bg else
                              np.pad(views[1] if views else audio, (960, 1600)))
        d = normalize(fourth["text"])
        # A strict majority (3 of 5) after the fourth pass cannot be
        # overturned by a fifth. The first two have already disagreed.
        if c == d:
            if c == a:
                return first, offset
            if c == b:
                return second, offset - second_shift
        if bg:
            fifth = model.decode(np.pad(audio, (640, 640)))
            options = ((first, 0), (second, 0), (third, 0), (fourth, 0), (fifth, 640))
        else:
            fifth = model.decode(np.pad(views[2] if views else audio, (160, 2400)))
            options = ((first, 0), (second, 640), (third, 640 if views else 320),
                       (fourth, 960), (fifth, 160))
        texts = (a, b, c, d, normalize(fifth["text"]))
        total = [0] * len(texts)
        for i, text in enumerate(texts):
            for j in range(i):
                cost = distance(text, texts[j])
                total[i] += cost
                total[j] += cost
        answer, pad = options[total.index(min(total))]
        return answer, offset - pad
    ab, bc, ca = distance(a, b), distance(b, c), distance(c, a)
    if ab + ca <= min(ab + bc, bc + ca):
        return first, offset
    if ab + bc <= bc + ca:
        return second, offset - 640
    return third, offset - 320


def strip_carried_words(data, offset, previous, samples):
    """Remove only a matching suffix spoken entirely in the carry-over audio.

    Token times belong to the winning acoustic pass. Never infer overlap
    from text alone, which would erase intentionally repeated dialogue.
    """
    text = data["text"].strip()
    if not samples or not previous or not text:
        return data
    before = normalize(previous)
    tokens = data.get("tokens", ())
    if "".join(t.get("text", "") for t in tokens).strip() != text:
        return data
    prefix = ""
    boundary = None
    for j, token in enumerate(tokens):
        piece = token.get("text", "")
        prefix += piece
        if not normalize(piece):
            continue
        end = token.get("end")
        if not isinstance(end, (int, float)) or not np.isfinite(end):
            return data
        if offset + round(end * 16000) > samples + 320:
            break
        word = normalize(prefix)
        if len(word) > 7:
            break
        if len(word) >= 2 and before.endswith(word):
            boundary = j + 1
    if not boundary:
        return data
    suffix = tokens[boundary:]
    while suffix and not normalize(suffix[0].get("text", "")):
        suffix = suffix[1:]
    remaining = "".join(t.get("text", "") for t in suffix).strip()
    if not normalize(remaining):
        # A forced cut can yield only the copied tail, with a new ID.
        # Suppress an entire result only with reliable start AND end times
        # strictly inside that old audio. Keep a possible second utterance
        # near the boundary or without trustworthy token times.
        last = -1
        for t in tokens[:boundary]:
            if not normalize(t.get("text", "")):
                continue
            start, end = t.get("start"), t.get("end")
            if not all(isinstance(v, (int, float)) and np.isfinite(v) for v in (start, end)):
                return data
            begin = offset + round(start * 16000)
            finish = offset + round(end * 16000)
            if not (0 <= begin < finish <= samples - 320 and begin >= last):
                return data
            last = begin
        return {**data, "text":"", "tokens":[]}
    return {**data, "text":remaining, "tokens":suffix}
