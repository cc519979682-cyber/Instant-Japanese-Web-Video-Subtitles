"""Japanese seek behavior with and without a prepared subtitle timeline."""
from types import SimpleNamespace
from rtsubs.config import AppConfig
from rtsubs.pipeline import SubtitleEvent
from rtsubs.service.engine import Session
from rtsubs.service.fast import FastEngine
from rtsubs.service.live import LiveSession


def test_no_false_ready_span_before_a_seek():
    s=Session("s","https://video.test","Chinese","Japanese",duration=200)
    s.coverage=[[1,14],[60,100]]
    s.position=70
    assert s.ready_from()==60 and s.ready_until()==100
    s.position=30
    assert s.ready_from()==30 and s.ready_until()==30


def test_seek_uses_preceding_audio_only_if_already_in_same_fragment():
    src=SimpleNamespace(hls=True,playlist=[(30.,2.,"a.ts"),(32.,2.,"b.ts")])
    s=SimpleNamespace(source=src,position=31.88,coverage=[])
    gap=(30.88,80.)
    assert FastEngine._seek_context(s,gap)==(30.,80.)
    s.coverage=[[26.,30.57]]
    assert FastEngine._seek_context(s,gap)==gap
    s.coverage=[];src.normal_hls=True
    assert FastEngine._seek_context(s,gap)==gap
    src.normal_hls=False;s.position=32.88
    assert FastEngine._seek_context(s,(31.88,50.))==(31.88,50.)


def test_live_delivery_uses_stream_clock_for_replay_only():
    received=[]
    live=LiveSession(AppConfig(),"Chinese","Japanese",received.append)
    live.pipeline._on_event(SubtitleEvent(8,"","可以", "Japanese",True,start_time=.256,duration=2.624))
    assert received[-1]["begin"]==.256 and received[-1]["end"]==2.88
    assert "audio" not in received[-1] and "source_text" not in received[-1]
