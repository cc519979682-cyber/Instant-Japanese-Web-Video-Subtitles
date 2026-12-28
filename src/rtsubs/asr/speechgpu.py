"""Persistent, offline speech.cpp worker. No server socket or temporary audio files."""
from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
import queue
import subprocess
import threading

import numpy as np

from ..config import ENGINE, MODELS_DIR

log = logging.getLogger(__name__)
RUNTIME = ENGINE / "speech" / "speech.exe"
MODEL = MODELS_DIR / "haas-ja-flow" / "Haas-616M-ja-v1.0-Q5_K.gguf"


class SpeechGpu:
    """One request in flight, protected by the recognizer lock.

    The I/O thread owns both pipes so a stalled driver or partial write is
    subject to the same time limit as inference. No transcripts in the logs.
    """
    def __init__(self, model: Path = MODEL, exe: Path = RUNTIME, device="auto"):
        if not model.is_file() or not exe.is_file():
            raise FileNotFoundError("Local Vulkan recognizer is missing")
        from ..servers import _KillOnClose
        self.device = device
        self._job = _KillOnClose()
        self._tx = queue.Queue(maxsize=1)
        self._rx = queue.Queue(maxsize=2)
        self._closed = False
        self._counter = 0
        self._proc = subprocess.Popen(
            [str(exe), "worker", str(model), "--device", device, "--threads", "4"],
            cwd=exe.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            self._job.adopt(self._proc.pid)
            self._thread = threading.Thread(target=self._io, name="rtsubs-gpu-io", daemon=True)
            self._thread.start()
            hello = self._answer(24.)
            if (hello.get("type") != "ready" or hello.get("protocol") != 4 or
                    hello.get("model", {}).get("name") != "Haas-ja-v1.0"):
                raise RuntimeError("Unexpected speech.cpp protocol or model")
        except Exception:
            self.close()
            raise

    def _io(self):
        p = self._proc
        try:
            with p.stdin, p.stdout:
                while True:
                    line = p.stdout.readline(2 * 1024 * 1024)
                    if not line:
                        break
                    msg = json.loads(line)
                    if msg.get("type") == "progress":
                        continue
                    self._rx.put_nowait(msg)
                    if msg.get("type") not in ("ready", "end"):
                        return
                    packet = self._tx.get()
                    if packet is None:
                        return
                    p.stdin.write(packet)
                    p.stdin.flush()
        except (OSError, TypeError, ValueError, AttributeError, queue.Full):
            pass
        finally:
            try:
                self._rx.put_nowait(None)
            except queue.Full:
                pass

    def _answer(self, timeout):
        try:
            data = self._rx.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("Vulkan worker timed out") from None
        if not isinstance(data, dict) or data.get("type") == "error":
            raise RuntimeError("Vulkan worker stopped")
        return data

    def decode(self, audio):
        if self._closed or self._proc.poll() is not None:
            raise RuntimeError("Vulkan worker unavailable")
        self._counter += 1
        uid = str(self._counter).encode("ascii")
        x = np.rint(np.clip(audio * 32768, -32768, 32767)).astype("<i2")
        packet = (b'{"type":"chunk","id":"' + uid + b'","seq":0,"pcm":"' +
                  base64.b64encode(x) + b'"}\n{"type":"transcribe","id":"' +
                  uid + b'","sample_rate":16000,"timestamps":true}\n')
        self._tx.put_nowait(packet)
        data = self._answer(3.5)
        if (data.get("type") != "end" or data.get("id") != str(self._counter)
                or not isinstance(data.get("text"), str)):
            raise RuntimeError("Invalid speech result")
        return data

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._tx.put_nowait(None)
        except queue.Full:
            pass
        try:
            self._proc.wait(timeout=.45)
        except subprocess.TimeoutExpired:
            try:
                self._proc.kill()
                self._proc.wait(timeout=.45)
            except (OSError, subprocess.TimeoutExpired):
                # A stalled driver can defer process exit. Still release our
                # kill-on-close job and let the caller select the CPU path.
                log.warning("GPU worker did not exit promptly, releasing job")
        thread = getattr(self, "_thread", None)
        if thread is not None:
            thread.join(timeout=.25)
        if self._job.handle:
            self._job._k32.CloseHandle(self._job.handle)
            self._job.handle = None
