"""Picking, reselecting and unlinking projections in the sketch editor."""
from __future__ import annotations

import copy

from .. import sketchgeom as geom
from ..sketchgeo.projection import REVERSIBLE_PROJECTIONS, geometry_key, projection_kind, reverse_projection
from .common import HIT_PIXELS


PROJECTION_LOCKED = '关联投影跟着原边移动。要单独修改它，请先解除关联'


class ProjectionMixin:
    def start_projection(self, mode, target=None):
        self.set_tool('convert')
        self.projection_mode, self.projection_target = mode, target
        self.projection_loading = True
        self.references = []
        self.reference_edges, self.reference_faces = {}, {}
        self._reference_groups = {}
        self._reference_face_hover = ()

    def offer_projections(self, candidates, face_loops=None):
        self.projection_loading = False
        if self.projection_target is not None:
            kind = projection_kind(self.shapes[self.projection_target])
            candidates = [shape for shape in candidates if projection_kind(shape) == kind]
        self.references = list(candidates)
        self.reference_edges = {shape['source_edge']: index for index, shape in enumerate(self.references)
                                if 'source_edge' in shape}
        self.reference_faces = face_loops or {}
        self._reference_groups = {}
        for index, shape in enumerate(self.references):
            self._reference_groups.setdefault(geometry_key(shape), []).append(index)

    def projection_hint(self):
        if self.projection_loading:
            return '正在加载可投影的实体边…'
        return {'link': '点实体边来关联投影，Ctrl 点平面取外圈。边重合时，转动视图后直接点原边',
                'copy': '点实体边复制当前形状，Ctrl 点平面复制外圈',
                'reselect': '点一条同类型的实体边，替换原投影来源',
                'silhouette': '点一条侧影线，把它复制进草图',
                'section': '点一条交线，把它复制进草图'}.get(self.projection_mode, '')

    def projection_broken(self, shape):
        return bool(shape.get('projection_ref') and shape['projection_ref'] in self.broken_projections)

    def _reference_at(self, point, pixel, source_edge=None):
        if source_edge is not None:
            return self.reference_edges.get(source_edge)
        indices = (group[0] for group in self._reference_groups.values()) if self._reference_groups else range(len(self.references))
        gap, best = min(((geom.nearest(self.references[index], point)[0], index) for index in indices), default=(float('inf'), None))
        return best if gap <= HIT_PIXELS * pixel else None

    def _projection_strokes(self):
        groups = self._reference_groups.values() if self._reference_groups else ([index] for index in range(len(self.references)))
        for group in groups:
            hovered = self._reference_hover in group or any(index in self._reference_face_hover for index in group)
            shape = self.references[group[0]]
            linked = self.projection_mode in ('link', 'reselect') and any(self.references[index].get('projection_ref') for index in group)
            yield shape, 1 if hovered else 6 if linked else 0

    def _take_face_projection(self, source):
        edges = self.reference_faces.get(source)
        if not edges:
            self.message = '请选择与草图不垂直的实体平面'
            return
        seen = {geometry_key(shape) for shape in self.shapes}
        made = []
        for edge in edges:
            if edge not in self.reference_edges:
                self.message = '这个面的外圈无法完整投影'
                return
            shape = copy.deepcopy(self.references[self.reference_edges[edge]])
            key = geometry_key(shape)
            if key in seen:
                continue
            if self.projection_mode == 'link' and not shape.get('projection_ref'):
                self.message = '外圈有边不能稳定关联。可以用“复制实体边”取整个外圈'
                return
            shape.pop('source_edge', None)
            if self.projection_mode == 'copy':
                shape.pop('projection_ref', None)
            seen.add(key)
            made.append(shape)
        if made:
            start = len(self.shapes)
            self.shapes.extend(made)
            self.selection = list(range(start, len(self.shapes)))
        else:
            self.message = '外圈已经在草图里了'

    def _take_projection(self, point, pixel, source_edge):
        index = self._reference_at(point, pixel, source_edge)
        if index is None:
            if source_edge is not None:
                self.message = '请选一条同类型的可投影边' if self.projection_mode == 'reselect' else '这条边投影后没有可用曲线'
            return
        shape = copy.deepcopy(self.references[index])
        shape.pop('source_edge', None)
        key = geometry_key(shape)
        linked = self.projection_mode in ('link', 'reselect')
        ref = shape.get('projection_ref')
        if linked:
            if len(self._reference_groups.get(key, ())) > 1 and self.reference_edges.get(source_edge) != index:
                self.message = '这里有多条边投影重合。请转动视图，直接点要关联的实体边'
                return
            if not ref:
                self.message = '这条边不能稳定关联。可以用“复制实体边”取它现在的形状'
                return
        else:
            shape.pop('projection_ref', None)
        target = self.projection_target
        for number, other in enumerate(self.shapes):
            if number == target:
                continue
            previous = other.get('projection_ref')
            if geometry_key(other) == key or (linked and isinstance(previous, str) and previous.split('/', 1)[0] == ref.split('/', 1)[0]):
                self.message = '这条边已经在草图里了'
                return
        if target is None:
            self._add(shape)
            return
        original = self.shapes[target]
        if shape['type'] in REVERSIBLE_PROJECTIONS:
            start, end = geom.ends(original)
            first, last = geom.ends(shape)
            if geom.dist(start, last) + geom.dist(end, first) < geom.dist(start, first) + geom.dist(end, last):
                shape = reverse_projection(shape)
        candidate = list(self.shapes)
        candidate[target] = dict(original, **shape)
        if self._constrain_edit(candidate, changed=(target,)):
            self.set_tool('select')
            self.selected = target

    def unlink_projections(self):
        candidate = list(self.shapes)
        for index in self.selection:
            candidate[index] = {key: value for key, value in candidate[index].items() if key != 'projection_ref'}
        self._constrain_edit(candidate, changed=self.selection)

    def projection_actions(self):
        chosen = self._chosen()
        if not any(shape.get('projection_ref') for shape in chosen):
            return []
        rows = [{'id': 'projection_unlink', 'icon': 'convert', 'title': '解除关联', 'tip': '保留当前图形，之后可以单独编辑'}]
        if len(chosen) == 1:
            rows.insert(0, {'id': 'projection_reselect', 'icon': 'select_other', 'title': '重选投影来源',
                            'tip': '用另一条实体边作为这条投影的来源'})
        return rows
