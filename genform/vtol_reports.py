"""Read a template result and describe what the workbench can show."""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

from .vtol_evaluation import evaluate_aero

from examples.vtol_fixed_wing.analysis_job import (
    AERO_RECHECK_DIR, CARRERA_FILES, HOVER_PREVIEW, HOVER_REPORT, LEGACY_FRAME, TRIM_REPORT,
    paired_cfd_sampling, short_nose_source, trim_input_names, trim_files,
)


IMPACT_REPORT = 'left_front_impact_comparison.json'
FLOW_PREVIEW_DIR = 'simulation/flow_preview_3d'
STUDY_TITLES = {
    'structure': '结构静载', 'impact': '落地冲击', 'cruise': '巡航 CFD', 'powered_hover': '四桨悬停',
    'topology': '拓扑优化', 'trim': '过渡配平', 'hover': '悬停估算',
}
REPORT_FILES = {
    'structure': ('left_front_static_comparison.json', 'structural_comparison.json'),
    'impact': (IMPACT_REPORT,), 'cruise': ('cruise_comparison.json',), 'powered_hover': (HOVER_REPORT,),
    'topology': ('topology_report.json', 'topology.json'), 'trim': (TRIM_REPORT,), 'hover': ('hover_ideal_estimate.json',),
}
CASE_DIRS = {
    'structure': ('simulation/landing', 'simulation'), 'impact': ('simulation/landing_refined', 'simulation/landing', 'simulation'),
    'cruise': (f'{AERO_RECHECK_DIR}/cruise_farfield', 'simulation/cruise', 'simulation/cruise_refined', 'simulation/software_cruise_check'),
    'powered_hover': (f'{AERO_RECHECK_DIR}/hover_powered', 'simulation/hover_powered'),
    'topology': ('', 'simulation/software_topology_check'),
    'trim': (f'{AERO_RECHECK_DIR}/trim', 'simulation/trim'), 'hover': (),
}


@dataclass
class Report:
    path: Path
    data: dict = field(default_factory=dict)
    text: str = ''
    notice: str = ''
    error: bool = False
    image: Path | None = None
    animation: Path | None = None
    volume: Path | None = None
    planes: tuple = ()
    assembly: Path | None = None
    reference: Path | None = None
    quality: dict = field(default_factory=dict)
    performance: dict = field(default_factory=dict)


def find_report(kind, folder, saved):
    if folder is not None and kind in REPORT_FILES:
        directories = CASE_DIRS[kind] if saved else ('',)
        return next((path for directory in directories for name in REPORT_FILES[kind]
                     if (path := folder / directory / name).is_file()), None)
    return None


def find_flow_preview(kind, folder):
    if folder is not None and kind in ('cruise', 'powered_hover'):
        return find_report(kind, folder / FLOW_PREVIEW_DIR / kind, saved=False)
    return None


def child(directory, name):
    if not isinstance(name, str) or not name or Path(name).name != name or name in ('.', '..'):
        raise ValueError('报告内的文件名无效')
    return directory / name


def verify_digest(path, digest):
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
            raise ValueError('模型已改动，请重新求解')


def verify_source(kind, design, output, data):
    if design is None or kind == 'hover':
        return None
    metadata = data.get('source')
    metadata = metadata if isinstance(metadata, dict) else data
    if kind == 'topology' and 'result_sha256' in data:
        design, hashes = output, data['result_sha256']
    else:
        hashes = data.get('source') if kind == 'trim' else metadata.get('verified_input_sha256')
    if short_nose_source(design):
        if not isinstance(hashes, dict) or hashes.keys() != set(trim_input_names(design)):
            raise ValueError('报告与当前装配文件不匹配，请重新求解')
        for name, digest in hashes.items():
            verify_digest(design / name, digest)
        return design / trim_files(design)[1]
    digest = metadata.get('result_stl_sha256') if kind == 'topology' else metadata.get('source_stl_sha256')
    if kind == 'topology' and digest:
        verify_digest(output / CARRERA_FILES[0], digest)
        return output / CARRERA_FILES[1]
    if digest and (design / CARRERA_FILES[1]).is_file():
        verify_digest(design / CARRERA_FILES[0], digest)
        return design / CARRERA_FILES[1]
    if digest:
        verify_digest(design / LEGACY_FRAME[1], digest)
        if step_digest := metadata.get('source_step_sha256'):
            verify_digest(design / LEGACY_FRAME[0], step_digest)
    return None


