import hashlib
import json
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtCore import QEventLoop, QObject, QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest

from examples.vtol_fixed_wing import analysis_job
from genform.sim.vtol_playback import FlowPlayback, FlowSection, FlowVolume, IMPACT_PLAYBACK, flow_colours, load_impact, load_static
from genform.vtol_analysis import ROOT, VtolAnalysis, job_arguments
from genform.vtol_evaluation import evaluate_aero
from genform.vtol_reports import FLOW_PREVIEW_DIR, IMPACT_REPORT, find_flow_preview, find_report, read_report


def carrera_folder(parent, name, digest='a' * 64, optimized=False):
    source = parent / name
    source.mkdir()
    for filename in analysis_job.CARRERA_FILES[:2]:
        (source / filename).touch()
    (source / 'print_check.json').write_text(json.dumps({'stl_sha256': digest}), encoding='utf-8')
    if optimized:
        (source / 'topology_report.json').write_text('{}', encoding='utf-8')
    return source


def visual_item(item, name):
    if item.objectName() == name:
        return item
    return next((found for child in item.childItems() if (found := visual_item(child, name)) is not None), None)


class VtolAnalysisTests(unittest.TestCase):
    def test_trim_anchor_prefers_paired_recheck_over_old_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / 'cruise_comparison.json'
            preferred = root / 'recheck.json'
            analysis_job.write(old, {'status': 'completed'})
            self.assertIsNone(analysis_job.trim_anchor(preferred, old))
            analysis_job.write(preferred, {'status': 'completed', 'sample_width_steps': 2})
            self.assertEqual(analysis_job.trim_anchor(preferred, old), preferred)

    def test_impact_cli_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            for filename in ('tail_pusher_frame.step', 'tail_pusher_frame.stl'):
                (source / filename).touch()
            params = {'mass': '100', 'drop': '20', 'duration': '6'}
            args = job_arguments('impact', source, params, source)
            self.assertEqual(args[-4:], ['--drop-mm', '20.0', '--duration-ms', '6.0'])
            with self.assertRaisesRegex(ValueError, '落高'):
                job_arguments('impact', source, {**params, 'drop': '0'}, source)

    def test_structure_requires_step_and_print_stl(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / 'tail_pusher_frame.step').touch()
            params = {'mass': '100', 'thrust': '.5', 'side': '.15'}
            with self.assertRaisesRegex(ValueError, r'tail_pusher_frame\.stl'):
                job_arguments('structure', source, params, source)
            (source / 'tail_pusher_frame.stl').touch()
            args = job_arguments('structure', source, params, source)
            self.assertEqual(args[args.index('--design') + 1], str(source))
            self.assertEqual(args[args.index('--mass-g') + 1], '100.0')

    def test_rejects_invalid_parameters_and_missing_geometry(self):
        self.assertRaisesRegex(ValueError, '模板文件', job_arguments, 'cruise', Path(), {}, Path())
        for bad in ('nan', 'inf', '-3', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    job_arguments('hover', Path(), {'mass': bad, 'rotors': '4', 'diameter': '48'}, Path())
        with self.assertRaisesRegex(ValueError, '整数'):
            job_arguments('hover', Path(), {'mass': '100', 'rotors': '4.5', 'diameter': '48'}, Path())

    def test_carrera_worker_dispatches_each_job_using_selected_model(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            baseline = carrera_folder(root, 'original frame')
            copied = carrera_folder(root, 'renamed original')
            optimized = carrera_folder(root, 'optimized frame', digest='b' * 64, optimized=True)
            landing, cruise, topology, hover = Mock(), Mock(), Mock(), Mock()
            modules = {'carrera_landing': SimpleNamespace(main=landing), 'carrera_cruise': SimpleNamespace(main=cruise),
                       'carrera_topology': SimpleNamespace(main=topology), 'carrera_hover': SimpleNamespace(main=hover)}
            cases = [('structure', optimized, {'mass': '133'}, landing, ['--mass-g', '133.0', '--static-only']),
                     ('impact', optimized, {'mass': '125', 'drop': '25', 'duration': '5'}, landing,
                      ['--mass-g', '125.0', '--drop-mm', '25.0', '--duration-ms', '5.0', '--impact-only']),
                     ('cruise', optimized, {'speed': '16', 'alpha': '-2'}, cruise, ['--speed', '16.0', '--alpha', '-2.0']),
                     ('topology', copied, {}, topology, [])]
            cases.append(('powered_hover', optimized, {'mass': '125'}, hover, ['--mass-g', '125.0']))
            cases.extend([
                ('cruise', optimized, {'speed': '16', 'alpha': '-2', 'mode': 'preview'}, cruise,
                 ['--preview', '--speed', '16.0', '--alpha', '-2.0']),
                ('powered_hover', optimized, {'mass': '125', 'mode': 'preview'}, hover, ['--preview', '--mass-g', '125.0']),
            ])
            with patch.dict(sys.modules, modules), patch.object(analysis_job, 'CARRERA_DESIGN', baseline):
                for kind, source, params, solver, options in cases:
                    with self.subTest(kind=kind):
                        output = root / f'{kind}-results'
                        args = job_arguments(kind, source, params, output)
                        self.assertEqual(analysis_job.main(args[3:]), 0)
                        solver.assert_called_once_with(['--design', str(source), '--output', str(output), *options])
                        self.assertTrue(output.is_dir())
                        solver.reset_mock()

    def test_carrera_rejects_missing_files_and_non_original_topology(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            baseline = carrera_folder(root, 'original')
            optimized = carrera_folder(root, 'alternate', digest='b' * 64, optimized=True)
            incomplete = carrera_folder(root, 'incomplete')
            (incomplete / 'print_check.json').unlink()
            with self.assertRaisesRegex(ValueError, r'print_check\.json'):
                job_arguments('structure', incomplete, {'mass': '125'}, root / 'results')
            with patch.object(analysis_job, 'CARRERA_DESIGN', baseline):
                output = root / 'results'
                with self.assertRaisesRegex(ValueError, r'已经优化.*原始 Carrera'):
                    job_arguments('topology', optimized, {}, output)
                with redirect_stderr(StringIO()) as log:
                    self.assertEqual(analysis_job.main(['topology', '--design', str(optimized), '--output', str(output)]), 1)
                self.assertIn('已经优化', log.getvalue())
                self.assertFalse(output.exists())
                (optimized / 'topology_report.json').unlink()
                with self.assertRaisesRegex(ValueError, '不是原始版本'):
                    job_arguments('topology', optimized, {}, output)
                output.mkdir()
                (output / 'existing.txt').touch()
                with redirect_stderr(StringIO()) as log:
                    self.assertEqual(analysis_job.main(job_arguments('topology', baseline, {}, output)[3:]), 1)
                self.assertIn('新的空结果目录', log.getvalue())

    def test_short_nose_dispatch_uses_elevator_and_checked_mass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'short nose'
            source.mkdir()
            for filename in analysis_job.trim_input_names():
                (source / filename).touch()
            (source / 'control_check.json').write_text(json.dumps({'balance_screen': {'example_mass_g': 193.333934}}), encoding='utf-8')
            cruise, hover, trim = Mock(), Mock(), Mock()
            solvers = {'carrera_cruise': SimpleNamespace(main=cruise), 'carrera_hover': SimpleNamespace(main=hover),
                       'carrera_trim': SimpleNamespace(main=trim)}
            with patch.dict(sys.modules, solvers):
                cruise_dir, hover_dir, trim_dir = (root / name for name in ('cruise', 'hover', 'trim'))
                args = job_arguments('cruise', source, {'speed': '19', 'alpha': '7.23', 'elevator': '6.44'}, cruise_dir)
                self.assertEqual(analysis_job.main(args[3:]), 0)
                cruise.assert_called_once_with(['--design', str(source), '--output', str(cruise_dir), '--speed', '19.0',
                                                '--alpha', '7.23', '--elevator', '6.44'])
                self.assertEqual(analysis_job.main(['powered_hover', '--design', str(source), '--output', str(hover_dir)]), 0)
                hover.assert_called_once_with(['--design', str(source), '--output', str(hover_dir), '--mass-g', '193.333934'])
                args = job_arguments('trim', source, {'speed': '19'}, trim_dir)
                self.assertEqual(analysis_job.main(args[3:]), 0)
                trim.assert_called_once_with(['--design', str(source), '--output', str(trim_dir / analysis_job.TRIM_REPORT), '--speed', '19.0'])
            with self.assertRaisesRegex(ValueError, '落地和拓扑'):
                analysis_job.validate_source('impact', source)
            (source / 'rudder_pa12.stl').unlink()
            with self.assertRaisesRegex(ValueError, 'rudder_pa12'):
                analysis_job.validate_source('cruise', source)

    def test_wing_variants_accept_their_own_trim_assembly(self):
        for assembly in (analysis_job.SMOOTH_WING_ASSEMBLY, analysis_job.LOW_WING_ASSEMBLY,
                         *analysis_job.CLOUDWING_ASSEMBLIES):
            with self.subTest(assembly=assembly), tempfile.TemporaryDirectory() as folder:
                source = Path(folder)
                (source / assembly).touch()
                for filename in analysis_job.trim_input_names(source):
                    (source / filename).touch()
                self.assertEqual(analysis_job.trim_files(source)[1], assembly)
                for kind in ('cruise', 'powered_hover', 'trim'):
                    self.assertEqual(analysis_job.validate_source(kind, source), 'carrera')

    def test_cloudwing_dispatches_landing_and_builds_topology_from_r2(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            refined, optimized, wide_stance = root / 'r2', root / 'r3', root / 'r5'
            for source, assembly in ((refined, analysis_job.CLOUDWING_REFINED_ASSEMBLY),
                                     (optimized, analysis_job.CLOUDWING_OPTIMIZED_ASSEMBLY),
                                     (wide_stance, analysis_job.CLOUDWING_WIDE_STANCE_ASSEMBLY)):
                source.mkdir()
                (source / assembly).touch()
                for name in analysis_job.trim_input_names(source):
                    (source / name).touch()
            landing, optimize = Mock(), Mock()
            modules = {'carrera_landing': SimpleNamespace(main=landing), 'cloudwing_288': SimpleNamespace(main=optimize)}
            with patch.dict(sys.modules, modules):
                result = root / 'landing'
                args = job_arguments('impact', optimized, {'mass': '192', 'drop': '20', 'duration': '6'}, result)
                self.assertEqual(analysis_job.main(args[3:]), 0)
                landing.assert_called_once_with(['--design', str(optimized), '--output', str(result), '--mass-g', '192.0',
                                                 '--drop-mm', '20.0', '--duration-ms', '6.0', '--impact-only'])
                landing.reset_mock()
                result = root / 'wide-stance-static'
                args = job_arguments('structure', wide_stance, {'mass': '197'}, result)
                self.assertEqual(analysis_job.main(args[3:]), 0)
                landing.assert_called_once_with(['--design', str(wide_stance), '--output', str(result), '--mass-g', '197.0',
                                                 '--static-only'])
                result = root / 'topology'
                self.assertEqual(analysis_job.main(job_arguments('topology', refined, {}, result)[3:]), 0)
                optimize.assert_called_once_with(['--optimize', '--baseline', str(refined), '--output', str(result)])
                with self.assertRaisesRegex(ValueError, analysis_job.CLOUDWING_REFINED_ASSEMBLY):
                    job_arguments('topology', optimized, {}, result)

    def test_legacy_worker_keeps_pusher_load_and_known_topology(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            legacy = root / 'legacy'
            legacy.mkdir()
            for filename in analysis_job.LEGACY_FRAME:
                (legacy / filename).touch()
            output = root / 'results'
            fea, topology = Mock(), Mock()
            with patch.dict(sys.modules, {'landing_fea': SimpleNamespace(main=fea), 'topology': SimpleNamespace(main=topology)}):
                with patch.object(analysis_job, 'LEGACY_DESIGN', legacy):
                    args = job_arguments('structure', legacy, {'mass': '100', 'thrust': '.6', 'side': '.2'}, output)
                    self.assertEqual(analysis_job.main(args[3:]), 0)
                    fea.assert_called_once_with(['--output', str(output), '--step', str(legacy / 'tail_pusher_frame.step'),
                                                 '--mass-g', '100.0', '--pusher-load-n', '-0.6', '0.2', '0'])
                    self.assertEqual(analysis_job.main(job_arguments('topology', legacy, {}, output)[3:]), 0)
                    topology.assert_called_once_with(output)
            with self.assertRaisesRegex(ValueError, '原来的尾推起落架算例'):
                job_arguments('topology', legacy, {}, output)
            with self.assertRaisesRegex(ValueError, '四桨悬停使用 Carrera'):
                job_arguments('powered_hover', legacy, {'mass': '125'}, output)
            for name in analysis_job.LEGACY_CRUISE:
                (legacy / name).touch()
            with self.assertRaisesRegex(ValueError, '快速预览适用于'):
                job_arguments('cruise', legacy, {'mode': 'preview', 'speed': '14', 'alpha': '7'}, output)

    def load_docks(self, qt, analysis):
        QQuickStyle.setStyle('Basic')
        engine = QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda messages: warnings.extend(message.toString() for message in messages))
        engine.rootContext().setContextProperty('vtolAnalysis', analysis)
        engine.loadData(b'''import QtQuick
import QtQuick.Controls
ApplicationWindow {
    width: 800; height: 600; visible: true
    VtolParameters {
        anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom
        width: 280
    }
    VtolResults {
        anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
        width: 300
    }
}
''', QUrl.fromLocalFile(str(ROOT / 'qml' / 'VtolTestWindow.qml')))
        self.assertTrue(engine.rootObjects(), '\n'.join(warnings))
        window = engine.rootObjects()[0]
        qt.processEvents()
        panel = window.findChild(QQuickItem, 'vtolParameters')
        self.assertIsNotNone(panel)
        return engine, window, panel

    def test_qml_docks_run_real_hover_worker_and_show_bad_input(self):
        qt = QGuiApplication.instance() or QGuiApplication([])
        owner = QObject()
        owner.sim = SimpleNamespace(path='')
        owner.session = SimpleNamespace(document=SimpleNamespace(path=''))
        analysis = VtolAnalysis(owner)
        self.addCleanup(analysis.shutdown)
        engine, window, panel = self.load_docks(qt, analysis)
        analysis.selectStudy('hover')
        self.assertEqual(panel.property('study'), 'hover')
        run = panel.findChild(QObject, 'vtolAnalysisRun')
        with tempfile.TemporaryDirectory() as folder, patch('genform.vtol_analysis.QStandardPaths.writableLocation', return_value=folder):
            run.clicked.emit()
            self.assertEqual(analysis.status, 'running')
            loop = QEventLoop()
            analysis.changed.connect(lambda: loop.quit() if analysis.status != 'running' else None)
            QTimer.singleShot(15000, loop.quit)
            loop.exec()
            self.assertEqual(analysis.status, 'done', analysis.log)
            result = json.loads(Path(analysis.output, 'hover_ideal_estimate.json').read_text(encoding='utf-8'))
            self.assertAlmostEqual(result['hover_thrust_per_rotor_N'], .24516625)
            self.assertFalse(result['rotating_flow_CFD'])
            self.assertIn('理想悬停', window.findChild(QObject, 'vtolAnalysisLog').property('text'))
            dock = window.findChild(QObject, 'vtolResultDock')
            self.assertTrue(dock.property('visible'))
            self.assertEqual(dock.property('page'), 'report')
            self.assertIn('0.245 N', dock.findChild(QObject, 'vtolResultText').property('text'))
            self.assertTrue(Path(analysis.output, 'solver.log').is_file())
            analysis.selectStudy('cruise')
            self.assertEqual(analysis.log, '')
            analysis.setFolder(folder)
            analysis.start({'speed': '14', 'alpha': '7'})
            self.assertEqual(analysis.status, 'failed')
            self.assertIn('模板文件', analysis.log)
            analysis.setFolder('')
            analysis.selectStudy('hover')
            self.assertEqual(analysis.status, 'done')
            self.assertIn('0.245 N', analysis.result['text'])
        window.close()
        qt.processEvents()

    def test_qml_uses_current_carrera_model_and_opens_its_impact_report(self):
        qt = QGuiApplication.instance() or QGuiApplication([])
        owner = QObject()
        owner.docKind = 'assembly'
        analysis = VtolAnalysis(owner)
        self.addCleanup(analysis.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            baseline = carrera_folder(root, 'original')
            optimized = carrera_folder(root, 'finished', digest='b' * 64, optimized=True)
            report = optimized / 'simulation' / 'landing' / IMPACT_REPORT
            report.parent.mkdir(parents=True)
            result = {'drop_height_mm': 20, 'mass_g': 125, 'duration_after_first_touch_ms': 6,
                      'runs': {'fine_dt': {'first_full_contact_release_ms': None,
                                           'peaks': {'peak_left_front_contact_N': {'value': 4.25, 'time_ms': 2},
                                                     'peak_junction_p95_MPa': {'value': 1.4}}}},
                      'relative_peak_changes_vs_fine_dt': {'base_dt': {'peak_total_contact_N': .03},
                                                           'smaller_space': {'peak_junction_p95_MPa': .14}}}
            report.write_text(json.dumps(result), encoding='utf-8')
            owner.sim = SimpleNamespace(path=str(optimized / 'carrera_open_frame.gasm'))
            owner.session = SimpleNamespace(document=SimpleNamespace(path=str(root / 'other' / 'part.gform')))
            with patch.object(analysis_job, 'CARRERA_DESIGN', baseline):
                engine, window, panel = self.load_docks(qt, analysis)
                analysis.selectStudy('structure')
                directory = panel.findChild(QObject, 'vtolAnalysisFolder')
                description = panel.findChild(QObject, 'vtolAnalysisDescription')
                self.assertEqual(directory.property('text'), str(optimized))
                self.assertEqual(visual_item(panel, 'vtolParam_mass').property('text'), '125')
                self.assertIsNone(visual_item(panel, 'vtolParam_thrust'))
                self.assertIn('3g', description.property('text'))
                self.assertNotIn('尾推座', description.property('text'))
                analysis.selectStudy('hover')
                self.assertEqual(visual_item(panel, 'vtolParam_mass').property('text'), '125')
                analysis.selectStudy('impact')
                self.assertIn('左前脚先触地', description.property('text'))
                self.assertEqual(visual_item(panel, 'vtolParam_drop').property('text'), '20')
                dock = window.findChild(QObject, 'vtolResultDock')
                report_button = dock.findChild(QObject, 'vtolSavedReport')
                self.assertTrue(report_button.property('visible'))
                report_button.clicked.emit()
                report_label = dock.findChild(QObject, 'vtolResultText')
                self.assertIn('4.25 N', report_label.property('text'))
                self.assertEqual(analysis.result['path'], str(report))
                self.assertGreater(abs(report_label.property('color').lightnessF() - dock.property('color').lightnessF()), .65)
                self.assertFalse(dock.findChild(QObject, 'vtolStartPlayback').property('visible'))
                analysis.selectStudy('topology')
                run = panel.findChild(QObject, 'vtolAnalysisRun')
                hint = panel.findChild(QObject, 'vtolAnalysisSourceHint')
                self.assertFalse(run.property('enabled'))
                self.assertTrue(hint.property('visible'))
                self.assertIn(str(baseline), hint.property('text'))
                self.assertEqual(directory.property('text'), str(optimized))
                analysis.setFolder(str(baseline))
                self.assertTrue(run.property('enabled'))
                analysis.closeStudy()
                owner.docKind = 'part'
                analysis.selectStudy('structure')
                qt.processEvents()
                self.assertEqual(directory.property('text'), str(root / 'other'))
                self.assertEqual(visual_item(panel, 'vtolParam_mass').property('text'), '100')
                self.assertFalse(run.property('enabled'))
                legacy = root / 'legacy'
                legacy.mkdir()
                for filename in analysis_job.LEGACY_FRAME:
                    (legacy / filename).touch()
                analysis.setFolder(str(legacy))
                self.assertTrue(run.property('enabled'))
                self.assertTrue(visual_item(panel, 'vtolParam_thrust').property('visible'))
                self.assertEqual(visual_item(panel, 'vtolParam_mass').property('text'), '100')
                window.close()
                qt.processEvents()


    def test_qml_loads_hover_report_and_checks_print_hash(self):
        qt = QGuiApplication.instance() or QGuiApplication([])
        owner = QObject()
        owner.docKind = 'assembly'
        analysis = VtolAnalysis(owner)
        self.addCleanup(analysis.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            digest = hashlib.sha256(b'').hexdigest()
            source = carrera_folder(Path(folder), 'Carrera', digest=digest, optimized=True)
            owner.sim = SimpleNamespace(path=str(source / analysis_job.CARRERA_FILES[1]))
            owner.session = SimpleNamespace(document=SimpleNamespace(path=''))
            case = source / 'simulation' / 'hover_powered'
            case.mkdir(parents=True)
            flow = 'rear_disk_downwash_mps'
            run = {'dx_mm': 3.2, 'loads': {'Fz_N': {'mean': -.37}, 'My_Nm': {'mean': -.0012}},
                   'flow': {flow: {'mean': 7.12}}}
            result = {'status': 'completed', 'source': {'source_stl_sha256': digest}, 'mass_g': 125,
                      'diameter_mm': 48, 'vertical_force_from_disks_N': 1.22,
                      'disk_thrust_N': {'front_left': .10, 'rear_left': .51},
                      'runs': {'with_frame': [dict(run, dx_mm=4.), run],
                               'rotors_only': [{'flow': {flow: {'mean': 10.72}}}]},
                      'screening': {'with_frame': {key: {'grid_fraction': .08, 'time_window_fractions': [.03, .13]}
                                                   for key in ('Fz_N', 'My_Nm')}},
                      'within_screening_limits': False, 'preview': analysis_job.HOVER_PREVIEW}
            (case / analysis_job.HOVER_REPORT).write_text(json.dumps(result), encoding='utf-8')
            picture = QImage(96, 64, QImage.Format.Format_RGB32)
            picture.fill(0xff305584)
            self.assertTrue(picture.save(str(case / analysis_job.HOVER_PREVIEW)))
            engine, window, panel = self.load_docks(qt, analysis)
            analysis.selectStudy('powered_hover')
            button = window.findChild(QObject, 'vtolSavedReport')
            self.assertTrue(button.property('visible'))
            self.assertTrue(panel.findChild(QObject, 'vtolAnalysisRun').property('enabled'))
            button.clicked.emit()
            qt.processEvents()
            dock = window.findChild(QObject, 'vtolResultDock')
            text = dock.findChild(QObject, 'vtolResultText')
            self.assertIn('-0.370 N', text.property('text'))
            self.assertIn('+0.850 N', text.property('text'))
            warning = dock.findChild(QObject, 'vtolResultWarning')
            self.assertIn('未通过初筛', warning.property('text'))
            image = dock.findChild(QObject, 'vtolResultImage')
            for _ in range(150):
                if image.property('visible'):
                    break
                QTest.qWait(10)
            self.assertTrue(image.property('visible'))
            (source / analysis_job.CARRERA_FILES[0]).write_bytes(b'changed')
            button.clicked.emit()
            qt.processEvents()
            self.assertIn('模型已改动', text.property('text'))
            self.assertFalse(image.property('visible'))
            (source / analysis_job.CARRERA_FILES[0]).write_bytes(b'')
            result.update(solve_mode='preview', within_screening_limits=None, screening={},
                          runs={'with_frame': [dict(run, dx_mm=4.8, elapsed_s=42., directory='with_frame_4p8mm')], 'rotors_only': []})
            (case / 'with_frame_4p8mm').mkdir()
            (case / 'with_frame_4p8mm' / 'slices.npz').touch()
            (case / analysis_job.HOVER_REPORT).write_text(json.dumps(result), encoding='utf-8')
            button.clicked.emit()
            self.assertIn('42 秒', text.property('text'))
            self.assertIn('单网格快速预览', warning.property('text'))
            self.assertTrue(analysis.result['canAnimate'])
            self.assertFalse(analysis.result['error'])
            window.close()
            qt.processEvents()

    def test_qml_cloudwing_reports_belong_to_the_selected_revision(self):
        qt = QGuiApplication.instance() or QGuiApplication([])
        owner = QObject()
        owner.docKind = 'assembly'
        analysis = VtolAnalysis(owner)
        self.addCleanup(analysis.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            assembly = source / analysis_job.CLOUDWING_OPTIMIZED_ASSEMBLY
            assembly.touch()
            hashes = {}
            for name in analysis_job.trim_input_names(source):
                (source / name).touch()
                hashes[name] = hashlib.sha256(b'').hexdigest()
            owner.sim = SimpleNamespace(path=str(assembly))
            owner.session = SimpleNamespace(document=SimpleNamespace(path=''))
            case = source / 'simulation' / 'cruise'
            case.mkdir(parents=True)
            metrics = {name: {'mean': value} for name, value in
                       (('lift_N', 1.8), ('drag_N', .4), ('nose_up_Nm', .02))}
            report = {'source': {'verified_input_sha256': hashes}, 'speed_m_s': 20., 'alpha_deg': 6.9,
                      'elevator_deg_trailing_edge_up': 4.5, 'within_screening_limits': False,
                      'runs': [{'dx_mm': 2.5, 'loads': metrics}]}
            (case / 'cruise_comparison.json').write_text(json.dumps(report), encoding='utf-8')
            preview_case = source / FLOW_PREVIEW_DIR / 'cruise'
            preview_grid = preview_case / 'cruise_4mm'
            preview_grid.mkdir(parents=True)
            (preview_grid / 'slices.npz').touch()
            (preview_grid / 'velocity_volume.npz').touch()
            preview_run = dict(report['runs'][0], dx_mm=4., directory=preview_grid.name,
                               sampled_slice_xyz_mm=[100., 0., 12.], velocity_volume='velocity_volume.npz')
            preview_report = dict(report, solve_mode='preview', within_screening_limits=None, runs=[preview_run])
            preview_path = preview_case / 'cruise_comparison.json'
            preview_path.write_text(json.dumps(preview_report), encoding='utf-8')
            engine, window, panel = self.load_docks(qt, analysis)
            analysis.selectStudy('cruise')
            preview = panel.findChild(QObject, 'vtolPreviewMode')
            review = panel.findChild(QObject, 'vtolReviewMode')
            self.assertTrue(preview.property('primary'))
            review.clicked.emit()
            self.assertTrue(review.property('primary'))
            preview.clicked.emit()
            self.assertTrue(preview.property('primary'))
            button = window.findChild(QObject, 'vtolSavedReport')
            self.assertTrue(button.property('visible'))
            self.assertTrue(panel.findChild(QObject, 'vtolAnalysisRun').property('enabled'))
            volume_button = window.findChild(QObject, 'vtolVolumePreview')
            self.assertTrue(volume_button.property('visible'))
            self.assertTrue(volume_button.property('primary'))
            self.assertEqual(analysis.result['path'], str(preview_path))
            dock = window.findChild(QObject, 'vtolResultDock')
            self.assertTrue(dock.findChild(QObject, 'vtolStartPlayback').property('visible'))
            self.assertIn('单网格快速预览', dock.findChild(QObject, 'vtolResultWarning').property('text'))
            checks = dock.findChild(QObject, 'vtolCalculationChecks')
            performance = dock.findChild(QObject, 'vtolPerformanceComparison')
            status = dock.findChild(QObject, 'vtolCalculationStatus')
            self.assertTrue(checks.property('visible'))
            self.assertTrue(performance.property('visible'))
            self.assertEqual(status.property('text'), '快速预览')
            lift = analysis.result['performance']['rows'][0]
            self.assertEqual(lift['target'], '质量待录入')
            self.assertEqual(lift['difference'], '—')
            button.clicked.emit()
            qt.processEvents()
            text = dock.findChild(QObject, 'vtolResultText')
            self.assertIn('+1.800 N', text.property('text'))
            self.assertIn('未通过', dock.findChild(QObject, 'vtolResultWarning').property('text'))
            self.assertEqual(status.property('text'), '初筛未通过')
            self.assertFalse(dock.findChild(QObject, 'vtolStartPlayback').property('visible'))
            volume_button.clicked.emit()
            self.assertEqual(analysis.result['path'], str(preview_path))
            self.assertTrue(analysis.result['canAnimate'])
            assembly.write_bytes(b'changed')
            button.clicked.emit()
            qt.processEvents()
            self.assertIn('模型已改动', text.property('text'))
            self.assertFalse(checks.property('visible'))
            self.assertFalse(performance.property('visible'))
            (source / 'topology_report.json').touch()
            analysis.selectStudy('topology')
            self.assertTrue(button.property('visible'))
            self.assertFalse(panel.findChild(QObject, 'vtolAnalysisRun').property('enabled'))
            window.close()
            qt.processEvents()


class VtolAeroReportTests(unittest.TestCase):
    design = analysis_job.MODEL_ROOT / 'cloudwing_288_r3'

    def report(self, kind, preview=False):
        path = find_flow_preview(kind, self.design) if preview else find_report(kind, self.design, saved=True)
        result = read_report(kind, path, self.design)
        self.assertFalse(result.error, result.text)
        return result

    def test_cruise_shows_missing_grid_check_pitch_drift_and_target_gap(self):
        report = self.report('cruise')
        grid, sampling = report.quality['rows']
        self.assertEqual(grid['tone'], 'pending')
        self.assertIn('仅 3 mm', grid['detail'])
        self.assertEqual(sampling['tone'], 'bad')
        self.assertIn('俯仰力矩 14.0%', sampling['detail'])
        self.assertIn('0.0012 N·m', sampling['detail'])
        lift, drag, pitch = report.performance['rows']
        self.assertEqual((lift['actual'], lift['target'], lift['difference']), ('0.548', '1.884', '-1.336'))
        self.assertEqual((drag['target'], drag['difference']), ('尾推待测', '—'))
        self.assertEqual(pitch['target'], '0')

    def test_hover_separates_grid_match_and_unsteady_pitch(self):
        report = self.report('powered_hover')
        grid, sampling = report.quality['rows']
        self.assertEqual(report.quality['status'], '初筛未通过')
        self.assertIn('4.8 / 4 mm', grid['detail'])
        self.assertEqual(grid['tone'], 'ok')
        self.assertEqual(sampling['tone'], 'bad')
        self.assertIn('0.0045 N·m', sampling['detail'])
        force, pitch = report.performance['rows']
        self.assertEqual((force['actual'], force['target'], force['difference']), ('1.469', '1.884', '-0.415'))
        self.assertEqual(pitch['actual'], '0.0026')

    def test_single_grid_previews_do_not_pass_grid_review(self):
        for kind, gap in (('cruise', '-1.164'), ('powered_hover', '-0.445')):
            with self.subTest(kind=kind):
                report = self.report(kind, preview=True)
                self.assertEqual(report.quality['status'], '快速预览')
                self.assertEqual(report.quality['rows'][0]['tone'], 'pending')
                self.assertTrue(report.performance['rows'][0]['shortfall'])
                self.assertEqual(report.performance['rows'][0]['difference'], gap)

    def test_numerical_screening_does_not_change_a_performance_shortfall(self):
        metrics = ('lift_N', 'drag_N', 'nose_up_Nm')
        sample = {'relative_change': .02, 'within_limit': True}
        loads = {name: {'mean': .1} for name in metrics}
        data = {'sample_width_steps': 2, 'speed_m_s': 20., 'alpha_deg': 5., 'within_screening_limits': True,
                'source': {'example_loaded_mass_g': 125.}, 'moment_reference': {'type': 'bare printed frame center of mass'},
                'runs': [{'dx_mm': spacing, 'loads': loads, 'engine_sha256': 'digest'} for spacing in (4., 3.)],
                'loads': {name: {'grid_pairs': [sample], 'time_windows': [sample, sample]} for name in metrics}}
        quality, performance = evaluate_aero('cruise', data)
        self.assertEqual(quality['status'], '通过数值初筛')
        self.assertTrue(performance['rows'][0]['shortfall'])
        self.assertEqual(performance['rows'][2]['target'], '重心待定')
        del data['sample_width_steps']
        quality, _ = evaluate_aero('cruise', data)
        self.assertEqual(quality['status'], '旧采样待复核')


class VtolPlaybackTests(unittest.TestCase):
    design = analysis_job.MODEL_ROOT / 'cloudwing_288_r3'

    def test_saved_cruise_uses_the_paired_farfield_report(self):
        path = find_report('cruise', self.design, saved=True)
        self.assertEqual(path.parent, self.design / analysis_job.AERO_RECHECK_DIR / 'cruise_farfield')
        view = read_report('cruise', path, self.design)
        self.assertFalse(view.error, view.text)
        self.assertEqual(view.data['sample_width_steps'], 2)
        self.assertIn('90–180 ms', view.text)
        self.assertIn('俯仰前后半段差', view.notice)
        self.assertEqual(view.animation.name, 'slices.npz')
        self.assertEqual(len(view.planes), 3)

    def test_playback_speed_preserves_position_and_deformation_scale(self):
        qt = QGuiApplication.instance() or QGuiApplication([])
        owner = QObject()
        owner.viewport = Mock()
        analysis = VtolAnalysis(owner)
        self.addCleanup(analysis.closePlayback)
        analysis._playback = SimpleNamespace(kind='impact', title='', detail='', range=1., unit='mm', frame=Mock(return_value=({}, '')))
        analysis.setScale(8.)
        with patch('genform.vtol_analysis.monotonic', return_value=100.) as now:
            analysis.togglePlayback()
            now.return_value = 101.5
            analysis._tick()
            self.assertAlmostEqual(analysis.playback['position'], .25)
            analysis.setPlaybackSpeed(4.)
            analysis._tick()
            self.assertAlmostEqual(analysis.playback['position'], .25)
            now.return_value = 102.25
            analysis._tick()
            self.assertAlmostEqual(analysis.playback['position'], .75)
            analysis.seek(.5)
            analysis.setPlaybackSpeed(.5)
            self.assertFalse(analysis.playback['playing'])
            analysis._playback.frame.assert_called_with(.5, 8.)
            self.assertEqual(analysis.playback['speed'], .5)
            self.assertEqual(analysis.playback['scale'], 8.)

    def test_r3_animation_has_real_motion_and_matches_the_report_peak(self):
        path = find_report('impact', self.design, saved=True)
        view = read_report('impact', path, self.design)
        self.assertFalse(view.error, view.text)
        self.assertEqual(view.animation.name, IMPACT_PLAYBACK)
        clip = load_impact(view.animation, view.data)
        self.assertEqual(len(clip.times), 83)
        self.assertAlmostEqual(clip.times[-1], 6.)
        self.assertGreater(clip.peak, .3)
        before, _ = clip.frame(0., 1.)
        peak, caption = clip.frame(clip.peak, 1.)
        amplified, _ = clip.frame(clip.peak, 4.)
        after, _ = clip.frame(1., 1.)
        self.assertIn('2.35 / 6 ms', caption)
        self.assertIn('42.6 N', caption)
        np.testing.assert_array_equal(before['mesh'][0], clip.points)
        self.assertGreater(np.max(np.abs(peak['mesh'][0] - after['mesh'][0])), .1)
        rigid = clip.points + np.cross(clip.rotations[clip.force.argmax()], clip.relative) + clip.translations[clip.force.argmax()]
        np.testing.assert_allclose(amplified['mesh'][0] - rigid, 4. * (peak['mesh'][0] - rigid), atol=8e-5)
        with self.assertRaisesRegex(ValueError, '不匹配'):
            load_impact(view.animation, {**view.data, 'drop_height_mm': 25.})

    def test_static_loading_uses_actual_full_displacement_at_one_x(self):
        path = find_report('structure', self.design, saved=True)
        view = read_report('structure', path, self.design)
        self.assertFalse(view.error, view.text)
        clip = load_static(view.animation)
        frame, caption = clip.frame(1., 1.)
        self.assertIn('100%', caption)
        measured = np.linalg.norm(frame['mesh'][0] - clip.points, axis=1).max()
        self.assertAlmostEqual(measured, view.data['cases'][-1]['max_displacement_mm'], places=4)

    def test_flow_respects_slice_coordinates_and_solids(self):
        axis = np.arange(12, dtype=float)
        velocity = np.zeros((12, 12, 3))
        velocity[..., 0] = 2.
        velocity[..., 1] = 5.
        solid = np.zeros((12, 12), bool)
        solid[4:7, 4:7] = True
        data = {'x_mm': axis, 'z_mm': axis, 'xz_velocity_mean_mps': velocity, 'xz_solid': solid}
        section = FlowSection(data, 'xz', -15.)
        samples = section.velocity_at(np.array([[2., 2.], [5., 5.], [-1., 1.]]))
        np.testing.assert_array_equal(samples[0], [2., 0.])
        self.assertTrue(np.isnan(samples[1:]).all())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'slices.npz'
            np.savez(path, **data)
            clip = FlowPlayback(path, [('xz', -15.)])
        before, _ = clip.frame(0., 1.)
        after, _ = clip.frame(.25, 1.)
        self.assertIn('非瞬态', clip.detail)
        lines = before['streamlines'].reshape(-1, 2, 8)
        self.assertGreater(len(lines), 20)
        self.assertIs(before['streamlines'], after['streamlines'])
        self.assertEqual(after['flow_phase'] - before['flow_phase'], 1.)
        self.assertTrue((lines[:, :, 1] == -15.).all())
        self.assertTrue((lines[:, 1, 0] > lines[:, 0, 0]).all())
        self.assertTrue((lines[:, 1, 6] > lines[:, 0, 6]).all())
        self.assertTrue(np.isfinite(section.velocity_at(lines[:, :, (0, 2)].mean(axis=1))).all())
        expected = flow_colours([np.sqrt(29.) / clip.range])[0]
        np.testing.assert_allclose(lines[:, 0, 3:6], np.broadcast_to(expected, (len(lines), 3)), atol=1e-7)
        clip.overlay = True
        contour = clip.frame(0., 1.)[0]['contour']
        self.assertTrue((contour[:, 1] == -15.).all())
        triangles = contour[:, (0, 2)].reshape(-1, 3, 2)
        self.assertTrue(np.isfinite(section.velocity_at(triangles.mean(axis=1))).all())

    def test_streamline_in_rotating_flow_bends_in_the_measured_direction(self):
        axis = np.linspace(-10., 10., 51)
        x, y = np.meshgrid(axis, axis, indexing='ij')
        field = np.stack((-y, x, np.zeros_like(x)), axis=-1)
        data = {'x_mm': axis, 'y_mm': axis, 'xy_velocity_mean_mps': field, 'xy_solid': np.zeros_like(x, dtype=bool)}
        section = FlowSection(data, 'xy', 1.5)
        segments = section.streamlines(np.array([[4., 0.]]), 15., 6.).reshape(-1, 2, 8)
        self.assertGreater(len(segments), 20)
        start, end = segments[:, 0, :2], segments[:, 1, :2]
        self.assertTrue((start[:, 0] * end[:, 1] - start[:, 1] * end[:, 0] > 0.).all())
        np.testing.assert_allclose(np.linalg.norm(start, axis=1), 4., atol=.01)

    def test_flow_volume_interpolates_and_respects_unsampled_solid(self):
        axis = np.arange(0., 16., 2.)
        station, span, height = np.meshgrid(axis, axis, axis, indexing='ij')
        velocity = np.stack((2. + .1 * span, .05 * height, .05 * station), axis=-1)
        solid = np.zeros((16, 16, 16), bool)
        solid[9] = True
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'velocity_volume.npz'
            np.savez(path, x_mm=axis, y_mm=axis, z_mm=axis, solid_center_origin_mm=np.zeros(3),
                     solid_spacing_mm=1., solid=solid, velocity_mean_mps=velocity)
            volume = FlowVolume(path)
        samples = volume.velocity_at(np.array([[2.5, 3.5, 4.5], [8.8, 3.5, 4.5], [-1., 3.5, 4.5]]))
        np.testing.assert_allclose(samples[0], [2.35, .225, .125])
        self.assertTrue(np.isnan(samples[1:]).all())
        stream = volume.streamlines(np.array([[1., 4., 4.]]), 4., 30., follow_back=False).reshape(-1, 2, 8)
        self.assertGreater(len(stream), 8)
        self.assertTrue((stream[:, 1, 0] < 8.5).all())
        self.assertTrue((stream[:, 1, 0] > stream[:, 0, 0]).all())

    def test_saved_3d_quick_previews_follow_velocity_and_only_show_selected_slice(self):
        for kind, direction_axis, direction in (('cruise', 0, 1.), ('powered_hover', 2, -1.)):
            with self.subTest(kind=kind):
                path = find_flow_preview(kind, self.design)
                self.assertIsNotNone(path)
                report = read_report(kind, path, self.design)
                self.assertFalse(report.error, report.text)
                self.assertEqual(report.data['solve_mode'], 'preview')
                self.assertEqual(report.volume.name, 'velocity_volume.npz')
                clip = FlowPlayback(report.animation, report.planes, volume_path=report.volume,
                                    hover=kind == 'powered_hover',
                                    rotor_centers=report.data['source'].get('lift_rotor_centers_xyz_mm', ()),
                                    diameter_mm=report.data.get('diameter_mm', 48.))
                self.assertEqual(clip.selection, 'volume')
                self.assertFalse(clip.can_overlay)
                self.assertNotIn('combined', [view['key'] for view in clip.views])
                self.assertIn('三维平均流场', clip.detail)
                frame, _ = clip.frame(.25, 1.)
                stream = frame['streamlines'].reshape(-1, 2, 8)
                self.assertGreater(len(stream), 1000)
                self.assertTrue((np.ptp(stream[:, 0, :3], axis=0) > 10.).all())
                self.assertGreater(direction * np.median(stream[:, 1, direction_axis] - stream[:, 0, direction_axis]), 0.)
                self.assertIsNone(frame['contour'])
                clip.overlay = True
                self.assertIsNone(clip.frame(.5, 1.)[0]['contour'])
                clip.selection = 'xz'
                height = dict(report.planes)[clip.selection]
                contour = clip.frame(.5, 1.)[0]['contour']
                self.assertTrue(np.allclose(contour[:, 1], height))

    def test_saved_hover_shows_downwash_streamlines_and_horizontal_speed(self):
        report = read_report('powered_hover', find_report('powered_hover', self.design, saved=True), self.design)
        self.assertFalse(report.error, report.text)
        self.assertEqual(report.data['solve_mode'], 'frame-only')
        self.assertIn('俯仰力矩前后半段最大差', report.text)
        self.assertIn('未通过带架初筛', report.notice)
        centers = report.data['source']['lift_rotor_centers_xyz_mm']
        clip = FlowPlayback(report.animation, report.planes, hover=True, rotor_centers=centers, diameter_mm=report.data['diameter_mm'])
        self.assertEqual(clip.selection, 'xz')
        stream = clip.frame(0., 1.)[0]['streamlines'].reshape(-1, 2, 8)
        self.assertGreater(len(stream), 100)
        for station, span, height in centers[::2]:
            near_disk = (abs(stream[:, 0, 0] - station) < 12.) & (abs(stream[:, 0, 2] - height) < 9.)
            self.assertGreater(near_disk.sum(), 4)
            self.assertTrue((stream[near_disk, 1, 2] < stream[near_disk, 0, 2]).all())
            self.assertTrue((stream[near_disk, :, 1] == span).all())
        clip.selection = 'xy'
        frame, _ = clip.frame(0., 1.)
        self.assertFalse(clip.has_streamlines)
        self.assertFalse(len(frame['streamlines']))
        self.assertTrue((frame['contour'][:, 2] == centers[0][2] - report.data['diameter_mm']).all())


if __name__ == '__main__':
    unittest.main()
