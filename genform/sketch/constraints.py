"""Solve the stored, local 2D sketch equations without a viewport or the solid kernel."""
from __future__ import annotations

from collections import defaultdict
import copy
import math

import numpy as np

from .. import sketchgeom as geom
from .dimension import dimension_points, dimension_value


TOLERANCE = 1e-8
CONFLICT = '草图约束冲突：检查标注尺寸、几何关系或固定的图形'
LOST_REFERENCE = '草图约束引用的图形或点已不存在'

_FIELDS = {
    'line': ('x1', 'y1', 'x2', 'y2'), 'slot': ('x1', 'y1', 'x2', 'y2', 'w'), 'point': ('x', 'y'),
    'rect': ('cx', 'cy', 'w', 'h'), 'circle': ('cx', 'cy', 'r'), 'arc': ('cx', 'cy', 'r', 'a0', 'a1'),
    'arcslot': ('cx', 'cy', 'r', 'a0', 'a1', 'w'), 'ellipse': ('cx', 'cy', 'rx', 'ry', 'angle'),
    'ngon': ('cx', 'cy', 'r', 'angle'), 'equation': ('ox', 'oy'),
}
_POSITIVE = frozenset(('w', 'h', 'r', 'rx', 'ry'))
_ANGLES = frozenset(('angle', 'a0', 'a1'))


class ConstraintError(ValueError):
    pass


def point_options(shape):
    counts = defaultdict(int)
    for kind, point in geom.key_points(shape):
        yield (kind, counts[kind]), point
        counts[kind] += 1


def relation_point(shape, ref):
    return dict(point_options(shape))[tuple(ref)]


def _vector(shape):
    return float(shape['x2']) - float(shape['x1']), float(shape['y2']) - float(shape['y1'])


def _centre(shape):
    return float(shape.get('cx', 0.0)), float(shape.get('cy', 0.0))


def _relation_residual(shapes, relation):
    kind, indices = relation['kind'], relation['shapes']
    first, last = shapes[indices[0]], shapes[indices[-1]]
    if kind in ('horizontal', 'vertical'):
        return (_vector(first)[1 if kind == 'horizontal' else 0],)
    if kind == 'coincident':
        start, end = (relation_point(shape, ref) for shape, ref in zip((first, last), relation['points']))
        return end[0] - start[0], end[1] - start[1]
    if kind == 'concentric':
        start, end = _centre(first), _centre(last)
        return end[0] - start[0], end[1] - start[1]
    if kind == 'equal':
        return (math.hypot(*_vector(last)) - math.hypot(*_vector(first)),) if first['type'] == 'line' else (last['r'] - first['r'],)
    if kind == 'tangent':
        line, curve = (first, last) if first['type'] == 'line' else (last, first)
        dx, dy = _vector(line)
        cx, cy = _centre(curve)
        gap = ((cx - line['x1']) * -dy + (cy - line['y1']) * dx) / max(math.hypot(dx, dy), TOLERANCE)
        return (abs(gap) - curve['r'],)
    dx, dy = _vector(first)
    ux, uy = _vector(last)
    angle = math.atan2(dx * uy - dy * ux, dx * ux + dy * uy)
    turn = math.remainder(angle - (math.pi / 2 if kind == 'perpendicular' else 0.0), math.pi)
    if kind != 'collinear':
        return (turn,)
    rise = ((last['x1'] - first['x1']) * -dy + (last['y1'] - first['y1']) * dx) / max(math.hypot(dx, dy), TOLERANCE)
    return turn, rise


def _dimension_residual(shapes, dimension, target):
    if target == 0 and dimension.get('b') is not None:
        start, end = dimension_points(shapes, dimension)
        delta = end[0] - start[0], end[1] - start[1]
        mode = dimension.get('mode', 'a')
        return delta[:1] if mode == 'h' else delta[1:] if mode == 'v' else delta
    return (dimension_value(shapes, dimension) - target,)


def _indices(shapes, indices, kinds):
    if len(indices) != len(kinds) or any(type(index) is not int or not 0 <= index < len(shapes) or
                                           shapes[index]['type'] != kind for index, kind in zip(indices, kinds)):
        raise ConstraintError(LOST_REFERENCE)
    return tuple(dict.fromkeys(indices))


def _equations(shapes, dims, relations):
    for dim in dims:
        if 'target' not in dim:
            continue
        single = dim.get('b') is None
        indices = _indices(shapes, (dim['a'],) if single else (dim['a'], dim['b']),
                           (dim['ta'],) if single else (dim['ta'], dim['tb']))
        target = float(dim['target'])
        if not math.isfinite(target) or target < 0 or (single and target <= TOLERANCE):
            raise ConstraintError('驱动尺寸必须是有效的长度')
        yield indices, lambda work, dim=dim, target=target: _dimension_residual(work, dim, target)
    for relation in relations:
        kind, indices = relation['kind'], relation['shapes']
        group = _indices(shapes, indices, relation['types'])
        if len(group) != (1 if kind in ('horizontal', 'vertical') else 2) or kind not in geom.relations_for(
                [shapes[index] for index in group]):
            raise ConstraintError(LOST_REFERENCE)
        if kind == 'coincident' and len(relation.get('points', ())) != 2:
            raise ConstraintError(LOST_REFERENCE)
        yield group, lambda work, relation=relation: _relation_residual(work, relation)


