"""Worker entry point for the GenForm VTOL analysis panel."""

import argparse
import json
import math
from pathlib import Path
import sys


MODEL_ROOT = Path(__file__).resolve().parents[2] / 'models' / 'vtol_fixed_wing' / 'integrated_wing'
CARRERA_DESIGN = MODEL_ROOT / 'carrera_open_frame'
LEGACY_DESIGN = MODEL_ROOT / 'tail_pusher_landing'
CARRERA_FILES = ('carrera_open_frame_pa12.stl', 'carrera_open_frame.gasm', 'print_check.json')
TRIM_FILES = ('frame_pa12.stl', 'carrera_short_nose_trim.gasm', 'control_check.json')
SMOOTH_WING_ASSEMBLY = 'carrera_smooth_wing.gasm'
LOW_WING_ASSEMBLY = 'carrera_low_wing.gasm'
CLOUDWING_ASSEMBLY = 'cloudwing_288.gasm'
CLOUDWING_REFINED_ASSEMBLY = 'cloudwing_288_r2.gasm'
CLOUDWING_OPTIMIZED_ASSEMBLY = 'cloudwing_288_r3.gasm'
CLOUDWING_REINFORCED_ASSEMBLY = 'cloudwing_288_r4.gasm'
CLOUDWING_WIDE_STANCE_ASSEMBLY = 'cloudwing_288_r5.gasm'
CLOUDWING_ASSEMBLIES = (CLOUDWING_WIDE_STANCE_ASSEMBLY, CLOUDWING_REINFORCED_ASSEMBLY, CLOUDWING_OPTIMIZED_ASSEMBLY,
                       CLOUDWING_REFINED_ASSEMBLY, CLOUDWING_ASSEMBLY)
CONTROL_PARTS = ('frame', 'aileron_left', 'aileron_right', 'elevator_left', 'elevator_right', 'rudder')
LEGACY_FRAME = ('tail_pusher_frame.step', 'tail_pusher_frame.stl')
LEGACY_CRUISE = ('tail_pusher_frame.stl', 'tail_pusher_fast.gasm', 'pusher_verification.json', 'bonded_tail.gform')
KINDS = ('hover', 'powered_hover', 'cruise', 'structure', 'impact', 'topology', 'trim')
HOVER_REPORT = 'hover_comparison.json'
HOVER_PREVIEW = 'hover_flow.png'
TRIM_REPORT = 'trim_and_transfer.json'
AERO_RECHECK_DIR = 'simulation/aero_recheck/paired'


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def paired_cfd_sampling(data):
    return data.get('sample_width_steps') == 2


def trim_anchor(*paths):
    for path in paths:
        if path.is_file():
            data = read(path)
            if data.get('solve_mode') != 'preview' and paired_cfd_sampling(data):
                return path
            print(f'跳过 {path.parent.name}：配平需要复核报告和相邻两步取样。', flush=True)
    return None


def trim_files(source):
    if source is not None:
        for assembly in (*CLOUDWING_ASSEMBLIES, LOW_WING_ASSEMBLY, SMOOTH_WING_ASSEMBLY):
            if (source / assembly).is_file():
                return TRIM_FILES[0], assembly, TRIM_FILES[2]
    return TRIM_FILES


def short_nose_source(source):
    return source is not None and (source / trim_files(source)[1]).is_file()


def cloudwing_source(source):
    return source is not None and trim_files(source)[1] in CLOUDWING_ASSEMBLIES


def trim_input_names(source=None):
    return (*trim_files(source), *(f'{part}_pa12.stl' for part in CONTROL_PARTS[1:]))


def model_family(source):
    if source is not None:
        if short_nose_source(source):
            return 'carrera'
        if any((source / name).is_file() for name in CARRERA_FILES[:2]):
            return 'carrera'
        if any((source / name).is_file() for name in (*LEGACY_FRAME, *LEGACY_CRUISE)):
            return 'legacy'
    return ''


def supports_cfd_preview(kind, family):
    return family == 'carrera' and kind in ('cruise', 'powered_hover')


def validate_cfd_preview(kind, family):
    if not supports_cfd_preview(kind, family):
        raise ValueError('快速预览适用于云翼及 Carrera 算例的巡航 CFD 和四桨悬停。')


