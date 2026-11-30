"""Select unobstructed lift-disk locations and fuse their mounts into the Carrera print."""

import argparse
import itertools
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from shapely import Polygon, distance, points

from carrera_case import DESIGN, LIFT_DIAMETER_MM, LIFT_NAMES, LIFT_PLANE_Z_MM, MASS_G, lift_centers, load_print_mesh
from carrera_hover import BOUNDS_MM, HOVER_REPORT, balance
from carrera_open_frame import TAIL, WING, export_airframe, foil_xy
from carrera_topology import cut_mesh
from cruise_lbm import ray_crossings_at, save_json
from pusher import AXIS_Z, PROP_AXIAL_HALF, PROP_DIAMETER, PROP_PLANE_X


BASELINE = DESIGN.with_name('carrera_open_frame_topo')
CLEARWAKE = DESIGN.with_name('carrera_open_frame_hover_opt')
RADIUS = LIFT_DIAMETER_MM / 2
WING_GAP = 6.
MAX_REAR_SHARE = .63
MAX_ENVELOPE_MM = 300.


def choose_layout(source):
    old_cg, _, _ = balance(source, MASS_G)
    old_center_sum = lift_centers(source)[[0, 2], 0].sum()
    wing = foil_xy(WING)
    tail = foil_xy(TAIL)
    front_stations, rear_stations = np.arange(-59., 1.), np.arange(65., 108.)
    best = None
    count = 0
    for span in range(76, 113, 2):
        front_gap = distance(points(front_stations, span), wing) - RADIUS
        rear_gap = distance(points(rear_stations, span), wing) - RADIUS
        rear_tail_gap = distance(points(rear_stations, span), tail) - RADIUS
        inside_inlet_margin = front_stations >= BOUNDS_MM[0] + RADIUS + 32.
        feasible_front = inside_inlet_margin & (front_gap >= WING_GAP) & (front_gap < 15.)
        feasible_rear = (rear_gap >= WING_GAP) & (rear_gap < 15.) & (rear_tail_gap >= WING_GAP)
        for front_index, rear_index in itertools.product(np.flatnonzero(feasible_front), np.flatnonzero(feasible_rear)):
            front, rear = front_stations[front_index], rear_stations[rear_index]
            estimated_cg = old_cg[0] + 6. * (front + rear - old_center_sum) / MASS_G
            share = (estimated_cg - front) / (rear - front)
            if not 1 - MAX_REAR_SHARE <= share <= MAX_REAR_SHARE:
                continue
            gaps = [float(front_gap[front_index]), float(rear_gap[rear_index])]
            cost = sum(gaps) + .12 * (span - 76) + 12. * abs(share - .5)
            if best is None or cost < best[0]:
                best = (cost, front, rear, span, gaps, share, estimated_cg)
            count += 1
    if best is None:
        raise RuntimeError('No screened rotor layout clears the wing and satisfies the estimated thrust split.')
    cost, front, rear, span, gaps, share, estimated_cg = best
    centers = np.array([(station, side * span, LIFT_PLANE_Z_MM) for station in (front, rear) for side in (-1, 1)])
    return centers, {'feasible_layout_count': count, 'selected_cost': cost, 'selected_wing_projection_gap_mm': gaps,
                     'predicted_rear_fraction_before_cad': share, 'predicted_cg_x_mm_before_cad': estimated_cg,
                     'sort_score': 'Sum of blade-to-wing gaps + 0.12*(half-span-76) + 12*abs(rear thrust fraction-0.5).',
                     'constraints': 'Symmetric coplanar disks, 6–15 mm wing gap, at least 6 mm tail gap, at most 63% on one row in the pre-CAD mass model.'}


def shadow(mesh, centers):
    offsets = np.arange(-RADIUS + .075, RADIUS, .4)
    offset_y = offsets + .03
    within = offsets[:, None] ** 2 + offset_y[None, :] ** 2 <= RADIUS ** 2
    result = {}
    for name, (station, span, height) in zip(LIFT_NAMES, centers, strict=True):
        col, z = ray_crossings_at(mesh.vertices, mesh.faces, station + offsets, span + offset_y)
        hits = np.zeros(within.size, dtype=bool)
        hits[col[(z < height) & (z > height - 16.)]] = True
        result[name] = float((hits.reshape(within.shape) & within).sum() / within.sum())
    return result


