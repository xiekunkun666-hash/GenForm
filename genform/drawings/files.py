"""存 / 取 (.gdrw) 和导出 (PDF / PNG / SVG / DXF), 以及给面板的状态。"""
from __future__ import annotations

import json
import os
from PySide6.QtCore import Property, QMarginsF, QRectF, QSize, QSizeF, Slot
from PySide6.QtGui import QColor, QImage, QPageSize, QPainter, QPdfWriter

from .. import i18n
from .common import _local, number, PART_FILES, PROJECTIONS, scale_text, SCALES, SHEETS, TITLE_FIELDS, VIEWS
from .parts_list import load_bill
from .sheets import load_model_sheets
from .signals import changed


class FileMixin:
    """存取和导出 (工程图的一部分)。"""

    # ---- 存 / 取 ----
    def _part_file(self):
        if self._source:
            return self._source
        return (self.app.session.document.path or '') if self._current_part() else ''

    @Slot(str)
    def save(self, where):
        path = _local(where) or self.path
        if not path:
            return
        if not path.lower().endswith('.gdrw'):
            path += '.gdrw'
        part = self._part_file()
        if not part:
            self.app.notice.emit('先把零件保存成文件：工程图里记的是零件文件在哪' if self._current_part() else
                                 '请为工程图选择源零件')
            return
        folder = os.path.dirname(os.path.abspath(path))
        try:
            relative = os.path.relpath(part, folder).replace(os.sep, '/')
        except ValueError:                  # 不在同一个盘上: 只能记完整路径
            relative = os.path.abspath(part).replace(os.sep, '/')
        assembly = self._assembly_source()
        primary = self._sheets[0]
        data = {'format': 'genform-drawing', ('assembly' if assembly else 'part'): relative, 'title': self._title}
        if len(self._sheets) > 1 or primary.name:
            data.update(version=6, sheets=[paper.to_dict(assembly) for paper in self._sheets])
        else:
            version = 3 if assembly else (2 if primary.derived else 1)
            if any('path' in view for view in primary.derived.values()):
                version = 4
            if assembly and (self._bom_separate or self._bom_limit):
                version = 5
            data.update(version=version, **primary.to_dict(assembly))
        if assembly:
            data['bom'] = {'visible': self._bom_on, 'at': self._bom_at}
            if self._bom_separate:
                data['bom']['separate'] = True
            if self._bom_limit:
                data['bom']['max_rows'] = self._bom_limit
        try:
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump(data, handle, ensure_ascii=False, indent=1)
        except OSError as error:
            self.app.notice.emit(f'存不了：{error}')
            return
        self.path, self.dirty = path, False
        self._saved_revision = self._edit_revision
        self.app.notice.emit(f'工程图已保存到 {path}')
        self._refresh()

    def open(self, path):
        """打开 .gdrw → 成不成。"""
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or data.get('format') != 'genform-drawing':
                raise ValueError('不是 GenForm 工程图文件')
            assembly = 'assembly' in data
            source = data['assembly' if assembly else 'part']
            if not isinstance(source, str) or not source.lower().endswith(('.gasm',) if assembly else PART_FILES):
                raise ValueError('工程图的源模型文件类型不对')
            part = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), source))
            papers = load_model_sheets(data, assembly)
            bill = load_bill(data) if assembly else (False, None, False, 0)
            title = {key: str(value) for key, value in (data.get('title') or {}).items() if key in self._title}
        except (OSError, AttributeError, ValueError, KeyError, TypeError, OverflowError) as error:
            self.app.notice.emit(f'打不开这张工程图：{error}')
            return False
        self._ticket += 1
        self._reset()
        self.path, self._source, self._sheets = path, part, papers
        self._bom_on, self._bom_at, self._bom_separate, self._bom_limit = bill
        self._title.update(title)
        if not os.path.isfile(part):
            self._error = i18n.tr('找不到源模型文件：{}').format(part)
        else:
            self.project()
        if self.view is not None:
            self.view.fit()
        self._refresh()
        return True

    # ---- 导出 ----
    def _clean(self, page=None):
        """导出用的那张图: 不带选中的颜色、标到一半的东西。"""
        return self._compose_page(self._page if page is None else page)

    def _export_warning(self, papers):
        if any(self._view_errors.keys() & paper.derived.keys() for paper in papers):
            return '请先重画或删除更新失败的视图，再导出工程图'
        for paper in papers:
            shown = set(self._shown(paper))
            if any(paper.dims[index]['view'] in shown for index in paper.broken):
                return '请先重选或删除标着“?”的尺寸，再导出工程图'
            if self._broken_balloons(paper, shown):
                return '请先重选或删除标着“?”的气泡，再导出工程图'
        return ''

    @Slot(str)
    def export(self, where):
        """按扩展名导出: .pdf / .svg / .dxf / .png。"""
        path = _local(where)
        kind = os.path.splitext(path)[1].lower()
        if kind not in ('.pdf', '.svg', '.dxf', '.png'):
            self.app.notice.emit('导出只认 .pdf / .svg / .dxf / .png')
            return
        if self._running:
            self.app.notice.emit('正在投影，请等更新完成再导出')
            return
        if not any(self._shown(paper) for paper in self._sheets) and not (self._bom_on and self._bom_numbers):
            self.app.notice.emit('图纸上还没有视图')
            return
        if self._error or self._projection_stamp != self._part_stamp():
            self.app.notice.emit('请先重新投影，再导出工程图')
            return
        papers = self._sheets if kind == '.pdf' else ([self._paper] if self._is_model_page() else [])
        if warning := self._export_warning(papers):
            self.app.notice.emit(warning)
            return
        from ..view.sheet import paint_sheet
        width, height = self._page_size(self._page)
        try:
            if kind == '.pdf':
                writer = QPdfWriter(path)
                writer.setPageSize(QPageSize(QSizeF(*self._page_size(0)), QPageSize.Millimeter))
                writer.setPageMargins(QMarginsF(0, 0, 0, 0))
                writer.setResolution(600)
                writer.setTitle(self._title['name'] or 'GenForm')
                painter = QPainter(writer)
                if not painter.isActive():
                    raise OSError('写不了这个文件')
                try:
                    for page in range(self._page_count()):
                        if page:
                            writer.setPageSize(QPageSize(QSizeF(*self._page_size(page)), QPageSize.Millimeter))
                            if not writer.newPage():
                                raise OSError('写不了这个文件')
                        painter.resetTransform()
                        painter.scale(600 / 25.4, 600 / 25.4)
                        paint_sheet(painter, self._clean(page))
                finally:
                    painter.end()
            elif kind == '.svg':
                from PySide6.QtSvg import QSvgGenerator
                generator = QSvgGenerator()
                generator.setFileName(path)
                generator.setSize(QSize(round(width * 96 / 25.4), round(height * 96 / 25.4)))
                generator.setViewBox(QRectF(0, 0, width, height))
                generator.setTitle(self._title['name'] or 'GenForm')
                painter = QPainter(generator)
                if not painter.isActive():
                    raise OSError('写不了这个文件')
                paint_sheet(painter, self._clean())
                painter.end()
            elif kind == '.png':
                dots = 8.0                  # 一毫米 8 个点 ≈ 200 dpi
                image = QImage(round(width * dots), round(height * dots), QImage.Format_RGB32)
                image.fill(QColor(255, 255, 255))
                painter = QPainter(image)
                painter.scale(dots, dots)
                paint_sheet(painter, self._clean())
                painter.end()
                if not image.save(path):
                    raise OSError('写不了这个文件')
            else:
                self._write_dxf(path, self._clean())
        except OSError as error:
            self.app.notice.emit(f'导出没成：{error}')
            return
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            self.app.notice.emit('导出没成：文件没写出来')
            return
        self.app.notice.emit(f'已导出到 {path}')

    def _write_dxf(self, path, sheet):
        """DXF R12 基本图元。轮廓、尺寸、剖切线和剖面线分层；y 翻成向上。"""
        height = sheet['size'][1]
        rows = ['0', 'SECTION', '2', 'HEADER', '9', '$INSUNITS', '70', '4', '0', 'ENDSEC',
                '0', 'SECTION', '2', 'TABLES', '0', 'TABLE', '2', 'LTYPE', '70', '3',
                '0', 'LTYPE', '2', 'CONTINUOUS', '70', '0', '3', 'Solid', '72', '65', '73', '0', '40', '0.0',
                '0', 'LTYPE', '2', 'HIDDEN', '70', '0', '3', 'Hidden', '72', '65', '73', '2', '40', '4.5', '49', '3.0', '49', '-1.5',
                '0', 'LTYPE', '2', 'CUTTING', '70', '0', '3', 'Cutting plane', '72', '65', '73', '4', '40', '11.0',
                '49', '7.0', '49', '-1.5', '49', '1.0', '49', '-1.5', '0', 'ENDTAB', '0', 'TABLE', '2', 'LAYER', '70', '8']
        for layer, color, style in (('VISIBLE', 7, 'CONTINUOUS'), ('HIDDEN', 8, 'HIDDEN'), ('DIM', 3, 'CONTINUOUS'),
                                    ('CUT', 7, 'CUTTING'), ('DETAIL', 7, 'CONTINUOUS'), ('HATCH', 7, 'CONTINUOUS'),
                                    ('BOM', 7, 'CONTINUOUS'), ('BALLOON', 7, 'CONTINUOUS')):
            rows += ['0', 'LAYER', '2', layer, '70', '0', '62', str(color), '6', style]
        rows += ['0', 'ENDTAB', '0', 'ENDSEC', '0', 'SECTION', '2', 'ENTITIES']

        def segments(layer, points):
            for (x0, y0), (x1, y1) in zip(points[:-1], points[1:]):
                rows.extend(['0', 'LINE', '8', layer, '10', f'{x0:.4f}', '20', f'{height - y0:.4f}', '11', f'{x1:.4f}',
                             '21', f'{height - y1:.4f}'])
        for name, _, _, hidden in sheet['paths']:
            place = sheet['placed'][name]
            view = self._data['views'][name]
            for layer, lines in (('VISIBLE', view['visible']), ('HIDDEN', view['hidden'] if hidden is not None else [])):
                for line in lines:
                    segments(layer, [self._to_sheet(place, point) for point in line])
        layers = {'frame': 'VISIBLE', 'cut': 'CUT', 'crop': 'DETAIL', 'hatch': 'HATCH', 'bom': 'BOM', 'balloon': 'BALLOON'}
        for kind, points in sheet['lines']:
            segments(layers.get(kind, 'DIM'), points)
        for x, y, ux, uy, kind in sheet['arrows']:
            bx, by = x - ux * 3.2, y - uy * 3.2
            rows.extend(['0', 'SOLID', '8', layers.get(kind, 'DIM'), '10', f'{x:.4f}', '20', f'{height - y:.4f}',
                         '11', f'{bx - uy * 0.55:.4f}', '21', f'{height - (by + ux * 0.55):.4f}',
                         '12', f'{bx + uy * 0.55:.4f}', '22', f'{height - (by - ux * 0.55):.4f}',
                         '13', f'{bx + uy * 0.55:.4f}', '23', f'{height - (by - ux * 0.55):.4f}'])
        for item in sheet['texts']:
            x, y = f'{item["x"]:.4f}', f'{height - item["y"]:.4f}'
            rows.extend(['0', 'TEXT', '8', layers.get(item.get('kind'), 'DIM'), '10', x, '20', y, '40', f'{item["height"]:.3f}', '1', item['text'].replace('Ø', '%%c'),
                         '50', f'{-item.get("angle", 0.0):.3f}', '72', {'l': '0', 'c': '1', 'r': '2'}[item.get('align', 'l')],
                         '11', x, '21', y])
        rows += ['0', 'ENDSEC', '0', 'EOF']
        with open(path, 'w', encoding='utf-8', newline='\r\n') as handle:
            handle.write('\n'.join(rows) + '\n')

    # ---- 给面板的 ----
    @Property('QVariantMap', notify=changed)
    def state(self):
        tr = i18n.tr
        data, paper = self._data, self._paper
        model_page = self._is_model_page()
        placed, scale = self._layout() if data else ({}, 1.0)
        part = self._part_file()
        error = self._error or ('当前零件已切换，请为工程图选择源零件'
                                if self._part_generation is not None and not self._source and not self._current_part() else '')
        notes = [tr('重新投影时，尺寸会跟着引用的模型几何更新'),
                 tr('拖尺寸数字或视图可挪位置；滚轮缩放，拖空白处平移，双击中键放满')]
        if model_page and any('refs' not in dim for dim in paper.dims):
            notes.insert(1, tr('旧图的坐标尺寸不会更新；选中尺寸后可重选引用'))
        if model_page and any('projection:' in ref for dim in paper.dims for ref in (dim.get('refs') or []) if isinstance(ref, str)):
            notes.insert(1, tr('有些尺寸只能认出当前投影，视图有变化时需要重选'))
        if data and not data.get('exact', True):
            notes.insert(0, tr('模型有 {} 个面，使用网格消隐：曲线用折线表示，不能点圆标直径').format(data['faces']))
        if self._assembly_source():
            notes.insert(0, tr('工程图使用装配体保存时的摆放。保存源模型改动后，点“重新投影”；可拖动物料清单和气泡。'))
        broken = sum(paper.dims[index]['view'] in placed for index in paper.broken)
        broken_balloons = self._broken_balloons(paper, placed)
        view_errors = self._view_errors.keys() & paper.derived.keys() if model_page else set()
        warnings = []
        if broken:
            warnings.append(tr('有 {} 个尺寸找不到原来的几何。点图纸上的“?”，再点“重选尺寸引用”').format(broken))
        if view_errors:
            warnings.append(tr('有 {} 个视图无法更新。选中后可重画范围或删除').format(len(view_errors)))
        if broken_balloons:
            warnings.append(tr('有 {} 个气泡找不到可见的零件。点“?”重选引线，或删除气泡').format(broken_balloons))
        return {'source': os.path.basename(part) if part else (tr('当前零件（还没保存）') if data else ''),
                'assembly': self._assembly_source(),
                'ready': bool(data), 'running': self._running, 'error': tr(error) if error else '',
                'canProject': self._can_project(),
                'sheet': paper.size, 'sheets': list(SHEETS), 'scale': scale_text(scale) if placed else '',
                'scaleChoice': 'auto' if paper.scale <= 0 else f'{paper.scale:g}',
                'scales': [{'id': 'auto', 'title': tr('自动')}] + [{'id': f'{value:g}', 'title': scale_text(value)} for value in SCALES],
                'projection': paper.projection, 'projections': [{'id': name, 'title': tr(title)} for name, title in PROJECTIONS.items()],
                'views': [{'id': name, 'title': tr(title), 'on': name in paper.views} for name, title in VIEWS] if model_page else [],
                'hidden': paper.hidden, 'auto': paper.auto, 'centers': paper.centers, 'tool': self._tool, 'hint': tr(self._dimension_hint()),
                'selected': self._selected >= 0, 'canReselect': self._can_reselect(), 'broken': broken, 'warning': '\n'.join(warnings),
                'billOn': self._bom_on, 'canBill': self._bom_on or self._can_bill(), 'canBalloon': self._can_balloon(),
                'balloonSelected': self._selected_balloon >= 0 and not self._tool and not self._running,
                'canRelinkBalloon': self._can_relink_balloon(), 'brokenBalloons': broken_balloons,
                'dimensions': len(paper.dims) if model_page else 0, 'moved': model_page and bool(paper.offsets),
                'size': ' × '.join(number(value) for value in data['size']) + ' mm' if data else '',
                'title': [{'id': key, 'label': tr(label), 'value': self._title[key]} for key, label in TITLE_FIELDS],
                'notes': notes, **self._derived_state(), **self._auto_balloon_state(), **self._page_state()}
