"""Rectangle containment and segment clipping shared by solid and sketch selection."""
from __future__ import annotations

import numpy as np


def in_rect(screen, depth, low, high):
    """屏幕上的点 (N,2) 哪些在方框里 (在相机后面的不算)。"""
    return (depth > 0) & (screen[:, 0] >= low[0]) & (screen[:, 0] <= high[0]) & (screen[:, 1] >= low[1]) & (screen[:, 1] <= high[1])


def segments_touch_rect(start, end, low, high):
    """屏幕上的线段 (N,2)+(N,2) 哪些碰到了方框 (穿过去也算, 两头都在框外也可能碰到)。"""
    delta = end - start
    enter, leave = np.zeros(len(start)), np.ones(len(start))
    ok = np.ones(len(start), dtype=bool)
    for step, offset in ((-delta[:, 0], start[:, 0] - low[0]), (delta[:, 0], high[0] - start[:, 0]),
                         (-delta[:, 1], start[:, 1] - low[1]), (delta[:, 1], high[1] - start[:, 1])):
        level = step == 0
        ok &= ~(level & (offset < 0))
        ratio = offset / np.where(level, 1.0, step)
        enter = np.where(~level & (step < 0), np.maximum(enter, ratio), enter)
        leave = np.where(~level & (step > 0), np.minimum(leave, ratio), leave)
    return ok & (enter <= leave)