def ground_clearance(mesh, centers, angles):
    minimum_lift, minimum_tail = np.inf, np.inf
    tail = np.array([PROP_PLANE_X, 0., AXIS_Z])
    for pitch, roll in itertools.product(angles, repeat=2):
        vertical = np.r_[np.tan(np.deg2rad([pitch, roll])), 1.]
        vertical /= np.linalg.norm(vertical)
        support = (mesh.vertices @ vertical).min()
        lift = (centers @ vertical).min() - RADIUS * np.linalg.norm(vertical[:2]) - vertical[2]
        pusher = tail @ vertical - PROP_DIAMETER / 2 * np.linalg.norm(vertical[1:]) - PROP_AXIAL_HALF * abs(vertical[0])
        minimum_lift = min(minimum_lift, lift - support)
        minimum_tail = min(minimum_tail, pusher - support)
    return [float(minimum_lift), float(minimum_tail)]


def assembled_envelope(mesh, centers):
    lift_half_extent = np.array([RADIUS, RADIUS, 1.])
    tail_half_extent = np.array([PROP_AXIAL_HALF, PROP_DIAMETER / 2, PROP_DIAMETER / 2])
    tail = np.array([PROP_PLANE_X, 0., AXIS_Z])
    lower = np.min(np.vstack((mesh.bounds[0], centers - lift_half_extent, tail - tail_half_extent)), axis=0)
    upper = np.max(np.vstack((mesh.bounds[1], centers + lift_half_extent, tail + tail_half_extent)), axis=0)
    return (upper - lower).tolist()


def draw_layout(path, variants):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new('RGB', (1120, 722), '#ecf1f6')
    draw = ImageDraw.Draw(image)
    chinese_font = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts' / 'msyh.ttc'

    def font(size):
        return ImageFont.truetype(str(chinese_font), size) if chinese_font.is_file() else ImageFont.load_default(size=size)

    def label(chinese, english):
        return chinese if chinese_font.is_file() else english

    ink, note = '#15324c', '#465c70'
    draw.text((34, 26), label('Carrera  /  四桨布局优化', 'Carrera  /  Clear-wake rotor layout'), font=font(36), fill=ink)
    draw.text((35, 80), label('俯视  |  机头朝左  |  四个直径 48 mm 的升力桨  |  PA12 一体机架',
                              'Top view  |  Nose left  |  Four 48 mm lift propellers  |  One-piece PA12'), font=font(18), fill=note)
    scale = 1.52
    for index, (mesh, centers, blocked, share) in enumerate(variants):
        base_x = 26 + 547 * index
        draw.rounded_rectangle((base_x, 126, base_x + 520, 643), radius=12, fill='#fbfdff', outline='#c1cedb')
        name = (label('优化前：桨在主翼上方', 'Original wing-top layout'),
                label('优化后：短臂伸出主翼', 'Swept arms outside the wing'))[index]
        draw.text((base_x + 22, 145), name, font=font(23), fill=ink)
        origin = np.array([base_x + 160., 394.])
        disk_pixels = []
        hubs = []
        for station, span, _ in centers:
            position = origin + scale * np.array([station, -span])
            radius = RADIUS * scale
            bounds = (*tuple(position - radius), *tuple(position + radius))
            disk_pixels.append(bounds)
            draw.ellipse(bounds, fill='#cce3f6')
            hubs.append(position)
        triangles = np.rint(mesh.triangles[..., :2] * [scale, -scale] + origin).astype(int)
        for triangle in triangles:
            draw.polygon(list(map(tuple, triangle)), fill='#586e81')
        for hub in hubs:
            radius = 7.1 * scale
            draw.ellipse((*tuple(hub - radius), *tuple(hub + radius)), fill='#263d50')
            for offset in itertools.product((-3.3, 3.3), repeat=2):
                screw = hub + np.array(offset) * scale
                draw.ellipse((*tuple(screw - 1.3), *tuple(screw + 1.3)), fill='#d0e6f6')
        for bounds in disk_pixels:
            draw.ellipse(bounds, outline='#1172ac', width=2)
        front, rear = [np.mean(list(blocked.values())[index:index + 2]) for index in (0, 2)]
        draw.text((base_x + 22, 658), label(f'盘下遮挡：前 {front:.0%} / 后 {rear:.0%}   |   后桨推力占 {share:.0%}',
                                            f'Disk shadow F {front:.0%} / R {rear:.0%}  |  Rear thrust share {share:.0%}'),
                  font=font(17), fill=ink)
    draw.text((34, 690), label('蓝色圆为桨盘。遮挡率以桨盘以下 16 mm 内的机架投影计算。',
                              'Blue circles are propeller disks. Shadow counts the frame within 16 mm below each disk.'), font=font(16), fill=note)
    image.save(path, optimize=True)


