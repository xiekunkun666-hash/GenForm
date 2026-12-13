"""Geometry keys and metadata for projected sketch entities."""
from __future__ import annotations

from .base import is_closed, num, prims


REVERSIBLE_PROJECTIONS = frozenset(('line', 'spline'))


def projection_kind(shape):
    return shape['type'], is_closed(shape)


def geometry_key(shape):
    kind = shape['type']

    def rounded(values):
        return tuple(round(float(value), 6) for value in values)

    if kind == 'line':
        return kind, tuple(sorted(rounded((shape[f'x{end}'], shape[f'y{end}'])) for end in (1, 2)))
    if kind in ('circle', 'arc'):
        circle = rounded((shape['cx'], shape['cy'], shape['r']))
        return (kind, circle) if kind == 'circle' else (kind, circle, round(shape['a0'] % 360, 6) % 360,
                                                        round((shape['a1'] - shape['a0']) % 360, 6))
    if kind == 'ellipse':
        rx, ry = num(shape, 'rx'), num(shape, 'ry')
        angle = num(shape, 'angle', 0.0)
        oval = rounded((num(shape, 'cx', 0.0), num(shape, 'cy', 0.0), max(rx, ry), min(rx, ry)))
        turn = round((angle + (90 if ry > rx else 0)) % 180, 6) % 180 if oval[2] != oval[3] else 0
        if is_closed(shape):
            return kind, oval, turn
        start, end = num(shape, 'a0'), num(shape, 'a1')
        return kind, oval, turn, round((start + angle - turn) % 360, 6) % 360, round((end - start) % 360, 6)
    if kind == 'spline':
        spans = tuple(tuple(rounded(point) for point in prim[1:]) for prim in prims(shape))
        return kind, min(spans, tuple(span[::-1] for span in reversed(spans)))
    return None


def reverse_projection(shape):
    edge, start, end = shape['projection_ref'].split('/')
    flipped = dict(shape, projection_ref='/'.join((edge, end, start)))
    if shape['type'] == 'line':
        flipped.update(x1=shape['x2'], y1=shape['y2'], x2=shape['x1'], y2=shape['y1'])
    else:
        flipped['points'] = shape['points'][::-1]
        if 'bezier_degrees' in shape:
            flipped['bezier_degrees'] = shape['bezier_degrees'][::-1]
    return flipped


def geometry_linked(shape):
    return bool(shape.get('projection_ref') or 'derived' in shape)


def geometry_locked(shape):
    return bool(shape.get('fixed') or geometry_linked(shape))


def detached_copy(shape):
    return {key: value for key, value in shape.items() if key not in ('entity_id', 'projection_ref', 'derived')}
