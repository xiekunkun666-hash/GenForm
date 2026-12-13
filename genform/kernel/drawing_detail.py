"""用圆裁剪可见线、隐藏线和可标注的圆弧，保留原投影的模型引用。"""
from __future__ import annotations

import math

from ..drawing_views import clip_segment
from .model.base import FeatureError


def _lines(lines, center, radius):
    result = []
    for line in lines:
        run = []
        for first, last in zip(line, line[1:]):
            clipped = clip_segment(first, last, center, radius)
            if clipped is None:
                run = []
                continue
            start, end = clipped
            if run and math.dist(run[-1], start) <= 1e-8:
                run.append(end)
            else:
                run = [start, end]
                result.append(run)
    return result


def _arcs(row, spans, center, radius):
    cx, cy, rim, full = row
    dx, dy = center[0] - cx, center[1] - cy
    distance = math.hypot(dx, dy)
    if distance + rim <= radius + 1e-8:
        return spans, full
    if distance <= 1e-12 or abs(distance - rim) >= radius:
        return [], False
    cosine = (distance * distance + rim * rim - radius * radius) / (2 * distance * rim)
    sweep = math.acos(min(1.0, max(-1.0, cosine)))
    aim = math.atan2(dy, dx)
    clipped = []
    for start, advance in spans:
        low, high = sorted((start, start + advance))
        for turn in range(-2, 3):
            middle = aim + turn * math.tau
            first, last = max(low, middle - sweep), min(high, middle + sweep)
            if last - first > 1e-8:
                clipped.append((first, last - first))
    return clipped, False


def crop(parent, spec):
    center, radius = spec['crop'], spec['radius']
    visible = _lines(parent['visible'], center, radius)
    if not visible:
        raise FeatureError('放大范围里没有可见的线，请把圆移到要放大的边上')
    circles, arcs, refs = [], [], []
    for row, spans, ref in zip(parent['circles'], parent['arcs'], parent['circle_refs']):
        if row[2] <= 0:
            continue
        remainder, full = _arcs(row, spans, center, radius)
        if remainder:
            circles.append([*row[:3], full])
            arcs.append(remainder)
            refs.append(ref)
    centers = {'center:' + ref for ref in refs}
    snaps = [(point, ref) for point, ref in parent['snaps'] if math.dist(point, center) <= radius + 1e-8
             and (not ref.startswith('center:') or ref in centers)]
    cx, cy = center
    view = dict(visible=visible, hidden=_lines(parent['hidden'], center, radius), circles=circles, arcs=arcs,
                circle_refs=refs, snaps=snaps, box=[cx - radius, cy - radius, cx + radius, cy + radius])
    if 'components' in parent:
        view['components'] = {part: clipped for part, lines in parent['components'].items()
                              if (clipped := _lines(lines, center, radius))}
    return view
