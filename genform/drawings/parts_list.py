"""图纸里的物料清单和气泡：按装配实例识别零件，只吸附可见轮廓。"""
from __future__ import annotations

import math
from collections import defaultdict
from itertools import accumulate
from unicodedata import east_asian_width

import numpy as np
from PySide6.QtCore import Slot
from PySide6.QtGui import QFont, QFontMetricsF, QGuiApplication

from .. import drawing_views, i18n
from ..view.sheet import ARROW_LENGTH, FONT
from . import balloon_layout, view_marks
from .balloon_layout import BALLOON_RADIUS, SIDES
from .common import MARGIN, SHEETS, TITLE


COLUMNS = (('序号', 17.0), ('名称', 57.0), ('规格', 37.0), ('材料', 33.0), ('数量', 17.0))
TABLE_WIDTH = sum(width for _, width in COLUMNS)
TABLE_TEXT, TABLE_ROW = 2.8, 6.0
TABLE_LINE, TABLE_GAP = 4.2, 4.0


def load_bill(data):
    try:
        table = data.get('bom', {})
        if not isinstance(table, dict):
            raise ValueError
        visible, position, separate = table.get('visible', False), table.get('at'), table.get('separate', False)
        limit = table.get('max_rows', 0)
        if not isinstance(visible, bool) or not isinstance(separate, bool) or type(limit) is not int or not 0 <= limit <= 99:
            raise ValueError
        return visible, drawing_views.point(position) if position is not None else None, separate, limit
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError('物料清单的数据不完整') from error


def _font_metrics():
    if isinstance(QGuiApplication.instance(), QGuiApplication):
        font = QFont(FONT)
        font.setPixelSize(100)
        return QFontMetricsF(font)


def _table_pages(rows, height, limit=0):
    metrics = _font_metrics()
    if metrics is not None:

        def measure(text):
            return metrics.horizontalAdvance(text) * TABLE_TEXT / 72
    else:
        def measure(text):
            return sum(4.0 if east_asian_width(letter) in 'WF' else 2.6 for letter in text)

    def wrap(value, room):
        lines, line = [], ''
        for letter in ' '.join(str(value).split()):
            if line and measure(line + letter) > room:
                lines.append(line.rstrip())
                line = ''
            if line or letter != ' ':
                line += letter
        return [*lines, line]

    def cells(row):
        return [wrap(value, width - 4) for value, (_, width) in zip(row, COLUMNS)]

    def row_height(lines):
        return TABLE_ROW + TABLE_LINE * (max(map(len, lines)) - 1)

    tr = i18n.tr
    head = cells(tr(label) for label, _ in COLUMNS)
    header = row_height(head), head
    overhead = TABLE_ROW + header[0]
    max_lines = 1 + math.floor((height - overhead - TABLE_ROW + 1e-8) / TABLE_LINE)
    pages, grid, used = [], [header], overhead
    for row in rows:
        lines = cells((row['number'], row['name'], row['spec'], tr(row['material']), row['count']))
        for start in range(0, max(map(len, lines)), max_lines):
            fragment = [column[start:start + max_lines] for column in lines]
            if start and not fragment[0]:
                fragment[0] = lines[0]
            span = row_height(fragment)
            if used + span > height + 1e-8 or (limit and len(grid) > limit):
                pages.append((grid, used))
                grid, used = [header], overhead
            grid.append((span, fragment))
            used += span
    pages.append((grid, used))
    return pages


def _text_boxes(items):
    metrics = _font_metrics()
    for item in items:
        if item.get('kind') in ('bom', 'balloon'):
            continue
        text, height = item['text'], item['height']
        factor = height / 72
        if metrics is None:
            width = height * sum(1.4 if east_asian_width(letter) in 'WF' else 0.95 for letter in text)
            top, bottom = -1.4 * height, 0.35 * height
        else:
            width = metrics.horizontalAdvance(text) * factor
            top, bottom = -metrics.ascent() * factor, metrics.descent() * factor
        left = -width * {'l': 0, 'c': 0.5, 'r': 1}[item.get('align', 'l')]
        angle = math.radians(item.get('angle', 0.0))
        cosine, sine = math.cos(angle), math.sin(angle)
        xs, ys = zip(*[(item['x'] + across * cosine - down * sine, item['y'] + across * sine + down * cosine)
                       for across in (left, left + width) for down in (top, bottom)])
        yield min(xs), min(ys), max(xs), max(ys)


