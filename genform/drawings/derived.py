"""用父视图定义剖切和局部范围，预览后放到图纸上。"""
from __future__ import annotations

import math
from uuid import uuid4

from PySide6.QtCore import Slot
from PySide6.QtGui import QTransform

from .. import drawing_views as specs, i18n
from . import view_marks
from .common import MARGIN, SHEETS, VIEWS, scale_text


class DerivedMixin:
    def _can_derive(self):
        return (self._is_model_page() and not self._running and not self._error and self._projection_stamp is not None
                and any(name in specs.PARENTS for name in self._shown()))

    def _cancel_view_draft(self):
        if self._view_draft is not None and 'spec' in self._view_draft and self._running:
            self._ticket += 1
            self._running = False
        self._view_draft = None

    def _view_tool_hint(self):
        draft = self._view_draft or {}
        if 'geometry' in draft:
            return '移动预览，再点一下放置；Esc 取消'
        if self._running:
            return '正在生成视图预览…'
        if self._tool == specs.OFFSET_TOOL:
            count = len(draft.get('points', ()))
            if count == 0:
                return '在正投影视图里点折线的起点'
            if count == 1:
                return '点第一段的终点，定下剖视方向'
            if count == 2:
                return '点垂直转弯的位置'
            if count % 2:
                return '点下一条平行剖切段的终点'
            return '按回车预览剖视图' if count >= specs.MAX_SECTION_POINTS else '继续点转弯，或按回车预览剖视图'
        if self._tool == 'section':
            return '在同一视图里点第二点，确定剖切方向' if 'first' in draft else '在正投影视图里点剖切线上的第一点'
        return '点第二点定下放大范围的半径' if 'first' in draft else '在正投影视图里点要放大的位置'

    def _derive_point(self, name, x, y, pixel, first=None):
        place = self._placed[name]
        hit = self._snap(x, y, pixel, name)
        coords = hit[1] if hit else self._to_view(place, x, y)
        if self._tool in ('section', specs.OFFSET_TOOL) and first is not None:
            dx, dy = (end - start for start, end in zip(first, coords))
            if abs(dy) < abs(dx) * 0.09:
                return coords[0], first[1]
            if abs(dx) < abs(dy) * 0.09:
                return first[0], coords[1]
        return coords

    def _offset_point(self, draft, sx, sy, pixel):
        path = draft['points']
        if len(path) == 1:
            return self._derive_point(draft['parent'], sx, sy, pixel, path[0])
        across, up = specs.offset_direction(*path[:2])
        coords = self._derive_point(draft['parent'], sx, sy, pixel)
        dx, dy = (end - start for start, end in zip(path[-1], coords))
        if len(path) % 2:
            advance = max(0.0, dx * across + dy * up)
            return path[-1][0] + advance * across, path[-1][1] + advance * up
        jog = dx * up - dy * across
        return path[-1][0] + jog * up, path[-1][1] - jog * across

    def _offset_ready(self):
        draft = self._view_draft or {}
        count = len(draft.get('points', ()))
        return (self._tool == specs.OFFSET_TOOL and count >= 4 and count % 2 == 0
                and 'spec' not in draft and self._can_derive())

    def _offset_undoable(self):
        draft = self._view_draft or {}
        return bool(self._tool == specs.OFFSET_TOOL and draft.get('points') and 'spec' not in draft and not self._running)

    @Slot()
    def undoOffsetPoint(self):
        if self._offset_undoable():
            draft = self._view_draft
            path = draft['points']
            path.pop()
            if path:
                draft['last'] = path[-1]
            else:
                self._view_draft = {'target': draft['target']} if 'target' in draft else None
            self._refresh()

    def _view_spec(self, draft, kind, scale):
        derived = self._paper.derived
        original = derived.get(draft.get('target'))
        label = original['label'] if original else specs.next_label(spec['label'] for spec in derived.values())
        return dict(kind=kind, parent=draft['parent'], label=label, scale=original['scale'] if original else scale,
                    center=draft['cursor'])

    @Slot()
    def previewOffsetSection(self):
        if not self._offset_ready():
            return
        if self._projection_stamp != self._part_stamp():
            self.app.notice.emit('源模型变了，请先重新投影')
            return
        draft = self._view_draft
        target = draft.get('target')
        spec = self._view_spec(draft, 'section', 0.0)
        spec.update(path=list(draft['points']), flip=bool(self._paper.derived.get(target, {}).get('flip')))
        self._preview_view(target or f'section-{uuid4().hex}', spec)

    def _hover_view_tool(self, x, y, pixel):
        draft = self._view_draft
        if not draft or 'first' not in draft:
            return
        draft['cursor'] = (x, y)
        if 'spec' not in draft:
            if 'points' in draft:
                if len(draft['points']) < specs.MAX_SECTION_POINTS:
                    draft['last'] = self._offset_point(draft, x, y, pixel)
            else:
                draft['last'] = self._derive_point(draft['parent'], x, y, pixel, draft['first'])
        self._redraw()

    def _click_view_tool(self, x, y, pixel):
        if not self._can_derive():
            return
        if self._projection_stamp != self._part_stamp():
            self.app.notice.emit('源模型变了，请先重新投影')
            return
        draft = self._view_draft or {}
        target = draft.get('target')
        paper = self._paper
        original = paper.derived.get(target)
        if 'geometry' in draft:
            width, height = SHEETS[paper.size]
            if not (MARGIN <= x <= width - MARGIN and MARGIN <= y <= height - MARGIN):
                self.app.notice.emit('请在图框内放置视图')
                return
            identifier = draft['id']
            self._checkpoint()
            paper.derived[identifier] = dict(draft['spec'], center=(x, y))
            paper.offsets.pop(identifier, None)
            self._view_errors.pop(identifier, None)
            self._take_view(identifier, draft['geometry'])
            self._selected_view, self._tool, self._view_draft = identifier, '', None
            self._touch()
            return
        if 'first' not in draft:
            allowed = (original['parent'],) if original else specs.PARENTS
            parent = self._view_at(x, y, names=allowed)
            if not parent:
                self.app.notice.emit(self._view_tool_hint())
                return
            start = self._derive_point(parent, x, y, pixel)
            self._view_draft = dict(draft, parent=parent, first=start, last=start, cursor=(x, y))
            if self._tool == specs.OFFSET_TOOL:
                self._view_draft['points'] = [start]
            self._refresh()
            return
        parent, start = draft['parent'], draft['first']
        if 'points' in draft:
            path = draft['points']
            if len(path) >= specs.MAX_SECTION_POINTS:
                self.app.notice.emit('按回车预览剖视图')
                return
            end = self._offset_point(draft, x, y, pixel)
            reach = math.dist(path[-1], end)
            if reach <= specs.TOL or reach * self._placed[parent][2] < 2.0 * pixel:
                self.app.notice.emit('折线需要向前或垂直延伸，请换一个点')
                return
            path.append(end)
            draft.update(last=end, cursor=(x, y))
            self._refresh()
            return
        end = self._derive_point(parent, x, y, pixel, start)
        reach = math.dist(start, end)
        if reach <= specs.TOL or reach * self._placed[parent][2] < 2.0 * pixel:
            self.app.notice.emit('第二点离第一点太近，请再选一个点')
            return
        scale = min(100.0, self._placed[parent][2] * 2) if self._tool == 'detail' else 0.0
        draft.update(last=end, cursor=(x, y))
        spec = self._view_spec(draft, self._tool, scale)
        if self._tool == 'section':
            spec.update(a=start, b=end, flip=bool(original and original['flip']))
        else:
            spec.update(crop=start, radius=reach)
        self._preview_view(target or f'{self._tool}-{uuid4().hex}', spec)

    def _preview_view(self, identifier, spec):
        draft = self._view_draft
        draft.update(id=identifier, spec=spec)
        for key in ('geometry', 'path'):
            draft.pop(key, None)

        def accept(view):
            if view is None:
                del draft['id'], draft['spec']
            else:
                draft['geometry'] = view
                draft['path'] = self._make_paths(view)[0]
        self._query_view(identifier, spec, accept)

    def _query_view(self, identifier, spec, accept):
        stamp = self._part_stamp()
        self._ticket += 1
        ticket = self._ticket
        self._running = True
        self._refresh()

        def done(result, error):
            if ticket != self._ticket:
                return
            self._running = False
            view = result['views'].get(identifier) if result else None
            if stamp != self._part_stamp():
                view, error = None, '源模型在投影时变了，请重新投影'
            if view is None:
                message = error or (result or {}).get('errors', {}).get(identifier, '无法生成这个视图')
                self.app.notice.emit(i18n.tr(message))
            accept(view)
            self._refresh()
        self._request_views([], {identifier: spec}, done)

    def _view_target(self):
        draft = self._view_draft or {}
        return draft.get('spec') if self._tool else self._paper.derived.get(self._selected_view)

    @Slot(str)
    def selectView(self, identifier):
        if self._is_model_page() and not self._tool and not self._running and identifier in self._paper.derived:
            self._select_sheet(view=identifier)
            self._refresh()

    @Slot()
    def redefineView(self):
        identifier = self._selected_view
        if self._can_derive() and not self._tool and identifier in self._paper.derived:
            original = self._paper.derived[identifier]
            self._tool = specs.OFFSET_TOOL if 'path' in original else original['kind']
            self._view_draft = {'target': identifier}
            self._refresh()

    @Slot()
    def flipSection(self):
        spec = self._view_target()
        if (not self._can_derive() or not spec or spec['kind'] != 'section'
                or self._projection_stamp != self._part_stamp()):
            return
        updated = dict(spec, flip=not spec['flip'])
        if self._tool:
            self._preview_view(self._view_draft['id'], updated)
            return
        identifier = self._selected_view
        paper = self._paper

        def accept(view):
            if view is not None:
                self._checkpoint()
                paper.derived[identifier] = dict(paper.derived[identifier], flip=updated['flip'])
                self._view_errors.pop(identifier, None)
                self._take_view(identifier, view)
                self._touch()
        self._query_view(identifier, updated, accept)

    @Slot(str)
    def setViewScale(self, text):
        spec = self._view_target()
        if spec is None or self._running:
            return
        try:
            scale = specs.finite(text)
        except (TypeError, ValueError):
            return
        if not 0 <= scale <= 100 or (not scale and spec['kind'] == 'detail') or scale == spec['scale']:
            return
        if self._tool:
            self._view_draft['spec'] = dict(spec, scale=scale)
            self._refresh()
        else:
            self._checkpoint()
            self._paper.derived[self._selected_view] = dict(spec, scale=scale)
            self._touch()

    def _delete_view(self):
        identifier = self._selected_view
        paper = self._paper
        self._checkpoint()
        del paper.derived[identifier]
        paper.offsets.pop(identifier, None)
        self._forget_view_geometry(identifier)
        paper.dims = [dim for dim in paper.dims if dim['view'] != identifier]
        paper.balloons = [balloon for balloon in paper.balloons if balloon['view'] != identifier]
        self._selected_view = None
        self._touch()

    @staticmethod
    def _view_place(spec, box, scale):
        return (*spec['center'], spec['scale'] or scale, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)

    @staticmethod
    def _view_transform(place):
        cx, cy, own, bx, by = place
        return QTransform().translate(cx, cy).scale(own, own).translate(-bx, by)

    def _view_cut_mark(self, out, place, path, flip, label='', kind='cut'):
        line = [self._to_sheet(place, point) for point in path]
        start, end = line[:2]
        distance = math.dist(start, end)
        if distance < 1e-8:
            return
        dx, dy = (finish - begin for begin, finish in zip(start, end))
        sign = -1 if flip else 1
        ux, uy = sign * dy / distance, -sign * dx / distance
        out['lines'].append((kind, line))
        for sx, sy in (line[0], line[-1]):
            out['arrows'].append((sx, sy, ux, uy, kind))
            if label:
                out['texts'].append(dict(x=sx - ux * 6, y=sy - uy * 6 + 1, text=label, height=3.0, align='c', kind=kind))

    def _view_guide(self, out, place, box, spec, kind):
        if spec['kind'] == 'section':
            path = (view_marks.offset_trace(spec['path'], box, place[2]) if 'path' in spec
                    else view_marks.trace(spec['a'], spec['b'], box, place[2]))
            self._view_cut_mark(out, place, path, spec['flip'], spec['label'], kind)
        else:
            cx, cy = self._to_sheet(place, spec['crop'])
            radius = spec['radius'] * place[2]
            out['lines'].append((kind, view_marks.circle((cx, cy), radius)))
            out['texts'].append(dict(x=cx + radius + 2, y=cy, text=spec['label'], height=3.0, align='l', kind=kind))

    def _view_decoration(self, out, place, spec, view, kind='thin'):
        cx, cy, scale, _, _ = place
        box = view['box']
        if spec['kind'] == 'detail':
            out['lines'].append(('draft' if kind == 'draft' else 'crop', view_marks.circle((cx, cy), spec['radius'] * scale)))
        for body, group in view.get('hatch', ()):
            rings = [[self._to_sheet(place, point) for point in loop] for loop in group]
            out['lines'].extend(('draft' if kind == 'draft' else 'hatch', segment)
                                for segment in view_marks.hatch(rings, out['size'], body, (cx, cy)))
        out['texts'].append(dict(x=cx, y=cy + (box[3] - box[1]) * scale / 2 + 7.0,
                                 text=f'{specs.caption(spec)}  {scale_text(scale)}', height=3.5, align='c', kind=kind))

    def _draw_view_marks(self, out, placed, scale, paper, *, interactive):
        for identifier, spec in paper.derived.items():
            parent = spec['parent']
            if parent in placed:
                kind = 'cut' if spec['kind'] == 'section' else 'crop'
                self._view_guide(out, placed[parent], self._data['views'][parent]['box'], spec,
                                 'broken' if identifier in self._view_errors else kind)
            if identifier in placed:
                self._view_decoration(out, placed[identifier], spec, self._data['views'][identifier],
                                      'select' if interactive and identifier == self._selected_view else 'thin')
        if not interactive:
            return
        draft = self._view_draft or {}
        if draft.get('parent') not in placed:
            return
        parent = draft['parent']
        place, box = placed[parent], self._data['views'][parent]['box']
        if 'spec' in draft:
            spec = draft['spec']
            self._view_guide(out, place, box, spec, 'draft')
            if 'geometry' in draft:
                view = draft['geometry']
                preview = self._view_place(dict(spec, center=draft['cursor']), view['box'], scale)
                out['preview'] = self._view_transform(preview), draft['path']
                self._view_decoration(out, preview, spec, view, 'draft')
        else:
            first, last = draft['first'], draft['last']
            if 'points' in draft:
                path = draft['points']
                out['marks'].extend(self._to_sheet(place, point) for point in path)
                out['lines'].append(('draft', [self._to_sheet(place, point) for point in (*path, last)]))
            else:
                out['marks'].append(self._to_sheet(place, first))
                if self._tool == 'section':
                    self._view_cut_mark(out, place, (first, last), False, kind='draft')
                elif math.dist(first, last) > specs.TOL:
                    out['lines'].append(('draft', view_marks.circle(self._to_sheet(place, first), math.dist(first, last) * place[2])))

    def _derived_state(self):
        tr = i18n.tr
        derived = self._paper.derived if self._is_model_page() else {}
        target = self._view_target()
        selected = self._selected_view in derived
        chosen = target['scale'] if target else 0.0
        scales = sorted(set(specs.VIEW_SCALES) | ({chosen} if chosen else set()), reverse=True) if target else []
        if target and target['kind'] == 'section':
            scales.insert(0, 0)
        parents = dict(VIEWS)
        return {'canDerive': self._can_derive(), 'canFlip': bool(target and target['kind'] == 'section' and self._can_derive()),
                'canPreviewOffset': self._offset_ready(), 'canUndoOffset': self._offset_undoable(),
                'derivedSelected': selected and not self._tool, 'showViewScale': target is not None,
                'viewScaleChoice': f'{chosen:g}',
                'viewScales': [{'id': f'{value:g}', 'title': scale_text(value) if value else tr('随图纸比例')}
                               for value in scales],
                'derived': [{'id': identifier, 'selected': identifier == self._selected_view,
                             'title': f'{tr("折线剖视图" if "path" in spec else specs.KINDS[spec["kind"]])} {specs.caption(spec)} · {tr(parents[spec["parent"]])}',
                             'error': tr(self._view_errors.get(identifier, ''))} for identifier, spec in derived.items()]}
