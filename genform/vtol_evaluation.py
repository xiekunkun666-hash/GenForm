"""Separate CFD screening checks from force and moment comparisons."""

import math


GRAVITY = 9.80665
CRUISE_LOADS = (('lift_N', '升力'), ('drag_N', '阻力'), ('nose_up_Nm', '俯仰力矩'))
HOVER_LOADS = (('Fz_N', '机架竖向力'), ('My_Nm', '俯仰力矩'),
               ('disk_power_W', '桨盘功率'), ('rear_disk_downwash_mps', '后桨下洗'))


def finite(value):
    return value if type(value) in (float, int) and math.isfinite(value) else None


def check(label, passed, detail):
    return {'label': label, 'detail': detail,
            'status': '通过本项' if passed is True else '超限' if passed is False else '待复核',
            'tone': 'ok' if passed is True else 'bad' if passed is False else 'pending'}


def variation(key, label, fraction, limit, *, passed=None, delta=None):
    fraction = finite(fraction)
    if fraction is None or fraction < 0.:
        return None
    if passed is None and limit is not None:
        passed = fraction <= limit
    detail = f'{label} {fraction:.1%}'
    if key.endswith('_Nm') and (change := finite(delta)) is not None and abs(change) >= .00005:
        detail += f'（{abs(change):.4f} N·m）'
    return fraction, detail, passed


def comparison(label, changes, limit, prefix, missing):
    present = [change for change in changes if change is not None]
    if not present:
        return check(label, None, missing)
    _, detail, _ = max(present, key=lambda change: (change[2] is False, change[0]))
    states = [change[2] for change in present]
    passed = False if False in states else True if len(present) == len(changes) and all(states) else None
    return check(label, passed, prefix + detail + (f' · 上限 {limit:.0%}' if limit is not None else ''))


def cruise_changes(data, runs):
    thresholds = data.get('screening_limits', {})
    grid_limit = finite(thresholds.get('grid_relative_change'))
    time_limit = finite(thresholds.get('half_window_relative_change'))
    grid, windows = [], []
    for key, label in CRUISE_LOADS:
        metric = data.get('loads', {}).get(key, {})
        for pair in metric.get('grid_pairs', ()):
            grid.append(variation(key, label, pair.get('relative_change'), grid_limit,
                                  passed=pair.get('within_limit'), delta=pair.get('delta_Nm')))
        for window in metric.get('time_windows', ()):
            windows.append(variation(key, label, window.get('relative_change'), time_limit,
                                     passed=window.get('within_limit'), delta=window.get('delta_Nm')))
        if not runs:
            grid.append(variation(key, label, metric.get('grid_relative_change'), grid_limit))
            windows.append(variation(key, label, metric.get('fine_window_relative_change'), time_limit))
    return grid, windows, grid_limit, time_limit


def hover_changes(data, runs):
    thresholds = data.get('thresholds', {})
    grid_limit = finite(thresholds.get('grid_fraction'))
    time_limit = finite(thresholds.get('time_window_fraction'))
    grid, windows = [], []
    for case, metrics in data.get('screening', {}).items():
        for key, label in HOVER_LOADS:
            if key not in metrics:
                continue
            result = metrics[key]
            if case == 'rotors_only':
                label = f'无机架·{label}'
            grid.append(variation(key, label, result.get('grid_fraction'), grid_limit, delta=result.get('grid_delta')))
            deltas = result.get('time_window_deltas', ())
            for index, fraction in enumerate(result.get('time_window_fractions', ())):
                delta = deltas[index] if index < len(deltas) else None
                windows.append(variation(key, label, fraction, time_limit, delta=delta))
    if not windows and data.get('solve_mode') == 'preview':
        fine = runs[-1]
        metrics = fine['loads'] | fine['flow']
        for key, label in HOVER_LOADS:
            floor = finite(thresholds.get('denominator_floors', {}).get(key))
            result = metrics.get(key, {})
            first, second, mean = (finite(result.get(field)) for field in ('first_half_mean', 'second_half_mean', 'mean'))
            if floor is not None and floor > 0. and None not in (first, second, mean):
                delta = second - first
                windows.append(variation(key, label, abs(delta) / max(abs(mean), floor), time_limit, delta=delta))
    return grid, windows, grid_limit, time_limit


