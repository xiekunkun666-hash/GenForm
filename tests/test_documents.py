"""工程图和装配体文档: 投影、排版、标尺寸、存取、导出 (不开窗口)。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal

from genform.document import Document
from genform.drawing import Drawing, scale_text
from genform.session import Session
from genform.simulation import Simulation
from tests.test_evaluate import ask
from tests.test_features import Part, circle, point, rect


class FakeApp(QObject):
    """控制器的替身: 工程图和装配体只用到它的会话、提示和几个信号。"""
    changed = Signal()
    notice = Signal(str)
    languageChanged = Signal()

    def __init__(self, session):
        super().__init__()
        self.session, self.viewport, self.said = session, None, []
        self.notice.connect(self.said.append)

    def _leave_modes(self):
        return True

    def _drop_context(self):
        pass


def plate(case):
    """80 × 50 × 20 的板, 上面一个 Φ12 深 8 的盲孔 (圆心在 10, 5)。"""
    part = Part(case)
    part.box(80, 50, 20)
    part.do('extrude', sketch=part.sketch({'type': 'circle', 'cx': 10, 'cy': 5, 'r': 6}, offset=20), distance=-8, op='cut')
    return part


class ProjectionTest(unittest.TestCase):
    def test_three_views(self):
        result, error = ask(plate(self).session, 'drawing', {'views': ['front', 'top', 'left', 'iso']})
        self.assertIsNone(error)
        self.assertEqual([round(value, 3) for value in result['size']], [80.0, 50.0, 20.0])
        views = result['views']
        self.assertEqual([round(value, 3) for value in views['front']['box']], [-40.0, 0.0, 40.0, 20.0])
        self.assertEqual([round(value, 3) for value in views['top']['box']], [-40.0, -25.0, 40.0, 25.0])
        self.assertEqual([round(value, 3) for value in views['left']['box']], [-25.0, 0.0, 25.0, 20.0])
        self.assertEqual(views['top']['circles'], [[10.0, 5.0, 6.0, True]])
        self.assertTrue(views['front']['hidden'])               # 主视图里盲孔是被挡住的: 虚线
        self.assertFalse(views['iso']['hidden'])                # 轴测图不要虚线

    def test_six_orthographic_directions(self):
        part = Part(self)
        part.do('extrude', sketch=part.sketch(rect(80, 50, 12, 7), offset=5), distance=20)
        part.do('extrude', sketch=part.sketch(circle(4, 15, 10), offset=25), distance=-8, op='cut')
        boxes = {'front': [-28, 5, 52, 25], 'back': [-52, 5, 28, 25],
                 'top': [-28, -18, 52, 32], 'bottom': [-28, -32, 52, 18],
                 'left': [-32, 5, 18, 25], 'right': [-18, 5, 32, 25]}
        result, error = ask(part.session, 'drawing', {'views': list(boxes)})
        self.assertIsNone(error)
        views = result['views']
        self.assertEqual({name: view['box'] for name, view in views.items()}, boxes)
        self.assertEqual(views['top']['circles'], [[15, 10, 4, True]])
        self.assertFalse(views['bottom']['circles'])
        self.assertTrue(views['bottom']['hidden'])

    def test_hole_feature_keeps_rim_after_diameter_and_center_change(self):
        part = Part(self)
        part.box()
        sketch = part.sketch(point(5, 3), offset=10)
        hole = part.do('hole', sketch=sketch, diameter=6)

        def top():
            result, error = ask(part.session, 'drawing', {'views': ['top']})
            self.assertIsNone(error)
            return result['views']['top']

        before = top()
        ref = before['circle_refs'][0]
        self.assertTrue(ref.startswith('model:'))
        center = part.session.document.find(sketch)['params']['shapes'][0]
        part.do('edit_feature', id=sketch, params={'shapes': [dict(center, x=7, y=4)]})
        part.do('edit_feature', id=hole, params={'diameter': 8})
        after = top()
        self.assertEqual(after['circles'], [[7, 4, 4, True]])
        self.assertEqual(after['circle_refs'], [ref])
        self.assertEqual(dict(after['snaps'])[(7, 4)], 'center:' + ref)


class DrawingTest(unittest.TestCase):
    def setUp(self):
        self.part = plate(self)
        self.app = FakeApp(self.part.session)
        self.drawing = Drawing(self.app)
        self.drawing.begin()

    def texts(self):
        return [item['text'] for item in self.drawing.compose()['texts']]

    def dimension(self, *points, view='top'):
        drawing = self.drawing
        if not drawing.state['tool']:
            drawing.useTool('dimension')
        for x, y in points:
            drawing.compose()
            drawing.click(*drawing._to_sheet(drawing._placed[view], (x, y)), 0.2)
        drawing.useTool('dimension')

    def resize(self, width=100, height=60, radius=8, center=12):
        document = self.part.session.document
        outer = document.find('f1')['params']['shapes'][0]
        inner = document.find('f3')['params']['shapes'][0]
        self.part.do('edit_feature', id='f1', params={'shapes': [dict(outer, w=width, h=height)]})
        self.part.do('edit_feature', id='f3', params={'shapes': [dict(inner, r=radius, cx=center, cy=6)]})

    def select_dimension(self, index):
        drawing = self.drawing
        drawing.compose()
        _, x, y = next(handle for handle in drawing._handles if handle[0] == index)
        drawing.click(x, y, 0.2)
        self.assertTrue(drawing.state['canReselect'])

    def test_layout_and_overall_dimensions(self):
        state = self.drawing.state
        self.assertTrue(state['ready'])
        self.assertEqual(state['scale'], '2:1')                 # A3 上自动挑的比例
        texts = self.texts()
        for value in ('80', '50', '20'):
            self.assertEqual(texts.count(value), 1, value)      # 长宽高各标一次
        placed = self.drawing._placed
        self.assertAlmostEqual(placed['front'][0], placed['top'][0])        # 俯视图在主视图正下方
        self.assertAlmostEqual(placed['front'][1], placed['left'][1])       # 左视图和主视图一样高
        self.assertGreater(placed['top'][1], placed['front'][1])
        self.assertGreater(placed['left'][0], placed['front'][0])
        self.drawing.setScale('0.5')
        self.assertEqual(self.drawing.state['scale'], '1:2')
        self.drawing.toggle('auto')
        self.assertNotIn('80', self.texts())

    def test_projection_switch_repositions_views_without_reprojecting(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (40, -25), (0, -35))
        original = dict(drawing._paper.dims[0])
        self.assertEqual(drawing.state['projection'], 'first')
        query = self.app.session.query
        with patch.object(self.app.session, 'query', wraps=query) as requests:
            for name in ('right', 'bottom', 'back'):
                drawing.toggleView(name)
            self.assertEqual([call.args[1]['views'] for call in requests.call_args_list], [['right'], ['bottom'], ['back']])
            drawing.compose()
            placed = drawing._placed
            self.assertLess(placed['bottom'][1], placed['front'][1])
            self.assertLess(placed['front'][1], placed['top'][1])
            self.assertLess(placed['right'][0], placed['front'][0])
            self.assertLess(placed['front'][0], placed['left'][0])
            self.assertIn('第一角画法　单位 mm', self.texts())
            drawing.setProjection('third')
            drawing.compose()
            placed = drawing._placed
            self.assertLess(placed['top'][1], placed['front'][1])
            self.assertLess(placed['front'][1], placed['bottom'][1])
            self.assertLess(placed['left'][0], placed['front'][0])
            self.assertLess(placed['front'][0], placed['right'][0])
            self.assertLess(placed['right'][0], placed['back'][0])
            self.assertEqual({placed[name][0] for name in ('front', 'top', 'bottom')}, {placed['front'][0]})
            self.assertEqual({placed[name][1] for name in ('front', 'left', 'right', 'back')}, {placed['front'][1]})
            drawing.toggleView('right')
            drawing.toggleView('right')
            self.assertEqual(requests.call_count, 3)
        self.assertEqual(drawing._paper.dims[0], original)
        self.assertIn('第三角画法　单位 mm', self.texts())
        self.assertIn('80', self.texts())

    def test_editable_sheets_share_geometry_but_keep_annotations_and_layout_separate(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (40, -25), (0, -35))
        drawing.compose()
        first_place = drawing._placed['top']
        query = self.app.session.query
        with patch.object(self.app.session, 'query', wraps=query) as requests:
            drawing.addSheet()
            self.assertEqual(drawing.state['page'], 1)
            self.assertFalse(drawing.compose()['placed'])
            drawing.toggleView('top')
            self.assertEqual(requests.call_count, 0)
        drawing.renameSheet(' Bore   detail ')
        drawing.setProjection('third')
        drawing.setSheet('A4')
        drawing.setScale('1')
        drawing.toggle('hidden')
        drawing.compose()
        start = drawing._placed['top']
        drag = drawing.grab_at(*start[:2], 0.2)
        drawing.drag(drag, 9, -5)
        drawing.drag_done(drag)
        self.dimension((16, 5), (28, 5))
        self.assertIn('Ø12', self.texts())
        self.assertNotIn('80', self.texts())
        self.assertEqual(drawing._placed['top'][:3], (start[0] + 9, start[1] - 5, 1))
        self.assertEqual(drawing._clean(0)['placed']['top'], first_place)
        self.assertEqual(drawing.state['page'], 1)
        self.assertEqual(drawing.state['pages'][1], 'Bore detail')
        self.assertIsNone(drawing.compose()['paths'][0][3])

        drawing.setPage(0)
        self.resize()
        drawing.project()
        self.assertIn('100', self.texts())
        drawing.setPage(1)
        self.assertIn('Ø16', self.texts())
        self.assertEqual(drawing.state['sheet'], 'A4')
        self.assertEqual(drawing.state['projection'], 'third')
        self.assertFalse(drawing.state['broken'])

    def test_new_view_after_part_edit_refreshes_existing_views(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (40, -25), (0, -35))
        drawing.toggleView('top')
        self.resize()
        query = self.app.session.query
        with patch.object(self.app.session, 'query', wraps=query) as requests:
            drawing.toggleView('right')
            self.assertEqual(requests.call_args.args[1]['views'], ['front', 'top', 'left', 'right', 'iso'])
            drawing.toggleView('top')
            self.assertEqual(requests.call_count, 1)
        self.assertEqual(drawing.state['broken'], 0)
        self.assertEqual(drawing._data['views']['front']['box'], [-50, 0, 50, 20])
        self.assertEqual(drawing._data['views']['right']['box'], [-30, 0, 30, 20])
        self.assertIn('100', self.texts())

    def test_smart_dimension(self):
        drawing = self.drawing
        drawing.toggle('auto')
        drawing.compose()
        place = drawing._placed['top']
        drawing.useTool('dimension')
        # 俯视图左下角 → 圆心, 往下拉出去: 水平尺寸 = 50
        drawing.click(*drawing._to_sheet(place, (-40, -25)), 0.2)
        drawing.click(*drawing._to_sheet(place, (10, 5)), 0.2)
        drawing.hover(*drawing._to_sheet(place, (-10, -32)), 0.2)
        drawing.click(*drawing._to_sheet(place, (-10, -32)), 0.2)
        self.assertEqual(drawing._paper.dims[-1]['mode'], 'h')
        self.assertIn('50', self.texts())
        # 同样两个点往左拉: 竖直尺寸 = 30
        drawing.click(*drawing._to_sheet(place, (-40, -25)), 0.2)
        drawing.click(*drawing._to_sheet(place, (10, 5)), 0.2)
        drawing.click(*drawing._to_sheet(place, (-46, -10)), 0.2)
        self.assertEqual(drawing._paper.dims[-1]['mode'], 'v')
        self.assertIn('30', self.texts())
        # 点在圆上: 直径
        drawing.click(*drawing._to_sheet(place, (16, 5)), 0.2)
        self.assertEqual(len(drawing._paper.dims), 2)
        drawing.hover(*drawing._to_sheet(place, (20, 15)), 0.2)
        self.assertIn('Ø12', self.texts())
        drawing.click(*drawing._to_sheet(place, (20, 15)), 0.2)
        self.assertIn('Ø12', self.texts())
        self.assertEqual(len(drawing._paper.dims), 3)
        # 选中再删
        drawing.useTool('dimension')
        drawing.compose()
        _, x, y = drawing._handles[0]
        drawing.click(x, y, 0.2)
        self.assertTrue(drawing.state['selected'])
        drawing.deleteSelected()
        self.assertEqual(len(drawing._paper.dims), 2)
        self.assertNotIn('50', self.texts())

    def test_reproject_updates_linked_width_center_and_diameter(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (40, -25), (0, -35))
        self.dimension((-40, -25), (10, 5), (0, -32))
        self.dimension((16, 5), (28, 5))
        refs = [dim['refs'][:] for dim in drawing._paper.dims]
        self.assertTrue(all('model:' in ref for row in refs for ref in row))
        self.assertTrue({'80', '50', 'Ø12'}.issubset(self.texts()))
        self.resize()
        drawing.project()
        self.assertTrue({'100', '62', 'Ø16'}.issubset(self.texts()))
        self.assertEqual(drawing.state['broken'], 0)
        self.assertEqual([dim['refs'] for dim in drawing._paper.dims], refs)
        self.assertEqual(drawing._paper.dims[0]['mode'], 'h')
        self.assertAlmostEqual(drawing._paper.dims[0]['at'], -40)
        self.assertEqual(drawing._paper.dims[-1]['at'], [32, 6])

    def test_drawing_history_cancels_drag_then_undoes_committed_edits(self):
        drawing = self.drawing
        document = self.part.session.document
        self.assertFalse(drawing.can_undo())
        drawing.toggle('auto')
        self.dimension((-40, -25), (40, -25), (0, -35))
        source_revision = document.revision
        with tempfile.TemporaryDirectory() as folder:
            document.save(str(Path(folder) / 'part.gform'))
            target = Path(folder) / 'drawing.gdrw'
            drawing.save(str(target))
            drawing.compose()
            before = drawing._paper.dims[0]['at']
            position = drawing._handles[0][1:]
            checkpoint = drawing._edit_revision
            handle = drawing.grab_at(*position, 0.2)
            drawing.drag(handle, 0, 14)
            drawing.undo()
            self.assertIsNone(drawing._drag)
            self.assertEqual(drawing._edit_revision, checkpoint)
            self.assertFalse(drawing.dirty)
            handle = drawing.grab_at(*position, 0.2)
            for travel in (3, 9, 16):
                drawing.drag(handle, 0, travel)
            drawing.drag_done(handle)
            after = drawing._paper.dims[0]['at']
            self.assertNotEqual(after, before)
            self.assertTrue(drawing.dirty)
            query = self.app.session.query
            with patch.object(self.app.session, 'query', wraps=query) as requests:
                drawing.undo()
                self.assertEqual(drawing._paper.dims[0]['at'], before)
                self.assertFalse(drawing.dirty)
                drawing.redo()
                self.assertEqual(drawing._paper.dims[0]['at'], after)
                self.assertTrue(drawing.dirty)
                drawing.undo()
                drawing.setTitle('number', 'DRAWING-27')
                self.assertFalse(drawing.can_redo())
                self.assertIn('DRAWING-27', self.texts())
                self.assertEqual(requests.call_count, 0)
            self.assertEqual(document.revision, source_revision)

    def test_undo_source_change_restores_linked_annotations_on_latest_source(self):
        drawing = self.drawing
        with tempfile.TemporaryDirectory() as folder:
            first, second = (Path(folder) / f'{name}.gform' for name in ('first', 'second'))
            document = self.part.session.document
            document.save(str(first))
            alternate = Part(self)
            self.addCleanup(alternate.session.close)
            alternate.box(32, 18, 5)
            alternate.session.document.save(str(second))
            drawing.setPart(str(first))
            drawing.toggle('auto')
            self.dimension((-40, -25), (40, -25), (0, -35))
            target = Path(folder) / 'linked.gdrw'
            drawing.save(str(target))
            drawing.setPart(str(second))
            self.assertEqual(drawing._data['size'], [32, 18, 5])
            self.assertFalse(drawing._paper.dims)
            self.resize()
            document.save(str(first))
            drawing.undo()
            self.assertEqual(drawing._source, str(first))
            self.assertEqual(drawing._data['size'], [100, 60, 20])
            self.assertIn('100', self.texts())
            self.assertFalse(drawing.dirty)
            drawing.redo()
            self.assertEqual(drawing._source, str(second))
            self.assertFalse(drawing._paper.dims)
            self.assertTrue(drawing.dirty)

    def test_arc_only_hits_its_visible_span_and_radius_updates(self):
        part = Part(self)
        sketch = part.sketch({'type': 'slot', 'x1': -12, 'y1': 0, 'x2': 12, 'y2': 0, 'w': 12})
        part.do('extrude', sketch=sketch, distance=8)
        self.drawing = Drawing(FakeApp(part.session))
        self.drawing.begin()
        drawing = self.drawing
        drawing.compose()
        place = drawing._placed['top']
        self.assertIsNone(drawing._circle_at(*drawing._to_sheet(place, (6, 0)), 0.2, 'top'))
        self.dimension((18, 0), (29, 0))
        self.assertIn('R6', self.texts())
        slot = part.session.document.find(sketch)['params']['shapes'][0]
        part.do('edit_feature', id=sketch, params={'shapes': [dict(slot, w=16)]})
        drawing.project()
        self.assertEqual(drawing.state['broken'], 0)
        self.assertIn('R8', self.texts())
        drawing.compose()
        _, x, y = drawing._handles[0]
        grab = drawing.grab_at(x, y, 0.2)
        elbow = drawing._paper.dims[0]['at']
        scale = drawing._placed['top'][2]
        drawing.drag(grab, -elbow[0] * scale, (elbow[1] - 1) * scale)
        self.assertTrue(drawing.drag_done(grab))
        sheet = drawing.compose()
        arrow, = [item for item in sheet['arrows'] if item[-1] == 'select']
        tip = drawing._to_view(drawing._placed['top'], *arrow[:2])
        self.assertAlmostEqual(tip[0], 12)
        self.assertAlmostEqual(abs(tip[1]), 8)
        self.assertIn('R8', self.texts())

    def test_drag_dimension_previews_then_preserves_references(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (40, -25), (0, -24))
        before = dict(drawing._paper.dims[0])
        drawing.compose()
        start = drawing._handles[0][1:]
        place = drawing._placed['top']
        drawing.dirty = False

        self.assertEqual(drawing._view_at(*start), 'top')
        grab = drawing.grab_at(*start, 0.2)
        self.assertEqual(grab['kind'], 'dimension')
        drawing.drag(grab, 6, 22)
        self.assertEqual(drawing._paper.dims[0], before)
        self.assertFalse(drawing.dirty)
        drawing.compose()
        self.assertAlmostEqual(drawing._handles[0][2], start[1] + 22)
        self.assertEqual(drawing._placed['top'], place)
        self.assertAlmostEqual(next(item['y'] for item in drawing._clean()['texts'] if item['text'] == '80'), start[1])
        self.assertTrue(drawing.cancel())
        self.assertFalse(drawing.drag_done(grab))
        self.assertEqual(drawing._paper.dims[0], before)

        grab = drawing.grab_at(*start, 0.2)
        drawing.drag(grab, 6, 22)
        self.assertTrue(drawing.drag_done(grab))
        self.assertTrue(drawing.dirty)
        offset = before['at'] - 22 / place[2]
        self.assertEqual(drawing._paper.dims[0], dict(before, at=offset))
        self.assertEqual(drawing._paper.offsets, {})
        self.resize()
        drawing.project()
        self.assertEqual(drawing._paper.dims[0]['refs'], before['refs'])
        self.assertAlmostEqual(drawing._paper.dims[0]['at'], offset - 5)
        self.assertIn('100', self.texts())

    def test_drag_view_keeps_dimensions_in_local_coordinates(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((16, 5), (28, 5))
        drawing.compose()
        before = dict(drawing._paper.dims[0])
        start = drawing._placed['top'][:2]
        label = drawing._handles[0][1:]
        drawing.dirty = False
        grab = drawing.grab_at(*start, 0.2)
        self.assertEqual(grab['kind'], 'view')
        drawing.drag(grab, 8, -10)
        drawing.compose()
        self.assertEqual(drawing._placed['top'][:2], (start[0] + 8, start[1] - 10))
        self.assertFalse(drawing.state['moved'])
        self.assertTrue(drawing.drag_done(grab))
        self.assertTrue(drawing.state['moved'])
        self.assertEqual(drawing._paper.dims[0], before)
        drawing.compose()
        self.assertEqual(drawing._handles[0][1:], (label[0] + 8, label[1] - 10))

    def test_aligned_dimension_drag_uses_its_normal(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (10, 5), (-15, -10))
        drawing.compose()
        dim = drawing._paper.dims[0]
        self.assertEqual(dim['mode'], 'a')
        grab = drawing.grab_at(*drawing._handles[0][1:], 0.2)
        drawing.dirty = False
        drawing.drag(grab, 50, -30)
        drawing.drag_done(grab)
        self.assertFalse(drawing.dirty)
        grab = drawing.grab_at(*drawing._handles[0][1:], 0.2)
        drawing.drag(grab, 30, 50)
        drawing.drag_done(grab)
        self.assertAlmostEqual(drawing._paper.dims[0]['at'], dim['at'] + (50 ** 2 + 30 ** 2) ** 0.5 / drawing._placed['top'][2])
        self.assertTrue(drawing.dirty)

    def test_deleted_hole_does_not_reattach_to_coincident_replacement(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((16, 5), (29, 5))
        old = dict(drawing._paper.dims[0])
        self.part.do('delete_feature', id='f4')
        replacement = self.part.sketch(circle(6, 10, 5), offset=20)
        self.part.do('extrude', sketch=replacement, distance=-8, op='cut')
        drawing.project()
        self.assertEqual(drawing.state['broken'], 1)
        self.assertIn('?', self.texts())
        self.assertNotIn('Ø12', self.texts())
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, 'broken.dxf')
            drawing.export(target)
            self.assertFalse(os.path.exists(target))
            self.assertIn('重选', self.app.said[-1])
        drawing.toggleView('top')
        self.assertEqual((drawing.state['broken'], len(drawing._paper.dims)), (0, 1))
        drawing.toggleView('top')
        self.assertEqual(drawing.state['broken'], 1)
        self.select_dimension(0)
        drawing.reselectSelected()
        self.assertTrue(drawing.cancel())
        self.assertEqual(drawing._paper.dims[0], old)
        drawing.reselectSelected()
        drawing.click(*drawing._to_sheet(drawing._placed['top'], (16, 5)), 0.2)
        self.assertEqual(drawing.state['broken'], 0)
        self.assertIn('Ø12', self.texts())
        self.assertEqual(drawing._paper.dims[0]['at'], old['at'])
        self.assertNotEqual(drawing._paper.dims[0]['refs'], old['refs'])

    def test_linear_reselect_keeps_direction_and_placement(self):
        drawing = self.drawing
        drawing.toggle('auto')
        self.dimension((-40, -25), (10, 5), (0, -35))
        self.part.do('delete_feature', id='f4')
        drawing.project()
        self.assertEqual(drawing.state['broken'], 1)
        self.select_dimension(0)
        drawing.reselectSelected()
        place = drawing._placed['top']
        for spot in ((-40, -25), (-40, 25), (40, -25)):
            drawing.click(*drawing._to_sheet(place, spot), 0.2)
        self.assertEqual(drawing.state['broken'], 0)
        self.assertEqual(drawing._paper.dims[0]['mode'], 'h')
        self.assertAlmostEqual(drawing._paper.dims[0]['at'], -35)
        self.assertIn('80', self.texts())

    def test_reopen_uses_edited_part_and_exports_updated_dimensions(self):
        with tempfile.TemporaryDirectory() as folder:
            part_path = os.path.join(folder, 'plate.gform')
            target = os.path.join(folder, 'plate.gdrw')
            dxf = os.path.join(folder, 'plate.dxf')
            self.part.session.document.save(part_path)
            drawing = self.drawing
            drawing.toggle('auto')
            self.dimension((-40, -25), (40, -25), (0, -35))
            self.dimension((16, 5), (28, 5))
            drawing.save(target)
            other = Drawing(FakeApp(Part(self).session))
            self.assertTrue(other.open(target))
            self.assertEqual(other.state['broken'], 0)
            self.resize()
            self.part.session.document.save(part_path)
            other.export(dxf)
            self.assertFalse(os.path.exists(dxf))
            self.assertIn('重新投影', other.app.said[-1])
            self.assertTrue(other.open(target))
            self.assertEqual(other.state['broken'], 0)
            self.assertFalse(other.dirty)
            other.export(dxf)
            with open(dxf, encoding='utf-8') as handle:
                labels = handle.read().split('\n1\n')[1:]
            values = {row.splitlines()[0] for row in labels}
            self.assertTrue({'100', '%%c16'}.issubset(values))
            self.assertTrue({'80', '%%c12'}.isdisjoint(values))

    def test_legacy_saved_coordinate_dimension_opens_and_can_be_relinked(self):
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, 'legacy.gdrw')
            self.part.session.document.save(os.path.join(folder, 'plate.gform'))
            legacy = {'format': 'genform-drawing', 'version': 1, 'part': 'plate.gform', 'views': ['top'], 'auto': False,
                      'dimensions': [{'view': 'top', 'kind': 'linear', 'mode': 'h', 'a': [-40, -25], 'b': [40, -25], 'at': -35}]}
            with open(target, 'w', encoding='utf-8') as handle:
                json.dump(legacy, handle)
            self.resize()
            self.part.session.document.save()
            self.assertTrue(self.drawing.open(target))
            self.assertEqual(self.drawing.state['projection'], 'first')
            self.assertEqual(self.drawing.state['broken'], 0)
            self.assertIn('80', self.texts())
            self.select_dimension(0)
            self.drawing.reselectSelected()
            for spot in ((-50, -30), (50, -30)):
                self.drawing.click(*self.drawing._to_sheet(self.drawing._placed['top'], spot), 0.2)
            self.assertTrue(self.drawing._paper.dims[0]['refs'])
            self.assertIn('100', self.texts())

    def test_legacy_part_identities_agree_in_memory_and_on_disk(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'old.gform')
            target = os.path.join(folder, 'old.gdrw')
            legacy = self.part.session.document.to_data()
            for feature in legacy['features']:
                for shape in feature['params'].get('shapes', ()):
                    shape.pop('entity_id', None)
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump(legacy, handle)
            self.part.do('open_document', path=path)
            self.drawing.begin()
            self.drawing.toggle('auto')
            self.dimension((-40, -25), (40, -25), (0, -35))
            refs = self.drawing._paper.dims[0]['refs']
            self.assertTrue(all(ref.startswith('model:') for ref in refs))
            self.drawing.save(target)
            other = Drawing(FakeApp(Session()))
            self.assertTrue(other.open(target))
            self.assertEqual(other.state['broken'], 0)
            self.assertEqual(other._paper.dims[0]['refs'], refs)

    def test_save_open_and_dxf(self):
        with tempfile.TemporaryDirectory() as folder:
            drawing = self.drawing
            target = os.path.join(folder, 'plate.gdrw')
            drawing.save(target)
            self.assertFalse(os.path.isfile(target))            # 零件还没存成文件: 不让存
            self.part.session.document.save(os.path.join(folder, 'plate.gform'))
            drawing.setSheet('A4')
            drawing.toggleView('iso')
            drawing.toggleView('right')
            drawing.setProjection('third')
            drawing.setTitle('designer', '张三')
            drawing.save(target)
            self.assertTrue(os.path.isfile(target))
            self.assertFalse(drawing.dirty)
            other = Drawing(FakeApp(Part(self).session))        # 换一个空的会话打开: 零件从文件里读
            self.assertTrue(other.open(target))
            state = other.state
            self.assertEqual((state['sheet'], state['ready']), ('A4', True))
            self.assertEqual(state['projection'], 'third')
            self.assertEqual({view['id'] for view in state['views'] if view['on']}, {'front', 'top', 'left', 'right'})
            self.assertIn('张三', [item['text'] for item in other.compose()['texts']])
            other.compose()
            dxf = os.path.join(folder, 'plate.dxf')
            other._write_dxf(dxf, other.compose())
            with open(dxf, encoding='utf-8') as handle:
                content = handle.read()
            self.assertIn('HIDDEN', content)
            self.assertIn('第三角画法', content)
            self.assertTrue(content.rstrip().endswith('EOF'))
            self.assertGreater(content.count('LINE'), 20)

    def test_scale_text(self):
        self.assertEqual([scale_text(value) for value in (2, 1, 0.5, 0.02)], ['2:1', '1:1', '1:2', '1:50'])


class DrawingReturnTest(unittest.TestCase):
    def setUp(self):
        from PySide6.QtGui import QGuiApplication
        from genform.app import AppController

        self.qt = QGuiApplication.instance() or QGuiApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.part_path = os.path.join(folder.name, 'plate.gform')
        self.drawing_path = os.path.join(folder.name, 'plate.gdrw')
        patcher = patch.dict(os.environ, {'GENFORM_SETTINGS': os.path.join(folder.name, 'settings.json')})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = AppController(Session())
        self.said = []
        self.app.notice.connect(self.said.append)
        self.addCleanup(self.app.session.close)

    def execute(self, name, **params):
        replies = []
        self.app.session.execute(name, params, replies.append)
        self.assertTrue(replies[-1]['ok'], replies[-1])
        return replies[-1].get('id')

    def edit_width(self, width):
        shape = self.app.session.document.find('f1')['params']['shapes'][0]
        self.execute('edit_feature', id='f1', params={'shapes': [dict(shape, w=width)]})

    def saved_drawing(self):
        part = plate(self)
        part.session.document.save(self.part_path)
        drawing = Drawing(FakeApp(part.session))
        drawing.begin()
        drawing.setProjection('third')
        drawing.toggle('auto')
        drawing.useTool('dimension')
        drawing.compose()
        place = drawing._placed['top']
        for spot in ((-40, -25), (40, -25), (0, -35)):
            drawing.click(*drawing._to_sheet(place, spot), 0.2)
        drawing.save(self.drawing_path)
        self.app.openDocument(self.drawing_path)

    def test_edits_source_part_and_updates_same_unsaved_sheet(self):
        self.saved_drawing()
        self.app.drawing.setTitle('designer', 'Test designer')
        self.app.runPaletteCommand('drawing.edit_part')
        self.assertEqual((self.app.docKind, self.app.session.document.path), ('part', self.part_path))
        self.assertEqual(self.app.returnDrawing, {'name': 'plate', 'save': False})
        self.edit_width(110)
        self.assertTrue(self.app.returnDrawing['save'])
        self.app.runPaletteCommand('drawing.return')
        self.assertEqual(self.app.docKind, 'drawing')
        self.assertFalse(self.app.session.document.dirty)
        self.assertTrue(self.app.drawing.dirty)
        self.assertEqual(self.app.drawing.state['projection'], 'third')
        self.assertIn('Test designer', [item['text'] for item in self.app.drawing.compose()['texts']])
        self.assertEqual(self.app.drawing._data['size'], [110, 50, 20])
        saved = Document()
        saved.open(self.part_path)
        self.assertEqual(saved.find('f1')['params']['shapes'][0]['w'], 110)

    def test_worker_projects_edited_source_after_return(self):
        from PySide6.QtTest import QTest
        from genform.kernel.client import ProcessBuilder

        def wait_until(condition):
            for attempt in range(400):
                if condition():
                    return
                QTest.qWait(30)
            self.fail(f'Kernel did not finish: {drawing.state}')

        self.app.session.builder = ProcessBuilder()
        drawing = self.app.drawing
        self.saved_drawing()
        wait_until(lambda: not drawing.state['running'])
        self.assertEqual(drawing.state['error'], '')
        before = dict(drawing._paper.dims[0])
        self.app.backToPart()
        wait_until(lambda: not self.app.session.busy)
        shape = self.app.session.document.find('f1')['params']['shapes'][0]
        replies = []
        self.app.session.execute('edit_feature', {'id': 'f1', 'params': {'shapes': [dict(shape, w=114)]}}, replies.append)
        wait_until(lambda: bool(replies))
        self.assertTrue(replies[0]['ok'], replies[0])
        self.app.backToDrawing()
        wait_until(lambda: not drawing.state['running'])
        self.assertEqual(self.app.docKind, 'drawing')
        self.assertEqual(drawing.state['broken'], 0)
        self.assertEqual(drawing._paper.dims[0]['refs'], before['refs'])
        self.assertIn('114', [item['text'] for item in drawing.compose()['texts']])

    def test_native_unsaved_part_updates_without_file_and_drops_old_callback(self):
        sketch = self.execute('sketch', shapes=[rect(80, 50)])
        self.execute('extrude', sketch=sketch, distance=20)
        self.app.newOf('drawing')
        drawing = self.app.drawing
        waiters = []
        query = self.app.session.query

        def defer(mode, values, done):
            query(mode, values, lambda result, error: waiters.append((done, result, error)))

        with patch.object(self.app.session, 'query', side_effect=defer):
            drawing.project()
            self.app.backToPart()
            self.edit_width(105)
            self.assertTrue(self.app.returnDrawing['name'])
            self.assertFalse(self.app.returnDrawing['save'])
            self.app.backToDrawing()
            self.assertEqual(len(waiters), 2)
            for done, result, error in reversed(waiters):
                done(result, error)
        self.assertEqual(self.app.docKind, 'drawing')
        self.assertIsNone(self.app.session.document.path)
        self.assertTrue(self.app.session.document.dirty)
        self.assertFalse(drawing.state['running'])
        self.assertEqual(drawing._data['size'], [105, 50, 20])

    def test_does_not_overwrite_replaced_file_on_return(self):
        self.saved_drawing()
        self.app.backToPart()
        self.edit_width(110)
        disk = Document()
        disk.open(self.part_path)
        shape = disk.find('f1')['params']['shapes'][0]
        disk.edit('f1', {'shapes': [dict(shape, w=1222)]})
        disk.save()
        self.app.backToDrawing()
        self.assertEqual(self.app.docKind, 'part')
        self.assertTrue(self.app.session.document.dirty)
        self.assertIn('另存', self.said[-1])
        disk.open(self.part_path)
        self.assertEqual(disk.find('f1')['params']['shapes'][0]['w'], 1222)

    def test_keeps_another_dirty_part_and_loses_return_after_replacement(self):
        sketch = self.execute('sketch', shapes=[rect(30, 30)])
        self.execute('extrude', sketch=sketch, distance=3)
        self.saved_drawing()
        self.app.backToPart()
        self.assertIsNone(self.app.session.document.path)
        self.assertTrue(self.app.session.document.dirty)
        self.assertIn('先保存', self.said[-1])
        self.assertTrue(self.app.returnDrawing['name'])
        self.app.backToDrawing()
        self.assertEqual(self.app.drawing._data['size'], [80, 50, 20])
        self.app.backToPart()
        self.execute('new_document')
        self.assertFalse(self.app.returnDrawing['name'])
        self.app.backToDrawing()
        self.assertEqual(self.app.docKind, 'part')


class AssemblyDocumentTest(unittest.TestCase):
    def test_open_part_moved_elsewhere_keeps_its_place(self):
        """从装配体里打开一个零件再返回: 这个零件摆在别处的那一项按文件读, 不认成 "当前零件" 画到原点去。"""
        import json
        with tempfile.TemporaryDirectory() as folder:
            part = plate(self)
            first = os.path.join(folder, 'plate.gform')
            part.session.document.save(first)
            target = os.path.join(folder, 'pair.gasm')
            with open(target, 'w', encoding='utf-8') as handle:
                json.dump({'format': 'genform-assembly', 'version': 1, 'parts': [
                    {'name': '原点那块', 'file': 'plate.gform', 'move': [0, 0, 0], 'turn': [0, 0, 0]},
                    {'name': '挪开的', 'file': 'plate.gform', 'move': [40, 0, 0], 'turn': [0, 0, 0]}]}, handle)
            sim = Simulation(FakeApp(part.session))             # 开着的零件就是 plate.gform
            sim.pin()
            self.assertTrue(sim.openAssembly(target))
            self.assertEqual([bool(row['path']) for row in sim._parts], [False, True])
            self.assertEqual(sim._parts[1]['move'][0], 40)
            with open(target, 'w', encoding='utf-8') as handle:       # 只有摆在别处的那一项: 全按文件读
                json.dump({'format': 'genform-assembly', 'version': 1, 'parts': [
                    {'name': '挪开的', 'file': 'plate.gform', 'move': [18, 0, 0], 'turn': [0, 0, 3.75]}]}, handle)
            part.session.document.dirty = False                # 返回装配体前零件已经存过 (backToAssembly 先存)
            again = Simulation(FakeApp(part.session))
            again.app._run = lambda *args, **kwargs: None    # 收掉开着的零件 (new_document): 这里不用真做
            again.pin()
            self.assertTrue(again.openAssembly(target))
            self.assertTrue(again._parts[0]['path'])
            self.assertEqual(again._parts[0]['move'][0], 18)

    def test_pin_save_open_export(self):
        with tempfile.TemporaryDirectory() as folder:
            part = plate(self)
            first = os.path.join(folder, 'plate.gform')
            part.session.document.save(first)
            app = FakeApp(Part(self).session)                   # 空的零件上新建装配体: 从零个零件开始
            sim = Simulation(app)
            sim.pin()
            self.assertEqual(sim.state['parts'], [])
            sim.addPart(first)
            sim.addPart(first)
            sim.placePart(1, 'move', 0, '100')
            self.assertTrue(sim.dirty)
            sim.close()
            self.assertEqual(sim.mode, 'assembly')              # 装配体文档: 这个面板关不掉
            sim.runInterference()
            self.assertEqual(sim._assembly['clashes'], [])
            sim.placePart(1, 'move', 0, '40')
            sim.runInterference()
            self.assertEqual(len(sim._assembly['clashes']), 1)
            target = os.path.join(folder, 'pair.gasm')
            sim.saveAssembly(target)
            self.assertEqual((sim.path, sim.dirty), (target, False))
            step = os.path.join(folder, 'pair.step')
            sim.exportAssembly(step)
            self.assertGreater(os.path.getsize(step), 1000)
            again = Simulation(FakeApp(Part(self).session))
            again.pin()
            self.assertTrue(again.openAssembly(target))
            self.assertEqual([row['move'][0] for row in again.state['parts']], ['0', '40'])
            again.unpin()
            self.assertEqual(again.mode, '')
