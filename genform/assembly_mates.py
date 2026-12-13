"""面配合的零件局部引用和刚体摆放。一个零件的多条配合一起算。"""
from __future__ import annotations

import math
from graphlib import CycleError, TopologicalSorter
from itertools import combinations, product

import numpy as np

from .assembly_constraints import (LINEAR_TOLERANCE, angle_between, fits_angles, free_turns, translation_near, twist_turns)
from .sketchgeo.base import evaluate


FACE_KINDS = {'plane': '平面配合', 'cylinder': '同轴配合', 'angle': '角度配合', 'limit_distance': '距离限位', 'limit_angle': '角度限位'}
FACE_NAMES = {'plane': '平面', 'cylinder': '圆柱面'}
ANGLE_KINDS = {'angle', 'limit_angle'}
LIMIT_KINDS = {'limit_distance', 'limit_angle'}
PLANE_KINDS = ('plane', 'angle', 'limit_distance', 'limit_angle')
ADVANCED = ANGLE_KINDS | LIMIT_KINDS
MOTION_CONFLICT = '这组配合和运动副不能同时带动零件，请先移除运动副或角度、限位配合'
TOLERANCE = LINEAR_TOLERANCE


def gap_value(text, known):
    value = evaluate(text.strip()[1:], **known) if isinstance(text, str) and text.strip().startswith('=') else float(text)
    if not math.isfinite(value):
        raise ValueError('距离要填有限的数字')
    return value


def face_id(table, reference):
    found = [index for index, entry in table.items() if entry['ref'] == reference]
    return found[0] if len(found) == 1 else None


def mates_surface(kind):
    return 'cylinder' if kind == 'cylinder' else 'plane'


def mate_unit(kind):
    return '°' if kind in ANGLE_KINDS else 'mm' if kind in ('plane', 'limit_distance') else ''


def field_text(value):
    return '' if value is None else str(value)


def bounds(row, known):
    kind = row['kind']
    if kind == 'cylinder':
        return 0.0, 0.0
    try:
        if kind in LIMIT_KINDS:
            low, high = (gap_value(row[key], known) for key in ('min', 'max'))
        else:
            low = high = gap_value(row['value'], known)
    except (KeyError, ValueError, TypeError, ArithmeticError) as error:
        message = ('限位要填数字或有效的 =表达式' if kind in LIMIT_KINDS else
                   '角度要填数字或有效的 =表达式' if kind == 'angle' else '距离要填数字或有效的 =表达式')
        raise ValueError(message) from error
    if low > high:
        raise ValueError('最小值不能大于最大值')
    if kind in ANGLE_KINDS and not (0 <= low <= high <= 180):
        raise ValueError('角度必须在 0 到 180 度之间')
    return low, high


def _references(row, tables):
    source, target = (tables.get(row[key], {}) for key in ('part', 'to'))
    first = source.get(face_id(source, row['face']))
    last = target.get(face_id(target, row['target']))
    if not first or not last or first['kind'] != last['kind'] or first['kind'] != mates_surface(row['kind']):
        raise ValueError('找不到原来选的面，请重选两个面')
    return first, last


def measure(row, parts, tables):
    """→ 当前距离/角度、基准面上的一点和外法线。"""
    first, last = _references(row, tables)
    turn, offset = pose(parts[row['part']])
    base_turn, base_move = pose(parts[row['to']])
    normal, origin = base_turn @ last['axis'], base_turn @ last['point'] + base_move
    if row['kind'] in ANGLE_KINDS:
        value = math.degrees(angle_between(turn @ first['axis'], -normal if row.get('flip') else normal))
    else:
        value = float((turn @ first['point'] + offset - origin) @ normal)
    return value, origin, normal


def mate_members(mates, kinds):
    """包含指定配合的连接组里的所有零件。"""
    members = {row[key] for row in mates if row['kind'] in kinds for key in ('part', 'to')}
    if not members:
        return members
    links = {}
    for row in mates:
        part, base = row['part'], row['to']
        links.setdefault(part, set()).add(base)
        links.setdefault(base, set()).add(part)
    pending = list(members)
    while pending:
        added = links[pending.pop()] - members
        members.update(added)
        pending.extend(added)
    return members


def advanced_members(mates):
    return mate_members(mates, ADVANCED)


