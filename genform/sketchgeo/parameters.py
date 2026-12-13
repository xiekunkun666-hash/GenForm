"""Keep curve edits in the native parameter of each primitive."""
from __future__ import annotations

import math

from .base import _bezier_at, _blend, _ellipse_at, _ellipse_local, _polar, dist, prims, sample, TAU


CONICS = ('circle', 'arc', 'ellipse')
CROSSING_TOL = 1e-8


def cutters_for(shapes, index):
    return tuple(prim for number, shape in enumerate(shapes) if number != index and shape['type'] not in ('point', 'text')
                 for prim in prims(shape))


def angle_bounds(prim):
    if prim[0] == 'arc':
        return prim[3:]
    if prim[0] == 'ellipse' and len(prim) == 7:
        return prim[5:]
    return 0.0, TAU


def oval_local(prim, point):
    if prim[0] == 'ellipse':
        return _ellipse_local(prim, point)
    centre, radius = prim[1:3]
    return (point[0] - centre[0]) / radius, (point[1] - centre[1]) / radius


def point_at(prim, fraction):
    kind = prim[0]
    if kind == 'line':
        return _blend(prim[1], prim[2], fraction)
    if kind == 'bezier':
        return _bezier_at(prim[1:], fraction)
    start, end = angle_bounds(prim)
    angle = start + (end - start) * fraction
    return _ellipse_at(prim, angle) if kind == 'ellipse' else _polar(prim[1], prim[2], angle)


def _line_fraction(start, end, point):
    dx, dy = end[0] - start[0], end[1] - start[1]
    span = dx * dx + dy * dy
    return ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / span if span else 0.0


def _fraction(prim, point):
    if prim[0] == 'line':
        return _line_fraction(prim[1], prim[2], point)
    start, end = angle_bounds(prim)
    ux, uy = oval_local(prim, point)
    angle = math.atan2(uy, ux)
    sweep = end - start
    if sweep >= TAU - 1e-14:
        return ((angle - start) % TAU) / TAU
    return 0.5 + math.remainder(angle - (start + sweep / 2), TAU) / sweep


def parameter_on(prim, point):
    """Parameter of a point on a finite line or conic, or None if it misses."""
    fraction = min(1.0, max(0.0, _fraction(prim, point)))
    if dist(point_at(prim, fraction), point) <= CROSSING_TOL:
        return fraction
    return None


def nearest_parameter(prim, point):
    if prim[0] in ('line', 'arc', 'circle'):
        fraction = _fraction(prim, point)
        if 0.0 <= fraction <= 1.0:
            return fraction
        return min((0.0, 1.0), key=lambda tip: dist(point, point_at(prim, tip)))
    polyline = sample(prim, 96)
    count = len(polyline) - 1

    def gap(index):
        first, last = polyline[index:index + 2]
        fraction = min(1.0, max(0.0, _line_fraction(first, last, point)))
        return dist(point, _blend(first, last, fraction))

    start = min(range(count), key=gap)
    low, high = max(0, start - 1) / count, min(count, start + 2) / count
    for _ in range(36):
        first, last = (2 * low + high) / 3, (low + 2 * high) / 3
        if dist(point_at(prim, first), point) < dist(point_at(prim, last), point):
            high = last
        else:
            low = first
    return min((0.0, 1.0, (low + high) / 2), key=lambda fraction: dist(point_at(prim, fraction), point))


def split_bezier(poles, fraction):
    left, right = [poles[0]], [poles[-1]]
    while len(poles) > 1:
        poles = [_blend(first, last, fraction) for first, last in zip(poles, poles[1:])]
        left.append(poles[0])
        right.append(poles[-1])
    return tuple(left), tuple(reversed(right))


def window(prim, start, end):
    if start == 0.0 and end == 1.0:
        return prim
    if prim[0] == 'line':
        return 'line', point_at(prim, start), point_at(prim, end)
    if prim[0] == 'bezier':
        poles = prim[1:] if end == 1.0 else split_bezier(prim[1:], end)[0]
        if start:
            poles = split_bezier(poles, start / end)[1]
        return 'bezier', *poles
    low, high = angle_bounds(prim)
    bounds = low + (high - low) * start, low + (high - low) * end
    return (*prim[:5], *bounds) if prim[0] == 'ellipse' else ('arc', *prim[1:3], *bounds)


def spline_pieces(parts, *, style=False):
    points = [list(parts[0][1])]
    degrees = []
    for prim in parts:
        points.extend(list(pole) for pole in prim[2:])
        degrees.append(len(prim) - 2)
    result = {'type': 'spline', 'points': points, 'closed': False}
    if style:
        result['style'] = True
    if not (style and len(parts) == 1):
        result['bezier_degrees'] = degrees
    return result
