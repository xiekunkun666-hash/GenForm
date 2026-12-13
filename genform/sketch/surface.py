"""贴面曲线的参数、落点和撤销草稿。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import math

from ..features import parse_points


UV_ERROR = '请每行输入一组 U, V 坐标，两项都要在 0 到 1 之间'
POINT_LIMIT = 512


@dataclass(frozen=True)
class SurfacePath:
    faces: tuple = ()
    points: tuple = ()
    wrap: bool = True

    def params(self):
        return {'faces': list(self.faces), 'points': [list(point) for point in self.points], 'wrap': self.wrap}


class SurfaceSketch:
    def __init__(self, params, feature, revision):
        self.path = self.initial = SurfacePath(tuple(params.get('faces') or ()),
                                               tuple(map(tuple, parse_points(params.get('points'), 2))),
                                               bool(params.get('wrap', not feature)))
        self.feature, self.revision = feature, revision
        self.face = None
        self.picking_face = not self.path.faces
        self.preview = self.preview_request = self.point_request = None
        self.error = ''
        self.confirming = False
        self.selected = self.bad_text = None
        self.history, self.redo = [], []
        self.pending = deque()

    @property
    def coordinates(self):
        if self.bad_text is not None:
            return self.bad_text
        return '\n'.join(', '.join(str(value).removesuffix('.0') for value in row) for row in self.path.points)

    @property
    def world(self):
        return self.preview['points'] if self.preview is not None else ()

    def cancel_points(self):
        self.point_request = None
        self.pending.clear()

    def _restore(self, path):
        if path.faces != self.path.faces:
            self.face = None
        self.path = path
        self.preview = None
        self.error = ''
        self.confirming = False

    def change(self, **values):
        path = replace(self.path, **values)
        if path == self.path:
            return False
        self.history.append(self.path)
        del self.history[:-100]
        self.redo.clear()
        self._restore(path)
        return True

    def step(self, forward):
        self.cancel_points()
        if not forward and self.bad_text is not None:
            self.bad_text = None
            return False
        source, target = (self.redo, self.history) if forward else (self.history, self.redo)
        if not source:
            return False
        target.append(self.path)
        self._restore(source.pop())
        self.bad_text = self.selected = None
        self.picking_face = not self.path.faces
        return True

    def set_coordinates(self, text):
        self.cancel_points()
        try:
            rows = tuple(map(tuple, parse_points(text, 2)))
            if len(rows) > POINT_LIMIT or any(not 0 <= value <= 1 for row in rows for value in row):
                raise ValueError()
        except (ValueError, TypeError):
            self.bad_text = text
            self.confirming = False
            return False
        self.bad_text = None
        changed = self.change(points=rows)
        if changed:
            self.selected = None
        return changed

    def put(self, point, index):
        points = list(self.path.points)
        if not 0 <= index <= len(points) or (index == len(points) and len(points) >= POINT_LIMIT):
            return False
        points[index:index + 1] = [tuple(point)]
        if any(math.dist(points[index], points[neighbor]) < 1e-10 for neighbor in (index - 1, index + 1)
               if 0 <= neighbor < len(points)):
            return False
        self.selected = index
        return self.change(points=tuple(points))

    def delete_selected(self):
        if self.selected is None or self.bad_text is not None:
            return False
        self.cancel_points()
        index, self.selected = self.selected, None
        points = self.path.points
        return self.change(points=points[:index] + points[index + 1:])
