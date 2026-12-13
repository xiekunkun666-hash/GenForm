"""Editable drawing sheets; projected geometry is shared by the whole document."""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import Slot

from .. import drawing_views, i18n
from ..assembly_document import valid_id
from .common import DEFAULT_VIEWS, PROJECTIONS, SHEETS, VIEWS


MAX_MODEL_SHEETS = 99
MAX_SHEET_NAME = 64


def _sheet_name(name):
    if not isinstance(name, str):
        raise ValueError('图纸页名称无效')
    name = ' '.join(name.split())
    if len(name) > MAX_SHEET_NAME:
        raise ValueError('图纸页名称最多 64 个字')
    return name


def _load_balloons(items, allowed):
    try:
        if not isinstance(items, list):
            raise ValueError
        fixed = []
        for balloon in items:
            view, part = balloon['view'], balloon['part']
            anchor = drawing_views.point(balloon['anchor'])
            if view not in allowed or not valid_id(part) or not all(0 <= value <= 1 for value in anchor):
                raise ValueError
            fixed.append(dict(view=view, part=part, anchor=anchor, at=drawing_views.point(balloon['at'])))
        return fixed
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError('气泡的数据不完整') from error


@dataclass
class ModelSheet:
    name: str = ''
    size: str = 'A3'
    scale: float = 0.0
    projection: str = 'first'
    views: list = field(default_factory=lambda: list(DEFAULT_VIEWS))
    derived: dict = field(default_factory=dict)
    offsets: dict = field(default_factory=dict)
    hidden: bool = True
    auto: bool = True
    centers: bool = True
    dims: list = field(default_factory=list)
    balloons: list = field(default_factory=list)
    broken: set = field(default_factory=set, init=False, repr=False, compare=False)
    balloon_links: list = field(default_factory=list, init=False, repr=False, compare=False)

    def to_dict(self, assembly):
        data = dict(sheet=self.size, scale=self.scale, projection=self.projection, views=self.views, offsets=self.offsets,
                    hidden=self.hidden, auto=self.auto, centers=self.centers, dimensions=self.dims)
        if self.name:
            data['name'] = self.name
        if self.derived:
            data['derived'] = self.derived
        if assembly:
            data['balloons'] = self.balloons
        return data

    @classmethod
    def from_dict(cls, data, assembly, *, named):
        if not isinstance(data, dict):
            raise ValueError('图纸页的数据不完整')
        size, projection = data.get('sheet', 'A3'), data.get('projection', 'first')
        if size not in SHEETS:
            raise ValueError(f'不认识的图纸 {size}')
        if projection not in PROJECTIONS:
            raise ValueError(f'不认识的投影法：{projection}')
        derived = drawing_views.normalize(data.get('derived', {}))
        names = dict(VIEWS)
        views = [view for view in data.get('views') or [] if view in names]
        allowed = names.keys() | derived.keys()
        return cls(name=_sheet_name(data.get('name', '')) if named else '', size=size, projection=projection,
                   scale=max(0.0, drawing_views.finite(data.get('scale') or 0.0)),
                   views=list(dict.fromkeys([*views, *(spec['parent'] for spec in derived.values())])),
                   derived=derived,
                   offsets={view: drawing_views.point(offset) for view, offset in (data.get('offsets') or {}).items() if view in allowed},
                   hidden=bool(data.get('hidden', True)), auto=bool(data.get('auto', True)), centers=bool(data.get('centers', True)),
                   dims=[dim for dim in data.get('dimensions') or [] if dim.get('view') in allowed and dim.get('kind') in ('linear', 'round')],
                   balloons=_load_balloons(data.get('balloons', []), allowed) if assembly else [])


def load_model_sheets(data, assembly):
    multiple = data.get('version') == 6 or 'sheets' in data
    items = data.get('sheets') if multiple else [data]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_MODEL_SHEETS:
        raise ValueError('工程图的图纸页数无效')
    papers = [ModelSheet.from_dict(item, assembly, named=multiple) for item in items]
    identifiers = set()
    for paper in papers:
        if identifiers.intersection(paper.derived):
            raise ValueError('工程图有重复的视图编号')
        identifiers.update(paper.derived)
    return papers


class SheetsMixin:
    @property
    def _paper(self):
        return self._sheets[self._page] if self._is_model_page() else self._sheets[0]

    def _is_model_page(self):
        return self._page < len(self._sheets)

    def _page_count(self):
        return len(self._sheets) + self._bill_page_count()

    def _can_add_sheet(self):
        return not self._running and len(self._sheets) < MAX_MODEL_SHEETS

    def _can_rename_sheet(self):
        return not self._running and self._is_model_page()

    def _can_delete_sheet(self):
        return self._can_rename_sheet() and len(self._sheets) > 1

    def _activate_page(self, page, *, refit=True):
        self._clear_tools()
        self._select_sheet()
        self._page = page
        self._placed, self._handles = {}, []
        if refit:
            self.fit()

    @Slot(int)
    def setPage(self, page):
        if not self._running and 0 <= page < self._page_count() and page != self._page:
            self._activate_page(page)
            self._refresh()

    @Slot()
    def addSheet(self):
        if not self._can_add_sheet():
            return
        source = self._paper
        self._checkpoint()
        self._sheets.append(ModelSheet(size=source.size, scale=source.scale, projection=source.projection,
                                       hidden=source.hidden, auto=source.auto, centers=source.centers, views=[]))
        self._activate_page(len(self._sheets) - 1)
        self._touch()

    @Slot(str)
    def renameSheet(self, name):
        if not self._can_rename_sheet():
            return
        try:
            name = _sheet_name(name)
        except ValueError as error:
            self.app.notice.emit(str(error))
            return
        if name != self._paper.name:
            self._checkpoint()
            self._paper.name = name
            self._touch()

    @Slot()
    def deleteSheet(self):
        if not self._can_delete_sheet():
            return
        self._checkpoint()
        index = self._page
        for identifier in self._sheets.pop(index).derived:
            self._forget_view_geometry(identifier)
        if index == 0:
            self._bom_pages, self._bom_at = None, None
        self._activate_page(min(index, len(self._sheets) - 1))
        self._touch()

    def _page_state(self):
        tr = i18n.tr
        count = self._page_count()
        names = [paper.name or (tr('主图纸') if index == 0 else tr('图纸 {}').format(index + 1))
                 for index, paper in enumerate(self._sheets)]
        names.extend(tr('清单附页 {}').format(index + 1) for index in range(count - len(names)))
        return {'page': self._page, 'modelPage': self._is_model_page(), 'modelPageCount': len(self._sheets), 'pages': names,
                'pageLabel': tr('第 {} / {} 页').format(self._page + 1, count), 'sheetName': self._paper.name,
                'canAddSheet': self._can_add_sheet(), 'canRenameSheet': self._can_rename_sheet(), 'canDeleteSheet': self._can_delete_sheet(),
                'billSeparate': self._bom_separate, 'billRowLimit': self._bom_limit}
