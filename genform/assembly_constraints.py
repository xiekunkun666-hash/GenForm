"""面配合的角度条件和距离范围。只在满足所有条件的位置里选离原摆放最近的解。"""
from __future__ import annotations

import math
from itertools import combinations, product

import numpy as np

LINEAR_TOLERANCE = 1e-6
ANGULAR_TOLERANCE = 1e-7


def angle_between(source, target):
    return math.atan2(float(np.linalg.norm(np.cross(source, target))), float(source @ target))


def _around(axis, angle):
    across, up, depth = axis
    skew = np.array(((0, -depth, up), (depth, 0, -across), (-up, across, 0)))
    return np.eye(3) + math.sin(angle) * skew + (1 - math.cos(angle)) * (skew @ skew)


def _clamp(value, low, high):
    return min(max(value, low), high)


def fits_angles(turn, rows):
    for source, target, low, high in rows:
        angle = angle_between(turn @ source, target)
        if angle < low - ANGULAR_TOLERANCE or angle > high + ANGULAR_TOLERANCE:
            return False
    return True


def _angle_axis(source, target):
    direction = np.cross(target, source)
    length = float(np.linalg.norm(direction))
    if length < 1e-12:
        direction = np.cross(target, np.eye(3)[np.argmin(np.abs(target))])
        length = float(np.linalg.norm(direction))
    return direction / length


def _residual(turn, rows):
    axes, errors = [], []
    for source, target, low, high in rows:
        current = turn @ source
        angle = angle_between(current, target)
        delta = angle - _clamp(angle, low, high)
        if low == high or delta:
            axes.append(_angle_axis(current, target))
            errors.append(delta)
    return np.asarray(axes).reshape(-1, 3), np.asarray(errors)


def _polish(start, rows):
    turn = start
    for _ in range(36):
        axes, errors = _residual(turn, rows)
        if np.max(np.abs(errors), initial=0.0) <= ANGULAR_TOLERANCE:
            return turn
        step = np.linalg.lstsq(axes, -errors, rcond=1e-5)[0]
        length = float(np.linalg.norm(step))
        if length < 1e-10:
            break
        before = errors @ errors
        for share in (1.0, 0.5, 0.25, 0.125, 0.0625):
            trial = _around(step / length, min(length, math.pi / 2) * share) @ turn
            _, error = _residual(trial, rows)
            if error @ error < before:
                turn = trial
                break
        else:
            break
    return turn if fits_angles(turn, rows) else None


def free_turns(rows):
    """没有固定方向时，单个角度直接投到圆锥；多个角度从不同姿态求解，再严格验算。"""
    identity = np.eye(3)
    if fits_angles(identity, rows):
        yield identity
        return
    if len(rows) == 1:
        source, target, low, high = rows[0]
        angle = angle_between(source, target)
        yield _around(_angle_axis(source, target), _clamp(angle, low, high) - angle)
        return
    seeds = [identity]
    for source, target, low, high in rows:
        angle = angle_between(source, target)
        direction = _angle_axis(source, target)
        seeds.extend(_around(direction, bound - angle) for bound in {low, high})
    seeds.extend(_around(axis, angle) for axis in identity for angle in (-math.pi / 2, math.pi / 2, math.pi))
    for start in seeds:
        if (turn := _polish(start, rows)) is not None:
            yield turn


def twist_turns(turn, axis, rows):
    """同轴后只剩绕轴旋转。角余弦是一阶正弦波，解出所有区间边界。"""
    yield turn
    choices = set()
    for source, target, low, high in rows:
        current = turn @ source
        along = axis * (axis @ current)
        transverse = current - along
        constant = float(target @ along)
        cosine, sine = float(target @ transverse), float(target @ np.cross(axis, transverse))
        span = math.hypot(cosine, sine)
        if span < 1e-12:
            continue
        phase = math.atan2(sine, cosine)
        for bound in {low, high}:
            root = (math.cos(bound) - constant) / span
            if abs(root) <= 1 + 1e-12:
                reach = math.acos(_clamp(root, -1.0, 1.0))
                choices.update(math.remainder(value, math.tau) for value in (phase - reach, phase + reach))
    for angle in sorted(choices, key=lambda value: (abs(value), value)):
        if abs(angle) > 1e-12:
            yield _around(axis, angle) @ turn


def translation_near(seed, equations, ranges):
    """解三维平移。若最小改动的解超界，只需试最多三张独立的限位边界。"""
    matrix = np.asarray([normal for normal, _ in equations]).reshape(-1, 3)
    offsets = np.asarray([offset for _, offset in equations])
    limits = np.asarray([normal for normal, _, _ in ranges]).reshape(-1, 3)
    low = np.asarray([first for _, first, _ in ranges])
    high = np.asarray([last for _, _, last in ranges])
    tolerance = LINEAR_TOLERANCE * 10

    def closest(rows, targets):
        if not len(rows):
            return seed
        step = np.linalg.lstsq(rows, targets - rows @ seed, rcond=LINEAR_TOLERANCE)[0]
        placed = seed + step
        return placed if np.max(np.abs(rows @ placed - targets)) <= tolerance else None

    def inside(placed):
        projected = limits @ placed
        return np.all(projected >= low - tolerance) and np.all(projected <= high + tolerance)

    initial = closest(matrix, offsets)
    if initial is None or inside(initial):
        return initial
    rank = np.linalg.matrix_rank(matrix, tol=LINEAR_TOLERANCE) if len(equations) else 0
    nearest, best = None, math.inf
    for count in range(1, min(3 - rank, len(ranges)) + 1):
        for active in combinations(range(len(ranges)), count):
            rows = np.vstack((matrix, limits[list(active)]))
            if np.linalg.matrix_rank(rows, tol=LINEAR_TOLERANCE) < rank + count:
                continue
            for target in product(*((low[index], high[index]) for index in active)):
                placed = closest(rows, np.concatenate((offsets, target)))
                if placed is not None and inside(placed):
                    step = placed - seed
                    if (distance := float(step @ step)) < best:
                        nearest, best = placed, distance
    return nearest
