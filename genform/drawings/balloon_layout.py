"""Arrange balloon heads on aligned lanes and choose short, clear leaders."""
from __future__ import annotations

import math

import numpy as np

from .common import MARGIN


BALLOON_RADIUS = 4.1
SIDES = {'around': '环绕视图', 'top': '视图上方', 'bottom': '视图下方', 'left': '视图左侧', 'right': '视图右侧'}
CLEARANCE = BALLOON_RADIUS + 1.0
LEAD_GAP = BALLOON_RADIUS + 3.2 + 0.5
SPACING = 2 * CLEARANCE + 1.0


def head_box(at):
    across, down = at
    return across - BALLOON_RADIUS, down - BALLOON_RADIUS, across + BALLOON_RADIUS, down + BALLOON_RADIUS


def leader_end(tip, at, reach):
    return tuple(head + (anchor - head) * BALLOON_RADIUS / reach for head, anchor in zip(at, tip))


def _contains(points, box, padding=0.0):
    return ((points >= np.asarray(box[:2]) - padding) & (points <= np.asarray(box[2:]) + padding)).all(axis=-1)


def _positions(size, view, side):
    inset = MARGIN + CLEARANCE
    outer = np.asarray(size) - inset
    center = np.clip((np.asarray(view[:2]) + view[2:]) / 2, inset, outer)

    def lane(axis, start):
        first, last = math.ceil((inset - start) / SPACING), math.floor((outer[axis] - start) / SPACING)
        return start + np.arange(first, last + 1) * SPACING

    def outside(axis, direction):
        edge = view[axis + (2 if direction > 0 else 0)] + direction * LEAD_GAP
        edge = max(edge, inset) if direction > 0 else min(edge, outer[axis])
        extent = outer[axis] - edge if direction > 0 else edge - inset
        rows = edge + direction * SPACING * np.arange(max(0, math.floor(extent / SPACING) + 1))
        axes = [lane(0, center[0]), lane(1, center[1])]
        axes[axis] = rows
        return np.stack(np.meshgrid(*axes), axis=-1).reshape(-1, 2)

    sides = {'top': (1, -1), 'bottom': (1, 1), 'left': (0, -1), 'right': (0, 1)}
    return np.concatenate([outside(*direction) for direction in sides.values()]) if side == 'around' else outside(*sides[side])


def _clear_stroke(points, first, last):
    step = np.subtract(last, first)
    distance = step @ step
    ahead = points - first
    if distance > 1e-12:
        ahead -= np.clip((ahead @ step) / distance, 0, 1)[:, None] * step
    return points[np.einsum('ij,ij->i', ahead, ahead) > CLEARANCE ** 2]


def _hits_boxes(first, last, boxes):
    start, end = np.zeros(len(boxes)), np.ones(len(boxes))
    step = np.subtract(last, first)
    for axis, travel in enumerate(step):
        low, high = boxes[:, axis] - 0.5, boxes[:, axis + 2] + 0.5
        origin = first[axis]
        if abs(travel) < 1e-9:
            end[(origin < low) | (origin > high)] = -1
        else:
            enter, leave = (low - origin) / travel, (high - origin) / travel
            start = np.maximum(start, np.minimum(enter, leave))
            end = np.minimum(end, np.maximum(enter, leave))
    return np.any(start <= end)


def _cross(left, right):
    return left[..., 0] * right[..., 1] - left[..., 1] * right[..., 0]


def _crosses(first, last, strokes):
    direction = np.subtract(last, first)
    begins, ends = strokes[:, 0] - first, strokes[:, 1] - first
    deltas = ends - begins
    left, right = _cross(direction, begins), _cross(direction, ends)
    front, back = _cross(deltas, -begins), _cross(deltas, direction - begins)
    crossed = (left * right < -1e-10) & (front * back < -1e-10)
    along, after = begins @ direction, ends @ direction
    overlap = (np.minimum(np.maximum(along, after), direction @ direction)
               - np.maximum(np.minimum(along, after), 0.0))
    return crossed | ((np.abs(left) < 1e-8) & (np.abs(right) < 1e-8) & (overlap > 1e-8))


def arrange(size, view, groups, occupied, strokes, leaders, side):
    """Each group contains alternate instances: (ID, outline box, nearest point function)."""
    points = _positions(size, view, side)
    for box in occupied:
        points = points[~_contains(points, box, CLEARANCE)]
    for first, last in (*strokes, *leaders):
        points = _clear_stroke(points, first, last)
    artwork = np.asarray(strokes, dtype=float).reshape(-1, 2, 2)
    routes = np.asarray(leaders, dtype=float).reshape(-1, 2, 2)
    obstacles = np.asarray(occupied, dtype=float).reshape(-1, 4)
    border = MARGIN, MARGIN, size[0] - MARGIN, size[1] - MARGIN
    placed = []
    for group in groups:
        if not len(points):
            break
        best, cost = None, math.inf
        for part, bound, nearest in group:
            if ((obstacles[:, :2] <= bound[:2]).all(axis=1) & (obstacles[:, 2:] >= bound[2:]).all(axis=1)).any():
                continue
            gap = np.maximum(np.maximum(bound[:2] - points, points - bound[2:]), 0)
            lower = np.hypot(*gap.T)
            for index in lower.argsort(kind='stable'):
                if lower[index] >= cost:
                    break
                at = tuple(points[index].tolist())
                tip = nearest(at)
                if not (border[0] <= tip[0] <= border[2] and border[1] <= tip[1] <= border[3]):
                    continue
                reach = math.dist(at, tip)
                if not LEAD_GAP - 1e-8 <= reach < cost:
                    continue
                end = leader_end(tip, at, reach)
                if _hits_boxes(tip, end, obstacles) or _crosses(tip, end, routes).any():
                    continue
                score = reach + 5.0 * np.count_nonzero(_crosses(tip, end, artwork))
                if score < cost:
                    best, cost = (part, at, tip, end), score
        if best is not None:
            part, at, tip, end = best
            placed.append((part, at, tip))
            routes = np.concatenate((routes, [[tip, end]]))
            box = head_box(at)
            obstacles = np.concatenate((obstacles, [box]))
            points = points[~_contains(points, box, CLEARANCE)]
            points = _clear_stroke(points, tip, end)
    return placed
