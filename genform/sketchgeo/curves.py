"""三点画圆 / 弧、切线弧、延伸。"""
from __future__ import annotations

import copy
from functools import lru_cache
import math

from .base import _angle, dist, ends, JOIN, NAMES, prim_ends, prims, TAU, _unit
from .editing import _primitive_shape
from .intersections import crossing_parameters
from .parameters import angle_bounds, CONICS, cutters_for, point_at, spline_pieces, window


# ---------------------------------------------------------------------------
# 三点定圆 / 弧
# ---------------------------------------------------------------------------
def circle3(first, second, third):
    """过三个点的圆 → (圆心, 半径); 三点共线返回 None。"""
    bx, by = second[0] - first[0], second[1] - first[1]
    cx, cy = third[0] - first[0], third[1] - first[1]
    cross = 2 * (bx * cy - by * cx)
    span = max(math.hypot(bx, by), math.hypot(cx, cy), dist(second, third))
    if abs(cross) <= 1e-12 * span * span:
        return None
    base, reach = bx * bx + by * by, cx * cx + cy * cy
    ux = (base * cy - reach * by) / cross
    uy = (reach * bx - base * cx) / cross
    centre, radius = (first[0] + ux, first[1] + uy), math.hypot(ux, uy)
    return (centre, radius) if math.isfinite(radius) and all(map(math.isfinite, centre)) else None


def arc3(start, end, through):
    """从 start 到 end、中间经过 through 的圆弧 → arc 图形 (三点共线返回 None)。"""
    if min(dist(start, end), dist(start, through), dist(end, through)) <= JOIN:
        return None
    found = circle3(start, end, through)
    if found is None:
        return None
    centre, radius = found
    first, second, middle = _angle(centre, start), _angle(centre, end), _angle(centre, through)
    if (middle - first) % TAU > (second - first) % TAU:         # 逆时针从 start 到 end 不经过 through: 反过来走
        first, second = second, first
    return {'type': 'arc', 'cx': centre[0], 'cy': centre[1], 'r': radius, 'a0': math.degrees(first), 'a1': math.degrees(second)}


def tangent_arc(source, endpoint, end):
    """Continue a line or arc. Return the arc and the index of its joining tip."""
    if source['type'] not in ('line', 'arc') or endpoint not in (0, 1):
        return None
    prim = prims(source)[0]
    tips = prim_ends(prim)
    start, other = tips[endpoint], tips[1 - endpoint]
    span = dist(start, end)
    if not math.isfinite(span) or span <= JOIN:
        return None
    if prim[0] == 'line':
        if dist(start, other) <= JOIN:
            return None
        tx, ty = _unit(start[0] - other[0], start[1] - other[1])
    else:
        dx, dy = _unit(start[0] - prim[1][0], start[1] - prim[1][1])
        tx, ty = (-dy, dx) if endpoint else (dy, -dx)
    dx, dy = end[0] - start[0], end[1] - start[1]
    ahead, side = tx * dx + ty * dy, tx * dy - ty * dx
    if abs(side) <= 1e-6 * span:
        return None
    signed_radius = (span / (2 * side)) * span
    centre = (start[0] - ty * signed_radius, start[1] + tx * signed_radius)
    radius = abs(signed_radius)
    if not all(map(math.isfinite, (*centre, radius))):
        return None
    angle, sweep = math.degrees(_angle(centre, start)), math.degrees(2 * math.atan2(abs(side), ahead))
    first, last = (angle, angle + sweep) if side > 0 else (angle - sweep, angle)
    made = {'type': 'arc', 'cx': centre[0], 'cy': centre[1], 'r': radius, 'a0': first, 'a1': last}
    first_tip = 0 if side > 0 else 1
    made_tips = prim_ends(prims(made)[0])
    return (made, first_tip) if dist(made_tips[first_tip], start) <= JOIN and dist(made_tips[1 - first_tip], end) <= JOIN else None


# ---------------------------------------------------------------------------
# 延伸
# ---------------------------------------------------------------------------
def extend(shapes, index, point, *, preview=None):
    """把 shapes[index] 离 point 近的那一头延长到碰上别的线为止 → 新的图形列表。"""
    shapes = copy.deepcopy(list(shapes))
    target = shapes[index]
    kind = target['type']
    if kind not in ('line', 'arc', 'ellipse', 'spline'):
        raise ValueError(f'{NAMES.get(kind, "这种图形")}还不能延伸')
    tips = ends(target)
    if tips is None:
        raise ValueError('封闭曲线没有可延伸的端点，请先剪开')
    which = 0 if dist(tips[0], point) <= dist(tips[1], point) else 1
    tip = tips[which]
    parts = prims(target)
    cutters = cutters_for(shapes, index)
    if kind in ('line', 'spline'):
        outer = parts[-1] if which else parts[0]
        poles = outer[-2:0:-1] if which else outer[2:]
        neighbour = next((pole for pole in poles if dist(tip, pole) > JOIN), None)
        if neighbour is None:
            raise ValueError('这个端点没有可延伸的方向')
        ux, uy = _unit(tip[0] - neighbour[0], tip[1] - neighbour[1])
        reach = max((_reach(tip, cutter) for cutter in cutters), default=0.0)
        probe = ('line', tip, (tip[0] + ux * reach, tip[1] + uy * reach))
    else:
        prim = parts[0]
        start, end = angle_bounds(prim)
        if TAU - (end - start) < 1e-12:
            raise ValueError('封闭曲线没有可延伸的端点，请先剪开')
        bounds = (end, start + TAU) if which else (end - TAU, start)
        probe = (*prim[:-2], *bounds)
    backwards = probe[0] != 'line' and not which
    first = _extend_hit(probe, cutters, backwards)
    if first is None:
        raise ValueError('这一头延伸出去碰不到别的线')
    spot = point_at(probe, first)
    if kind == 'line':
        target['x2' if which else 'x1'], target['y2' if which else 'y1'] = spot
    elif kind == 'spline':
        segment = ('bezier', tip, spot) if which else ('bezier', spot, tip)
        target.update(spline_pieces(parts + [segment] if which else [segment] + parts, style=bool(target.get('style'))))
    else:
        low, high = angle_bounds(probe)
        target['a1' if which else 'a0'] = math.degrees(low + (high - low) * first)
    if preview is not None:
        added = window(probe, first, 1.0) if backwards else window(probe, 0.0, first)
        preview.append(dict(_primitive_shape(added), construction=bool(target.get('construction'))))
    return shapes


@lru_cache(maxsize=32)
def _extend_hit(probe, cutters, backwards):
    tip = point_at(probe, float(backwards))
    crossings = (fraction for cutter in cutters for fraction, _ in crossing_parameters(probe, cutter)
                 if dist(tip, point_at(probe, fraction)) > JOIN)
    return (max if backwards else min)(crossings, default=None)


def _reach(tip, prim):
    if prim[0] in CONICS:
        radius = max(prim[2:4]) if prim[0] == 'ellipse' else prim[2]
        return dist(tip, prim[1]) + radius
    return max(dist(tip, point) for point in prim[1:])
