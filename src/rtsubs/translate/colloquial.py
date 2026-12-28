"""Whole-clause translations for brief Japanese requests and replies.

No inferred action, speaker or situation. Unknown wording, longer sentences
and references to a command in another sentence stay with the translator.
"""
from __future__ import annotations
import re
import unicodedata

_REQUESTS = {
    "まって": "等一下", "待って": "等一下", "待ってて": "等一下",
    "やめて": "停下", "止めて": "停下", "やめないで": "别停",
    "止めないで": "别停", "止まって": "停下", "止まらないで": "别停",
    "放して": "放开", "離して": "放开", "離さないで": "别放开",
    "放さないで": "别放开", "動かないで": "别动", "触らないで": "别碰",
    "さわらないで": "别碰", "見ないで": "别看", "行かないで": "别走",
    "ゆっくりして": "慢慢来", "急がないで": "别着急", "無理しないで": "别勉强自己",
    "こっち向いて": "转过来", "こっち見て": "看这边", "そのままで": "就这样",
    "ちょっと待って": "等一下", "ちょっとやめて": "先停一下",
    "もう少し待って": "再等一会儿", "もうちょっと待って": "再等一下",
    "優しくして": "温柔一点", "やさしくして": "温柔一点",
    "避妊して": "做好避孕措施",
    "コンドームをつけて": "戴上安全套", "コンドームつけて": "戴上安全套",
    "コンドームを外さないで": "别摘掉安全套", "コンドーム外さないで": "别摘掉安全套",
    "ちょっと休ませて": "让我歇一会儿", "少し休ませて": "让我歇一会儿",
    "もうやめて": "快停下",
    "もうちょっとゆっくり": "再慢一点", "ゆっくりにして": "慢一点",
    "こっちに来て": "到这边来",
    "声を出さないで": "别出声", "声出さないで": "别出声",
}
_REPLIES = {
    "いやだ": "我不要", "やだ": "不要", "嫌だ": "我不要", "イヤだ": "我不要",
    "だめ": "不行", "駄目": "不行", "ダメ": "不行", "まだだめ": "还不行",
    "まだダメ": "还不行", "まだ駄目": "还不行", "もう無理": "我真的不行了",
    "もうむり": "我真的不行了", "もう一回": "再来一次", "もう一度": "再来一次",
    "もっとゆっくり": "再慢一点", "もっと優しく": "再温柔一点",
    "優しくしてほしい": "我希望你温柔一点",
    "痛い": "好疼", "ちょっと痛い": "有点疼", "恥ずかしい": "好难为情",
    "うん": "嗯", "ううん": "不", "いいえ": "不", "いや": "不",
    "もうだめ": "我不行了", "もうダメ": "我不行了", "もう駄目": "我不行了",
    "まだ無理": "现在还不行", "まだむり": "现在还不行", "嫌です": "我不愿意",
    "それは嫌": "那我不愿意", "それは嫌だ": "那我不愿意",
    "もう少しゆっくり": "再慢一点", "もう少し優しく": "再温柔一点",
    "今は嫌だ": "我现在不想", "今はやだ": "我现在不想",
}
_QUESTION = {"いい": "可以吗", "いいの": "可以吗", "いいですか": "可以吗",
             "大丈夫": "没事吧", "平気": "没事吧", "まだ": "还没吗",
             "痛い": "疼吗", "痛くない": "不疼吗", "どうしたの": "怎么了"}
_INSIST = re.compile(r"(.{2,17}?)(?:ってば|って(?:言ってる|いってる|言った|いった)(?:でしょ|だろ|よね)?)(?:よ)?")
_CMD = re.compile(r"(.{2,17}?)(ください|下さい|ね|よ|よね)?")


