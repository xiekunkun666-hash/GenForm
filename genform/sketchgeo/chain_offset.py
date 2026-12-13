"""Ordered sketch chains and analytic offsets for line and circular-arc segments."""
from __future__ import annotations

from collections import defaultdict
import math
from typing import NamedTuple

from .base import _angle, _in_sweep, _polar, _unit, dist, ends, JOIN, prim_ends, prims, TAU
from .editing import _circle_circle, intersections
from .transform import nearest_on_prim


BAD_OFFSET = '等距后图形缩没了或无法生成，请调整等距值'
BAD_DISTANCE = '等距值必须是非零的有限数'
CHAIN_BRANCH = '这个轮廓有分叉，请去掉分叉或关闭“选择链”'
CHAIN_CURVE = '选择链只支持相接的直线和圆弧，也可以关闭“选择链”单独等距'
CHAIN_GAP = '原轮廓的端点已分开，请接好端点或重选轮廓'
CHAIN_CROSS = '轮廓有交叉或重叠，无法整串等距'
OFFSET_CROSS = '等距后轮廓有交叉或重叠，请调整等距值'


class ChainOffsetError(ValueError):
    pass


class OffsetChain(NamedTuple):
    members: tuple[tuple[int, bool], ...]
    closed: bool


def reverse_chain(members):
    return tuple((index, not backwards) for index, backwards in reversed(members))


def find_chain(shapes, seed, skip=()):
    """Find a unique endpoint-connected path. Closed entities still offset individually."""
    source = shapes[seed]
    if source['type'] not in ('line', 'arc') or source.get('infinite') or dist(*ends(source)) <= JOIN:
        return None
    skip, tips, buckets = set(skip), {}, defaultdict(list)

    def bucket(point):
        return tuple(math.floor(value / JOIN) for value in point)

    for index, shape in enumerate(shapes):
        if index in skip or shape.get('infinite') or bool(shape.get('construction')) != bool(source.get('construction')):
            continue
        pair = ends(shape)
        if not pair or dist(*pair) <= JOIN:
            continue
        for side, spot in enumerate(pair):
            tip = (index, side)
            tips[tip] = spot
            buckets[bucket(spot)].append(tip)

    component, connections, loose = {seed}, {}, []
    pending = [seed]
    for index in pending:
        for side in (0, 1):
            tip = (index, side)
            spot = tips[tip]
            col, row = bucket(spot)
            linked = [other for neighbor_col in range(col - 1, col + 2) for neighbor_row in range(row - 1, row + 2)
                      for other in buckets.get((neighbor_col, neighbor_row), ()) if other != tip and dist(spot, tips[other]) <= JOIN]
            if len(linked) > 1:
                raise ChainOffsetError(CHAIN_BRANCH)
            if not linked:
                loose.append(tip)
                continue
            connections[tip] = linked[0]
            neighbor = linked[0][0]
            if neighbor not in component:
                component.add(neighbor)
                pending.append(neighbor)
    if len(component) == 1:
        return None
    if any(shapes[index]['type'] not in ('line', 'arc') for index in component):
        raise ChainOffsetError(CHAIN_CURVE)
    if len(loose) not in (0, 2):
        raise ChainOffsetError(CHAIN_BRANCH)
    closed = not loose
    native_reverse = source['type'] == 'arc'
    start = loose[0] if loose else (seed, int(native_reverse))
    members, visited, current = [], set(), start
    while current is not None and current[0] not in visited:
        index, side = current
        members.append((index, bool(side)))
        visited.add(index)
        current = connections.get((index, 1 - side))
    if visited != component or current != (start if closed else None):
        raise ChainOffsetError(CHAIN_BRANCH)
    members = tuple(members)
    if not closed and (seed, native_reverse) not in members:
        members = reverse_chain(members)
    return OffsetChain(members, closed)


def offset_gap(distance):
    try:
        gap = float(distance)
    except (TypeError, ValueError, OverflowError):
        gap = math.nan
    if not math.isfinite(gap) or abs(gap) <= 1e-9:
        raise ChainOffsetError(BAD_DISTANCE)
    return gap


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


def _area(primitives, directions):
    origin = prim_ends(primitives[0])[0]

    def term(prim, backwards):
        start, end = prim_ends(prim)
        twice = _cross(_delta(origin, start), _delta(origin, end))
        if prim[0] == 'arc':
            sweep = prim[4] - prim[3]
            twice += prim[2] ** 2 * (sweep - math.sin(sweep))
        return -twice if backwards else twice

    return math.fsum(term(prim, backwards) for prim, backwards in zip(primitives, directions)) / 2


def chain_distance(shapes, chain, point):
    """Signed mouse distance: outside a loop, or left of the ordered open path."""
    primitives = [prims(shapes[index])[0] for index, _ in chain.members]
    directions = [backwards for _, backwards in chain.members]
    hits = []
    for prim, backwards in zip(primitives, directions):
        spot = nearest_on_prim(prim, point)
        hits.append((dist(spot, point), _cross(_tangent(prim, spot, backwards), _delta(spot, point))))
    gap = min(hit[0] for hit in hits)
    side = max((side for distance, side in hits if distance <= gap + JOIN), key=abs)
    if chain.closed:
        side *= -math.copysign(1.0, _area(primitives, directions))
    return math.copysign(gap, side)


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


