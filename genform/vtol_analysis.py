"""Run the small-VTOL studies and show their results in the GenForm workbench."""

import codecs
from dataclasses import dataclass
import math
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic

from PySide6.QtCore import QObject, Property, QProcess, QProcessEnvironment, QStandardPaths, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from examples.vtol_fixed_wing.analysis_job import (
    cloudwing_source, default_mass, model_family, short_nose_source, supports_cfd_preview, validate_cfd_preview, validate_source,
)
from .vtol_reports import STUDY_TITLES, find_flow_preview, find_report, read_report


ROOT = Path(__file__).resolve().parents[1]
SOLVERS = ROOT / 'examples' / 'vtol_fixed_wing'
PARAMETER_NAMES = {'mass': '起飞重量', 'thrust': '推力', 'side': '侧向力', 'drop': '落高', 'duration': '触地后时长',
                   'speed': '来流速度', 'alpha': '迎角', 'elevator': '升降舵角', 'rotors': '旋翼数量', 'diameter': '旋翼直径'}


def number(params, key, low, high):
    try:
        value = float(params.get(key, ''))
    except (ValueError, TypeError):
        value = math.nan
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{PARAMETER_NAMES[key]}：请输入 {low:g} 到 {high:g} 的数值')
    return str(value)


def job_arguments(kind, source, params, output):
    family = validate_source(kind, source)
    base = ['-B', '-u', str(SOLVERS / 'analysis_job.py'), kind, '--output', str(output)]
    mode = params.get('mode', 'review')
    if mode not in ('preview', 'review'):
        raise ValueError('求解档位：请选择快速预览或双网格复核。')
    if mode == 'preview':
        validate_cfd_preview(kind, family)
        base += ['--preview']
    if kind != 'hover':
        base += ['--design', str(source)]
    if kind in ('structure', 'impact', 'hover'):
        base += ['--mass-g', number(params, 'mass', 1 if kind == 'hover' else 80, 10000)]
    elif kind == 'powered_hover':
        base += ['--mass-g', number(params, 'mass', 80, 200)]
    if kind == 'structure' and family != 'carrera':
        base += ['--thrust-n', number(params, 'thrust', .001, 100), '--side-n', number(params, 'side', 0, 100)]
    elif kind == 'impact':
        base += ['--drop-mm', number(params, 'drop', 1, 100), '--duration-ms', number(params, 'duration', .1, 15)]
    elif kind == 'cruise':
        base += ['--speed', number(params, 'speed', 2, 50), '--alpha', number(params, 'alpha', -20, 20)]
        if short_nose_source(source) and 'elevator' in params:
            base += ['--elevator', number(params, 'elevator', -20, 20)]
    elif kind == 'trim':
        base += ['--speed', number(params, 'speed', 12, 30)]
    elif kind == 'hover':
        count = float(number(params, 'rotors', 1, 16))
        if not count.is_integer():
            raise ValueError('旋翼数量必须是整数')
        base += ['--rotors', str(int(count)), '--diameter-mm', number(params, 'diameter', 5, 1000)]
    return base


@dataclass
class Job:
    kind: str
    folder: Path | None
    status: str = 'running'
    output: Path | None = None
    log: str = ''


def source_info(kind, source):
    family, error = model_family(source), ''
    if kind:
        try:
            validate_source(kind, source, family)
        except (ValueError, OSError, RuntimeError) as failure:
            error = str(failure)
    return {'family': family, 'error': error, 'cloudwing': cloudwing_source(source),
            'cfdPreview': supports_cfd_preview(kind, family),
            'shortNose': short_nose_source(source), 'defaultMass': str(default_mass(family, source))}


