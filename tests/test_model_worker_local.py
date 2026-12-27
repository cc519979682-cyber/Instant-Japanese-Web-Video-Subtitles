import time
from types import SimpleNamespace as NS
from unittest.mock import Mock
import requests, pytest
import numpy as np
from rtsubs import model_worker as mw
from rtsubs.config import AppConfig
from rtsubs.service.engine import Engine,Session
from rtsubs.translate.llm import LlmTranslator
from rtsubs.translate import TranslationRequest
URL="http://127.0.0.1:50171"
END=URL+"/v1/audio/transcriptions"

@pytest.fixture
def our():
    proc=Mock();proc.poll.return_value=None
    server=NS(process=proc,name='asr')
    def restart(s):
        s.process=Mock()
        s.process.poll.return_value=None
    launcher=Mock(side_effect=restart)
    mw.attach(URL,server,launcher)
    try:yield proc,server,launcher
    finally:mw.detach(server)

def test_one_local_retry_and_cooldown(our):
    p,s,launch=our
    failed=Mock(status_code=500,text='vk::Queue::submit: ErrorDeviceLost')
    ok=Mock(status_code=200);client=Mock()
    client.post.side_effect=[failed,ok,failed]
    assert mw.post(client,END,json={'x':1}) is ok
    p.terminate.assert_called_once();launch.assert_called_once()
    assert mw.post(client,END) is failed and launch.call_count==1
    assert client.post.call_count==3 and s.process.terminate.call_count==0

def test_disconnected_dead_worker_recovery(our):
    p,s,launch=our
    p.poll.side_effect=[None,1,1,1]
    client=Mock()
    ok=Mock(status_code=200)
    client.post.side_effect=[requests.ConnectionError(),ok]
    assert mw.post(client,END) is ok
    assert launch.call_count==1 and not p.terminate.called

def test_shared_server_is_never_restarted(our):
    p,s,launch=our
    client=Mock()
    client.post.side_effect=requests.ConnectionError()
    with pytest.raises(requests.ConnectionError):
        mw.post(client,'http://127.0.0.1:50172/v1/audio/transcriptions')
    assert not launch.called and not p.terminate.called

@pytest.mark.parametrize('code,body',[(429,'busy'),(500,'model busy'),(503,'not ready'),(400,'ErrorDeviceLost')])
def test_unrelated_request_error_does_not_restart(our,code,body):
    p,s,launch=our
    client=Mock()
    fail=Mock(status_code=code,text=body)
    client.post.return_value=fail
    assert mw.post(client,END) is fail
    assert not launch.called and not p.terminate.called

def test_slow_response_is_not_a_crash(our):
    p,s,launch=our
    client=Mock();client.post.side_effect=requests.Timeout()
    with pytest.raises(requests.Timeout):mw.post(client,END)
    assert not launch.called and not p.terminate.called

def test_late_failure_does_not_kill_replacement(our):
    p,s,launch=our
    worker=mw._local[URL]
    assert worker.recover(p,True)
    assert worker.recover(p,True)
    assert launch.call_count==1 and not s.process.terminate.called

def test_japanese_short_padding_does_not_move_timestamps():
    engine=Engine(AppConfig(),lambda *a:None)
    engine._asr=Mock()
    engine._asr.transcribe.return_value=NS(text='初めまして',language='Japanese')
    flow=NS(is_current=lambda session:True)
    s=Session('qa','test','Chinese','Japanese',duration=2)
    segment=NS(audio=np.ones(16000,dtype=np.float32),start_time=.15,is_final=True,forced=False)
    assert engine._recognize(s,flow,segment)[0]=='初めまして'
    got=engine._asr.transcribe.call_args.args[0]
    assert segment.start_time==.15 and len(got)==16512 and not got[:512].any()
    assert np.allclose(got[512:],segment.audio)
    segment.is_final=False
    engine._recognize(s,flow,segment)
    assert len(engine._asr.transcribe.call_args.args[0])==16000

def test_translation_preset_scoped_to_requested_pair():
    t=LlmTranslator(AppConfig().translate)
    try:
        a=TranslationRequest('明日','Japanese','Chinese',history=(('人','人'),))
        assert '简体中文' in t._build_messages(a)[0]['content']
        assert t._build_messages(a)[-1]['content']=='明日' and len(t._build_messages(a))==4
        a.source_language='English'
        assert 'live subtitle translator' in t._build_messages(a)[0]['content']
    finally:t.close()

def test_already_exited_recovers_before_http(our):
    p,s,launch=our
    p.poll.return_value=1
    client=Mock()
    client.post.return_value=Mock(status_code=200)
    assert mw.post(client,END).status_code==200
    assert client.post.call_count==1 and launch.call_count==1

def test_early_load_only_for_default_local_worker(monkeypatch):
    from rtsubs import components
    from rtsubs.servers import ServerManager
    monkeypatch.setattr(components,'missing',lambda *a,**kw:[])
    cfg=AppConfig()
    m=ServerManager()
    m._ensure=Mock()
    m.begin_browser_load(cfg)
    m.ensure(cfg)
    assert m._ensure.call_count==1 and m._loading is None
    cfg.translate.base_url='http://127.0.0.1:34567'
    m.begin_browser_load(cfg)
    assert m._loading is None
    m.stop(cfg)

def test_early_failure_is_reported_once(monkeypatch):
    from rtsubs import components
    from rtsubs.servers import ServerManager,ServerError
    monkeypatch.setattr(components,'missing',lambda *a,**kw:[True])
    cfg=AppConfig();m=ServerManager();m._ensure=Mock()
    m.begin_browser_load(cfg)
    with pytest.raises(ServerError):
        m.ensure(cfg)
    assert not m._ensure.called
    m.ensure(cfg)
    assert m._ensure.call_count==1
    m.stop(cfg)
