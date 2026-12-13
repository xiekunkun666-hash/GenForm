"""贴面曲线落点与拖点。网格只用来识别可见面，UV 由内核计算。"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt

from ...i18n import tr
from .. import picking
from ..scene import color_of
from .spatial import POINT_REACH


class SurfaceCurveViewMixin:
    def set_surface_sketch(self, editor):
        self._surface_sketch = editor
        self._surface_grab = self._press = self._band = None
        self._sync_band()
        self.clear_hover()
        self._rebuild_geometry()
        self._set('planes', self._make_planes())
        if editor is not None:
            self.cancel_zoom()
            self.forceActiveFocus()
        self.refresh_surface_sketch()

    def _surface_draws(self, button, modifiers):
        return self._surface_sketch is not None and button == Qt.LeftButton and not modifiers & Qt.AltModifier

    def _surface_ray(self, x, y):
        if not self._display['body'] or not self._model.get('has_body') or self._data['analysis'] is not None:
            return -1, None
        origin, direction = self._camera.ray(x, y, self.width(), self.height())
        triangle, reach = picking.ray_boxed(origin, direction, self._model)
        if triangle < 0:
            return -1, None
        return int(self._model['tri_face'][triangle]), (origin.tolist(), direction.tolist(), float(reach))

    def _surface_near_point(self, x, y):
        editor, camera = self._surface_sketch, self._camera
        if not editor.world or editor.picking_face or editor.point_request is not None:
            return None
        screen, depth = camera.project(editor.world, self.width(), self.height())
        gaps = np.linalg.norm(screen - (x, y), axis=1)
        for index in np.argsort(gaps):
            if gaps[index] > POINT_REACH:
                break
            if depth[index] <= 0:
                continue
            face, ray = self._surface_ray(*screen[index])
            if face != editor.face:
                continue
            reach = ray[2] * float(np.dot(ray[1], camera.basis()[0]))
            pixel = camera.pixel_size(self.height()) * (depth[index] / camera.distance if camera.perspective else 1.0)
            if depth[index] <= reach + max(0.05, 1.5 * pixel):
                return int(index), screen[index] - (x, y)
        return None

    def _surface_press(self, x, y, modifiers):
        self._stop_glide()
        self._surface_grab = self._surface_near_point(x, y) if not modifiers & Qt.ControlModifier else None

    def _surface_release(self, x, y, dragged):
        grab, self._surface_grab = self._surface_grab, None
        if grab is not None and not dragged:
            self.surfaceClicked.emit(-1, None, grab[0])
        elif grab is not None or not dragged:
            index, delta = grab if grab is not None else (-1, (0.0, 0.0))
            face, ray = self._surface_ray(x + delta[0], y + delta[1])
            self.surfaceClicked.emit(face, ray, index)
        self._surface_hover_at(x, y)

    def _surface_hover_at(self, x, y, modifiers=Qt.NoModifier):
        if self._zoom is not None or self._hover_held or self._surface_sketch is None:
            return
        editor = self._surface_sketch
        grab = self._surface_grab
        offset = grab[1] if grab is not None else (0.0, 0.0)
        face, ray = self._surface_ray(x + offset[0], y + offset[1])
        cursor = None
        if editor.picking_face:
            hit = ('face', face) if ray is not None else None
            self.setCursor(Qt.PointingHandCursor if hit else Qt.ArrowCursor)
            text = self._describe(hit)
        else:
            hit = None
            near = grab if grab is not None else self._surface_near_point(x, y) if not modifiers & Qt.ControlModifier else None
            if ray is not None and face == editor.face and (near is None or grab is not None):
                cursor = tuple(np.asarray(ray[0]) + np.asarray(ray[1]) * ray[2])
            self.setCursor(Qt.SizeAllCursor if near is not None else Qt.CrossCursor if cursor is not None else Qt.ArrowCursor)
            text = tr('拖动样条点') if near is not None else tr('在所选面上落点') if cursor is not None else ''
        if self._hover != hit:
            self._hover = hit
            self._set('states', self._make_states())
        self._surface_cursor = cursor
        self.hoverChanged.emit(text)
        self.refresh_surface_sketch(keep_cursor=True)

    def refresh_surface_sketch(self, *, keep_cursor=False):
        if not keep_cursor:
            self._surface_cursor = None
            self.setCursor(Qt.ArrowCursor)
        self._set('drawing', self._make_drawing())
        self._redraw()

    def _surface_drawing(self):
        editor = self._surface_sketch
        lines = editor.preview['lines'] if editor.preview is not None else None
        ends = np.asarray(lines, dtype=np.float32).reshape(-1, 3) if lines is not None else np.empty((0, 3), dtype=np.float32)
        dark = self._gl_dark()
        marks = [(*point, *color_of('draw_chosen' if index == editor.selected else 'draw', dark), 1.0)
                 for index, point in enumerate(editor.world)]
        if self._surface_cursor is not None:
            marks.append((*self._surface_cursor, *color_of('draw_hover', dark), 1.0))
        return ends, np.full(len(ends), 3, dtype=np.float32), np.asarray(marks, dtype=np.float32).reshape(-1, 7)
