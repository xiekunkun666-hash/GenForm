"""三维草图：把视图中的点列与坐标面板同步，完成后才写入文档。"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Property, Slot

from .. import features, forms
from ..i18n import tr
from ..sketch.spatial import SELECTED_PLANE, SpatialSketch, WORK_PLANES
from .signals import changed


class SpatialSketchMixin:
    @Property('QVariantMap', notify=changed)
    def spatialSketch(self):
        editor = self._spatial
        return {'active': editor is not None, 'coordinates': editor.coordinates if editor else '',
                'count': len(editor.path.points) if editor else 0, 'confirming': bool(editor and editor.confirming),
                'pickingPlane': bool(editor and editor.picking_plane), 'canPickPlane': bool(editor and self.session.model.get('has_body')),
                'error': tr(editor.coordinate_error or editor.sample_error) if editor else ''}

    def _block_path_draft(self):
        if self._surface_sketch is not None:
            self.notice.emit('正在编辑贴面曲线：先完成曲线或放弃')
            return True
        if self._spatial is None:
            return False
        self.notice.emit('正在编辑三维草图：先完成草图或放弃')
        return True

    def _open_spatial(self, feature=None):
        if self._kind != 'part':
            return
        if self.session.busy:
            self.notice.emit('模型正在重算，请稍后再试')
            return
        plane = self.session.selection.get('plane')
        selected = self._find(self.session.selection.get('feature'))
        reference = None
        if not feature and plane not in WORK_PLANES:
            model = self.session.model
            faces = self.session.selection.get('faces', ())
            if len(faces) == 1:
                reference = self._spatial_face_plane(faces[0])
            elif selected and selected['type'] == 'plane':
                reference = model.get('work_planes', {}).get(selected['id'])
        if plane not in WORK_PLANES and self.viewport is not None:
            depth = [abs(axis[2]) for axis in self.viewport.axes]
            plane = 'XY' if depth[2] >= 0.035 else max(WORK_PLANES, key=lambda name: depth[WORK_PLANES[name]])
        editor = SpatialSketch(feature['params'] if feature else None, feature=feature['id'] if feature else '', plane=plane,
                               reference=reference)
        self._spatial = editor
        self._spatial_revision = self.session.document.revision
        self._tab = 'sketch'
        self._drop_context()
        self.session.selection.update(faces=[], edges=[], plane=None, body=None, feature=editor.feature or None)
        self._form = forms.feature_form(feature, self.session) if feature else forms.new_form('sketch3d', self.session)
        self._form.update(accept='完成草图', cancel='放弃')
        fields = self._form['fields']
        coords = next(field for field in fields if field['key'] == 'points')
        fields.remove(coords)
        coords.update(type='spatial_points', value='')
        fields.insert(1, forms.choice('work_plane', '绘制平面', editor.plane, self._spatial_planes(editor)))
        fields.append(coords)
        if self.viewport is not None:
            self.viewport.set_spatial_sketch(editor)
            self.viewport.set_selection(self.session.selection)
        self.formChanged.emit()
        self.sketchChanged.emit()
        self._sync_spatial(geometry=True)

    def _reset_spatial(self):
        if self._spatial is None:
            return
        self._spatial = None
        self._spatial_revision = None
        if self.viewport is not None:
            self.viewport.set_spatial_sketch(None)
        self._on_hover('')
        self.changed.emit()

    @Slot()
    def cycleSpatialPlane(self):
        if self._spatial is not None:
            names = tuple(WORK_PLANES)
            current = self._spatial.plane
            self._set_spatial_field('work_plane', names[(names.index(current) + 1) % len(names)] if current in names else names[0])

    @staticmethod
    def _spatial_planes(editor):
        options = [{'value': name, 'label': name} for name in WORK_PLANES]
        if editor.reference is not None:
            options.append({'value': SELECTED_PLANE, 'label': '选定平面'})
        return options

    def _spatial_face_plane(self, identifier):
        face = next((face for face in self.session.model.get('faces', ()) if face['id'] == identifier), None)
        if face is None or face.get('normal') is None:
            return None
        return features.plane_at(face['center'], face['normal'])

    @Slot()
    def pickSpatialPlane(self):
        editor = self._spatial
        if editor is None:
            return
        if not editor.picking_plane and not self.session.model.get('has_body'):
            self.notice.emit('还没有实体平面可选，可以用 XY、YZ 或 XZ 绘制')
            return
        self._set_spatial_plane_picking(not editor.picking_plane)

    def _set_spatial_plane_picking(self, picking):
        editor = self._spatial
        editor.picking_plane = picking
        editor.confirming = False
        if self.viewport is not None:
            self.viewport.clear_hover()
            self.viewport.forceActiveFocus()
        self._sync_spatial()

    def _spatial_plane_picked(self, identifier):
        editor = self._spatial
        if editor is None or not editor.picking_plane:
            return
        reference = self._spatial_face_plane(identifier)
        if reference is None:
            self.notice.emit('请选择实体上的平面')
            return
        editor.reference = reference
        editor.plane = SELECTED_PLANE
        self._set_spatial_plane_picking(False)

    def _set_spatial_field(self, key, value):
        editor = self._spatial
        geometry = False
        if key != 'points' and self.viewport is not None:
            self.viewport.forceActiveFocus()
        if key == 'points':
            geometry = editor.set_coordinates(value)
        elif key == 'work_plane' and (value in WORK_PLANES or (value == SELECTED_PLANE and editor.reference is not None)):
            editor.plane = value
            if editor.picking_plane:
                self._set_spatial_plane_picking(False)
                return
        elif key == 'kind' and value in ('line', 'spline'):
            geometry = editor.change(replace(editor.path, kind=value))
        elif key == 'closed':
            geometry = editor.change(replace(editor.path, closed=bool(value)))
        else:
            return
        self._sync_spatial(geometry=geometry)

    def _sync_spatial(self, *, geometry=False):
        editor = self._spatial
        values = {'kind': editor.path.kind, 'closed': editor.path.closed, 'work_plane': editor.plane}
        changed_fields = False
        for field in self._form['fields']:
            key = field['key']
            if key == 'work_plane':
                options = self._spatial_planes(editor)
                if options != field['options']:
                    field['options'] = options
                    changed_fields = True
            if key in values and field['value'] != values[key]:
                field['value'] = values[key]
                changed_fields = True
        if self.viewport is not None:
            self.viewport.cancel_spatial_drag()
            self.viewport.refresh_spatial()
        if changed_fields:
            self.formChanged.emit()
        if geometry:
            self._preview_timer.start()
        self.changed.emit()

    def _spatial_edited(self):
        self._sync_spatial(geometry=True)

    def _step_spatial(self, forward):
        if self.viewport is not None:
            self.viewport.forceActiveFocus()
        self._sync_spatial(geometry=self._spatial.step(forward))

    def _run_spatial_preview(self):
        editor = self._spatial
        path = editor.path
        if path.kind != 'spline' or path.problem() or editor.samples is not None or editor.request is not None:
            return
        request = editor.request = object()

        def ready(lines, error):
            if self._spatial is not editor or editor.request is not request:
                return
            editor.request = None
            if path is not editor.path:
                self._preview_timer.start()
                return
            editor.samples = lines
            editor.sample_error = error or ''
            confirming, editor.confirming = editor.confirming, False
            if confirming and not editor.coordinate_error and not error and lines is not None:
                self._finish_spatial()
                return
            if self.viewport is not None:
                self.viewport.refresh_spatial(keep_cursor=True)
            self.changed.emit()
        self.session.query('sketch3d_preview', path.params(), ready, history=False)

    def _accept_spatial(self):
        editor = self._spatial
        if editor.picking_plane:
            self.notice.emit('点一张平面，或按 Esc 退出选面')
            return
        error = editor.coordinate_error or editor.path.problem()
        if error:
            self.notice.emit(error)
            return
        if editor.feature and editor.path == editor.initial:
            self._close_form()
            return
        if editor.path.kind == 'spline' and editor.samples is None:
            if not editor.confirming:
                editor.confirming = True
                self.changed.emit()
                self._preview_timer.stop()
                self._run_spatial_preview()
            return
        self._finish_spatial()

    def _finish_spatial(self):
        editor = self._spatial
        if self.session.document.revision != self._spatial_revision:
            self._close_form()
            self.notice.emit('模型已改变，请重新打开三维草图')
            return
        params = editor.path.params()
        name, args = ('edit_feature', {'id': editor.feature, 'params': params}) if editor.feature else ('sketch3d', params)
        self._close_form()

        def finished(result):
            if result.get('id') and self._spatial is None and self._form is None and self._sketch is None:
                self.selectFeature(result['id'])
        self._run(name, args, finished)
