"""Linked assembly drawings: component visibility, reference updates and exports."""
import json
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QFontDatabase, QGuiApplication, QImage
from PySide6.QtPdf import QPdfDocument
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtTest import QTest

from genform import assembly_document, i18n
from genform.app import AppController
from genform.drawing import Drawing
from genform.drawings.common import MARGIN, TITLE
from genform.drawings.parts_list import BALLOON_RADIUS, TABLE_WIDTH, _table_pages
from genform.kernel import drawing as projection
from genform.kernel.client import ProcessBuilder
from genform.session import Session
from tests.test_documents import FakeApp
from tests.test_drawing_views import detail, offset, section
from tests.test_evaluate import ask
from tests.test_features import Part


class AssemblyDrawingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QGuiApplication.instance() or QGuiApplication([])
        if os.name == 'nt' and isinstance(cls.qt, QGuiApplication) and not QFontDatabase.families():
            for root in QStandardPaths.standardLocations(QStandardPaths.StandardLocation.FontsLocation):
                font = Path(root) / 'msyh.ttc'
                if font.is_file() and QFontDatabase.addApplicationFont(str(font)) >= 0:
                    break

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / 'project'
        self.models = self.folder / 'models'
        self.sheets = self.folder / 'drawings'
        self.models.mkdir(parents=True)
        self.sheets.mkdir()
        self.source = self.models / 'assembly.gasm'
        self.cover = self.box('cover', 20, 20, 4)
        self.bearing = self.box('bearing', 10, 10, 4)
        self.rows = [dict(id='cover', file='cover.gform', name='Cover', move=[0, 0, 6]),
                     dict(id='covered', file='bearing.gform', name='Bearing', move=[0, 0, 0]),
                     dict(id='aside', file='bearing.gform', name='Bearing', move=[30, 0, 0])]
        self.save_assembly()
        self.app = FakeApp(Session())
        self.addCleanup(self.app.session.close)
        self.sheet = Drawing(self.app)

    def box(self, name, width, length, height):
        part = Part(self)
        self.addCleanup(part.session.close)
        part.box(width, length, height)
        part.session.document.save(str(self.models / f'{name}.gform'))
        return part

    def save_assembly(self, **settings):
        data = dict(format=assembly_document.FORMAT, version=1, parts=self.rows, **settings)
        self.source.write_text(json.dumps(data), encoding='utf-8')

    def begin(self):
        self.sheet.setPart(self.source.as_uri())
        self.assertTrue(self.sheet.state['assembly'])
        self.assertTrue(self.sheet.state['ready'], self.sheet.state)
        self.sheet.setScale('1')
        self.sheet.toggle('auto')
        for name in ('front', 'left', 'iso'):
            self.sheet.toggleView(name)

    def on_view(self, point, view='top'):
        self.sheet.compose()
        return self.sheet._to_sheet(self.sheet._placed[view], point)

    def place_balloon(self, point=(30, 5), spot=(90, 75)):
        sheet = self.sheet
        sheet.useTool('balloon')
        edge = self.on_view(point)
        sheet.hover(*edge, 0.2)
        self.assertEqual(sheet._mark, edge)
        sheet.click(*edge, 0.2)
        sheet.hover(*spot, 0.2)
        self.assertTrue(any(item.get('kind') == 'draft' for item in sheet.compose()['texts']))
        self.assertFalse(any(item.get('kind') == 'draft' for item in sheet._clean()['texts']))
        sheet.click(*spot, 0.2)
        self.assertTrue(sheet.cancel())
        self.assertEqual(sheet.state['tool'], '')

    def test_exact_and_mesh_keep_only_visible_components_in_base_and_derived_views(self):
        params = dict(assembly=str(self.source), views=['top', 'iso'], derived={
            'detail-a': detail('top', (9, 9), 3), 'section-b': section('front', (-20, 2), (40, 2)),
            'section-c': offset([(-8, -3), (0, -3), (0, 2), (34, 2)], label='C')})
        for limit in (900, 0):
            with self.subTest(exact=bool(limit)), patch.object(projection, 'FACE_LIMIT', limit):
                result, error = ask(self.app.session, 'drawing', params)
                self.assertIsNone(error)
                self.assertEqual(result['exact'], bool(limit))
                self.assertFalse(result['errors'])
                views = result['views']
                self.assertEqual(set(views['top']['components']), {'cover', 'aside'})
                self.assertEqual(set(views['iso']['components']), {'cover', 'aside', 'covered'})
                self.assertEqual(set(views['detail-a']['components']), {'cover'})
                self.assertTrue(all(math.dist(point, (9, 9)) <= 3.00001
                                    for line in views['detail-a']['components']['cover'] for point in line))
                self.assertIn('aside', views['section-b']['components'])
                self.assertEqual(len(views['section-b']['hatch']), 2)
                self.assertEqual(set(views['section-c']['components']), {'cover', 'covered', 'aside'})
                self.assertEqual([(row['number'], row['count'], row['parts']) for row in result['bom']],
                                 [(1, 2, ['covered', 'aside']), (2, 1, ['cover'])])
                if limit:
                    refs = [ref for _, ref in views['top']['snaps']]
                    self.assertTrue(any(ref.startswith('model:cover:') for ref in refs), refs)
                    self.assertTrue(any(ref.startswith('model:aside:') for ref in refs), refs)

    def test_saved_face_mate_follows_an_edited_source_part(self):
        def cap(part, name):
            return next(row['ref'] for row in part.session.model['mate_faces'].values()
                        if row['ref'].get('support', {}).get('cap') == name)

        mates = [dict(kind='plane', part=2, to=0, value='=gap', flip=False,
                      face=cap(self.bearing, 'start'), target=cap(self.cover, 'end'))]
        self.rows[2]['move'] = [30, 0, 90]
        self.save_assembly(mates=mates, params={'gap': 2})
        sheet = self.sheet
        sheet.begin(str(self.source))
        self.assertFalse(sheet.state['error'])
        self.assertEqual(sheet._data['size'], [45, 20, 16])
        front = sheet._data['views']['front']
        self.assertEqual({point[1] for line in front['components']['aside'] for point in line}, {12, 16})

        self.cover.do('edit_feature', id='f2', params={'distance': 8})
        self.cover.session.document.save(str(self.models / 'cover.gform'))
        sheet.project()
        self.assertFalse(sheet.state['error'])
        self.assertEqual(sheet._data['size'], [45, 20, 20])
        front = sheet._data['views']['front']
        self.assertEqual({point[1] for line in front['components']['aside'] for point in line}, {16, 20})
        self.assertEqual(assembly_document.read(self.source)['parts'][2]['move'], [30, 0, 90])

    def test_balloon_tracks_instance_move_and_renumber_then_reports_lost_reference(self):
        self.begin()
        sheet = self.sheet
        sheet.toggleBill()
        self.place_balloon()
        self.assertEqual(sheet._paper.balloons[0]['part'], 'aside')
        self.assertEqual(sheet._paper.balloon_links, [(1, (30.0, 5.0))])

        self.rows.reverse()
        self.rows[0]['move'] = ['=travel', 3, 0]
        self.rows.append(dict(id='mirrored', file='cover.gform', name='A Cover', move=[-40, 4, 0], mirror=True))
        self.save_assembly(params={'travel': 36})
        stale = self.sheets / 'stale.dxf'
        sheet.export(str(stale))
        self.assertFalse(stale.exists())
        sheet.project()
        self.assertEqual(sheet._paper.balloon_links, [(2, (36.0, 8.0))])
        self.assertEqual(sheet._paper.balloons[0]['at'], (90, 75))

        self.rows[0]['move'] = [0, 0, 0]
        self.save_assembly()
        sheet.project()
        self.assertEqual(sheet.state['brokenBalloons'], 1)
        self.assertNotIn('aside', sheet._data['views']['top']['components'])
        self.assertTrue(any(item['text'] == '?' for item in sheet.compose()['texts']))
        sheet.export(str(stale))
        self.assertFalse(stale.exists())
        self.assertIn('气泡', self.app.said[-1])

        self.rows[0]['move'] = [36, 3, 0]
        self.save_assembly()
        sheet.project()
        self.assertEqual(sheet._paper.balloon_links, [(2, (36.0, 8.0))])
        del self.rows[0]
        self.save_assembly()
        sheet.project()
        self.assertEqual(sheet.state['brokenBalloons'], 1)
        self.assertEqual(sheet._paper.balloons[0]['part'], 'aside')
        sheet.click(90, 75, 0.2)
        self.assertTrue(sheet.state['canRelinkBalloon'])
        sheet.relinkBalloon()
        sheet.click(*self.on_view((0, -10)), 0.2)
        self.assertEqual(sheet._paper.balloons[0]['part'], 'cover')
        self.assertEqual(sheet._paper.balloon_links, [(3, (0.0, -10.0))])
        self.assertEqual(sheet.state['brokenBalloons'], 0)

    def test_project_discards_changed_or_old_source_result(self):
        self.begin()
        sheet = self.sheet
        query, replies = self.app.session.query, []

        def defer(mode, values, done):
            query(mode, values, lambda result, error: replies.append((done, result, error)))

        with patch.object(self.app.session, 'query', side_effect=defer):
            sheet.project()
        old = sheet._projection_stamp
        before = sheet._data['size']
        part = self.bearing
        outline = part.session.document.find('f1')['params']['shapes'][0]
        part.do('edit_feature', id='f1', params={'shapes': [dict(outline, w=18)]})
        part.session.document.save(str(self.models / 'bearing.gform'))
        self.assertNotEqual(sheet._part_stamp(), old)
        done, result, error = replies.pop()
        done(result, error)
        self.assertIn('源模型在投影时变了', sheet.state['error'])
        self.assertEqual(sheet._data['size'], before)
        sheet.resume()
        self.assertFalse(sheet.state['error'])
        self.assertEqual(sheet._data['size'][0], before[0] + 4)

        with patch.object(self.app.session, 'query', side_effect=defer):
            sheet.project()
            sheet.useTool('')
            sheet.setPart(self.models / 'cover.gform')
        for done, result, error in replies:
            done(result, error)
        self.assertFalse(sheet.state['assembly'])
        self.assertFalse(sheet.state['canBill'])
        self.assertFalse(sheet.state['error'])
        self.assertEqual(sheet._data['size'], [20, 20, 4])

    def test_component_ids_survive_legacy_read_and_real_assembly_save(self):
        self.rows = [{key: value for key, value in row.items() if key != 'id'} for row in self.rows]
        self.save_assembly()
        data = assembly_document.read(self.source)
        parts = assembly_document.components(data, self.source)
        reordered = assembly_document.components(dict(data, parts=list(reversed(self.rows))), self.source)
        identifiers = [part['id'] for part in parts]
        self.assertEqual(len(set(identifiers)), 3)
        self.assertEqual(identifiers, [part['id'] for part in reversed(reordered)])

        with patch.dict(os.environ, {'GENFORM_SETTINGS': str(self.folder / 'settings.json')}):
            app = AppController(Session())
        self.addCleanup(app.session.close)
        notices = []
        app.notice.connect(notices.append)
        app.openDocument(str(self.source))
        self.assertEqual(app.docKind, 'assembly')
        app.sim.placePart(2, 'move', 0, '40')
        app.runAction('assembly.drawing')
        self.assertEqual(app.docKind, 'assembly')
        self.assertIn('请先保存装配体', notices[-1])
        app.saveDocument('')
        stored = assembly_document.read(self.source)
        self.assertEqual([row['id'] for row in stored['parts']], identifiers)
        app.runAction('assembly.drawing')
        self.assertEqual(app.docKind, 'drawing')
        self.assertTrue(app.drawing.state['assembly'])
        self.assertEqual(app.drawing._data['size'], [55, 20, 10])
        self.assertFalse(app._action_allowed('drawing.edit_part'))
        app.backToPart()
        self.assertEqual(app.docKind, 'drawing')

    def test_table_and_balloon_drag_save_reopen_move_folder_and_export_dxf(self):
        self.begin()
        sheet = self.sheet
        sheet.toggleBill()
        self.place_balloon()
        left, top = sheet._table_place()
        table = sheet.grab_at(left + 7, top + 3, 0.2)
        self.assertEqual(table['kind'], 'bom')
        sheet.drag(table, -80, 35)
        self.assertIsNone(sheet._bom_at)
        self.assertTrue(sheet.drag_done(table))
        self.assertEqual(sheet._bom_at, (left - 80, top + 35))
        balloon = sheet.grab_at(90, 75, 0.2)
        self.assertEqual(balloon['kind'], 'balloon')
        sheet.drag(balloon, 10, 13)
        sheet.cancel()
        self.assertEqual(sheet._paper.balloons[0]['at'], (90, 75))
        balloon = sheet.grab_at(90, 75, 0.2)
        sheet.drag(balloon, 10, 13)
        sheet.drag_done(balloon)

        path = self.sheets / 'linked.gdrw'
        sheet.save(path)
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(data['version'], 3)
        self.assertEqual(data['assembly'], '../models/assembly.gasm')
        self.assertEqual(data['balloons'][0]['part'], 'aside')
        self.assertNotIn('number', data['balloons'][0])
        moved = self.folder.parent / 'moved'
        shutil.copytree(self.folder, moved)
        self.assertTrue(sheet.open(str(moved / 'drawings' / path.name)))
        self.assertEqual(sheet._source, str(moved / 'models' / self.source.name))
        self.assertEqual(sheet._paper.balloons[0]['at'], [100, 88])
        self.assertEqual(sheet._bom_at, [left - 80, top + 35])
        self.assertTrue(sheet.state['billOn'])
        self.assertFalse(sheet.state['warning'])

        sheet.export(str(path.with_suffix('.dxf')))
        dxf = path.with_suffix('.dxf').read_text(encoding='utf-8')
        self.assertIn('\nTEXT\n8\nBOM\n', dxf)
        self.assertIn('\nTEXT\n8\nBALLOON\n10\n100.0000\n', dxf)
        self.assertIn('\nSOLID\n8\nBALLOON\n', dxf)

    def test_read_back_parts_list_and_balloon_in_pdf_svg_and_png(self):
        if not isinstance(self.qt, QGuiApplication):
            self.skipTest('Render this test with a QGuiApplication')
        self.begin()
        sheet = self.sheet
        sheet.toggleBill()
        self.place_balloon()
        path = self.sheets / 'exports.gdrw'
        for suffix in ('pdf', 'svg', 'png'):
            sheet.export(str(path.with_suffix(f'.{suffix}')))
        pdf = QPdfDocument()
        try:
            self.assertEqual(pdf.load(str(path.with_suffix('.pdf'))), QPdfDocument.Error.None_)
            self.assertEqual(pdf.pageCount(), 1)
            labels = pdf.getAllText(0).text().split()
            self.assertTrue({'Bearing', 'Cover', '2'} <= set(labels), labels)
            self.assertGreaterEqual(labels.count('1'), 2)
        finally:
            pdf.close()
        svg = path.with_suffix('.svg')
        self.assertTrue(QSvgRenderer(str(svg)).isValid())
        self.assertIn('Bearing', svg.read_text(encoding='utf-8'))
        image = QImage(str(path.with_suffix('.png')))
        self.assertEqual((image.width(), image.height()), (3360, 2376))
        bx, by = sheet._table_place()
        self.assertLess(image.pixelColor(round(bx * 8), round((by + 2) * 8)).lightness(), 180)
        self.assertLess(image.pixelColor(round((90 + 4.1) * 8), 75 * 8).lightness(), 180)

    def test_long_parts_list_continues_on_numbered_pages_and_exports(self):
        if not isinstance(self.qt, QGuiApplication):
            self.skipTest('Render this test with a QGuiApplication')
        for index in range(48):
            name = f'Part-{index:02d}'
            filename = f'{name}.gform'
            shutil.copyfile(self.models / 'bearing.gform', self.models / filename)
            self.rows.append(dict(id=f'instance-{index}', name=name, file=filename,
                                  move=[55 + 12 * (index % 8), -25 + 12 * (index // 8), 0]))
        self.save_assembly()
        self.begin()
        sheet = self.sheet
        sheet.setSheet('A4')
        self.place_balloon(spot=(90, 60))
        sheet.toggleBill()
        target = self.sheets / 'pages.gdrw'
        sheet.save(target)
        initial = sheet.state['pages']
        self.assertEqual(len(initial), 3)
        undo_count = len(sheet._undo)
        seen = []
        expected = sheet._data['bom']
        for page in range(3):
            sheet.setPage(page)
            out = sheet.compose()
            self.assertEqual(bool(out['paths']), not page)
            self.assertEqual(bool([item for item in out['texts'] if item.get('kind') == 'balloon']), not page)
            table = [points for kind, points in out['lines'] if kind == 'bom'][0]
            self.assertLess(max(point[1] for point in table), out['size'][1] - MARGIN - TITLE[1])
            labels = [item['text'] for item in out['texts'] if item.get('kind') == 'bom']
            self.assertIn(i18n.tr('名称'), labels)
            self.assertIn(i18n.tr('第 {} / {} 页').format(page + 1, 3), [item['text'] for item in out['texts']])
            seen.extend(label for label in labels if label in {row['name'] for row in expected})
        self.assertEqual(seen, [row['name'] for row in expected])
        self.assertFalse(sheet.dirty)
        self.assertEqual(len(sheet._undo), undo_count)
        self.assertIsNone(sheet.grab_at(*self.on_page_corner(), 0.2))

        for suffix in ('pdf', 'dxf', 'svg', 'png'):
            sheet.export(str(target.with_suffix(f'.{suffix}')))
        pdf = QPdfDocument()
        try:
            self.assertEqual(pdf.load(str(target.with_suffix('.pdf'))), QPdfDocument.Error.None_)
            self.assertEqual(pdf.pageCount(), 3)
            texts = [pdf.getAllText(page).text() for page in range(3)]
            self.assertIn('Bearing', texts[0])
            self.assertIn('Part-47', texts[2])
            self.assertTrue(all(sum(row['name'] in text for text in texts) == 1 for row in expected))
        finally:
            pdf.close()
        dxf = target.with_suffix('.dxf').read_text(encoding='utf-8')
        self.assertIn('Part-47', dxf)
        self.assertNotIn('Bearing', dxf)
        self.assertNotIn('\nTEXT\n8\nBALLOON\n', dxf)
        svg = target.with_suffix('.svg')
        self.assertTrue(QSvgRenderer(str(svg)).isValid())
        self.assertIn('Part-47', svg.read_text(encoding='utf-8'))
        image = QImage(str(target.with_suffix('.png')))
        self.assertEqual((image.width(), image.height()), (2376, 1680))
        self.assertLess(image.pixelColor(round((297 - TABLE_WIDTH) * 4), round((MARGIN + 2) * 8)).lightness(), 180)
        self.assertEqual(sheet.state['page'], 2)

        sheet.setBillSeparate(True)
        sheet.setBillRowLimit(10)
        self.assertEqual(len(sheet.state['pages']), 6)
        self.assertFalse(any(item.get('kind') == 'bom' for item in sheet._clean(0)['texts']))
        sheet.undo()
        self.assertEqual(len(sheet.state['pages']), 4)
        sheet.undo()
        self.assertEqual(sheet.state['pages'], initial)
        self.assertFalse(sheet.dirty)
        sheet.redo()
        sheet.redo()
        self.assertEqual(len(sheet.state['pages']), 6)
        sheet.save(target)
        data = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(data['version'], 5)
        self.assertEqual(data['bom']['max_rows'], 10)
        self.assertTrue(data['bom']['separate'])
        self.assertTrue(sheet.open(str(target)))
        self.assertFalse(sheet.can_undo())
        self.assertEqual(len(sheet.state['pages']), 6)
        self.assertEqual(sheet.state['page'], 0)
        sheet.setPage(5)
        del self.rows[3:]
        self.save_assembly()
        sheet.project()
        self.assertEqual(len(sheet.state['pages']), 2)
        self.assertEqual(sheet.state['page'], 1)
        self.assertEqual(sheet._paper.balloon_links[0][0], 1)
        self.assertFalse(sheet.dirty)

    def on_page_corner(self):
        width, _ = self.sheet.compose()['size']
        return (width - TABLE_WIDTH) / 2 + 3, MARGIN + 3

    def test_mixed_paper_sizes_and_parts_list_export_with_independent_balloons(self):
        if not isinstance(self.qt, QGuiApplication):
            self.skipTest('Render this test with a QGuiApplication')
        self.begin()
        sheet = self.sheet
        sheet.renameSheet('Overview')
        self.place_balloon()
        sheet.toggleBill()
        sheet.setBillSeparate(True)
        sheet.setBillRowLimit(1)
        sheet.setPage(2)
        self.assertFalse(sheet.state['modelPage'])
        sheet.addSheet()
        sheet.renameSheet('Service Detail')
        sheet.setSheet('A4')
        sheet.setScale('0.5')
        sheet.toggleView('top')
        self.place_balloon(point=(0, -10), spot=(80, 60))
        self.assertEqual(sheet.state['modelPageCount'], 2)
        self.assertEqual(sheet.state['page'], 1)
        target = self.sheets / 'mixed.gdrw'
        sheet.save(target)
        data = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(data['version'], 6)
        self.assertEqual([page['balloons'][0]['part'] for page in data['sheets']], ['aside', 'cover'])
        self.assertTrue(sheet.open(str(target)))
        self.assertFalse(sheet.can_undo())
        self.assertEqual(sheet.state['pages'][:2], ['Overview', 'Service Detail'])
        sheet.setPage(1)
        self.assertEqual((sheet.state['sheet'], sheet.state['scale']), ('A4', '1:2'))

        for suffix in ('pdf', 'dxf', 'svg', 'png'):
            sheet.export(str(target.with_suffix(f'.{suffix}')))
        pdf = QPdfDocument()
        try:
            self.assertEqual(pdf.load(str(target.with_suffix('.pdf'))), QPdfDocument.Error.None_)
            self.assertEqual(pdf.pageCount(), 4)
            for index, (width, height) in enumerate([(420, 297), (297, 210), (420, 297), (420, 297)]):
                size = pdf.pagePointSize(index)
                self.assertAlmostEqual(size.width() * 25.4 / 72, width, delta=0.6)
                self.assertAlmostEqual(size.height() * 25.4 / 72, height, delta=0.6)
            for index, label in enumerate(('Overview', 'Service Detail', 'Bearing', 'Cover')):
                self.assertIn(label, pdf.getAllText(index).text())
        finally:
            pdf.close()
        dxf = target.with_suffix('.dxf').read_text(encoding='utf-8')
        self.assertEqual(dxf.count('\nTEXT\n8\nBALLOON\n'), 1)
        self.assertIn('Service Detail', dxf)
        self.assertNotIn('Overview', dxf)
        svg = QSvgRenderer(str(target.with_suffix('.svg')))
        self.assertEqual((svg.viewBox().width(), svg.viewBox().height()), (297, 210))
        image = QImage(str(target.with_suffix('.png')))
        self.assertEqual((image.width(), image.height()), (2376, 1680))
        self.assertEqual(sheet.state['page'], 1)

        self.rows.pop()
        self.save_assembly()
        sheet.project()
        self.assertFalse(sheet.state['brokenBalloons'])
        blocked = self.sheets / 'broken.pdf'
        sheet.export(str(blocked))
        self.assertFalse(blocked.exists())
        self.assertIn('气泡', self.app.said[-1])
        current = self.sheets / 'current.dxf'
        sheet.export(str(current))
        self.assertTrue(current.exists())
        sheet.setPage(0)
        self.assertEqual(sheet.state['brokenBalloons'], 1)

    def test_oversized_cell_continues_without_losing_text(self):
        name = 'X' * 2600
        pages = _table_pages([dict(number=27, name=name, spec='', material='', count=12)], 154.0)
        self.assertGreater(len(pages), 1)
        fragments = []
        for grid, height in pages:
            self.assertLessEqual(height, 154.0 + 1e-8)
            self.assertGreater(len(grid), 1)
            for _, cells in grid[1:]:
                self.assertEqual(cells[0], ['27'])
                fragments.extend(cells[1])
        self.assertEqual(''.join(fragments), name)

    def test_auto_balloon_preview_groups_visible_copies_and_leaves_manual_balloons(self):
        self.rows.append(dict(self.rows[-1], id='other', move=[-30, 0, 0]))
        self.save_assembly()
        self.begin()
        sheet = self.sheet
        sheet.toggleBill()
        target = self.sheets / 'auto.gdrw'
        sheet.save(target)
        preview = lambda: sheet.click(*self.on_view((0, 0)), 0.2)
        sheet.useTool('auto_balloon')
        preview()
        self.assertTrue(sheet.state['canPlaceAutoBalloons'], sheet.state)
        drafts = sheet._auto_balloon_draft['balloons']
        self.assertEqual([sheet._bom_numbers[item['part']] for item in drafts], [1, 2])
        self.assertNotIn('covered', {item['part'] for item in drafts})
        self.assertFalse(sheet.dirty)
        self.assertFalse(sheet._paper.balloons)
        self.assertEqual([item['text'] for item in sheet.compose()['texts'] if item.get('kind') == 'draft'], ['1', '2'])
        sheet.export(str(target.with_suffix('.dxf')))
        self.assertNotIn('\nTEXT\n8\nBALLOON\n', target.with_suffix('.dxf').read_text(encoding='utf-8'))
        sheet.save(target)
        self.assertFalse(json.loads(target.read_text(encoding='utf-8'))['balloons'])
        self.assertTrue(sheet.cancel())
        self.assertIsNone(sheet._auto_balloon_draft)
        self.assertFalse(sheet.dirty)

        self.place_balloon()
        manual = dict(sheet._paper.balloons[0])
        sheet.useTool('auto_balloon')
        preview()
        self.assertEqual([item['part'] for item in sheet._auto_balloon_draft['balloons']], ['cover'])
        sheet.setAutoBalloonOptions('top', True)
        drafts = sheet._auto_balloon_draft['balloons']
        self.assertEqual([item['part'] for item in drafts], ['other', 'cover'])
        self.assertEqual(sheet._auto_balloon_draft['missed'], 0)
        top = self.on_view((0, 10))[1]
        (width, height) = sheet.compose()['size']
        left, down = sheet._table_place()
        bottom = down + sheet._table_grid()[1]
        for bubble in drafts:
            across, vertical = bubble['at']
            self.assertTrue(MARGIN + BALLOON_RADIUS < across < width - MARGIN - BALLOON_RADIUS)
            self.assertTrue(MARGIN + BALLOON_RADIUS < vertical < min(top, height - MARGIN) - BALLOON_RADIUS)
            self.assertFalse(left - BALLOON_RADIUS <= across <= left + TABLE_WIDTH + BALLOON_RADIUS
                             and down - BALLOON_RADIUS <= vertical <= bottom + BALLOON_RADIUS)
        self.assertGreater(math.dist(*(bubble['at'] for bubble in drafts)), 2 * BALLOON_RADIUS)
        sheet.placeAutoBalloons()
        self.assertTrue(sheet.dirty)
        self.assertEqual(sheet._paper.balloons, [manual, *drafts])
        self.assertFalse(sheet.state['tool'])
        self.assertEqual([link[0] for link in sheet._paper.balloon_links], [1, 1, 2])
        self.sheet.undo()
        self.assertEqual(sheet._paper.balloons, [manual])
        self.sheet.redo()
        self.assertEqual(sheet._paper.balloons, [manual, *drafts])

        sheet.save(target)
        stored = json.loads(target.read_text(encoding='utf-8'))['balloons']
        self.assertTrue(sheet.open(str(target)))
        self.assertEqual(sheet._paper.balloons, stored)
        sheet.export(str(target.with_suffix('.dxf')))
        dxf = target.with_suffix('.dxf').read_text(encoding='utf-8')
        self.assertEqual(dxf.count('\nTEXT\n8\nBALLOON\n'), 3)

    def test_auto_balloon_can_switch_blocked_side_and_discards_stale_preview(self):
        self.begin()
        sheet = self.sheet
        origin = self.on_view((0, 0))
        view = sheet.grab_at(*origin, 0.2)
        sheet.drag(view, 0, 25 - origin[1])
        sheet.drag_done(view)
        sheet.useTool('auto_balloon')
        sheet.setAutoBalloonOptions('top', False)
        sheet.click(*self.on_view((0, 0)), 0.2)
        self.assertEqual(sheet._auto_balloon_draft['missed'], 2)
        self.assertFalse(sheet.state['canPlaceAutoBalloons'])
        sheet.setAutoBalloonOptions('bottom', False)
        self.assertEqual(len(sheet._auto_balloon_draft['balloons']), 2)
        sheet.setSheet('A4')
        self.assertIsNone(sheet._auto_balloon_draft)
        sheet.click(*self.on_view((0, 0)), 0.2)
        self.assertTrue(sheet.state['canPlaceAutoBalloons'])
        self.rows[-1]['move'] = [40, 0, 0]
        self.save_assembly()
        sheet.placeAutoBalloons()
        self.assertFalse(sheet._paper.balloons)
        self.assertIsNone(sheet._auto_balloon_draft)
        self.assertIn('重新投影', self.app.said[-1])

    def test_worker_rebuilds_saved_assembly_and_preserves_balloons(self):
        self.begin()
        self.place_balloon()
        sheet = self.sheet
        saved = self.sheets / 'worker.gdrw'
        sheet.save(saved)
        self.app.session.builder = ProcessBuilder()
        self.rows[-1]['move'] = [50, 7, 0]
        self.save_assembly()
        self.assertTrue(sheet.open(str(saved)))
        for _ in range(400):
            if not sheet.state['running']:
                break
            QTest.qWait(25)
        self.assertFalse(sheet.state['running'], sheet.state)
        self.assertFalse(sheet.state['error'])
        self.assertEqual(sheet._paper.balloon_links, [(1, (50.0, 12.0))])
