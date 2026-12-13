"""Preview a trim, extend or continuous trim stroke before committing the edit."""
from __future__ import annotations

from collections import deque

from .. import sketchgeom as geom
from ..sketchgeo.editing import trim_stroke_hit
from ..sketchgeo.projection import geometry_locked
from .common import DRAG_PIXELS, HIT_PIXELS


class TrimSweep:
    def __init__(self, point, pixel, basis):
        self.origin, self.pixel, self.basis = point, pixel, basis
        self.path = deque((point,), maxlen=64)
        self.active = False
        self.marks = []
        self.error = ''


class CurveEditMixin:
    def _curve_edit_pick(self, point, pixel):
        found = min(((geom.nearest(shape, point)[0], -index) for index, shape in enumerate(self.shapes)
                     if shape['type'] not in ('point', 'text')), default=None)
        return -found[1] if found and found[0] <= HIT_PIXELS * pixel else None

    def _checked_curve_edit(self, index, point, basis):
        shapes = basis[0]
        if geometry_locked(shapes[index]):
            return None, None, self._locked_hint(shapes[index])
        lineage, marks = list(range(len(shapes))), []
        try:
            if self.tool == 'trim':
                candidate = geom.trim(shapes, index, point, lineage=lineage, preview=marks)
            else:
                candidate = geom.extend(shapes, index, point, preview=marks)
            return self._topology_edit(candidate, lineage, basis=basis), marks[0], ''
        except ValueError as error:
            return None, None, str(error)

    def _curve_edit_preview(self, index, point):
        if index is None:
            return None, None, ''
        key = self.tool, index, point, id(self.shapes), id(self.dims), id(self.constraints)
        if self._curve_trial is None or self._curve_trial[0] != key:
            self._curve_trial = (key, *self._checked_curve_edit(index, point, self._topology_state()))
        return self._curve_trial[1:]

    def _curve_edit_marks(self):
        sweep = self._trim_sweep
        if sweep is not None and sweep.active:
            return sweep.marks
        mark = self._curve_edit_preview(self.hover, self._raw)[1]
        return (mark,) if mark is not None else ()

    def _press_curve_edit(self, point, pixel):
        self.hover = self._curve_edit_pick(point, pixel)
        edit, _, error = self._curve_edit_preview(self.hover, point)
        if edit is not None:
            self._apply_topology_edit(edit)
            self._curve_trial = None
        elif error:
            self.message = error

    def _begin_trim_sweep(self, point, pixel):
        self._trim_sweep = TrimSweep(point, pixel, self._topology_state())
        self.hover = self._curve_edit_pick(point, pixel)

    def _move_trim_sweep(self, point):
        sweep = self._trim_sweep
        start = sweep.path[-1]
        span = geom.dist(start, point)
        if span <= geom.JOIN or (not sweep.active and span <= DRAG_PIXELS * sweep.pixel):
            return
        margin = geom.JOIN / span
        after = -margin if not sweep.active else margin
        sweep.active = True
        sweep.path.append(point)
        self.hover = None
        stroke, crossings = ('line', start, point), {}
        while hit := trim_stroke_hit(sweep.basis[0], stroke, after, crossings):
            along, index, spot = hit
            after = along + margin
            edit, mark, error = self._checked_curve_edit(index, spot, sweep.basis)
            if edit is not None:
                sweep.basis = edit
                sweep.marks.append(mark)
            elif not sweep.error:
                sweep.error = error

    def _release_trim_sweep(self, point):
        sweep = self._trim_sweep
        self._move_trim_sweep(point)
        self._trim_sweep = None
        if not sweep.active:
            self._press_curve_edit(sweep.origin, sweep.pixel)
            return
        if sweep.marks:
            self._apply_topology_edit(sweep.basis)
        if sweep.error:
            self.message = sweep.error
        self._curve_trial = None

    def _cancel_trim_sweep(self):
        if self._trim_sweep is None:
            return False
        self._trim_sweep = self._curve_trial = self._press = self.hover = None
        return True