def format_structure(view, data):
    if isinstance(data['cases'], list):
        coarse, fine = data['cases']
        spacing = ' / '.join(f'{case["mesh"]["local_spacing_mm"]:.3f}' for case in (coarse, fine))
        view.text = (f'整机 {data["mass_g"]:.2f} g · 左前脚固定 · 3g\n'
                     f'左前脚接头网格：{spacing} mm\n\n'
                     f'全机最大位移：{fine["max_displacement_mm"]:.3f} mm\n'
                     f'左前脚接头 P95 应力：{fine["target_zone_p95_von_mises_MPa"]:.3f} MPa')
        view.notice = ('两档局部网格差异偏大。' if not data['within_screening_limit'] else '')
        name = fine.get('fields') or f'left_front_static_div{fine["mesh"]["refine_divisions"]}_fields.npz'
        view.animation = child(view.path.parent, name)
    else:
        names = {'four_feet_4g': '四脚 4g', 'front_left_first_3g': '左前单脚 3g', 'tail_pusher_mount': '尾推座'}
        view.text = '\n\n'.join(f'{names.get(name, name)}\n最大位移 {case["metrics"]["max_displacement_mm"]["fine"]:.3f} mm'
                                for name, case in data['cases'].items())
        view.notice = '' if data['within_screening_limits'] else '两档网格差异超出初筛阈值。'


def format_impact(view, data):
    from .sim.vtol_playback import IMPACT_PLAYBACK

    fine = data['runs']['fine_dt']
    force = fine['peaks']['peak_left_front_contact_N']
    stress = fine['peaks']['peak_junction_p95_MPa']
    checks = data['relative_peak_changes_vs_fine_dt']
    change = checks['smaller_space']['peak_junction_p95_MPa']
    release = fine['first_full_contact_release_ms']
    release_text = f'{release:.2f} ms' if release is not None else '计算时段内未离地'
    view.text = (f'落高 {data["drop_height_mm"]:g} mm · 整机 {data["mass_g"]:.2f} g\n'
                 f'左前脚先触地 · 计算 {data["duration_after_first_touch_ms"]:g} ms\n\n'
                 f'左前脚峰值接触力：{force["value"]:.2f} N（{force["time_ms"]:.2f} ms）\n'
                 f'接头 P95 应力峰值：{stress["value"]:.2f} MPa\n首次离地：{release_text}\n\n'
                 f'时间步减半后，峰值接触力变化 {checks["base_dt"]["peak_total_contact_N"]:.2%}；'
                 f'改变振动子空间后，接头 P95 应力变化 {change:.1%}。')
    if data.get('all_variations_within_screening_limit') is False or change > .15:
        view.notice = '部分峰值未通过敏感性检查，先用来定位薄弱部位。'
    view.animation = view.path.with_name(IMPACT_PLAYBACK)


def flow_files(view, run):
    directory = child(view.path.parent, run['directory'])
    view.animation = directory / 'slices.npz'
    if name := run.get('velocity_volume'):
        view.volume = child(directory, name)


