"""Geometry and placement of a dimension between two straight sketch edges."""
from __future__ import annotations

import math

from ..sketchgeom import _nearest_on_segment, dist


def cross(first, second):
    return first[0] * second[1] - first[1] * second[0]


def directions(lines, rays=(1, 1)):
    axes = []
    for (start, end), sign in zip(lines, rays, strict=True):
        length = dist(start, end)
        if length <= 1e-9 or sign not in (-1, 1):
            raise ValueError('找不到尺寸的标注位置')
        axes.append(((end[0] - start[0]) * sign / length, (end[1] - start[1]) * sign / length))
    return tuple(axes)


def turn(first, second):
    return math.atan2(cross(first, second), first[0] * second[0] + first[1] * second[1])


def vertex(lines, axes):
    sine = cross(*axes)
    if abs(sine) <= 1e-8:
        return None
    start, other = lines[0][0], lines[1][0]
    along = cross((other[0] - start[0], other[1] - start[1]), axes[1]) / sine
    return start[0] + axes[0][0] * along, start[1] + axes[0][1] * along


def sector(lines, place):
    axes = directions(lines)
    centre = vertex(lines, axes)
    if centre is None or dist(centre, place) <= 1e-9:
        return None
    offset = place[0] - centre[0], place[1] - centre[1]
    sine = cross(*axes)
    rays = [1 if weight * sine >= 0 else -1 for weight in (cross(offset, axes[1]), cross(axes[0], offset))]
    return rays, 1 if sine * rays[0] * rays[1] >= 0 else -1


def graphics(lines, rays, sense, place, pixel):
    axes = directions(lines, rays)
    centre = vertex(lines, axes)
    span = max(dist(*lines[0]), dist(*lines[1]), dist(lines[0][0], lines[1][0]), 24 * pixel)
    if centre is None or dist(centre, lines[0][0]) > 12 * span:
        label = tuple(place) if place is not None else tuple(sum(axis) / 4 for axis in zip(*(lines[0] + lines[1])))
        feet = [_nearest_on_segment(label, *line) for line in lines]
        return [(foot, label) for foot in feet if dist(foot, label) > 3 * pixel], label

    start = math.atan2(axes[0][1], axes[0][0])
    sweep = turn(*axes)
    if abs(abs(sweep) - math.pi) <= 1e-8:
        sweep = sense * math.pi
    radius = max(22 * pixel, dist(centre, place) if place is not None else 0.3 * span)

    def point(angle):
        return centre[0] + radius * math.cos(angle), centre[1] + radius * math.sin(angle)

    count = max(4, math.ceil(abs(sweep) / math.radians(5)))
    arc = [point(start + sweep * index / count) for index in range(count + 1)]
    segments = list(zip(arc, arc[1:]))
    size = min(8 * pixel, radius * abs(sweep) / 3)
    for line, tip, angle, sign in zip(lines, (arc[0], arc[-1]), (start, start + sweep), (1, -1)):
        foot = _nearest_on_segment(tip, *line)
        gap = dist(foot, tip)
        if gap > 3 * pixel:
            way = (tip[0] - foot[0]) / gap, (tip[1] - foot[1]) / gap
            segments.append(((foot[0] + way[0] * 3 * pixel, foot[1] + way[1] * 3 * pixel),
                             (tip[0] + way[0] * 5 * pixel, tip[1] + way[1] * 5 * pixel)))
        tangent = math.copysign(1, sweep) * sign
        for side in (-0.35, 0.35):
            segments.append((tip, (tip[0] + size * (-tangent * math.sin(angle) + side * math.cos(angle)),
                                   tip[1] + size * (tangent * math.cos(angle) + side * math.sin(angle)))))
    return segments, point(start + sweep / 2)
