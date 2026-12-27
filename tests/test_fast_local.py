"""Coverage for timing, fallback and isolation. No external network."""
import time
from types import SimpleNamespace
import pytest
from rtsubs.service import cache, sources, prefetch
from rtsubs.service.engine import Engine, Session, Sentence
from rtsubs.config import AppConfig
from rtsubs.service.fast import guess_key

base='https://example.invalid/movie/'
media=base+'list.m3u8'
raw=b'#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:2.000,\nseg0.ts?clip=1\n#EXTINF:2.00,\nseg1.ts\n#EXT-X-ENDLIST\n'

def test_continuous_playlist_seeks_to_correct_ts_without_opening_the_intro():
    src=sources.MediaSource('direct',media,duration=4,hls=True)
    src.playlist=prefetch.parse(raw,media)
    offset,urls=prefetch.plan(src,2.2,1.5)
    assert abs(offset-.2)<.0001 and urls==[base+'seg1.ts']
    assert prefetch.plan(src,0,4)[1]==[base+'seg0.ts?clip=1',base+'seg1.ts']

@pytest.mark.parametrize('data',[
    raw.replace(b'#EXT-X-ENDLIST',b''),raw.replace(b'seg1.ts',b'https://other.invalid/s.ts'),
    raw.replace(b'seg0.ts',b'seg0.m4s'),raw.replace(b'2.000',b'nan'),raw.replace(b'seg0.ts',b'file:///test.ts'),
    raw.replace(b'#EXTINF:',b'#EXT-X-DISCONTINUITY\n#EXTINF:'),
    raw.replace(b'#EXTINF:',b'#EXT-X-KEY:METHOD=AES-128\n#EXTINF:'),
    raw.replace(b'#EXTINF:',b'#EXT-X-MAP:URI="init.mp4"\n#EXTINF:'),
    raw.replace(b'#EXTINF:',b'#EXT-X-BYTERANGE:300@0\n#EXTINF:')])
def test_non_plain_streams_stay_with_compatible_path(data):
    assert not prefetch.parse(data,media)

def test_exact_completed_cache_returns_immediately_without_origin(tmp_path,monkeypatch):
    monkeypatch.setattr(cache,'CACHE_DIR',tmp_path)
    s=Session("x",base,"Chinese","Japanese",duration=4)
    s.sentences=[Sentence(.2,2.2,'試験。','Japanese')]
    s.translations={'Chinese':{'0.20':'测试。'}};s.add_coverage(0,4)
    cache.save(guess_key(base,4,'Japanese'),s.snapshot())
    out=[]
    eng=Engine(AppConfig(),lambda i,m:out.append(m))
    other=Session('x',base,'Chinese','English',duration=4)
    assert not eng._preload(other) and not out
    wrong=Session('x',base,'Chinese','Japanese',duration=4.4)
    assert not eng._preload(wrong) and not out
    good=Session('x',base,'Chinese','Japanese',duration=4)
    assert eng._preload(good)
    assert out[0]['cues'][0][-1]=='测试。' and good.cached_only
    assert out[-1]['state']=='ready'

def test_early_cues_only_sent_after_metadata_confirmation(tmp_path,monkeypatch):
    monkeypatch.setattr(cache,'CACHE_DIR',tmp_path)
    s=Session('one',base,'Chinese','Japanese',duration=4,prime_url=media,priming=True)
    s.source=sources.MediaSource('direct',media,duration=4,hls=True,cache_key=base+'|4')
    s.sentences=[Sentence(.2,2.2,'試験。','Japanese')]
    s.translations={'Chinese':{'0.20':'测试。'}};s.add_coverage(0,4)
    out=[];e=Engine(AppConfig(),lambda i,m:out.append(m));e.sessions[s.sid]=s
    e._publish(s);e._save(s)
    assert not out and not list(tmp_path.glob('*.json'))
    e.open('one',base,[media],{},4,0,'Chinese','Japanese')
    assert e.sessions['one'] is s and not s.priming
    assert out[0]['cues'][0][-1]=='测试。'
    assert list(tmp_path.glob('*.json'))

def test_no_prime_reuse_for_different_media_or_duration(monkeypatch):
    for url,dur in [(media+'?other',4),(media,12)]:
        out=[];e=Engine(AppConfig(),lambda i,m:out.append(m))
        s=Session('x',base,'Chinese','Japanese',duration=4,prime_url=media,priming=True)
        s.source=sources.MediaSource('direct',media,duration=4,hls=True)
        s.sentences=[Sentence(.2,2.2,'試験。','Japanese')]
        s.translations={'Chinese':{'0.20':'测试。'}}
        e.sessions[s.sid]=s
        monkeypatch.setattr(e,'_resolve',lambda *args:None)
        e.open('x',base,[url],{},dur,0,'Chinese','Japanese')
        assert s.closed and s is not e.sessions['x'] and not any(m.get('cues') for m in out)

def test_seek_aborts_only_obsolete_download():
    out=[]
    e=Engine(AppConfig(),lambda i,m:out.append(m))
    s=Session('one',base,'Chinese','Japanese',duration=200)
    e.sessions[s.sid]=s
    s.stream=SimpleNamespace(start=0,received=32000*12,abort=lambda:out.append('aborted'))
    e.seek('one',2.6)
    e.seek('one',8.3,True)
    assert s.stream and not s.generation
    e.seek('one',75,True)
    assert s.stream is None and s.generation==1 and 'aborted' in out
    assert any(isinstance(x,dict) and x.get('type')=='preview' and x['cues']==[] for x in out)

def test_partial_results_cannot_enter_saved_or_exported_track():
    out=[]
    e=Engine(AppConfig(),lambda i,m:out.append(m))
    e._recognize=lambda *args:('聞こえますか','Japanese')
    e._translator=SimpleNamespace(translate=lambda m:SimpleNamespace(text='听得见吗？'))
    s=Session('one',base,'Chinese','Japanese',duration=200)
    flow=SimpleNamespace(start=0,limit=20,is_current=lambda s:True,preview_id=None,parts=SimpleNamespace(qsize=lambda:0),done=False)
    seg=SimpleNamespace(start_time=0,duration=1.6,utterance_id=2)
    e._preview(s,flow,seg)
    assert out[0]['type']=='preview' and out[0]['cues'][0][-1]=='听得见吗？'
    assert not s.snapshot()['sentences'] and not s.snapshot()['translations'] and not s.cues()

def test_plain_hls_hint_without_filename(tmp_path,monkeypatch):
    import http.server,threading
    class Fixture(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type","application/vnd.apple.mpegurl")
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0), Fixture)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        url=f'http://127.0.0.1:{server.server_port}/watch?id=42'
        source=sources.direct_source([url],{},4,'media',[],playlist=True)
        assert source.hls and len(source.playlist)==2
    finally:
        server.shutdown()
        server.server_close()

def test_priming_holds_preview_until_video_identity_matches():
    out=[]
    eng=Engine(AppConfig(),lambda i,m:out.append(m))
    s=Session('x',base,'Chinese','Japanese',duration=4,priming=True,prime_url=media)
    s.source=sources.MediaSource('direct',media,duration=4,hls=True)
    s.early_preview=[0,2,'听得见吗？']
    eng.sessions['x']=s
    eng._publish(s)
    assert out==[]
    eng.open('x',base,[media],{},4,0,'Chinese','Japanese',playlist=media)
    assert [m['cues'] for m in out if m['type']=='preview']==[[s.early_preview]]