def format_cruise(view, data):
    view.notice = {True: '', False: '未通过网格或采样窗初筛，暂不用于固定翼切换。',
                   None: '只有一档网格。'}[data['within_screening_limits']]
    if 'runs' not in data:
        loads = data['loads']
        view.text = (f'细网格升力 {loads["lift_N"]["fine_mean"]:+.3f} N\n'
                     f'细网格阻力 {loads["drag_N"]["fine_mean"]:+.3f} N\n'
                     f'俯仰力矩 {loads["nose_up_Nm"]["fine_mean"]:+.4f} N·m')
        return
    rows = [f'{run["dx_mm"]:g} mm 网格：升力 {run["loads"]["lift_N"]["mean"]:+.3f} N，'
            f'阻力 {run["loads"]["drag_N"]["mean"]:+.3f} N，'
            f'俯仰 {run["loads"]["nose_up_Nm"]["mean"]:+.4f} N·m' for run in data['runs']]
    conditions = (f'{data["speed_m_s"]:g} m/s · 迎角 {data["alpha_deg"]:.2f}° · '
                  f'升降舵上抬 {data.get("elevator_deg_trailing_edge_up", 0.):.2f}°')
    if (scale := data.get('crossflow_pad_scale', 1.)) > 1.:
        conditions += f'\n侧面和上下边界留距 ×{scale:g}'
    view.text = conditions + '\n\n' + '\n\n'.join(rows)
    view.image = view.path.with_name('flow_preview.png')
    fine = data['runs'][-1]
    if data.get('solve_mode') == 'preview':
        view.notice = '单网格快速预览，用于查看流场。对比气动力请选双网格复核。'
        if 'wall_seconds' in fine:
            view.text += f'\n\n流场求解耗时：{fine["wall_seconds"]:.0f} 秒'
    elif len(data['runs']) == 1 and paired_cfd_sampling(data):
        if 'warmup_s' in fine and 'average_s' in fine:
            start = fine['warmup_s'] * 1000.
            end = start + fine['average_s'] * 1000.
            view.text += f'\n\n采样：{start:.0f}–{end:.0f} ms'
        checks = data.get('loads', {}).get('nose_up_Nm', {}).get('time_windows', ())
        if checks and not checks[0]['within_limit']:
            view.notice = f'只有一档网格。俯仰前后半段差 {abs(checks[0]["delta_Nm"]):.4f} N·m，暂不用于固定翼切换。'
    if 'engine_sha256' in fine and not paired_cfd_sampling(data):
        view.notice = '旧报告用了单步取样，载荷请以重新求解的结果为准。'
    if view.reference is not None and 'directory' in fine and 'sampled_slice_xyz_mm' in fine:
        wake, span, up = fine['sampled_slice_xyz_mm']
        flow_files(view, fine)
        view.planes = (('xy', up), ('xz', span), ('yz', wake))


def format_hover(view, data):
    frames = data['runs']['with_frame']
    fine = frames[-1]
    mode = data.get('solve_mode')
    thrust = data['disk_thrust_N']
    force, pitch = (fine['loads'][key]['mean'] for key in ('Fz_N', 'My_Nm'))
    total = data['vertical_force_from_disks_N']
    key = 'rear_disk_downwash_mps'
    view.text = (f'{data["mass_g"]:g} g · 4 × Ø{data["diameter_mm"]:g} mm\n尾推关闭 · 无地效\n\n'
                 f'给定单桨推力：前 {thrust["front_left"]:.3f} N，后 {thrust["rear_left"]:.3f} N\n'
                 f'机架竖向气动力：{force:+.3f} N（向上为正）\n'
                 f'加上桨盘推力：{total + force:+.3f} N\n机架俯仰力矩：{pitch:+.4f} N·m\n\n'
                 f'后桨下洗：有机架 {fine["flow"][key]["mean"]:.2f} m/s')
    if mode == 'preview':
        view.notice = '单网格快速预览，用于查看下洗。要对比有无机架的气流，请选双网格复核。'
        view.text += f'\n{fine["dx_mm"]:g} mm 网格'
        if 'elapsed_s' in fine:
            view.text += f' · 流场求解耗时 {fine["elapsed_s"]:.0f} 秒'
    else:
        limits = data['screening']['with_frame']
        if mode != 'frame-only':
            bare = data['runs']['rotors_only'][-1]
            view.text += f'，无机架 {bare["flow"][key]["mean"]:.2f} m/s'
        view.text += (f'\n{frames[0]["dx_mm"]:g} / {fine["dx_mm"]:g} mm 网格：竖向力差 {limits["Fz_N"]["grid_fraction"]:.1%}，'
                      f'俯仰力矩差 {limits["My_Nm"]["grid_fraction"]:.1%}。')
        if mode == 'frame-only':
            drift = max(map(abs, limits['My_Nm']['time_window_deltas']))
            view.text += f'\n俯仰力矩前后半段最大差：{drift:.4f} N·m'
            view.notice = '只复算带机架的两档网格。'
            if not data['with_frame_within_screening_limits']:
                view.notice += '未通过带架初筛，先用来查看下洗。'
        elif not data['within_screening_limits']:
            view.notice = '未通过初筛（网格或采样窗）；流场图用来看下洗与遮挡位置。'
    if 'kernels_sha256' in data and not paired_cfd_sampling(data):
        view.notice = '旧报告用了单步取样，载荷请以重新求解的结果为准。'
    view.text += '\n推力是输入值，不计算桨叶、转速和电机功耗。'
    if balance := data.get('nominal_hover_balance'):
        view.text += (f'\n\n扣除重力的竖向余量：{balance[-1]["vertical_residual_N"]:+.3f} N；'
                      f'绕重心的俯仰力矩：{balance[-1]["pitch_residual_Nm"]:+.4f} N·m。')
    if data.get('preview') == HOVER_PREVIEW:
        view.image = view.path.with_name(HOVER_PREVIEW)
    if view.reference is not None and 'directory' in fine:
        centers = data['source'].get('lift_rotor_centers_xyz_mm')
        _, span, height = centers[0] if centers else (0., -52., 15.5)
        view.planes = (('xz', span), ('xy', height - data['diameter_mm']))
        flow_files(view, fine)


