"""鼠标和按键: 按下 / 移动 / 松开 / 双击 / 按键分给各个工具。"""
from __future__ import annotations

from ..sketchgeom import dist as _distance
from .. import sketchgeom as geom
from ..sketchgeo.projection import geometry_linked
from .common import CHAIN_TOOLS, DRAG_PIXELS, DRAG_TOOLS, handles, SPLINE_TOOLS, STEPS


class MouseMixin:
    """鼠标和按键 (草图编辑器的一部分)。"""

    # ---- 鼠标 ----
    def press(self, point, pixel, additive=False, *, source_edge=None, source_face=None):
        self._press = point
        self.relation = None
        self._raw, self._pixel = point, pixel
        tool = self.tool
        busy = self.operation is not None and self.operation['kind'] == 'dimension'
        if tool in ('select', 'dimension') and not busy and not additive:
            number = self._dim_at(point, pixel)
            if number is not None:                  # 按住一个放下的尺寸: 选中它, 拖 = 换个地方放 (量法和数不变)
                self.relation, self.selection, self.edge, self.hover_dim = f'dim:{number}', [], None, number
                self._drag = {'dim': number, 'base': None, 'handle': None}
                return
        if tool == 'select':
            self._press_select(point, pixel, additive)
            return
        if tool == 'trim':
            self._begin_trim_sweep(point, pixel)
            return
        if tool == 'extend':
            self._press_curve_edit(point, pixel)
            return
        if tool == 'dimension':
            operation = self.operation
            pick = self._dimension_pick(point, pixel)
            if operation and operation['kind'] == 'dimension' and not operation.get('placed') \
                    and (operation.get('b') is not None or (operation.get('single') and pick is None)):
                self._dim_follow(point)                     # 放在这里: 存进草图, 属性管理器里改数
                self._place_dimension()
                return
            self._press_dimension(pick)
            return
        if tool == 'fillet':
            self._press_fillet(point, pixel)
            return
        if tool == 'convert':
            if additive and self.projection_mode in ('link', 'copy'):
                if not self.projection_loading:
                    self._take_face_projection(source_face)
            else:
                self._take_projection(point, pixel, source_edge)
            return
        if tool in ('offset', 'mirror'):
            self._press_copy(point, pixel, additive)
            return
        if tool == 'tangent_arc':
            self._press_tangent_arc(point, pixel)
            return
        target = self.snap(point, pixel)
        self.cursor, self.snap_only = target, None
        if tool == 'point':
            self._add({'type': 'point', 'x': target[0], 'y': target[1]})
        elif tool == 'text':
            self._add({'type': 'text', 'x': target[0], 'y': target[1], 'text': '文本', 'height': 10.0, 'angle': 0.0})
        elif tool == 'equation':
            self._add({'type': 'equation', 'mode': 'explicit', 'fx': 't', 'fy': '10*sin(x/5)', 't0': 0.0, 't1': 60.0,
                       'ox': target[0], 'oy': target[1]})
        elif self.draft is None:
            self.draft = {'points': [target], 'cursor': target, 'start': target, 'count': 0, 'sweep': 0.0}
            if tool in CHAIN_TOOLS:
                self.draft['tail_ref'] = self._snap_reference(target)
            elif tool == 'arc3':
                self.draft['start_ref'] = self._snap_reference(target)
            if tool != 'move':
                self.selection = []
        elif tool in CHAIN_TOOLS:
            draft = self.draft
            last = draft['points'][-1]
            if _distance(target, last) > 1e-9:
                index = len(self.shapes)
                close = draft['count'] >= 2 and _distance(target, draft['start']) <= 1e-9
                end_ref = draft['first_ref'] if close else self._snap_reference(target)
                self.shapes.append(self._line(last, target, tool == 'centerline'))
                self._link_chain_line(index, draft['tail_ref'], end_ref)
                self._advance_chain(draft, index, 0, 1, target, close)
        elif tool in SPLINE_TOOLS:
            points = self.draft['points']
            if len(points) >= 3 and _distance(target, points[0]) <= 1e-9 and tool == 'spline':
                self._commit_spline(closed=True)
            elif _distance(target, points[-1]) > 1e-9:
                points.append(target)
        else:
            self.draft['cursor'] = target
            if len(self.draft['points']) + 1 >= STEPS[tool]:
                self._commit(target)
            elif _distance(target, self.draft['points'][-1]) > 1e-9:
                self.draft['points'].append(target)
                if tool == 'arc3':
                    self.draft['end_ref'] = self._snap_reference(target)

    def box(self):
        """正在拖的选择框 → (起点, 现在的角), 没在拖是 None。框由界面画。"""
        return None if self._box is None else (tuple(self._box[0]), tuple(self._box[1]))

    def move(self, point, pixel, *, source_edge=None, source_face=None):
        self._raw, self._pixel = point, pixel
        if self._drag is not None:
            if 'dim' in self._drag:
                self.move_dimension(self._drag['dim'], point)
            else:
                self._move_drag(point, pixel)
            return
        if self._box is not None:
            self._box[1] = point
            return
        tool = self.tool
        if tool in ('offset', 'mirror'):
            self._move_copy(point, pixel)
            return
        if tool == 'tangent_arc':
            self._move_tangent_arc(point, pixel)
            return
        if tool == 'fillet':
            self._move_fillet(point, pixel)
            return
        if tool in ('trim', 'extend'):
            self.cursor, self.snapped, self.snap_kind = None, False, ''
            if self._trim_sweep is not None:
                self._move_trim_sweep(point)
            else:
                self.hover = self._curve_edit_pick(point, pixel)
            return
        if tool in ('select', 'dimension', 'convert'):
            self.cursor, self.snapped, self.snap_kind = None, False, ''
            self.hover = self._shape_at(point, pixel) if tool != 'convert' else None
            self.hover_edge = (self.hover, self._side_at(self.hover, point)) \
                if tool == 'select' and self.hover is not None and self.shapes[self.hover]['type'] == 'rect' else None
            found = self._point_at(point, pixel) if tool == 'select' else None
            self.hover_point = dict(handles(self.shapes[found[0]]))[found[1]] if found else None     # 选择时停在端点上: 那个点亮
            busy = self.operation is not None and self.operation['kind'] == 'dimension'
            self.hover_dim = self._dim_at(point, pixel) if tool in ('select', 'dimension') and not busy else None
            if self.hover_dim is not None:          # 停在放下的尺寸上: 只亮这个尺寸 (光标变成四向箭头, 能拖)
                self.hover, self.hover_edge, self.hover_point = None, None, None
            self._reference_hover = self._reference_at(point, pixel, source_edge) if tool == 'convert' else None
            self._reference_face_hover = tuple(self.reference_edges[edge] for edge in self.reference_faces.get(source_face, ())
                                               if edge in self.reference_edges)
            if tool == 'dimension':
                self._dim_follow(point)
                pick = self._dim_hover = self._dimension_pick(point, pixel)     # 停在端点 / 圆心上: 亮出那个点, 表示点下去选的是点
                if pick is not None and (pick[1] is not None or self.shapes[pick[0]]['type'] == 'point'):
                    self.cursor, self.snapped = self._dim_spot(*pick), True
            return
        self.cursor = self.snap(point, pixel)
        if self.draft is not None:
            self.draft['cursor'] = self.cursor
            self._track_sweep()

    def release(self, point, pixel, *, box_project=None):
        press, self._press = self._press, None
        self._click = (point, pixel)
        # 选择工具下原地点了一下 (没拖动) 并且有东西选中着: 界面在旁边弹出小工具条
        self.clicked = bool(self.tool == 'select' and self.operation is None and press is not None and self.selection
                            and _distance(point, press) <= DRAG_PIXELS * pixel)
        if self.tool == 'trim' and self._trim_sweep is not None:
            self._release_trim_sweep(point)
            return
        if self._drag is not None:
            drag, self._drag = self._drag, None
            base = drag['base']
            # 整个矩形选中着时在它的边上单击 (没拖动): 改成只选这条边
            if drag['handle'] is None and press is not None and _distance(point, press) <= DRAG_PIXELS * pixel \
                    and self.selection == [base] and self.shapes[base]['type'] == 'rect' and not geometry_linked(self.shapes[base]):
                self.edge = (base, self._side_at(base, point))
            return
        if self._box is not None:
            self.clicked = False
            self._finish_box(point, pixel, box_project)
            return
        # 按住拖出矩形 / 圆 / 多边形: 松开时离起点够远就直接完成 (不用再点第二下)
        if self.tool in DRAG_TOOLS and self.draft is not None and press is not None \
                and _distance(point, press) > DRAG_PIXELS * pixel:
            self._raw, self._pixel = point, pixel
            self.cursor = self.snap(point, pixel)
            self.draft['cursor'] = self.cursor
            self._commit(self.cursor)

    def double_click(self, point=None, pixel=None):
        if point is not None and self.tool in ('select', 'dimension') and self.operation is None:
            number = self._dim_at(point, pixel)
            if number is not None:
                self.select_relation(f'dim:{number}')
                return self.relation
        if self.tool in CHAIN_TOOLS:
            self.draft = None
        elif self.tool in SPLINE_TOOLS and self.draft is not None:
            self._commit_spline(closed=False)
        elif self.relation and self.relation.startswith('dim:'):
            return self.relation
        elif self.tool == 'select' and self.hover is not None:
            self.selection, self.edge = geom.chain_of(self.shapes, self.hover), None       # 双击矩形的边 = 选整个矩形

    def key(self, name):
        """→ 这个按键有没有被草图用掉。"""
        if self.tool == 'convert' and name == 'enter':
            self.set_tool('select')
            return True
        if self.tool == 'offset' and name == 'enter' and self.draft is not None and self.derivation_pick is None:
            self._commit_offset()
            return True
        if self.relation and name in ('delete', 'escape'):     # 点中了一个几何关系小图标: Delete 删它, Esc 放开它
            if name == 'delete':
                self.delete_relation()
            self.relation = None
            return True
        if name == 'escape':
            if self._cancel_trim_sweep():
                return True
            if self._box is not None:
                self._box, self._press = None, None
                return True
            if self.tool == 'fillet' and self._fillet_first is not None:
                self._cancel_fillet_pick()
                return True
            if self.operation is not None:
                self.cancel_operation()
                return True
            if self.draft is not None:
                if self.tool == 'tangent_arc':
                    self.set_tool('line' if self.draft['line_chain'] is not None else 'tangent_arc')
                    self.cursor, self.hover_point = None, None
                    return True
                self.draft = None
                if self.tool == 'offset':
                    self.selection, self.hover, self.cursor = [], None, None
                return True
            if self.tool != 'select':
                self.set_tool('select')
                return True
            if self.selection:
                self.selection = []
                self.relation_picks.clear()
                return True
            return False
        if name == 'enter' and self.draft is not None and self.tool in CHAIN_TOOLS + SPLINE_TOOLS:
            if self.tool in SPLINE_TOOLS:
                self._commit_spline(closed=False)
            self.draft = None
            return True
        if name == 'delete' and self.tool == 'offset':
            return True
        if name == 'delete' and self._edge() is not None:
            index, side = self._edge()
            rect = self.shapes[index]
            corners = geom.vertices(rect)
            rest = [self._line(corners[number], corners[(number + 1) % 4], bool(rect.get('construction')))
                    for number in range(4) if number != side]
            self.shapes = [shape for number, shape in enumerate(self.shapes) if number != index] + rest
            self._forget_shapes([index])
            self.selection, self.hover, self.edge = [], None, None
            self._refresh_derivations()
            return True
        if name == 'delete' and self.selection:
            removed = self._chain_scope(self.selection)
            self._forget_shapes(removed)
            self.shapes = [shape for index, shape in enumerate(self.shapes) if index not in removed]
            self.selection, self.hover = [], None
            self._refresh_derivations()
            return True
        return False
