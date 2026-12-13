"""在面配合的范围内移动零件，滑块和视图拖动用同一套约束。"""
from __future__ import annotations

import math

from PySide6.QtCore import Slot

from .. import assembly_mates as mating


DRIVE_CONFLICT = '这个位置与其他配合冲突，保留上一个位置'
FORMULA_CONFLICT = '这个位置由表达式控制，请先修改零件的位置或转角表达式'


class FaceLimitMixin:
    def _limit_details(self, number, row, tables, known):
        if self._mesh_loading or number in self._mate_errors:
            return {}
        try:
            low, high = mating.bounds(row, known)
            value, _, _ = mating.measure(row, self._parts, tables)
        except (ValueError, TypeError, ArithmeticError):
            return {}
        return {'min': low, 'max': high, 'value': min(max(value, low), high)} if math.isfinite(value) else {}

    def _limit_trial(self, number, target, tables, known):
        poses, problems = mating.solve(self._parts, self._mates, tables, known, drive=(number, target),
                                       motion_parts=self._motion_parts())
        if problems or not poses:
            return {}, DRIVE_CONFLICT
        for index, placement in poses.items():
            part = self._parts[index]
            for field, formulas in (part.get('formula') or {}).items():
                for axis, formula in enumerate(formulas or ()):
                    if formula:
                        change = placement[field][axis] - part[field][axis]
                        if abs(math.remainder(change, 360.0) if field == 'turn' else change) > 1e-6:
                            return {}, FORMULA_CONFLICT
        return poses, ''

    def _limit_driving(self):
        return self.pinned and self._mode == 'assembly' and self._mate_draft is None and self._joint_adding < 0

    @Slot(int, float)
    def driveFaceLimit(self, number, value):
        if not self._limit_driving() or not math.isfinite(value) or not 0 <= number < len(self._mates):
            return
        row = self._mates[number]
        if row['kind'] not in mating.LIMIT_KINDS or not self._mate_layout_ready():
            return
        tables, known = self._face_tables(), self._param_values(report=False)
        bounds = self._limit_details(number, row, tables, known)
        if not bounds:
            return
        value = min(max(value, bounds['min']), bounds['max'])
        if abs(value - bounds['value']) <= 1e-9:
            feedback = (-1, '')
        else:
            poses, problem = self._limit_trial(number, value, tables, known)
            if poses:
                self._face_poses_to_parts(poses)
                self._parts_changed(meshes=False, layout=False)
                return
            feedback = (number, problem)
        if feedback != self._limit_feedback:
            self._limit_feedback = feedback
            self.changed.emit()

    def face_limit_drag(self, index, point):
        if not self._limit_driving() or self._mesh_loading:
            return None
        tables, known = self._face_tables(), self._param_values(report=False)
        candidates = {}
        for number, row in enumerate(self._mates):
            if row['part'] == index and row['kind'] in mating.LIMIT_KINDS:
                state = self._limit_details(number, row, tables, known)
                if state and state['min'] < state['max']:
                    candidates[number] = row
        if not candidates:
            return None

        part = self._parts[index]
        turn, origin = mating.pose(part)
        grip = turn.T @ (point - origin)
        ticket = self._mesh_ticket

        def valid(number, row):
            return (ticket == self._mesh_ticket and self._limit_driving() and number < len(self._mates)
                    and self._mates[number] is row)

        def sample(choice):
            for number, row in candidates.items():
                if (choice is not None and choice != number) or not valid(number, row):
                    continue
                state = self._limit_details(number, row, tables, known)
                if not state:
                    continue
                low, high, value = (state[key] for key in ('min', 'max', 'value'))
                step = min(0.1, (high - low) / 200)
                turn, origin = mating.pose(part)
                starts = sorted((max(low, value - step), min(high, value + step)), key=lambda target: -abs(target - value))
                for target in starts:
                    if abs(target - value) <= 1e-9:
                        continue
                    poses, _ = self._limit_trial(number, target, tables, known)
                    if index in poses:
                        trial_turn, trial_origin = mating.pose(dict(part, **poses[index]))
                        yield number, turn @ grip + origin, trial_turn @ grip + trial_origin, target - value
                        break

        def advance(number, step):
            if valid(number, candidates[number]):
                state = self._limit_details(number, candidates[number], tables, known)
                if state:
                    self.driveFaceLimit(number, state['value'] + step)

        return sample, advance
