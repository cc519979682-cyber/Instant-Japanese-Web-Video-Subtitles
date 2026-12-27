from rtsubs.service.live import LiveSession
from rtsubs.config import AppConfig
from copy import deepcopy

def test_local_first_partial_has_speech_and_config_is_unchanged():
    cfg=AppConfig();before=deepcopy(cfg)
    sess=LiveSession(cfg,"Chinese","Japanese",lambda m:None)
    assert sess.pipeline.cfg.segmenter.min_partial_ms==1216
    assert sess.pipeline.cfg.segmenter.partial_interval_ms==480
    assert sess.pipeline.cfg.translate.partial_throttle_ms==390
    assert sess.pipeline.cfg.vad.min_silence_ms==cfg.vad.min_silence_ms
    assert cfg==before

def test_original_or_other_language_live_caption_timing_unmodified():
    for target,source in (("English","Japanese"),("original","Japanese"),("Chinese","English")):
        sess=LiveSession(AppConfig(),target,source,lambda m:None)
        assert sess.pipeline.cfg.segmenter.min_partial_ms==500
        assert sess.pipeline.cfg.segmenter.partial_interval_ms==525

