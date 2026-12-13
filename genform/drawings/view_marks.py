"""图纸上的剖切线、局部图标记和剖面线。"""
from __future__ import annotations

import math
from collections import defaultdict

from ..drawing_views import offset_direction


def circle(center, radius):
    return [(center[0] + radius * math.cos(math.tau * step / 120),
             center[1] + radius * math.sin(math.tau * step / 120)) for step in range(121)]


def trace(first, last, box, scale):
    """把无限长的剖切线延伸到视图外，给箭头和字母留位置。"""
    dx, dy = (end - start for start, end in zip(first, last))
    distance = math.hypot(dx, dy)
    if distance < 1e-9:
        return first, last
    along = dx / distance, dy / distance
    low, high = -math.inf, math.inf
    for start, unit, left, right in zip(first, along, box[:2], box[2:]):
        if abs(unit) < 1e-12:
            if not left <= start <= right:
                return first, last
            continue
        edge1, edge2 = sorted(((left - start) / unit, (right - start) / unit))
        low, high = max(low, edge1), min(high, edge2)
    if low > high:
        return first, last
    gap = 5.0 / scale
    return tuple((first[0] + step * along[0], first[1] + step * along[1]) for step in (low - gap, high + gap))


def offset_trace(path, box, scale):
    leading, _ = trace(*path[:2], box, scale)
    _, trailing = trace(*path[-2:], box, scale)
    dx, dy = offset_direction(*path[:2])

    def advance(point):
        return point[0] * dx + point[1] * dy

    return [min(path[0], leading, key=advance), *path[1:-1], max(path[-1], trailing, key=advance)]


def hatch(rings, size, index, origin=(0, 0)):
    """偶奇规则填充外圈和内圈，线距按纸上的毫米计算。"""
    dx, dy = math.sqrt(0.5), math.sqrt(0.5) * (1 if index % 2 else -1)
    step = 2.8
    phase = (dx * origin[1] - dy * origin[0] + step * (index % 5) / 5) % step
    width, height = size
    levels = [dx * y - dy * x for x, y in ((0, 0), (width, 0), (width, height), (0, height))]
    bottom, top = math.floor((min(levels) - phase) / step), math.ceil((max(levels) - phase) / step)
    intersections = defaultdict(list)
    for ring in rings:
        projected = [(dx * x + dy * y, dx * y - dy * x) for x, y in ring]
        for first, last in zip(projected, projected[1:]):
            (start, low), (end, high) = (first, last) if first[1] <= last[1] else (last, first)
            if high - low <= 1e-9:
                continue
            begin = max(bottom, math.ceil((low - phase) / step))
            finish = min(top + 1, math.ceil((high - phase) / step))
            for number in range(begin, finish):
                level = number * step + phase
                intersections[number].append(start + (end - start) * (level - low) / (high - low))
    for number, crossings in sorted(intersections.items()):
        level = number * step + phase
        crossings.sort()
        for start, end in zip(crossings[::2], crossings[1::2]):
            if end - start > 1e-8:
                yield [(dx * reach - dy * level, dy * reach + dx * level) for reach in (start, end)]
