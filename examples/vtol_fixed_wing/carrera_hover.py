"""Powered hover screening on a verified Carrera print mesh with four axial actuator disks."""

import argparse
import hashlib
import math
from pathlib import Path
import time

import numpy as np

from analysis_job import HOVER_PREVIEW, HOVER_REPORT
from carrera_case import (DESIGN, LIFT_DIAMETER_MM, LIFT_NAMES, LIFT_PLANE_Z_MM, LIFT_SEAT_Z_MM,
                          MASS_G, airframe_face_parts, lift_centers, load_print_mesh, trim_mass_properties)
from cfd_walls import cloudwing_profile, grid_center_phase, surface_walls
from cruise_lbm import grid_spec, rasterize, save_json, units
from cruise_opencl import DIRECTIONS, FLOAT, INT, SAMPLE_PAIR_STEPS, SOURCE, MeanFlowVolume, OpenCL, pair_is_due, prepare_walls


DEFAULT_DESIGN = DESIGN.with_name('carrera_open_frame_topo')
KERNEL = Path(__file__).with_name('hover_opencl.cl')
BOUNDS_MM = (-116., 220., -192., 192., -144.5, 95.5)
GRIDS_MM = (4., 3.2)
CLOUDWING_GRIDS_MM = (4.8, 4.)
DIAMETER_MM = LIFT_DIAMETER_MM
RADIUS_MM = DIAMETER_MM / 2
AREA_M2 = math.pi * (RADIUS_MM / 1000) ** 2
LABELS = LIFT_NAMES
WAKE_Z_MM = LIFT_PLANE_Z_MM - DIAMETER_MM
WARMUP_S, AVERAGE_S, RAMP_S = .078, .048, .012
CLOUDWING_WARMUP_S, CLOUDWING_AVERAGE_S = .100, .060
DENSITY, MU, SMAG = 1.225, 1.81e-5, .16
LOADS = ('Fx_N', 'Fy_N', 'Fz_N', 'Mx_Nm', 'My_Nm', 'Mz_Nm')
GRID_TOL, WINDOW_TOL, MACH_TOL = .15, .10, .30
SCREEN = {'Fz_N': .01, 'My_Nm': .0005, 'disk_power_W': .25, 'rear_disk_downwash_mps': .25}


def balance(source, mass_g):
    if not math.isfinite(mass_g) or not 0. < mass_g <= 200.:
        raise ValueError('此悬停算例要求正的起飞质量，且不超过 200 g。')
    centers = lift_centers(source)
    if 'loaded_components' in source:
        _, cg, components = trim_mass_properties(source, mass_g)
        masses = {row['name']: {'mass_g': row['mass_g'], 'xyz_mm': row['center_mm']} for row in components}
    else:
        frame_g = source['stl_volume_mm3'] * .00101
        equipment_g = mass_g - frame_g - 18.
        if equipment_g <= 0:
            raise ValueError(f'此悬停算例的总质量需大于机架加电机的 {frame_g + 18:.2f} g。')
        lift_seats = centers.copy()
        lift_seats[:, 2] = LIFT_SEAT_Z_MM
        points = [source['bare_frame_center_of_mass_mm'], *lift_seats, [166., 0., 12.6],
                  [-11., 0., -2.48], [35., 0., -2.48]]
        weights = [frame_g, 3., 3., 3., 3., 6., equipment_g / 2, equipment_g / 2]
        cg = np.average(points, axis=0, weights=weights)
        masses = dict(zip(('printed_frame', *LABELS, 'tail_motor', 'front_tray', 'rear_tray'),
                          ({'mass_g': mass, 'xyz_mm': list(point)} for mass, point in zip(weights, points, strict=True)),
                          strict=True))
    rear_share = (cg[0] - centers[0, 0]) / (centers[2, 0] - centers[0, 0])
    right_share = (cg[1] - centers[0, 1]) / (centers[1, 1] - centers[0, 1])
    if not (0 < rear_share < 1 and 0 < right_share < 1):
        raise ValueError('Estimated center of mass is outside the four-disk footprint.')
    thrust = (.001 * mass_g * 9.80665
              * np.outer([1 - rear_share, rear_share], [1 - right_share, right_share]).ravel())
    return cg, thrust, masses


