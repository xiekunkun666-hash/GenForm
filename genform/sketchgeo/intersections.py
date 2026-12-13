"""Intersections on finite sketch curves, with parameters on both curves."""
from __future__ import annotations

import math

from .base import _bezier_at, dist, JOIN
from .parameters import angle_bounds, CONICS, CROSSING_TOL, oval_local, parameter_on, point_at, split_bezier


def _line_line(first, last, start, end):
    dx, dy, ux, uy = last[0] - first[0], last[1] - first[1], end[0] - start[0], end[1] - start[1]
    cross = dx * uy - dy * ux
    if abs(cross) <= 1e-12 * math.hypot(dx, dy) * math.hypot(ux, uy):
        return []
    offset_x, offset_y = start[0] - first[0], start[1] - first[1]
    fraction = (offset_x * uy - offset_y * ux) / cross
    spot = (first[0] + dx * fraction, first[1] + dy * fraction)
    return [spot] if all(parameter_on(prim, spot) is not None for prim in (('line', first, last), ('line', start, end))) else []


def _circle_circle(first, radius, last, other_radius):
    gap = dist(first, last)
    if gap < 1e-12 or gap > radius + other_radius + 1e-9 or gap < abs(radius - other_radius) - 1e-9:
        return []
    along = ((radius - other_radius) * (radius + other_radius) + gap * gap) / (2 * gap)
    height = math.sqrt(max((radius - along) * (radius + along), 0.0))
    ux, uy = (last[0] - first[0]) / gap, (last[1] - first[1]) / gap
    base = (first[0] + ux * along, first[1] + uy * along)
    return ([(base[0] - uy * height, base[1] + ux * height), (base[0] + uy * height, base[1] - ux * height)]
            if height >= 1e-9 else [base])


def _matching(first, last, spots):
    found = []
    for spot in spots:
        before, after = parameter_on(first, spot), parameter_on(last, spot)
        if before is not None and after is not None and dist(point_at(first, before), point_at(last, after)) <= CROSSING_TOL:
            found.append((before, after))
    return found


def _line_oval(line, oval):
    start, end = (oval_local(oval, point) for point in line[1:])
    dx, dy = end[0] - start[0], end[1] - start[1]
    span = math.hypot(dx, dy)
    if span == 0:
        return []
    ux, uy = dx / span, dy / span
    across = ux * start[1] - uy * start[0]
    if abs(across) > 1 + 1e-12:
        return []
    ahead = -(ux * start[0] + uy * start[1])
    offset = math.sqrt(max(0.0, (1 - abs(across)) * (1 + abs(across))))
    candidates = [point_at(line, along / span) for along in sorted({ahead - offset, ahead + offset})]
    return _matching(line, oval, candidates)


def _scalar_at(values, fraction):
    if fraction in (0, 1):
        return values[0 if fraction == 0 else -1]
    while len(values) > 1:
        values = [first + (last - first) * fraction for first, last in zip(values, values[1:])]
    return values[0]


def _roots(values, tolerance):
    """Find roots of a Bernstein polynomial by splitting at its stationary points."""
    low, high = min(values), max(values)
    if len(values) <= 1 or low > tolerance or high < -tolerance or max(abs(low), abs(high)) <= tolerance:
        return []
    derivative = [last - first for first, last in zip(values, values[1:])]
    stations = [0.0, *(value for value in _roots(derivative, tolerance / 4) if 0 < value < 1), 1.0]
    numbers = [_scalar_at(values, station) for station in stations]
    found, bracketed = [], set()
    for index, (first, last) in enumerate(zip(numbers, numbers[1:])):
        if first == 0 or last == 0 or (first < 0) == (last < 0):
            continue
        bracketed.update((index, index + 1))
        left, right = stations[index:index + 2]
        for _ in range(64):
            middle = (left + right) / 2
            if middle in (left, right):
                break
            value = _scalar_at(values, middle)
            if value == 0:
                left = right = middle
                break
            if (value < 0) == (first < 0):
                left = middle
            else:
                right = middle
        found.append((left + right) / 2)
    found.extend(station for index, (station, value) in enumerate(zip(stations, numbers))
                 if abs(value) <= tolerance and index not in bracketed)
    return sorted(found)


def _line_bezier(line, bezier):
    start, end = line[1:]
    span = dist(start, end)
    if span == 0:
        return []
    ux, uy = (end[0] - start[0]) / span, (end[1] - start[1]) / span
    heights = [ux * (point[1] - start[1]) - uy * (point[0] - start[0]) for point in bezier[1:]]
    found = []
    for fraction in _roots(heights, 1e-10):
        along = parameter_on(line, point_at(bezier, fraction))
        if along is not None:
            found.append((along, fraction))
    return found


def _conic_poles(prim):
    start, end = angle_bounds(prim)
    count = max(1, math.ceil((end - start) / (math.pi / 2)))
    weight = math.cos((end - start) / (2 * count))
    cx, cy = prim[1]
    for index in range(count):
        mid_x, mid_y = point_at(prim, (index + 0.5) / count)
        middle = (cx + (mid_x - cx) / weight, cy + (mid_y - cy) / weight)
        yield (point_at(prim, index / count), middle, point_at(prim, (index + 1) / count)), (1.0, weight, 1.0)


def _oval_polynomial(poles, weights, oval):
    local = [oval_local(oval, point) for point in poles]
    degree = len(poles) - 1
    factors = [math.comb(degree, index) * weight for index, weight in enumerate(weights)]
    return [math.fsum(factors[index] * factors[total - index] *
                      (local[index][0] * local[total - index][0] + local[index][1] * local[total - index][1] - 1)
                      for index in range(max(0, total - degree), min(degree, total) + 1)) / math.comb(2 * degree, total)
            for total in range(2 * degree + 1)]


