"""Optional noise-aware second listening for Japanese finals, on a private copy.

No state is carried between windows. Replaying a review and a final of the same
utterance produces bit-identical arrays for AcousticWindow. All variants stay
on the original 16 kHz sample grid.
"""
from __future__ import annotations

import numpy as np

_N = 512
_HOP = 160
_WINDOW = np.sqrt(np.hanning(_N)).astype(np.float32)
_HZ = np.fft.rfftfreq(_N, 1 / 16000)
_PRESENCE = 1.0 - 1.0 / (1.0 + (_HZ / 90.0) ** 4)


def persistent_floor(samples):
    """Ignore zero padding. Require enough real audio and a steady, high floor."""
    if samples.size < 12800 or samples.ndim != 1:
        return False
    frames = samples[:samples.size // 320 * 320].reshape(-1, 320)
    power = (frames * frames).mean(axis=1)
    peak = power.max()
    if not np.isfinite(peak) or peak <= 1e-8:
        return False
    active = power[power > peak * 1e-8]
    if active.size < 32:
        return False
    floor, median, speech = np.quantile(active, [.10, .50, .95])
    # About 14 dB of dynamic range, with at least half the frames near
    # the floor. Constant-level non-speech is not a reason to re-decode.
    return bool(1.6 * floor < speech < 25 * floor and median < 4 * floor)


class NoiseProfile:
    """A local spectral noise estimate with a soft gain and no look-ahead."""

    def __init__(self, audio):
        self.size = audio.size
        frames = np.lib.stride_tricks.sliding_window_view(np.pad(audio, _N), _N)[::_HOP]
        self.spectrum = np.fft.rfft(frames * _WINDOW)
        power = self.spectrum.real ** 2 + self.spectrum.imag ** 2
        level = power.sum(axis=1)
        self.valid = power[level > level.max() * 1e-7]
        surround = np.pad(power, ((1, 1), (0, 0)), mode="edge")
        self.local = .65 * power + .175 * (surround[2:] + surround[:-2])

    def variant(self, quantile, strength):
        i = int(len(self.valid) * quantile)
        noise = np.partition(self.valid, i, axis=0)[i]
        gain = self.local / (self.local + strength * noise + 1e-11)
        return self._render(.07 + .93 * gain)

    def contrast(self):
        """Emphasize spectral peaks against nearby bins, not overall volume."""
        power = self.local
        # A moving mean over 13 bins (about 400 Hz). Use a private sum
        # buffer rather than a 3D framing array on long phrases.
        padded = np.pad(power, ((0, 0), (6, 6)), mode="edge")
        sums = np.cumsum(np.pad(padded, ((0, 0), (1, 0))), axis=1)
        near = (sums[:, 13:] - sums[:, :-13]) / 13
        return self._render(.18 + 1.06 * power / (power + 2. * near + 1e-10))

    def _render(self, gain):
        frames = np.fft.irfft(self.spectrum * gain * _PRESENCE, n=_N)
        out = np.zeros(self.size + 2 * _N, dtype=np.float32)
        step = (_N + _HOP - 1) // _HOP
        # Only nonoverlapping windows are written in any one operation.
        views = np.lib.stride_tricks.sliding_window_view(out, _N, writeable=True)[::_HOP]
        for j in range(step):
            views[j::step] += frames[j::step] * _WINDOW
        return out[_N:_N + self.size] * (2.0 * _HOP / _N)


def profile(audio):
    if not persistent_floor(audio):
        return None
    try:
        result = NoiseProfile(audio)
        return result if len(result.valid) >= 15 else None
    except (ArithmeticError, ValueError, MemoryError):
        # The ordinary timing check remains available if the optional
        # noise estimator cannot be built.
        return None


def disputed_views(audio):
    """Optional extra views of a disputed final with a changing noise floor.

    Preserve sample positions. Only normalise the analysis copies. Clean
    speech with a large dynamic range uses the usual timing shifts.
    """
    if audio.ndim != 1 or not 12800 <= audio.size <= 178000:
        return None
    try:
        frames = audio[:audio.size // 320 * 320].reshape(-1, 320)
        power = np.mean(frames * frames, axis=1)
        active = power[power > power.max() * 1e-8]
        if active.size < 20:
            return None
        low, mid, top = np.quantile(active, [.10, .50, .95])
        if top < 1.6 * low or (top > 1585 * low and top > 10 * mid):
            return None
        bg = NoiseProfile(audio)
        if len(bg.valid) < 15:
            return None
        views = (bg.variant(.10, 2.2), bg.variant(.24, 4.), bg.contrast())
        for view in views:
            peak = float(np.max(np.abs(view)))
            if not np.isfinite(peak) or peak < .0001:
                return None
            view *= .94 / peak
        return views
    except (ArithmeticError, ValueError, MemoryError):
        return None
