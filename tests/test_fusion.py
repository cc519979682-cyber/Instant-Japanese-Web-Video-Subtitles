"""Japanese streaming changes, using deterministic stand-ins and real frame sizes."""
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import pytest
from rtsubs.asr import alignment, consensus
from rtsubs.asr.live_window import AcousticWindow
from rtsubs.audio.segmenter import Segmenter, Segment
from rtsubs.config import AppConfig
from rtsubs.pipeline import SubtitleEvent
from rtsubs.service.live import LiveSession
from rtsubs.translate.hymt import HyTranslator
from rtsubs.translate.llm import LlmTranslator
from rtsubs.translate.base import Translation


class Gate:
    def probability(self, data):
        return float(data[0])

    def reset(self):
        pass


def live():
    c=AppConfig()
    c.asr.backend="reazon-ja"
    c.vad.min_silence_ms=1050
    c.vad.speech_pad_ms=480
    return LiveSession(c,"Chinese","Japanese",lambda x:None)


def detector():
    c=live().pipeline.cfg
    return Segmenter(Gate(),c.vad,c.segmenter)


def blocks(*counts):
    return np.concatenate([np.full(512*abs(n),float(n>0),"f") for n in counts])


def test_short_pause_review_keeps_same_id_and_final_audio():
    sg=detector()
    samples=blocks(15,-14,21,-36)
    parts=[]
    for i in range(0,len(samples),791):
        parts.extend(sg.feed(samples[i:i+791]))
    reviews=[s for s in parts if s.review]
    assert len(reviews)==2 and not any(s.is_final for s in reviews)
    assert len({s.utterance_id for s in parts})==1
    assert all(s.trailing_quiet_ms==320 for s in reviews)
    assert len([p for p in parts if p.is_final])==1
    assert parts[-1].is_final and np.array_equal(samples,parts[-1].audio)
    assert sg.flush()==[]


def test_silence_and_click_are_not_reviewed_or_committed():
    sg=detector()
    out=sg.feed(blocks(-45,3,-60))
    assert not out and not sg.flush()
    assert not [s for s in sg.feed(blocks(5,-50)) if s.review or s.is_final]


def test_does_not_change_other_profiles_or_desktop_config():
    c=AppConfig(); c.asr.backend="reazon-ja"
    local=LiveSession(c,"Chinese","Japanese",lambda _:None)
    assert local.pipeline.cfg.segmenter.review_ms==320
    assert not hasattr(c.segmenter,"review_ms")
    other=LiveSession(c,"Chinese","English",lambda _:None)
    assert not hasattr(other.pipeline.cfg.segmenter,"review_ms")


def test_review_uses_final_translation_cache_but_has_no_commit():
    from rtsubs.asr.base import Transcript
    p=live().pipeline
    p.cfg.translate.temperature=0
    p._translator=HyTranslator(p.cfg.translate)
    tr=Transcript("来週、会いましょう。","Japanese")
    s=Segment(3,blocks(27),False,0.,.864,review=True)
    with patch.object(LlmTranslator,"translate",return_value=Translation("下周见。"))as trans:
        assert p._run_translation(tr,s,"Japanese").text=="下周见。"
        assert trans.call_args.args[0].is_final and not s.is_final
        s.review=False;s.is_final=True
        assert p._run_translation(tr,s,"Japanese").text=="下周见。"
        assert trans.call_count==1
        assert not p._history and not p._asr_history
    p._translator.close()


def test_duplicate_preview_not_repainted_but_final_sent():
    received=[]
    p=LiveSession(AppConfig(),"Chinese","Japanese",received.append).pipeline
    for text,final in [("明天",False),("明天",False),("明天见",False),("明天见",True)]:
        p._on_event(SubtitleEvent(5,"",text,"Japanese",final))
    assert [(x["text"],x["final"]) for x in received]==[("明天",False),("明天见",False),("明天见",True)]


def test_early_agreement_can_match_kana_against_dictionary():
    with patch.object(consensus,"_readings",return_value={"明日":["あす","あした"],"会社":["かいしゃ"]}):
        state=consensus.Consensus()
        assert not state.flow(42,"明日",.6,0,"あした",[.95]*3)
        assert state.flow(42,"明日",.664,0,"あした",[.95]*3)=="明日"
        assert not state.flow(43,"明日",.7,0,"会社",[.95]*3)
        assert not state.flow(43,"明日",.764,0,"会社",[.95]*3)
        assert not consensus._phonetic_pair("橋","箸")
        assert not consensus._phonetic_pair("昨日","今日")


def test_review_no_single_unconfirmed_syllable():
    from rtsubs.asr import haas
    from rtsubs.asr.reazon import ReazonAsr
    model=ReazonAsr(live().pipeline.cfg.asr)
    d=consensus.Consensus()
    with patch.object(haas,"accelerated",return_value=True),patch.object(haas,"read",return_value=SimpleNamespace(text="わ。")):
        assert not model.live_draft(Segment(3,blocks(20),False,0,.64,review=True),d).text


class Fake:
    def __init__(self, readings):
        self.readings=iter(readings)
        self.calls=0

    def decode(self, audio):
        self.calls+=1
        return {"text":next(self.readings),"tokens":[]}


