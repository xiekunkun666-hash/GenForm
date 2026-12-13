"""曲面样条工具：选面、鼠标落点、UV 和实时预览。"""
from __future__ import annotations

from PySide6.QtCore import Property, Slot

from .. import forms
from ..document import DocumentError
from ..i18n import tr
from ..sketch.surface import POINT_LIMIT, UV_ERROR, SurfacePath, SurfaceSketch
from .signals import changed


class SurfaceCurveMixin:
    @Property('QVariantMap', notify=changed)
    def surfaceSketch(self):
        editor = self._surface_sketch
        if editor is None:
            return {'active': False, 'confirming': False}
        waiting = self._form.get('input_wait')
        error = self._form.get('input_error') or (UV_ERROR if editor.bad_text is not None else editor.error)
        return {'active': True, 'pickingFace': editor.picking_face, 'hasFace': editor.face is not None,
                'coordinates': editor.coordinates, 'count': len(editor.path.points), 'confirming': editor.confirming,
                'loading': bool(waiting), 'locating': editor.point_request is not None, 'error': tr(error or '')}

    def _open_surface_sketch(self, feature=None):
        if self._kind != 'part':
            return
        if self.session.busy or self.session.document.revision != self.session.model_revision:
            self.notice.emit('模型正在重算，请稍后再试')
            return
        if not feature and not self.session.model.get('has_body'):
            self.notice.emit('还没有实体，无法在面上画样条')
            return
        editor = SurfaceSketch(feature['params'] if feature else {}, feature['id'] if feature else '',
                               self.session.document.revision)
        if feature:
            self._form = forms.feature_form(feature, self.session)
        else:
            chosen = self.session.selection.get('faces', ())
            if len(chosen) == 1:
                ref = self._surface_reference(chosen[0])
                if ref is not None:
                    editor.path = editor.initial = SurfacePath((ref,))
                    editor.face, editor.picking_face = chosen[0], False
            self._form = forms.new_form('curve_surface', self.session)
        self._surface_sketch = editor
        self._tab = 'sketch'
        self._drop_context()
        self._form.update(accept='完成曲线', cancel='放弃')
        self._form['fields'] = [field for field in self._form['fields'] if field['key'] in ('wrap', 'points')]
        next(field for field in self._form['fields'] if field['key'] == 'points').update(type='surface_points', value='')
        if self.viewport is not None:
            self.viewport.set_surface_sketch(editor)
        self._sync_feature_input()
        self.formChanged.emit()
        self._refresh_feature_picker()
        self.sketchChanged.emit()

    def _reset_surface_sketch(self):
        if self._surface_sketch is not None:
            self._surface_sketch = None
            if self.viewport is not None:
                self.viewport.set_surface_sketch(None)
                self.viewport.set_selection(self.session.selection)
            self._on_hover('')
            self.changed.emit()

    def _surface_reference(self, identifier):
        face = next((face for face in self._feature_pick_model().get('faces', ()) if face['id'] == identifier), None)
        if face is None:
            return None
        return {'point': list(face['center']), 'area': face['area'], 'type': face['type'],
                'owner': face.get('feature'), 'index': identifier}

    @Slot()
    def toggleSurfaceFace(self):
        editor = self._surface_sketch
        if editor is None or self._form.get('input_wait') or self._form.get('input_error'):
            return
        if editor.picking_face and editor.face is None:
            return
        self._pick_surface_face(not editor.picking_face)

    def _pick_surface_face(self, picking):
        editor = self._surface_sketch
        editor.cancel_points()
        editor.confirming = False
        editor.picking_face = picking
        if self.viewport is not None:
            self.viewport.forceActiveFocus()
        self._sync_surface_sketch()

    def _surface_clicked(self, face, ray, index):
        editor = self._surface_sketch
        if editor is None or editor.confirming or self._form.get('input_wait') or self._form.get('input_error'):
            return
        if editor.picking_face:
            if (ref := self._surface_reference(face)) is None:
                self.notice.emit('请先选一张曲线所在的面')
                return
            editor.change(faces=(ref,))
            editor.face, editor.picking_face, editor.selected = face, False, None
            self._sync_surface_sketch(preview=True)
            return
        if ray is None and 0 <= index < len(editor.path.points):
            editor.selected = index
            self._sync_surface_sketch()
            return
        if face != editor.face or ray is None:
            self.notice.emit('光标没有落在所选面上')
            return
        if editor.bad_text is not None:
            self.notice.emit(UV_ERROR)
            return
        if index < 0 and len(editor.path.points) + len(editor.pending) >= POINT_LIMIT:
            self.notice.emit('面上的样条最多支持 512 个点')
            return
        if index >= 0 and editor.point_request is not None:
            return
        editor.pending.append((ray, index))
        self._resolve_surface_point()

    def _resolve_surface_point(self):
        editor = self._surface_sketch
        if editor.point_request is not None or not editor.pending:
            return
        ray, index = editor.pending.popleft()
        request = editor.point_request = object()

        def ready(point, error):
            if self._surface_sketch is not editor or editor.point_request is not request:
                return
            editor.point_request = None
            if error or point is None:
                self.notice.emit(error or '光标没有落在所选面上')
            else:
                editor.put(point, len(editor.path.points) if index < 0 else index)
            if editor.pending:
                self._resolve_surface_point()
            else:
                self._sync_surface_sketch(preview=True)

        self.changed.emit()
        self.session.query('surface_curve_point', {'id': editor.feature, 'params': editor.path.params(), 'ray': ray}, ready)

    def _set_surface_field(self, key, value):
        editor = self._surface_sketch
        if key == 'points':
            if value == editor.coordinates:
                return
            editor.set_coordinates(value)
        elif key == 'wrap':
            editor.change(wrap=bool(value))
        else:
            return
        self._sync_surface_sketch(preview=True)

    def _step_surface_sketch(self, forward):
        if self.viewport is not None:
            self.viewport.forceActiveFocus()
        self._surface_sketch.step(forward)
        self._sync_surface_sketch(preview=True)

    def _sync_surface_sketch(self, *, preview=False):
        form, editor = self._form, self._surface_sketch
        wrap = next(field for field in form['fields'] if field['key'] == 'wrap')
        if wrap['value'] != editor.path.wrap:
            wrap['value'] = editor.path.wrap
            self.formChanged.emit()
        if self.viewport is not None:
            self._show_feature_pick()
            self.viewport.refresh_surface_sketch()
        self.changed.emit()
        if preview:
            self._preview_timer.start()

    def _run_surface_preview(self):
        form, editor = self._form, self._surface_sketch
        if (form.get('input_wait') or form.get('input_error') or not editor.path.faces or editor.point_request is not None
                or editor.preview_request is not None or editor.preview is not None):
            return
        path = editor.path
        request = editor.preview_request = object()

        def ready(result, error):
            if self._surface_sketch is not editor or editor.preview_request is not request:
                return
            editor.preview_request = None
            if path is not editor.path:
                self._preview_timer.start()
                return
            editor.preview = result
            editor.error = error or (result or {}).get('error') or ''
            editor.face = result['face'] if result is not None else None
            if editor.face is None:
                editor.picking_face = True
            confirming, editor.confirming = editor.confirming, False
            if confirming and not editor.error and editor.bad_text is None and result is not None and result['lines'] is not None:
                self._finish_surface_sketch()
                return
            self._sync_surface_sketch()

        self.session.query('surface_curve_preview', {'id': editor.feature, 'params': path.params()}, ready)

    def _run_surface_offset_preview(self):
        form = self._form
        if form is None or form['kind'] != 'curve_surface_offset' or self.viewport is None:
            return
        try:
            name, args = forms.to_command(form, self.session, model=self._feature_pick_model(),
                                          selection=self._feature_pick_selection())
        except (DocumentError, KeyError, ValueError, TypeError):
            self._clear_preview()
            return
        params = args['params'] if name == 'edit_feature' else args
        if not params.get('path'):
            self._clear_preview()
            return
        self.viewport.set_curve_preview(None)
        self._preview_ticket += 1
        ticket = self._preview_ticket

        def ready(result, error):
            if (ticket != self._preview_ticket or self._form is None or
                    self._form['kind'] != 'curve_surface_offset'):
                return
            if error or result is None:
                self._clear_preview('预览：' + (error or '算不出曲面等距曲线'))
                return
            self.viewport.set_curve_preview(result['lines'])
            if self._preview_note:
                self._preview_note = ''
                self.formChanged.emit()

        self.session.query('surface_curve_offset_preview', {'params': params}, ready)

    def _accept_surface_sketch(self):
        editor = self._surface_sketch
        if self._form.get('input_wait') or editor.point_request is not None:
            return
        error = self._form.get('input_error') or (UV_ERROR if editor.bad_text is not None else editor.error)
        if not error and (not editor.path.faces or editor.picking_face):
            error = '请先选一张曲线所在的面'
        if not error and len(editor.path.points) < 2:
            error = '面上的样条至少要 2 个点'
        if error:
            self.notice.emit(error)
        elif editor.preview is None:
            editor.confirming = True
            self.changed.emit()
            self._preview_timer.stop()
            self._run_surface_preview()
        else:
            self._finish_surface_sketch()

    def _finish_surface_sketch(self):
        editor = self._surface_sketch
        self._close_form()
        if editor.revision != self.session.document.revision:
            self.notice.emit('模型已改变，请重新打开贴面曲线')
            return
        if editor.feature and editor.path == editor.initial:
            return
        params = editor.path.params()
        name, args = ('edit_feature', {'id': editor.feature, 'params': params}) if editor.feature else ('curve_surface', params)

        def finished(result):
            if result.get('ok') and self._form is None and self._sketch is None:
                self.selectFeature(result['id'])
        self._run(name, args, finished)