class VtolAnalysis(QObject):
    changed = Signal()
    studyChanged = Signal()
    sourceChanged = Signal()
    resultChanged = Signal()
    playbackChanged = Signal()
    flowDisplayChanged = Signal()

    def __init__(self, app):
        super().__init__(app)
        self._app = app
        self._process = QProcess(self)
        self._process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._process.readyReadStandardOutput.connect(self._read)
        self._process.finished.connect(self._finished)
        self._process.errorOccurred.connect(self._error)
        self._study, self._folder = '', None
        self._info = source_info('', None)
        self._document_at_selection = None
        self._jobs = {}
        self._running = None
        self._example = None
        self._flow_preview = None
        self._result = None
        self._reported_from = ''
        self._playback = None
        self._playback_error = ''
        self._position, self._scale, self._caption, self._play_start = 0., 1., '', 0.
        self._playback_speed = 1.
        self._flow_resume = False
        self._clock = QTimer(self)
        self._clock.setInterval(33)
        self._clock.timeout.connect(self._tick)
        self._cancelled = False
        self._decoder = None
        for name in ('changed', 'sketchChanged', 'startChanged'):
            if (signal := getattr(app, name, None)) is not None:
                signal.connect(self._document_changed)

    @Property(str, notify=studyChanged)
    def study(self):
        return self._study

    @Property(str, notify=sourceChanged)
    def folder(self):
        return str(self._folder or '')

    @Property('QVariantMap', notify=sourceChanged)
    def source(self):
        return self._info

    @property
    def _job(self):
        return self._jobs.get((self._study, self._folder))

    @Property(str, notify=changed)
    def status(self):
        return self._job.status if self._job else 'idle'

    @Property(str, notify=changed)
    def log(self):
        return self._job.log if self._job else ''

    @Property(str, notify=changed)
    def output(self):
        return str(self._job.output or '') if self._job else ''

    @Property(str, notify=changed)
    def runningStudy(self):
        return self._running.kind if self._running else ''

    @Property('QVariantMap', notify=resultChanged)
    def result(self):
        report = self._result
        return {'origin': self._reported_from, 'hasExample': self._example is not None,
                 'hasFlowPreview': self._flow_preview is not None,
                'hasJob': self._job_report() is not None, 'text': report.text if report else '',
                'notice': report.notice if report else '', 'error': bool(report and report.error),
                'path': str(report.path) if report else '', 'image': QUrl.fromLocalFile(str(report.image)) if report and report.image else QUrl(),
                'canAnimate': bool(report and report.animation), 'canOpenModel': bool(report and report.assembly),
                'playbackError': self._playback_error,
                'quality': report.quality if report else {}, 'performance': report.performance if report else {}}

    @Property('QVariantMap', notify=playbackChanged)
    def playback(self):
        clip = self._playback
        return {'active': clip is not None, 'playing': self._clock.isActive(), 'position': self._position,
                'caption': self._caption, 'scale': self._scale, 'speed': self._playback_speed, 'kind': clip.kind if clip else '',
                'title': clip.title if clip else '', 'detail': clip.detail if clip else '',
                'rangeText': f'{clip.range:.3g} {clip.unit}' if clip else '',
                'warning': bool(clip and self._result and self._result.notice)}

    @Property('QVariantMap', notify=flowDisplayChanged)
    def flowDisplay(self):
        clip = self._playback
        if clip is None or clip.kind != 'flow':
            return {'selection': '', 'views': [], 'ticks': [], 'palette': [], 'overlay': False,
                    'hasStreamlines': False, 'canOverlay': False}
        return {'selection': clip.selection, 'views': clip.views, 'ticks': clip.ticks, 'palette': clip.palette,
                'overlay': clip.overlay, 'hasStreamlines': clip.has_streamlines, 'canOverlay': clip.can_overlay}

    def _document(self):
        kind = getattr(self._app, 'docKind', 'part')
        current = self._app.sim.path if kind == 'assembly' else self._app.session.document.path if kind == 'part' else ''
        return kind, Path(current).absolute() if current else None

    def _document_changed(self):
        if self._study and (self._document_at_selection != self._document() or getattr(self._app, 'sketchActive', False)
                            or getattr(self._app, 'startPage', False) or getattr(self._app, 'tab', 'simulate') != 'simulate'):
            self.closeStudy()
        elif self._playback is not None and self._playback.kind == 'flow' and not self._matches_flow_document():
            self.closePlayback()

    @Slot(str)
    def selectStudy(self, kind):
        if kind not in STUDY_TITLES:
            return
        document = self._document()
        if self._study == kind and document == self._document_at_selection:
            return
        if not self._study or document != self._document_at_selection:
            self._folder = document[1].parent if document[1] else None
        self._document_at_selection = document
        self._study = kind
        self._refresh_context()
        self.studyChanged.emit()

    @Slot()
    def closeStudy(self):
        if self._study:
            self._study = ''
            self._refresh_context()
            self.studyChanged.emit()

    @Slot(str)
    def setFolder(self, value):
        try:
            folder = Path(value.strip()).expanduser().absolute() if value.strip() else None
        except (OSError, RuntimeError, ValueError) as error:
            self._info = {**self._info, 'error': f'算例目录有误：{error}'}
            self.sourceChanged.emit()
            return
        if folder != self._folder:
            self._folder = folder
            self._refresh_context()

    def _refresh_context(self):
        self._info = source_info(self._study, self._folder)
        self._example = find_report(self._study, self._folder, saved=True)
        self._flow_preview = find_flow_preview(self._study, self._folder)
        self._set_result('job' if self._job_report() else 'flow-preview' if self._flow_preview else 'example')
        self.sourceChanged.emit()
        self.changed.emit()

    def _job_report(self):
        job = self._job
        return find_report(self._study, job.output, saved=False) if job and job.status == 'done' else None

    @Slot(str)
    def selectReport(self, origin):
        if origin in ('example', 'job', 'flow-preview'):
            self._set_result(origin)

    def _set_result(self, origin):
        self.closePlayback()
        self._playback_error = ''
        path = {'job': self._job_report, 'example': lambda: self._example, 'flow-preview': lambda: self._flow_preview}[origin]()
        self._result = read_report(self._study, path, self._folder) if path else None
        self._reported_from = origin if self._result else ''
        self.resultChanged.emit()

    def open_impact_report(self, filename, play=False):
        path = Path(filename).absolute()
        self._app.setTab('simulate')
        self.selectStudy('impact')
        if self._example != path:
            self._example = path
            self._set_result('example')
        if play:
            self.startPlayback()

    @Slot(QUrl, result=str)
    def folderPath(self, url):
        return url.toLocalFile()

    @Slot('QVariantMap')
    def start(self, params):
        if self._running is not None or not self._study:
            return
        kind = self._study
        job = Job(kind, self._folder)
        self._jobs[(kind, self._folder)] = job
        self._running = job
        self._set_result('job')
        try:
            base = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)) / 'vtol-analysis'
            args = job_arguments(kind, job.folder, params, base)
            base.mkdir(parents=True, exist_ok=True)
            job.output = Path(tempfile.mkdtemp(prefix=f'{kind}-', dir=base))
            args[args.index('--output') + 1] = str(job.output)
        except (ValueError, TypeError, OSError, RuntimeError) as error:
            self._finish('failed', f'无法启动：{error}')
            return
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONIOENCODING', 'utf-8')
        env.insert('OPENBLAS_NUM_THREADS', '1')
        env.insert('MKL_NUM_THREADS', '1')
        env.insert('OMP_NUM_THREADS', '1')
        local_deps = ROOT / '.venv' / 'cad-deps'
        if local_deps.is_dir():
            paths = [str(local_deps), env.value('PYTHONPATH')]
            env.insert('PYTHONPATH', os.pathsep.join(filter(None, paths)))
        executable = Path(sys.executable)
        console = executable.with_name('python.exe')
        if executable.name.lower() == 'pythonw.exe' and console.is_file():
            executable = console
        self._process.setProcessEnvironment(env)
        self._process.setWorkingDirectory(str(ROOT))
        self._decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self._cancelled = False
        self.changed.emit()
        self._process.start(str(executable), args)

    @Slot()
    def stop(self):
        if self._running is not None:
            self._cancelled = True
            self._process.kill()

    @Slot()
    def openResults(self):
        directory = self._result.path.parent if self._result else self.output
        if directory:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    @Slot()
    def openTopologyAssembly(self):
        if self._result and self._result.assembly:
            if self._result.assembly != self._document()[1]:
                self._app.openDocument(str(self._result.assembly))
            else:
                self.closeStudy()

    def _matches_flow_document(self):
        return (self._result is not None and self._result.reference == self._document()[1]
                and self._result.reference is not None and not getattr(self._app.sim, 'dirty', False))

    @Slot()
    def startPlayback(self):
        from .sim.vtol_playback import FlowPlayback, load_impact, load_static

        if not self._result or not self._result.animation or getattr(self._app, 'viewport', None) is None:
            return
        path, origin = self._result.path, self._reported_from
        self.closePlayback()
        report = read_report(self._study, path, self._folder)
        self._result = report
        try:
            if report.error:
                raise ValueError(report.text)
            if not report.animation:
                raise ValueError('找不到三维数据，请重新求解')
            if self._study == 'impact':
                clip = load_impact(report.animation, report.data)
            elif self._study == 'structure':
                clip = load_static(report.animation)
            else:
                if not self._matches_flow_document():
                    raise ValueError('请打开报告对应的原始装配，再播放流场')
                clip = FlowPlayback(report.animation, report.planes, volume_path=report.volume,
                                     hover=self._study == 'powered_hover',
                                    rotor_centers=report.data['source'].get('lift_rotor_centers_xyz_mm', ()),
                                    diameter_mm=report.data.get('diameter_mm', 48.))
        except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError, ImportError) as error:
            self._playback_error = f'无法播放：{error}'
            self.resultChanged.emit()
            return
        self._reported_from = origin
        self._playback, self._playback_error = clip, ''
        self.flowDisplayChanged.emit()
        self._position, self._scale = 0., clip.default_scale
        self._play_start = monotonic()
        self._flow_resume = False
        if clip.kind != 'flow' or clip.has_streamlines:
            self._clock.start()
        self._render_frame()
        self._app.viewport.setView(clip.angles[clip.selection] if clip.kind == 'flow' else 'iso')
        self.resultChanged.emit()

    @Slot()
    def closePlayback(self):
        if self._playback is not None:
            self._clock.stop()
            self._playback = None
            self._app.viewport.set_analysis_frame(None)
            self.flowDisplayChanged.emit()
            self.playbackChanged.emit()

    @Slot()
    def togglePlayback(self):
        if self._playback is None or (self._playback.kind == 'flow' and not self._playback.has_streamlines):
            return
        if self._clock.isActive():
            self._clock.stop()
        else:
            if self._position >= 1.:
                self._position = 0.
            self._play_start = monotonic() - self._position * self._wall_duration()
            self._clock.start()
        self._render_frame()

    @Slot(float)
    def seek(self, position):
        if self._playback is not None and math.isfinite(position):
            self._clock.stop()
            self._position = min(1., max(0., position))
            self._render_frame()

    @Slot()
    def seekPeak(self):
        if self._playback is not None:
            self.seek(self._playback.peak)

    @Slot(float)
    def setScale(self, scale):
        if self._playback is not None and math.isfinite(scale) and 1. <= scale <= 20.:
            self._scale = scale
            self._render_frame()

    @Slot(float)
    def setPlaybackSpeed(self, speed):
        if self._playback is not None and speed in (.5, 1., 2., 4.) and speed != self._playback_speed:
            self._playback_speed = speed
            if self._clock.isActive():
                self._play_start = monotonic() - self._position * self._wall_duration()
            self.playbackChanged.emit()

    @Slot(str)
    def setFlowSection(self, section):
        clip = self._playback
        if clip is not None and clip.kind == 'flow' and section in clip.layers:
            if section != clip.selection:
                if clip.has_streamlines:
                    self._flow_resume = self._clock.isActive()
                clip.selection, clip.overlay = section, False
                if not clip.has_streamlines:
                    self._clock.stop()
                elif self._flow_resume and not self._clock.isActive():
                    self._play_start = monotonic() - self._position * self._wall_duration()
                    self._clock.start()
                self.flowDisplayChanged.emit()
                self._render_frame()
            self._app.viewport.setView(clip.angles[section])

    @Slot(bool)
    def setFlowOverlay(self, enabled):
        clip = self._playback
        if clip is not None and clip.kind == 'flow' and clip.can_overlay and enabled != clip.overlay:
            clip.overlay = enabled
            self.flowDisplayChanged.emit()
            self._render_frame()

    def _wall_duration(self):
        return {'impact': 6., 'structure': 4., 'flow': 4.}[self._playback.kind] / self._playback_speed

    def _tick(self):
        fraction = (monotonic() - self._play_start) / self._wall_duration()
        if self._playback.kind == 'flow':
            self._position = fraction % 1.
        else:
            self._position = min(fraction, 1.)
            if fraction >= 1.:
                self._clock.stop()
        self._render_frame()

    def _render_frame(self):
        clip = self._playback
        frame, self._caption = clip.frame(self._position, self._scale)
        self._app.viewport.set_analysis_frame(frame, getattr(clip, 'bounds', None))
        self.playbackChanged.emit()

    def shutdown(self):
        self._clock.stop()
        self.stop()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.waitForFinished(2000)

    def _read(self):
        data = bytes(self._process.readAllStandardOutput())
        if data and self._decoder is not None and self._running is not None:
            job = self._running
            text = self._decoder.decode(data)
            try:
                with (job.output / 'solver.log').open('ab') as stream:
                    stream.write(data)
            except OSError as error:
                text += f'\n写入求解日志失败：{error}\n'
            job.log = (job.log + text)[-16000:]
            self.changed.emit()

    def _finish(self, status, message):
        job, self._running = self._running, None
        if job is None:
            return
        job.status = status
        job.log += '\n' + message
        if self._job is job:
            self._set_result('job' if self._job_report() else 'example')
        self.changed.emit()

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finish('failed', f'求解器进程无法启动：{self._process.errorString()}')

    def _finished(self, code, exit_status):
        self._read()
        if self._cancelled:
            self._finish('cancelled', '已停止。')
        elif code == 0 and exit_status == QProcess.ExitStatus.NormalExit:
            self._finish('done', '求解结束。')
        else:
            self._finish('failed', f'求解未完成（退出码 {code}），请查看日志。')
