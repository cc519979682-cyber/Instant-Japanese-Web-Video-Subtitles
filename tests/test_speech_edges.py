"""Japanese dialogue boundary tests with deterministic signals, no downloads."""
from unittest.mock import Mock, patch

import numpy as np
import pytest

from rtsubs.asr import alignment, background
from rtsubs.audio.segmenter import Segmenter
from rtsubs.audio.vad import AdaptiveSpeechVad, FRAME_SAMPLES
from rtsubs.config import AppConfig
from rtsubs.lite import japanese_voice


def segments(scores, *, japanese=True, threshold=.36):
    cfg = AppConfig()
    if japanese:
        japanese_voice(cfg.vad)
    cfg.vad.min_silence_ms = 320
    cfg.vad.speech_pad_ms = 32
    cfg.vad.min_speech_ms = 220
    cfg.vad.threshold = threshold
    vad = Mock()
    vad.probability.side_effect = scores
    vad.short_speech.return_value = False
    sg = Segmenter(vad, cfg.vad, cfg.segmenter)
    signals = np.repeat(scores, FRAME_SAMPLES).astype("f")
    return [seg for seg in sg.feed(signals) + sg.flush() if seg.is_final]


def test_quiet_continuation_needs_a_real_onset():
    assert not segments([.33] * 80)
    assert not segments([.7] * 2 + [.29] * 25)
    assert not segments([.36] * 3 + [.20] * 12)
    speech = [.9] * 3 + [.23] * 6 + [.05] * 20
    result = segments(speech)
    assert len(result) == 1
    np.testing.assert_array_equal(result[0].audio, np.repeat(speech[:19], FRAME_SAMPLES).astype("f"))
    assert not segments(speech, japanese=False)
    assert not segments(speech, threshold=.55)


def test_steady_marginal_floor_cannot_hold_the_mic_open():
    # At most 30 continuation frames, then the configured 10-frame pause.
    result = segments([.7] * 8 + [.28] * 180)
    assert len(result) == 1
    assert 8 * FRAME_SAMPLES < result[0].audio.size <= (8 + 30 + 10) * FRAME_SAMPLES
    assert not result[0].forced
    result = segments([.8] * 10 + [.03] * 20 + [.31] * 20 + [.8] * 10)
    assert len(result) == 2 and result[1].start_time == pytest.approx(50 * .032)


def test_gain_releases_after_loud_frame_but_never_changes_source():
    inner = Mock()
    inner.probability.return_value = .02
    vad = AdaptiveSpeechVad(inner, boost=128)
    loud = np.full(FRAME_SAMPLES, .24, "f")
    soft = np.full(FRAME_SAMPLES, .004, "f")
    vad.probability(loud)
    for _ in range(16):
        vad.probability(soft)
    assert .01 < float(inner.probability.call_args.args[0].max()) < .13
    assert np.all(soft == np.float32(.004))
    assert np.all(loud == np.float32(.24))
    vad.reset()
    assert not vad.short_speech()


def mixture():
    rng = np.random.default_rng(72)
    x = rng.normal(0., .02, 30001).astype("f")
    x[:8000] *= .15
    x[16500:21000] *= 2.
    return np.pad(x, 2560)


def test_nonstationary_views_are_finite_replayable_and_on_time():
    x = mixture()
    x.flags.writeable = False
    a = background.disputed_views(x)
    b = background.disputed_views(x)
    assert a and len(a) == 3
    for u, v in zip(a, b):
        np.testing.assert_array_equal(u, v)
        assert u.dtype == np.float32 and u.shape == x.shape and not np.shares_memory(u, x)
        assert np.isfinite(u).all() and np.max(np.abs(u)) <= .951
        assert np.dot(u, x) > np.dot(u, np.roll(x, 1))
    assert not np.array_equal(a[0], a[2])


@pytest.mark.parametrize("x", [np.zeros(30000, 'f'), np.ones(30000, 'f'), np.ones(5100, 'f'),
                                np.ones(600000, 'f'), np.ones((16000, 2), 'f')])
def test_no_spectral_retry_for_unsuitable_inputs(x):
    assert background.disputed_views(x) is None


def test_retry_never_runs_on_draft_or_two_matching_readings():
    x = mixture()
    m = Mock()
    m.decode.return_value = {"text": "大丈夫"}
    with patch.object(alignment, "disputed_views", side_effect=AssertionError):
        alignment.recognize(m, x, 2000, False, refine_disagreement=True)
        assert m.decode.call_count == 1
        alignment.recognize(m, x, 2000, True, refine_disagreement=True)
        assert m.decode.call_count == 3


@pytest.mark.parametrize("choice,pad", [(2, 640), (3, 960), (4, 160)])
def test_entire_winning_hypothesis_keeps_its_own_sample_offset(choice, pad):
    audio = mixture()
    texts = ["甲はい", "は乙い", "はい丙", "はい丁", "はい戊"]
    texts[choice] = "はい"
    rows = [{"text": text, "tokens": [{"text": text, "start": .5}]} for text in texts]
    m = Mock()
    m.decode.side_effect = rows
    data, start = alignment.recognize(m, audio, 1340, True, refine_disagreement=True)
    assert m.decode.call_count == 5
    assert data is rows[choice] and start == 1340 - pad


def test_optional_filter_failure_keeps_original_time_shifts():
    x = mixture()
    m = Mock()
    m.decode.side_effect = [{"text": t} for t in ("甲はい", "は乙い", "はい", "はい丁", "はい戊")]
    with patch.object(background, "NoiseProfile", side_effect=ValueError):
        data, start = alignment.recognize(m, x, 1000, True, refine_disagreement=True)
    assert data["text"] == "はい" and start == 680