class Outline:
    def __init__(self, segments):
        self.low = segments.min(axis=(0, 1))
        self.high = segments.max(axis=(0, 1))
        self.span = self.high - self.low
        self.starts = segments[:, 0]
        self.steps = segments[:, 1] - self.starts
        self.lengths = np.einsum('ij,ij->i', self.steps, self.steps)

    @classmethod
    def from_lines(cls, lines):
        segments = [(first, last) for line in lines for first, last in zip(line, line[1:]) if first != last]
        return cls(np.asarray(segments, dtype=float)) if segments else None

    def nearest(self, point, limit=math.inf):
        if np.any(point < self.low - limit) or np.any(point > self.high + limit):
            return None
        travel = np.clip(np.einsum('ij,ij->i', point - self.starts, self.steps) / self.lengths, 0, 1)
        hits = self.starts + travel[:, None] * self.steps
        gaps = np.hypot(*(hits - point).T)
        index = int(gaps.argmin())
        gap = float(gaps[index])
        return (tuple(hits[index].tolist()), gap) if gap <= limit else None

    def anchor(self, point):
        span = np.where(self.span > 0, self.span, 1.0)
        return np.clip((point - self.low) / span, 0, 1).tolist()

    def at(self, anchor):
        return self.nearest(self.low + self.span * anchor)[0]


