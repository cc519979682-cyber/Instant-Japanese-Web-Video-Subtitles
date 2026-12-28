"""Local Hy-MT3. Preserve partial timing. Resolve clear homophones only on finals."""
import re
import time
import threading
from collections import OrderedDict
from dataclasses import replace

from .llm import LlmTranslator
from .base import Translation
from .colloquial import contextual, pending_intent, phrase
from .simplify import simplified

_OTHER_SCRIPT = re.compile(r"[ぁ-ゖァ-ヺｦ-ﾝ가-힣ㄱ-ㆎᄀ-ᇿ]")
_RETRY = ("请把以下日语翻译成简体中文，只输出翻译结果：",
          "将下列日文字幕完整翻译成简体中文，外来词和人名也用中文表达，不能保留日文假名或韩文，只输出译文：")


_NOT_CERTAIN = re.compile(r"ないと[はも]限らない(?=(?:よ|ね|ぞ|です)?[。！!、,]|(?:よ|ね|ぞ|です)?$)")
_CASUAL_NEG = re.compile(r"わけじゃない(?=けど|が[、,]|よ[。！!]?|ね[。！!]?|[。！!、,]|$)")
_NEAR_MISS = re.compile(
    r"(?:もう少しで|あと少しで)(?=[^、。！？!?]{0,32}"
    r"(?:乗り遅れ|忘れ|落ち|転び|ぶつか|失敗|なくす|遅刻|間違え|怪我|けが|事故|寝過ご)"
    r"[^、。！？!?]{0,12}ところ(?:でした|だった))")


# Only reorder a complete clause with a fronted noun, overt subject
# and a closed form of なる. Preserve tense, modality and punctuation.
_FRONTED_ROLE = re.compile(
    r"^([一-龯々ァ-ヺーＡ-ＺA-Za-z]{1,20})に[、，,]?\s*"
    r"(私|わたし|あたし|俺|おれ|僕|ぼく|彼|彼女|あなた|君|きみ|私たち|僕たち|俺たち)は"
    r"(な(?:る|ります|った|りました|りたい(?:です)?|ろう|らない|りません)"
    r"(?:よ|ね|ぞ|か)?[。！？!?]{0,2})\Z")


def _clarify(text):
    """Expand contractions in the translation copy only. Avoid quoted speech."""
    if any(x in text for x in "「」『』“”"):
        return text
    text = _FRONTED_ROLE.sub(r"\2は\1に\3", text)
    text = _NOT_CERTAIN.sub("ないとは言い切れない", text)
    text = _CASUAL_NEG.sub("わけではない", text)
    return _NEAR_MISS.sub("危うく", text)


class HyTranslator(LlmTranslator):
    def __init__(self, cfg):
        super().__init__(cfg)
        self._recent = OrderedDict()
        self._recent_lock = threading.Lock()

    def close(self):
        with self._recent_lock:
            self._recent.clear()
        super().close()

    def translate(self, request):
        # Key the one-bit sense explicitly. Do not cache the previous utterance.
        # Keep final and tentative lines separate.
        if (request.source_language != "Japanese" or request.target_language != "Chinese"
                or self.cfg.temperature != 0 or not 0 < len(request.text) <= 192):
            return self._translate(request)
        t = time.perf_counter()
        key = (self.cfg.model, self.cfg.max_tokens, request.text, request.is_final, contextual(request))
        with self._recent_lock:
            cached = self._recent.get(key)
            if cached is not None and t - cached[0] < 300:
                self._recent.move_to_end(key)
                return Translation(cached[1], latency=time.perf_counter() - t)
        result = self._translate(request)
        if result.text and not result.skipped and not _OTHER_SCRIPT.search(result.text):
            with self._recent_lock:
                self._recent[key] = (t, result.text)
                self._recent.move_to_end(key)
                if len(self._recent) > 256:
                    self._recent.popitem(last=False)
        return result

    def _translate(self, request):
        if request.source_language != "Japanese" or request.target_language != "Chinese":
            return super().translate(request)
        started = time.perf_counter()
        from ..asr.nonverbal import sound_only, spoken_copy
        if sound_only(request.text):
            return Translation(text="", latency=time.perf_counter() - started, skipped=True)
        clean = spoken_copy(request.text)
        if not request.is_final and pending_intent(clean, related=contextual(request)):
            return Translation(text="", latency=time.perf_counter() - started, skipped=True)
        fixed = phrase(clean, final=request.is_final, related=contextual(request))
        if fixed is not None:
            return Translation(fixed, latency=time.perf_counter() - started)
        if clean != request.text:
            request = replace(request, text=clean)
        if request.is_final:
            from .jpmeaning import resolve
            request = replace(request, text=_clarify(resolve(request.text)))
        result = super().translate(request)
        if _OTHER_SCRIPT.search(result.text):
            if not request.is_final:
                return Translation(text="", latency=result.latency, skipped=True)
            # Retry a mixed final only. Never edit the source, strip pieces
            # from a sentence, or let a retry failure discard an existing line.
            for prompt in _RETRY:
                request._local_retry = prompt
                try:
                    alt = super().translate(request)
                except Exception:
                    break
                if alt.text.strip() and not _OTHER_SCRIPT.search(alt.text):
                    result = alt
                    break
        if result.text and not result.skipped:
            result.text = simplified(result.text)
        result.latency = time.perf_counter()-started
        return result

    def _build_messages(self, request):
        if request.target_language == "Chinese" and request.source_language == "Japanese":
            if getattr(request, "_local_retry", ""):
                prompt = request._local_retry
            elif re.search(r"より(?:も)?[^。！？!?]{1,36}の(?:方|ほう)(?:が|は)", request.text):
                prompt = "把下列日语翻译成中文，只要译文，不要解释。遇到比较句请按「与……相比，……」的顺序翻译："
            elif request.is_final and len(request.text.strip()) >= 24:
                # Keep the instruction for incomplete drafts out of complete long sentences.
                prompt = "将下面的文本翻译为简体中文，注意只需要输出翻译后的结果，不需要额外解释。"
            else:
                prompt = "将以下日语字幕翻译为简体中文，残句按原意翻译，不要续写，只输出译文："
        else:
            prompt = ("Translate the following segment into " + request.target_language
                      + ", without additional explanation.")
        return [{"role": "user", "content": prompt + "\n\n" + request.text.strip()}]