def _curve_oval(curve, oval):
    bezier = curve[0] == 'bezier'
    segments = [(curve[1:], (1.0,) * (len(curve) - 1))] if bezier else _conic_poles(curve)
    found = []
    for poles, weights in segments:
        for root in _roots(_oval_polynomial(poles, weights, oval), 2e-13):
            if bezier:
                first, spot = root, point_at(curve, root)
            else:
                cx, cy = curve[1]
                offsets = [(weight * (point[0] - cx), weight * (point[1] - cy)) for point, weight in zip(poles, weights)]
                off_x, off_y = _bezier_at(offsets, root)
                scale = _scalar_at(weights, root)
                spot = cx + off_x / scale, cy + off_y / scale
                first = parameter_on(curve, spot)
            second = parameter_on(oval, spot)
            if first is not None and second is not None and dist(point_at(curve, first), point_at(oval, second)) <= CROSSING_TOL:
                found.append((first, second))
    return found


def _bounds(poles):
    xs, ys = zip(*poles)
    return min(xs), max(xs), min(ys), max(ys)


def _separated(first, last):
    start, end = first[0], first[-1]
    span = dist(start, end)
    if span <= CROSSING_TOL:
        return False
    ux, uy = (end[0] - start[0]) / span, (end[1] - start[1]) / span

    def heights(poles):
        return [ux * (point[1] - start[1]) - uy * (point[0] - start[0]) for point in poles]

    own, other = heights(first), heights(last)
    return min(other) > max(own) + 1e-12 or min(own) > max(other) + 1e-12


def _polish(first, last, before, after):
    direction_first = [(end[0] - start[0], end[1] - start[1]) for start, end in zip(first[1:], first[2:])]
    direction_last = [(end[0] - start[0], end[1] - start[1]) for start, end in zip(last[1:], last[2:])]
    gap = math.inf
    best = before, after
    for _ in range(24):
        spot, other = point_at(first, before), point_at(last, after)
        error = dist(spot, other)
        if error >= gap:
            break
        gap, best = error, (before, after)
        dx, dy = _bezier_at(direction_first, before)
        ux, uy = _bezier_at(direction_last, after)
        cross = dx * uy - dy * ux
        if abs(cross) <= 1e-14 * math.hypot(dx, dy) * math.hypot(ux, uy):
            break
        rx, ry = other[0] - spot[0], other[1] - spot[1]
        before = min(1.0, max(0.0, before + (rx * uy - ry * ux) / (cross * len(direction_first))))
        after = min(1.0, max(0.0, after + (rx * dy - ry * dx) / (cross * len(direction_last))))
    return gap, best


def _bezier_bezier(first, last):
    if first[1:] in (last[1:], last[:0:-1]):
        return []
    pending, found = [(first[1:], 0.0, 1.0, last[1:], 0.0, 1.0)], []
    for _ in range(4096):
        if not pending:
            return found
        left, low, high, right, start, end = pending.pop()
        x0, x1, y0, y1 = _bounds(left)
        u0, u1, v0, v1 = _bounds(right)
        if (max(x0, u0) > min(x1, u1) + 1e-12 or max(y0, v0) > min(y1, v1) + 1e-12
                or _separated(left, right) or _separated(right, left)):
            continue
        left_span, right_span = max(x1 - x0, y1 - y0), max(u1 - u0, v1 - v0)
        middle, across = (low + high) / 2, (start + end) / 2
        if (max(left_span, right_span) <= JOIN / 2 or
                (middle in (low, high) and across in (start, end))):
            error, pair = _polish(first, last, middle, across)
            if error <= CROSSING_TOL:
                found.append(pair)
        elif (left_span >= right_span and middle not in (low, high)) or across in (start, end):
            before, after = split_bezier(left, 0.5)
            pending.extend(((after, middle, high, right, start, end), (before, low, middle, right, start, end)))
        else:
            before, after = split_bezier(right, 0.5)
            pending.extend(((left, low, high, after, across, end), (left, low, high, before, start, across)))
    return []


def crossing_parameters(first, last):
    first = ('line', *first[1:]) if first[0] == 'bezier' and len(first) == 3 else first
    last = ('line', *last[1:]) if last[0] == 'bezier' and len(last) == 3 else last
    if first[0] == 'line':
        if last[0] == 'line':
            found = _matching(first, last, _line_line(*first[1:], *last[1:]))
        else:
            found = _line_oval(first, last) if last[0] in CONICS else _line_bezier(first, last)
    elif last[0] == 'line':
        return [(after, before) for before, after in crossing_parameters(last, first)]
    elif first[0] in ('circle', 'arc') and last[0] in ('circle', 'arc'):
        found = _matching(first, last, _circle_circle(*first[1:3], *last[1:3]))
    elif last[0] in CONICS:
        found = _curve_oval(first, last)
    elif first[0] in CONICS:
        return [(after, before) for before, after in crossing_parameters(last, first)]
    else:
        found = _bezier_bezier(first, last)
    distinct = []
    for before, after in sorted(found, key=lambda pair: dist(point_at(first, pair[0]), point_at(last, pair[1]))):
        spot = point_at(first, before)
        if not any(abs(old - before) < 1e-4 and abs(other - after) < 1e-4 and dist(spot, point_at(first, old)) <= JOIN
                   for old, other in distinct):
            distinct.append((before, after))
    return sorted(distinct)


def intersections(first, last):
    return [point_at(first, before) for before, _ in crossing_parameters(first, last)]
