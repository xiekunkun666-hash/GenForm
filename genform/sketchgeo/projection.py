"""Geometry keys and metadata for projected sketch entities."""
from __future__ import annotations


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
    if kind == 'spline':
        points = tuple(rounded(point) for point in shape['points'])
        return kind, bool(shape.get('closed')), min(points, points[::-1])
    return None


def reverse_line(shape):
    return dict(shape, x1=shape['x2'], y1=shape['y2'], x2=shape['x1'], y2=shape['y1'])


def reverse_reference(reference):
    edge, start, end = reference.split('/')
    return '/'.join((edge, end, start))


def geometry_linked(shape):
    return bool(shape.get('projection_ref') or 'derived' in shape)


def geometry_locked(shape):
    return bool(shape.get('fixed') or geometry_linked(shape))


def detached_copy(shape):
    return {key: value for key, value in shape.items() if key not in ('entity_id', 'projection_ref', 'derived')}
