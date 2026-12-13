"""修改: 剪裁、直线和圆的支撑曲线、等距。"""
from __future__ import annotations

from bisect import bisect_right
import copy
from functools import lru_cache
import math

from .base import dist, is_closed, JOIN, NAMES, polylines, prims, signed_area, TINY, _unit, vertices
from .intersections import _circle_circle, _line_line, crossing_parameters
from .parameters import cutters_for, nearest_parameter, point_at, spline_pieces, window
from .transform import contains, explode, moved, nearest, _nearest_on_segment, _ring


_TRIM_SEGMENTS = ('line', 'arc', 'circle', 'ellipse', 'spline')
_TRIM_SHAPES = (*_TRIM_SEGMENTS, 'rect', 'polygon', 'ngon', 'slot', 'arcslot')


def trim_stroke_hit(shapes, stroke, after, crossings):
    """First actual hit beyond the last consumed point of a mouse move."""
    best = None
    for index, shape in enumerate(shapes):
        if shape['type'] not in _TRIM_SHAPES:
            continue
        for prim in prims(shape):
            if prim not in crossings:
                crossings[prim] = crossing_parameters(stroke, prim)
            for along, on_shape in crossings[prim]:
                if along > after and (best is None or (along, -index) < best[:2]):
                    best = along, -index, point_at(prim, on_shape)
    if best is not None:
        return best[0], -best[1], best[2]
    return None


# ---------------------------------------------------------------------------
# 剪裁
# ---------------------------------------------------------------------------
def _trim_piece(shape, parts, start, end):
    if shape['type'] == 'spline':
        spans = [window(parts[index % len(parts)], max(0.0, start - index), min(1.0, end - index))
                 for index in range(math.floor(start), math.ceil(end))]
        return spline_pieces(spans, style=bool(shape.get('style')))
    return _primitive_shape(window(parts[0], start, end))


def _primitive_shape(prim):
    if prim[0] == 'line':
        return {'type': 'line', 'x1': prim[1][0], 'y1': prim[1][1], 'x2': prim[2][0], 'y2': prim[2][1]}
    if prim[0] == 'ellipse':
        _, (cx, cy), rx, ry, turn, low, high = prim
        return {'type': 'ellipse', 'cx': cx, 'cy': cy, 'rx': rx, 'ry': ry, 'angle': math.degrees(turn),
                'a0': math.degrees(low), 'a1': math.degrees(high)}
    _, (cx, cy), radius, low, high = prim
    return {'type': 'arc', 'cx': cx, 'cy': cy, 'r': radius, 'a0': math.degrees(low), 'a1': math.degrees(high)}


@lru_cache(maxsize=32)
def _trim_cuts(parts, cutters, closed):
    total = len(parts)
    start, end = point_at(parts[0], 0.0), point_at(parts[-1], 1.0)
    cuts = []
    for index, prim in enumerate(parts):
        for cutter in cutters:
            for fraction, _ in crossing_parameters(prim, cutter):
                spot = point_at(prim, fraction)
                at_start = index == 0 and dist(spot, start) <= JOIN
                at_end = index == total - 1 and dist(spot, end) <= JOIN
                if not closed and (at_start or at_end):
                    continue
                where = 0.0 if closed and (at_start or at_end) else index + fraction
                if not any(abs(where - old) <= 1e-4 and dist(spot, other) <= JOIN for old, other in cuts):
                    cuts.append((where, spot))
    return tuple(sorted(where for where, _ in cuts))