def test_exact_audio_reuse_no_foreign_context():
    x=blocks(40)
    model=Fake(["行ける","行けない","行ける","行けない。","行けない","新しい","別の"])
    memo=AcousticWindow()
    vote=lambda v: alignment.recognize(memo.begin(1,model),v,1000,True,refine_disagreement=True)
    result,start=vote(x)
    assert result["text"]=="行けない" and start==360
    assert vote(x.copy())==(result,start)
    assert model.calls==5 and memo.hits==5
    y=x.copy();y[-1]=0
    assert memo.begin(1,model).decode(y)["text"]=="新しい"
    assert memo.begin(2,model).decode(y)["text"]=="別の"
    m2=Fake(["違う"])
    assert memo.begin(2,m2).decode(y)["text"]=="違う"
    memo.reset()
    assert not memo._slots and memo._model is None


def test_no_extra_gpu_calls_when_aligned_or_partial():
    m=Fake(["猫です","猫です","猫です。"])
    y=blocks(30)
    alignment.recognize(m,y,0,False,refine_disagreement=True)
    assert m.calls==1
    alignment.recognize(m,y,0,True,refine_disagreement=True)
    assert m.calls==3


def test_forced_overlap_does_not_add_time_or_remove_repeated_words():
    sg=detector()
    n=13*16000
    parts=[s for s in sg.feed(np.ones(n,"f"))+sg.flush() if s.is_final]
    a,b=parts
    assert a.forced and b.continued and b.carry_samples==5120
    assert b.start_time==pytest.approx(a.duration-.32)
    assert abs(b.start_time+b.duration-n/16000)<.032
    p={"text":"東京に行く","tokens":[{"text":"東","end":.13},{"text":"京","end":.29},{"text":"に行く","end":.7}]}
    trim=alignment.strip_carried_words
    assert trim(p,0,"次は東京。",5120)["text"]=="に行く"
    assert trim(p,0,"次は京都。",5120) is p
    assert trim(p,0,"次は東京。",0) is p
    assert trim(p,3200,"次は東京。",5120) is p
    assert trim(p,0,"次は東京。",1000) is p
    assert p["text"]=="東京に行く"


def test_forced_tail_expires_across_a_long_silence():
    sg=detector()
    events=[s for s in sg.feed(blocks(375,-41,13,-36))if s.is_final]
    assert len(events)==2 and events[0].forced
    assert not events[1].continued and not events[1].carry_samples



@pytest.mark.parametrize("votes,expected,shift", [
    (["出る。","乗る","出る","出る!"], "出る。", 0),
    (["返す","聞く!","聞く","聞く。"], "聞く!", 640),
])
def test_decisive_majority_reuses_first_matching_timebase(votes, expected, shift):
    model=Fake(votes)
    response,offset=alignment.recognize(model,blocks(40),2000,True,refine_disagreement=True)
    assert model.calls==4 and response["text"]==expected and offset==2000-shift


@pytest.mark.parametrize("text,expected", [
    ("教師に、僕はなりたい。", "僕は教師になりたい。"),
    ("船長に私たちはなる！", "私たちは船長になる！"),
    ("アイドルに君はなりますか？","君はアイドルになりますか？"),
    ("「医者に私はなる」", "「医者に私はなる」"),
    ("夜に私はなるべく休む。","夜に私はなるべく休む。"),
    ("彼に僕はなれない。","彼に僕はなれない。"),
    ("優しい人に私はなりたい。","優しい人に私はなりたい。"),
    ("あの時、先生に私はなります。","あの時、先生に私はなります。"),
])
def test_only_complete_japanese_role_fronting(text,expected):
    from rtsubs.translate.hymt import _clarify
    assert _clarify(text)==expected


@pytest.mark.parametrize("seconds,slow,sessions", [(2,True,6),(4,True,4),(2,False,4)])
def test_read_ahead_order_and_bounds(seconds,slow,sessions,monkeypatch):
    from rtsubs.service import prefetch
    import threading
    class Pipe:
        def __init__(self):
            self.received = bytearray()
            self.closed = False
        def write(self,b):
            self.received.extend(b)
            return len(b)
        def close(self):
            self.closed=True
    ready=threading.Event()
    release=threading.Event()
    arrived=set()
    lock=threading.Lock()
    def fetch(self,url,q):
        with lock:
            arrived.add(url)
            if len(arrived)==sessions:
                ready.set()
        if slow:
            release.wait(2)
        q.put(bytes([url]))
        q.put(None)
    monkeypatch.setattr(prefetch.Feeder,"_get",fetch)
    monkeypatch.setattr(prefetch,"WAIT_FIRST",.03)
    source=SimpleNamespace(headers={})
    stream=SimpleNamespace(source=source,length=seconds*11,cancel=threading.Event())
    pipe=Pipe()
    f=prefetch.Feeder(stream,list(range(1,12)),pipe if slow else None)
    try:
        assert ready.wait(1.5)
        if not slow:
            # Simulate decoder startup, keeping all queues unconsumed.
            import time
            time.sleep(.07)
        assert len(arrived)==sessions
    finally:
        f.attach(pipe)
        release.set()
        f.thread.join(3)
    assert not f.thread.is_alive() and not f.failure and pipe.closed
    assert pipe.received==bytes(range(1,12))