def disk_weights(axes, spacing, center):
    sub = (np.arange(8) / 8 - .4375) * spacing
    x_mm, y_mm, z_mm = axes
    x2 = (x_mm[:, None] + sub - center[0]) ** 2
    y2 = (y_mm[:, None] + sub - center[1]) ** 2
    footprint = (x2[:, :, None, None] + y2[None, None, :, :] < RADIUS_MM ** 2).mean(axis=(1, 3))
    layers = np.maximum(1. - np.abs(z_mm - center[2]) / spacing, 0.)
    return footprint[:, :, None] * layers


def make_force_fields(axes, spacing, solid, thrust, centers):
    field = np.zeros(solid.shape)
    disks = []
    for name, center, load in zip(LABELS, centers, thrust, strict=True):
        weights = disk_weights(axes, spacing, center)
        if (solid & (weights > 0)).any() or np.any((field != 0) & (weights > 0)):
            raise ValueError(f'{name}: on the {spacing:g} mm grid the disk source overlaps a wall or another disk.')
        cells = np.flatnonzero(weights).astype(np.int32)
        values = weights.ravel()[cells]
        if not len(cells) or not np.isclose(values.sum() * spacing ** 2, math.pi * RADIUS_MM ** 2, rtol=.01):
            raise ValueError(f'{name}: disk quadrature does not cover the full circular area.')
        values /= values.sum()
        field.ravel()[cells] = -load * values
        xyz = [np.average(axis[indices], weights=values) for axis, indices in
               zip(axes, np.unravel_index(cells, solid.shape), strict=True)]
        disks.append((cells, values, {'name': name, 'center_xyz_mm': center.tolist(), 'thrust_N': float(load),
                                       'source_centroid_xyz_mm': xyz, 'source_cells': int(len(cells))}))
    return field, disks


def cut_at(grid, coord, axis, position):
    upper = np.searchsorted(coord, position, side='right')
    if not 0 < upper < len(coord):
        raise ValueError('Requested cut is outside the volume.')
    fraction = (position - coord[upper - 1]) / (coord[upper] - coord[upper - 1])
    return np.moveaxis(np.take(grid, [upper - 1, upper], axis=axis), axis, 0), fraction


def mean_stats(first, second, counts):
    return {'mean': float(np.average([first, second], weights=counts)),
            'first_half_mean': float(first), 'second_half_mean': float(second)}