def _shift(prim, left):
    if prim[0] == 'line':
        dx, dy = _tangent(prim, prim[1])
        return ('line', _at(prim[1], (-dy, dx), left), _at(prim[2], (-dy, dx), left))
    if prim[2] - left <= JOIN:
        raise ChainOffsetError(BAD_OFFSET)
    return ('arc', prim[1], prim[2] - left, prim[3], prim[4])


def _join(first, last, source_first, source_last, reverse_first, reverse_last, validate):
    tail, head = prim_ends(first)[not reverse_first], prim_ends(last)[reverse_last]
    if not validate:
        incoming = _tangent(source_first, prim_ends(source_first)[not reverse_first], reverse_first)
        outgoing = _tangent(source_last, prim_ends(source_last)[reverse_last], reverse_last)
        if _dot(incoming, outgoing) > 0 and abs(_cross(incoming, outgoing)) <= 1e-4:
            return _at(tail, _delta(tail, head), 0.5)
    if dist(tail, head) <= 1e-9:
        return tail
    choices = _supports(first, last)
    if not choices:
        raise ChainOffsetError(BAD_OFFSET)
    return min(choices, key=lambda spot: dist(spot, tail) + dist(spot, head))


def _clip(prim, start, end):
    if prim[0] == 'line':
        if _dot(_delta(start, end), _tangent(prim, prim[1])) <= JOIN:
            raise ChainOffsetError(BAD_OFFSET)
        return {'type': 'line', 'x1': start[0], 'y1': start[1], 'x2': end[0], 'y2': end[1]}
    _, centre, radius, first, last = prim
    first += math.remainder(_angle(centre, start) - first, TAU)
    last += math.remainder(_angle(centre, end) - last, TAU)
    if not JOIN < (last - first) * radius < TAU * radius - JOIN:
        raise ChainOffsetError(BAD_OFFSET)
    return {'type': 'arc', 'cx': centre[0], 'cy': centre[1], 'r': radius, 'a0': math.degrees(first), 'a1': math.degrees(last)}


def _bounds(prim, points):
    if prim[0] == 'arc':
        points = (*points, *(_polar(prim[1], prim[2], angle) for angle in (0.0, TAU / 4, TAU / 2, TAU * 0.75)
                             if _in_sweep(angle, prim[3], prim[4])))
    return tuple((min(values), max(values)) for values in zip(*points))


def _simple(primitives, directions, closed):
    tips = [prim_ends(prim)[::-1] if backwards else prim_ends(prim) for prim, backwards in zip(primitives, directions)]
    bounds = [_bounds(prim, pair) for prim, pair in zip(primitives, tips)]
    for index, first in enumerate(primitives):
        for other in range(index + 1, len(primitives)):
            if any(high < low2 - JOIN or high2 < low - JOIN for (low, high), (low2, high2) in zip(bounds[index], bounds[other])):
                continue
            last = primitives[other]
            allowed = [tips[index][1]] if other == index + 1 else []
            if closed and index == 0 and other == len(primitives) - 1:
                allowed.append(tips[0][0])
            if any(all(dist(spot, joint) > JOIN for joint in allowed) for spot in intersections(first, last)):
                return False
            for primitive, pair, target in ((first, tips[index], last), (last, tips[other], first)):
                middle = (_at(pair[0], _delta(*pair), 0.5) if primitive[0] == 'line'
                          else _polar(primitive[1], primitive[2], (primitive[3] + primitive[4]) / 2))
                if any(all(dist(spot, joint) > JOIN for joint in allowed) and dist(spot, nearest_on_prim(target, spot)) <= JOIN
                       for spot in (*pair, middle)):
                    return False
    return True


def chain_offset(shapes, directions, closed, distance, *, validate=True):
    """Offset one curve per source, preserving each curve's native endpoint order."""
    gap = offset_gap(distance)
    if any(shape['type'] not in ('line', 'arc') or shape.get('infinite') for shape in shapes):
        raise ChainOffsetError(CHAIN_CURVE)
    primitives = [prims(shape)[0] for shape in shapes]
    count = len(primitives)
    if count < 2 or len(directions) != count:
        raise ChainOffsetError(BAD_OFFSET)
    tips = [prim_ends(prim)[::-1] if backwards else prim_ends(prim) for prim, backwards in zip(primitives, directions)]
    if any(dist(*pair) <= JOIN for pair in tips):
        raise ChainOffsetError(BAD_OFFSET)
    joins = range(count if closed else count - 1)
    if validate:
        if any(dist(tips[index][1], tips[(index + 1) % count][0]) > JOIN for index in joins):
            raise ChainOffsetError(CHAIN_GAP)
        if not _simple(primitives, directions, closed):
            raise ChainOffsetError(CHAIN_CROSS)
    area = _area(primitives, directions) if closed else None
    if closed and abs(area) <= JOIN ** 2:
        raise ChainOffsetError(CHAIN_CROSS)
    left = gap if not closed or area < 0 else -gap
    shifted = [_shift(prim, -left if backwards else left) for prim, backwards in zip(primitives, directions)]
    adjusted = [list(prim_ends(prim)) for prim in shifted]
    for index in joins:
        after = (index + 1) % count
        joint = _join(shifted[index], shifted[after], primitives[index], primitives[after], directions[index], directions[after], validate)
        adjusted[index][not directions[index]] = adjusted[after][directions[after]] = joint
    result = [_clip(prim, *pair) for prim, pair in zip(shifted, adjusted)]
    finished = [prims(shape)[0] for shape in result]
    if validate and (not _simple(finished, directions, closed) or (closed and _area(finished, directions) * area <= 0)):
        raise ChainOffsetError(OFFSET_CROSS)
    return result