def format_topology(view, data):
    view.image = view.path.with_name('topology_density.png')
    if 'arms' in data:
        increase = max(change for arm in data['arms'] for case in arm['actual_cad_rechecks']
                       for change in case['compliance_change_fraction'])
        view.text = (f'四个升力电机臂底面：三维密度法开槽\n\n'
                     f'切槽减重 {data["material_removed_g"]:.3f} g\n两档网格下最大柔度增幅 {increase:.1%}。')
        view.assembly = child(view.path.parent, data['result_assembly'])
    elif 'material_removed_g' in data:
        view.text = (f'尾梁局部减重 {data["material_removed_g"]:.3f} g\n'
                     f'每根尾梁 {data["windows_per_rail"]} 个减重孔 · {data["density_iterations"]} 次迭代')
        view.assembly = view.path.with_name(CARRERA_FILES[1])
    else:
        mass = data['mass_before_drilling']['rounded_cad_profile']
        view.text = f'侧板减重 {mass["mass_reduction_vs_full_fraction"]:.1%}\n单片 {mass["one_plate_kg"]*1000:.2f} g'
        view.image = view.path.with_name('topology.svg')


def format_trim(view, data):
    case = data['reference_cruise']
    view.text = (f'{case["speed_m_s"]:g} m/s · 迎角 {case["alpha_deg"]:.2f}°\n'
                 f'升降舵上抬 {case["elevator_deg_trailing_edge_up"]:.2f}°\n'
                 f'尾推需求 {case["pusher_thrust_N"]:.3f} N\n\n定常配平估算。')
    check = data.get('cruise_viscous_cross_check') or {}
    if not case['mathematical_trim_found'] or check.get('supports_thin_surface_lift_handoff') is not True:
        view.notice = '此结果不能用作实际飞行的切换条件。'


def format_estimate(view, data):
    view.text = (f'{data["aircraft_mass_g"]:g} g · {data["rotor_count"]} 桨\n\n'
                 f'每桨推力：{data["hover_thrust_per_rotor_N"]:.3f} N\n'
                 f'理想诱导功率合计：{data["ideal_total_induced_power_W"]:.2f} W\n\n理想桨盘估算，不含流场。')


def read_report(kind, path, design):
    view = Report(path)
    try:
        if path.stat().st_size > 1_000_000:
            raise ValueError('报告文件过大')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('status', 'completed') != 'completed':
            raise ValueError('求解还未完成')
        view.reference = verify_source(kind, design, path.parent, data)
        {'structure': format_structure, 'impact': format_impact, 'cruise': format_cruise, 'powered_hover': format_hover,
         'trim': format_trim, 'topology': format_topology, 'hover': format_estimate}[kind](view, data)
        view.data = data
        if kind in ('cruise', 'powered_hover'):
            view.quality, view.performance = evaluate_aero(kind, data)
        for name in ('image', 'animation', 'volume', 'assembly'):
            if (candidate := getattr(view, name)) is not None and not candidate.is_file():
                setattr(view, name, None)
    except (OSError, ValueError, IndexError, KeyError, TypeError) as error:
        return Report(path, text=f'无法打开报告：{error}', error=True)
    return view