def trim(shapes, index, point, *, lineage=None, preview=None):
    """剪掉 shapes[index] 上 point 所在的那一段 (到它和别的线的交点为止; 没有交点就整条删掉) → 新的图形列表。"""
    shapes = copy.deepcopy(list(shapes))
    pieces = explode(shapes[index])
    if len(pieces) > 1:
        shapes[index:index + 1] = pieces
        if lineage is not None:
            lineage[index:index + 1] = [None] * len(pieces)
        index += min(range(len(pieces)), key=lambda k: nearest(pieces[k], point)[0])
    target = shapes[index]
    if target['type'] not in _TRIM_SEGMENTS:
        raise ValueError(f'{NAMES.get(target["type"], "这种图形")}还不能剪裁')
    parts = tuple(prims(target))
    total, closed = len(parts), is_closed(target)
    cuts = _trim_cuts(parts, cutters_for(shapes, index), closed)
    intervals, removed = [], None
    if cuts and (not closed or len(cuts) >= 2):
        _, click = min((dist(point, point_at(prim, fraction)), number + fraction)
                       for number, prim in enumerate(parts) for fraction in (nearest_parameter(prim, point),))
        slot = bisect_right(cuts, click % total if closed else click)
        if closed:
            first, last = cuts[slot % len(cuts)], cuts[slot - 1]
            intervals.append((first, last if last > first else last + total))
            removed = (last, first if first > last else first + total)
        else:
            first = cuts[slot - 1] if slot else 0.0
            last = cuts[slot] if slot < len(cuts) else total
            intervals = [(start, end) for start, end in ((0.0, first), (last, total)) if start < end]
            removed = (first, last)
    kept = [_trim_piece(target, parts, start, end) for start, end in intervals]
    shapes[index:index + 1] = kept
    if lineage is not None and (len(kept) != 1 or kept[0]['type'] != target['type']):
        lineage[index:index + 1] = [None] * len(kept)
    if target.get('construction'):
        for piece in kept:
            piece['construction'] = True
    if preview is not None:
        mark = _trim_piece(target, parts, *removed) if removed is not None else target
        preview.append(dict(mark, construction=bool(target.get('construction'))))
    return shapes


# ---------------------------------------------------------------------------
# 直线与圆的无限延伸支撑曲线（等距接角、圆角求圆心）
# ---------------------------------------------------------------------------
def _delta(first, last):
    return last[0] - first[0], last[1] - first[1]


def _cross(first, last):
    return first[0] * last[1] - first[1] * last[0]


def _dot(first, last):
    return first[0] * last[0] + first[1] * last[1]


def _at(point, heading, length):
    return point[0] + heading[0] * length, point[1] + heading[1] * length


def _tangent(prim, spot, backwards=False):
    if prim[0] == 'line':
        heading = _unit(*_delta(prim[1], prim[2]))
    else:
        dx, dy = _unit(*_delta(prim[1], spot))
        heading = (-dy, dx)
    return (-heading[0], -heading[1]) if backwards else heading


def _supports(first, last):
    if first[0] != 'line' and last[0] != 'line':
        return _circle_circle(first[1], first[2], last[1], last[2])
    if last[0] == 'line' and first[0] != 'line':
        first, last = last, first
    start, heading = first[1], _tangent(first, first[1])
    if last[0] == 'line':
        other = _tangent(last, last[1])
        sine = _cross(heading, other)
        return [_at(start, heading, _cross(_delta(start, last[1]), other) / sine)] if abs(sine) > 1e-12 else []
    relative = _delta(start, last[1])
    foot = _at(start, heading, _dot(heading, relative))
    height = abs(_cross(heading, relative))
    radius = last[2]
    if height > radius + 1e-9:
        return []
    step = math.sqrt(max(0.0, (radius - height) * (radius + height)))
    return [_at(foot, heading, -step), _at(foot, heading, step)] if step else [foot]


# ---------------------------------------------------------------------------
# 等距
# ---------------------------------------------------------------------------
def signed_distance(shape, point):
    """point 到图形的距离, 带方向: 封闭图形外面为正; 开口曲线左边 (沿走向看) 为正; 圆弧外面为正。"""
    kind = shape['type']
    if kind == 'line':
        _, start, end = prims(shape)[0]
        ux, uy = _unit(end[0] - start[0], end[1] - start[1])
        return (point[1] - start[1]) * ux - (point[0] - start[0]) * uy
    if kind in ('circle', 'arc'):
        _, centre, radius, *_ = prims(shape)[0]
        return dist(centre, point) - radius
    gap, _ = nearest(shape, point)
    if is_closed(shape):
        return gap if not contains(_ring(shape), point) else -gap
    line = [p for part in polylines(shape, 96) for p in part]
    a, b = min(zip(line, line[1:]), key=lambda seg: dist(_nearest_on_segment(point, *seg), point))
    side = (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])
    return gap if side >= 0 else -gap


