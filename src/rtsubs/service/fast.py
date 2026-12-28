"""Streaming path for the Windows browser host. No changes to the live/audio inputs.

One bounded PCM reader per in-flight direct stream. Only the engine thread does
inference. A seek aborts a read without blocking the browser's websocket thread.
Partial translations have a separate event and never enter the saved timeline.
"""
from __future__ import annotations

import copy
import logging
import queue
import subprocess
import threading
import time
from urllib.parse import urlsplit

import numpy as np

from .. import cues as layout
from ..audio.segmenter import Segmenter
from ..audio.vad import create_vad
from ..config import SAMPLE_RATE
from ..languages import canonical_name
from ..offline import find_ffmpeg
from ..translate import TranslationRequest
from . import sources, cache, prefetch

log = logging.getLogger(__name__)
BYTES_PER_SECOND = sources.SAMPLE_BYTES * SAMPLE_RATE
_READ_BYTES = 8192 * sources.SAMPLE_BYTES
_DRAIN_BYTES = 16384 * sources.SAMPLE_BYTES
NO_WINDOW = sources._NO_WINDOW
FAST_TIMEOUT = 16
READ_AHEAD = 120.0
PREVIEW_FIRST = 1.216
PREVIEW_STEP = 1.216

def guess_key(page, duration, language):
    return f"{sources._strip(page)}|{round(duration)}|{language}"

class Stream:
    """Decode sequentially while the GPU is running. Never buffer a whole movie."""
    def __init__(self, session, gap, wake):
        self.source = session.source
        self.start, self.limit = gap
        self.length = min(self.limit - self.start, READ_AHEAD)
        self.plan = prefetch.plan(self.source,self.start,self.length)
        self.jumped = time.monotonic() - getattr(session, "seek_priority", 0) < 2.5
        self.generation = session.generation
        self._wake = wake
        self.parts = queue.Queue(maxsize=136)
        self.cancel = threading.Event()
        self.done = False
        self.error = False
        self.proc = None
        self.began = self.last = time.monotonic()
        self.input_bytes = 0
        self.received = 0
        self.segmenter = None
        self.preview_id = None
        self.pending_preview = None
        self.last_preview_duration = 0.0
        self.safe = self.start
        self.last_save = self.start
        self.piece = None
        self.last_status = self.began
        self.remainder = b""
        threading.Thread(target=self._read, daemon=True, name="rtsubs-decode").start()

    def abort(self):
        self.cancel.set()
        p = self.proc
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
        self._wake()

    def is_current(self, s):
        return self.generation == s.generation and not (s.closed or self.cancel.is_set())

    def _command(self):
        exe = find_ffmpeg()
        if not exe:
            raise RuntimeError("ffmpeg missing")
        args = [exe, "-hide_banner", "-nostdin", "-loglevel", "error"]
        if self.plan:
            offset,_=self.plan
            args+=["-f","mpegts","-probesize","32768","-analyzeduration","100000",
                   "-fpsprobesize","0","-i","pipe:0"]
            if offset>.0005:
                args+=["-ss",f"{offset:.5f}"]
            return args+["-t",f"{self.length:.4f}","-map","0:a:0","-vn","-sn","-dn",
                         "-ac","1","-ar",str(SAMPLE_RATE),"-flush_packets","1","-f",sources.PCM_FORMAT,"pipe:1"]
        if self.source.url.startswith(("http://","https://")):
            args += ["-protocol_whitelist", "http,https,tcp,tls,crypto", "-rw_timeout", "10000000", "-reconnect", "1", "-reconnect_streamed", "1",
                     "-reconnect_delay_max", "2"]
            if self.source.headers:
                lines = "".join(f"{k}: {v}\r\n" for k,v in self.source.headers.items()
                                if k in ("User-Agent","Origin","Referer") and
                                not any(c in v for c in "\r\n\0"))
                if lines:
                    args += ["-headers", lines]
        if self.source.hls:
            args.extend(sources._lenient_hls_options(exe))
            args += ["-probesize", "32768", "-analyzeduration", "150000", "-fpsprobesize", "0"]
        if self.start > .0005:
            args += ["-ss", f"{self.start:.4f}"]
        args += ["-i", self.source.url, "-t", f"{self.length:.4f}", "-map", "0:a:0",
                 "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-flush_packets",
                 "1", "-f",sources.PCM_FORMAT,"pipe:1"]
        return args

    def _read(self):
        feeder=None
        try:
            if self.cancel.is_set():
                return
            if self.plan:
                feeder=prefetch.Feeder(self,self.plan[1])
            args = self._command()
            if self.cancel.is_set():
                return
            p = self.proc = subprocess.Popen(
                args, stdin=subprocess.PIPE if self.plan else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0, creationflags=NO_WINDOW)
            if feeder is not None:
                feeder.attach(p.stdin)
            while not self.cancel.is_set():
                block = p.stdout.read(_READ_BYTES)
                if not block:
                    break
                self.last = time.monotonic()
                self.input_bytes += len(block)
                while not self.cancel.is_set():
                    try:
                        self.parts.put(block,timeout=.16)
                        self._wake()
                        break
                    except queue.Full:
                        self.last = time.monotonic()
            if not self.cancel.is_set():
                self.error = p.wait(timeout=2) != 0 or not self.input_bytes or bool(feeder and feeder.failure)
        except Exception as ex:
            # Never write headers, cookies or URLs to performance logs.
            if not self.cancel.is_set():
                log.info("decoder fallback (%s)", type(ex).__name__)
            self.error = True
        finally:
            if feeder is not None:
                feeder.stop.set()
            p = self.proc
            if p is not None:
                if p.poll() is None:
                    try: p.kill()
                    except OSError: pass
                try: p.wait(timeout=1)
                except Exception: pass
                if p.stdout:
                    p.stdout.close()
            self.done = True
            self._wake()

    def drain(self):
        data = bytearray(self.remainder)
        while len(data) < _DRAIN_BYTES:
            try:
                data.extend(self.parts.get_nowait())
            except queue.Empty:
                break
        n = len(data) - len(data) % sources.SAMPLE_BYTES
        self.remainder = bytes(data[n:])
        self.received += n
        return sources.decoded_audio(data)

