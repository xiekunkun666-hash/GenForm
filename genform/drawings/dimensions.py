"""重投影后换掉测量点，沿用标注的方向和离模型的间距。"""
from __future__ import annotations

import math

LEADER_GAP = 5.0


def aligned_offset(first, second, dx, dy):
    across, up = (end - start for start, end in zip(first, second))
    span = math.hypot(across, up)
    return (dx * up - dy * across) / span if span > 1e-9 else 0.0


def leader_elbow(center, radius, at, gap):
    dx, dy = (tip - base for tip, base in zip(at, center))
    reach = math.hypot(dx, dy)
    minimum = radius + gap
    if reach >= minimum:
        return list(at)
    if reach < 1e-9:
        return [center[0] + minimum, center[1]]
    return [center[0] + dx * minimum / reach, center[1] + dy * minimum / reach]


def arc_angle(angle, spans):
    """方向不在可见的圆弧上时，取最近的弧端。"""
    best, distance = angle, math.inf
    for start, sweep in spans:
        if ((angle - start) * math.copysign(1.0, sweep)) % math.tau <= abs(sweep) + 1e-7:
            return angle
        for end in (start, start + sweep):
            gap = abs(math.remainder(angle - end, math.tau))
            if gap < distance:
                best, distance = end, gap
    return best


def move_anchors(dim, targets):
    if dim['kind'] == 'round':
        x, y, radius, _ = targets[0]
        dx, dy = (at - center for at, center in zip(dim['at'], dim['c']))
        reach = math.hypot(dx, dy)
        if radius <= 0 or reach < 1e-9:
            return None
        factor = max(radius, reach + radius - dim['r']) / reach
        return dict(dim, c=[x, y], r=radius, at=[x + dx * factor, y + dy * factor])
    first, second = targets
    mode, at = dim['mode'], dim['at']
    dx, dy = (end - start for start, end in zip(first, second))
    if {'h': abs(dx), 'v': abs(dy), 'a': math.hypot(dx, dy)}[mode] < 1e-6:
        return None
    if mode in ('h', 'v'):
        axis = 1 if mode == 'h' else 0
        old = dim['a'][axis], dim['b'][axis]
        new = first[axis], second[axis]
        anchor = min if at <= min(old) else max if at >= max(old) else lambda values: sum(values) / 2
        at += anchor(new) - anchor(old)
    return dict(dim, a=list(first), b=list(second), at=at)


def resolve(dim, points, circles):
    if 'refs' not in dim:
        return dim
    rounded = dim['kind'] == 'round'
    anchors = circles if rounded else points
    refs = dim['refs']
    if not isinstance(refs, list) or len(refs) != (1 if rounded else 2) or not all(isinstance(ref, str) for ref in refs):
        return None
    targets = [anchors.get(ref) for ref in refs]
    return move_anchors(dim, targets) if all(target is not None for target in targets) else None
