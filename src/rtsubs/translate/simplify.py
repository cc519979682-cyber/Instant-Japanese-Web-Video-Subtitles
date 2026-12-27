"""Short, local post-processing of Simplified Chinese display text.

Uses the unmodified TSCharacters and TSPhrases dictionaries from OpenCC
ver.1.4.2 (Apache-2.0, see adjacent opencc/LICENSE and SOURCE.txt).
No changes to the ASR text, non-Chinese tracks or model prompts.
"""
from functools import lru_cache
from pathlib import Path
import logging

log = logging.getLogger(__name__)
_DATA = Path(__file__).with_name("opencc")


def _read(filename):
    for line in (_DATA / filename).read_text("utf-8-sig").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        term, values = line.split("\t", 1)
        yield term, values.split()[0]


@lru_cache(maxsize=1)
def _mapping():
    try:
        chars = dict(_read("TSCharacters.txt"))
        phrases = {}
        for term, replacement in _read("TSPhrases.txt"):
            phrases.setdefault(term[0], []).append((term, replacement))
        for seq in phrases.values():
            seq.sort(key=lambda item: -len(item[0]))
        return chars, phrases
    except (OSError, ValueError, IndexError):
        log.warning("Local Chinese tables unavailable, showing raw translation")
        return {}, {}


def simplified(text: str) -> str:
    if not text or text.isascii():
        return text
    chars, phrases = _mapping()
    out = []
    i = 0
    while i < len(text):
        char = text[i]
        for term, replacement in phrases.get(char, ()):
            if text.startswith(term, i):
                out.append(replacement)
                i += len(term)
                break
        else:
            out.append(chars.get(char, char))
            i += 1
    return "".join(out)

