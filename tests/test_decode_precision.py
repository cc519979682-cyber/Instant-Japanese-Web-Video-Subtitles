"""The media decoders share one sample format and sample clock."""
from __future__ import annotations

import queue
import subprocess

import numpy as np
import pytest

from rtsubs.config import SAMPLE_RATE
from rtsubs.offline import find_ffmpeg
from rtsubs.service import fast, sources


def _stream():
    s = object.__new__(fast.Stream)
    s.parts = queue.Queue()
    s.remainder = b""
    s.received = 0
    return s


@pytest.mark.parametrize("step", [1, 2, 3, 4, 7, 511, 2049, 8193])
def test_incomplete_pcm_bytes_and_media_time(step):
    src = np.linspace(-.00009, .00009, 2049, dtype="<f4")
    buf = src.tobytes()
    flow = _stream()
    parts = []
    for pos in range(0, len(buf), step):
        flow.parts.put(buf[pos:pos + step])
        parts.append(flow.drain())
        assert len(flow.remainder) < sources.SAMPLE_BYTES
    assert flow.received / fast.BYTES_PER_SECOND == src.size / SAMPLE_RATE
    assert not flow.remainder
    np.testing.assert_array_equal(np.concatenate(parts), src)


def test_pcm_copy_is_finite_writable_and_clipped():
    x = np.array([-2., -1., -.03, 1e-6, 1., 2., np.nan, np.inf, -np.inf], dtype="<f4")
    y = sources.decoded_audio(x.tobytes() + b"\x01\x00")
    assert y.dtype == np.float32 and y.flags.writeable
    np.testing.assert_array_equal(y, np.array([-1., -1., -.03, 1e-6, 1., 1., 0., 0., 0.], "f"))
    assert sources.decoded_audio(b"\x01").size == 0


@pytest.mark.parametrize("plan", [None, (.15, [])])
def test_stream_demuxers_use_same_precision(plan, monkeypatch):
    monkeypatch.setattr(fast, "find_ffmpeg", lambda: "ffmpeg")
    flow = _stream()
    flow.source = sources.MediaSource("direct", "local.wav")
    flow.plan, flow.start, flow.length = plan, .25, 2.
    cmd = flow._command()
    assert cmd[-3:] == ["-f", "f32le", "pipe:1"]


def test_ffmpeg_keeps_sub_lsb_audio(tmp_path):
    exe = find_ffmpeg()
    if not exe:
        pytest.skip("ffmpeg not installed")
    # Quiet consonants below one signed 16-bit step survive both decoders.
    path = tmp_path / "quiet.wav"
    x = np.sin(2 * np.pi * np.arange(SAMPLE_RATE) * 760 / SAMPLE_RATE).astype("<f4") * 1e-5
    subprocess.run([exe, "-loglevel", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE),
                    "-ac", "1", "-i", "pipe:0", "-c:a", "pcm_f32le", str(path)],
                   input=x.tobytes(), check=True, timeout=20)
    source = sources.MediaSource("direct", str(path))
    y = sources.decode_range(source, 0, 1, ffmpeg=exe)
    np.testing.assert_allclose(y, x, atol=1e-10)
    flow = _stream()
    flow.plan, flow.source, flow.start, flow.length = None, source, 0., 1.
    raw = subprocess.check_output(flow._command(), timeout=20)
    flow.parts.put(raw)
    z = flow.drain()
    np.testing.assert_array_equal(z, y)
    assert flow.received == fast.BYTES_PER_SECOND