class PartsListMixin:
    def _reset_annotations(self):
        self._bom_on, self._bom_at, self._bom_selected = False, None, False
        self._bom_separate = False
        self._bom_limit = 0
        self._bom_pages = None
        self._bom_numbers, self._outlines = {}, {}
        self._selected_balloon, self._edit_balloon, self._balloon_draft = -1, -1, None
        self._auto_balloon_draft = None
        self._auto_balloon_side, self._auto_balloon_instances = 'around', False

    def _take_bill(self, rows):
        self._bom_pages = None
        self._outlines = {}
        self._bom_numbers = {part: row['number'] for row in rows for part in row['parts']}

    def _link_balloons(self, paper):
        paper.balloon_links = [self._balloon_link(balloon) for balloon in paper.balloons]

    def _balloon_link(self, balloon):
        view, part = balloon['view'], balloon['part']
        outline = self._outlines.get(view, {}).get(part)
        return (self._bom_numbers[part], outline.at(balloon['anchor'])) if outline and part in self._bom_numbers else None

    def _can_bill(self):
        return bool(self._bom_numbers and not self._running and not self._error)

    def _can_balloon(self):
        return self._is_model_page() and self._can_bill() and any(self._outlines.get(view) for view in self._shown())

    @Slot()
    def toggleBill(self):
        if self._bom_on or self._can_bill():
            self._checkpoint()
            self._bom_on = not self._bom_on
            self._bom_selected = False
            self._touch()

    @Slot(bool)
    def setBillSeparate(self, separate):
        if self._bom_on and not self._running and self._bom_separate != separate:
            self._checkpoint()
            self._bom_separate = separate
            self._bom_selected = False
            self._touch()

    @Slot(int)
    def setBillRowLimit(self, limit):
        if self._bom_on and not self._running and 0 <= limit <= 99 and limit != self._bom_limit:
            self._checkpoint()
            self._bom_limit = limit
            self._bom_pages = None
            self._touch()

    def _bill_grids(self):
        if self._bom_pages is None:
            capacity = SHEETS[self._sheets[0].size][1] - 2 * MARGIN - TITLE[1] - TABLE_GAP
            self._bom_pages = _table_pages(self._data['bom'], capacity, self._bom_limit)
        return self._bom_pages

    def _table_grid(self, index=0):
        return self._bill_grids()[index]

    def _bill_page_count(self):
        return len(self._bill_grids()) - int(not self._bom_separate) if self._bom_on and self._bom_numbers else 0

    def _has_model_bill(self):
        return self._bom_on and bool(self._bom_numbers) and not self._bom_separate

    def _table_place(self, at=None, size=None):
        width, height = size or SHEETS[self._sheets[0].size]
        table_height = self._table_grid()[1]
        left, top = at or self._bom_at or (width - MARGIN - TABLE_WIDTH, MARGIN)
        return (max(MARGIN, min(left, width - MARGIN - TABLE_WIDTH)),
                max(MARGIN, min(top, height - MARGIN - TITLE[1] - TABLE_GAP - table_height)))

    def _table_at(self, sx, sy):
        if self._page or not self._has_model_bill():
            return False
        left, top = self._table_place()
        return left <= sx <= left + TABLE_WIDTH and top <= sy <= top + self._table_grid()[1]

    def _draw_bill(self, out, page, *, interactive=False):
        if page == 0 and not self._has_model_bill():
            return
        if page:
            left, top = (out['size'][0] - TABLE_WIDTH) / 2, MARGIN
            index = page - len(self._sheets) + int(not self._bom_separate)
        else:
            index = 0
            drag = self._drag if interactive else None
            preview = drag['preview'] if drag and drag['kind'] == 'bom' else None
            left, top = self._table_place(preview, out['size'])
        grid, height = self._table_grid(index)
        right, bottom = left + TABLE_WIDTH, top + height
        outline = 'select' if interactive and not page and self._bom_selected else 'bom'
        out['lines'].append((outline, [(left, top), (right, top), (right, bottom), (left, bottom), (left, top)]))
        out['texts'].append(dict(x=(left + right) / 2, y=top + 4.3, text=i18n.tr('物料清单'), height=TABLE_TEXT, align='c', kind='bom'))
        edges = list(accumulate((width for _, width in COLUMNS), initial=left))
        for edge in edges[1:-1]:
            out['lines'].append(('bom', [(edge, top + TABLE_ROW), (edge, bottom)]))
        top += TABLE_ROW
        for height, row in grid:
            out['lines'].append(('bom', [(left, top), (right, top)]))
            for coordinates, lines in zip(zip(edges, edges[1:]), row):
                for index, text in enumerate(lines):
                    if text:
                        out['texts'].append(dict(x=sum(coordinates) / 2, y=top + TABLE_LINE * (index + 1), text=text,
                                                 height=TABLE_TEXT, align='c', kind='bom'))
            top += height

    @staticmethod
    def _balloon_spot(at, size):
        inset = MARGIN + BALLOON_RADIUS
        return tuple(max(inset, min(value, span - inset)) for value, span in zip(at, size))

    def _balloon_at(self, sx, sy, pixel):
        paper = self._paper
        reach = max(BALLOON_RADIUS, min(9.0, 6.0 * pixel))
        for index, balloon in reversed(list(enumerate(paper.balloons))):
            if balloon['view'] in self._placed and math.dist(self._balloon_spot(balloon['at'], SHEETS[paper.size]), (sx, sy)) <= reach:
                return index
        return -1

    def _balloon_hit(self, sx, sy, pixel):
        limit = 6.0 * pixel
        name = self._view_at(sx, sy, slack=limit, names=self._outlines)
        if name is None:
            return None
        place = self._placed[name]
        point = self._to_view(place, sx, sy)
        hits = []
        for part, outline in self._outlines[name].items():
            hit = outline.nearest(point, limit / place[2])
            if hit and part in self._bom_numbers:
                flat, distance = hit
                hits.append((distance, part, flat, outline))
        hits.sort()
        if not hits or (len(hits) > 1 and (hits[1][0] - hits[0][0]) * place[2] <= pixel * 0.3 + 1e-8):
            return None
        _, part, flat, outline = hits[0]
        return dict(view=name, part=part, anchor=outline.anchor(flat)), self._to_sheet(place, flat)

    def _balloon_hint(self):
        if self._edit_balloon >= 0:
            return '点零件的可见轮廓，重选气泡的引线'
        if self._balloon_draft:
            return '移动气泡预览，再点一下放置；Esc 取消'
        return '点要编号的零件的可见轮廓'

    def _hover_balloon(self, sx, sy, pixel):
        if not self._can_balloon():
            return
        if self._balloon_draft:
            self._balloon_draft['at'] = (sx, sy)
        else:
            hit = self._balloon_hit(sx, sy, pixel)
            self._mark = hit[1] if hit else None
        self._redraw()

    def _click_balloon(self, sx, sy, pixel):
        if not self._can_balloon():
            return
        paper = self._paper
        if self._projection_stamp != self._part_stamp():
            self.app.notice.emit('源模型变了，请先重新投影')
            return
        if self._balloon_draft:
            width, height = SHEETS[paper.size]
            if not (MARGIN <= sx <= width - MARGIN and MARGIN <= sy <= height - MARGIN):
                self.app.notice.emit('请在图框内放置气泡')
                return
            self._checkpoint()
            paper.balloons.append(dict(self._balloon_draft, at=self._balloon_spot((sx, sy), (width, height))))
            self._balloon_draft = None
            self._touch()
            return
        hit = self._balloon_hit(sx, sy, pixel)
        if hit is None:
            self.app.notice.emit('请点一条能区分零件的可见轮廓线')
            return
        balloon, _ = hit
        self._mark = None
        if self._edit_balloon >= 0:
            index = self._edit_balloon
            self._checkpoint()
            paper.balloons[index] = dict(balloon, at=paper.balloons[index]['at'])
            self._edit_balloon, self._tool = -1, ''
            self._touch()
        else:
            self._balloon_draft = dict(balloon, at=(sx, sy))
            self._refresh()

    def _can_relink_balloon(self):
        return not self._tool and self._drag is None and self._selected_balloon >= 0 and self._can_balloon()

    @Slot()
    def relinkBalloon(self):
        if self._can_relink_balloon():
            self._edit_balloon, self._tool = self._selected_balloon, 'balloon'
            self._refresh()

    def _auto_balloon_groups(self, name):
        place = self._placed[name]
        instances = self._auto_balloon_instances
        paper = self._paper
        existing = {balloon['part'] if instances else link[0] for balloon, link in zip(paper.balloons, paper.balloon_links)
                    if link and balloon['view'] == name}
        groups = defaultdict(list)
        for part, outline in sorted(self._outlines[name].items()):
            number = self._bom_numbers.get(part)
            if number is None or (part if instances else number) in existing:
                continue
            first = self._to_sheet(place, (outline.low[0], outline.high[1]))
            last = self._to_sheet(place, (outline.high[0], outline.low[1]))

            def nearest(at, outline=outline):
                point = self._to_view(place, *at)
                return self._to_sheet(place, outline.nearest(point)[0])

            groups[number, part if instances else ''].append((part, (*first, *last), nearest))
        return [groups[key] for key in sorted(groups)]

    def _auto_balloon_room(self, name, sheet):
        width, height = sheet['size']
        bounds = {}
        for view, place in self._placed.items():
            left, low, right, high = self._data['views'][view]['box']
            bounds[view] = (*self._to_sheet(place, (left, high)), *self._to_sheet(place, (right, low)))
        target = bounds.pop(name)
        occupied = [*bounds.values(), (width - MARGIN - TITLE[0], height - MARGIN - TITLE[1], width - MARGIN, height - MARGIN)]
        if self._has_model_bill():
            left, top = self._table_place()
            occupied.append((left, top, left + TABLE_WIDTH, top + self._table_grid()[1]))
        occupied.extend(_text_boxes(sheet['texts']))
        leaders = []
        paper = self._paper
        for balloon, link in zip(paper.balloons, paper.balloon_links):
            place = self._placed.get(balloon['view'])
            if place is None:
                continue
            at = self._balloon_spot(balloon['at'], sheet['size'])
            occupied.append(balloon_layout.head_box(at))
            if link:
                tip = self._to_sheet(place, link[1])
                if (reach := math.dist(tip, at)) > BALLOON_RADIUS + 0.2:
                    leaders.append((tip, balloon_layout.leader_end(tip, at, reach)))
        strokes = [(first, last) for kind, line in sheet['lines'] if kind in ('thin', 'cut', 'crop', 'center', 'broken')
                   for first, last in zip(line, line[1:])]
        strokes.extend(((across, down), (across - ux * ARROW_LENGTH, down - uy * ARROW_LENGTH))
                       for across, down, ux, uy, kind in sheet['arrows'] if kind != 'balloon')
        return target, occupied, strokes, leaders

    def _preview_auto_balloons(self, name):
        if not self._can_balloon() or name not in self._shown() or not self._outlines.get(name):
            return
        if self._projection_stamp != self._part_stamp():
            self._auto_balloon_draft = None
            self._refresh()
            self.app.notice.emit('源模型变了，请先重新投影')
            return
        sheet = self._clean()
        groups = self._auto_balloon_groups(name)
        spots = []
        if groups:
            target, occupied, strokes, leaders = self._auto_balloon_room(name, sheet)
            spots = balloon_layout.arrange(sheet['size'], target, groups, occupied, strokes, leaders, self._auto_balloon_side)
        outlines, place = self._outlines[name], self._placed[name]
        balloons = [dict(view=name, part=part, at=at, anchor=outlines[part].anchor(self._to_view(place, *tip)))
                    for part, at, tip in spots]
        self._auto_balloon_draft = dict(view=name, balloons=balloons, missed=len(groups) - len(balloons))
        self._refresh()

    def _click_auto_balloon(self, across, down, pixel):
        names = [name for name, outlines in self._outlines.items() if outlines]
        name = self._view_at(across, down, slack=3 * pixel, names=names) if not self._table_at(across, down) else None
        if name is None:
            self.app.notice.emit('点一张装配视图，预览自动排好的气泡')
        else:
            self._preview_auto_balloons(name)

    def _auto_balloon_ready(self):
        return bool(self._tool == 'auto_balloon' and self._auto_balloon_draft
                    and self._auto_balloon_draft['balloons'] and self._can_balloon())

    @Slot(str, bool)
    def setAutoBalloonOptions(self, side, instances):
        if self._tool != 'auto_balloon' or side not in SIDES or (side, instances) == (self._auto_balloon_side, self._auto_balloon_instances):
            return
        self._auto_balloon_side, self._auto_balloon_instances = side, instances
        if self._auto_balloon_draft:
            self._preview_auto_balloons(self._auto_balloon_draft['view'])
        else:
            self._refresh()

    @Slot()
    def placeAutoBalloons(self):
        if not self._auto_balloon_ready():
            return
        if self._projection_stamp != self._part_stamp():
            self._auto_balloon_draft = None
            self._refresh()
            self.app.notice.emit('源模型变了，请先重新投影')
            return
        self._checkpoint()
        self._paper.balloons.extend(self._auto_balloon_draft['balloons'])
        self._tool = ''
        self._touch()

    def _auto_balloon_state(self):
        tr = i18n.tr
        draft = self._auto_balloon_draft
        summary = ''
        if draft is not None:
            placed, missed = len(draft['balloons']), draft['missed']
            if placed:
                summary = tr('预览 {} 个气泡').format(placed)
            if missed:
                summary = '\n'.join(filter(None, (summary, tr('还有 {} 个气泡放不下，试试换一侧或挪开视图').format(missed))))
            if not placed and not missed:
                summary = tr('这张视图的可见零件已经编号')
        return dict(autoBalloonSide=self._auto_balloon_side, autoBalloonInstances=self._auto_balloon_instances,
                    autoBalloonSides=[dict(id=key, title=tr(title)) for key, title in SIDES.items()],
                    autoBalloonSummary=summary, canPlaceAutoBalloons=self._auto_balloon_ready())

    def _broken_balloons(self, paper, shown):
        return sum(not link and balloon['view'] in shown for balloon, link in zip(paper.balloons, paper.balloon_links))

    def _draw_balloon(self, out, place, at, link, kind):
        cx, cy = self._balloon_spot(at, out['size'])
        number = str(link[0]) if link else '?'
        radius = BALLOON_RADIUS
        if link:
            tip = self._to_sheet(place, link[1])
            distance = math.dist((cx, cy), tip)
            if distance > radius + 0.2:
                dx, dy = (tip[0] - cx) / distance, (tip[1] - cy) / distance
                out['lines'].append((kind, [tip, balloon_layout.leader_end(tip, (cx, cy), distance)]))
                if distance >= radius + ARROW_LENGTH:
                    out['arrows'].append((*tip, dx, dy, kind))
        out['lines'].append((kind, view_marks.circle((cx, cy), radius)))
        height = min(3.2, 9.5 / len(number))
        out['texts'].append(dict(x=cx, y=cy + height / 2, text=number, align='c', height=height, kind=kind))

    def _draw_balloons(self, out, placed, paper, *, interactive):
        drag = self._drag if interactive else None
        for index, (balloon, link) in enumerate(zip(paper.balloons, paper.balloon_links)):
            place = placed.get(balloon['view'])
            if place is None:
                continue
            at = balloon['at']
            if drag and drag['kind'] == 'balloon' and drag['target'] == index and drag['preview'] is not None:
                at = drag['preview']
            selected = interactive and index == self._selected_balloon
            kind = ('select' if selected else 'balloon') if link else ('broken_select' if selected else 'broken')
            self._draw_balloon(out, place, at, link, kind)
        if not interactive:
            return
        drafts = [self._balloon_draft] if self._balloon_draft else (self._auto_balloon_draft or {}).get('balloons', ())
        for draft in drafts:
            if draft['view'] in placed:
                self._draw_balloon(out, placed[draft['view']], draft['at'], self._balloon_link(draft), 'draft')