def quality_summary(data, runs, hover):
    sizes_mm = [run.get('dx_mm') for run in runs] if runs else data.get('mesh_mm', ())
    spacings = sorted({size for value in sizes_mm if (size := finite(value)) is not None and size > 0.}, reverse=True)
    sizes = ' / '.join(f'{spacing:g}' for spacing in spacings)
    grid, windows, grid_limit, time_limit = (hover_changes if hover else cruise_changes)(data, runs)
    grid_check = (comparison('网格对比', grid, grid_limit, f'{sizes} mm · ', f'{sizes} mm · 未记录网格差值')
                  if len(spacings) > 1 else check('网格对比', None, f'仅 {sizes} mm · 需同工况加密' if sizes else '未记录网格尺寸'))
    rows = [grid_check, comparison('采样稳定性', windows, time_limit, '最大差：', '未记录前后半段差值')]
    coverage = data.get('window_coverage', [])
    windows_checked = [coverage] if isinstance(coverage, dict) else coverage
    if any(window.get('within_limits') is False for window in windows_checked):
        rows.append(check('采样时长', False, '预热或统计时间太短，需要延长后复算'))
    if hover:
        mach_limit = finite(data.get('thresholds', {}).get('diagnostic_mach'))
        mach = max((value for cases in data['runs'].values() for run in cases
                    if (value := finite(run.get('maximum_diagnostic_mach'))) is not None), default=0.)
        if mach_limit is not None and mach > mach_limit:
            rows.append(check('计算马赫数', False, f'最大 {mach:.3f} · 上限 {mach_limit:g}'))
    elif any(result.get('within_limits') is False for result in data.get('physical_checks', {}).get('positive_mean_drag', ())):
        rows.append(check('阻力方向', False, '有一档网格的平均阻力不是正值'))
    mode = data.get('solve_mode')
    passed = data.get('with_frame_within_screening_limits' if hover and mode == 'frame-only' else 'within_screening_limits')
    legacy_sampling = ('kernels_sha256' in data if hover else bool(runs and 'engine_sha256' in runs[-1]))
    if mode == 'preview':
        status, tone = '快速预览', 'pending'
    elif legacy_sampling and data.get('sample_width_steps') != 2:
        status, tone = '旧采样待复核', 'pending'
    elif passed is False or any(row['tone'] == 'bad' for row in rows):
        status, tone = '初筛未通过', 'bad'
    elif passed is True and all(row['tone'] == 'ok' for row in rows):
        status, tone = '通过数值初筛', 'ok'
    else:
        status, tone = '待复核', 'pending'
    return {'status': status, 'tone': tone, 'rows': rows}


def metric(label, actual, target, *, unit='N', missing_target='—', show_shortfall=False):
    digits = 3 if unit == 'N' else 4
    difference = actual - target if actual is not None and target is not None else None
    return {'label': label, 'unit': unit, 'actual': f'{actual:.{digits}f}' if actual is not None else '—',
            'target': ('0' if target == 0. else f'{target:.{digits}f}') if target is not None else missing_target,
            'difference': f'{difference:+.{digits}f}' if difference is not None else '—',
            'shortfall': show_shortfall and difference is not None and difference < -.0005}


def weight(mass_g):
    mass_g = finite(mass_g)
    return mass_g * .001 * GRAVITY if mass_g is not None and mass_g > 0. else None


def cruise_performance(data, runs):
    mass = data.get('source', {}).get('example_loaded_mass_g')
    gravity = weight(mass)
    loaded_cg = data.get('moment_reference', {}).get('type') == 'example loaded CG'
    loads, field = (runs[-1]['loads'], 'mean') if runs else (data['loads'], 'fine_mean')
    lift, drag, pitch = (finite(loads[key].get(field)) for key, _ in CRUISE_LOADS)
    basis = f'{data["speed_m_s"]:g} m/s · 迎角 {data["alpha_deg"]:.2f}°' if runs else ''
    if gravity is not None:
        basis += f' · 参考整机 {mass:.2f} g'
    rows = [metric('升力', lift, gravity, missing_target='质量待录入', show_shortfall=True),
            metric('阻力', drag, None, missing_target='尾推待测'),
            metric('气动俯仰', pitch, 0. if loaded_cg else None, unit='N·m', missing_target='重心待定')]
    note = '升力与自重比较；阻力需由尾推抵消。'
    note += '俯仰绕参考重心，未加尾推力矩。' if loaded_cg else '俯仰力矩未按整机重心比较。'
    return {'basis': basis, 'rows': rows, 'note': note}


def hover_performance(data, runs):
    fine = runs[-1]
    mass = data['mass_g']
    thrust = data['vertical_force_from_disks_N']
    force = fine['loads']['Fz_N']['mean']
    balance = next((row for row in data.get('nominal_hover_balance', ()) if row.get('dx_mm') == fine['dx_mm']), {})
    pitch = finite(balance.get('pitch_residual_Nm'))
    if pitch is None and data.get('cg_xyz_mm'):
        grid = next((row for row in data.get('geometry_grids', ()) if row.get('dx_mm') == fine['dx_mm']), {})
        disk_pitch = finite(grid.get('disk_reaction_My_Nm'))
        if disk_pitch is not None:
            pitch = fine['loads']['My_Nm']['mean'] + disk_pitch
    rows = [metric('向上合力', thrust + force, weight(mass), show_shortfall=True),
            metric('重心俯仰', pitch, 0., unit='N·m')]
    note = f'四桨设定推力 {thrust:.3f} N，机架气动力 {force:+.3f} N。实桨推力待测。'
    return {'basis': f'设定整机 {mass:.2f} g · 悬停平衡', 'rows': rows, 'note': note}


def evaluate_aero(kind, data):
    hover = kind == 'powered_hover'
    runs = data['runs']['with_frame'] if hover else data.get('runs', [])
    return quality_summary(data, runs, hover), (hover_performance if hover else cruise_performance)(data, runs)
