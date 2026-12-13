"""在特征面板里点选实体、面或顶点；编辑时显示该特征之前的模型。"""
from __future__ import annotations

from .. import forms
from ..features import BODY_PATTERNS


INPUT_MODES = {'extrude': 'extrusion_input', 'combine_bodies': 'combine_input', 'curve_surface': 'surface_curve_input',
               **dict.fromkeys(BODY_PATTERNS, 'pattern_input')}


class FeaturePickMixin:
    def _feature_pick_model(self):
        source = self._feature_input
        return (source['model'] or {}) if source is not None else self.session.model

    def _feature_pick_selection(self):
        return self._feature_input['selection'] if self._feature_input is not None else self.session.selection

    def _sync_feature_input(self):
        form = self._form
        if not form or form['kind'] not in INPUT_MODES:
            return
        values = forms.values_of(form)
        historical = (form['kind'] != 'extrude' or values.get('end') in forms.END_PICKS or
                      (values['op'] == 'cut' and values['cut_scope'] == 'selected'))
        identifier = form['editing']
        if not identifier or not historical:
            self._release_feature_input()
            form.pop('input_wait', None)
            form.pop('input_error', None)
            return
        revision = self.session.document.revision
        if self.session.model_revision != revision:
            form['input_wait'] = True
            form.pop('input_error', None)
            return
        if self._feature_input is not None and self._feature_input['revision'] == revision:
            return
        self._release_feature_input()
        source = {'revision': revision, 'model': None, 'selection': {'faces': [], 'vertices': []}}
        self._feature_input = source
        form['input_wait'] = True
        form.pop('input_error', None)

        def ready(model, error):
            if self._feature_input is not source or self.session.document.revision != revision:
                return
            self._form.pop('input_wait', None)
            if error or model is None:
                self._form['input_error'] = error or '找不到该特征之前的模型'
            else:
                source['model'] = model
                if self._form['kind'] == 'combine_bodies':
                    self._form.pop('active', None)
                if self.viewport is not None:
                    self._apply_view(rebuild=False)
                    self.viewport.set_model(model if self._form['kind'] in BODY_PATTERNS else dict(model, sketches={}))
            self._refresh_feature_picker()

        self.session.query(INPUT_MODES[form['kind']], {'id': identifier}, ready)

    def _release_feature_input(self, restore=True):
        source, self._feature_input = self._feature_input, None
        if restore and source is not None and source['model'] is not None and self.viewport is not None:
            self._apply_view(rebuild=False)
            self.viewport.set_model(self.session.model)
            self.viewport.set_selection(self.session.selection)

    def _refresh_feature_picker(self, *, preview=True):
        if self._surface_sketch is not None:
            self._sync_surface_sketch(preview=preview)
            return
        self._form = dict(forms.arrange(self._form, self.session, model=self._feature_pick_model(),
                                        selection=self._feature_pick_selection()))
        self._form_picks()
        self._show_feature_pick()
        self.formChanged.emit()
        self.changed.emit()
        if preview:
            self._preview()

    def _take_form_body(self, identifier):
        form = self._form
        if not forms.selecting_bodies(form) or form.get('input_wait') or form.get('input_error'):
            return
        if identifier not in form['available_bodies']:
            self.notice.emit('这个实体还不能关联，请选择面板里列出的实体')
            return
        key, values = form['active'], forms.values_of(form)
        if key == 'target':
            self.setField(key, identifier)
        elif key == 'tools' and identifier == values['target'] and identifier not in values['tools']:
            self.notice.emit('这个已经是目标实体，请选另一块当工具体')
        else:
            chosen = values[key]
            self.setField(key, [item for item in chosen if item != identifier] if identifier in chosen else chosen + [identifier])

    def _take_feature_pick(self, kind, identifier):
        form = self._form
        if not form or form['kind'] not in INPUT_MODES or kind not in ('face', 'edge', 'vertex', ''):
            return False
        body_mode = forms.selecting_bodies(form)
        pick = form.get('pick')
        if not body_mode and not pick:
            if form['kind'] in BODY_PATTERNS and form.get('active') == 'features' and kind in ('face', 'edge'):
                owner = self._owner_of(kind, identifier, self._feature_pick_model())
                return bool(owner and self._form_take(('features',), owner))
            return False
        if form.get('input_wait') or form.get('input_error'):
            return True
        if body_mode:
            if kind == 'face':
                bodies = self._bodies_at([identifier], self._feature_pick_model())
                if len(bodies) == 1:
                    self._take_form_body(bodies[0]['id'])
                elif len(bodies) > 1:
                    self.notice.emit('这张面由多个实体共享，请在实体列表里选')
        elif kind == pick['kind']:
            selected = self._feature_pick_selection()
            selected.update(faces=[identifier] if kind == 'face' else [], vertices=[identifier] if kind == 'vertex' else [], edges=[])
            self._refresh_form_info()
            self._show_feature_pick()
        return True

    def _show_feature_pick(self):
        form, view = self._form, self.viewport
        if view is None or not form or form['kind'] not in INPUT_MODES:
            return
        if self._surface_sketch is not None:
            face = self._surface_sketch.face
            view.set_selection({'faces': [] if face is None else [face]})
            return
        model = self._feature_pick_model()
        refs = forms.selected_body_refs(form)
        if refs is not None:
            faces = {face for body in model.get('bodies', ()) if body['ref'] in refs for face in body['faces']}
            view.set_selection({'faces': sorted(faces)})
        elif form['kind'] in BODY_PATTERNS:
            features = set(forms.values_of(form)['features'])
            view.set_selection({'faces': [face['id'] for face in model.get('faces', ()) if face.get('feature') in features]})
        elif form.get('pick'):
            selected = self._feature_pick_selection()
            view.set_selection(selected)
            corners = model.get('vertices')
            if form['pick']['kind'] == 'vertex' and corners is not None:
                view.set_overlay(points=[corners[index] for index in selected.get('vertices', ()) if 0 <= index < len(corners)])
        else:
            view.set_selection(self._feature_pick_selection())
