"""图纸上的鼠标：选点和圆、放置尺寸、拖尺寸和视图。"""
from __future__ import annotations

import math
import numpy as np
from PySide6.QtCore import Slot

from ..drawing_views import VIEW_TOOLS
from .common import SHEETS
from .dimensions import LEADER_GAP, aligned_offset, arc_angle, leader_elbow, move_anchors


class MouseMixin:
    """图纸上的鼠标 (工程图的一部分)。"""

    # ---- 图纸上的鼠标 (view/sheet.SheetView 转过来的; 坐标是图纸上的毫米) ----
    def _view_at(self, x, y, slack=3.0, names=None):
        for name, place in reversed(self._placed.items()):
            if names is not None and name not in names:
                continue
            spec = self._paper.derived.get(name)
            if spec and spec['kind'] == 'detail':
                if math.dist((x, y), place[:2]) <= spec['radius'] * place[2] + slack:
                    return name
                continue
            box = self._data['views'][name]['box']
            half = ((box[2] - box[0]) * place[2] / 2 + slack, (box[3] - box[1]) * place[2] / 2 + slack)
            if abs(x - place[0]) <= half[0] and abs(y - place[1]) <= half[1]:
                return name
        return None

    def _snap(self, x, y, pixel, only=None):
        """最近的可吸点 → (视图, 坐标, 引用, 距离)。"""
        best, limit = None, 10.0 * pixel
        for name, place in self._placed.items():
            if name == 'iso' or (only and name != only) or not len(self._snaps.get(name, ())):
                continue
            target = np.array(self._to_view(place, x, y))
            gaps = np.hypot(*(self._snaps[name] - target).T) * place[2]
            index = int(np.argmin(gaps))
            if gaps[index] < limit:
                point, ref = self._data['views'][name]['snaps'][index]
                limit = float(gaps[index])
                best = name, point, ref, limit
        return best

    def _circle_at(self, x, y, pixel, only=None):
        best, limit = None, 6.0 * pixel
        for name, place in self._placed.items():
            if name == 'iso' or (only and name != only):
                continue
            px, py = self._to_view(place, x, y)
            view = self._data['views'][name]
            for row, ref, arcs in zip(view['circles'], view['circle_refs'], view['arcs']):
                cx, cy, radius, full = row
                reach = math.hypot(px - cx, py - cy)
                if abs(reach - radius) * place[2] >= limit or radius <= 0 or reach < 1e-9:
                    continue
                angle = math.atan2(py - cy, px - cx)
                angle = angle if full else arc_angle(angle, arcs)
                rim = cx + radius * math.cos(angle), cy + radius * math.sin(angle)
                gap = math.dist((px, py), rim) * place[2]
                if gap < limit:
                    best, limit = (name, row, ref, rim, gap), gap
        return best

    def _aim(self, draft, x, y):
        """两个点都点好了, 鼠标在 (x, y): 尺寸往哪边标 — 上下拉出去是水平尺寸, 左右拉出去是竖直尺寸, 留在中间是斜着量。"""
        px, py = self._to_view(self._placed[draft['view']], x, y)
        (ax, ay), (bx, by) = draft['a'], draft['b']
        beyond_y = max(min(ay, by) - py, py - max(ay, by), 0.0)
        beyond_x = max(min(ax, bx) - px, px - max(ax, bx), 0.0)
        if beyond_y > 0 and beyond_y >= beyond_x and abs(bx - ax) > 1e-6:
            return dict(draft, kind='linear', mode='h', at=py)
        if beyond_x > 0 and abs(by - ay) > 1e-6:
            return dict(draft, kind='linear', mode='v', at=px)
        if abs(bx - ax) <= 1e-6:
            return dict(draft, kind='linear', mode='v', at=px)
        if abs(by - ay) <= 1e-6:
            return dict(draft, kind='linear', mode='h', at=py)
        offset = aligned_offset(draft['a'], draft['b'], px - ax, py - ay)
        return dict(draft, kind='linear', mode='a', at=offset)

    def _aim_round(self, draft, x, y):
        place = self._placed[draft['view']]
        at = self._to_view(place, x, y)
        if math.dist(at, draft['c']) <= 1e-9:
            at = draft['at']
        return dict(draft, at=leader_elbow(draft['c'], draft['r'], at, LEADER_GAP / place[2]))

    def _dimension_hit(self, x, y, pixel):
        draft = self._draft
        edit = self._paper.dims[self._edit_dim] if self._edit_dim >= 0 else None
        only = (draft or edit or {}).get('view')
        if edit is not None and edit['kind'] == 'round':
            return None, self._circle_at(x, y, pixel, only)
        point = self._snap(x, y, pixel, only)
        circle = self._circle_at(x, y, pixel) if draft is None and edit is None else None
        return (None, circle) if circle and (point is None or circle[-1] < point[-1]) else (point, None)

    def hover(self, x, y, pixel):
        if not self._is_model_page() or self._tool == 'auto_balloon':
            return
        if self._tool == 'balloon':
            self._hover_balloon(x, y, pixel)
            return
        if self._tool in VIEW_TOOLS:
            self._hover_view_tool(x, y, pixel)
            return
        if not self._tool or not self._placed or self._running or self._error:
            return
        draft = self._draft
        if draft is not None and draft.get('kind') == 'round':
            self._draft = self._aim_round(draft, x, y)
        elif draft is not None and 'b' in draft:
            self._draft = self._aim(draft, x, y)
            self._mark = None
        else:
            point, circle = self._dimension_hit(x, y, pixel)
            if point:
                self._mark = self._to_sheet(self._placed[point[0]], point[1])
            elif circle:
                self._mark = self._to_sheet(self._placed[circle[0]], circle[3])
            else:
                self._mark = (x, y) if draft else None
        self._redraw()

    def click(self, x, y, pixel):
        if not self._is_model_page():
            return
        self.compose()
        if not self._placed and not (self._page == 0 and self._has_model_bill()):
            return
        if self._tool == 'auto_balloon':
            self._click_auto_balloon(x, y, pixel)
            return
        if self._tool == 'balloon':
            self._click_balloon(x, y, pixel)
            return
        if self._tool in VIEW_TOOLS:
            self._click_view_tool(x, y, pixel)
            return
        if self._tool == 'dimension':
            if not self._running and not self._error:
                self._click_dimension(x, y, pixel)
            return
        if self._select_hit(*self._sheet_hit(x, y, pixel)):
            self._refresh()

    def _select_sheet(self, *, dim=-1, view=None, balloon=-1, bill=False):
        selection = dim, view, balloon, bill
        current = self._selected, self._selected_view, self._selected_balloon, self._bom_selected
        if current == selection:
            return False
        self._selected, self._selected_view, self._selected_balloon, self._bom_selected = selection
        return True

    def _select_hit(self, kind, target):
        return self._select_sheet(dim=target if kind == 'dimension' else -1,
                                  view=target if kind == 'view' and target in self._paper.derived else None,
                                  balloon=target if kind == 'balloon' else -1, bill=kind == 'bom')

    def _sheet_hit(self, x, y, pixel):
        balloon = self._balloon_at(x, y, pixel)
        if balloon >= 0:
            return 'balloon', balloon
        if self._table_at(x, y):
            return 'bom', True
        dim = self._dimension_at(x, y, pixel)
        return ('dimension', dim) if dim >= 0 else ('view', self._view_at(x, y))

    def _dimension_at(self, x, y, pixel):
        nearest, limit = -1, 7.0 * max(pixel, 0.5)
        for index, hx, hy in reversed(self._handles):
            gap = math.hypot(hx - x, hy - y)
            if gap < limit:
                nearest, limit = index, gap
        return nearest

    def _click_dimension(self, x, y, pixel):
        draft = self._draft
        if draft is not None and (draft.get('kind') == 'round' or 'b' in draft):
            placed = self._aim_round(draft, x, y) if draft.get('kind') == 'round' else self._aim(draft, x, y)
            self._checkpoint()
            self._paper.dims.append(placed)
            self._draft, self._mark = None, None
            self._touch()
            return
        point, circle = self._dimension_hit(x, y, pixel)
        if circle:
            name, row, ref, rim, _ = circle
            if self._edit_dim >= 0:
                self._relink([row], [ref])
                return
            cx, cy, radius, full = row
            self._draft = {'view': name, 'kind': 'round', 'c': [cx, cy], 'r': radius, 'full': full, 'at': list(rim), 'refs': [ref]}
        elif point:
            name, coords, ref, _ = point
            if draft is None:
                self._draft = {'view': name, 'a': list(coords), 'refs': [ref]}
            elif list(coords) != draft['a']:
                refs = [*draft['refs'], ref]
                if self._edit_dim >= 0:
                    self._relink([draft['a'], coords], refs)
                    return
                self._draft = dict(draft, b=list(coords), refs=refs)
        else:
            self.app.notice.emit(self._dimension_hint())
            return
        self._mark = None
        self._refresh()

    def _dimension_hint(self):
        if not self._tool:
            return ''
        if self._tool == 'auto_balloon':
            return ('按回车放置气泡，或点另一张视图；Esc 取消' if self._auto_balloon_ready()
                    else '点一张装配视图，预览自动排好的气泡')
        if self._tool == 'balloon':
            return self._balloon_hint()
        if self._tool in VIEW_TOOLS:
            return self._view_tool_hint()
        draft = self._draft
        if self._edit_dim >= 0:
            if self._paper.dims[self._edit_dim]['kind'] == 'round':
                return '请选原视图里的圆或圆弧'
            return '请选原视图里的第一个点' if draft is None else '点同一视图里的第二个点'
        if draft is None:
            return '点第一个点（线的端点、圆心），或者点一个圆标直径'
        if draft.get('kind') == 'round' or 'b' in draft:
            return '移动鼠标选标在哪一边，点一下放下'
        return '点同一视图里的第二个点'

    def _can_reselect(self):
        dims = self._paper.dims
        return (self._is_model_page() and not self._tool and not self._running and not self._error and self._projection_stamp is not None
                and self._drag is None
                and 0 <= self._selected < len(dims) and dims[self._selected]['view'] in self._shown())

    @Slot()
    def reselectSelected(self):
        if self._can_reselect():
            self._edit_dim, self._tool = self._selected, 'dimension'
            self._draft, self._mark = None, None
            self._refresh()

    def _relink(self, targets, refs):
        updated = move_anchors(self._paper.dims[self._edit_dim], targets)
        if updated is None:
            self.app.notice.emit('这两个点在原尺寸方向上重合，请换一个点')
            return
        self._checkpoint()
        self._paper.dims[self._edit_dim] = dict(updated, refs=refs)
        self._edit_dim, self._tool, self._draft, self._mark = -1, '', None, None
        self._touch()

    def cancel(self):
        """右键或 Esc：先取消拖动或未完成的标注。"""
        if self._drag is not None:
            return self.drag_done(self._drag, commit=False)
        if self._edit_dim >= 0:
            self._edit_dim, self._tool, self._draft, self._mark = -1, '', None, None
        elif self._tool == 'auto_balloon':
            self._tool, self._auto_balloon_draft = '', None
        elif self._tool == 'balloon':
            if self._balloon_draft is None:
                self._tool, self._edit_balloon = '', -1
            self._balloon_draft, self._mark = None, None
        elif self._view_draft is not None:
            self._cancel_view_draft()
            self._tool = ''
        elif self._draft is not None:
            self._draft, self._mark = None, None
        elif self._tool:
            self._tool, self._mark = '', None
        elif not self._select_sheet():
            return False
        self._refresh()
        return True

    @Slot()
    def deleteSelected(self):
        if not self._is_model_page() or self._tool or self._running:
            return
        paper = self._paper
        if 0 <= self._selected < len(paper.dims):
            self._checkpoint()
            del paper.dims[self._selected]
            self._selected = -1
            self._touch()
        elif 0 <= self._selected_balloon < len(paper.balloons):
            self._checkpoint()
            del paper.balloons[self._selected_balloon]
            self._selected_balloon = -1
            self._touch()
        elif self._bom_selected:
            self.toggleBill()
        elif self._selected_view in paper.derived:
            self._delete_view()

    @Slot()
    def clearDimensions(self):
        if self._is_model_page() and self._paper.dims:
            self._checkpoint()
            self._paper.dims, self._selected = [], -1
            if self._edit_dim >= 0:
                self._edit_dim, self._tool, self._draft, self._mark = -1, '', None, None
            self._touch()

    def grab_at(self, x, y, pixel):
        if not self._is_model_page() or self._tool or self._running:
            return None
        self.compose()
        kind, target = self._sheet_hit(x, y, pixel)
        if target is None:
            return None
        self._drag = {'kind': kind, 'target': target, 'preview': None}
        return self._drag

    def _drag_dimension(self, dim, dx, dy):
        scale = self._placed[dim['view']][2]
        across, up = dx / scale, -dy / scale
        if dim['kind'] == 'round':
            gap = LEADER_GAP / scale
            elbow = leader_elbow(dim['c'], dim['r'], dim['at'], gap)
            aim = [elbow[0] + across, elbow[1] + up]
            at = leader_elbow(dim['c'], dim['r'], aim, gap)
            changed = math.dist(elbow, at) > 1e-9
        else:
            mode = dim['mode']
            step = up if mode == 'h' else across if mode == 'v' else aligned_offset(dim['a'], dim['b'], across, up)
            at = dim['at'] + step
            changed = abs(step) > 1e-9
        return dict(dim, at=at) if changed else None

    def drag(self, grab, dx, dy):
        if grab is not self._drag:
            return
        paper = self._paper
        kind, target = grab['kind'], grab['target']
        if kind == 'view':
            across, down = paper.offsets.get(target, (0.0, 0.0))
            grab['preview'] = [across + dx, down + dy] if dx or dy else None
        elif kind == 'bom':
            origin = self._table_place()
            spot = self._table_place((origin[0] + dx, origin[1] + dy))
            grab['preview'] = spot if spot != origin else None
        elif kind == 'balloon':
            size = SHEETS[paper.size]
            origin = self._balloon_spot(paper.balloons[target]['at'], size)
            spot = self._balloon_spot((origin[0] + dx, origin[1] + dy), size)
            grab['preview'] = spot if spot != origin else None
        else:
            grab['preview'] = self._drag_dimension(paper.dims[target], dx, dy)
        if kind != 'view' and self._select_hit(kind, target):
            self._refresh()
        else:
            self._redraw()

    def drag_done(self, grab, *, commit=True):
        if grab is None or grab is not self._drag:
            return False
        self._drag = None
        preview = grab['preview']
        if commit and preview is not None:
            self._checkpoint()
            paper = self._paper
            target = grab['target']
            if grab['kind'] == 'dimension':
                paper.dims[target] = preview
            elif grab['kind'] == 'bom':
                self._bom_at = preview
            elif grab['kind'] == 'balloon':
                paper.balloons[target]['at'] = preview
            elif any(preview):
                paper.offsets[target] = preview
            else:
                paper.offsets.pop(target, None)
            self._touch()
        elif preview is not None or self._selected >= 0 or self._selected_balloon >= 0 or self._bom_selected:
            self._refresh()
        return True
