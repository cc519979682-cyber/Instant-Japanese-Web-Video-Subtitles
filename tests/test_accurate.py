"""Isolated tests. No network, real audio records or downloaded models required."""
from types import SimpleNamespace
import numpy as np

from rtsubs import lite
from rtsubs.asr import haas, reazon
from rtsubs.asr.consensus import Consensus
from rtsubs.audio import vad
from rtsubs.config import AppConfig
from rtsubs.service.live import LiveSession


def test_model_does_not_touch_original_on_low_gain():
    source = np.zeros(64000, 'f')
    source[17600:20600] = .002
    source[30900:37600] = -.003
    before = source.copy()
    x, start = haas.prepare(source)
    assert x.dtype == np.float32 and np.array_equal(source, before)
    assert x.size < source.size and start > 0
    assert .94 < np.max(abs(x)) < .96
    assert x[18000-start] > 0 and x[35500-start] < 0
    assert np.count_nonzero(x[22000-start:30000-start]) == 0


def test_padding_short_and_nonfinite():
    for x in (np.array([], 'f'), np.zeros(18000, 'f'), np.ones(1200, 'f'), np.full(3100,np.nan)):
        assert haas.prepare(x)[0] is None


def test_sentence_break_uses_audio_offset_and_ignores_quotes():
    res = SimpleNamespace(text='山が見える。行こう！',
                          tokens=[' 山が','見える','。','行こう','！'],
                          timestamps=[0,.5,.9,1.1,2.0],ys_log_probs=[-.01]*5)
    out = haas._reading(res, 1600)
    assert out.pieces(48000) == [(19200,'山が見える。'),(48000,'行こう！')]
    assert len(out.probs) == len(res.text)


def test_missing_timing_does_not_drop_words():
    res = SimpleNamespace(text='あれ？本当？', tokens=['あれ','？','本当','？'],
                          timestamps=[], ys_log_probs=[])
    assert haas._reading(res,-1).pieces(40000)==[(40000,res.text)]
    res.text='、……'
    assert not haas._reading(res,0).pieces(40000)


def test_fast_path_when_context_model_not_ready(monkeypatch):
    asr = reazon.ReazonAsr(AppConfig().asr)
    monkeypatch.setattr(haas,'read',lambda *a, **k: None)
    monkeypatch.setattr(reazon,'_decode',lambda *a, **k:'今回は')
    assert asr.transcribe(np.zeros(9000),language='Japanese').text=='今回は'
    assert asr.fragments(np.zeros(9000))==[(9000,'今回は')]


def test_model_silence_is_not_a_reason_to_guess(monkeypatch):
    asr = reazon.ReazonAsr(AppConfig().asr)
    monkeypatch.setattr(haas,'read',lambda *a, **k:haas.Reading('',[],[]))
    monkeypatch.setattr(reazon,'_decode',lambda *a, **k:'wrong')
    assert not asr.fragments(np.zeros(20000))
    assert not asr.transcribe(np.zeros(20000),language='Japanese').text


def test_fusion_agrees_and_resets():
    d = Consensus()
    p = [.98]*6
    assert d.update(1,'今日は',p,'今日は。',p,.7)=='今日は'
    assert d.update(1,'今日は',p,'今日は。',p,.8)==''
    assert d.update(2,'今日は',p,'今日は。',p,.7)=='今日は'
    assert d.update(3,'星空',p,'猫',p,.7)==''
    assert d.update(3,'っ',p,'っ',p,.8)==''


def test_fusion_conflicting_first_guess_and_dynamic_updates():
    d = Consensus()
    assert not d.update(1,'新車',[.1,.2],'新車',[.05,.2],.7)
    assert not d.update(2,'机です',[.9]*3,None,[],.7)
    assert d.update(2,'机です',[.9]*3,None,[],.8)=='机です'
    assert not d.update(3,'',[],'話が続く。',[.9]*5,2.2)
    assert d.update(3,'',[],'話が続く。',[.9]*5,2.4)=='話が続く'


def test_quiet_adaptation_is_bounded_and_reset():
    class Trace:
        def probability(self,frame): return float(np.max(abs(frame)))
        def reset(self): self.done=True
    inner=Trace()
    v=vad.AdaptiveSpeechVad(inner)
    s=np.full(512,.001,'f')
    assert .0319 < v.probability(s)<.0321
    assert np.all(s==.001)
    assert v.probability(np.full(512,.6))==.6
    assert v.probability(s)<.002
    v.reset()
    assert inner.done and v.probability(s)>.03
    assert v.probability(np.zeros(512))==0


def test_new_mode_scoped_to_japanese_browser(monkeypatch):
    cfg=lite.browser_profile(AppConfig())
    def voice(lang):
        return LiveSession(cfg,"Chinese",lang,lambda e:None).pipeline.cfg.vad
    assert getattr(voice("Japanese"),"adapt_quiet_ja",False)
    assert not getattr(voice("French"),"adapt_quiet_ja",False)
    assert not getattr(cfg.vad,"adapt_quiet_ja",False)

def test_weak_isolated_sound_is_rejected_not_clear_speech():
    r = SimpleNamespace(text='風', tokens=['風'], timestamps=[0.], ys_log_probs=[-2.])
    assert not haas._reading(r,0).text
    r.ys_log_probs=[-.01]
    assert haas._reading(r,0).text=='風'


