"""The adaptive path may change a listening, never timestamps or draft latency."""
from unittest.mock import patch
import numpy as np
import pytest
from rtsubs.asr import alignment, background
from rtsubs.asr.live_window import AcousticWindow


def signal(n=49613):
    rng = np.random.default_rng(316)
    audio = rng.normal(0., .033, n).astype(np.float32)
    audio[n//4:n//2] *= 3.0
    return np.pad(audio, 2560)


class Recognizer:
    def __init__(self, *options):
        self.options = iter(options)
        self.calls = []

    def decode(self, data):
        self.calls.append(data)
        return {"text":next(self.options), "tokens":[
            {"text":"はい。", "start":.2, "end":.4},
            {"text":"次です。", "start":.7, "end":.9}]}


@pytest.mark.parametrize("size", [12791, 15023, 16000, 16001, 22031, 49613, 152313])
def test_sample_aligned_and_deterministic(size):
    x = signal(size)
    x.flags.writeable = False
    p = background.profile(x)
    assert p is not None
    y = p.variant(.25, 5.)
    assert len(y)==len(x) and y.dtype==np.float32 and np.isfinite(y).all()
    assert not np.shares_memory(x,y)
    assert np.array_equal(y,background.profile(x).variant(.25,5.))
    assert 0 < np.std(y[3000:5000]) < np.std(x[3000:5000])
    assert int(np.argmax(np.abs(y))) in range(2560, len(x)-2560)


def test_reject_quiet_short_non_speech_and_variable_sources():
    x=signal()
    x[6000:20000] *= .01
    for a in [np.zeros(32768,'f'),np.ones(32768,'f'),signal(7000),x,
              np.pad(signal(4096),32000),np.full((1024,30),2,'f')]:
        assert background.profile(a) is None


def test_unaffected_first_draft_and_legacy_consensus():
    x=signal()
    m=Recognizer("はい","はい","はい。")
    with patch.object(alignment,"profile",side_effect=AssertionError):
        assert alignment.recognize(m,x,1240,False,refine_disagreement=True)[1]==1240
        assert alignment.recognize(m,x,300,True)[1]==300
    assert [len(a)-len(x) for a in m.calls]==[0,0,1280]


def test_timed_winner_and_cached_review_with_background_noise():
    x=signal()
    m=Recognizer("え","はい。次です。","はい。次です","はい。次です！")
    window=AcousticWindow().begin(44,m)
    for _ in range(2):
        data,offset=alignment.recognize(window,x,-1280,True,refine_disagreement=True)
        assert offset==-1280 and data["text"]=="はい。次です。"
        assert alignment.cuts_for(data,offset)==[(3,9920)]
    assert window.hits==window.misses==4
    assert len(m.calls)==4 and len({len(x) for x in m.calls})==1


def test_original_can_win_and_budget_is_bounded():
    x=signal()
    m=Recognizer("いいえ。","はい","え","いえ","いいえ")
    data,offset=alignment.recognize(m,x,1600,True,refine_disagreement=True)
    assert len(m.calls)==5 and len(m.calls[-1])-len(x)==1280
    assert data['text']=="いいえ。" and offset==1600


def test_fifth_shift_adjusted_if_its_reading_wins():
    x=signal()
    # Place the distractors at different positions. Replacing just the
    # last character would tie every hypothesis under edit distance.
    m=Recognizer("甲はい","は乙い","はい丙","はい丁","はい")
    data,offset=alignment.recognize(m,x,1000,True,refine_disagreement=True)
    assert len(m.calls)==5 and data['text']=="はい" and offset==360


def test_noise_estimator_failure_falls_back_to_existing_alignment():
    x=signal()
    with patch.object(background, "NoiseProfile", side_effect=ValueError):
        m=Recognizer("元の音","元の音")
        data,off=alignment.recognize(m,x,1000,True,refine_disagreement=True)
        assert off==1000 and len(m.calls[1])-len(x)==1280


def test_exclusively_carried_tokens_do_not_make_a_second_caption():
    data={"text":"東京。", "tokens":[{"text":"東","start":.01,"end":.10},
         {"text":"京","start":.11,"end":.25},{"text":"。","start":.25,"end":.25}]}
    trim=alignment.strip_carried_words
    assert trim(data,0,"次は東京です。",5120) is data
    assert trim(data,0,"次は東京。",5120)=={"text":"","tokens":[]}
    # The same two words outside the overlap are a genuine repetition.
    assert trim(data,5120,"次は東京。",5120) is data
    assert trim(data,1024,"次は東京。",5120) is data
    assert data['text']=="東京。"


@pytest.mark.parametrize("start",[None, float("nan"), -.5, .26])
def test_bad_times_cannot_erase_a_short_reply(start):
    data={"text":"はい", "tokens":[{"text":"はい","start":start,"end":.25}]}
    assert alignment.strip_carried_words(data,0,"はい",5120) is data


@pytest.mark.parametrize('shift',[0, 5, 6, 7, 8])
def test_recover_quiet_audio_before_vad(shift):
    from rtsubs.service.live import PushSource
    wave=np.sin(np.arange(512,dtype="f")*.0251)*(.72 / (1<<shift))
    words=np.rint(wave*(32768<<shift)).astype("<i2")
    source=PushSource()
    with patch.object(source, "_emit") as emit:
        source.push(words.tobytes(),shift)
        restored=emit.call_args[0][0]
        assert restored.dtype==np.float32 and restored.shape==(512,)
        assert np.max(np.abs(wave-restored))<=.5/(32768<<shift)
        assert np.max(abs(restored)) < .73/(1<<shift)
