"""三维草图的视图交互：画点、拖点、捕捉和绘制平面提示。"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt

from ... import planes
from ...i18n import tr
from ...sketch.spatial import ORIGIN
from .. import picking
from ..scene import color_of
from .common import CLICK_SLOP


POINT_REACH = 9.0


class SpatialSketchViewMixin:
    def set_spatial_sketch(self, editor):
        self._spatial = editor
        self._spatial_grab = self._press = None
        self._band = None
        self._sync_band()
        self._spatial_vertices = None
        self.clear_hover()
        self._rebuild_geometry()
        self._set('states', self._make_states())
        self._set('planes', self._make_planes())
        if editor is not None:
            self.cancel_zoom()
            self.forceActiveFocus()
        self.refresh_spatial()

    def refresh_spatial(self, *, keep_cursor=False):
        if not keep_cursor:
            self._clear_spatial_cursor()
        self._set('drawing', self._make_drawing())
        self._redraw()

    def cancel_spatial_drag(self):
        if self._spatial_grab is not None:
            self._spatial_grab = self._press = None

    def _clear_spatial_cursor(self):
        had_cursor = self._spatial_cursor is not None or self._spatial_hot is not None
        self._spatial_cursor = self._spatial_hot = None
        if self._zoom is None and self._sketch is None:
            self.setCursor(Qt.CrossCursor if self._spatial is not None else Qt.ArrowCursor)
        if self._spatial is not None:
            self.hoverChanged.emit('')
        return had_cursor

    def _spatial_draws(self, button, modifiers):
        return self._spatial is not None and button == Qt.LeftButton and not modifiers & Qt.AltModifier

    def _spatial_point_at(self, x, y):
        points = self._spatial.path.points
        if not points:
            return None
        screen, depth = self._camera.project(points, self.width(), self.height())
        gaps = np.where(depth > 0, np.linalg.norm(screen - (x, y), axis=1), np.inf)
        nearest = int(np.lexsort((depth, gaps))[0])
        if gaps[nearest] <= POINT_REACH:
            return nearest, screen[nearest]
        return None

    def _spatial_snap(self, x, y):
        camera, width, height = self._camera, self.width(), self.height()
        if self._display['body'] and self._model.get('has_body'):
            if self._spatial_vertices is None or self._spatial_vertices[0] is not self._model:
                corners = np.asarray(self._model.get('vertices', ()), dtype=float).reshape(-1, 3)
                if self._hidden_faces and len(corners):
                    segments = self._model['segments']
                    owners = self._model['segment_edge']
                    starts = np.r_[True, owners[1:] != owners[:-1]] if len(owners) else []
                    ends = np.r_[owners[1:] != owners[:-1], True] if len(owners) else []
                    visible = {tuple(row) for row in np.round(np.concatenate((segments[starts, 0], segments[ends, 1])).astype(float), 6)}
                    corners = corners[[tuple(row) in visible for row in np.round(corners, 6)]]
                self._spatial_vertices = self._model, corners
            corners = self._spatial_vertices[1]
            if len(corners):
                screen, depths = picking.project_vertices(camera, width, height, corners)
                gaps = np.hypot(*(screen - (x, y)).T)
                nearby = np.flatnonzero((depths > 0) & (gaps <= POINT_REACH))
                for index in nearby[np.lexsort((depths[nearby], gaps[nearby]))]:
                    if self._display['style'] not in ('wire', 'hlv'):
                        origin, direction = camera.ray(*screen[index], width, height)
                        _, distance = picking.ray_boxed(origin, direction, self._model)
                        depth = distance * float(direction @ camera.basis()[0])
                        pixel = camera.pixel_size(height) * (depths[index] / camera.distance if camera.perspective else 1.0)
                        if depths[index] > depth + max(1e-4, pixel * 0.35):
                            continue
                    return tuple(corners[index]), '实体顶点'
        if self._display['origin']:
            screen, depth = camera.project([ORIGIN], width, height)
            if depth[0] > 0 and np.linalg.norm(screen[0] - (x, y)) <= POINT_REACH:
                return ORIGIN, '原点'
        return None

    def _spatial_candidate(self, x, y, modifiers, index=None):
        if not modifiers & (Qt.ControlModifier | Qt.ShiftModifier) and (snap := self._spatial_snap(x, y)) is not None:
            return snap
        ray = self._camera.ray(x, y, self.width(), self.height())
        point = self._spatial.on_plane(*ray, index=index, align=bool(modifiers & Qt.ShiftModifier))
        return point, ''

    def _spatial_face_at(self, x, y):
        if not self._display['body']:
            return None
        return picking.pick_depth(self._camera, x, y, self.width(), self.height(), self._model, faces_only=True)[0]

    def _spatial_press(self, x, y, modifiers):
        if self._spatial.confirming:
            self._press = None
            return
        self._stop_glide()
        found = None if self._spatial.picking_plane or modifiers & Qt.ControlModifier else self._spatial_point_at(x, y)
        self._spatial_grab = (found[0], found[1] - (x, y)) if found is not None else None
        self._spatial_hover_at(x, y, modifiers)

    def _spatial_move(self, x, y, modifiers):
        if abs(x - self._press[1]) + abs(y - self._press[2]) > CLICK_SLOP:
            self._press[5] = True
        self._spatial_hover_at(x, y, modifiers)

    def _spatial_release(self, x, y, modifiers, dragged):
        grab, self._spatial_grab = self._spatial_grab, None
        editor = self._spatial
        if editor.picking_plane:
            if not dragged:
                hit = self._spatial_face_at(x, y)
                self.spatialPlanePicked.emit(hit[1] if hit else -1)
            return
        changed = False
        if grab is not None and not dragged:
            editor.selected = grab[0]
        elif grab is not None or not dragged:
            index, offset = grab if grab is not None else (None, ORIGIN[:2])
            candidate, _ = self._spatial_candidate(x + offset[0], y + offset[1], modifiers, index)
            if candidate is not None:
                changed = editor.put(candidate, index)
        if changed:
            self.spatialEdited.emit()
        self._spatial_hover_at(x, y, modifiers)

    def _spatial_hover_at(self, x, y, modifiers):
        if self._zoom is not None or self._hover_held or self._data['analysis'] is not None:
            return
        if self._spatial.picking_plane:
            hit = self._spatial_face_at(x, y)
            if hit != self._hover:
                self._hover = hit
                self._set('states', self._make_states())
                self._redraw()
            self.setCursor(Qt.PointingHandCursor if hit else Qt.CrossCursor)
            self.hoverChanged.emit(self._describe(hit))
            return
        grab = self._spatial_grab
        offset = grab[1] if grab is not None else ORIGIN[:2]
        hot = self._spatial_point_at(x, y) if grab is None and not modifiers & Qt.ControlModifier else None
        self._spatial_hot = grab[0] if grab is not None else hot[0] if hot is not None else None
        if hot is not None:
            point, snap = self._spatial.path.points[hot[0]], '草图点'
        else:
            point, snap = self._spatial_candidate(x + offset[0], y + offset[1], modifiers, grab[0] if grab is not None else None)
        self._spatial_cursor = point
        self.setCursor(Qt.SizeAllCursor if self._spatial_hot is not None else Qt.CrossCursor)
        if point is None:
            text = tr('这个角度不好落点：转一下视角，或按 Tab 换绘制平面')
        else:
            text = self._spatial_coordinates(point) + (f'　{tr(snap)}' if snap else '')
        self.hoverChanged.emit(text)
        self.refresh_spatial(keep_cursor=True)

    @staticmethod
    def _spatial_coordinates(point):
        return '   '.join(f'{axis} {value:.5g}' for axis, value in zip('XYZ', point))

    def _spatial_drawing(self):
        editor, cursor = self._spatial, self._spatial_cursor
        path, grab = editor.path, self._spatial_grab
        points = list(path.points)
        moving = grab is not None and self._press is not None and self._press[5] and cursor is not None
        if moving:
            points[grab[0]] = cursor

        ends, states, marks = [], [], []

        def line(start, end, state):
            ends.extend((start, end))
            states.extend((state, state))

        origin = np.asarray(editor.anchor(grab[0] if grab is not None else None), dtype=float)
        _, across, up, _ = planes.frame(editor.support)
        half = self._camera.pixel_size(self.height()) * 24
        if self._camera.perspective:
            depth = float((origin - self._camera.eye()) @ self._camera.basis()[0])
            half *= min(max(depth / self._camera.distance, 0.02), 10.0)
        quad = [origin + half * (aa * across + bb * up) for aa, bb in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        for start, end in zip(quad, quad[1:] + quad[:1]):
            line(start, end, 5.0)
        for axis in (across, up):
            line(origin - half * axis, origin + half * axis, 5.0)
        adding = cursor is not None and grab is None and self._spatial_hot is None
        if editor.samples is not None and not moving:
            for start, end in editor.samples:
                line(start, end, 0.0)
        else:
            for start, end in zip(points, points[1:]):
                line(start, end, 0.0)
            if path.closed and len(points) >= 3 and not adding:
                line(points[-1], points[0], 0.0)
        if adding and points:
            line(points[-1], cursor, 3.0)
            if path.closed and len(points) >= 2:
                line(cursor, points[0], 3.0)
        dark = self._gl_dark()
        for index, point in enumerate(points):
            name = 'draw_chosen' if index == editor.selected else 'draw_hover' if index == self._spatial_hot else 'draw'
            marks.append((*point, *color_of(name, dark), 1.0))
        if adding:
            marks.append((*cursor, *color_of('draw_hover', dark), 1.0))
        return (np.asarray(ends, dtype=np.float32).reshape(-1, 3), np.asarray(states, dtype=np.float32),
                np.asarray(marks, dtype=np.float32).reshape(-1, 7))
