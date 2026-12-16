"""Run a fixed-airframe OpenCL cruise screen on a verified open Carrera PA12 print STL."""

import argparse
import hashlib
import math
from pathlib import Path

import numpy as np

from carrera_case import DESIGN, airframe_face_parts, load_print_mesh, trim_mass_properties
from cfd_walls import cloudwing_profile, grid_center_phase, surface_walls
from cruise_lbm import aero_axes, grid_spec, rasterize, save_json
from cruise_opencl import SAMPLE_PAIR_STEPS, SOURCE, OpenCL, march


MESH_MM = (3., 2.4)
CLOUDWING_MESH_MM = (3., 2.5)
CLOUDWING_PREVIEW_MESH_MM = 4.
CLOUDWING_TRANSITS = (3., 2.)
PADDING_LOW_MM = (90., 45., 45.)
PADDING_HIGH_MM = (132., 45., 55.)
MAX_CELLS = 4_000_000
LATTICE_SPEED = .10
GRID_LIMIT = .15
TIME_LIMIT = .10
FORCE_FLOOR_N = .01
MOMENT_FLOOR_NM = .0005
SCREENED = ('drag_N', 'lift_N')
COMPONENTS = ('Fx_N', 'Fy_N', 'Fz_N', 'Mx_Nm', 'My_Nm', 'Mz_Nm')
FILES = {'history': 'history.csv', 'slices': 'slices.npz', 'diagnostics': 'diagnostics.csv',
         'masks': 'masks.npz', 'summary': 'summary.json'}
COMPARISON = 'cruise_comparison.json'
PREVIEW = 'flow_preview.png'


def domain_for(bounds, spacing, phase_xz=None, crossflow_pad_scale=1.):
    lower, upper = bounds
    padding_scale = np.array([1., crossflow_pad_scale, crossflow_pad_scale])
    origin = lower - padding_scale * PADDING_LOW_MM
    top = upper + padding_scale * PADDING_HIGH_MM
    half_span = math.ceil(max(top[1], -origin[1]) / spacing - .5)
    origin[1] = -(half_span + .5) * spacing
    if phase_xz is not None:
        phase = np.asarray(phase_xz)
        origin[[0, 2]] = (np.floor(origin[[0, 2]] / spacing + .5 - phase) + phase - .5) * spacing
    shape = (math.ceil((top[0] - origin[0]) / spacing), 2 * half_span + 1,
             math.ceil((top[2] - origin[2]) / spacing))
    if math.prod(shape) > MAX_CELLS:
        raise ValueError(f'{spacing:g} mm exceeds the {MAX_CELLS:,}-cell OpenCL budget.')
    top = origin + spacing * np.asarray(shape)
    return grid_spec(np.column_stack((origin, top)).ravel(), spacing)


def make_masks(mesh, origin, spacing, shape):
    args = (mesh.vertices, mesh.faces, airframe_face_parts(mesh), None, origin, spacing, shape)
    center, _ = rasterize(*args, 'center')
    solid, parts = rasterize(*args, 'retain')
    added = solid & ~center
    if (center & ~solid).any() or int(added.sum()) > sum(part['added_thin_cells'] for part in parts):
        raise RuntimeError('The retained and center-sampled raster masks disagree.')
    part = parts[0] if len(parts) == 1 else {'per_part': parts, 'center_cells': int(center.sum()),
                                          'added_thin_cells': int(added.sum()), 'solid_cells_before_union': int(solid.sum())}
    return solid, center, added, part