def test_protect_agreed_first_word_during_unstable_interval():
    d=Consensus()
    assert d.update(3,'学校',[.94]*2,'学校',[.95]*2,.7)=='学校'
    assert not d.update(3,'',[],'抵抗の',[.80]*3,1.9)
    assert not d.update(3,'',[],'抵抗の',[.82]*3,2.1)
    assert not d.update(3,'',[],'抵抗の',[.86]*3,2.3)
    assert not d.update(3,'',[],'学校に来て',[.98]*5,2.5)
    assert d.update(3,'',[],'学校に来て',[.98]*5,2.7)=='学校に来て'

def test_no_mixed_kana_in_chinese_preview(monkeypatch):
    from rtsubs.translate.base import Translation, TranslationRequest
    from rtsubs.translate.hymt import HyTranslator
    from rtsubs.translate.llm import LlmTranslator
    tr=HyTranslator(AppConfig().translate)
    try:
        monkeypatch.setattr(LlmTranslator,'translate',lambda _,q:Translation(text='你好カ'))
        q=TranslationRequest('こんにちは','Japanese','Chinese',is_final=False)
        result=tr.translate(q)
        assert not result.text and result.skipped
        q.is_final=True
        assert tr.translate(q).text=='你好カ'
        q.is_final=False
        q.target_language='English'
        assert tr.translate(q).text=='你好カ'
    finally:tr.close()

def test_compare_phrase_special_instructions_do_not_affect_ordinary_dialogue():
    from rtsubs.translate.base import TranslationRequest
    from rtsubs.translate.hymt import HyTranslator
    t=HyTranslator(AppConfig().translate)
    try:
        q=TranslationRequest("春よりも秋のほうが涼しい。","Japanese","Chinese",is_final=True)
        assert '相比' in t._build_messages(q)[0]['content']
        q.text='より良い未来へ'
        assert '相比' not in t._build_messages(q)[0]['content']
    finally:t.close()


def test_rescoring_requires_both_context_and_pronunciation():
    from rtsubs.asr import rescore
    assert rescore._distance('はし','はし') == 0
    assert rescore._distance('はし','ねこ') > 2
    M=rescore.Scorer.__new__(rescore.Scorer)
    line='一緒に映画を見ましょうか'
    assert M.correct(line,[.99]*len(line))==line
    assert M.correct(line,[])==line
    assert M.correct('雨',[.5])=='雨'


def test_acoustic_word_protection_and_final_timing(monkeypatch):
    from rtsubs.asr import rescore
    raw=SimpleNamespace(text='きた。待ちます。',
                        tokens=['きた','。','待ち','ます','。'],
                        timestamps=[0,.65,1.,1.4,1.9],ys_log_probs=[-.05]*5)
    monkeypatch.setattr(rescore,'correct',lambda t,c:'来たよ。待ちます。')
    assert haas._reading(raw,0).text==raw.text
    assert haas._reading(raw,0,refine=True).pieces(38000)==[(16000,'来たよ。'),(38000,'待ちます。')]

def test_hangul_fragment_does_not_replace_clean_chinese(monkeypatch):
    from rtsubs.translate.base import Translation, TranslationRequest
    from rtsubs.translate.hymt import HyTranslator
    from rtsubs.translate.llm import LlmTranslator
    tr=HyTranslator(AppConfig().translate)
    try:
        q=TranslationRequest('来月から','Japanese','Chinese',is_final=False)
        monkeypatch.setattr(LlmTranslator,'translate',lambda _,q:Translation(text='下个月부터'))
        assert tr.translate(q).skipped and not tr.translate(q).text
        monkeypatch.setattr(LlmTranslator,'translate',lambda _,q:Translation(text='从下个月起'))
        assert tr.translate(q).text=='从下个月起'
    finally:tr.close()

def test_final_mixed_script_retry_preserves_source(monkeypatch):
    from rtsubs.translate import jpmeaning
    from rtsubs.translate.base import Translation,TranslationRequest
    from rtsubs.translate.llm import LlmTranslator
    from rtsubs.translate.hymt import HyTranslator
    calls=[]
    def attempt(self, req):
        calls.append((req.text, self._build_messages(req)[0]['content']))
        return Translation('姐姐は教师' if len(calls)==1 else '姐姐是老师')
    monkeypatch.setattr(LlmTranslator,'translate',attempt)
    monkeypatch.setattr(jpmeaning,'resolve',lambda _: '姉は先生です。')
    req=TranslationRequest('あねは先生です。','Japanese','Chinese')
    tr=HyTranslator(AppConfig().translate)
    try:
        assert tr.translate(req).text=='姐姐是老师'
        assert len(calls)==2 and calls[0][1]!=calls[1][1]
        assert req.text=='あねは先生です。' and not hasattr(req,'_local_retry')
    finally:tr.close()


def test_context_word_index_has_only_ambiguous_readings():
    from rtsubs.translate import jpmeaning
    class Fake:
        dic={'橋':['はし'],'箸':['ハシ'],'鳥':['とり']}
    assert jpmeaning._index(Fake())=={'はし':{'橋','箸'}}


def test_word_resolution_not_applied_to_partials(monkeypatch):
    from rtsubs.translate import jpmeaning
    from rtsubs.translate.base import Translation,TranslationRequest
    from rtsubs.translate.llm import LlmTranslator
    from rtsubs.translate.hymt import HyTranslator
    monkeypatch.setattr(jpmeaning,'resolve',lambda _: 1/0)
    monkeypatch.setattr(LlmTranslator,'translate',lambda _,q:Translation(text='出发'))
    tr=HyTranslator(AppConfig().translate)
    try:
        assert tr.translate(TranslationRequest('出発','Japanese','Chinese',is_final=False)).text=='出发'
    finally:tr.close()