# A naked kana homophone is ambiguous. Use only an explicit lexical cue
# from one adjacent source clause. No URL, title, audio type or user profile.
_CUE = re.compile(r"オーガズム|射精|イキそう|イっちゃ|イかせ|イッた|絶頂に達|コンドーム|避妊して")
_SENSE = {
    "いく": "要到高潮了", "いっちゃう": "要到高潮了",
    "いきそう": "快到高潮了", "いきそうです": "快到高潮了",
    "もういきそう": "就快到高潮了", "もういっちゃう": "就要到高潮了",
    "ゴムつけて": "戴上安全套", "ゴムをつけて": "戴上安全套",
    "ゴムつけてください": "请戴上安全套", "ゴムをつけてください": "请戴上安全套",
    "ゴム外さないで": "别摘掉安全套", "ゴムを外さないで": "别摘掉安全套",
}
_UNAMBIGUOUS = {
    "イキそう": "快到高潮了", "イっちゃう": "要到高潮了", "イッちゃう": "要到高潮了",
    "もうイキそう": "就快到高潮了", "イキそうです": "快到高潮了",
}


# A bare stem can still become a negative request on the next ASR update.
# Keep the last usable line until the ending resolves the meaning.
_OPEN_STEM = re.compile(
    r"(?:(?:お願い|もう|ちょっと)[、,]?)?"
    r"(?:(?:動か|うごか|やめ|止め|とめ|触ら|さわら|放さ|離さ|はなさ|行か|いか|見|止まら|とまら|急が|声を?出さ)(?:な|ない)?"
    r"|待っ|まっ|(?:待って|まって|やめて|やめないで|止めて|止めないで)って?)"
)


def pending_intent(text, *, related=False):
    if not text or len(text) > 22:
        return False
    core = unicodedata.normalize("NFKC", text).strip().rstrip("、,…")
    return bool(_OPEN_STEM.fullmatch(core) or (related and core in _SENSE) or core in _UNAMBIGUOUS)


def contextual(request):
    if not (getattr(request, "adjacent", False) and request.history):
        return False
    source = request.history[-1][0]
    if not source or len(source) > 96 or any(c in source for c in '「」『』"'):
        return False
    return bool(_CUE.search(unicodedata.normalize("NFKC", source)))


def phrase(text, *, final, related=False):
    """Return None whenever an unrestricted model translation is preferable."""
    if not text or len(text) > 36:
        return None
    s = unicodedata.normalize("NFKC", text).strip()
    core = s.rstrip("。.!?…")
    tail = s[len(core):]
    # A clipped sentence-final glottal stop sometimes survives ASR.
    if final and core.endswith("っ") and core[:-1] in _REQUESTS:
        core = core[:-1]
    if final and "?" not in tail:
        please = re.fullmatch(r"お願い[、,]?(待って|まって|やめて|やめないで|止めて|止めないで|離して|離さないで|動かないで|触らないで)っ?", core)
        if please:
            return "拜托，" + _REQUESTS[please[1]] + ("！" if "!" in tail else "。")
    if not core or any(ch in core for ch in '「」『』"“”、，,。.!?…'):
        return None
    if "?" in tail:
        return _QUESTION[core] + "？" if core in _QUESTION else None
    # Wait for the full clause, as a following denial can change the request.
    emphatic = _INSIST.fullmatch(core) if final else None
    if emphatic:
        stem = emphatic[1]
        if stem in _REQUESTS:
            return "我说" + _REQUESTS[stem] + "！"
        if stem in ("嫌だ", "やだ", "いやだ", "もう無理", "駄目", "だめ", "ダメ"):
            return "我都说了，" + _REPLIES[stem] + "！"
        return None
    mark = "！" if "!" in tail else ("。" if final and tail else "")
    if final and core in _UNAMBIGUOUS:
        return _UNAMBIGUOUS[core] + mark
    if final and related and core in _SENSE:
        return _SENSE[core] + mark
    if core in _REPLIES:
        return _REPLIES[core] + mark
    cmd = _CMD.fullmatch(core)
    if not cmd or cmd[1] not in _REQUESTS:
        return None
    politeness = "请" if cmd[2] in ("ください", "下さい") else ""
    ending = "啊" if cmd[2] == "よ" and cmd[1] in ("待って", "まって", "ちょっと待って") else ""
    return politeness + _REQUESTS[cmd[1]] + ending + mark
