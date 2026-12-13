"""Solve the stored, local 2D sketch equations without a viewport or the solid kernel."""
from __future__ import annotations

from collections import defaultdict
import copy
import math
from typing import NamedTuple

import numpy as np

from .. import sketchgeom as geom
from ..sketchgeo.chain_offset import CHAIN_GAP
from ..sketchgeo.derived import DerivationError, link_key, missing_projections, prepare
from ..sketchgeo.projection import geometry_locked
from .dimension import ANGLE_RANGE, angular_turn, dimension_points, dimension_value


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


class SketchDefinition(NamedTuple):
    freedom: int
    defined: frozenset[int]
    uncounted: int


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


def _endpoint_tangent(shape, ref):
    if shape['type'] == 'line':
        return geom._unit(*_vector(shape))
    angle = math.radians(shape['a0' if ref[1] == 0 else 'a1'])
    return -math.sin(angle), math.cos(angle)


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
        if relation.get('points'):
            (dx, dy), (ux, uy) = (_endpoint_tangent(shape, ref) for shape, ref in zip((first, last), relation['points']))
            return (dx * uy - dy * ux,)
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
    if dimension.get('mode') == 'angle':
        return (math.remainder(angular_turn(shapes, dimension) - dimension['sense'] * math.radians(target), math.tau),)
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
        if dim.get('mode') == 'angle':
            if not 0 <= target <= 180:
                raise ConstraintError(ANGLE_RANGE)
        elif not math.isfinite(target) or target < 0 or (single and target <= TOLERANCE):
            raise ConstraintError('驱动尺寸必须是有效的长度')
        yield indices, lambda work, dim=dim, target=target: _dimension_residual(work, dim, target)
    for relation in relations:
        kind, indices = relation['kind'], relation['shapes']
        group = _indices(shapes, indices, relation['types'])
        if len(group) != (1 if kind in ('horizontal', 'vertical') else 2):
            raise ConstraintError(LOST_REFERENCE)
        if kind == 'tangent' and 'points' in relation:
            types = set(relation['types'])
            refs = relation['points']
            if 'arc' not in types or not types <= {'arc', 'line'} or len(refs) != 2 or any(
                    tuple(ref) not in (('end', 0), ('end', 1)) for ref in refs):
                raise ConstraintError(LOST_REFERENCE)
        elif kind not in geom.relations_for([shapes[index] for index in group]):
            raise ConstraintError(LOST_REFERENCE)
        if kind == 'coincident' and len(relation.get('points', ())) != 2:
            raise ConstraintError(LOST_REFERENCE)
        yield group, lambda work, relation=relation: _relation_residual(work, relation)


def _active_equations(shapes, dims, relations, graph, issues, broken_projections):
    missing = set(issues) | (graph.invalid_projections if graph else missing_projections(shapes, broken_projections))
    rules = _equations(shapes, dims, relations)
    if missing:
        rules = (rule for rule in rules if missing.isdisjoint(rule[0]))
    return list(graph.equations(rules, issues) if graph else rules)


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


def _fields(shape):
    fields = _FIELDS.get(shape['type'], ())
    return (*fields, 'a0', 'a1') if shape['type'] == 'ellipse' and 'a0' in shape else fields


def _bindings(shape):
    radius = max(1.0, *(float(shape.get(key, 0.0)) for key in ('r', 'rx', 'ry')))
    for key in _fields(shape):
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


def _variables(work, indices, locked=(), preferred=(), held=None):
    bindings, columns, scales = [], {}, []
    for index in indices:
        if index in locked or geometry_locked(work[index]):
            continue
        work[index] = copy.deepcopy(work[index])
        first = len(bindings)
        for container, key, scale in _bindings(work[index]):
            if held is not None and key in held.get(index, ()):
                continue
            bindings.append((container, key))
            scales.append(scale * (0.2 if index in preferred else 1.0))
        columns[index] = slice(first, len(bindings))
    return bindings, columns, np.asarray(scales)


def _values(bindings):
    return np.array([float(container.get(key, 0.0) if isinstance(container, dict) else container[key])
                     for container, key in bindings])


def _residuals(work, equations):
    residuals = [np.asarray(equation(work), dtype=float) for _, equation in equations]
    row_ranges, start = [], 0
    for residual in residuals:
        row_ranges.append(slice(start, start + len(residual)))
        start += len(residual)
    return np.concatenate(residuals), row_ranges


def _jacobian(work, equations, error, row_ranges, bindings, columns, values, *, centred=False):
    matrix = np.zeros((len(error), len(bindings)))

    def perturb(equation, binding, value, step):
        container, key = binding
        container[key] = value + step
        try:
            return np.asarray(equation(work))
        except DerivationError:
            return None
        finally:
            container[key] = value

    for (references, equation), rows in zip(equations, row_ranges):
        for index in references:
            if index not in columns:
                continue
            for column in range(columns[index].start, columns[index].stop):
                value = float(values[column])
                step = max(1e-5, 8 * math.ulp(value))
                upper = perturb(equation, bindings[column], value, step)
                lower = perturb(equation, bindings[column], value, -step) if centred or upper is None else None
                if upper is not None and lower is not None:
                    matrix[rows, column] = (upper - lower) / (2 * step)
                elif upper is not None:
                    matrix[rows, column] = (upper - error[rows]) / step
                elif lower is not None:
                    matrix[rows, column] = (error[rows] - lower) / step
    return matrix


