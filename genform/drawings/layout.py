"""排版: 视图摆在哪、图纸和视图坐标换算、自动标注尺寸, 合成图纸上要画的东西。"""
from __future__ import annotations

import math
import numpy as np

from .. import i18n
from ..drawing_views import clip_segment
from .common import GAP, MARGIN, number, OFFSET, PROJECTIONS, scale_text, SCALES, SHEETS, TEXT, TITLE, VIEWS
from .dimensions import LEADER_GAP, arc_angle, leader_elbow


class LayoutMixin:
    """排版 (工程图的一部分)。"""

    # ---- 排版 ----
    def _shown(self, paper=None):
        if not self._data or (paper is None and not self._is_model_page()):
            return []
        paper = paper or self._paper
        return [name for name in (*paper.views, *paper.derived) if name in self._data['views']]

    def _grid(self, scale, shown, paper):
        """按这个比例排: → (各视图的中心和比例, 排不排得下)。"""
        width, height = SHEETS[paper.size]
        boxes = {name: self._data['views'][name]['box'] for name in shown}
        size = {name: (box[2] - box[0], box[3] - box[1]) for name, box in boxes.items()}

        side = 1 if paper.projection == 'first' else -1
        slots = {'front': (0, 0), 'top': (0, side), 'bottom': (0, -side),
                 'left': (side, 0), 'right': (-side, 0), 'back': (2, 0)}
        cells = {name: slots[name] for name in shown if name != 'iso'}
        if 'iso' in size:
            cells['iso'] = tuple(max(1, *axis) for axis in zip(*cells.values())) if cells else (0, 0)
        columns, rows = {}, {}
        for name, (column, row) in cells.items():
            span, height_used = (70.0, 55.0 + TITLE[1]) if name == 'iso' else (value * scale for value in size[name])
            columns[column] = max(columns.get(column, 0.0), span)
            rows[row] = max(rows.get(row, 0.0), height_used)

        def total(extents):
            return sum(extents.values()) + GAP * (len(extents) - 1)

        def centers(extents, start):
            result = {}
            for key, extent in sorted(extents.items()):
                result[key] = start + extent / 2
                start += extent + GAP
            return result

        across, down = total(columns), total(rows)
        room = (width - 2 * MARGIN - 36.0, height - 2 * MARGIN - 30.0)
        xs = centers(columns, (width - across) / 2 + 6.0)
        ys = centers(rows, (height - down) / 2)
        placed = {}
        for name, (column, row) in cells.items():
            cy, own = ys[row], scale
            if name == 'iso':
                own = min(scale, columns[column] / max(size[name][0], 1e-9),
                          (rows[row] - TITLE[1]) / max(size[name][1], 1e-9))
                cy -= TITLE[1] / 2
            placed[name] = [xs[column], cy, own]
        return placed, across <= room[0] and down <= room[1]

    def _layout(self, paper=None, *, interactive=True):
        active = set(self._shown(paper))
        shown = [name for name, _ in VIEWS if name in active]
        if not shown:
            return {}, 1.0
        paper = paper or self._paper
        if paper.scale > 0:
            scale = paper.scale
            placed, _ = self._grid(scale, shown, paper)
        else:
            for scale in SCALES:            # 自动: 排得下的最大的那个标准比例
                placed, fits = self._grid(scale, shown, paper)
                if fits:
                    break
        result = {}
        for name, place in placed.items():
            box = self._data['views'][name]['box']
            result[name] = (*place, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        for name, spec in paper.derived.items():
            if name in self._data['views']:
                result[name] = self._view_place(spec, self._data['views'][name]['box'], scale)
        drag = self._drag if interactive else None
        for name, (cx, cy, own, bx, by) in result.items():
            dx, dy = paper.offsets.get(name, (0.0, 0.0))
            if drag is not None and drag['kind'] == 'view' and drag['target'] == name and drag['preview'] is not None:
                dx, dy = drag['preview']
            result[name] = (cx + dx, cy + dy, own, bx, by)
        return result, scale

    @staticmethod
    def _to_sheet(place, point):
        cx, cy, scale, bx, by = place
        return cx + (point[0] - bx) * scale, cy - (point[1] - by) * scale

    @staticmethod
    def _to_view(place, x, y):
        cx, cy, scale, bx, by = place
        return bx + (x - cx) / scale, by - (y - cy) / scale

    def _linear(self, out, place, dim, kind='thin'):
        """一个线性尺寸 (视图坐标里的 a、b 两点) → 界线、尺寸线、箭头、数字。返回数字的位置。"""
        a, b = self._to_sheet(place, dim['a']), self._to_sheet(place, dim['b'])
        mode = dim['mode']
        if mode == 'h':
            level = self._to_sheet(place, (0.0, dim['at']))[1]
            first, second = (a[0], level), (b[0], level)
            value = abs(dim['b'][0] - dim['a'][0])
        elif mode == 'v':
            level = self._to_sheet(place, (dim['at'], 0.0))[0]
            first, second = (level, a[1]), (level, b[1])
            value = abs(dim['b'][1] - dim['a'][1])
        else:
            along = np.array([b[0] - a[0], b[1] - a[1]])
            length = float(np.hypot(*along)) or 1.0
            normal = np.array([-along[1], along[0]]) / length * dim['at'] * place[2]
            first, second = (a[0] + normal[0], a[1] + normal[1]), (b[0] + normal[0], b[1] + normal[1])
            value = math.hypot(dim['b'][0] - dim['a'][0], dim['b'][1] - dim['a'][1])
        for start, end in ((a, first), (b, second)):          # 界线: 离图形留 1 mm, 越过尺寸线 2 mm
            reach = math.hypot(end[0] - start[0], end[1] - start[1])
            if reach > 1e-6:
                ux, uy = (end[0] - start[0]) / reach, (end[1] - start[1]) / reach
                out['lines'].append((kind, [(start[0] + ux * min(1.0, reach), start[1] + uy * min(1.0, reach)),
                                            (end[0] + ux * 2.0, end[1] + uy * 2.0)]))
        span = math.hypot(second[0] - first[0], second[1] - first[1])
        if span < 1e-6:
            return first
        ux, uy = (second[0] - first[0]) / span, (second[1] - first[1]) / span
        if span >= 9.0:                     # 够长: 箭头在里面朝外
            out['lines'].append((kind, [first, second]))
            out['arrows'] += [(first[0], first[1], -ux, -uy, kind), (second[0], second[1], ux, uy, kind)]
        else:                               # 太短: 箭头在外面朝里
            out['lines'].append((kind, [(first[0] - ux * 6, first[1] - uy * 6), (second[0] + ux * 6, second[1] + uy * 6)]))
            out['arrows'] += [(first[0], first[1], ux, uy, kind), (second[0], second[1], -ux, -uy, kind)]
        if ux < -1e-9 or (abs(ux) <= 1e-9 and uy > 0):      # 字要正着读: 朝右, 竖着的从下往上
            ux, uy = -ux, -uy
        angle = math.degrees(math.atan2(uy, ux))
        middle = ((first[0] + second[0]) / 2 + uy * 1.2, (first[1] + second[1]) / 2 - ux * 1.2)
        text = '?' if kind.startswith('broken') else number(value)
        out['texts'].append({'x': middle[0], 'y': middle[1], 'text': text, 'height': TEXT, 'align': 'c', 'angle': angle,
                             'kind': kind})
        return middle

    def _round(self, out, place, dim, kind='thin'):
        """直径 / 半径: 从圆上引一条线出来, 末端折一小段横线, 上面写 Ø / R。"""
        cx, cy = dim['c']
        radius = dim['r']
        elbow = leader_elbow(dim['c'], radius, dim['at'], LEADER_GAP / place[2])
        angle = math.atan2(elbow[1] - cy, elbow[0] - cx)
        refs = dim.get('refs')
        if refs and not kind.startswith('broken'):
            angle = arc_angle(angle, self._arc_spans.get(dim['view'], {}).get(refs[0], ()))
        edge = self._to_sheet(place, (cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
        at = self._to_sheet(place, elbow)
        reach = math.dist(edge, at)
        ux, uy = (edge[0] - at[0]) / reach, (edge[1] - at[1]) / reach
        side = 1.0 if elbow[0] >= cx else -1.0
        text = ('Ø' + number(dim['r'] * 2)) if dim.get('full', True) else ('R' + number(dim['r']))
        if kind.startswith('broken'):
            text = '?'
        shelf = (at[0] + side * (len(text) * TEXT * 0.72 + 2.0), at[1])
        out['lines'].append((kind, [edge, at, shelf]))
        out['arrows'].append((edge[0], edge[1], ux, uy, kind))
        out['texts'].append({'x': (at[0] + shelf[0]) / 2, 'y': at[1] - 1.2, 'text': text, 'height': TEXT, 'align': 'c', 'kind': kind})
        return (at[0] + shelf[0]) / 2, at[1] - 1.2

    def _dimension(self, out, place, dim, kind='thin'):
        return (self._round if dim['kind'] == 'round' else self._linear)(out, place, dim, kind)

    def _automatic(self, placed):
        """长、宽、高各标一次, 标在第一个看得出它的视图上。"""
        done, dims = set(), []
        for name, across, up in (('front', 'x', 'z'), ('top', 'x', 'y'), ('left', 'y', 'z'),
                                 ('right', 'y', 'z'), ('bottom', 'x', 'y'), ('back', 'x', 'z')):
            if name not in placed:
                continue
            box, gap = self._data['views'][name]['box'], OFFSET / placed[name][2]
            if across not in done and box[2] - box[0] > 1e-6:
                done.add(across)
                dims.append({'view': name, 'kind': 'linear', 'mode': 'h', 'a': (box[0], box[1]), 'b': (box[2], box[1]), 'at': box[1] - gap})
            if up not in done and box[3] - box[1] > 1e-6:
                done.add(up)
                dims.append({'view': name, 'kind': 'linear', 'mode': 'v', 'a': (box[0], box[1]), 'b': (box[0], box[3]), 'at': box[0] - gap})
        return dims

    def compose(self):
        """排成一张图: {'size', 'paths', 'lines', 'arrows', 'texts', 'marks'} (见 view/sheet.paint_sheet)。"""
        if self._composed is None:
            self._composed = self._compose_page(self._page, interactive=True)
            self._placed, self._handles = self._composed['placed'], self._composed['handles']
        return self._composed

    def _page_size(self, page):
        return SHEETS[self._sheets[page if page < len(self._sheets) else 0].size]

    def _page_canvas(self, page):
        width, height = self._page_size(page)
        out = {'size': (width, height), 'placed': {}, 'handles': [], 'paths': [], 'lines': [], 'arrows': [], 'texts': [], 'marks': []}
        out['lines'].append(('frame', [(MARGIN, MARGIN), (width - MARGIN, MARGIN), (width - MARGIN, height - MARGIN),
                                       (MARGIN, height - MARGIN), (MARGIN, MARGIN)]))
        return out

    def _compose_page(self, page, *, interactive=False):
        out = self._page_canvas(page)
        if page < len(self._sheets):
            self._compose_model_page(out, page, interactive=interactive)
        else:
            self._draw_title(out, self._sheets[0])
            self._draw_bill(out, page)
        self._draw_page_number(out, page)
        return out

    def _compose_model_page(self, out, page, *, interactive):
        paper = self._sheets[page]
        placed, scale = self._layout(paper, interactive=interactive)
        out['placed'] = placed
        for name, place in placed.items():
            visible, hidden = self._paths[name]
            out['paths'].append((name, self._view_transform(place), visible, hidden if paper.hidden and name != 'iso' else None))
            if paper.centers and name != 'iso':
                spec = paper.derived.get(name, {})
                for x, y, radius, full in self._data['views'][name]['circles'][:300]:
                    if full:
                        reach = radius + 2.5 / place[2]
                        for line in (((x - reach, y), (x + reach, y)), ((x, y - reach), (x, y + reach))):
                            if spec.get('kind') == 'detail':
                                line = clip_segment(*line, spec['crop'], spec['radius'])
                            if line:
                                out['lines'].append(('center', [self._to_sheet(place, point) for point in line]))
        self._draw_view_marks(out, placed, scale, paper, interactive=interactive)
        if paper.auto:
            for dim in self._automatic(placed):
                self._dimension(out, placed[dim['view']], dim)
        drag = self._drag if interactive else None
        selected = self._selected if interactive else -1
        for index, dim in enumerate(paper.dims):
            if dim['view'] in placed:
                if drag is not None and drag['kind'] == 'dimension' and drag['target'] == index and drag['preview'] is not None:
                    dim = drag['preview']
                kind = 'select' if index == selected else 'thin'
                if index in paper.broken:
                    kind = 'broken_select' if index == selected else 'broken'
                spot = self._dimension(out, placed[dim['view']], dim, kind)
                if interactive:
                    out['handles'].append((index, spot[0], spot[1]))
        if interactive and self._draft is not None and self._draft['view'] in placed:
            place, draft = placed[self._draft['view']], self._draft
            if draft.get('kind') == 'round' or 'mode' in draft:
                self._dimension(out, place, draft, 'draft')
            elif self._mark is not None:
                out['lines'].append(('draft', [self._to_sheet(place, draft['a']), self._mark]))
            out['marks'].extend(self._to_sheet(place, draft[key]) for key in ('a', 'b') if key in draft)
        if interactive and self._mark is not None and self._tool:
            out['marks'].append(self._mark)
        self._draw_title(out, paper, scale if placed else None)
        if not page:
            self._draw_bill(out, page, interactive=interactive)
        self._draw_balloons(out, placed, paper, interactive=interactive)
        if interactive and not placed and not (not page and self._has_model_bill()):
            width, height = out['size']
            hint = '正在投影…' if self._running else (self._error or ('在左边开启要显示的视图' if self._data else '在左边选择要出图的零件或装配体'))
            out['texts'].append({'x': width / 2, 'y': height / 2, 'text': i18n.tr(hint), 'height': 6.0, 'align': 'c'})

    def _draw_title(self, out, paper, scale=None):
        width, height = out['size']
        tr = i18n.tr
        # 标题栏: 右下角贴着图框
        x0, y0 = width - MARGIN - TITLE[0], height - MARGIN - TITLE[1]
        row = TITLE[1] / 4
        out['lines'].append(('frame', [(x0, height - MARGIN), (x0, y0), (width - MARGIN, y0)]))
        for start, end in (((x0 + 70, y0), (x0 + 70, y0 + TITLE[1])), ((x0, y0 + 2 * row), (x0 + 70, y0 + 2 * row)),
                           ((x0, y0 + 3 * row), (x0 + 70, y0 + 3 * row)), ((x0 + 70, y0 + row), (x0 + 140, y0 + row)),
                           ((x0 + 70, y0 + 2 * row), (x0 + 140, y0 + 2 * row)), ((x0 + 70, y0 + 3 * row), (x0 + 140, y0 + 3 * row)),
                           ((x0 + 16, y0 + 2 * row), (x0 + 16, y0 + TITLE[1])), ((x0 + 86, y0), (x0 + 86, y0 + 3 * row)),
                           ((x0 + 105, y0), (x0 + 105, y0 + row)), ((x0 + 121, y0), (x0 + 121, y0 + row))):
            out['lines'].append(('thin', [start, end]))

        def write(x, y, text, size=3.0, align='l'):
            if text:
                out['texts'].append({'x': x0 + x, 'y': y0 + y, 'text': str(text), 'height': size, 'align': align})
        title = self._title
        write(35, row + 2.2, title['name'] or tr('未命名装配体' if self._assembly_source() else '未命名零件'), 5.0, 'c')
        for line, (label, value) in enumerate((('材料', title['material']), ('图号', title['number']))):
            write(2, (line + 3) * row - 2.5, tr(label))
            write(18, (line + 3) * row - 2.5, value)
        if scale:
            write(72, row - 2.5, tr('比例'))
            write(95.5, row - 2.5, scale_text(scale), 3.0, 'c')
        write(107, row - 2.5, tr('图纸'))
        write(130.5, row - 2.5, paper.size, 3.0, 'c')
        for line, (label, value) in enumerate((('设计', title['designer']), ('日期', title['date']))):
            write(72, (line + 2) * row - 2.5, tr(label))
            write(88, (line + 2) * row - 2.5, value)
        if scale:
            write(105, 4 * row - 2.5, tr(PROJECTIONS[paper.projection] + '　单位 mm'), 2.6, 'c')

    def _draw_page_number(self, out, page):
        count = self._page_count()
        name = self._sheets[page].name if page < len(self._sheets) else ''
        if count > 1 or name:
            label = i18n.tr('第 {} / {} 页').format(page + 1, count)
            if name:
                label += f'  ·  {name}'
            out['texts'].append(dict(x=MARGIN, y=out['size'][1] - 3.5,
                                     text=label, height=3.0, align='l'))