def march(gpu, solid, spacing, axes, cg, thrust, field, disks, output, *, warmup_s=WARMUP_S, average_s=AVERAGE_S,
          subcell_links=None, record_volume=False):
    start = time.perf_counter()
    count, shape = solid.size, solid.shape
    dx = .001 * spacing
    isolated = np.sqrt(thrust / (2 * DENSITY * AREA_M2))
    dt, force_scale, moment_scale = units(dx, 2 * isolated.max(), .122, DENSITY)
    tau0 = .5 + 3 * (MU / DENSITY) * dt / dx ** 2
    cells = np.arange(count, dtype=np.int32).reshape(shape)
    centers = np.array([disk['center_xyz_mm'] for _, _, disk in disks])
    sections = {'xy': cut_at(cells, axes[2], 2, WAKE_Z_MM), 'xz': cut_at(cells, axes[1], 1, centers[0, 1])}
    points = np.concatenate([*(plane.ravel() for plane, _ in sections.values()), *(disk[0] for disk in disks)])
    sizes = [*(plane.size for plane, _ in sections.values()), *(len(disk[0]) for disk in disks)]
    warmup, half = math.ceil(warmup_s / dt), math.ceil(average_s / (2 * dt))
    total = warmup + 2 * half
    stride = max(1, round(.00095 / dt))
    mask, links, delta = prepare_walls(solid, subcell_links)
    lever = np.array(np.unravel_index(links[:, 0], shape)).T + .5 + .5 * DIRECTIONS[links[:, 1]]
    lever += (np.array([axis[0] for axis in axes]) - .5 * spacing - cg) / spacing
    front, back = (gpu.buffer(count * 19 * 4) for _ in range(2))
    mask_buffer, delta_buffer = gpu.buffer(mask), gpu.buffer(delta)
    source = np.asarray(field / force_scale, dtype=np.float32)
    if not np.isclose(-source.sum(dtype=np.float64) * force_scale, thrust.sum(), rtol=1e-7):
        raise RuntimeError('Disk source strength does not sum to the prescribed thrust.')
    source_buffer = gpu.buffer(source)
    launch_force = len(links) > 0
    if launch_force:
        links_buffer = gpu.buffer(links)
        impulses = np.empty((len(links), 4), dtype=np.float32)
        force_buffer = gpu.buffer(impulses.nbytes)
    errors = np.zeros(1, dtype=np.int32)
    guard_buffer = gpu.buffer(errors)
    sums = np.zeros((len(points), 4), dtype=np.float32)
    sums_buffers = [gpu.buffer(sums) for _ in range(2)]
    point_buffer = gpu.buffer(points)
    volume = MeanFlowVolume(gpu, solid, axes) if record_volume and subcell_links is None else None
    checks = np.zeros(((count + 255) // 256, 4), dtype=np.float32)
    checks_buffer = gpu.buffer(checks.nbytes)
    initialize, advance, link_forces, sample, diagnose = [gpu.kernel(name) for name in
        ('initialize', 'advance_hover', 'link_forces', 'sample_hover', 'diagnostics')]
    dimensions = tuple(INT(size) for size in shape)
    relaxation = FLOAT(tau0), FLOAT(18 * SMAG ** 2), guard_buffer
    gpu.launch(initialize, count, front, INT(count), FLOAT(0), FLOAT(0))
    rows, diagnostics = [], []
    samples = [0, 0]
    for step in range(1, total + 1):
        fraction = min(step * dt / RAMP_S, 1.)
        ramp = FLOAT(fraction ** 2 * (3 - 2 * fraction))
        gpu.launch(advance, count, front, back, mask_buffer, delta_buffer, source_buffer, *dimensions, ramp, *relaxation)
        front, back = back, front
        if step > warmup:
            window, offset = divmod(step - warmup - 1, half)
            if pair_is_due(offset + 1, stride):
                gpu.launch(sample, len(points), front, back, point_buffer, mask_buffer, source_buffer, sums_buffers[window],
                           INT(count), INT(len(points)))
                if volume is not None:
                    volume.collect(gpu, sample, front, back, mask_buffer, source_buffer)
                net, moment = np.zeros(3), np.zeros(3)
                if launch_force:
                    gpu.launch(link_forces, len(links), front, back, links_buffer, force_buffer, INT(count), INT(len(links)))
                    change = gpu.read(force_buffer, impulses)[:, :3]
                    net = change.sum(axis=0, dtype=np.float64) * force_scale
                    moment = np.cross(lever, change).sum(axis=0) * moment_scale
                rows.append([step, (step - .5) * dt, window + 1, *net, *moment])
                samples[window] += 1
        if step in (1, warmup, total) or step % 768 == 0:
            gpu.launch(diagnose, len(checks), front, mask_buffer, checks_buffer, INT(count))
            gpu.read(checks_buffer, checks)
            low, high, mach = float(checks[:, 0].min()), float(checks[:, 1].max()), math.sqrt(3 * checks[:, 2].max())
            elapsed = time.perf_counter() - start
            diagnostics.append([step, step * dt, low, high, mach, elapsed])
            if gpu.read(guard_buffer, errors)[0] or not (.65 < low <= high < 1.35 and mach < .35 * math.sqrt(3)):
                raise RuntimeError(f'Hover LBM stability guard at step {step}.')
            if elapsed > 600.:
                raise RuntimeError('单个悬停工况已运行 10 分钟，求解停止。')
            print(f'  {step}/{total} | {step * dt * 1000:.0f} ms | Ma {mach:.3f} | {step * count / elapsed / 1e6:.0f} MLUPS', flush=True)
    rows = np.asarray(rows)
    if min(samples) < 4 or not np.isfinite(rows).all():
        raise RuntimeError('Incomplete or nonfinite hover loads.')
    loads = {name: mean_stats(rows[:samples[0], column].mean(), rows[samples[0]:, column].mean(), samples)
             for column, name in enumerate(LOADS, 3)}
    velocities = []
    for buffer, size in zip(sums_buffers, samples, strict=True):
        velocity = gpu.read(buffer, sums)[:, :3] * (dx / (size * dt))
        if not np.isfinite(velocity).all():
            raise RuntimeError('Nonfinite hover velocity sample.')
        velocities.append(np.split(velocity, np.cumsum(sizes)[:-1]))
    disk_speeds = np.array([[-np.dot(weights, values[:, 2]) for (_, weights, _), values in
                             zip(disks, window[len(sections):], strict=True)] for window in velocities])
    flow = dict(zip(('x_mm', 'y_mm', 'z_mm'), axes, strict=True))
    wake_halves = None
    for index, (name, (plane, fraction)) in enumerate(sections.items()):
        obstacle = solid.ravel()[plane].any(axis=0)
        weights = (1 - fraction, fraction)
        halves = [np.average(window[index].reshape((*plane.shape, 3)), axis=0, weights=weights)
                  for window in velocities]
        mean = np.average(halves, axis=0, weights=samples)
        mean[obstacle] = np.nan
        flow.update({f'{name}_velocity_mean_mps': mean, f'{name}_solid': obstacle})
        if name == 'xy':
            wake_halves = [-values[..., 2] for values in halves]
    metrics = {'disk_power_W': mean_stats(*(disk_speeds @ thrust), samples),
               'rear_disk_downwash_mps': mean_stats(*disk_speeds[:, 2:].mean(axis=1), samples)}
    for index, (_, _, disk) in enumerate(disks):
        metrics[f'{disk["name"]}_disk_downwash_mps'] = mean_stats(*disk_speeds[:, index], samples)
    x_mm, y_mm, _ = axes
    probes = [(label, *(center[:2]), RADIUS_MM) for label, center in zip(LABELS, centers, strict=True)]
    probes += [(f'gap_{side}', centers[:, 0].mean(), span, 8.) for side, span in
               zip(('left', 'right'), centers[:2, 1], strict=True)]
    for label, x_pos, y_pos, radius in probes:
        patch = (x_mm[:, None] - x_pos) ** 2 + (y_mm - y_pos) ** 2 <= radius ** 2
        metrics[f'{label}_wake_downwash_mps'] = mean_stats(*(values[patch].mean() for values in wake_halves), samples)
    output.mkdir()
    np.savez_compressed(output / 'slices.npz', **flow)
    np.savetxt(output / 'loads.csv', rows, fmt='%.9g', delimiter=',', comments='', header='step,time_s,window,' + ','.join(LOADS))
    np.savetxt(output / 'diagnostics.csv', diagnostics, fmt='%.9g', delimiter=',', comments='',
               header='step,time_s,rho_min_lb,rho_max_lb,mach_max,elapsed_s')
    stats = {'directory': output.name, 'dx_mm': spacing, 'shape_xyz': shape, 'solid_cells': int(solid.sum()),
             'subcell_wall_links': 0 if subcell_links is None else len(subcell_links),
             'device': gpu.name, 'dt_s': dt, 'sample_counts': samples, 'warmup_s': warmup * dt,
             'sample_width_steps': SAMPLE_PAIR_STEPS, 'sample_stride': stride,
             'average_s': 2 * half * dt, 'maximum_diagnostic_mach': max(row[4] for row in diagnostics),
             'rho_ratio_range': [min(row[2] for row in diagnostics), max(row[3] for row in diagnostics)],
             'loads': loads, 'flow': metrics, 'elapsed_s': time.perf_counter() - start}
    if volume is not None:
        stats['velocity_volume'] = volume.save(gpu, output, dx / dt)
    save_json(output / 'summary.json', stats)
    return stats


def checks_for(first, second, limits):
    output = {}
    for key, floor in limits.items():
        coarse = (first['loads'] | first['flow'])[key]
        fine = (second['loads'] | second['flow'])[key]
        grid_delta = fine['mean'] - coarse['mean']
        time_delta = [run['second_half_mean'] - run['first_half_mean'] for run in (coarse, fine)]
        grid_fraction = abs(grid_delta) / max(abs(fine['mean']), floor)
        time_fractions = [abs(delta) / max(abs(run['mean']), floor)
                          for delta, run in zip(time_delta, (coarse, fine), strict=True)]
        output[key] = {'grid_delta': grid_delta, 'grid_fraction': grid_fraction, 'time_window_deltas': time_delta,
                       'time_window_fractions': time_fractions,
                       'within_limits': grid_fraction <= GRID_TOL and max(time_fractions) <= WINDOW_TOL}
    return output


def draw_preview(output, frame, bare, thrust, centers, *, frame_only=False):
    from PIL import Image, ImageDraw, ImageFont

    single = bare is None
    sheet = Image.new('RGB', (600 if single else 1170, 930), '#eef3f8')
    draw = ImageDraw.Draw(sheet)
    font_path = Path('C:/Windows/Fonts/segoeui.ttf')

    def font(size):
        return ImageFont.truetype(str(font_path), size) if font_path.is_file() else ImageFont.load_default(size=size)

    ink, muted = '#172f46', '#456078'
    draw.text((30, 22), 'Powered hover' if single else 'Carrera  /  Powered hover', font=font(37), fill=ink)
    subtitle = f'4 x 48 mm | Tail off | {frame["dx_mm"]:g} mm grid'
    if single:
        subtitle += ' | Installed-frame check' if frame_only else ' | Single-grid preview'
    else:
        subtitle += f' | Front {thrust[0]:.3f} N, rear {thrust[2]:.3f} N per disk'
    draw.text((32, 74), subtitle, font=font(19), fill=muted)
    palette = np.array([(23, 35, 72), (30, 108, 157), (49, 177, 187), (246, 211, 111), (225, 94, 54)])
    scale = np.linspace(0, 25, len(palette))

    def colors(values):
        return np.uint8(np.stack([np.interp(values, scale, palette[:, channel]) for channel in range(3)], axis=-1))

    runs = [('Four rotors + printed frame', frame)]
    if not single:
        runs.insert(0, ('Four rotors alone', bare))
    for column, (title, run) in enumerate(runs):
        left = 46 + 568 * column
        draw.text((left, 119), title, font=font(24), fill=ink)
        with np.load(output / run['directory'] / 'slices.npz', allow_pickle=False) as flow:
            for top, name, ylim, width, height, label in (
                    (172, 'xz', (-112., 70.), 501, 268, f'Side slice  |  Y = {centers[0, 1]:g} mm'),
                    (489, 'xy', (-144., 144.), 501, 344, 'Wake from above  |  48 mm below the disks')):
                ordinate = flow['z_mm' if name == 'xz' else 'y_mm']
                keep = (ordinate >= ylim[0]) & (ordinate <= ylim[1])
                x_mm = flow['x_mm']
                local = -flow[name + '_velocity_mean_mps'][:, keep, 2].T[::-1]
                tile = colors(np.nan_to_num(local, nan=0.))
                tile[~np.isfinite(local)] = (212, 221, 231)
                sheet.paste(Image.fromarray(tile).resize((width, height), Image.Resampling.NEAREST), (left, top))
                draw.text((left, top - 25), label, font=font(16), fill=muted)
                plot_x = lambda value: left + (value - x_mm[0]) / (x_mm[-1] - x_mm[0]) * width
                plot_y = lambda value: top + (ordinate[keep][-1] - value) / np.ptp(ordinate[keep]) * height
                for x_pos, y_pos, z_pos in centers[::2] if name == 'xz' else centers:
                    line = (plot_x(x_pos - RADIUS_MM), plot_y(z_pos if name == 'xz' else y_pos),
                            plot_x(x_pos + RADIUS_MM), plot_y(z_pos if name == 'xz' else y_pos))
                    if name == 'xz':
                        draw.line(line, fill='white', width=3)
                    else:
                        draw.ellipse((line[0], plot_y(y_pos + RADIUS_MM), line[2], plot_y(y_pos - RADIUS_MM)),
                                     outline='#eaf4ff', width=1)
    bar = np.tile(colors(np.linspace(0, 25, 360))[None, :, :], (15, 1, 1))
    legend_left = 120 if single else 280
    sheet.paste(Image.fromarray(bar), (legend_left, 853))
    for value in (0, 5, 10, 15, 20, 25):
        draw.text((legend_left + 360 * value / 25, 874), str(value), anchor='mt', font=font(16), fill=ink)
    draw.text((120, 898) if single else (662, 850), 'Downwash −Vz (m/s)  |  Light gray = printed frame', font=font(17), fill=ink)
    sheet.save(output / HOVER_PREVIEW, optimize=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--design', type=Path, default=DEFAULT_DESIGN)
    parser.add_argument('--mass-g', type=float)
    grid = parser.add_mutually_exclusive_group()
    grid.add_argument('--mesh-mm', type=float, nargs=2, help='Cloudwing R2 and later: 4.8 4; otherwise 4 3.2')
    grid.add_argument('--preview', action='store_true', help='only solve with the frame on the coarser grid')
    parser.add_argument('--frame-only', action='store_true', help='two grids with the frame; skip the rotor-only reference')
    parser.add_argument('--warmup', type=float, help='warmup seconds (Cloudwing: 0.100; otherwise 0.078)')
    parser.add_argument('--average', type=float, help='averaging seconds (Cloudwing: 0.060; otherwise 0.048)')
    parser.add_argument('--wall-model', choices=('retained', 'surface-links'), default='retained',
                        help='surface-links is an experimental thin-wall diagnostic')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.preview and args.frame_only:
        parser.error('--frame-only and --preview cannot be combined')
    cloudwing = cloudwing_profile(args.design)
    wall_model = args.wall_model
    default_spacings = CLOUDWING_GRIDS_MM if cloudwing else GRIDS_MM
    spacings = sorted(args.mesh_mm or (default_spacings[:1] if args.preview else default_spacings), reverse=True)
    if args.warmup is None:
        args.warmup = CLOUDWING_WARMUP_S if cloudwing else WARMUP_S
    if args.average is None:
        args.average = CLOUDWING_AVERAGE_S if cloudwing else AVERAGE_S
    if (not all(map(math.isfinite, (*spacings, args.warmup, args.average))) or not 2.5 <= spacings[-1] <= spacings[0] <= 6.
            or len(spacings) != len(set(spacings))
            or not RAMP_S <= args.warmup <= .35 or not .012 <= args.average <= .20):
        parser.error('Use distinct spacings from 2.5–6 mm, 0.012–0.35 s warmup and 0.012–0.20 s averaging.')
    grids = [grid_spec(BOUNDS_MM, spacing) for spacing in spacings]
    if args.output.exists() and any(args.output.iterdir()):
        raise ValueError('请选择新的空结果目录，避免覆盖旧的悬停结果。')
    mesh, source = load_print_mesh(args.design, include_controls=True)
    mass_g = args.mass_g
    if mass_g is None:
        mass_g = trim_mass_properties(source)[0] if 'loaded_components' in source else MASS_G
    centers = lift_centers(source)
    cg, thrust, masses = balance(source, mass_g)
    args.output.mkdir(parents=True, exist_ok=True)
    extra = KERNEL.read_bytes()
    runs = {'rotors_only': [], 'with_frame': []}
    geometry = []
    args.mass_g = mass_g
    if args.preview:
        print('悬停快速预览：只计算带机架的一档网格。', flush=True)
    print(f'起飞质量 {args.mass_g:g} g | 重心 X {cg[0]:.2f} mm | 前桨 {thrust[0]:.3f} N/个，后桨 {thrust[2]:.3f} N/个 | 尾推关闭', flush=True)
    for spacing, (origin, shape) in zip(spacings, grids, strict=True):
        axes = [base + spacing * (np.arange(size) + .5) for base, size in zip(origin, shape, strict=True)]
        face_part = airframe_face_parts(mesh)
        subcell = None
        if wall_model == 'surface-links':
            solid, subcell, part_cells = surface_walls(mesh.vertices, mesh.faces, face_part, origin, spacing, shape)
            wall = {'center_cells_by_part': part_cells, 'subcell_wall_links': len(subcell),
                    'subcell_links_sha256': hashlib.sha256(subcell).hexdigest()}
        else:
            solid, voxels = rasterize(mesh.vertices, mesh.faces, face_part, None, origin, spacing, shape, 'retain')
            wall = voxels[0] if len(voxels) == 1 else voxels
        field, disks = make_force_fields(axes, spacing, solid, thrust, centers)
        centroid_x = np.array([disk[2]['source_centroid_xyz_mm'][0] for disk in disks])
        disk_pitch = float(-.001 * ((centroid_x - cg[0]) @ thrust))
        geometry.append({'dx_mm': spacing, 'mask': wall, 'center_phase_xyz_cells': grid_center_phase(origin, spacing),
                         'voxel_volume_over_stl': solid.sum() * spacing ** 3 / mesh.volume,
                         'disk_reaction_My_Nm': disk_pitch,
                         'disks': [disk[2] for disk in disks]})
        cases = [('with_frame', solid)]
        if not (args.preview or args.frame_only):
            cases.append(('rotors_only', np.zeros_like(solid)))
        for name, mask in cases:
            tag = str(spacing).rstrip('0').rstrip('.').replace('.', 'p')
            case = args.output / f'{name}_{tag}mm'
            print(f'{spacing:g} mm | {"一体机架 + 四桨" if name == "with_frame" else "四桨无机架对照"} | {mask.size:,} 格', flush=True)
            with OpenCL(extra) as gpu:
                run = march(gpu, mask, spacing, axes, cg, thrust, field, disks, case,
                            warmup_s=args.warmup, average_s=args.average,
                            subcell_links=subcell if name == 'with_frame' else None, record_volume=name == 'with_frame')
            runs[name].append(run)
            print(f'  机架 Fz {run["loads"]["Fz_N"]["mean"]:+.4f} N | My {run["loads"]["My_Nm"]["mean"]:+.5f} N·m | '
                  f'后桨盘平均下洗 {run["flow"]["rear_disk_downwash_mps"]["mean"]:.2f} m/s', flush=True)
    frame = runs['with_frame'][-1]
    bare = runs['rotors_only'][-1] if runs['rotors_only'] else None
    coverage = all(run['warmup_s'] >= CLOUDWING_WARMUP_S and run['average_s'] >= CLOUDWING_AVERAGE_S
                   for run in runs['with_frame'])
    screening, passed = {}, None
    if not args.preview:
        screening = {kind: checks_for(*pair, SCREEN if kind == 'with_frame' else {key: SCREEN[key] for key in
                      ('disk_power_W', 'rear_disk_downwash_mps')}) for kind, pair in runs.items() if pair}
        passed = (all(metric['within_limits'] for case in screening.values() for metric in case.values())
                  and all(run['maximum_diagnostic_mach'] <= MACH_TOL for pair in runs.values() for run in pair)
                  and (not cloudwing or coverage))
    preview = None
    try:
        draw_preview(args.output, frame, bare, thrust, centers, frame_only=args.frame_only)
        preview = HOVER_PREVIEW
    except (ImportError, OSError) as error:
        print(f'流场图生成失败：{error}', flush=True)
    report = {'status': 'completed', 'method': 'D3Q19 regularized LBM, Smagorinsky LES, exact-difference axial disk forcing',
              'source': source | {'design': args.design.name}, 'kernels_sha256': hashlib.sha256(SOURCE.read_bytes() + b'\n' + extra).hexdigest(),
              'axes': 'X aft, Y span, Z up; +My is nose up', 'mass_g': args.mass_g, 'cg_xyz_mm': cg.tolist(),
              'wall_model': wall_model,
              'mass_model': {'notes': ('Assembly component layout; total mass adjustment assigned to the battery.'
                                       if 'loaded_components' in source else 'Estimated motor and crossbar masses.'),
                             'components': masses},
              'diameter_mm': DIAMETER_MM, 'tail_pusher_active': False, 'ground': False, 'bounds_xyz_mm': np.asarray(BOUNDS_MM).reshape(3, 2).T.tolist(),
              'vertical_force_from_disks_N': float(thrust.sum()), 'disk_thrust_N': dict(zip(LABELS, thrust.tolist(), strict=True)),
              'model_air_density_kg_m3': DENSITY, 'model_dynamic_viscosity_Pa_s': MU, 'smagorinsky_coefficient': SMAG,
              'disk_loading': 'Uniform axial pressure jump, 8 by 8 area quadrature, linear spread to adjacent Z centers, 12 ms ramp.',
              'boundary': 'Six ambient-density pressure boundaries with extrapolated interior velocity; stationary halfway bounce-back walls.',
              'geometry_grids': geometry, 'runs': runs, 'preview': preview,
              'isolated_disk_ideal_downwash_mps': dict(zip(LABELS, np.sqrt(thrust / (2 * DENSITY * AREA_M2)).tolist(), strict=True)),
              'within_screening_limits': None if args.frame_only else passed, 'screening': screening,
              'sample_width_steps': SAMPLE_PAIR_STEPS,
              'thresholds': {'grid_fraction': GRID_TOL, 'time_window_fraction': WINDOW_TOL, 'diagnostic_mach': MACH_TOL, 'denominator_floors': SCREEN},
              'limitations': ['The thrusts are inputs chosen for weight and approximate CG; no flight trim, RPM, blade motion, swirl or motor data.',
                              'Disk power is work on air, not electrical power. Motor bodies, wiring, battery and ground are not in the flow geometry.',
                              'Gap velocities show the combined wakes; comparison with the ideal isolated disk is not an isolated rotor CFD reference.',
                              ('Single grid with frame; no grid sensitivity or rotors-only comparison. For visual inspection only.'
                               if args.preview else 'Two spacings and two averaging windows screen sensitivity; the open boundaries and timestep are not varied.'),
                              'Nominal powder ports and internal cavities remain under-resolved, including with subcell walls.']}
    if args.preview:
        report['solve_mode'] = 'preview'
    elif args.frame_only:
        report.update(solve_mode='frame-only', with_frame_within_screening_limits=passed)
        report['limitations'].append('Installed frame on both grids; no rotor-only reference was run.')
    else:
        report['fine_grid_frame_minus_rotors_only'] = {key: frame['flow'][key]['mean'] - bare['flow'][key]['mean'] for key in frame['flow']}
    if cloudwing:
        report['window_coverage'] = {'minimum_warmup_s': CLOUDWING_WARMUP_S, 'minimum_average_s': CLOUDWING_AVERAGE_S,
                                     'within_limits': coverage}
        report['nominal_hover_balance'] = [
            {'dx_mm': run['dx_mm'],
             'vertical_residual_N': run['loads']['Fz_N']['mean'] + float(thrust.sum()) - .001 * mass_g * 9.80665,
             'pitch_residual_Nm': run['loads']['My_Nm']['mean'] + grid['disk_reaction_My_Nm']}
            for run, grid in zip(runs['with_frame'], geometry, strict=True)
        ]
    save_json(args.output / HOVER_REPORT, report)
    conclusion = {True: '两档网格和前后采样窗通过初筛。', False: '网格、采样窗或马赫数超出初筛阈值，先看流场趋势。',
                  None: '单网格预览完成，可查看下洗。'}[passed]
    print(('带机架两档已算完。' if args.frame_only else '四桨流场已算完。') + conclusion, flush=True)
    return report


if __name__ == '__main__':
    main()
