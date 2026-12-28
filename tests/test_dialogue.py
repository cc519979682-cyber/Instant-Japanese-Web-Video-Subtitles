"""Japanese soft speech, isolated sounds and context. No model downloads."""
import subprocess
import time
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from rtsubs.asr import brief, haas
from rtsubs.asr.nonverbal import sound_only, spoken_copy
from rtsubs.asr.speechgpu import SpeechGpu
from rtsubs.audio.quiet import lift_quiet_phrases
from rtsubs.audio.segmenter import Segment
from rtsubs.audio.vad import AdaptiveSpeechVad
from rtsubs.config import AppConfig
from rtsubs.pipeline import SubtitlePipeline
from rtsubs.service.engine import Engine, Sentence, Session
from rtsubs.translate.base import Translation, TranslationRequest
from rtsubs.translate.colloquial import phrase
from rtsubs.translate.hymt import HyTranslator


@pytest.mark.parametrize("s", ["す", "す。", "はぁ、はぁ…。", "はああ", "ﾊｧ", "ふぅ。", "んっ…", "ゴホッゴホッ", "くっ", "ああ", "うぅぅ", "けほけほ"])
def test_noise(s):
    assert sound_only(s)


@pytest.mark.parametrize("s", ["うん", "ううん", "うんうん", "いい", "いいえ", "はい", "いや!", "ダメ", "大丈夫？", "痛い", "やっ", "いやあ", "はぁ、うん", "はあ、待って", "はぁ、いいえ", "うっそ", "ん？", "ここがいい", "動かないで", "彼はいい人", "もう", "ああ"*26+"待って"])
def test_meaningful(s):
    assert not sound_only(s)


def test_breath_boundary():
    assert spoken_copy("はぁ、やめないで！") == "やめないで！"
    assert spoken_copy("あっち。") == "あっち。"
    assert spoken_copy("ああ、うん") == "ああ、うん"


@pytest.mark.parametrize("ja,zh", [
    ("やめて", "停下"), ("やめないで", "别停"), ("やめてっ！", "停下！"),
    ("お願い、やめないでっ！", "拜托，别停！"), ("放して。", "放开。"),
    ("放さないで", "别放开"), ("いい？", "可以吗？"), ("嫌だってば！", "我都说了，我不要！"),
    ("ダメ", "不行"), ("待ってってば!", "我说等一下！"), ("痛くない？", "不疼吗？"),
    ("避妊してください", "请做好避孕措施"), ("動かないでね", "别动"),
    ("コンドームを外さないで", "别摘掉安全套"), ("行かないで", "别走")
])
def test_meaning(ja,zh):
    assert phrase(ja,final=True) == zh


@pytest.mark.parametrize("s", ["やめなくていい", "だめじゃない", "やめてほしくない", "やめないで？",
                               "「やめて」と言った。", "お願い、やめなくていい", "気持ちいい",
                               "いく", "学校へ行く", "行きそう", "ゴムつけて", "いい", "嫌じゃない"])
def test_ambiguous_or_long(s):
    assert phrase(s,final=True) is None


@pytest.mark.parametrize("text",["動か", "動かない", "やめな", "やめない", "離さ", "待ってって", "触らな", "やめてっ"])
def test_hold_incomplete_stems_only_in_previews(text):
    t = HyTranslator(AppConfig().translate)
    req = TranslationRequest(text, "Japanese", "Chinese", is_final=False)
    with patch("rtsubs.translate.llm.LlmTranslator.translate", return_value=Translation("翻译")) as full:
        result = t.translate(req)
        assert result.skipped and not result.text and not full.called
        req.is_final = True
        assert t.translate(req).text
        assert t.translate(TranslationRequest("動かないで", "Japanese", "Chinese", is_final=False)).text == "别动"


def test_only_one_adjacent_source_and_separate_cache():
    cfg = AppConfig().translate
    cfg.temperature = 0
    tr = HyTranslator(cfg)
    def use(last, close=True, text="いきそう", final=True):
        req = TranslationRequest(text, "Japanese", "Chinese", (("イキそう", ""), (last,"")), final, close)
        return tr.translate(req).text
    with patch("rtsubs.translate.llm.LlmTranslator.translate", side_effect=lambda q: Translation("普通含义")):
        assert use("学校に行く") == "普通含义"
        assert use("イキそう") == "快到高潮了"
        assert use("イキそう",False) == "普通含义"
        assert use("イキそう",final=False) == ""
        assert use("今日は",final=False) == "普通含义"
        assert use("「イキそう」という表現") == "普通含义"
        assert use("イキそう",text="学校へ行く") == "普通含义"
        assert use("イキそう",text="行く") == "普通含义"
        assert use("気持ちいい") == "普通含义"
        assert use("コンドーム",text="ゴムつけて") == "戴上安全套"
        assert use("工作",text="ゴムつけて") == "普通含义"
        assert use("工作",text="はぁ、はぁ。") == ""
        assert use("工作",text="はぁ、待って。") == "等一下。"