def validate_source(kind, source, family=None):
    if kind not in KINDS:
        raise ValueError('请选择仿真类型。')
    family = model_family(source) if family is None else family
    if kind == 'hover':
        return family
    if source is None:
        raise ValueError('请先选择模型文件所在的算例目录。')
    if not source.is_dir():
        raise ValueError(f'找不到模型目录：{source}。请选择模型文件所在的目录。')
    if kind == 'trim' and not short_nose_source(source):
        raise ValueError('过渡配平需要带五个舵面的短机头配平版。')
    if kind == 'powered_hover' and family != 'carrera':
        raise ValueError('四桨悬停使用 Carrera 开架算例，请选择包含 ' + '、'.join(CARRERA_FILES) + ' 的目录。')
    legacy = LEGACY_CRUISE if kind == 'cruise' else LEGACY_FRAME
    if not family:
        raise ValueError(f'所选目录缺少模板文件。请选择包含 {"、".join(CARRERA_FILES)} 的 Carrera 算例，'
                         f'或包含 {"、".join(legacy)} 的尾推起落架算例。')
    if short_nose_source(source):
        required = trim_input_names(source)
        if not cloudwing_source(source) and kind not in ('cruise', 'powered_hover', 'trim'):
            raise ValueError('短机头配平版可运行巡航、四桨悬停和过渡配平。这版的落地和拓扑工况要另设。')
        if kind == 'topology' and trim_files(source)[1] != CLOUDWING_REFINED_ASSEMBLY:
            raise ValueError(f'云翼拓扑从圆顺轻量版开始，请选择包含 {CLOUDWING_REFINED_ASSEMBLY} 的目录。')
    else:
        required = CARRERA_FILES if family == 'carrera' else legacy
    missing = [name for name in required if not (source / name).is_file()]
    if missing:
        raise ValueError('所选目录缺少模板文件：' + '、'.join(missing) + '。请选择完整的算例目录。')
    if kind == 'topology' and not cloudwing_source(source):
        if family == 'carrera':
            hint = f'请选择原始 Carrera 模型目录：{CARRERA_DESIGN}'
            if (source / 'topology_report.json').is_file():
                raise ValueError(f'当前 Carrera 模型已经优化。{hint}')
            try:
                baseline = read(CARRERA_DESIGN / 'print_check.json')['stl_sha256']
                selected = read(source / 'print_check.json')['stl_sha256']
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise ValueError(f'无法核对 Carrera 的 print_check.json。{hint}') from error
            if not isinstance(baseline, str) or len(baseline) != 64 or selected != baseline:
                raise ValueError(f'所选 Carrera 模型不是原始版本。{hint}')
        elif source.resolve() != LEGACY_DESIGN.resolve():
            raise ValueError(f'侧板拓扑使用原来的尾推起落架算例，请选择：{LEGACY_DESIGN}')
    return family


def default_mass(family, source=None):
    if short_nose_source(source):
        try:
            mass = float(read(source / TRIM_FILES[2])['balance_screen']['example_mass_g'])
            if math.isfinite(mass) and 80. <= mass <= 200.:
                return round(mass, 6)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return 125 if family == 'carrera' else 100


def hover(args):
    mass = args.mass_g / 1000
    force = mass * 9.80665 / args.rotors
    radius = args.diameter_mm / 2000
    induced = math.sqrt(force / (2 * 1.225 * math.pi * radius ** 2))
    report = {'type': 'ideal_isolated_actuator_disk', 'aircraft_mass_g': args.mass_g, 'rotor_count': args.rotors,
              'rotor_diameter_mm': args.diameter_mm, 'hover_thrust_per_rotor_N': force,
              'ideal_total_induced_power_W': args.rotors * force * induced, 'rotating_flow_CFD': False}
    write(args.output / 'hover_ideal_estimate.json', report)
    print(f'理想悬停：每桨 {force:.3f} N，合计诱导功率 {report["ideal_total_induced_power_W"]:.2f} W。'
          '未计算桨叶效率、机体干扰或旋翼流场。', flush=True)


def cruise(args):
    import landing_aero

    landing_aero.main(['--output', str(args.output), '--design', str(args.design),
                       '--speed', str(args.speed), '--alpha', str(args.alpha), '--no-hover'])
    rows = [read(args.output / directory / 'summary.json') for directory in ('cruise_3mm', 'cruise_2p4mm')]
    loads = {}
    for name in ('drag_N', 'lift_N', 'nose_up_Nm'):
        coarse, fine = [row['loads'][name] for row in rows]
        floor = 1e-4 if name.endswith('Nm') else .01
        grid = abs(coarse['mean'] - fine['mean']) / max(abs(fine['mean']), floor)
        time = abs(fine['first_half_mean'] - fine['second_half_mean']) / max(abs(fine['mean']), floor)
        loads[name] = {'coarse_mean': coarse['mean'], 'fine_mean': fine['mean'], 'grid_relative_change': grid,
                       'fine_window_relative_change': time, 'within_screening_limits': grid <= .15 and time <= .10}
    passed = all(value['within_screening_limits'] for value in loads.values())
    write(args.output / 'cruise_comparison.json', {'mesh_mm': [3, 2.4], 'within_screening_limits': passed, 'loads': loads})
    print('两档网格与时间窗口对比：' + ('通过初筛。' if passed else '差异超出初筛阈值，不能当成收敛结果。'), flush=True)