def compare_hover(baseline, candidate):
    folders = (baseline, candidate)
    validated = [load_print_mesh(folder) for folder in folders]
    reports = [json.loads((folder / 'simulation' / 'hover_powered' / HOVER_REPORT).read_text(encoding='utf-8'))
               for folder in folders]
    for (_, facts), report in zip(validated, reports, strict=True):
        if report['status'] != 'completed' or report['source']['source_stl_sha256'] != facts['source_stl_sha256']:
            raise ValueError('Each hover report must be complete and match its frame.')
    old, new = reports
    paired_keys = ('mass_g', 'diameter_mm', 'bounds_xyz_mm', 'kernels_sha256', 'tail_pusher_active', 'ground',
                   'vertical_force_from_disks_N', 'model_air_density_kg_m3', 'model_dynamic_viscosity_Pa_s', 'smagorinsky_coefficient')
    if any(old[key] != new[key] for key in paired_keys if key != 'vertical_force_from_disks_N') or not np.isclose(
            old['vertical_force_from_disks_N'], new['vertical_force_from_disks_N'], rtol=0., atol=1e-8):
        raise ValueError('Compare equal mass, total thrust, domain, rotor diameter and enclosure settings.')
    rows = []
    old_t, new_t = (report['vertical_force_from_disks_N'] for report in reports)
    for previous, optimized, old_bare, new_bare in zip(old['runs']['with_frame'], new['runs']['with_frame'],
                                                     old['runs']['rotors_only'], new['runs']['rotors_only'], strict=True):
        if any(previous['dx_mm'] != run['dx_mm'] for run in (optimized, old_bare, new_bare)):
            raise ValueError('Hover results do not use the same mesh spacings.')
        if any(abs(previous[key] - optimized[key]) > 1e-4 for key in ('warmup_s', 'average_s')):
            raise ValueError('Hover results do not average over comparable physical windows.')
        old_down, new_down = (-run['loads']['Fz_N']['mean'] for run in (previous, optimized))
        rear = 'rear_disk_downwash_mps'
        speed_ratio = lambda flow, bare: flow['flow'][rear]['mean'] / bare['flow'][rear]['mean']
        rows.append({'dx_mm': optimized['dx_mm'], 'old_frame_downforce_N': old_down, 'new_frame_downforce_N': new_down,
                     'downforce_reduction_fraction': 1 - new_down / old_down,
                     'old_net_upward_aero_force_N': old_t - old_down, 'new_net_upward_aero_force_N': new_t - new_down,
                     'old_rear_disk_velocity_fraction_of_unobstructed': speed_ratio(previous, old_bare),
                     'new_rear_disk_velocity_fraction_of_unobstructed': speed_ratio(optimized, new_bare)})
    result = {'baseline_stl_sha256': old['source']['source_stl_sha256'], 'optimized_stl_sha256': new['source']['source_stl_sha256'],
              'mass_g': new['mass_g'], 'prescribed_total_thrust_N': new_t, 'grid_pairs': rows,
              'baseline_screen_passed': old['within_screening_limits'], 'optimized_screen_passed': new['within_screening_limits'],
              'note': 'Axial disk CFD. Total prescribed thrust is matched; front/rear split follows each design’s estimated CG. '
                      'Compare trends, not motor capability or uncontrolled flight.'}
    knowledge = json.loads((candidate / 'hover_layout.json').read_text(encoding='utf-8'))
    if (knowledge['baseline_stl_sha256'], knowledge['result_stl_sha256']) != (result['baseline_stl_sha256'], result['optimized_stl_sha256']):
        raise ValueError('The layout report does not match this frame comparison.')
    variants = [(mesh, lift_centers(source), knowledge[f'{prefix}_near_disk_shadow_fraction'], knowledge[f'{prefix}_rear_thrust_fraction'])
                for (mesh, source), prefix in zip(validated, ('old', 'new'), strict=True)]
    draw_layout(candidate / 'rotor_layout.png', variants)
    save_json(candidate / 'simulation' / 'hover_powered' / 'versus_original.json', result)
    for row in rows:
        print(f'{row["dx_mm"]:g} mm: downforce {row["old_frame_downforce_N"]:.3f} → {row["new_frame_downforce_N"]:.3f} N '
              f'({row["downforce_reduction_fraction"]:.1%} lower); net upward force {row["new_net_upward_aero_force_N"]:.3f} N', flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, default=BASELINE)
    parser.add_argument('--output', type=Path, default=CLEARWAKE)
    parser.add_argument('--compare', action='store_true', help='Compare the existing matched hover reports and refresh the layout figure')
    args = parser.parse_args(argv)
    if args.compare:
        return compare_hover(args.baseline, args.output)
    if args.output.exists():
        parser.error('Use a fresh output directory.')
    old_mesh, old_source = load_print_mesh(args.baseline)
    topology = json.loads((args.baseline / 'topology_report.json').read_text(encoding='utf-8'))
    if not topology['density_converged'] or topology['result_stl_sha256'] != old_source['source_stl_sha256']:
        raise ValueError('The baseline does not match the converged tail-rail topology report.')
    centers, search = choose_layout(old_source)
    print(f'Selected fore/aft X {centers[0, 0]:g}/{centers[2, 0]:g} mm, Y ±{centers[1, 1]:g} mm, at least {min(search["selected_wing_projection_gap_mm"]):.2f} mm wing gap', flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.carrera-clearwake-', dir=args.output.parent) as folder:
        staged = Path(folder) / args.output.name
        cuts = [cut_mesh(Polygon(outline)) for outline in topology['opening_contours_xz_mm']]
        printed = export_airframe(staged, cuts, relocated_centers=centers.tolist())
        mesh, source = load_print_mesh(staged)
        old_centers = lift_centers(old_source)
        old_shadow, new_shadow = shadow(old_mesh, old_centers), shadow(mesh, centers)
        old_cg, old_thrust, _ = balance(old_source, MASS_G)
        new_cg, new_thrust, _ = balance(source, MASS_G)
        old_share = float(old_thrust[2:].sum() / old_thrust.sum())
        new_share = float(new_thrust[2:].sum() / new_thrust.sum())
        level = ground_clearance(mesh, centers, [0.])
        tilted = ground_clearance(mesh, centers, [-4., 0., 4.])
        envelope = assembled_envelope(mesh, centers)
        fully_loaded = -17. < new_cg[0] < 52. and abs(new_cg[1]) < 37.
        max_shadow = max(new_shadow.values())
        mass_delta = (mesh.volume - old_mesh.volume) * .00101
        if (not .35 <= new_share <= .65 or not fully_loaded or max_shadow > .24 or min(tilted) <= 0.
                or max(envelope) > MAX_ENVELOPE_MM or mass_delta > 5.):
            raise RuntimeError(f'Relocated geometry failed its screen: shadow {max_shadow:.1%}, rear fraction {new_share:.1%}, '
                               f'CG {new_cg}, ground clearance {tilted}, envelope {envelope}, mass delta {mass_delta:+.2f} g')
        report = {'baseline_stl_sha256': old_source['source_stl_sha256'], 'result_stl_sha256': source['source_stl_sha256'],
                  'method': search, 'mass_basis_g': MASS_G, 'old_cg_xyz_mm': old_cg.tolist(), 'new_cg_xyz_mm': new_cg.tolist(),
                  'old_rear_thrust_fraction': old_share, 'new_rear_thrust_fraction': new_share,
                  'old_disk_centers_mm': old_centers.tolist(), 'new_disk_centers_mm': centers.tolist(),
                  'old_near_disk_shadow_fraction': old_shadow, 'new_near_disk_shadow_fraction': new_shadow,
                  'shadow_slab_below_disk_mm': 16., 'shadow_sample_spacing_mm': .4, 'bare_print_mass_change_g': mass_delta,
                  'ground_clearance_lift_tail_level_mm': level, 'ground_clearance_at_0_and_plus_minus_4deg_pitch_roll_mm': tilted,
                  'assembled_envelope_including_nominal_propellers_mm': envelope,
                  'lift_tip_to_tip_gaps_x_y_mm': [float(centers[2, 0] - centers[0, 0] - LIFT_DIAMETER_MM),
                                                   float(2 * centers[1, 1] - LIFT_DIAMETER_MM)],
                  'tail_topology_unchanged_from': args.baseline.name, 'tail_opening_count_per_rail': topology['windows_per_rail']}
        save_json(staged / 'hover_layout.json', report)
        draw_layout(staged / 'rotor_layout.png', [(old_mesh, old_centers, old_shadow, old_share),
                                                  (mesh, centers, new_shadow, new_share)])
        staged.rename(args.output)
    print(f'PA12 {printed["estimated_PA12_g"]:.2f} g ({mass_delta:+.2f} g); disk shadow ≤ {max_shadow:.1%}; rear share {new_share:.1%}', flush=True)
    return report


if __name__ == '__main__':
    main()
