"""Regression checks for the Japanese browser pipeline, independent of physical GPU hardware."""
import random
from unittest.mock import patch
import numpy as np
import pytest
from rtsubs import cues, lite
from rtsubs.asr import alignment
from rtsubs.asr.consensus import Consensus
from rtsubs.audio.segmenter import Segmenter
from rtsubs.config import AppConfig
from rtsubs.translate.hymt import HyTranslator
from rtsubs.translate.base import TranslationRequest, Translation
from rtsubs.translate.llm import LlmTranslator


class Fake:
    def __init__(self, *texts):
        self.texts = iter(texts)
        self.calls = 0
    def decode(self, audio):
        self.calls += 1
        return {"text": next(self.texts), "tokens": []}


def test_draft_does_not_wait_for_alignment():
    f = Fake("あした")
    result, off = alignment.recognize(f, np.zeros(9000), 123, False)
    assert result["text"] == "あした" and off == 123 and f.calls == 1


def test_alignment_chooses_whole_result_corrects_time_only_once():
    f = Fake("学校です。", "会社です。", "会社です")
    result, off = alignment.recognize(f, np.zeros(9200), 2000, True)
    assert result["text"] == "会社です。" and off == 1360 and f.calls == 3
    f = Fake("会社です。", "会社です")
    result, off = alignment.recognize(f, np.zeros(12800), -2560, True)
    assert f.calls == 2 and off == -2560 and result["text"].endswith("。")


def test_byte_tokens_do_not_invent_extra_sentences():
    data = {"text":"いいえ。今日はね。", "tokens":[{"text":"いいえ。","start":0.},
             {"text":"", "start":0.1},{"text":"今日は", "start":1.25},{"text":"ね。","start":1.7}]}
    assert alignment.cuts_for(data, -2560) == [(4, 17440)]
    data["tokens"].clear()
    assert alignment.cuts_for(data, 0) == []


def test_consensus_requires_agreement_or_repeat_and_resets():
    s = Consensus()
    assert not s.flow(3, "会社", .76, 0, "会話", [1,1])
    assert s.flow(3, "会社", .82, 0, "会社", [.92,.86]) == "会社"
    assert not s.flow(3, "会社", 1., 0, "会社", [1,1])
    assert not s.flow(4, "会社", .65)
    assert not s.flow(4, "会社です", .70)
    assert s.flow(4, "はい。", 1.3, 192) == "はい"


def test_japanese_custom_thresholds_survive():
    c = AppConfig().vad
    c.min_silence_ms, c.min_speech_ms, c.threshold, c.speech_pad_ms = 864, 288, .51, 320
    lite.japanese_voice(c)
    assert (c.min_silence_ms, c.min_speech_ms, c.threshold, c.speech_pad_ms) == (864,288,.51,320)
    assert not hasattr(c, "long_phrase_silence_ms")


class Gate:
    def probability(self, frame): return float(frame[0])
    def reset(self): pass


@pytest.mark.parametrize("n,expected", [(22,36),(150,28)])
def test_adaptive_pause_and_sample_position(n, expected):
    cfg = AppConfig()
    c = cfg.vad
    c.min_silence_ms=1050
    c.speech_pad_ms=480
    lite.japanese_voice(c)
    seg = Segmenter(Gate(), c, cfg.segmenter)
    samples = np.r_[np.zeros(512*30), np.ones(512*n), np.zeros(512*expected)]
    events=[]
    for i in range(0, samples.size, 733):
        events += [v for v in seg.feed(samples[i:i+733]) if v.is_final]
    assert len(events) == 1
    obj=events[0]
    assert obj.start_time == pytest.approx((30 - 16) * .032)
    assert obj.start_time + obj.duration == pytest.approx(len(samples) / 16000)
    assert obj.audio.size == (16 + n + expected) * 512


def test_prompt_cache_keeps_drafts_separate_and_clears_on_close():
    cfg=AppConfig().translate
    cfg.temperature=0
    h=HyTranslator(cfg)
    q=TranslationRequest("聞こえますか。","Japanese","Chinese",is_final=False)
    with patch.object(LlmTranslator,"translate",side_effect=lambda r:Translation("能听见吗")) as f:
        assert h.translate(q).text=="能听见吗"
        h.translate(q).text="edited"
        assert h.translate(q).text=="能听见吗" and f.call_count==1
        q.is_final=True
        assert h.translate(q).text=="能听见吗" and f.call_count==2
        q.target_language="English"
        h.translate(q);h.translate(q)
        assert f.call_count==4
        h.close()
        assert not h._recent


def test_prompt_cache_does_not_store_failed_results():
    cfg=AppConfig().translate
    cfg.temperature=0
    h=HyTranslator(cfg)
    q=TranslationRequest("そうです。","Japanese","Chinese")
    with patch.object(LlmTranslator,"translate",side_effect=[Translation("",skipped=True),Translation("是的")]):
        assert h.translate(q).skipped and not h._recent
        assert h.translate(q).text=="是的"
    h.close()


def test_timeline_matches_full_layout_after_seek_correction_language_switch():
    randomizer = random.Random(7922)
    cache = cues.Timeline()
    rows = []
    for j in range(156):
        t = (rows[-1][0] if rows else 0) + randomizer.uniform(.01,4.1)
        rows.append((t, t+randomizer.uniform(.1,6.9),
                     randomizer.choice(["中文换行和时间分配。","分段测试"*14, "","日本語の字幕です。",
                                        "Natural wrapping with punctuation. " * 4])))
        if j in (44,87):
            rows.insert(0,(.001,.65,"先补上的片段"))
        if j in (59,93):
            rows.pop(8)
        if j == 107: rows.reverse()
        if j == 108: rows.sort()
        lang = "Chinese" if j < 110 else "Japanese"
        temp = list(rows)
        expected = [c.as_list() for c in cues.layout(temp,lang)]
        assert cache.render(temp,lang) == expected
        assert cache.render(temp,lang) == expected


