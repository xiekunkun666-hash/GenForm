"""开始一张图 / 换零件 / 投影, 以及面板上改的: 图纸、比例、视图、标题栏、工具。"""
from __future__ import annotations

import numpy as np
import os
from PySide6.QtGui import QPainterPath, QPolygonF
from PySide6.QtCore import QPointF, Slot

from .. import assembly_document, drawing_views, i18n
from ..document import file_stamp
from .common import _local, PART_FILES, PROJECTIONS, SHEETS, VIEWS
from .dimensions import resolve
from .parts_list import Outline


class PanelMixin:
    """开始和面板 (工程图的一部分)。"""

    # ---- 开始 / 零件 ----
    def begin(self, assembly=''):
        """从已保存的装配体或当前零件新建工程图。"""
        self._ticket += 1
        self._reset()
        if assembly:
            self._source = os.path.abspath(assembly)
            self._title['name'] = os.path.splitext(os.path.basename(assembly))[0]
            self.project()
        else:
            document = self.app.session.document
            self._part_generation = document.generation
            if document.path:
                self._title['name'] = os.path.splitext(os.path.basename(document.path))[0]
            self._title['material'] = i18n.tr(document.props.get('material') or '')
            if self.app.session.model.get('has_body'):
                self.project()
        if self.view is not None:
            self.view.fit()
        self._refresh()

    @Slot(str)
    def setPart(self, where):
        path = _local(where)
        if not os.path.isfile(path) or not path.lower().endswith((*PART_FILES, '.gasm')):
            self.app.notice.emit('请选择存在的 .gform / .step / .stp / .gasm 文件')
            return
        path = os.path.abspath(path)
        if self._source and os.path.normcase(path) == os.path.normcase(self._source):
            if not self._running:
                self.project()
            return
        self._checkpoint()
        self._clear_tools()
        self._source = path
        self._part_generation = None
        self._title['name'] = os.path.splitext(os.path.basename(path))[0]
        self._title['material'] = ''
        for paper in self._sheets:
            paper.dims, paper.balloons, paper.offsets, paper.derived = [], [], {}, {}
        self._reset_annotations()
        self._activate_page(0)
        self._drop_projection()
        self._touch()
        self.project()

    def suspend(self):
        if self._running:
            self._ticket += 1
            self._running = False
            self._projection_stamp = None
        self.useTool('')

    def resume(self):
        if self._can_project() and (self._error or self._projection_stamp != self._part_stamp()):
            self.project()
        else:
            self._refresh()

    def _current_part(self):
        return self._part_generation == self.app.session.document.generation

    def _assembly_source(self):
        return self._source.lower().endswith('.gasm')

    def _part_stamp(self):
        if not self._source:
            document = self.app.session.document
            return None, document.generation, document.revision
        if self._assembly_source():
            return assembly_document.source_stamp(self._source)
        return self._source, file_stamp(self._source)

    def _can_project(self):
        return not self._running and bool(self._source or self._current_part() and (
            self._data or self.app.session.model.get('has_body')))

    @Slot()
    def project(self):
        """让内核重新投影 (零件换了、改了以后)。"""
        self._project()

    def _derived_specs(self):
        return {identifier: spec for paper in self._sheets for identifier, spec in paper.derived.items()}

    def _project(self, *, extend=False):
        if not self._source and not self._current_part():
            return
        stamp = self._part_stamp()
        retained = self._data['views'] if extend and self._data and stamp == self._projection_stamp and not self._error else {}
        specs = self._derived_specs()
        wanted = {view for paper in self._sheets for view in paper.views}
        wanted.update(annotation['view'] for paper in self._sheets for annotation in (*paper.dims, *paper.balloons))
        wanted.update(spec['parent'] for spec in specs.values())
        wanted = wanted or {'front'}
        names = [name for name, _ in VIEWS if name in wanted and name not in retained]
        derived = {identifier: spec for identifier, spec in specs.items()
                   if identifier not in retained and (not retained or identifier not in self._view_errors)}
        if not names and not derived:
            return
        self._ticket += 1
        ticket = self._ticket
        self._draft, self._mark = None, None
        self._view_draft = None
        self._balloon_draft, self._auto_balloon_draft = None, None
        self._drag = None
        if self._edit_dim >= 0:
            self._tool, self._edit_dim = '', -1
        if self._edit_balloon >= 0:
            self._tool, self._edit_balloon = '', -1
        self._running, self._error = True, ''
        self._refresh()

        def done(result, error):
            if ticket != self._ticket:
                return
            self._running = False
            self._error = error or ''
            if stamp != self._part_stamp():
                self._error = '源模型在投影时变了，请重新投影'
            elif result:
                self._projection_stamp = stamp
                self._take(result, extend=bool(retained))
            self._refresh()
        self._request_views(names, derived, done)
        return True

    def _request_views(self, names, derived, done):
        params = {'views': names, 'hidden': True}
        if self._assembly_source():
            params['assembly'] = self._source
        else:
            params['part'] = {'path': self._source, 'name': self._title['name'] or '零件'}
        if derived:
            params['derived'] = derived
        self.app.session.query('drawing', params, done)

    def _take(self, data, *, extend=False):
        if not extend:
            self._data = dict(data, views={})
            self._paths, self._snaps, self._anchor_tables, self._arc_spans = {}, {}, {}, {}
            self._view_errors = {}
            self._take_bill(data.get('bom', ()))
        self._view_errors.update(data.get('errors', {}))
        for name, view in data['views'].items():
            self._take_view(name, view)
        self._refresh_annotations()

    def _drop_projection(self):
        self._data, self._projection_stamp, self._error = None, None, ''
        self._paths, self._snaps, self._anchor_tables, self._arc_spans, self._view_errors = {}, {}, {}, {}, {}
        self._take_bill(())
        self._refresh_annotations()

    def _forget_view_geometry(self, identifier):
        for table in (self._view_errors, self._paths, self._snaps, self._anchor_tables, self._arc_spans, self._outlines):
            table.pop(identifier, None)
        if self._data:
            self._data['views'].pop(identifier, None)

    @staticmethod
    def _make_paths(view):
        paths = []
        for lines in (view['visible'], view['hidden']):
            path = QPainterPath()
            for line in lines:
                path.addPolygon(QPolygonF([QPointF(x, -y) for x, y in line]))
            paths.append(path)
        return tuple(paths)

    def _take_view(self, name, view):
        self._data['views'][name] = view
        self._paths[name] = self._make_paths(view)
        points = view.get('snaps', ())
        self._snaps[name] = np.asarray([point for point, _ in points], dtype=float).reshape(-1, 2)
        self._anchor_tables[name] = ({ref: point for point, ref in points}, dict(zip(view.get('circle_refs', ()), view['circles'])))
        self._arc_spans[name] = dict(zip(view.get('circle_refs', ()), view.get('arcs', ())))
        if 'components' in view:
            self._outlines[name] = {part: outline for part, lines in view['components'].items()
                                    if (outline := Outline.from_lines(lines)) is not None}

    def _refresh_annotations(self):
        for paper in self._sheets:
            self._refresh_dimensions(paper)
            self._link_balloons(paper)

    def _refresh_dimensions(self, paper):
        paper.broken.clear()
        if not self._data:
            return
        for index, dim in enumerate(paper.dims):
            updated = resolve(dim, *self._anchor_tables.get(dim['view'], ({}, {})))
            if updated is None:
                paper.broken.add(index)
            else:
                paper.dims[index] = updated

    # ---- 面板上改的 ----
    @Slot(str)
    def setSheet(self, name):
        paper = self._paper
        if self._is_model_page() and name in SHEETS and name != paper.size:
            self._checkpoint()
            before, after = SHEETS[paper.size], SHEETS[name]

            def resize(point):
                return [value * span / previous for value, span, previous in zip(point, after, before)]

            paper.derived = {identifier: dict(spec, center=resize(spec['center'])) for identifier, spec in paper.derived.items()}
            if self._page == 0:
                self._bom_pages = None
                if self._bom_at is not None:
                    self._bom_at = resize(self._bom_at)
            for balloon in paper.balloons:
                balloon['at'] = resize(balloon['at'])
            paper.size = name
            paper.offsets = {}
            self._cancel_view_draft()
            if self.view is not None:
                self.view.fit()
            self._touch()

    @Slot(str)
    def setScale(self, text):
        """'auto' 或一个数 (0.5 = 1:2)。"""
        try:
            value = 0.0 if text == 'auto' else drawing_views.finite(text)
        except ValueError:
            return
        paper = self._paper
        if self._is_model_page() and value >= 0 and value != paper.scale:
            self._checkpoint()
            paper.scale = value
            paper.offsets = {name: offset for name, offset in paper.offsets.items() if name in paper.derived}
            self._touch()

    @Slot(str)
    def setProjection(self, name):
        if self._is_model_page() and name in PROJECTIONS and name != self._paper.projection:
            self._checkpoint()
            self._paper.projection = name
            self._draft, self._mark = None, None
            self._cancel_view_draft()
            self._touch()

    @Slot(str)
    def toggleView(self, name):
        if self._is_model_page() and not self._running and name in dict(VIEWS):
            paper = self._paper
            adding = name not in paper.views
            if not adding and any(name == spec['parent'] for spec in paper.derived.values()):
                self.app.notice.emit('请先删除从这个视图生成的剖视图或局部放大图')
                return
            self._checkpoint()
            if adding:
                paper.views.append(name)
            else:
                paper.views.remove(name)
            self._select_sheet()
            self._draft, self._mark, self._balloon_draft = None, None, None
            self._cancel_view_draft()
            if self._edit_dim >= 0:
                self._tool, self._edit_dim = '', -1
            if self._edit_balloon >= 0:
                self._tool, self._edit_balloon = '', -1
            if adding and self._can_project():
                self._project(extend=True)
            self._touch()

    @Slot(str)
    def toggle(self, what):
        if self._is_model_page() and what in ('hidden', 'auto', 'centers'):
            self._checkpoint()
            setattr(self._paper, what, not getattr(self._paper, what))
            self._touch()

    @Slot(str, str)
    def setTitle(self, key, text):
        if key in self._title and self._title[key] != text:
            self._checkpoint()
            self._title[key] = text
            self._touch()

    @Slot(str)
    def useTool(self, name):
        if name and not self._is_model_page():
            return
        if name in drawing_views.VIEW_TOOLS and name != self._tool and not self._can_derive():
            return
        if name in ('balloon', 'auto_balloon') and name != self._tool and not self._can_balloon():
            return
        picking = (*drawing_views.VIEW_TOOLS, 'balloon', 'auto_balloon')
        tool = '' if name == self._tool or name not in ('dimension', *picking) else name
        self._clear_tools()
        self._tool = tool
        self._selected_view = None
        self._selected_balloon, self._bom_selected = -1, False
        if self._tool in picking:
            self._selected = -1
        self._refresh()

    def _clear_tools(self):
        self._cancel_view_draft()
        self._tool = ''
        self._draft = self._mark = self._balloon_draft = self._auto_balloon_draft = self._drag = None
        self._edit_dim = self._edit_balloon = -1

    @Slot()
    def fit(self):
        if self.view is not None:
            self.view.fit()

    @Slot()
    def resetLayout(self):
        if self._is_model_page() and self._paper.offsets:
            self._checkpoint()
            self._paper.offsets = {}
            self._touch()
