"""Japanese speech across large level changes. No change to the playback stream."""
from __future__ import annotations
import numpy as np


def lift_quiet_phrases(audio):
    """Restore low-energy phrases lost by a whole-window peak threshold.

    The input and sample clock remain untouched. Retain fast transients, use
    a running maximum instead of per-sample normalization, and require local
    modulation so a steady room floor is not promoted between utterances.
    """
    if audio.ndim != 1 or audio.size < 8000:
        return audio
    step = 320
    n = audio.size // step
    rows = audio[:n * step].reshape(n, step)
    levels = np.sqrt((rows * rows).mean(axis=1))
    top = float(levels.max())
    if not np.isfinite(top) or top < .00015:
        return audio
    # An isolated consonant or the gaps between syllables should not cause
    # a large change in gain. Work in a region of at least 220 ms.
    upper = np.lib.stride_tricks.sliding_window_view(np.pad(levels, 5), 11).max(axis=1)
    weak = (upper < .048 * top) & (upper >= 1.65e-5)
    if weak.sum() < 18:
        return audio
    lower = np.lib.stride_tricks.sliding_window_view(np.pad(levels, 5, mode='edge'), 11).min(axis=1)
    useful = weak & (upper > lower * 2.5)
    if useful.sum() < 9 or not np.any(useful & (upper < .020 * top)):
        return audio
    gain = np.minimum(96., (.135 * top / np.maximum(upper, 1.65e-5)) ** .90)
    gain[~useful] = 1.
    # Interpolate smoothly while suppressing abrupt changes at the edges.
    gain = np.convolve(gain - 1., [.10, .23, .34, .23, .10], 'same') + 1.
    gain = np.minimum(gain, np.maximum(1., .23 * top / np.maximum(upper, 1.65e-5)))
    scale = np.interp(np.arange(audio.size), np.arange(n) * step + step // 2, gain)
    return audio * scale.astype(np.float32)