def test_translation_grammar_hints_do_not_edit_other_captions():
    from rtsubs.translate.hymt import _clarify
    assert _clarify("次こそ失敗しないとは限らない。").endswith("ないとは言い切れない。")
    assert _clarify("嫌なわけじゃないけど。") == "嫌なわけではないけど。"
    assert _clarify("もう少しで転びそうになるところだった。").startswith("危うく")
    for s in ("もう少しで夢が叶うところだった。", "「来ないとは限らない」と言った。","嫌なわけじゃないか？"):
        assert _clarify(s) == s
    req=TranslationRequest("嫌なわけじゃないけど。","Japanese","Chinese",is_final=False)
    obj=HyTranslator(AppConfig().translate)
    calls=[]
    def cb(r):
        calls.append(r.text)
        return Translation("好")
    try:
        with patch.object(LlmTranslator,"translate",side_effect=cb):
            obj.translate(req); req.is_final=True; obj.translate(req)
        assert req.text==calls[0]=="嫌なわけじゃないけど。" and calls[1]=="嫌なわけではないけど。"
    finally:obj.close()


def test_vad_reuses_graph_without_reusing_recurrent_buffers(tmp_path,monkeypatch):
    import onnxruntime
    from rtsubs.audio.vad import SileroVad
    class DummySession:
        def get_inputs(self):return []
    monkeypatch.setattr(onnxruntime, "InferenceSession", lambda *a,**kw:DummySession())
    path=tmp_path/"vad.onnx";path.write_bytes(b"a")
    a,b=SileroVad(path),SileroVad(path)
    assert a._session is b._session
    a._state.fill(1);a._context.fill(2)
    assert not np.any(b._state) and not np.any(b._context)
    path.write_bytes(b"ab")
    assert SileroVad(path)._session is not a._session


def test_startup_disconnect_calls_stop(monkeypatch):
    import asyncio,json
    from rtsubs.service import server,live
    from types import SimpleNamespace
    calls=[]
    class Example:
        def __init__(self,*args):pass
        def start(self):calls.append("start")
        def stop(self):calls.append("stop")
    class Closed:
        async def recv(self):return json.dumps({"type":"live-start","spoken":"Japanese","target":"Chinese"})
        async def send(self,data):raise ConnectionError
    monkeypatch.setattr(live,"LiveSession",Example)
    app=SimpleNamespace(engine=SimpleNamespace(ensure_models=lambda:(True,"")),cfg=AppConfig())
    asyncio.run(server.Service._live(app,Closed()))
    assert calls==["start","stop"]


def test_long_final_is_not_translated_with_the_draft_prompt():
    t=HyTranslator(AppConfig().translate)
    try:
        r=TranslationRequest("昨日の夕方に学校の裏で会った人は、私の兄と同じ会社で働いています。","Japanese","Chinese")
        assert "残句" not in t._build_messages(r)[0]["content"]
        r.is_final=False
        assert "残句" in t._build_messages(r)[0]["content"]
    finally:t.close()


def test_single_katakana_append_waits_for_next_word_boundary():
    s = Consensus()
    assert s.flow(5, "こちらは", .9, 0, "こちらは", [.96]*4) == "こちらは"
    for t in (1.,1.1,1.2):
        assert not s.flow(5, "こちらはス", t)
    assert not s.flow(5, "こちらはスマホ", 1.3)
    assert s.flow(5, "こちらはスマホ", 1.4) == "こちらはスマホ"


def test_simplification_preserves_proper_names_symbols_and_short_phrases():
    from rtsubs.translate.simplify import simplified
    assert simplified("古代的人們，著名的九龍海濱，乾隆時代，乾杯！") == "古代的人们，著名的九龙海滨，乾隆时代，干杯！"
    assert simplified("我們能聽清楚嗎？🚀 123\nOK") == "我们能听清楚吗？🚀 123\nOK"
    assert simplified("") == "" and simplified("ABC") == "ABC"


def test_simplify_only_requested_chinese_and_cache_after_simplification():
    cfg=AppConfig().translate
    cfg.temperature=0
    h=HyTranslator(cfg)
    try:
        def reply(r):
            return Translation("古代的人們")
        with patch.object(LlmTranslator,"translate",side_effect=reply) as inner:
            req=TranslationRequest("古代の人々","Japanese","Chinese",is_final=False)
            assert h.translate(req).text=="古代的人们"
            assert h.translate(req).text=="古代的人们" and inner.call_count==1
            req.is_final=True
            assert h.translate(req).text=="古代的人们" and inner.call_count==2
            req.target_language="English"
            assert h.translate(req).text=="古代的人們"
        with patch.object(LlmTranslator,"translate",return_value=Translation("古代的人們",skipped=True)):
            assert h.translate(TranslationRequest("人々","Japanese","Chinese")).text=="古代的人們"
    finally:
        h.close()


def test_missing_tables_do_not_suppress_subtitles(tmp_path,monkeypatch):
    from rtsubs.translate import simplify
    simplify._mapping.cache_clear()
    try:
        monkeypatch.setattr(simplify,"_DATA",tmp_path)
        assert simplify.simplified("走過去")=="走過去"
    finally:
        simplify._mapping.cache_clear()