def _groups(equations, changed):
    touching = defaultdict(list)
    for row, (indices, _) in enumerate(equations):
        for index in indices:
            touching[index].append(row)
    seen = set()
    for start in touching if changed is None else sorted(changed):
        if start in seen or start not in touching:
            continue
        queue, rows = [start], set()
        seen.add(start)
        for index in queue:
            for row in touching[index]:
                if row not in rows:
                    rows.add(row)
                    for other in equations[row][0]:
                        if other not in seen:
                            seen.add(other)
                            queue.append(other)
        yield queue, [equations[row] for row in sorted(rows)]


def _bindings(shape):
    radius = max(1.0, *(float(shape.get(key, 0.0)) for key in ('r', 'rx', 'ry')))
    for key in _FIELDS.get(shape['type'], ()):
        yield shape, key, (180 / math.pi / radius if key in _ANGLES else 1.0)
    if shape['type'] in ('polygon', 'spline'):
        shape['points'] = [list(point) for point in shape['points']]
        for point in shape['points']:
            yield point, 0, 1.0
            yield point, 1, 1.0


def _valid(shape):
    if shape['type'] in ('line', 'slot') and math.hypot(*_vector(shape)) <= 10 * TOLERANCE:
        return False
    if shape['type'] == 'arcslot' and shape['w'] >= 2 * shape['r'] - TOLERANCE:
        return False
    return all(shape[key] > 0 for key in _POSITIVE.intersection(_FIELDS.get(shape['type'], ())))


def _project(work, indices, equations, locked, preferred, held):
    residuals = [np.asarray(equation(work), dtype=float) for _, equation in equations]
    error = np.concatenate(residuals)
    if np.max(abs(error)) <= TOLERANCE and all(_valid(work[index]) for index in indices):
        return

    bindings, columns, freedom = [], {}, []
    for index in indices:
        if index in locked or work[index].get('fixed'):
            continue
        work[index] = copy.deepcopy(work[index])
        first = len(bindings)
        for container, key, scale in _bindings(work[index]):
            if key in held.get(index, ()):
                continue
            bindings.append((container, key))
            freedom.append(scale * (0.2 if index in preferred else 1.0))
        columns[index] = slice(first, len(bindings))
    if not bindings or not np.all(np.isfinite(error)):
        raise ConstraintError(CONFLICT)

    values = np.array([float(container.get(key, 0.0) if isinstance(container, dict) else container[key])
                       for container, key in bindings])
    row_ranges, start = [], 0
    for residual in residuals:
        row_ranges.append(slice(start, start + len(residual)))
        start += len(residual)

    def write(vector):
        for (container, key), value in zip(bindings, vector):
            container[key] = float(value)

    write(values)
    for _ in range(20):
        jacobian = np.zeros((len(error), len(values)))
        for (references, equation), rows in zip(equations, row_ranges):
            for index in references:
                if index not in columns:
                    continue
                for column in range(columns[index].start, columns[index].stop):
                    container, key = bindings[column]
                    value = values[column]
                    step = max(1e-5, 8 * math.ulp(value))
                    container[key] = float(value + step)
                    jacobian[rows, column] = (np.asarray(equation(work)) - error[rows]) / step
                    container[key] = float(value)
        delta = np.asarray(freedom) * np.linalg.lstsq(jacobian * freedom, -error, rcond=1e-8)[0]
        if not np.all(np.isfinite(delta)):
            break
        score = float(error @ error)
        for attempt in range(12):
            trial = values + delta * (0.5 ** attempt)
            write(trial)
            if not all(_valid(work[index]) for index in indices):
                continue
            after = np.concatenate([equation(work) for _, equation in equations])
            if np.max(abs(after)) <= TOLERANCE:
                return
            if float(after @ after) < score:
                values, error = trial, after
                break
        else:
            break
    raise ConstraintError(CONFLICT)


def solve(shapes, dims=(), relations=(), *, changed=None, locked=(), preferred=(), held=None):
    """Project an edit onto its connected equations. Return new shapes or raise, without mutating the inputs."""
    work = list(shapes)
    try:
        equations = list(_equations(work, dims, relations))
        locked, preferred = set(locked), set(preferred)
        for indices, rules in _groups(equations, None if changed is None else set(changed)):
            _project(work, indices, rules, locked, preferred, held or {})
    except ConstraintError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, OverflowError, np.linalg.LinAlgError) as error:
        raise ConstraintError(LOST_REFERENCE) from error
    return work
