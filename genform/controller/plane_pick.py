"""为已有草图重选实体面：看草图之前的模型，确认后才改特征。"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import Property, Slot

from .. import planes
from .signals import sketchChanged


PICK_SKETCH_FACE = '@pick-face'


class PlanePickMixin:
    @Property('QVariantMap', notify=sketchChanged)
    def planePickState(self):
        pick = self._plane_pick
        return {'active': pick is not None, 'canApply': bool(pick and pick['choice'] and not pick['checking'])}

    def _plane_pick_hint(self):
        pick = self._plane_pick
        if pick['model'] is None:
            return '正在加载草图之前的模型…'
        if pick['checking']:
            return '正在检查换面后的草图和特征…'
        if pick['choice'] is None:
            return '点选草图之前的一张平面，回车确认，Esc 取消'
        if pick['choice']['face_ref'] is None:
            return '这张面将用作固定平面。回车确认，Esc 取消'
        return '已选关联面。回车确认，Esc 取消'

    def _begin_plane_reselect(self, identifier):
        if self.viewport is None or self._kind != 'part':
            return
        self._drop_context()
        self.viewport.cancel_zoom()
        pick = {'id': identifier, 'revision': self.session.document.revision, 'model': None, 'choice': None,
                'face': None, 'checking': False}
        self._plane_pick = pick
        self.sketchChanged.emit()

        def ready(model, error):
            if not self._plane_pick_current(pick):
                return
            if error or not model or not model.get('has_body'):
                self._stop_plane_reselect()
                self.notice.emit(error or '这个草图之前还没有可选的实体面')
                return
            pick['model'] = model
            self.viewport.pick_faces_only = True
            self._apply_view(rebuild=False)
            self.viewport.set_selection({})
            self.viewport.set_model(dict(model, sketches={}))
            self.sketchChanged.emit()

        self.session.query('sketch_plane_faces', {'id': identifier}, ready)

    def _plane_pick_current(self, pick):
        return self._plane_pick is pick and pick['revision'] == self.session.document.revision

    def _choose_plane_face(self, kind, identifier):
        pick = self._plane_pick
        if pick['model'] is None or pick['checking'] or kind != 'face':
            return
        face = next((item for item in pick['model']['faces'] if item['id'] == identifier), None)
        if face is None or face.get('normal') is None:
            self.notice.emit('这个面不是平的：草图只能画在平面上')
            return
        support = face.get('sketch_support')
        if support is not None:
            choice = {'face_ref': support['ref'], 'offset': 0.0}
        else:
            normal = np.asarray(face['normal'], dtype=float)
            normal /= np.linalg.norm(normal)
            helper = (0.0, 0.0, 1.0) if abs(normal[2]) < 0.9 else (0.0, 1.0, 0.0)
            across = np.cross(helper, normal)
            across /= np.linalg.norm(across)
            origin = normal * (np.asarray(face['center']) @ normal)
            frame = (origin, across, np.cross(normal, across), normal)
            choice = {'plane': planes.frame_data(frame), 'face_ref': None, 'offset': 0.0}
        pick.update(choice=choice, face=identifier)
        self.viewport.set_selection({'faces': [identifier]})
        self.sketchChanged.emit()

    @Slot()
    def acceptSketchPlane(self):
        pick = self._plane_pick
        if pick is None or pick['choice'] is None or pick['checking']:
            return
        if not self._plane_pick_current(pick):
            self._stop_plane_reselect()
            return
        args = {'id': pick['id'], 'params': pick['choice']}
        current = self.session.document.find(pick['id'])['params']
        if all(current.get(key, 0.0 if key == 'offset' else None) == value for key, value in pick['choice'].items()):
            self._stop_plane_reselect()
            return
        pick['checking'] = True
        self.sketchChanged.emit()

        def checked(result, error):
            if not self._plane_pick_current(pick):
                return
            pick['checking'] = False
            errors = result.get('errors', []) if result else []
            if error or errors or result is None:
                self.notice.emit(error or '；'.join(errors) or '换面后算不出模型，请重选')
                self.sketchChanged.emit()
                return
            self._stop_plane_reselect()
            self._run('edit_feature', args)

        self.session.preview('edit_feature', args, checked, validate_only=True)

    @Slot()
    def cancelSketchPlane(self):
        self._stop_plane_reselect()

    def _stop_plane_reselect(self):
        pick = self._plane_pick
        if pick is None:
            return
        self._plane_pick = None
        if pick['model'] is not None and self.viewport is not None:
            self.viewport.pick_faces_only = False
            self._apply_view(rebuild=False)
            self.viewport.set_selection(self.session.selection)
            self.viewport.set_model(self.session.model)
        self.sketchChanged.emit()