def describe_masks(mesh, source, origin, spacing, solid, added, part, subcell_links=None):
    centers_z = origin[2] + (np.arange(solid.shape[2]) + .5) * spacing
    upper_cut = float(mesh.bounds[1, 2] - .29 * mesh.extents[2])
    upper = centers_z >= upper_cut
    volume = int(solid.sum()) * spacing ** 3
    method = ('Exact-center vertical parity and two-sided reflection on D3Q19 links crossing subcell material.'
              if subcell_links is not None else
              'Closed STL ray crossings paired along each part’s thinnest axis; each missed subcell interval gets its midpoint voxel.')
    return {
        **part,
        'method': method,
        'has_y_zero_cell_row': True,
        'added_thin_sha256': hashlib.sha256(added).hexdigest(),
        'retained_voxel_volume_mm3': volume,
        'retained_voxel_volume_over_stl': volume / mesh.volume,
        'original_nominal_1_mm_wing_skin_in_cells': 1. / spacing,
        'powder_port_nominal_diameter_in_cells': [diameter / spacing for diameter in source['powder_port_diameters_mm']],
        'upper_region_min_z_mm': upper_cut,
        'upper_region_solid_cells': int(solid[:, :, upper].sum()),
        'upper_region_y_zero_solid_cells': int(solid[:, solid.shape[1] // 2, upper].sum()),
        'y_mirror_mismatch_cells': int(np.count_nonzero(solid != solid[:, ::-1, :])),
    }


def component_stats(history_path, sample_count):
    history = np.genfromtxt(history_path, delimiter=',', names=True)
    if history.size != sample_count or not all(np.isfinite(history[name]).all() for name in history.dtype.names):
        raise RuntimeError('Incomplete or nonfinite force history.')
    loads = {}
    for name in COMPONENTS:
        values = history[name]
        first, second = np.array_split(values, 2)
        loads[name] = {'mean': float(values.mean()), 'rms_about_mean': float(values.std()),
                       'first_half_mean': float(first.mean()), 'second_half_mean': float(second.mean())}
    return loads


def load_change(first, second, scale, limit, name):
    moment = name.endswith('_Nm')
    relative = abs(second - first) / max(abs(scale), MOMENT_FLOOR_NM if moment else FORCE_FLOOR_N)
    return {'delta_Nm' if moment else 'delta_N': second - first, 'relative_change': relative,
            'within_limit': relative <= limit}


def compare_loads(runs, screened=SCREENED):
    loads = {}
    for name in screened:
        time_windows = []
        for run in runs:
            row = run['loads'][name]
            first, second = row['first_half_mean'], row['second_half_mean']
            time_windows.append({'dx_mm': run['dx_mm'], 'first_half_mean': first, 'second_half_mean': second,
                                 **load_change(first, second, row['mean'], TIME_LIMIT, name)})
        grid_pairs = []
        for coarse, fine in zip(runs, runs[1:]):
            before, after = coarse['loads'][name]['mean'], fine['loads'][name]['mean']
            grid_pairs.append({'coarse_dx_mm': coarse['dx_mm'], 'fine_dx_mm': fine['dx_mm'],
                               'coarse_mean': before, 'fine_mean': after,
                               **load_change(before, after, after, GRID_LIMIT, name)})
        within = all(row['within_limit'] for row in time_windows + grid_pairs) if grid_pairs else None
        loads[name] = {'time_windows': time_windows, 'grid_pairs': grid_pairs, 'within_screening_limits': within}
    return loads


def cruise_screen(runs, screened, *, cloudwing):
    loads = compare_loads(runs, screened)
    outcome = {'loads': loads, 'within_screening_limits': None}
    checks = [row['within_screening_limits'] for row in loads.values()]
    if cloudwing:
        coverage = [{'dx_mm': run['dx_mm'], 'within_limits':
                     run['warmup_x_transits'] >= CLOUDWING_TRANSITS[0] and run['average_x_transits'] >= CLOUDWING_TRANSITS[1]}
                    for run in runs]
        drag_checks = [{'dx_mm': run['dx_mm'], 'drag_N': run['loads']['drag_N']['mean'],
                        'within_limits': run['loads']['drag_N']['mean'] > 0.} for run in runs]
        outcome.update(window_coverage=coverage, physical_checks={'positive_mean_drag': drag_checks})
        checks.extend(row['within_limits'] for row in coverage + drag_checks)
    if len(runs) > 1:
        outcome['within_screening_limits'] = all(checks)
    return outcome


def draw_preview(output, runs, speed, alpha, stream, label='Carrera open-frame'):
    from PIL import Image, ImageDraw

    from cruise_compare import flow_colors, font

    shown = runs if len(runs) < 3 else (runs[0], runs[-1])
    legend_top = 107 + 274 * len(shown)
    sheet = Image.new('RGB', (1170, legend_top + 88), '#f2f6fa')
    draw = ImageDraw.Draw(sheet)
    ink, muted = '#17324d', '#4d6479'
    draw.text((34, 20), f'{label}  |  Cruise flow slices', fill=ink, font=font(34))
    draw.text((35, 66), f'{speed:g} m/s  |  {alpha:g}° angle of attack  |  Fixed airframe, no rotating propellers',
              fill=muted, font=font(19))
    for row_index, run in enumerate(shown):
        top = 103 + row_index * 274
        lift, drag = (run['loads'][name]['mean'] for name in ('lift_N', 'drag_N'))
        draw.text((35, top), f'{run["dx_mm"]:g} mm cells  |  Lift {lift:+.3f} N  |  Drag {drag:+.3f} N',
                  fill=ink, font=font(21))
        with np.load(output / run['directory'] / FILES['slices'], allow_pickle=False) as data:
            cut_x, cut_y, _ = run['sampled_slice_xyz_mm']
            panels = (('xz', 'x', f'Side slice at Y = {cut_y:.1f} mm', 36),
                      ('yz', 'y', f'Wake slice at X = {cut_x:.1f} mm', 607))
            for plane, axis, heading, left in panels:
                along, vertical = data[f'{axis}_mm'], data['z_mm']
                field = (data[f'{plane}_velocity_mean_mps'] @ stream / speed).T[::-1]
                pixels = flow_colors(np.nan_to_num(field, nan=0.))
                pixels[data[f'{plane}_solid'].T[::-1]] = (30, 35, 40)
                scale = min(522 / len(along), 180 / len(vertical))
                width, height = round(len(along) * scale), round(len(vertical) * scale)
                draw.text((left, top + 31), heading, fill=muted, font=font(16))
                sheet.paste(Image.fromarray(pixels).resize((width, height), Image.Resampling.NEAREST), (left, top + 55))
                draw.text((left, top + 61 + height),
                          f'{axis.upper()}: {along[0]:.0f} to {along[-1]:.0f} mm  |  '
                          f'Z: {vertical[0]:.0f} to {vertical[-1]:.0f} mm (up)', fill=muted, font=font(15))
    colors = flow_colors(np.linspace(.25, 1.4, 320))
    sheet.paste(Image.fromarray(np.tile(colors[None, :, :], (14, 1, 1))), (330, legend_top))
    draw.text((35, legend_top - 3), 'Streamwise speed / freestream', fill=ink, font=font(19))
    for tick in (.25, .5, 1., 1.4):
        mark = 330 + round((tick - .25) / 1.15 * 319)
        draw.text((mark, legend_top + 18), f'{tick:g}', anchor='mt', fill=muted, font=font(15))
    note = 'Single grid; flow preview only' if len(runs) == 1 else 'Grid and time screening only'
    draw.text((35, legend_top + 48), f'Blue = slower flow  |  Dark = voxelized PA12  |  {note}', fill=muted, font=font(18))
    sheet.save(output / PREVIEW)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--design', type=Path, default=DESIGN, help='folder containing the verified Carrera print STL')
    parser.add_argument('--output', type=Path, required=True, help='folder for new cruise outputs')
    parser.add_argument('--speed', type=float, default=14., help='freestream speed in m/s (default: 14)')
    parser.add_argument('--alpha', type=float, default=7., help='angle of attack in degrees (default: 7)')
    parser.add_argument('--elevator', type=float, default=0., help='elevator trailing-edge-up angle (short-nose assembly only)')
    grid = parser.add_mutually_exclusive_group()
    grid.add_argument('--mesh-mm', type=float, nargs='+', help='one or more spacings (Cloudwing R2 and later: 3 2.5; otherwise 3 2.4)')
    grid.add_argument('--preview', action='store_true', help='solve one coarse grid for flow visualization')
    parser.add_argument('--warmup', '--warmup-s', type=float, help='warmup seconds (Cloudwing: three domain transits; otherwise 0.055)')
    parser.add_argument('--average', '--average-s', type=float, help='averaging seconds (Cloudwing: two domain transits; otherwise 0.030)')
    parser.add_argument('--sample-stride', type=int, default=16, help='solver steps between adjacent-step sample pairs (default: 16)')
    parser.add_argument('--wall-model', choices=('retained', 'surface-links'), default='retained',
                        help='surface-links is an experimental thin-wall diagnostic')
    parser.add_argument('--grid-phase-xz', type=float, nargs=2, metavar=('X', 'Z'),
                        help='cell-center phase relative to model zero in cells (Cloudwing default: 0 0)')
    parser.add_argument('--crossflow-pad-scale', type=float, default=1., help='side and vertical farfield padding factor')
    args = parser.parse_args(argv)
    cloudwing = cloudwing_profile(args.design)
    default_spacings = CLOUDWING_MESH_MM if cloudwing else MESH_MM
    if args.preview:
        default_spacings = (CLOUDWING_PREVIEW_MESH_MM if cloudwing else MESH_MM[0],)
    spacings = sorted(args.mesh_mm or default_spacings, reverse=True)
    phase_xz = args.grid_phase_xz if args.grid_phase_xz is not None else ((0., 0.) if cloudwing else None)
    wall_model = args.wall_model
    durations = tuple(value for value in (args.warmup, args.average) if value is not None)
    if not all(map(math.isfinite, (args.speed, args.alpha, args.elevator, *spacings, *(phase_xz or ()), *durations))):
        parser.error('flow parameters and grid spacings must be finite')
    if args.speed <= 0 or abs(args.alpha) >= 90 or min(spacings) <= 0:
        parser.error('use positive speed and spacings and keep alpha between -90 and 90 degrees')
    if ((args.warmup is not None and args.warmup < 0) or (args.average is not None and args.average <= 0)
            or args.sample_stride < 1):
        parser.error('use nonnegative warmup and positive averaging duration and sample stride')
    if phase_xz is not None and not all(0. <= phase < 1. for phase in phase_xz):
        parser.error('cell-center phases must be in [0, 1)')
    if not 1. <= args.crossflow_pad_scale <= 2.:
        parser.error('use a side and vertical padding factor between 1 and 2')
    names = [f'cruise_{spacing:g}mm'.replace('.', 'p') for spacing in spacings]
    if len(set(names)) != len(names):
        parser.error('grid spacings must have distinct output names')
    for name in (*names, COMPARISON, PREVIEW):
        if (args.output / name).exists():
            parser.error(f'{args.output / name} exists; choose a fresh cruise output path')

    mesh, source = load_print_mesh(args.design, include_controls=True, elevator_deg=args.elevator)
    ports = source.get('powder_ports')
    source.update(design_folder=args.design.resolve().name, triangle_count=len(mesh.faces), envelope_xyz_mm=mesh.extents.tolist(),
                  powder_port_count=len(ports) if ports is not None else None,
                  powder_port_diameters_mm=sorted({float(port['diameter_mm']) for port in (ports or [])}))
    stream, lift_axis = aero_axes(math.radians(args.alpha))
    try:
        grids = [domain_for(mesh.bounds, spacing, phase_xz, args.crossflow_pad_scale) for spacing in spacings]
        transits = [shape[0] * spacing / (1000 * args.speed * stream[0])
                    for spacing, (_, shape) in zip(spacings, grids, strict=True)]
        default_warmup, default_average = (tuple(max(transits) * duration for duration in CLOUDWING_TRANSITS)
                                           if cloudwing else (.055, .030))
        warmup = default_warmup if args.warmup is None else args.warmup
        average = default_average if args.average is None else args.average
        for spacing in spacings:
            dt = spacing / 1000 * LATTICE_SPEED / args.speed
            if math.ceil(average / dt) < 3 * args.sample_stride + SAMPLE_PAIR_STEPS:
                parser.error(f'at {spacing:g} mm the averaging window must allow at least four sample pairs')
            if cloudwing and math.ceil(warmup / dt) + math.ceil(average / dt) > 16_000:
                parser.error(f'at {spacing:g} mm the run exceeds the Cloudwing budget of 16,000 steps per grid')
    except (ValueError, OverflowError) as error:
        parser.error(str(error))

    lower, upper = mesh.bounds
    cuts = (upper[0] + 40., .36 * upper[1], lower[2] + .52 * mesh.extents[2])
    assembled = 'loaded_components' in source
    if assembled:
        source['example_loaded_mass_g'], cg, _ = trim_mass_properties(source)
        moment_ref = cg.tolist()
    else:
        moment_ref = source['bare_frame_center_of_mass_mm']
    engine_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    args.output.mkdir(parents=True, exist_ok=True)
    runs = []
    screened = (*SCREENED, 'nose_up_Nm') if cloudwing else SCREENED
    label = 'Cloudwing 288' if cloudwing else 'Carrera open-frame'
    if args.preview:
        print('巡航快速预览：只计算一档粗网格。', flush=True)
    for spacing, name, (origin, shape), transit in zip(spacings, names, grids, transits, strict=True):
        subcell = None
        if wall_model == 'surface-links':
            solid, subcell, part_cells = surface_walls(mesh.vertices, mesh.faces, airframe_face_parts(mesh), origin, spacing, shape)
            center, added = solid, np.zeros_like(solid)
            part = {'center_cells': int(solid.sum()), 'added_thin_cells': 0, 'subcell_wall_links': len(subcell),
                    'subcell_links_sha256': hashlib.sha256(subcell).hexdigest(), 'center_cells_by_part': part_cells}
            wall_detail = f'{len(subcell):,} subcell links'
        else:
            solid, center, added, part = make_masks(mesh, origin, spacing, shape)
            wall_detail = f'{part["added_thin_cells"]:,} retained thin'
        thin_mask = describe_masks(mesh, source, origin, spacing, solid, added, part, subcell)
        print(f'{label} {spacing:g} mm: {shape} cells, {int(solid.sum()):,} solid '
              f'({wall_detail}), {args.speed:g} m/s, alpha {args.alpha:g} deg', flush=True)
        case = args.output / name
        with OpenCL() as device:
            run, _ = march(device, solid, origin, spacing, args.alpha, args.speed, warmup, average, case,
                           sound_speed=LATTICE_SPEED, sample_stride=args.sample_stride,
                           moment_reference_xyz_mm=moment_ref, slice_xyz_mm=cuts, subcell_links=subcell, record_volume=True)
        run['loads'].update(component_stats(case / FILES['history'], run['samples']))
        top = origin + spacing * np.asarray(shape)
        run.update(directory=name, files=FILES, source_stl_sha256=source['source_stl_sha256'], engine_sha256=engine_hash,
                   cell_count=math.prod(shape), bounds_xyz_mm=[origin.tolist(), top.tolist()], thin_mask=thin_mask,
                   wall_model=wall_model, center_phase_xyz_cells=grid_center_phase(origin, spacing),
                   mesh_clearance_low_xyz_mm=(lower - origin).tolist(), mesh_clearance_high_xyz_mm=(top - upper).tolist(),
                   domain_freestream_x_transit_s=float(transit), warmup_x_transits=float(run['warmup_s'] / transit),
                   average_x_transits=float(run['average_s'] / transit))
        link_data = {'subcell_links': subcell} if subcell is not None else {}
        np.savez_compressed(case / FILES['masks'], solid=solid, center_solid=center, added_thin=added,
                            origin_mm=origin, dx_mm=spacing, **link_data)
        save_json(case / FILES['summary'], run)
        runs.append(run)
        print(', '.join(f'{metric}: {run["loads"][metric]["mean"]:+.4f}' for metric in screened), flush=True)

    outcome = cruise_screen(runs, screened, cloudwing=cloudwing)
    passed = outcome['within_screening_limits']
    try:
        draw_preview(args.output, runs, args.speed, args.alpha, stream, label)
        preview = PREVIEW
    except (ImportError, OSError) as error:
        print(f'Flow preview unavailable: {error}', flush=True)
        preview = None
    report = {
        'status': 'completed', 'case': ('Cloudwing 288 PA12 printed assembly' if cloudwing else
                                        'short-nose Carrera printed assembly' if assembled else 'open Carrera PA12 fixed printed airframe'),
        'source': source,
        'mesh_mm': spacings, 'speed_m_s': args.speed, 'alpha_deg': args.alpha,
        'wall_model': wall_model, 'crossflow_pad_scale': args.crossflow_pad_scale,
        'elevator_deg_trailing_edge_up': args.elevator,
        'axes': {'model': 'X aft, Y span, Z up', 'freestream_unit_xyz': stream.tolist(),
                 'lift_unit_xyz': lift_axis.tolist(), 'drag': 'positive along freestream', 'nose_up': '+My',
                 'positive_alpha': 'nose up; incoming flow has a positive model Z component'},
        'moment_reference': {'type': 'example loaded CG' if assembled else 'bare printed frame center of mass', 'xyz_mm': moment_ref},
        'runs': runs, 'preview': preview, 'sample_width_steps': SAMPLE_PAIR_STEPS, **outcome,
        'screening_limits': {'grid_relative_change': GRID_LIMIT, 'half_window_relative_change': TIME_LIMIT,
                             'force_denominator_floor_N': FORCE_FLOOR_N,
                             'rule': 'Absolute delta divided by fine-grid mean magnitude or the run mean magnitude '
                                     'for time halves, with a dimensional denominator floor. Time checked on each grid.'},
        'limitations': [
            'Fixed print geometry only: no rotating propellers, motor bodies, installed equipment or full-aircraft trim.',
            'Halfway bounce-back at lattice links. Wall positions, thin skins, powder ports and internal channels are '
            'under-resolved; nominal port diameters do not prove lattice flow-through.',
            'Grid and time-window comparisons are screening, not uncertainty bounds or a convergence proof. '
            'Farfield placement sensitivity, boundary-layer resolution and transition are not validated.',
        ],
    }
    if args.preview:
        report['solve_mode'] = 'preview'
        report['limitations'].append('Single coarse grid for visual inspection; no grid sensitivity check or flight handoff.')
    if cloudwing:
        report['screening_limits'].update(moment_denominator_floor_Nm=MOMENT_FLOOR_NM,
                                          minimum_warmup_x_transits=CLOUDWING_TRANSITS[0],
                                          minimum_average_x_transits=CLOUDWING_TRANSITS[1])
    save_json(args.output / COMPARISON, report)
    result = {True: 'within screening limits', False: 'outside screening limits', None: 'one grid; no grid comparison'}[passed]
    print(f'Cruise loads: {result}. {args.output / COMPARISON}', flush=True)
    return report


if __name__ == '__main__':
    main()
