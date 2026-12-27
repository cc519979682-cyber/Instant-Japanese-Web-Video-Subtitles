"""Local Lite browser rules, without network, GPU or downloaded weights."""
from copy import deepcopy
from types import SimpleNamespace

import numpy as np

from rtsubs import lite
from rtsubs.asr import create_asr
from rtsubs.asr.draft import StableDraft
from rtsubs.asr import reazon
from rtsubs.audio.segmenter import Segmenter
from rtsubs.config import AppConfig
from rtsubs.pipeline import _StageQueue, _Job
from rtsubs.service.live import LiveSession
from rtsubs.translate import create_translator, TranslationRequest
from rtsubs.translate.registry import server_model_file


def profile(monkeypatch):
    return lite.browser_profile(AppConfig())


def test_desktop_unmodified(monkeypatch):
    c = AppConfig()
    before = deepcopy(c)
    quick = lite.browser_profile(c)
    assert before == c and quick is not c
    assert create_asr(quick.asr).name == 'reazon-ja'
    assert server_model_file(quick.translate) == "Hy-MT3-7B-Q4_K_M.gguf"
    assert server_model_file(c.translate) != "Hy-MT3-7B-Q4_K_M.gguf"
    quick.translate.backend = 'passthrough'
    assert not server_model_file(quick.translate)


def test_plan_selects_its_translator_without_editing_the_source():
    from rtsubs.profiles import Plan, OPTIONS, SMALL, LARGE
    for tier in OPTIONS:
        cfg = AppConfig()
        profiled = lite.browser_profile(cfg, Plan(tier))
        assert profiled.translate.model == (LARGE if tier == "pro" else SMALL)
        assert profiled.asr.language == "Japanese"
        assert profiled.translate.target_language == "Chinese"
        assert cfg == AppConfig()


def test_japanese_fast_starts_from_speech_not_preroll(monkeypatch):
    c = profile(monkeypatch)
    cfg = LiveSession(c, 'Chinese', 'Japanese', lambda msg:None).pipeline.cfg
    class Vad:
        def probability(self,x): return float(x[0])
        def reset(self): pass
    seg = Segmenter(Vad(),cfg.vad,cfg.segmenter)
    assert not seg.feed(np.zeros(512*32))
    # 160 ms of voiced samples, independent of pre-roll and block alignment.
    assert cfg.segmenter.partial_speech_ms == 160
    assert not seg.feed(np.ones(512*4))
    first = seg.feed(np.ones(512))[0]
    assert not first.is_final
    assert first.duration <= .704
    # A 1-second lead-in has 128 samples left over. Frame-boundary VAD
    # in this fixture starts in the second frame, without losing samples.
    unaligned = Segmenter(Vad(), cfg.vad, cfg.segmenter)
    assert not unaligned.feed(np.zeros(16000))
    assert not unaligned.feed(np.ones(512*5))
    assert not unaligned.feed(np.ones(512))[0].is_final
    seg.feed(np.ones(512*12))
    assert len([s for s in seg.feed(np.zeros(16000*2)) if s.is_final])==1


def test_prefix_requires_confirmation_and_no_stale_repeat():
    d = StableDraft()
    assert not d.next(1,'東京に',.7)
    assert d.next(1,'東京に来た',.8) == '東京に'
    assert not d.next(1,'東京に行く',.9)
    assert not d.next(2,'東京に行く',.9)
    assert d.next(2,'東京に行く',1.0) == '東京に行く'


def test_final_preempts_stale_partial_only():
    queue = _StageQueue()
    def job(uid):
        return _Job(SimpleNamespace(utterance_id=uid),0.0)
    queue.put_partial(job(4))
    final = job(4)
    queue.put_final(final)
    assert queue.get() is final and queue.get(0) is None
    new = job(6)
    queue.put_partial(new)
    queue.put_final(job(5))
    assert queue.get().segment.utterance_id == 5 and queue.get() is new


def test_old_language_worker_is_lazy(monkeypatch):
    cfg = profile(monkeypatch)
    asr = create_asr(cfg.asr)
    class Fallback:
        def transcribe(self,x,language,context): return 'fallback-' + language
    monkeypatch.setattr(reazon, '_other_language', lambda cfg: Fallback())
    assert asr.transcribe(np.zeros(4000),language='French')=='fallback-French'
    assert asr.transcribe(np.zeros(4000),language='')=='fallback-'


def test_hy_prompt_is_single_utterance(monkeypatch):
    tr = create_translator(profile(monkeypatch).translate)
    try:
        r = TranslationRequest('今日は','Japanese','Chinese',history=(('prior','prior'),))
        msg = tr._build_messages(r)
        assert len(msg)==1 and msg[0]['role']=='user'
        assert '日语' in msg[0]['content'] and '简体中文' in msg[0]['content']
        assert 'prior' not in msg[0]['content']
    finally:
        tr.close()


def test_quiet_gap_requires_speech_on_both_sides():
    x = np.concatenate([np.ones(16000)*.15, np.zeros(6400), np.ones(16000)*.1])
    assert list(reazon._breaks(x)) == [19200]
    x[-16000:] = .0001
    assert list(reazon._breaks(x)) == []