def offset(shape, distance):
    """等距复制 (distance 的正负和 signed_distance 一致) → 新图形; 缩没了返回 None。"""
    kind = shape['type']
    result = copy.deepcopy(shape)
    if kind == 'circle' or kind == 'arc':
        result['r'] = shape['r'] + distance
        return result if result['r'] > TINY else None
    if kind == 'rect':
        result['w'], result['h'] = shape['w'] + 2 * distance, shape['h'] + 2 * distance
        return result if min(result['w'], result['h']) > TINY else None
    if kind == 'slot':
        result['w'] = shape['w'] + 2 * distance
        return result if result['w'] > TINY else None
    if kind == 'arcslot':
        result['w'] = shape['w'] + 2 * distance
        return result if TINY < result['w'] < 2 * shape['r'] - TINY else None
    if kind == 'ngon':
        result['r'] = shape['r'] + distance / math.cos(math.pi / int(shape.get('sides', 6)))
        return result if result['r'] > TINY else None
    if kind == 'line':
        ux, uy = _unit(shape['x2'] - shape['x1'], shape['y2'] - shape['y1'])
        return moved(shape, -uy * distance, ux * distance)
    if kind == 'polygon':
        ring = vertices(shape)
        turn = 1.0 if signed_area(ring) > 0 else -1.0
        shifted = []
        for a, b in zip(ring, ring[1:] + ring[:1]):
            ux, uy = _unit(b[0] - a[0], b[1] - a[1])
            nx, ny = uy * distance * turn, -ux * distance * turn
            shifted.append(((a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny)))
        points = []
        for before, after in zip(shifted[-1:] + shifted[:-1], shifted):
            rx, ry, sx, sy = before[1][0] - before[0][0], before[1][1] - before[0][1], after[1][0] - after[0][0], after[1][1] - after[0][1]
            cross = rx * sy - ry * sx
            if abs(cross) < 1e-12:
                points.append(list(after[0]))
            else:
                t = ((after[0][0] - before[0][0]) * sy - (after[0][1] - before[0][1]) * sx) / cross
                points.append([before[0][0] + rx * t, before[0][1] + ry * t])
        for (a, b), new_a, new_b in zip(zip(ring, ring[1:] + ring[:1]), points, points[1:] + points[:1]):
            if (b[0] - a[0]) * (new_b[0] - new_a[0]) + (b[1] - a[1]) * (new_b[1] - new_a[1]) <= TINY:
                return None                 # 有一条边缩没了或翻了个身: 往里偏得太多
        return {'type': 'polygon', 'points': points} if _simple_polygon(points) else None
    if kind in ('ellipse', 'spline', 'equation'):
        result = {'type': 'spline'}
        closed = is_closed(shape)
        line = _ring(shape) if closed else [p for index, part in enumerate(polylines(shape, 96)) for p in part[0 if index == 0 else 1:]]
        turn = (-1.0 if signed_area(line) > 0 else 1.0) if closed else 1.0     # 封闭: 正 = 往外
        count, points = len(line), []
        step = max(1, count // 32)
        for index in range(0, count, step):
            before = line[(index - 1) % count] if closed else line[max(index - 1, 0)]
            after = line[(index + 1) % count] if closed else line[min(index + 1, count - 1)]
            ux, uy = _unit(after[0] - before[0], after[1] - before[1])
            points.append([line[index][0] - uy * distance * turn, line[index][1] + ux * distance * turn])
        if not closed and (count - 1) % step:
            ux, uy = _unit(line[-1][0] - line[-2][0], line[-1][1] - line[-2][1])
            points.append([line[-1][0] - uy * distance, line[-1][1] + ux * distance])
        if closed and signed_area([tuple(p) for p in points]) * signed_area(line) <= 0:
            return None
        return {'type': 'spline', 'points': points, 'closed': closed}
    return None


def _simple_polygon(points):
    if not all(math.isfinite(value) for point in points for value in point) or abs(signed_area(points)) <= JOIN ** 2:
        return False
    edges = list(zip(points, points[1:] + points[:1]))
    for index, (start, end) in enumerate(edges):
        for other_start, other_end in edges[index + 2:len(edges) - int(index == 0)]:
            if _line_line(start, end, other_start, other_end) or any(
                    dist(spot, _nearest_on_segment(spot, first, last)) <= JOIN
                    for spot, first, last in ((start, other_start, other_end), (end, other_start, other_end),
                                              (other_start, start, end), (other_end, start, end))):
                return False
    return True