def structure(args):
    import landing_fea

    landing_fea.main(['--output', str(args.output), '--step', str(args.design / 'tail_pusher_frame.step'),
                      '--mass-g', str(args.mass_g), '--pusher-load-n', str(-args.thrust_n), str(args.side_n), '0'])


def impact(args):
    import landing_drop

    landing_drop.main(['--output', str(args.output), '--step', str(args.design / 'tail_pusher_frame.step'),
                       '--mass-g', str(args.mass_g), '--drop-mm', str(args.drop_mm),
                       '--duration-ms', str(args.duration_ms), '--impact-only'])


def topology(args):
    import topology as solver

    solver.main(args.output)


def carrera(args):
    cli = ['--design', str(args.design), '--output', str(args.output)]
    if args.preview:
        cli += ['--preview']
    if args.kind in ('structure', 'impact'):
        import carrera_landing

        cli += ['--mass-g', str(args.mass_g)]
        if args.kind == 'structure':
            cli += ['--static-only']
        else:
            cli += ['--drop-mm', str(args.drop_mm), '--duration-ms', str(args.duration_ms), '--impact-only']
        carrera_landing.main(cli)
    elif args.kind == 'cruise':
        import carrera_cruise

        cli += ['--speed', str(args.speed), '--alpha', str(args.alpha)]
        if args.elevator is not None:
            cli += ['--elevator', str(args.elevator)]
        carrera_cruise.main(cli)
    elif args.kind == 'powered_hover':
        import carrera_hover

        carrera_hover.main(cli + ['--mass-g', str(args.mass_g)])
    elif args.kind == 'trim':
        import carrera_trim

        simulation = args.design / 'simulation'
        recheck = args.design / AERO_RECHECK_DIR
        cli = ['--design', str(args.design), '--output', str(args.output / TRIM_REPORT), '--speed', str(args.speed)]
        hover = trim_anchor(recheck / 'hover_powered' / HOVER_REPORT, simulation / 'hover_powered' / HOVER_REPORT)
        cruise = trim_anchor(recheck / 'cruise_farfield' / 'cruise_comparison.json', simulation / 'cruise' / 'cruise_comparison.json')
        if hover:
            cli += ['--hover-report', str(hover)]
        if cruise:
            cli += ['--cruise-report', str(cruise)]
            if cruise.parent == simulation / 'cruise':
                if refined := trim_anchor(simulation / 'cruise_refined' / 'cruise_comparison.json'):
                    cli += ['--refined-cruise-report', str(refined)]
        carrera_trim.main(cli)
    elif cloudwing_source(args.design):
        import cloudwing_288

        cloudwing_288.main(['--optimize', '--baseline', str(args.design), '--output', str(args.output)])
    else:
        import carrera_topology

        carrera_topology.main(cli)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=KINDS)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--design', type=Path)
    parser.add_argument('--mass-g', type=float)
    parser.add_argument('--rotors', type=int, default=4)
    parser.add_argument('--diameter-mm', type=float, default=48.)
    parser.add_argument('--speed', type=float, default=14.)
    parser.add_argument('--alpha', type=float, default=7.)
    parser.add_argument('--elevator', type=float)
    parser.add_argument('--preview', action='store_true', help='single-grid cruise or powered-hover CFD preview')
    parser.add_argument('--thrust-n', type=float, default=.50)
    parser.add_argument('--side-n', type=float, default=.15)
    parser.add_argument('--drop-mm', type=float, default=20.)
    parser.add_argument('--duration-ms', type=float, default=6.)
    args = parser.parse_args(argv)
    try:
        family = validate_source(args.kind, args.design)
        if args.preview:
            validate_cfd_preview(args.kind, family)
        if args.mass_g is None:
            args.mass_g = float(default_mass(family, args.design))
        if family == 'carrera' and args.kind == 'topology' and args.output.exists():
            if not args.output.is_dir() or any(args.output.iterdir()):
                raise ValueError('请为 Carrera 拓扑优化选择新的空结果目录。')
        args.output.mkdir(parents=True, exist_ok=True)
        if family == 'carrera' and args.kind != 'hover':
            carrera(args)
        else:
            {'hover': hover, 'cruise': cruise, 'structure': structure, 'impact': impact, 'topology': topology}[args.kind](args)
    except (ImportError, RuntimeError, ValueError, OSError) as error:
        print(f'求解失败：{error}', file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
