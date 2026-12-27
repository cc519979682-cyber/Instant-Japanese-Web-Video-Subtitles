"""Bounded, in-memory read-ahead for a plain same-origin MPEG-TS VOD playlist.

The browser supplies the original media URL. Restrict this optional path to
simple playlists. All other cases use the existing FFmpeg demuxer. No local
proxy or files, no content from another host and no write access to the page.
"""
from __future__ import annotations
from collections import deque
import math, queue, threading, time
from urllib.parse import urljoin, urlsplit
import requests

BLOCK=8192
QUEUE=96
PARALLEL=4
SLOW_LIMIT=6
WAIT_FIRST=1.6

def parse(raw,base):
    """Parse #EXTINF media playlists, not master, encrypted or byte-range playlists."""
    if len(raw)>2_000_000:
        return ()
    txt=raw.decode('utf-8-sig','replace')
    if not txt.startswith('#EXTM3U') or '#EXT-X-ENDLIST' not in txt:
        return ()
    invalid=('#EXT-X-KEY:', '#EXT-X-MAP:', '#EXT-X-GAP','#EXT-X-STREAM-INF:',
             '#EXT-X-BYTERANGE:', '#EXT-X-DISCONTINUITY', '#EXT-X-PART:', '#EXT-X-SKIP:',
             '#EXT-X-SESSION-KEY:', '#EXT-X-I-FRAMES-ONLY', '#EXT-X-DEFINE:')
    if any(x in txt for x in invalid):
        return ()
    origin=urlsplit(base)
    if origin.scheme not in ('http','https') or not origin.hostname or origin.username or origin.password:
        return ()
    items=[]
    t=0.0
    length=None
    for line in txt.splitlines():
        line=line.strip()
        if not line:
            continue
        if line.startswith('#EXTINF:'):
            if length is not None:
                return ()
            try:length=float(line[8:].split(',',1)[0])
            except ValueError:return ()
            if not math.isfinite(length) or not .15<=length<=30:
                return ()
            continue
        if line.startswith('#'):
            continue
        if not length or '\\' in line or any(ord(c)<32 for c in line):
            return ()
        url=urljoin(base,line)
        parsed=urlsplit(url)
        if (parsed.scheme!=origin.scheme or parsed.netloc.lower()!=origin.netloc.lower()
            or not parsed.path.lower().endswith(('.ts','.m2ts')) or parsed.fragment):
            return ()
        items.append((t,length,url))
        t+=length
        length=None
    return tuple(items) if items and length is None else ()

def plan(source, start, length):
    if not source.hls or getattr(source,'normal_hls',False):
        return None
    items=getattr(source,'playlist',())
    if not items:
        return None
    if abs(items[-1][0]+items[-1][1]-source.duration)>max(1.25,source.duration*.001):
        return None
    chunks=[url for t,d,url in items if t+d>start+.00001 and t<start+length+.02]
    if not chunks:
        return None
    first=next(t for t,d,url in items if t+d>start+.00001)
    return max(0,start-first),chunks

class Feeder:
    """Four requests, with up to two more for slow short segments only."""
    def __init__(self, stream, urls, pipe=None):
        self.urls=iter(urls)
        # On a 2 s playlist four outstanding requests only cover 8 s.
        # Allow one bounded expansion on a slow first response. Never
        # duplicate an existing request or widen the allowed origin.
        self.short=bool(len(urls)>PARALLEL and stream.length <= 2.6 * len(urls))
        self.pipe=pipe
        self.attached=threading.Event()
        if pipe is not None:
            self.attached.set()
        self.cancel=stream.cancel
        self.stop=threading.Event()
        self.headers={k:v for k,v in stream.source.headers.items()
            if k in ('Origin','Referer','User-Agent') and not any(ch in v for ch in '\r\n\0')}
        self.failure=False
        self.thread=threading.Thread(target=self._run,name="rtsubs-feed",daemon=True)
        self.thread.start()

    def attach(self, pipe):
        self.pipe=pipe
        self.attached.set()

    def stopped(self):
        return self.cancel.is_set() or self.stop.is_set()

    def _get(self,url,q):
        def offer(block):
            while not self.stopped():
                try:q.put(block,timeout=.15);return True
                except queue.Full:pass
            return False
        try:
            if self.stopped():
                return
            with requests.get(url,headers=self.headers,stream=True,allow_redirects=False,
                              timeout=(3.5,11)) as response:
                if response.status_code!=200:
                    raise ValueError('not a complete segment')
                received=0
                for b in response.iter_content(chunk_size=BLOCK):
                    if not b:
                        continue
                    if received==0 and (b[:1]!=b'G' or (len(b)>188 and b[188]!=71)):
                        raise ValueError('not an MPEG-TS packet')
                    received+=len(b)
                    if received>64*1024*1024 or not offer(b):
                        raise ValueError('segment too large or stopped')
                if received<188:
                    raise ValueError('empty segment')
            offer(None)
        except Exception:
            offer(False)

    def _run(self):
        active=deque()
        def submit():
            url=next(self.urls,None)
            if url:
                q=queue.Queue(QUEUE)
                active.append(q)
                threading.Thread(target=self._get,args=(url,q),name='rtsubs-ts',daemon=True).start()
        try:
            for _ in range(PARALLEL):submit()
            may_expand=self.short
            deadline=time.monotonic()+WAIT_FIRST
            # Fetch the opening audio concurrently with FFmpeg process creation.
            while not self.attached.wait(.08):
                if self.stopped():
                    return
            while active and not self.stopped():
                try:data=active[0].get(timeout=.15)
                except queue.Empty:
                    if may_expand and time.monotonic() >= deadline and not self.stopped():
                        may_expand=False
                        for _ in range(SLOW_LIMIT-PARALLEL):
                            submit()
                    continue
                # Healthy sources stay at four. Do not mistake backpressure
                # from the decoder or a later network error for a slow start.
                may_expand=False
                if data is False:
                    self.failure=True
                    return
                if data is None:
                    active.popleft()
                    submit()
                    continue
                data=memoryview(data)
                while data and not self.stopped():
                    n=self.pipe.write(data)
                    if not n:raise BrokenPipeError()
                    data=data[n:]
        except (OSError,ValueError):
            pass
        finally:
            self.stop.set()
            if self.pipe is not None:
                try:self.pipe.close()
                except OSError:pass