@pytest.mark.parametrize("gap,jump,turns,allow", [(.2,False,2,True),(3.2,False,2,False),(.2,True,2,False),(.2,False,0,False)])
def test_media_context_reset(gap,jump,turns,allow):
    cfg=AppConfig()
    cfg.translate.history_turns=turns
    engine=Engine(cfg,lambda *x:None)
    engine._translator=Mock()
    engine._translator.translate.return_value=Translation("字幕")
    s=Session("one","file","Chinese",spoken="Japanese")
    engine.sessions[s.sid]=s
    a=Sentence(0,1,"イキそう","Japanese")
    b=Sentence(1+gap,2+gap,"いきそう","Japanese")
    s.sentences.extend([a,b])
    engine._translate(s,[a],"Chinese")
    if jump:
        engine.seek(s.sid,.2,jump=True)
    engine._translate(s,[b],"Chinese")
    req=engine._translator.translate.call_args.args[0]
    assert req.adjacent is allow
    assert bool(req.history) == bool(turns)


def test_live_context_expires():
    pipe=SubtitlePipeline(AppConfig(),lambda _:None)
    pipe._translator=Mock()
    pipe._history.append(("イキそう","字幕"))
    pipe._history_end=4
    def check(t):
        pipe._run_translation(SimpleNamespace(text="いく"),Segment(1,np.zeros(512,"f"),True,t,.1),"Japanese")
        return pipe._translator.translate.call_args.args[0].adjacent
    assert check(4.1)
    assert not check(8.5)
    assert not check(2)
    pipe.clear_history()
    assert not check(4.1)


def test_boost_preserves_timeline_and_unrelated_silence():
    n=320
    loud=np.full(n*19,.18,'f')
    tail=np.repeat(np.tile([.00006,.0006],40),n).astype('f')
    x=np.r_[loud,tail,np.zeros(n*8,'f')]
    x0=x.copy()
    out=lift_quiet_phrases(x)
    assert np.array_equal(x,x0) and out.shape==x.shape and out.dtype==x.dtype
    assert np.array_equal(out[:loud.size],loud) and not out[-n*8:].any()
    assert 1.5 < np.max(out[n*34:n*70])/.0006 <= 96.1
    steady=np.ones(16000,'f')*.03
    assert lift_quiet_phrases(steady) is steady
    assert haas.prepare(np.full(16000,np.nan,'f')) == (None,0)


def test_short_vad_reset():
    inner=Mock()
    inner.probability.return_value=.8
    v=AdaptiveSpeechVad(inner,boost=128)
    buf=np.full(512,.0001,'f')
    for _ in range(2):
        v.probability(buf)
    assert not v.short_speech()
    v.probability(buf)
    assert v.short_speech()
    assert inner.probability.call_args.args[0].max() <= .03841
    v.reset_evidence()
    assert not v.short_speech() and not inner.reset.called
    v.reset()
    assert not v.short_speech() and inner.reset.called


@pytest.mark.parametrize("s,q", [("やめて","やめないで"),("いや","いい"),("待って","もっと"),("待った","モット"),("まだ","まだだめ"),("はい","いいえ")])
def test_secondary_never_flips_intent(s,q):
    f=Future()
    f.set_result((q,[.99]))
    data={"text":s}
    m=Mock()
    assert brief.check(m,np.zeros(10000,'f'),(time.monotonic(),f),data) is data
    assert not m.decode.called


def test_secondary_late_and_empty():
    data={"text":"こち"}
    m=Mock()
    f=Future()
    assert brief.check(m,np.zeros(10000,'f'),(0.,f),data) is data
    assert f.cancelled()
    assert not m.decode.called


def test_speech_recovery_bounded_and_private(monkeypatch):
    made = []
    class Worker:
        def __init__(self):
            self.closed = False
            made.append(self)
        def close(self):
            self.closed = True
        def decode(self, x):
            assert not x.any()
    old=Worker()
    monkeypatch.setattr(haas, "SpeechGpu", Worker)
    monkeypatch.setattr(haas, "_model", old)
    monkeypatch.setattr(haas, "_failed", False)
    monkeypatch.setattr(haas, "_retry_after", 0.)
    with patch.object(haas.threading, "Thread") as thread:
        assert not haas._recover(ValueError("bad input"))
        assert haas._recover(TimeoutError())
        assert haas._model is None
        thread.return_value.start.assert_called_once()
    haas._revive(old)
    assert old.closed and haas._model is made[1]
    assert not haas._recover(RuntimeError("again"))


def test_worker_timeout_does_not_skip_cleanup():
    worker=SpeechGpu.__new__(SpeechGpu)
    worker._job=Mock()
    worker._proc=Mock()
    worker._tx=Mock()
    worker._closed=False
    worker._proc.wait.side_effect=subprocess.TimeoutExpired("test",.1)
    worker.close()
    worker.close()
    worker._proc.kill.assert_called_once()
    worker._job._k32.CloseHandle.assert_called_once()
    assert worker._job.handle is None