def _analysis_matrix(shapes, indices, equations):
    work = list(shapes)
    bindings, columns, scales = _variables(work, indices)
    error, rows = _residuals(work, equations)
    matrix = _jacobian(work, equations, error, rows, bindings, columns, _values(bindings), centred=True) * scales
    magnitudes = np.linalg.norm(matrix, axis=1, keepdims=True)
    return np.divide(matrix, magnitudes, out=np.zeros_like(matrix), where=magnitudes > 1e-9), columns


def _rank(singular):
    return int(np.count_nonzero(singular > 1e-7 * max(1.0, singular[0]))) if len(singular) else 0


def definition(shapes, dims=(), relations=(), *, broken_projections=()):
    """Find free variables and fully constrained geometry from the independent equations."""
    shapes = list(shapes)
    graph, issues = prepare(shapes, broken_projections)
    defined, free, uncounted = set(), 0, 0
    for index, shape in enumerate(shapes):
        if geometry_locked(shape):
            defined.add(index)
        elif shape['type'] in ('polygon', 'spline'):
            free += 2 * len(shape['points'])
        elif shape['type'] in _FIELDS:
            free += len(_fields(shape))
        else:
            uncounted += 1
    rules = _active_equations(shapes, dims, relations, graph, issues, broken_projections)
    for indices, equations in _groups(rules, None):
        matrix, columns = _analysis_matrix(shapes, indices, equations)
        if matrix.shape[1]:
            _, singular, axes = np.linalg.svd(matrix, full_matrices=False)
            rank = _rank(singular)
            free -= rank
            fixed_columns = np.sum(axes[:rank] ** 2, axis=0) >= 1 - 1e-9
            defined.update(index for index, span in columns.items() if span.start < span.stop and fixed_columns[span].all())
    return SketchDefinition(free, frozenset(defined), uncounted)


def dimension_is_independent(shapes, dims, relations, dimension, *, broken_projections=()):
    """Check a proposed dimension against the current sketch, in its connected constraint group."""
    shapes = list(shapes)
    graph, issues = prepare(shapes, broken_projections)
    extra = next(_equations(shapes, (dimension,), ()))
    blocked = set(issues) | missing_projections(shapes, broken_projections)
    if not blocked.isdisjoint(extra[0]):
        return False
    rules = _active_equations(shapes, dims, relations, graph, issues, broken_projections)
    rules.extend(graph.equations((extra,), issues) if graph else (extra,))
    indices, equations = next(_groups(rules, extra[0]))
    matrix, _ = _analysis_matrix(shapes, indices, equations)
    previous = matrix[:-len(extra[1](shapes))]
    return _rank(np.linalg.svd(matrix, compute_uv=False)) > _rank(np.linalg.svd(previous, compute_uv=False))


def _project(work, indices, equations, locked, preferred, held):
    error, row_ranges = _residuals(work, equations)
    if np.max(abs(error)) <= TOLERANCE and all(_valid(work[index]) for index in indices):
        return

    bindings, columns, scales = _variables(work, indices, locked, preferred, held)
    if not bindings or not np.all(np.isfinite(error)):
        raise ConstraintError(CONFLICT)
    values = _values(bindings)

    def write(vector):
        for (container, key), value in zip(bindings, vector):
            container[key] = float(value)

    write(values)
    for _ in range(20):
        jacobian = _jacobian(work, equations, error, row_ranges, bindings, columns, values)
        delta = scales * np.linalg.lstsq(jacobian * scales, -error, rcond=1e-8)[0]
        if not np.all(np.isfinite(delta)):
            break
        score = float(error @ error)
        for attempt in range(12):
            trial = values + delta * (0.5 ** attempt)
            write(trial)
            if not all(_valid(work[index]) for index in indices):
                continue
            try:
                after = np.concatenate([equation(work) for _, equation in equations])
            except DerivationError:
                continue
            if np.max(abs(after)) <= TOLERANCE:
                return
            if float(after @ after) < score:
                values, error = trial, after
                break
        else:
            break
    raise ConstraintError(CONFLICT)


def solve(shapes, dims=(), relations=(), *, changed=None, locked=(), preferred=(), held=None,
          broken_projections=(), allow_broken=(), derivation_issues=None):
    """Project an edit onto its connected equations. Return new shapes or raise, without mutating the inputs."""
    work = list(shapes)

    def check(issues):
        keyed = {link_key(work, index): error for index, error in issues.items()}
        new = next((error for key, error in keyed.items() if allow_broken is not None and key not in allow_broken), None)
        if new:
            raise ConstraintError(f'草图关联失效：{new}')
        return keyed

    try:
        graph, issues = prepare(work, broken_projections)
        pending = set(issues) if CHAIN_GAP in issues.values() else set()
        if not pending:
            check(issues)
        affected = None if changed is None else set(changed)
        locked, preferred = set(locked), set(preferred)
        while True:
            equations = _active_equations(work, dims, relations, graph, issues, broken_projections)
            for indices, rules in _groups(equations, affected):
                _project(work, indices, rules, locked, preferred, held or {})
            if not graph or not equations:
                break
            issues = graph.refresh(work)
            restored = pending.difference(issues)
            if not restored:
                break
            pending.difference_update(restored)
            if affected is not None:
                affected.update(restored)
        final = check(issues)
        if derivation_issues is not None:
            derivation_issues.clear()
            derivation_issues.update(final)
    except ConstraintError:
        raise
    except DerivationError as error:
        raise ConstraintError(f'草图关联失效：{error}') from None
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, OverflowError, np.linalg.LinAlgError) as error:
        raise ConstraintError(LOST_REFERENCE) from error
    return work
