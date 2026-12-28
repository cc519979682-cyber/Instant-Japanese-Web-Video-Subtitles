"""Conservative whole-utterance handling of isolated non-speech sounds."""
from __future__ import annotations
import re
import unicodedata

_KANA = str.maketrans({chr(i): chr(i - 96) for i in range(0x30A1, 0x30F7)})
_SIGNS = re.compile(r"[\s、。，．！？!?.,…ー〜～~―—\-゛・「」『』()（）♪]+")
# Keep actual answers, pauses and refusals even when they are just two morae.
_ANSWERS = re.compile(r"(?:ううん|うん|いいえ|いい|ええ|はい|いや|やだ|だめ|もう|なに|まあ|あれ|あら|おい|こら|うそ|まって|よし|まだ|そう|だよ|ねえ|いたい|いたっ)")
_VOCAL = re.compile(
    r"(?:ぷっ|ぶっ|ちっ|げっ|[えぇ]へ+|[うぅ]げ[ぇっ]*|[うぅ]わ[ぁあっ]*|[ぁあぅうぉお][ぁあぅうぉおっん]*|[はふほへひ][ぁあぃいぅうぉおぇえっん]*"
    r"|[きぎ]ゃ[ぁあっ]*|ひ[ゃぇ][ぁえっ]*|わ[ぁあっ]+|ん[っん]*"
    r"|[くぐ]す[っん]*|[けげこご]ほ[けこ]$|[けげこご][ほぼへ][ぉおっん]*|す[ぅう]+|[くぐむ]っ*|っ)")
_COUGH = re.compile(r"(?:[こごけげ]ほ[っん]*|[うぅ]ぇっ?ふっ?|[ふう]ふう?|[くぐ]し[ゅょ][んっ]|[くぐ]すん?|[こご][くっ]+|がっ|わん|わほっ|きっ|わふん?っ?|わうっ)")
_RATTLE = re.compile(r"(?:[きくぎぐ]ゅ[ぅうっ]*|う[ぉお]+[ぐぅう]*|[ぐく]はくっ?|[くぐむ]っ?|[うぅ]{2,})")
_SNORE = re.compile(r"(?:z{2,}|(?:ha|ah|uh|ho|wa){1,5}|[ぁあぅうっ]*(?:[くぐ]っ?|[すず][ぅう]+)[ぁあぅうっ]*)")
_BREATH_LEAD = re.compile(r"^\s*((?:[はハ][ぁァあアー]+|[ふフ][ぅゥうウー]+|[あア][ぁァっッ]+)[、，,。…\s]+)+")


def _only(pattern, s):
    # Use a forward-only scan for repeated sounds. Avoid nested repetition
    # backtracking on a long sequence with a meaningful word at the end.
    i = 0
    while i < len(s):
        m = pattern.match(s, i)
        if not m or m.end() <= i:
            return False
        i = m.end()
    return True


def sound_only(text):
    """Match the entire normalized line, never an embedded kana sequence."""
    if not text or len(text) > 112:
        return False
    normalized = unicodedata.normalize("NFKC", text).translate(_KANA).lower()
    s = _SIGNS.sub("", normalized)
    if not s or _only(_ANSWERS, s) or (s in ("は", "え", "ん") and "?" in normalized):
        return False
    # Keep short replies even when a separate breath preceded them.
    if _BREATH_LEAD.match(normalized) and _only(_ANSWERS, _SIGNS.sub("", spoken_copy(normalized))):
        return False
    if len(s) == 1:
        return s in "ぁあぃぅうぇぉおっんはふへひほむくぐきぎつちげわぬずぷす"
    if len(s) > 54:
        return False
    return bool(_only(_VOCAL, s) or _only(_COUGH, s) or _only(_RATTLE, s) or _SNORE.fullmatch(s))


def spoken_copy(text):
    """Discard a separately punctuated breath before a translation, not the words."""
    body = _BREATH_LEAD.sub("", text)
    return body if len(_SIGNS.sub("", body)) >= 2 else text
