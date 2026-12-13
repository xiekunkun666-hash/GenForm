"""三维草图的点列、工作平面和草稿历史，不依赖视图或内核。"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from .. import planes
from ..features import parse_points


WORK_PLANES = {'XY': 2, 'YZ': 0, 'XZ': 1}
SELECTED_PLANE = '@selected'
ORIGIN = (0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Path:
    points: tuple = ()
    kind: str = 'line'
    closed: bool = False

    def params(self):
        return {'points': [list(point) for point in self.points], 'kind': self.kind, 'closed': self.closed}

    @property
    def tolerance(self):
        return 1e-6 if self.kind == 'spline' else 1e-9

    def problem(self):
        if not all(math.isfinite(value) for point in self.points for value in point):
            return '请每行输入一组有效的 X, Y, Z 坐标，也可以用分号分隔各组'
        if len(self.points) < (3 if self.closed else 2):
            return '3D 草图至少要 2 个点（闭合的要 3 个）'
        following = self.points[1:] + (self.points[:1] if self.closed else ())
        if any(math.dist(start, end) < self.tolerance for start, end in zip(self.points, following)):
            return '相邻的两个点重合了'
        return ''


class SpatialSketch:
    def __init__(self, params=None, *, feature='', plane='XY', reference=None):
        params = params or {}
        self.feature = feature
        self.path = self.initial = Path(tuple(tuple(row) for row in parse_points(params.get('points'), 3)),
                                        params.get('kind', 'line'), bool(params.get('closed')))
        self.reference = reference
        self.plane = SELECTED_PLANE if reference is not None else plane if plane in WORK_PLANES else 'XY'
        self.picking_plane = False
        self.selected = None
        self.history, self.redo = [], []
        self.bad_text = None
        self.samples = self.request = None
        self.sample_error = ''
        self.confirming = False

    @property
    def coordinates(self):
        if self.bad_text is not None:
            return self.bad_text
        return '\n'.join(', '.join(str(float(value)).removesuffix('.0') for value in point) for point in self.path.points)

    @property
    def coordinate_error(self):
        return '请每行输入一组有效的 X, Y, Z 坐标，也可以用分号分隔各组' if self.bad_text is not None else ''

    def set_coordinates(self, text):
        try:
            rows = parse_points(text, 3)
            if not all(math.isfinite(value) for row in rows for value in row):
                raise ValueError()
        except (TypeError, ValueError):
            self.bad_text = text
            self.confirming = False
            return False
        self.bad_text = None
        changed = self.change(replace(self.path, points=tuple(map(tuple, rows))))
        if changed:
            self.selected = None
        return changed

    def change(self, path):
        if path == self.path:
            return False
        self.history.append(self.path)
        del self.history[:-100]
        self.redo.clear()
        self._restore(path)
        return True

    def _restore(self, path):
        self.path = path
        self.samples = None
        self.sample_error = ''
        self.confirming = False

    def step(self, forward):
        if not forward and self.bad_text is not None:
            self.bad_text = None
            return False
        source, target = (self.redo, self.history) if forward else (self.history, self.redo)
        if not source:
            return False
        target.append(self.path)
        self._restore(source.pop())
        self.bad_text = self.selected = None
        return True

    def anchor(self, index=None):
        points = self.path.points
        if points:
            return points[-1] if index is None else points[index]
        return planes.frame(self.support)[0] if self.plane == SELECTED_PLANE else ORIGIN

    @property
    def support(self):
        return self.reference if self.plane == SELECTED_PLANE else self.plane

    def on_plane(self, origin, direction, *, index=None, align=False):
        anchor = np.asarray(self.anchor(index), dtype=float)
        _, across, up, normal = planes.frame(self.support)
        slope = float(direction @ normal)
        if abs(slope) < 0.035:
            return None
        reach = float((anchor - origin) @ normal) / slope
        if reach <= 0 or not math.isfinite(reach):
            return None
        delta = origin + direction * reach - anchor
        across_mm, up_mm = round(float(delta @ across), 6), round(float(delta @ up), 6)
        if align:
            if abs(across_mm) >= abs(up_mm):
                up_mm = 0.0
            else:
                across_mm = 0.0
        return tuple((anchor + across * across_mm + up * up_mm).tolist())

    def put(self, point, index=None):
        if self.bad_text is not None:
            return False
        points = list(self.path.points)
        if index is None:
            index = len(points)
            points.append(point)
        else:
            points[index] = point
        neighbors = (index - 1, index + 1)
        if self.path.closed and len(points) >= 3:
            neighbors = tuple(other % len(points) for other in neighbors)
        if any(math.dist(point, points[other]) < self.path.tolerance for other in neighbors if 0 <= other < len(points)):
            return False
        self.selected = index
        return self.change(replace(self.path, points=tuple(points)))

    def delete_selected(self):
        if self.selected is None or self.bad_text is not None:
            return False
        index, self.selected = self.selected, None
        points = self.path.points
        return self.change(replace(self.path, points=points[:index] + points[index + 1:]))