def rotation(turn):
    """顺序和内核摆放一致：绕 X、Y、Z 依次转。"""
    rx, ry, rz = np.radians(turn)
    sx, sy, sz = np.sin((rx, ry, rz))
    cx, cy, cz = np.cos((rx, ry, rz))
    return np.array([[cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
                     [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
                     [-sy, cy * sx, cy * cx]])


def _angles(rotation):
    horizontal = np.hypot(rotation[0, 0], rotation[1, 0])
    pitch = np.arctan2(-rotation[2, 0], horizontal)
    if horizontal > 1e-10:
        roll, yaw = np.arctan2(rotation[2, 1], rotation[2, 2]), np.arctan2(rotation[1, 0], rotation[0, 0])
    else:
        roll, yaw = np.arctan2(-rotation[1, 2], rotation[1, 1]), 0.0
    return np.degrees([roll, pitch, yaw]).tolist()


def pose(part):
    turn = rotation(part['turn'])
    if part.get('mirror'):
        turn[:, 1] *= -1
    return turn, np.asarray(part['move'], dtype=float)


def _frame(first, second):
    across = second - first * (first @ second)
    length = np.linalg.norm(across)
    if length <= TOLERANCE:
        return None
    across /= length
    return np.column_stack((first, across, np.cross(first, across)))


def _align(first, second):
    dot = np.clip(first @ second, -1, 1)
    cross = np.cross(first, second)
    length = np.linalg.norm(cross)
    if length < 1e-12:
        if dot > 0:
            return np.eye(3)
        axis = np.cross(first, np.eye(3)[np.argmin(np.abs(first))])
        axis /= np.linalg.norm(axis)
        return 2 * np.outer(axis, axis) - np.eye(3)
    vx, vy, vz = cross / length
    skew = np.array([[0, -vz, vy], [vz, 0, -vx], [-vy, vx, 0]])
    return np.eye(3) + skew * length + (skew @ skew) * (1 - dot)


def _directions(rows):
    first = rows[0]
    second = next((row for row in rows[1:] if _frame(first[1], row[1]) is not None), None)
    if second is None:
        cylinders = [row for row in rows if row[0] == 'cylinder']
        for left, right in combinations(cylinders, 2):
            source, target = right[2] - left[2], right[4] - left[4]
            source -= first[1] * (first[1] @ source)
            target -= first[3] * (first[3] @ target)
            span, gap = np.linalg.norm(source), np.linalg.norm(target)
            if min(span, gap) > TOLERANCE:
                second = 'across', source / span, None, target / gap
                break
    directions = [first] if second is None else [first, second]
    choices = [(1, -1) if row[0] == 'cylinder' else (1,) for row in directions]
    for signs in product(*choices):
        target = [row[3] * sign for row, sign in zip(directions, signs)]
        if second is None:
            yield _align(first[1], target[0]), target[0]
        elif (basis := _frame(*target)) is not None:
            yield basis @ _frame(first[1], second[1]).T, None


def _turns(rows, angles):
    if not rows:
        yield from free_turns(angles)
        return
    for turn, axis in _directions(rows):
        if axis is not None and angles:
            yield from twist_turns(turn, axis, angles)
        else:
            yield turn


def _translation(turn, move, rows, axes):
    equations = [(np.eye(3)[axis], value) for axis, value in axes.items()]
    ranges = []
    for kind, source, point, target, base_point, low, high in rows:
        actual = turn @ source
        delta = base_point - turn @ point
        if kind == 'cylinder':
            if min(np.linalg.norm(actual - target), np.linalg.norm(actual + target)) > TOLERANCE:
                return None
            across = np.eye(3) - np.outer(target, target)
            equations.extend(zip(across, across @ delta))
        else:
            if np.linalg.norm(actual - target) > TOLERANCE:
                return None
            shift = float(target @ delta)
            if low == high:
                equations.append((target, shift + low))
            else:
                ranges.append((target, shift + low, shift + high))
    return translation_near(move, equations, ranges)


def _place(part, faces, axes):
    seed, move = pose(part)
    rows, angles = [], []
    for kind, first, base_point, outward, flip, low, high in faces:
        source = seed @ first['axis']
        if kind in ANGLE_KINDS:
            angles.append((source, -outward if flip else outward, math.radians(low), math.radians(high)))
        else:
            keep = flip or kind == 'cylinder'
            direction = outward if keep else -outward
            minimum, maximum = (low, high) if keep else (-high, -low)
            rows.append((kind, source, seed @ first['point'], direction, base_point, minimum, maximum))
    options = []
    for turn in _turns(rows, angles):
        if fits_angles(turn, angles) and (placed := _translation(turn, move, rows, axes)) is not None:
            step = placed - move
            options.append((round(float(3 - np.trace(turn)), 12), float(step @ step), turn, placed))
    if not options:
        raise ValueError('这些配合互相冲突，请检查选面、距离、角度和方向')
    _, _, turn, placed = min(options, key=lambda option: option[:2])
    angles = part['turn'][:] if np.allclose(turn, np.eye(3), atol=1e-10, rtol=0) else _angles(turn @ rotation(part['turn']))
    return {'move': placed.tolist(), 'turn': angles}


def solve(parts, mates, tables, known, *, drive=None, motion_parts=()):
    """目标件先摆。有断面、冲突或循环时保留整组位置；试拖时只解限位所在的组。"""
    face_rows, legacy, links, problems, poses = {}, {}, {}, {}, {}
    motion_parts = set(motion_parts)
    for number, row in enumerate(mates):
        part, base = row['part'], row['to']
        if not (0 <= part < len(parts) and 0 <= base < len(parts)):
            continue
        links.setdefault(part, set()).add(base)
        links.setdefault(base, set()).add(part)
        if row['kind'] in FACE_KINDS:
            face_rows.setdefault(part, []).append((number, row))
        else:
            axis = 'XYZ'.index(row['axis'])
            axes = legacy.setdefault(part, {})
            if row['kind'] == 'coaxial':
                axes.update({other: (base, 0.0) for other in range(3) if other != axis})
            else:
                try:
                    axes[axis] = (base, gap_value(row['value'], known))
                except (ValueError, TypeError, ArithmeticError):
                    continue

    dependencies = {part: {row['to'] for _, row in rows} for part, rows in face_rows.items()}
    for part, axes in legacy.items():
        dependencies.setdefault(part, set()).update(base for base, _ in axes.values())

    visited = set()
    for start in face_rows:
        if start in visited:
            continue
        members, pending = set(), [start]
        while pending:
            part = pending.pop()
            if part not in members:
                members.add(part)
                pending.extend(sorted(links.get(part, ())))
        visited.update(members)
        local, group_rows = {}, [number for part in members for number, _ in face_rows.get(part, ())]
        if drive is not None and drive[0] not in group_rows:
            continue
        if members & motion_parts and any(mates[number]['kind'] in ADVANCED for number in group_rows):
            problems.update(dict.fromkeys(group_rows, MOTION_CONFLICT))
            continue
        failed = None
        try:
            for part in TopologicalSorter({part: sorted(dependencies.get(part, ())) for part in sorted(members)}).static_order():
                constraint_rows = face_rows.get(part, ())
                axes = {axis: local.get(base, parts[base])['move'][axis] + distance
                        for axis, (base, distance) in legacy.get(part, {}).items()}
                if not constraint_rows:
                    if axes:
                        move = [axes.get(axis, value) for axis, value in enumerate(parts[part]['move'])]
                        local[part] = {'move': move, 'turn': parts[part]['turn'][:]}
                    continue
                if not parts[part].get('path'):
                    raise ValueError('当前零件是固定的，请换一个要移动的零件')
                frames = []
                for failed, row in constraint_rows:
                    base, kind = row['to'], row['kind']
                    mate_face, target_face = _references(row, tables)
                    base_turn, base_move = pose(dict(parts[base], **local.get(base, {})))
                    outward = base_turn @ target_face['axis']
                    low, high = bounds(row, known)
                    if drive is not None and drive[0] == failed and kind in LIMIT_KINDS:
                        low = high = min(max(gap_value(drive[1], known), low), high)
                    frames.append((kind, mate_face, base_turn @ target_face['point'] + base_move, outward, row.get('flip', False), low, high))
                local[part] = _place(parts[part], frames, axes)
        except CycleError:
            problems.update(dict.fromkeys(group_rows, '配合形成循环，请换一个基准零件'))
        except (ValueError, TypeError, ArithmeticError, np.linalg.LinAlgError) as error:
            problems.update(dict.fromkeys(group_rows, '这一组有配合失效或冲突，请检查配合列表'))
            if failed is not None:
                problems[failed] = str(error)
            else:
                problems.update(dict.fromkeys(group_rows, str(error)))
        else:
            poses.update(local)
    return poses, problems