class FastEngine:
    def prepare(self, sid, page, url, agent, target, spoken):
        """Overlap plain HLS audio preparation with the player's initial buffering.
        Only a bounded prefix is read, and no output is shown, saved or exported
        unless the same player confirms its URL, duration and language selection.
        """
        from .engine import Session
        previous = self.sessions.get(sid)
        if previous and previous.priming and not previous.source and previous.prime_url!=url:
            self._close(previous)
            self.sessions.pop(sid,None)
        if (sid in self.sessions or not page.startswith(("http://","https://"))
            or not url.startswith(("https://","http://"))
            or any(c in page+url+agent for c in "\r\n\0")
            or sum(x.priming and not x.closed for x in list(self.sessions.values()))>=2):
            return
        s=Session(sid,page,target,spoken=spoken,priming=True,prime_url=url,
                  media_urls=[url],headers={"Referer":page,"User-Agent":agent})
        self.sessions[sid]=s
        def resolve():
            try:
                src=sources.direct_source([url],s.headers,0,"",[],playlist=True)
                playlist=getattr(src,"playlist",())
                if not playlist or s.closed or not s.priming or self._stop.is_set():
                    return
                duration=playlist[-1][0]+playlist[-1][1]
                src.duration=s.duration=duration
                src.cache_key=f"{sources._strip(page)}|{round(duration)}"
                cached=cache.load(f"{src.cache_key}|{spoken}")
                if cached and abs(cached.get("duration",0)-duration)<.3:
                    s.restore(cached)
                    if s.next_gap() is None and all(s.text_for(x,s.target) is not None for x in s.sentences):
                        s.cached_only=True
                if s.closed or self._stop.is_set() or not s.priming:
                    return
                s.state="ready" if s.cached_only else "working"
                s.source=src
                self._mark(s,"early_source")
                if not s.cached_only and self._asr is None:
                    self._begin(s,s.next_gap())
                self._wake()
            except Exception as ex:
                log.info("early start skipped (%s)",type(ex).__name__)
        threading.Thread(target=resolve,daemon=True,name="rtsubs-playlist").start()

    def _preload(self, s):
        """Exact cache hit before probing the website, including partial caches."""
        key = guess_key(s.page_url, s.duration, s.spoken)
        data = cache.load(key)
        if not isinstance(data,dict) or s.closed or not s.duration or abs(data.get("duration",0)-s.duration)>.2:
            return False
        try:
            s.restore(data)
            cues = s.cues()
        except (KeyError, ValueError, TypeError, IndexError):
            return False
        if cues:
            self._send(s.sid, {"type":"cues","language":s.target,"cues":cues})
            self._mark(s, "cache")
        if s.next_gap() is None and all(s.text_for(x,s.target) is not None for x in s.sentences):
            s.state, s.message = "ready", ""
            s.cached_only = True
            self._status(s)
            return True
        return False

    def _mark(self, s, what):
        if what in s.measures:
            return
        s.measures.add(what)
        log.info("timing %s %d ms", what, round(1000*(time.monotonic()-s.clock)))

    def _cancel_stream(self, s):
        s.early_preview=None
        s.generation += 1
        flow, s.stream = s.stream, None
        if flow is not None:
            flow.abort()
        if not s.closed and not s.priming:
            self._send(s.sid, {"type":"preview", "cues":[]})

    def _eligible(self, s):
        src = s.source
        if not src or s.classic or s.closed:
            return False
        if src.tier == "direct":
            return src.hls or urlsplit(src.url).path.lower().endswith(
                (".mp4", ".webm", ".ogg", ".mov", ".m4a", ".mp3", ".m4v", ".mkv", ".aac"))
        return bool(src.download and src.download.finished and not src.download.error)

    def _begin(self, s, gap):
        if self._stop.is_set() or s.closed or s.stream or not self._eligible(s) or not gap:
            return
        if (self.cfg.asr.backend == "reazon-ja" and s.spoken == "Japanese"
                and time.monotonic() - getattr(s, "seek_priority", 0) < 2.5):
            gap = self._seek_context(s, gap)
        flow = Stream(s, gap, self._wake)
        if s.closed or s.stream is not None or flow.generation != s.generation:
            flow.abort()
            return
        s.stream = flow
        s.waiting = False
        s.state, s.message = "working",""

    @staticmethod
    def _seek_context(s, gap):
        """Keep up to 1.25 s of context already in the first requested TS."""
        start, end = gap
        if not (getattr(s.source, "hls", False) and not getattr(s.source, "normal_hls", False)
                and 0 < start < s.position and abs(s.position-start-1.0)<.02):
            return gap
        covering = next((a for a,d,_ in getattr(s.source,"playlist",()) if a<=start<a+d),None)
        if covering is None or start-covering > 1.25 or covering >= start-.001:
            return gap
        if any(a < start and b > covering+.001 for a,b in s.coverage):
            return gap
        return covering,end

    def _recognize(self, s, flow, seg, trim=False):
        audio=seg.audio
        if trim and seg.is_final and not seg.forced:
            # VAD requires a long pause to decide boundaries. The acoustic
            # model only needs half a second of that known silent suffix.
            cut=max(0,(flow.segmenter.vad_cfg.min_silence_ms//32-16)*512)
            if 0<cut<len(audio)-8000:
                audio=audio[:-cut]
        # A frame of neutral pre-roll makes the onset of short Japanese
        # utterances less sensitive to the exact AAC/VAD boundary. Do not
        # change the transcript, saved timestamps or boundaries between turns.
        if (s.spoken=="Japanese" and seg.is_final and not seg.forced
                and not getattr(seg,"continued",False) and audio.size<=3*SAMPLE_RATE):
            audio=np.pad(audio,(512,0))
        if self.cfg.asr.backend == "reazon-ja" and s.spoken == "Japanese":
            hyp = self._asr.transcribe(audio, language=s.spoken, partial=not seg.is_final)
        else:
            hyp = self._asr.transcribe(audio, language=s.spoken, context=self.cfg.asr.context_prompt)
        if not flow.is_current(s):
            return "", ""
        return hyp.text.strip(), canonical_name(hyp.language, default="")

    def _preview(self, s, flow, seg):
        # Only for an active playhead without a committed line. A preview never
        # becomes part of a saved transcript and has no influence on future prompts.
        t = flow.start + seg.start_time
        lite = self.cfg.asr.backend == "reazon-ja" and s.spoken == "Japanese"
        first, step = (1.12, .448) if lite else (PREVIEW_FIRST, PREVIEW_STEP)
        if (t>s.position+2.8 or t+seg.duration+1.4<s.position
                or seg.duration<first or not flow.is_current(s)):
            return
        if flow.preview_id == seg.utterance_id:
            if seg.duration+.0001 < flow.last_preview_duration + step:
                return
        # Give the first utterance at the playhead one prompt preview,
        # even if buffered audio arrived in a burst. Never churn on backfill.
        initial = (s.spoken=="Japanese" and s.target=="Chinese" and getattr(flow,"plan",None)
                   and flow.preview_id is None and s.position-.75<=t<=s.position+1.55
                   and (lite or time.monotonic()-flow.began>.6) and "line" not in s.measures)
        if (flow.parts.qsize()>24 or flow.done) and not initial:
            return
        flow.preview_id,flow.last_preview_duration = seg.utterance_id,seg.duration
        target=s.target
        try:
            transcript,lang=self._recognize(s,flow,seg)
            if not transcript or len(transcript.strip(" 、。？！…,.!?"))<2:
                return
            if seg.duration<1.55:
                # Don't turn a short particle or a clipped syllable into a whole
                # sentence. Wait for more context instead.
                clean=transcript.rstrip(" 、。？！…,.!?")
                if len(clean)<5 or clean.endswith(("は","が","で","に","を","の","と","て","から","けど")):
                    return
            if target=="original":
                text=transcript
            else:
                text=self._translator.translate(TranslationRequest(
                    text=transcript,source_language=lang,target_language=target,
                    history=(),is_final=False)).text.strip()
        except Exception as ex:
            log.debug("preview unavailable (%s)",type(ex).__name__)
            return
        if not text or not flow.is_current(s) or s.target!=target:
            return
        end=min(flow.limit,t+seg.duration+1.6)
        row=[round(t,3),round(end,3),text]
        if s.priming:
            s.early_preview=row
        else:
            self._send(s.sid, {"type":"preview","cues":[row]})
        self._mark(s,"preview")

    def _commit_japanese(self, s, flow, seg, trim):
        from .engine import Sentence
        audio = seg.audio
        # The acoustic pass trims the edges once. Keep VAD audio identical to live.
        if seg.carry_samples and flow.piece:
            pieces = self._asr.fragments(audio, previous=flow.piece.text, carry=seg.carry_samples)
        else:
            pieces = self._asr.fragments(audio)
        if not flow.is_current(s):
            return
        s.early_preview = None
        start = at = flow.start + seg.start_time
        end = min(flow.limit, start + seg.duration)
        for index, (pos, transcript) in enumerate(pieces):
            finish = end if index+1 == len(pieces) else min(end, start+pos/SAMPLE_RATE)
            if not flow.is_current(s) or finish <= at:
                return
            part = layout.Segment(at, finish, transcript, "Japanese")
            prev = flow.piece
            # Keep complete, punctuated lines. Merge only an unfinished phrase
            # with the next clause. This keeps Japanese particles in context.
            if prev and prev in s.sentences:
                if prev.text.endswith(("が","は","を","て","も","の","に","と","から","けど")):
                    merged = layout.merge_segments([
                        layout.Segment(prev.start, prev.end, prev.text, prev.language), part])
                    if len(merged) == 1:
                        part = merged[0]
                        s.sentences.remove(prev)
                        for translations in s.translations.values():
                            translations.pop(prev.key, None)
                if prev in s.sentences and part.start < prev.end and prev.end-part.start <= .45:
                    part.start = prev.end
            if part.end > part.start:
                added = s.add_sentences([Sentence(part.start,part.end,part.text,part.language)])
                if added:
                    flow.piece = added[0]
                    if s.target != "original":
                        self._translate(s,added,s.target)
                    if not flow.is_current(s):
                        return
                    self._publish(s)
                    self._mark(s,"line")
            at = finish
        self._advance(s,flow,end)
        # Persist the first useful line, then checkpoint at coverage boundaries.
        # Finish/close still performs a final flush. No full rewrite per clause.
        if flow.last_save <= flow.start and s.sentences:
            self._save(s)
            flow.last_save = flow.safe
        if not s.priming and flow.preview_id is not None:
            self._send(s.sid, {"type":"preview","cues":[]})
            flow.preview_id = None

    def _commit(self,s,flow,seg,trim=True):
        if self.cfg.asr.backend == "reazon-ja" and s.spoken == "Japanese":
            return self._commit_japanese(s, flow, seg, trim)
        from .engine import Sentence
        transcript,lang=self._recognize(s,flow,seg,trim=trim)
        if not flow.is_current(s):
            return
        s.early_preview=None
        start=flow.start+seg.start_time
        end=min(flow.limit,start+seg.duration)
        if not transcript or end<=start:
            if flow.preview_id==seg.utterance_id and not s.priming:
                self._send(s.sid,{"type":"preview","cues":[]})
            return
        # If a new segment finishes a short preceding fragment, replace the two
        # with the same merged sentence as the original offline layout would use.
        part=layout.Segment(start,end,transcript,lang)
        prior=flow.piece
        if prior and prior in s.sentences:
            merged=layout.merge_segments([layout.Segment(prior.start,prior.end,prior.text,prior.language),part])
            if len(merged)==1:
                part=merged[0]
                s.sentences.remove(prior)
                for translations in s.translations.values():
                    translations.pop(prior.key,None)
            elif start<prior.end and prior.end-start<=.45:
                part.start=prior.end
        if part.start>=part.end:
            return
        added=s.add_sentences([Sentence(part.start,part.end,part.text,part.language)])
        if added:
            flow.piece=added[0]
            if s.target!="original":
                self._translate(s,added,s.target)
        if not flow.is_current(s):
            return
        self._advance(s,flow,end)
        self._save(s)
        flow.last_save=flow.safe
        self._publish(s)
        self._mark(s,"line")
        if not s.priming and flow.preview_id is not None:
            self._send(s.sid, {"type":"preview","cues":[]})
            flow.preview_id=None

    def _advance(self,s,flow,t):
        if t>flow.safe and flow.is_current(s):
            flow.safe=min(t,flow.limit)
            s.add_coverage(flow.start,flow.safe)
            if flow.safe-flow.last_save >= 12:
                self._save(s)
                flow.last_save=flow.safe
            if time.monotonic()-flow.last_status > 0.55:
                self._status(s)
                flow.last_status=time.monotonic()

    def _finish_flow(self,s,flow,bad=False):
        if not flow.is_current(s):
            return
        if bad:
            # Resume from the last safe checkpoint with upstream compatibility
            # options. No unprocessed audio is marked complete on a bad read.
            if flow.plan:
                flow.source.normal_hls=True
                log.info("retry with normal HLS demuxer")
            else:
                s.classic=True
                log.info("switching to compatibility decoder at a saved boundary")
        if s.stream is flow:
            s.stream=None
        flow.abort()
        if not s.priming:
            self._send(s.sid,{"type":"preview","cues":[]})
        self._save(s)
        self._publish(s)

    def _pump(self,s):
        flow=s.stream
        if flow is None:
            self._begin(s,s.next_gap())
            flow=s.stream
        if flow is None or not flow.is_current(s):
            return False
        if flow.segmenter is None:
            seg_cfg=copy.copy(self.cfg.segmenter)
            seg_cfg.min_partial_ms=round(PREVIEW_FIRST*1000)
            seg_cfg.partial_interval_ms=round(PREVIEW_STEP*1000)
            if s.spoken == "Japanese" and self.cfg.asr.backend == "reazon-ja":
                seg_cfg.min_partial_ms = 1120
                seg_cfg.partial_interval_ms = 448
            # The VAD keeps state across frames. Different tabs must not share it.
            voice=copy.copy(self.cfg.vad)
            if s.spoken == "Japanese" and self.cfg.asr.backend == "reazon-ja":
                from ..lite import japanese_voice
                japanese_voice(voice)
            # Preserve longer pauses for Japanese only. Do not affect live
            # captioning or a user's custom value outside the installed preset.
            if s.spoken=="Japanese" and voice.min_silence_ms==1050:
                voice.min_silence_ms=1152
            flow.segmenter=Segmenter(create_vad(voice),voice,seg_cfg)
            flow.segmenter.reset()
        if flow.parts.empty():
            if flow.done and flow.parts.empty():
                length=flow.received/BYTES_PER_SECOND
                truncated=length+1.0<flow.length and length<.97*flow.length
                if flow.error or truncated:
                    self._finish_flow(s,flow,bad=True)
                    return True
                for seg in flow.segmenter.flush():
                    self._commit(s,flow,seg,trim=False)
                self._advance(s,flow,flow.start+flow.length)
                self._finish_flow(s,flow)
                return True
            if (flow.pending_preview is not None and not flow.done and
                    time.monotonic()-flow.last>=.042):
                # A gap in the data. Use the best available partial now.
                seg,flow.pending_preview=flow.pending_preview,None
                self._preview(s,flow,seg)
                return True
            if time.monotonic()-flow.last>FAST_TIMEOUT:
                self._finish_flow(s,flow,bad=True)
                return True
            return False
        data=flow.drain()
        if not data.size:
            return False
        self._mark(s,"audio")
        events=flow.segmenter.feed(data)
        for seg in events:
            if not flow.is_current(s):
                return False
            if seg.is_final:
                flow.pending_preview=None
                self._commit(s,flow,seg)
            elif not any(e.is_final and e.utterance_id==seg.utterance_id for e in events):
                if (flow.jumped and self.cfg.asr.backend=="reazon-ja" and s.spoken=="Japanese"
                        and flow.start+seg.start_time<=s.position+1.55 and "line" not in s.measures):
                    # During a fast burst let decoded audio complete the first
                    # phrase before translating its clipped opening.
                    flow.pending_preview=seg
                else:
                    self._preview(s,flow,seg)
        if not flow.is_current(s):
            return False
        if not flow.segmenter.in_speech:
            position=flow.start+flow.received/BYTES_PER_SECOND
            # Stop on a pause, not halfway through the last word of the block.
            self._advance(s,flow,max(flow.start,position-.55))
            if flow.length>=READ_AHEAD and position>flow.start+READ_AHEAD-14:
                self._finish_flow(s,flow)
        return True

