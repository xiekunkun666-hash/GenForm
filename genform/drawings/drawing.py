"""工程图 (QML 里的 drawing): 状态和刷新; 其余能力在同一个包里的几个混入类里 (见 genform/drawing.py)。"""
from __future__ import annotations

import datetime
from PySide6.QtCore import QObject

from .derived import DerivedMixin
from .files import FileMixin
from .history import HistoryMixin
from .layout import LayoutMixin
from .mouse import MouseMixin
from .panel import PanelMixin
from .parts_list import PartsListMixin
from .sheets import ModelSheet, SheetsMixin
from .signals import Signals
from .common import TITLE_FIELDS


class Drawing(PanelMixin, LayoutMixin, MouseMixin, DerivedMixin, PartsListMixin, SheetsMixin, FileMixin, HistoryMixin, Signals, QObject):

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.view = None                    # 界面上的图纸 (view/sheet.SheetView)
        self._ticket = 0
        self._document_flags = None
        self._reset()
        app.languageChanged.connect(self._language_changed)

    def _reset(self):
        self.path = ''                      # 这张工程图存在哪 (.gdrw)
        self.dirty = False
        self._source = ''                   # 源模型文件; '' = 当前零件
        self._part_generation = None
        self._sheets, self._page = [ModelSheet()], 0
        self._view_draft = None
        self._view_errors = {}
        self._selected_view = None
        self._title = {key: '' for key, _ in TITLE_FIELDS}
        self._title['date'] = datetime.date.today().isoformat()
        self._data = None                   # 内核算回来的投影
        self._paths = {}                    # 视图名 → (看得见的线, 被挡住的线) 拼好的路径 (视图自己的坐标, y 已经翻成向下)
        self._snaps = {}                    # 视图名 → 可以吸住的点 (N×2)
        self._anchor_tables = {}
        self._arc_spans = {}
        self._projection_stamp = None
        self._error = ''
        self._running = False
        self._tool = ''                     # 'dimension' = 正在标尺寸
        self._draft = None                  # 标到一半的尺寸: {'view', 'a', 'b'?, 'at'?}
        self._mark = None                   # 鼠标现在吸住的点 (图纸坐标)
        self._selected = -1                 # 选中的那个手标尺寸
        self._edit_dim = -1
        self._drag = None
        self._reset_annotations()
        self._placed = {}                   # 上一次 compose 排出来的各视图: 名 → (中心 x, y, 比例, 盒子中心 bx, by)
        self._handles = []                  # 上一次 compose 里各个手标尺寸的数字在哪: [(第几个, x, y)]
        self._composed = None
        self._reset_history()

    def attach(self, view):
        self.view = view
        if view is not None:
            view.owner = self

    def _redraw(self):
        self._composed = None
        if self.view is not None:
            self.view.update()

    def _language_changed(self):
        self._bom_pages = None
        self._auto_balloon_draft = None
        self._refresh()

    def _refresh(self):
        if self._page and self._page >= (count := self._page_count()):
            self._activate_page(count - 1)
        self._redraw()
        self.changed.emit()
        flags = self.path, self.dirty, self.can_undo(), self.can_redo()
        if flags != self._document_flags:
            self._document_flags = flags
            self.app.changed.emit()

    def _touch(self):
        self._drag = None
        self._auto_balloon_draft = None
        self.dirty = self._edit_revision != self._saved_revision
        self._refresh_dimensions(self._paper)
        self._link_balloons(self._paper)
        self._refresh()
