"""草图编辑器: 状态、工具切换、出参数、给视图画的东西; 其余能力在同一个包里的几个混入类里 (见 genform/sketcher.py 的说明)。"""
from __future__ import annotations

import copy

from ..sketchgeom import dist as _distance
from .. import sketchgeom as geom
from ..sketchgeo.projection import detached_copy, geometry_linked, geometry_locked
from .common import ALL_SNAPS, _dashes, describe, DIMENSIONS, FAR, handles, SNAP_NAMES, TEXT_PATHS, TOOLS
from .building import BuildMixin
from .constraints import ConstraintError, definition, dimension_is_independent, solve
from .curve_edit import CurveEditMixin
from .derived import DERIVED_LOCKED, DerivedMixin
from .dimension import DimensionMixin
from .fillet import FilletMixin
from .mouse import MouseMixin
from .panels import PanelMixin
from .projection import PROJECTION_LOCKED, ProjectionMixin
from .relations import RelationMixin
from .selecting import SelectMixin
from .snapping import SnapMixin


class SketchEditor(SnapMixin, MouseMixin, BuildMixin, DimensionMixin, SelectMixin, PanelMixin, RelationMixin,
                   ProjectionMixin, DerivedMixin, FilletMixin, CurveEditMixin):

    def __init__(self, plane='XY', offset=0.0, shapes=(), feature=None, name='', dims=(), *, face_ref=None, constraints=(),
                 broken_projections=()):
        self.plane, self.offset = plane, float(offset)
        self.plane_ref = None           # 画在基准面特征上时是它的 id (这时 plane 是算好的坐标系)
        self.face_ref = copy.deepcopy(face_ref)
        self.shapes = copy.deepcopy(list(shapes))
        self.feature = feature          # 正在编辑的草图特征 id; None = 新草图
        self.name = name
        self.tool = 'select' if self.shapes else 'rect'
        self.selection = []             # 选中的图形序号
        self.clicked = False            # 刚才那一下是不是 "单击选中了东西" (界面据此弹小工具条)
        self._click = None              # 最近一次松开鼠标的位置和像素大小 ("选择其他" 用)
        self.hover = None               # 光标下的图形序号
        self.draft = None               # 正在画的: {'points': [已经点下的点...], 'cursor': (x, y), ...}
        self.cursor = None              # 捕捉后的光标位置
        self.snapped = False            # 光标是不是吸在了某个点上 (画个记号提示用户)
        self.snap_kind = ''             # 吸在了哪种点上 (SNAP_NAMES 的键)
        self.snap_only = None           # 快速捕捉: 下一次点击只吸这一种点
        self.snaps = set(ALL_SNAPS)     # 开着的捕捉 (ALL_SNAPS 里的键)
        self.options = {'radius': 5.0, 'sides': 6}      # 工具的参数: 圆角半径、多边形边数
        self.operation = None           # 开着面板的操作: {'kind': 'pattern' | 'repair', ...}
        self.hover_point = None         # 选择工具下光标停着的端点 / 角 (画亮一点, 表示能点住拖)
        self.hover_dim = None           # 光标停着的放下的尺寸 (序号): 它亮, 光标变成四向箭头
        self.edge = None                # 选中的是矩形的哪条边: (图形序号, 边号 0 下 1 右 2 上 3 左); 选中整个矩形是 None
        self.hover_edge = None          # 光标下的矩形的边 (只亮这一条, 不亮整个矩形)
        self.dims = copy.deepcopy(list(dims))
        self.constraints = copy.deepcopy(list(constraints))
        self.broken_projections = tuple(broken_projections)
        self._broken_derivations = {}
        self._solve_shapes(self.shapes, self.dims, self.constraints, allow_broken=None)
        self.derivation_pick, self.link_copies = None, True
        self.offset_chain, self._chain_hover = True, None
        self._reset_fillet()
        self._curve_trial = self._trim_sweep = None
        self.relation_picks = {}
        self.relation = None            # 点中的几何关系小图标的编号 (relation_marks 给的), Delete 删掉它
        self.issues = []                # 检查草图找出来的问题 (见 sketchgeom.diagnose)
        self.references = []            # 实体的边投影到草图平面上的样子 (转换实体引用用)
        self.reference_edges, self.reference_faces, self._reference_groups = {}, {}, {}
        self._reference_face_hover = ()
        self.projection_mode, self.projection_target, self.projection_loading = '', None, False
        self.message = ''               # 要告诉用户的一句话 (刚才那一下为什么没成); 外面读走后清掉
        self.outliner = None            # 文本 → 字的轮廓折线 (界面提供; 没有就画一个占位框)
        self._raw = (0.0, 0.0)          # 没捕捉过的光标位置
        self._pixel = 1.0               # 最近一次鼠标事件时一个像素多少毫米
        self._drag = None               # 正在拖的: {'handle'|None, 'origin', 'shapes' 拖之前的副本, 'base'}
        self._box = None                # 正在拖的选择框: [起点, 现在的角, 是否加选]
        self._press = None
        self._reference_hover = None
        self._definition_cache = None

    # ---- 选中 ----
    @property
    def selected(self):
        """只选中了一个图形时是它的序号, 否则 None。"""
        return self.selection[0] if len(self.selection) == 1 else None

    @selected.setter
    def selected(self, index):
        self.selection = [] if index is None else [index]

    def _chosen(self):
        return [self.shapes[index] for index in self.selection]

    @staticmethod
    def _locked_hint(shape):
        if shape.get('projection_ref'):
            return PROJECTION_LOCKED
        if 'derived' in shape:
            return DERIVED_LOCKED
        return '这个图形固定着：先取消“固定”再改'

    # ---- 工具 ----
    def set_tool(self, tool):
        if tool not in TOOLS:
            raise ValueError(f'没有这个草图工具: {tool}')
        if tool in ('mirror', 'move') and not self.selection:
            self.message = f'先选中要{"镜向" if tool == "mirror" else "移动"}的图形（点选，Ctrl 加选，或拖方框框选）'
            tool = 'select'
        locked = next((shape for shape in self._chosen() if geometry_locked(shape)), None) if tool == 'move' else None
        if locked is not None:
            self.message = self._locked_hint(locked)
            tool = 'select'
        if tool == 'text' and self.selected is not None and self.shapes[self.selected]['type'] in TEXT_PATHS:
            path = copy.deepcopy(detached_copy(self.shapes[self.selected]))
            spot = geom.anchor(path)
            self.shapes.append({'type': 'text', 'x': spot[0], 'y': spot[1], 'text': '文本', 'height': 10.0,
                                'angle': 0.0, 'path': path, 'flip': False})
            self.selection = [len(self.shapes) - 1]
            tool = 'select'
        pair = tuple(self.selection) if tool == 'dimension' and self.tool == 'select' and self._two_selected_lines() else ()
        offset_source = self.selected if tool == 'offset' and self.tool == 'select' else None
        if tool not in ('select', 'mirror', 'move'):        # 拿起画图 / 修改工具: 之前选中的放下, 面板让给工具
            self.selection = []
        if self.tool == 'fillet':
            self.cursor, self.snapped, self.snap_kind = None, False, ''
        self._reset_fillet()
        self._curve_trial = self._trim_sweep = None
        self.tool, self.draft, self._drag, self._box, self.hover = tool, None, None, None, None
        self.operation, self._reference_hover, self.relation = None, None, None
        self.derivation_pick, self.link_copies = None, True
        self._chain_hover = None
        self._dim_hover, self.edge, self.hover_edge, self.hover_dim = None, None, None, None
        if tool != 'select':
            self.relation_picks.clear()
        if tool != 'convert':
            if tool == 'select' and self.projection_target is not None and self.projection_target < len(self.shapes):
                self.selected = self.projection_target
            self.projection_mode, self.projection_target, self.projection_loading = '', None, False
            self.references, self.reference_edges, self.reference_faces, self._reference_groups = [], {}, {}, {}
            self._reference_face_hover = ()
        for index in pair:
            self._press_dimension((index, None))
        if offset_source is not None:
            self._begin_offset(offset_source)

    def definition(self):
        current = self.shapes, self.dims, self.constraints
        if self._definition_cache is None or (self._drag is None and self._definition_cache[0] != current):
            self._definition_cache = copy.deepcopy(current), definition(*current, broken_projections=self.broken_projections)
        return self._definition_cache[1]

    def _dimension_is_independent(self, dimension, replace):
        previous = [dim for number, dim in enumerate(self.dims) if number != replace]
        return dimension_is_independent(self.shapes, previous, self.constraints, dimension, broken_projections=self.broken_projections)

    def _solve_shapes(self, candidate, dims, relations, *, allow_broken=(), **options):
        issues = {}
        self.shapes = solve(candidate, dims, relations, broken_projections=self.broken_projections, allow_broken=allow_broken,
                            derivation_issues=issues, **options)
        self._broken_derivations = issues

    def _constrain_edit(self, candidate, *, dims=None, relations=None, changed=None, keep=(), strict=False, held=None):
        dims = self.dims if dims is None else dims
        relations = self.constraints if relations is None else relations

        def project(**options):
            self._solve_shapes(candidate, dims, relations, changed=changed, allow_broken=self._broken_derivations, **options)
            return True

        try:
            if keep or held:
                try:
                    return project(locked=keep, held=held)
                except ConstraintError:
                    if strict:
                        raise
            if keep and held:
                try:
                    return project(preferred=keep, held=held)
                except ConstraintError:
                    pass
            return project(preferred=keep)
        except ConstraintError as error:
            self.message = str(error)
            return False

    def _remap_annotations(self, mapping, *, protect=False, annotations=None):
        old_dims, old_relations = (self.dims, self.constraints) if annotations is None else annotations
        dims, relations = [], []
        for dim in old_dims:
            if dim.get('a') in mapping and (dim.get('b') is None or dim['b'] in mapping):
                dims.append(dict(dim, a=mapping[dim['a']], b=mapping.get(dim.get('b'))))
            elif protect and 'target' in dim:
                raise ConstraintError('这次修改会拆掉带约束的图形，请先删除该图形上的尺寸和关系')
        for relation in old_relations:
            if all(index in mapping for index in relation['shapes']):
                relations.append(dict(relation, shapes=[mapping[index] for index in relation['shapes']]))
            elif protect and not relation.get('auto'):
                raise ConstraintError('这次修改会拆掉带约束的图形，请先删除该图形上的尺寸和关系')
        return dims, relations

    def _has_annotations(self, index):
        return any(index in (dim.get('a'), dim.get('b')) for dim in self.dims) or any(
            index in relation['shapes'] for relation in self.constraints)

    def _forget_shapes(self, removed):
        removed = set(removed)
        mapping = {old: new for new, old in enumerate(index for index in range(len(self.shapes)) if index not in removed)}
        self.dims, self.constraints = self._remap_annotations(mapping)
        self.relation_picks.clear()

    def _topology_state(self):
        return self.shapes, self.dims, self.constraints, self._broken_derivations

    def _topology_edit(self, candidate, lineage, added_relations=(), *, basis=None):
        originals, old_dims, old_relations, previous_issues = self._topology_state() if basis is None else basis
        mapping = {old: new for new, old in enumerate(lineage) if old is not None}
        for index, shape in enumerate(originals):
            if geometry_locked(shape) and (index not in mapping or candidate[mapping[index]] != shape):
                raise ConstraintError(self._locked_hint(shape))
        dims, relations = self._remap_annotations(mapping, protect=True, annotations=(old_dims, old_relations))
        modified = {new for old, new in mapping.items() if candidate[new] != originals[old]}
        for new, old in enumerate(lineage):
            identifier = originals[old].get('entity_id') if old is not None else None
            if identifier is not None and candidate[new]['type'] == originals[old]['type']:
                candidate[new]['entity_id'] = identifier
            else:
                candidate[new].pop('entity_id', None)
        filtered = []
        for relation in relations:
            if relation.get('auto') and modified.intersection(relation['shapes']):
                try:
                    solve(candidate, relations=(relation,), locked=relation['shapes'], broken_projections=self.broken_projections,
                          allow_broken=previous_issues)
                except ConstraintError:
                    continue
            filtered.append(relation)
        filtered.extend(added_relations)
        issues = {}
        solved = solve(candidate, dims, filtered, locked=range(len(candidate)), broken_projections=self.broken_projections,
                       allow_broken=previous_issues, derivation_issues=issues)
        return solved, dims, filtered, issues

    def _apply_topology_edit(self, edit):
        self.shapes, self.dims, self.constraints, self._broken_derivations = edit
        self.selection, self.hover = [], None
        self.relation_picks.clear()

    def _try(self, action):
        """Apply a topology edit with explicit old-to-new shape lineage."""
        lineage = list(range(len(self.shapes)))
        try:
            self._apply_topology_edit(self._topology_edit(action(lineage), lineage))
        except ValueError as error:
            self.message = str(error)
            return False
        return True

    def snapshot(self):
        return copy.deepcopy((self.shapes, self.dims, self.constraints, self.offset))

    def restore(self, snapshot):
        self.shapes, self.dims, self.constraints, self.offset = copy.deepcopy(snapshot)
        self._refresh_derivations()
        self.set_tool('select')
        self.selection, self._press, self.relation_picks = [], None, {}

    # ---- 结果 ----
    def params(self):
        params = {'shapes': copy.deepcopy(self.shapes)}
        if self.face_ref is not None:
            params['face_ref'] = copy.deepcopy(self.face_ref)
        else:
            params.update(plane=self.plane_ref or self.plane, offset=self.offset)
        params['dims'] = [copy.deepcopy(dim) for _, dim in self._live_dims()]
        params['constraints'] = copy.deepcopy(self.constraints)
        return params

    # ---- 给视图画的东西 ----
    def drawing(self):
        """→ (线段 [((x0,y0),(x1,y1), 状态)...], 点 [((x,y), 状态)...], 标注 [(文字, (x,y))...])。
        状态: 0 普通 / 1 悬停 / 2 选中 / 3 正在画 / 4 完全约束 / 5 尺寸线 / 6 关联投影 / 7 投影断开。"""
        lines, points, labels = [], [], []
        tips = {}

        def stroke(shape, state, ends_too=True):
            # 线段的起点终点 (圆弧、开口样条的两头, 矩形 / 多边形的角) 默认画个点; 首尾相接的拐角只画一个, 亮的那个算数
            if ends_too and not shape.get('infinite') and shape['type'] not in ('text', 'point'):
                ends = list(geom.ends(shape) or ())
                if shape['type'] in ('rect', 'polygon', 'ngon'):
                    ends = [prim[1] for prim in geom.prims(shape) if prim[0] == 'line']
                for end in ends:
                    key = (round(float(end[0]), 6), round(float(end[1]), 6))
                    if key not in tips or tips[key][1] < state:
                        tips[key] = ((float(end[0]), float(end[1])), state)
            for line in self._lines(shape):
                if shape['type'] == 'line' and shape.get('infinite'):      # 无限长的构造线: 两头一直画出去
                    (x1, y1), (x2, y2) = line[0], line[-1]
                    span = max(_distance((x1, y1), (x2, y2)), 1e-9)
                    ux, uy = (x2 - x1) / span, (y2 - y1) / span
                    line = [(x1 - ux * FAR, y1 - uy * FAR), (x2 + ux * FAR, y2 + uy * FAR)]
                    lines.extend((a, b, state) for a, b in _dashes(line, 12.0 * self._pixel, 6.0 * self._pixel)
                                 if _distance(a, (x1, y1)) < 400 * 12.0 * self._pixel)      # 只画看得见的这一段, 不然虚线段数太多
                    continue
                if shape.get('construction'):           # 构造线画成虚线
                    lines.extend((a, b, state) for a, b in _dashes(line, 7.0 * self._pixel, 4.0 * self._pixel))
                else:
                    lines.extend((a, b, state) for a, b in zip(line, line[1:]))
            if shape['type'] == 'point':
                points.append(((shape['x'], shape['y']), state))

        chosen, edge, dims = set(self.selection), self._edge(), self._live_dims()
        defined = self.definition().defined
        hover_edge = self.hover_edge if self.tool == 'select' else None
        chain_hover = set(self._offset_highlight())
        fillet = self._fillet_preview()[0] if self.tool == 'fillet' else None
        curve_edit = self.tool in ('trim', 'extend')
        marks = self._curve_edit_marks() if curve_edit else ()
        for index, shape in enumerate(self.shapes):
            if fillet and index in fillet.hidden:
                continue
            rest = 7 if self.projection_broken(shape) or self.derivation_issue(shape) else 6 if geometry_linked(shape) else 4 if index in defined else 0
            if shape['type'] == 'rect' and ((edge and edge[0] == index) or (hover_edge and hover_edge[0] == index)
                                            or (self.tool == 'select' and index == self.hover and index not in chosen)):
                # 矩形一条边一条边地上状态: 只亮光标下 / 选中的那条
                corners = geom.vertices(shape)
                whole = 2 if index in chosen and not edge else rest
                stroke(dict(shape, type='polygon', points=[list(corner) for corner in corners]), whole)
                for side in range(4):
                    state = 2 if edge == (index, side) else 1 if hover_edge == (index, side) else None
                    if state is not None:
                        lines.append((corners[side], corners[(side + 1) % 4], state))
                continue
            whole = 2 if index in chosen else 1 if (index == self.hover and not curve_edit) or index in chain_hover else rest
            stroke(shape, whole)
        for number, dim in dims:                     # 尺寸: 光标停着的悬停色, 选中的选中色, 别的是尺寸线 (黑 / 白, 细)
            state = 1 if number == self.hover_dim else 2 if self.relation == f'dim:{number}' else 5
            lines += [(a, b, state) for a, b in self._dim_graphics(dim)[0]]
        if self.selected is not None and edge is None:
            shape = self.shapes[self.selected]
            points += [(position, 2) for _, position in handles(shape)]
            if shape['type'] not in ('text', 'point'):      # 这两种的标注会正好压在它自己上面
                labels.append((describe(shape), self._label_anchor(shape)))
        if self.tool == 'dimension':                     # 智能尺寸: 鼠标下的和选了的边 / 角单独亮出来 (不然只看得到整个矩形)
            operation = self.operation if self.operation and self.operation['kind'] == 'dimension' else {}
            picks = [getattr(self, '_dim_hover', None), (operation.get('a'), operation.get('pa')), (operation.get('b'), operation.get('pb'))]
            for pick in picks:
                if pick is None or pick[0] is None or pick[1] is None or pick[0] >= len(self.shapes):
                    continue
                line = self._dim_line(*pick)
                if line is not None:
                    lines.append((line[0], line[1], 3))
                else:
                    spot = self._dim_spot(*pick)
                    if spot is not None:
                        points.append((spot, 3))
        if self.tool == 'dimension':                     # 智能尺寸: 每个图形的尺寸都标出来, 点哪个改哪个
            labels += [(describe(shape), self._label_anchor(shape)) for index, shape in enumerate(self.shapes)
                       if shape['type'] in DIMENSIONS and index != self.selected]
            operation = self.operation
            if operation and operation['kind'] == 'dimension' and (operation.get('b') is not None or operation.get('single')):
                lines += [(a, b, 5) for a, b in self._dim_graphics(operation)[0]]     # 数字在 dim_labels
        if self.selected is not None and self.shapes[self.selected].get('style'):
            poles = [tuple(point) for point in self.shapes[self.selected]['points']]       # 样式样条: 把控制多边形画出来
            lines += [(a, b, 1) for a, b in _dashes(poles, 4.0 * self._pixel, 4.0 * self._pixel)]
        if self.tool == 'convert':
            for shape, state in self._projection_strokes():
                stroke(shape, state, ends_too=False)
        if self.tool == 'fillet' and fillet is None:
            for shape, state in self._fillet_highlights():
                stroke(shape, state, ends_too=False)
        if self.tool == 'trim' and self._trim_sweep is not None and self._trim_sweep.active:
            path = list(self._trim_sweep.path)
            lines.extend((start, end, 3) for start, end in zip(path, path[1:]))
        for mark in marks:
            stroke(mark, 1 if self.tool == 'trim' else 3, ends_too=False)
        made = fillet.strokes if fillet else self._preview_shapes()
        for shape in made:
            stroke(shape, 3)
        if fillet and self.cursor is not None:
            labels.append((describe(fillet.strokes[-1]), self.cursor))
        draft = self.draft
        if draft is not None:
            points += [(position, 3) for position in draft['points']]
            if made and self.tool == 'offset' and draft['cursor'] is not None:
                labels.append((f'{self._offset_distance():.5g} mm', draft['cursor']))
            elif made and self.tool not in ('mirror', 'move', 'offset'):
                labels.append((describe(made[0]), draft['cursor']))
            elif self.tool == 'move':
                labels.append((f'{_distance(draft["points"][0], draft["cursor"]):.4g}', draft['cursor']))
        if self.operation and self.operation['kind'] == 'repair':
            points += [(issue['point'], 1) for issue in self.issues]
        if self.tool == 'select' and self.hover_point is not None and self._drag is None:
            points.append((self.hover_point, 1))
        if self.cursor is not None and self.tool != 'select':
            points.append((self.cursor, 1 if self.snapped else 3))
            if self.snap_kind and not (made and draft is not None):
                labels.append((SNAP_NAMES[self.snap_kind], self.cursor))
        taken = {(round(float(x), 6), round(float(y), 6)) for (x, y), _ in points}
        points[:0] = [tip for key, tip in tips.items() if key not in taken]     # 端点垫在最下面; 已经有控制点的地方不重复画
        return lines, points, labels

    @staticmethod
    def _label_anchor(shape):
        kind = shape['type']
        if kind == 'rect':
            return shape.get('cx', 0.0) + shape['w'] / 2, shape.get('cy', 0.0) + shape['h'] / 2
        if kind in ('circle', 'ngon'):
            return shape.get('cx', 0.0) + shape['r'] * 0.7071, shape.get('cy', 0.0) + shape['r'] * 0.7071
        if kind in ('line', 'slot'):
            return (shape['x1'] + shape['x2']) / 2, (shape['y1'] + shape['y2']) / 2
        return geom.anchor(shape)

    def bounds(self):
        """全部图形的范围 → ((xmin, ymin), (xmax, ymax)); 没有图形返回 None。"""
        points = [point for shape in self.shapes for line in self._lines(shape) for point in line]
        points += [(shape['x'], shape['y']) for shape in self.shapes if shape['type'] in ('point', 'text')]
        if not points:
            return None
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return (min(xs), min(ys)), (max(xs), max(ys))
