"""Section and detail views: solid cuts, circular clipping, and the drawing document."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genform import drawing_views
from genform.drawing import Drawing
from genform.drawings.view_marks import hatch
from genform.kernel import drawing as projection
from tests.test_documents import FakeApp, plate
from tests.test_evaluate import ask
from tests.test_features import Part, circle, rect


def section(parent='front', first=(-20, 5), last=(20, 5), flip=False, label='A'):
    return dict(kind='section', parent=parent, label=label, scale=0, center=[300, 120], a=first, b=last, flip=flip)


def detail(parent, center, radius, label='B'):
    return dict(kind='detail', parent=parent, label=label, scale=2, center=[75, 80], crop=center, radius=radius)


def offset(path, flip=False, label='A'):
    return dict(kind='section', parent='top', label=label, scale=0, center=[300, 120], path=path, flip=flip)


def segment_gap(center, first, last):
    dx, dy = last[0] - first[0], last[1] - first[1]
    nearest = min(1.0, max(0.0, ((center[0] - first[0]) * dx + (center[1] - first[1]) * dy) / (dx * dx + dy * dy)))
    return math.dist(center, (first[0] + nearest * dx, first[1] + nearest * dy))


class DerivedProjectionTest(unittest.TestCase):
    def project(self, part, names=(), **derived):
        result, error = ask(part.session, 'drawing', {'views': list(names), 'derived': derived})
        self.assertIsNone(error)
        return result

    def test_through_hole_multibody_and_tangent_face_are_hatched_correctly(self):
        part = Part(self)
        part.box(40, 30, 10)
        part.do('extrude', sketch=part.sketch(circle(5, 4, 3), offset=10), distance=-10, op='cut')
        part.do('extrude', sketch=part.sketch(rect(8, 10, 31, 0)), distance=10, op='new')
        part.do('extrude', sketch=part.sketch(rect(8, 9, 47, 0), offset=5), distance=3, op='new')
        result = self.project(part, **{'section-a': section(), 'section-b': section(flip=True, label='B')})
        self.assertFalse(result['errors'])
        view, reverse = (result['views'][key] for key in ('section-a', 'section-b'))
        self.assertEqual(view['box'], [-20, -15, 51, 15])
        self.assertEqual(reverse['box'], [-35, -15, 20, 15])
        self.assertEqual(view['circles'], [[4, -3, 5, True]])
        self.assertEqual(reverse['circles'], [[-4, -3, 5, True]])
        self.assertFalse(view['hidden'])
        self.assertEqual(sorted(len(rings) for _, rings in view['hatch']), [1, 2])
        groups = {len(rings): (body, [[(90 + x, 90 + y) for x, y in ring] for ring in rings])
                  for body, rings in view['hatch']}
        filled = {count: list(hatch(rings, (210, 200), body)) for count, (body, rings) in groups.items()}
        for segments in filled.values():
            self.assertGreater(len(segments), 3)
            self.assertTrue(all(segment_gap((94, 87), *segment) > 4.98 for segment in segments))
        self.assertLess((filled[1][0][1][1] - filled[1][0][0][1]) * (filled[2][0][1][1] - filled[2][0][0][1]), 0)

    def test_diagonal_section_and_miss_do_not_discard_other_views(self):
        part = Part(self)
        part.box(20, 20, 4)
        valid = section('top', (-10, -10), (10, 10))
        miss = section('top', (-10, 15), (10, 15), label='B')
        result = self.project(part, ('top',), **{'section-diag': valid, 'section-miss': miss})
        self.assertEqual(set(result['views']), {'top', 'section-diag'})
        self.assertEqual(set(result['errors']), {'section-miss'})
        x0, y0, x1, y1 = result['views']['section-diag']['box']
        self.assertAlmostEqual(x1 - x0, math.sqrt(800), places=4)
        self.assertEqual(y1 - y0, 4)

    def test_offset_section_cuts_both_rows_in_exact_and_mesh_views(self):
        part = Part(self)
        part.box(80, 50, 12)
        for across, depth in ((-20, -8), (20, 8)):
            part.do('extrude', sketch=part.sketch(circle(3, across, depth), offset=12), distance=-12, op='cut')
        path = [(-38, -8), (0, -8), (0, 8), (38, 8)]
        diagonal = [(-30, -20), (0, 10), (-5, 15), (8, 28)]
        for limit in (900, 0):
            with self.subTest(exact=bool(limit)), patch.object(projection, 'FACE_LIMIT', limit):
                result = self.project(part, **{'section-a': offset(path), 'section-b': offset(path, True, 'B'),
                                              'section-c': offset(diagonal, label='C')})
                self.assertEqual(result['exact'], bool(limit))
                self.assertFalse(result['errors'])
                for name in ('section-a', 'section-b'):
                    view = result['views'][name]
                    self.assertEqual(view['box'], [-40, 0, 40, 12])
                    spans = [sorted((min(point[0] for point in ring), max(point[0] for point in ring)) for ring in rings)
                             for _, rings in view['hatch']]
                    self.assertEqual(sorted(interval for group in spans for interval in group),
                                     [(-40, -23), (-17, 0), (0, 17), (23, 40)])
                    self.assertFalse(any(all(abs(point[0]) < 1e-5 for point in line) for line in view['visible']))
                self.assertTrue(result['views']['section-c']['hatch'])

    def test_offset_path_rejects_reversals_and_unfinished_jogs(self):
        path = [(-20, -5), (0, -5), (0, 5), (20, 5)]
        self.assertEqual(drawing_views.normalize({'section-a': offset(path)})['section-a']['path'], [list(point) for point in path])
        for bad in (path[:3], [*path[:3], (-10, 5)], [*path[:3], (20, 6)], [*path[:2], path[1], path[-1]]):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                drawing_views.normalize({'section-a': offset(bad)})

    def test_detail_clips_visible_hidden_and_round_arcs(self):
        part = Part(self)
        part.box(40, 30, 10)
        part.do('extrude', sketch=part.sketch(circle(4, 14, 3), offset=10), distance=-10, op='cut')
        front, rim, full = (detail('front', (18, 5), 4, 'A'), detail('top', (18, 3), 2), detail('top', (14, 3), 6, 'C'))
        result = self.project(part, ('top',), **{'detail-front': front, 'detail-rim': rim, 'detail-full': full})
        self.assertFalse(result['errors'])
        for name, spec in (('detail-front', front), ('detail-rim', rim), ('detail-full', full)):
            view = result['views'][name]
            self.assertTrue(view['visible'])
            for line in view['visible'] + view['hidden']:
                self.assertTrue(all(math.dist(point, spec['crop']) <= spec['radius'] + 1e-8 for point in line))
        view = result['views']['detail-front']
        self.assertTrue(view['hidden'])
        self.assertFalse(view['snaps'])
        self.assertAlmostEqual(view['visible'][0][0][0], 20)
        cropped, original, entire = (result['views'][name] for name in ('detail-rim', 'top', 'detail-full'))
        self.assertEqual(cropped['circles'], [[14, 3, 4, False]])
        self.assertFalse(cropped['snaps'])
        self.assertEqual(cropped['circle_refs'], entire['circle_refs'])
        self.assertEqual(entire['circle_refs'], original['circle_refs'])
        self.assertEqual(entire['circles'], [[14, 3, 4, True]])
        self.assertAlmostEqual(sum(abs(length) for _, length in cropped['arcs'][0]), 4 * math.asin(0.25))


class DerivedDrawingTest(unittest.TestCase):
    def setUp(self):
        self.part = plate(self)
        self.app = FakeApp(self.part.session)
        self.drawing = Drawing(self.app)
        self.drawing.begin()
        self.drawing.setScale('1')
        self.drawing.toggle('auto')
        for name in ('front', 'left', 'iso'):
            self.drawing.toggleView(name)

    def model_click(self, name, point):
        drawing = self.drawing
        drawing.compose()
        drawing.click(*drawing._to_sheet(drawing._placed[name], point), 0.09)

    def define(self, tool, first, last):
        if not self.drawing.state['tool']:
            self.drawing.useTool(tool)
        self.model_click('top', first)
        self.model_click('top', last)
        self.assertIn('preview', self.drawing.compose(), self.app.said)

    def place(self, point):
        self.drawing.hover(*point, 0.09)
        self.drawing.click(*point, 0.09)
        return self.drawing._selected_view

    def test_reproject_keeps_ids_positions_and_detail_dimension_after_save(self):
        drawing = self.drawing
        self.define('section', (10, 5), (40, 5))
        drawing.flipSection()
        cut = self.place((330, 120))
        self.assertTrue(drawing._paper.derived[cut]['flip'])
        self.define('detail', (10, 5), (24, 5))
        self.assertEqual(drawing.state['viewScaleChoice'], '2')
        drawing.setViewScale('3')
        enlarged = self.place((80, 75))
        drawing.useTool('dimension')
        self.model_click(enlarged, (16, 5))
        self.model_click(enlarged, (24, 13))
        self.assertTrue(drawing.cancel())
        reference = drawing._paper.dims[0]['refs'][0]
        self.assertTrue(reference.startswith('model:'))
        drawing.setScale('0.5')
        self.assertEqual(drawing._layout()[0][enlarged][2], 3)
        self.assertEqual(drawing._layout()[0][cut][2], 0.5)
        drawing.compose()
        grab = drawing.grab_at(80, 75, 0.09)
        drawing.drag(grab, 7, 8)
        drawing.drag_done(grab)
        drawing.toggleView('top')
        self.assertIn('top', drawing._paper.views)

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.gform'
            target = Path(folder) / 'sections.gdrw'
            document = self.part.session.document
            document.save(str(source))
            drawing.save(str(target))
            data = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(data['version'], 2)
            self.assertEqual(set(data['derived']), {cut, enlarged})
            self.assertEqual(data['part'], 'source.gform')

            outer = document.find('f1')['params']['shapes'][0]
            inner = document.find('f3')['params']['shapes'][0]
            self.part.do('edit_feature', id='f1', params={'shapes': [dict(outer, w=90)]})
            self.part.do('edit_feature', id='f3', params={'shapes': [dict(inner, r=8)]})
            document.save(str(source))
            self.assertTrue(drawing.open(str(target)))
            composed = drawing.compose()
            self.assertEqual(drawing._placed[enlarged][:3], (87, 83, 3))
            self.assertEqual(drawing._placed[cut][:3], (330, 120, 0.5))
            self.assertEqual(drawing._data['views'][cut]['box'], [-45, 0, 45, 20])
            self.assertEqual(drawing._paper.dims[0]['refs'], [reference])
            self.assertEqual(drawing._paper.dims[0]['r'], 8)
            labels = {item['text'] for item in composed['texts']}
            self.assertTrue({'A-A  1:2', 'B  3:1', 'Ø16'} <= labels)
            self.assertFalse(drawing.state['broken'])

    def test_missed_section_can_be_redefined_without_losing_its_id(self):
        drawing = self.drawing
        self.define('section', (-30, 19), (30, 19))
        key = self.place((90, 75))
        outer = self.part.session.document.find('f1')['params']['shapes'][0]
        self.part.do('edit_feature', id='f1', params={'shapes': [dict(outer, h=28)]})
        drawing.project()
        self.assertEqual(drawing._shown(), ['top'])
        self.assertEqual(set(drawing._view_errors), {key})
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'failed.dxf'
            drawing.export(str(target))
            self.assertFalse(target.exists())
            self.assertIn('重画', self.app.said[-1])
        drawing.selectView(key)
        drawing.redefineView()
        self.define('section', (-30, 5), (30, 5))
        self.assertEqual(self.place((90, 75)), key)
        self.assertFalse(drawing._view_errors)
        drawing.deleteSelected()
        self.assertNotIn(key, drawing._shown())
        drawing.toggleView('top')
        self.assertFalse(drawing._paper.views)

    def test_cancel_drops_delayed_result_and_preview_is_not_exported(self):
        drawing = self.drawing
        drawing.useTool('detail')
        self.model_click('top', (10, 5))
        waiters = []
        query = self.part.session.query

        def defer(mode, values, done):
            query(mode, values, lambda result, error: waiters.append((done, result, error)))

        with patch.object(self.part.session, 'query', side_effect=defer):
            self.model_click('top', (23, 5))
        self.assertTrue(drawing.state['running'])
        checkpoint = drawing._edit_revision
        self.assertTrue(drawing.can_undo())
        drawing.undo()
        self.assertEqual(drawing._edit_revision, checkpoint)
        for done, result, error in waiters:
            done(result, error)
        self.assertFalse(drawing.state['running'])
        self.assertFalse(drawing._paper.derived)
        self.assertIsNone(drawing._view_draft)
        self.define('detail', (10, 5), (23, 5))
        self.assertNotIn('preview', drawing._clean())
        self.assertIn('preview', drawing.compose())

    def test_offset_preview_undo_flip_redefine_and_reopen(self):
        drawing = self.drawing
        drawing.useTool('offset_section')
        path = [(-30, -10), (0, -10), (0, 5), (30, 5)]
        for point in path:
            self.model_click('top', point)
        self.assertTrue(drawing.state['canPreviewOffset'])
        drawing.undoOffsetPoint()
        self.assertFalse(drawing.state['canPreviewOffset'])
        self.model_click('top', (-20, 5))
        self.assertEqual(len(drawing._view_draft['points']), 3)
        self.model_click('top', path[-1])
        drawing.previewOffsetSection()
        self.assertIn('preview', drawing.compose())
        self.assertNotIn('preview', drawing._clean())
        self.assertFalse(drawing._paper.derived)
        drawing.flipSection()
        cut = self.place((330, 110))
        self.assertTrue(drawing._paper.derived[cut]['flip'])
        self.assertEqual(drawing._paper.derived[cut]['path'], path)
        drawing.redefineView()
        self.assertEqual(drawing.state['tool'], 'offset_section')
        drawing.cancel()

        with tempfile.TemporaryDirectory() as folder:
            self.part.session.document.save(str(Path(folder) / 'source.gform'))
            target = Path(folder) / 'offset.gdrw'
            drawing.save(str(target))
            self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['version'], 4)
            self.assertTrue(drawing.open(str(target)))
            self.assertEqual(drawing._paper.derived[cut]['path'], [list(point) for point in path])
            self.assertEqual(drawing._layout()[0][cut][:3], (330, 110, 1))
            drawing.export(str(target.with_suffix('.dxf')))
            result = target.with_suffix('.dxf').read_text(encoding='utf-8')
            self.assertGreaterEqual(result.count('\nLINE\n8\nCUT\n'), 3)
            self.assertIn('\nLINE\n8\nHATCH\n', result)

    def test_history_restores_deleted_derived_view_and_its_dimension(self):
        drawing = self.drawing
        self.define('detail', (10, 5), (24, 5))
        enlarged = self.place((90, 75))
        drawing.useTool('dimension')
        self.model_click(enlarged, (16, 5))
        self.model_click(enlarged, (24, 7))
        drawing.cancel()
        self.assertEqual(drawing._paper.dims[0]['view'], enlarged)
        original = drawing._paper.dims[0]
        drawing.selectView(enlarged)
        drawing.deleteSelected()
        self.assertNotIn(enlarged, drawing._shown())
        self.assertFalse(drawing._paper.dims)
        drawing.undo()
        self.assertEqual(drawing._paper.dims, [original])
        self.assertIn(enlarged, drawing._shown())
        self.assertFalse(drawing.state['broken'])
        self.assertEqual(drawing._layout()[0][enlarged][:3], (90, 75, 2))
        drawing.redo()
        self.assertFalse(drawing._paper.dims)
        self.assertNotIn(enlarged, drawing._shown())

    def test_history_reprojects_flip_without_changing_section_id(self):
        drawing = self.drawing
        self.define('section', (-30, 5), (30, 5))
        cut = self.place((90, 75))
        before = drawing._data['views'][cut]['visible']
        drawing.flipSection()
        after = drawing._data['views'][cut]['visible']
        self.assertNotEqual(before, after)
        drawing.undo()
        self.assertFalse(drawing._paper.derived[cut]['flip'])
        self.assertEqual(drawing._data['views'][cut]['visible'], before)
        drawing.redo()
        self.assertTrue(drawing._paper.derived[cut]['flip'])
        self.assertEqual(drawing._data['views'][cut]['visible'], after)

    def test_undo_delete_sheet_restores_its_derived_view(self):
        drawing = self.drawing
        drawing.addSheet()
        drawing.toggleView('top')
        drawing.renameSheet('Sections')
        self.define('section', (-30, 5), (30, 5))
        cut = self.place((85, 74))
        drawing.deleteSheet()
        self.assertEqual(drawing.state['modelPageCount'], 1)
        self.assertNotIn(cut, drawing._data['views'])
        drawing.undo()
        self.assertEqual(drawing.state['page'], 1)
        self.assertEqual(drawing.state['pages'][1], 'Sections')
        self.assertEqual(drawing._layout()[0][cut][:2], (85, 74))
        self.assertIn(cut, drawing._data['views'])
        drawing.redo()
        self.assertNotIn(cut, drawing._data['views'])

    def test_derived_view_labels_can_repeat_on_separate_sheets(self):
        drawing = self.drawing
        self.define('section', (10, 5), (40, 5))
        first = self.place((330, 120))
        drawing.addSheet()
        drawing.toggleView('top')
        self.define('section', (-30, -10), (30, -10))
        second = self.place((90, 70))
        self.assertEqual([next(iter(paper.derived.values()))['label'] for paper in drawing._sheets], ['A', 'A'])

        with tempfile.TemporaryDirectory() as folder:
            self.part.session.document.save(str(Path(folder) / 'plate.gform'))
            target = Path(folder) / 'section-sheets.gdrw'
            drawing.save(str(target))
            self.assertTrue(drawing.open(str(target)))
            self.assertFalse(drawing.state['error'])
            self.assertEqual(set(drawing._shown()), {'top', first})
            drawing.setPage(1)
            self.assertEqual(set(drawing._shown()), {'top', second})
            self.assertEqual(drawing.compose()['placed'][second][:2], (90, 70))

    def test_worker_builds_previews_and_reprojects_both_views(self):
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from genform.kernel.client import ProcessBuilder

        self.qt = QGuiApplication.instance() or QGuiApplication([])
        self.part.session.builder = ProcessBuilder()
        self.addCleanup(self.part.session.close)
        drawing = self.drawing

        def wait_until_ready():
            for attempt in range(400):
                if not drawing.state['running']:
                    return
                QTest.qWait(25)
            self.fail(f'Kernel did not finish: {drawing.state}')

        identifiers = []
        for tool, last, center in (('section', (38, 5), (320, 85)), ('detail', (23, 5), (80, 70))):
            drawing.useTool(tool)
            self.model_click('top', (10, 5))
            self.model_click('top', last)
            wait_until_ready()
            self.assertIn('preview', drawing.compose(), self.app.said)
            identifiers.append(self.place(center))
        drawing.project()
        wait_until_ready()
        self.assertEqual(drawing._shown(), ['top', *identifiers])
        self.assertTrue(drawing._data['views'][identifiers[0]]['hatch'])
        self.assertEqual(drawing._data['views'][identifiers[1]]['circles'], [[10, 5, 6, True]])
