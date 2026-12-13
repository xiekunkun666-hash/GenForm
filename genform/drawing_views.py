"""工程图派生视图的存档与投影参数，界面和内核共用。"""
from __future__ import annotations

import math
import re

PARENTS = ('front', 'top', 'left', 'right', 'bottom', 'back')
KINDS = {'section': '剖视图', 'detail': '局部放大图'}
OFFSET_TOOL = 'offset_section'
VIEW_TOOLS = (*KINDS, OFFSET_TOOL)
MAX_SECTION_POINTS = 32
VIEW_SCALES = (100, 50, 20, 10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005, 0.002, 0.001)
TOL = 1e-7


def finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError
    return value


def point(value):
    across, up = value
    coords = [finite(across), finite(up)]
    if max(map(abs, coords)) > 1e12:
        raise ValueError
    return coords


def offset_direction(first, second):
    across, up = (end - start for start, end in zip(first, second))
    length = math.hypot(across, up)
    if length <= TOL:
        raise ValueError
    return across / length, up / length


def offset_path(items):
    if not isinstance(items, (tuple, list)) or not 4 <= len(items) <= MAX_SECTION_POINTS or len(items) % 2:
        raise ValueError
    path = [point(item) for item in items]
    along, up = offset_direction(*path[:2])
    for index, (first, second) in enumerate(zip(path, path[1:])):
        dx, dy = (end - start for start, end in zip(first, second))
        advance, jog = dx * along + dy * up, dx * up - dy * along
        tolerance = max(TOL, math.hypot(dx, dy) * 1e-9)
        if index % 2:
            valid = abs(advance) <= tolerance and abs(jog) > TOL
        else:
            valid = advance > TOL and abs(jog) <= tolerance
        if not valid:
            raise ValueError
    return path


def clip_segment(first, last, center, radius):
    dx, dy = (end - start for start, end in zip(first, last))
    ux, uy = (start - origin for start, origin in zip(first, center))
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-24:
        return None
    reach_sq = radius * radius - (dx * uy - dy * ux) ** 2 / length_sq
    if reach_sq <= 0:
        return None
    foot = -(ux * dx + uy * dy) / length_sq
    half = math.sqrt(reach_sq / length_sq)
    start, end = max(0.0, foot - half), min(1.0, foot + half)
    if end - start <= 1e-12:
        return None
    return (tuple(first) if start == 0 else (first[0] + start * dx, first[1] + start * dy),
            tuple(last) if end == 1 else (first[0] + end * dx, first[1] + end * dy))


def normalize(items, *, unique_labels=True):
    """检查持久 ID、父视图、比例和可用的剖切线 / 圆。"""
    result, labels = {}, set()
    try:
        for identifier, spec in items.items():
            kind, parent, label = spec['kind'], spec['parent'], spec['label']
            scale = finite(spec['scale'])
            if (not re.fullmatch(r'(section|detail)-[a-z0-9-]{1,48}', identifier)
                    or kind not in KINDS or parent not in PARENTS or not re.fullmatch('[A-Z]{1,4}', label)
                    or (unique_labels and label in labels) or not 0 <= scale <= 100 or (kind == 'detail' and scale == 0)):
                raise ValueError
            fixed = dict(kind=kind, parent=parent, label=label, scale=scale, center=point(spec['center']))
            if kind == 'section':
                if not isinstance(spec['flip'], bool):
                    raise ValueError
                fixed['flip'] = spec['flip']
                if 'path' in spec:
                    fixed['path'] = offset_path(spec['path'])
                else:
                    first, last = point(spec['a']), point(spec['b'])
                    if math.dist(first, last) <= TOL:
                        raise ValueError
                    fixed.update(a=first, b=last)
            else:
                radius = finite(spec['radius'])
                if not TOL < radius <= 1e12:
                    raise ValueError
                fixed.update(crop=point(spec['crop']), radius=radius)
            labels.add(label)
            result[identifier] = fixed
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as error:
        raise ValueError('工程图的派生视图数据不完整') from error
    return result


def next_label(used):
    used = set(used)
    for index in range(1, len(used) + 2):
        label = ''
        while index:
            index, digit = divmod(index - 1, 26)
            label = chr(65 + digit) + label
        if label not in used:
            return label


def caption(spec):
    label = spec['label']
    return f'{label}-{label}' if spec['kind'] == 'section' else label
