"""Windows CPU D3Q19 external-flow screening; run with --help or --self-test.

The native backend is compiled locally with the Windows .NET Framework x64 C#
compiler. NumPy is the only Python dependency. Input and slices use model XYZ
in mm (X aft, Y span, Z up); loads are in SI. No symmetry plane is assumed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(__file__).with_suffix('.cs').resolve()
WORK = ROOT / '.venv' / 'cruise-lbm-work'
BOUNDS_MM = (-72., 312., -216., 216., -90., 90.)
CG_MM = (12., 0., 4.5)
SPAN_M, ROOT_M, TIP_M = 0.290, 0.0471, 0.0290
AREA_M2 = SPAN_M * (ROOT_M + TIP_M) / 2
MAC_M = (2 / 3) * (ROOT_M**2 + ROOT_M * TIP_M + TIP_M**2) / (ROOT_M + TIP_M)
CELL_LIMIT = 12_000_000


def grid_spec(bounds, dx):
    ranges = np.asarray(bounds, dtype=float).reshape(3, 2)
    if not math.isfinite(dx) or dx <= 0 or not np.isfinite(ranges).all():
        raise ValueError('Grid spacing must be positive, and the spacing and bounds must be finite.')
    extent = ranges[:, 1] - ranges[:, 0]
    counts = tuple(round(size / dx) for size in extent)
    if min(counts) < 6 or not np.allclose(np.asarray(counts) * dx, extent, atol=1e-7, rtol=0):
        raise ValueError('Domain must have at least six cells per axis and each width must be an integer multiple of dx.')
    if math.prod(counts) > CELL_LIMIT:
        raise ValueError(f'Grid {counts} exceeds {CELL_LIMIT:,} cells (population/mask cap).')
    return ranges[:, 0], counts


def ray_crossings(vertices, faces, origin, dx, shape):
    """Adapt GenForm's kernel.simulate._crossings without importing the CAD kernel."""
    xs = origin[0] + (np.arange(shape[0]) + 0.50037) * dx
    ys = origin[1] + (np.arange(shape[1]) + 0.50061) * dx
    return ray_crossings_at(vertices, faces, xs, ys)


def _ray_edge_includes(start, end, xs, ys):
    width, height = end[:2] - start[:2]
    if width > 0 or (width == 0 and height > 0):
        return width * (ys - start[1]) - height * (xs - start[0]) >= 0
    return height * (xs - end[0]) - width * (ys - end[1]) < 0


def ray_crossings_at(vertices, faces, xs, ys, *, half_open=False):
    """Project triangles onto parallel rays; half-open edges allow exact lattice centers."""
    triangles = vertices[faces]
    low, high = triangles.min(axis=1), triangles.max(axis=1)
    high_side = 'right' if half_open else 'left'
    x0, x1 = np.searchsorted(xs, low[:, 0]), np.searchsorted(xs, high[:, 0], side=high_side)
    y0, y1 = np.searchsorted(ys, low[:, 1]), np.searchsorted(ys, high[:, 1], side=high_side)
    columns, heights = [], []
    for face in np.flatnonzero((x1 > x0) & (y1 > y0)):
        first, second, third = triangles[face]
        beta = second - third
        alpha = first - third
        det = beta[1] * alpha[0] - beta[0] * alpha[1]
        if abs(det) < 1e-14:
            continue
        local_x, local_y = xs[x0[face]:x1[face], None], ys[None, y0[face]:y1[face]]
        if half_open:
            ccw_first, ccw_second = (first, second) if det > 0 else (second, first)
            inside = (_ray_edge_includes(ccw_first, ccw_second, local_x, local_y)
                      & _ray_edge_includes(ccw_second, third, local_x, local_y)
                      & _ray_edge_includes(third, ccw_first, local_x, local_y))
        else:
            xrel, yrel = local_x - third[0], local_y - third[1]
            first_weight = (beta[1] * xrel - beta[0] * yrel) / det
            second_weight = (-alpha[1] * xrel + alpha[0] * yrel) / det
            inside = (first_weight >= 0) & (second_weight >= 0) & (first_weight + second_weight <= 1)
        ix, iy = np.nonzero(inside)
        if ix.size:
            columns.append((ix + x0[face]) * len(ys) + iy + y0[face])
            if half_open:
                xrel, yrel = local_x[ix, 0] - third[0], local_y[0, iy] - third[1]
                first_weight = (beta[1] * xrel - beta[0] * yrel) / det
                second_weight = (-alpha[1] * xrel + alpha[0] * yrel) / det
                heights.append(third[2] + alpha[2] * first_weight + beta[2] * second_weight)
            else:
                heights.append((third[2] + alpha[2] * first_weight + beta[2] * second_weight)[inside])
    if not columns:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=float)
    return np.concatenate(columns), np.concatenate(heights)


def rasterize(vertices, faces, face_part, labels, origin, dx, shape, thin_policy):
    """Pair closed-part ray crossings and OR their masks; never XOR overlaps."""
    vertices = np.asarray(vertices)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices) or not np.isfinite(vertices).all():
        raise ValueError('vertices_mm must be a finite nonempty [N,3] array.')
    if (faces.ndim != 2 or faces.shape[1] != 3 or not len(faces) or not np.issubdtype(faces.dtype, np.integer)
            or faces.min() < 0 or faces.max() >= len(vertices)):
        raise ValueError('faces must be a nonempty [M,3] integer index array.')
    if face_part.shape != (len(faces),) or not np.issubdtype(face_part.dtype, np.integer):
        raise ValueError('face_part must have one integer part ID per triangle.')
    part_ids = np.unique(face_part)
    if labels is not None and (labels.ndim != 1 or not np.array_equal(part_ids, np.arange(len(labels)))):
        raise ValueError('Part IDs must index every label when labels are present.')
    referenced = vertices[np.unique(faces)]
    top = origin + dx * np.asarray(shape)
    if np.any(referenced.min(axis=0) < origin + 2 * dx) or np.any(referenced.max(axis=0) > top - 2 * dx):
        raise ValueError('Input geometry must be at least two cells from every outer domain face.')
    solid = np.zeros(shape, dtype=bool)
    parts = []
    xyz = 'xyz'
    for part in part_ids:
        selected = faces[face_part == part]
        label = str(labels[part]) if labels is not None else str(part)
        axis = int(np.argmin(np.ptp(vertices[np.unique(selected)], axis=0)))
        permutation = tuple(other for other in range(3) if other != axis) + (axis,)
        ray_origin = origin[list(permutation)]
        ray_shape = tuple(shape[other] for other in permutation)
        columns, crossing = ray_crossings(vertices[:, permutation], selected, ray_origin, dx, ray_shape)
        order = np.lexsort((crossing, columns))
        columns, crossing = columns[order], crossing[order]
        breakpoints = np.flatnonzero(np.r_[True, columns[1:] != columns[:-1], True]) if columns.size else np.array([0])
        if np.any(np.diff(breakpoints) & 1):
            raise ValueError(f'{label}: odd surface crossings on some {xyz[axis]} rays; verify closed, non-self-intersecting shells.')
        local = np.zeros(ray_shape, dtype=bool)
        for column, start, end in zip(columns[::2], crossing[::2], crossing[1::2], strict=True):
            if end - start <= 1e-9 * dx:
                continue
            first = math.ceil((start - ray_origin[2]) / dx - 0.5)
            last = math.floor((end - ray_origin[2]) / dx - 0.5)
            if last >= first:
                ix, iy = divmod(int(column), ray_shape[1])
                local[ix, iy, first:last + 1] = True
        centered_count = int(local.sum())
        if thin_policy == 'retain':
            for column, start, end in zip(columns[::2], crossing[::2], crossing[1::2], strict=True):
                if end - start <= 1e-9 * dx:
                    continue
                first = math.ceil((start - ray_origin[2]) / dx - 0.5)
                last = math.floor((end - ray_origin[2]) / dx - 0.5)
                if last < first:
                    middle = 0.5 * (start + end)
                    position = (middle - ray_origin[2]) / dx
                    if abs(position - round(position)) <= 1e-9:
                        position = np.nextafter(float(round(position)), -np.inf if middle > CG_MM[axis] else np.inf)
                    ix, iy = divmod(int(column), ray_shape[1])
                    local[ix, iy, math.floor(position)] = True
        total = int(local.sum())
        if not total:
            raise ValueError(f'{label}: no fluid-obstructing cells; refine the grid, adjust grid phase, or use --thin-policy retain.')
        solid |= local.transpose(np.argsort(permutation))
        parts.append({'part_id': int(part), 'label': label, 'ray_axis': xyz[axis], 'center_cells': centered_count,
                      'added_thin_cells': total - centered_count, 'solid_cells_before_union': total})
    return solid, parts


def load_grid(args):
    if args.mask:
        with np.load(args.mask, allow_pickle=False) as data:
            solid = data['solid']
            origin = np.asarray(data['origin_mm'], dtype=float)
            dx = float(data['dx_mm'])
        if origin.shape != (3,) or solid.ndim != 3 or not np.isin(solid, (0, 1)).all():
            raise ValueError('Mask requires a binary solid[nx,ny,nz], origin_mm[3] and scalar dx_mm.')
        if args.dx_mm is not None or args.bounds_mm is not None:
            raise ValueError('Do not supply --dx-mm or --bounds-mm with --mask; the NPZ defines both.')
        bounds = np.column_stack((origin, origin + dx * np.asarray(solid.shape))).ravel()
        grid_spec(bounds, dx)
        solid = np.ascontiguousarray(solid, dtype=bool)
        parts = None
    else:
        dx = 3. if args.dx_mm is None else args.dx_mm
        origin, shape = grid_spec(args.bounds_mm or BOUNDS_MM, dx)
        if args.geometry:
            with np.load(args.geometry, allow_pickle=False) as data:
                solid, parts = rasterize(data['vertices_mm'], data['faces'], data['face_part'],
                                         data['labels'] if 'labels' in data else None, origin, dx, shape, args.thin_policy)
        else:
            solid, parts = np.zeros(shape, dtype=bool), None
    for axis in range(3):
        margin = np.moveaxis(solid, axis, 0)
        if margin[:2].any() or margin[-2:].any():
            raise ValueError('The two outer cell layers must be fluid on every face.')
    if not solid.any() and not args.empty:
        raise ValueError('Input contains no solid cells; use --empty for a no-body calculation.')
    return origin, dx, solid, parts


def compiler_executable(path):
    return Path(path) if path else Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'


def build_engine(path):
    compiler = compiler_executable(path).resolve(strict=True)
    digest = hashlib.sha256(SOURCE.read_bytes() + str(compiler).encode()).hexdigest()[:16]
    WORK.mkdir(parents=True, exist_ok=True)
    target = WORK / f'cruise_lbm.{digest}.exe'
    if not target.is_file():
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            executable = Path(temporary) / target.name
            subprocess.run([str(compiler), '/nologo', '/unsafe+', '/optimize+', '/platform:x64',
                            f'/out:{executable}', str(SOURCE)], check=True)
            try:
                executable.replace(target)
            except PermissionError:
                if not target.is_file():
                    raise
    return target


def units(dx, speed, lattice_speed, rho):
    dt = dx * lattice_speed / speed
    force = rho * dx**4 / dt**2
    return dt, force, force * dx


def aero_axes(angle):
    """X points aft and Z up, so a positive nose-up angle tips the inflow toward +Z."""
    return np.array([math.cos(angle), 0., math.sin(angle)]), np.array([-math.sin(angle), 0., math.cos(angle)])


def box_mesh(lower, upper):
    vertices = np.array([(xx, yy, zz) for xx in (lower[0], upper[0]) for yy in (lower[1], upper[1])
                         for zz in (lower[2], upper[2])])
    faces = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1],
                      [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])
    return vertices, faces


def self_test(executable):
    origin = np.array([-10., -10., -10.])
    left, faces = box_mesh((-3, -3, -3), (3, 3, 3))
    right, _ = box_mesh((-2, -2, -2), (4, 4, 4))
    fin, _ = box_mesh((-3, 4.8, -3), (3, 5.2, 3))
    solid, parts = rasterize(np.concatenate((left, right, fin)), np.concatenate((faces, faces + 8, faces + 16)),
                             np.repeat(np.arange(3), len(faces)), None, origin, 1., (20, 20, 20), 'retain')
    expected = np.zeros_like(solid)
    expected[7:13, 7:13, 7:13] = True
    expected[8:14, 8:14, 8:14] = True
    expected[7:13, 14, 7:13] = True
    if not np.array_equal(solid, expected) or parts[-1]['center_cells'] != 0 or parts[-1]['added_thin_cells'] != 36:
        raise AssertionError('Ray pairing, part union or thin-fin tie-break failed.')
    dt, force, moment = units(0.002, 14., 0.08, 1.225)
    mass = 1.225 * 0.002**3
    if not math.isclose(force, mass * (0.002 / dt) / dt) or not math.isclose(moment, force * 0.002):
        raise AssertionError('Mismatch with one lattice unit of momentum transfer per time step.')
    drag, lift = aero_axes(math.radians(5))
    if not np.allclose(drag @ lift, 0.) or np.cross([-1., 0., 0.], lift)[1] <= 0:
        raise AssertionError('Aerodynamic or nose-up axes sign error.')
    print(f'PASS ray union and thin fin; units at dx=2 mm: dt={dt:.9g} s, F={force:.9g} N, M={moment:.9g} N m', flush=True)
    subprocess.run([str(executable), 'self-test'], check=True)


def output_slices(path, data_path, solid, centers, cuts, speed_scale):
    with data_path.open('rb') as stream:
        sample_count, = struct.unpack('<i', stream.read(4))
        data = np.fromfile(stream, dtype='<f8').reshape(-1, 4)
    cutx, cuty, cutz = cuts
    xaxis, yaxis, zaxis = centers
    arrays = {'x_mm': xaxis, 'y_mm': yaxis, 'z_mm': zaxis, 'samples': sample_count,
              'xz_y_mm': yaxis[cuty], 'xy_z_mm': zaxis[cutz], 'yz_x_mm': xaxis[cutx]}
    cursor = 0
    for name, mask in (('xz', solid[:, cuty, :]), ('xy', solid[:, :, cutz]), ('yz', solid[cutx, :, :])):
        values = data[cursor:cursor + mask.size].reshape(*mask.shape, 4)
        cursor += mask.size
        mean = values[..., :3] * speed_scale
        rms = np.sqrt(np.maximum(0., values[..., 3] - np.sum(values[..., :3]**2, axis=-1))) * speed_scale
        mean[mask], rms[mask] = np.nan, np.nan
        arrays[f'{name}_solid'] = mask
        arrays[f'{name}_velocity_mean_mps'] = mean.astype(np.float32)
        arrays[f'{name}_velocity_fluctuation_rms_mps'] = rms.astype(np.float32)
    np.savez_compressed(path, **arrays)
    return sample_count


def load_history(raw, target, dt, force_scale, moment_scale, stream, up, reference_force, reference_moment):
    if not raw.exists() or raw.stat().st_size <= len('step,Fx_lb,Fy_lb,Fz_lb,Mx_lb,My_lb,Mz_lb\r\n'):
        return np.empty((0, 15))
    table = np.loadtxt(raw, skiprows=1, delimiter=',', ndmin=2)
    steps = table[:, 0]
    forces = table[:, 1:4] * force_scale
    moments = table[:, 4:7] * moment_scale
    drag, lift, pitch = forces @ stream, forces @ up, moments[:, 1]
    table = np.column_stack((steps, steps * dt, forces, moments, drag, lift, pitch, -forces[:, 0],
                             drag / reference_force, lift / reference_force, pitch / reference_moment))
    fields = 'step,time_s,Fx_N,Fy_N,Fz_N,Mx_cg_Nm,My_cg_Nm,Mz_cg_Nm,drag_N,lift_N,nose_up_Nm,body_forward_force_N,CD,CL,Cm_cg'
    np.savetxt(target, table, delimiter=',', header=fields, comments='', fmt=['%d'] + ['%.10g'] * (table.shape[1] - 1))
    return table


def save_json(path, summary):
    path.write_text(json.dumps(summary, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def run_engine(executable, input_bin, temporary, log_path):
    guard_tripped = False
    with log_path.open('w', encoding='utf-8') as log, subprocess.Popen(
            [str(executable), str(input_bin), str(temporary)], text=True, encoding='utf-8', errors='replace',
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        try:
            for line in process.stdout:
                print(line, end='', flush=True)
                log.write(line)
                log.flush()
                guard_tripped |= 'LBM stability guard' in line
        except BaseException:
            process.kill()
            raise
        return process.wait(), guard_tripped


def run(args):
    started = time.perf_counter()
    origin, dx_mm, solid, parts = load_grid(args)
    input_path = args.geometry or args.mask
    shape = solid.shape
    centers = tuple(origin[axis] + (np.arange(count) + 0.5) * dx_mm for axis, count in enumerate(shape))
    limits = origin + dx_mm * np.asarray(shape)
    cells = math.prod(shape)
    solid_count = int(solid.sum())
    summary = {
        'status': 'voxelized', 'input_file': str(input_path.resolve()) if input_path else None,
        'input_sha256': hashlib.sha256(input_path.read_bytes()).hexdigest() if input_path else None,
        'grid': {'dx_mm': dx_mm, 'shape_xyz': shape, 'bounds_xyz_min_max_mm': np.column_stack((origin, limits)).tolist(),
                 'origin_mm': origin.tolist(), 'cell_center_formula': 'origin_mm + (index + 0.5) * dx_mm',
                 'cells': cells, 'solid_cells': solid_count, 'solid_mask_sha256': hashlib.sha256(solid).hexdigest(),
                 'persistent_kernel_array_MiB_estimate': cells * (2 * 19 * 4 + 8 + 1) / 1024**2,
                 'voxel_volume_mm3': solid_count * dx_mm**3, 'thin_policy': args.thin_policy if args.geometry else None,
                 'projected_ray_center_offsets_lattice': [0.00037, 0.00061] if args.geometry else None,
                 'parts': parts, 'x_face_projected_voxel_fraction': float(np.any(solid, axis=0).mean())},
    }
    output = args.output.resolve()
    print(f'Grid {shape}: {cells:,} cells, {solid_count:,} solid, dx={dx_mm:g} mm', flush=True)
    if args.voxelize_only:
        output.mkdir(parents=True)
        np.savez_compressed(output / 'mask.npz', solid=solid, origin_mm=origin, dx_mm=dx_mm)
        save_json(output / 'summary.json', summary)
        return

    parameters = (args.speed, args.rho, args.mu, args.lattice_speed, args.alpha_deg, args.smagorinsky,
                  args.nu_floor_m2_s, args.warmup_s, args.average_s, *args.cg_mm, *args.slice_mm)
    if not all(map(math.isfinite, parameters)):
        raise ValueError('All flow, time, CG and cut values must be finite.')
    if (min(args.speed, args.rho, args.mu, args.lattice_speed, args.average_s) <= 0 or args.lattice_speed > 0.12
            or min(args.warmup_s, args.smagorinsky, args.nu_floor_m2_s) < 0 or abs(args.alpha_deg) >= 45
            or min(args.threads, args.slice_stride, args.report_every) < 1):
        raise ValueError('Invalid flow/time settings: use 0 < lattice speed <= 0.12, |alpha| < 45°, positive SI fluid properties and averaging time.')
    cut_request = np.array(args.slice_mm)
    if np.any(cut_request < origin) or np.any(cut_request >= limits):
        raise ValueError('Slice coordinates must be within the grid bounds.')
    cuts = tuple(np.floor((cut_request - origin) / dx_mm).astype(int))
    dx = dx_mm / 1000
    dt, force_scale, moment_scale = units(dx, args.speed, args.lattice_speed, args.rho)
    molecular_nu = args.mu / args.rho
    base_nu = max(molecular_nu, args.nu_floor_m2_s)
    tau = 0.5 + 3 * base_nu * dt / dx**2
    if not 0.5 < np.float32(tau) <= 2:
        raise ValueError('Molecular/numerical viscosity maps outside the supported float32 range 0.5 < tau <= 2.')
    warmup = math.ceil(args.warmup_s / dt)
    average = max(2, math.ceil(args.average_s / dt))
    if warmup + average >= 2**31 - 1:
        raise ValueError('Too many time steps.')
    stream, up = aero_axes(math.radians(args.alpha_deg))
    dynamic_pressure = 0.5 * args.rho * args.speed**2
    reference_force = dynamic_pressure * AREA_M2
    reference_moment = reference_force * MAC_M
    flowthrough = (limits[0] - origin[0]) * 0.001 / (args.speed * stream[0])
    case_label = ('elevated base viscosity, reduced-Re screening' if base_nu > molecular_nu else
                  'physical molecular viscosity, under-resolved Smagorinsky screening' if args.smagorinsky else
                  'physical molecular viscosity, regularized under-resolved screening')
    summary.update({
        'status': 'running', 'classification': case_label,
        'solver': 'D3Q19 second-order regularized BGK; stationary halfway bounce-back; float32 populations, float64 load/slice sums',
        'numerical_scope': ['Coarse stair-step walls do not resolve the physical boundary layer, thin gaps or skin friction.',
                            'Thin-interval retention can inflate thin skins, close narrow voids or merge neighboring voxelized parts.',
                            'Open-box far-field close to the body may affect loads; vary domain, grid and averaging before comparing.',
                            'No propeller flow, support struts, gravity, active turbulence transition model, or tunnel blockage correction.'],
        'boundaries': {'inlet_x_min_and_lateral_faces': 'fixed rho=1 and freestream equilibrium populations',
                       'outlet_x_max': 'copy complete adjacent interior populations (zero gradient); side BC wins at edges',
                       'initial_condition': 'uniform freestream equilibrium throughout fluid'},
        'flow': {'alpha_deg': args.alpha_deg, 'freestream_xyz_mps': (stream * args.speed).tolist(), 'speed_mps': args.speed,
                 'rho_kg_m3': args.rho, 'mu_pa_s': args.mu, 'molecular_nu_m2_s': molecular_nu,
                 'base_nu_m2_s': base_nu, 'requested_nu_floor_m2_s': args.nu_floor_m2_s,
                 'molecular_Re_span': args.speed * SPAN_M / molecular_nu, 'molecular_Re_MAC': args.speed * MAC_M / molecular_nu,
                 'base_Re_span_before_Smagorinsky': args.speed * SPAN_M / base_nu,
                 'base_Re_MAC_before_Smagorinsky': args.speed * MAC_M / base_nu,
                 'tau_base_lattice_float32': float(np.float32(tau)), 'smagorinsky_Cs': args.smagorinsky,
                 'smagorinsky_filter_width_m': dx,
                 'smagorinsky_model': 'nu_sgs=(Cs*dx)^2*sqrt(2*S:S); S from pre-collision non-equilibrium stress, local implicit tau',
                 'inlet_lattice_speed': args.lattice_speed,
                 'inlet_lattice_mach': math.sqrt(3) * args.lattice_speed},
        'time': {'dt_s': dt, 'warmup_steps': warmup, 'averaging_steps': average, 'warmup_duration_s': warmup * dt,
                 'averaging_duration_s': average * dt, 'x_flowthrough_s': flowthrough,
                 'warmup_x_flowthroughs': warmup * dt / flowthrough, 'averaging_x_flowthroughs': average * dt / flowthrough,
                 'slices_stride_steps': args.slice_stride},
        'loads_reference': {'cg_xyz_mm': args.cg_mm, 'area_m2': AREA_M2, 'MAC_m': MAC_M,
                            'dynamic_pressure_pa': dynamic_pressure, 'force_N_per_lattice_unit': force_scale,
                            'moment_Nm_per_lattice_unit': moment_scale, 'drag_axis_xyz': stream.tolist(),
                            'lift_axis_xyz': up.tolist(), 'positive_pitch': '+My about CG (nose up)',
                            'body_forward_force_N': '-Fx; positive drag is along the inflow, aft at alpha=0',
                            'wall_force': 'fluid-on-body impulse 2*f_post*c at each reflected link; force scale = rho*dx^4/dt^2'},
        'cuts': {'requested_xyz_mm': args.slice_mm, 'actual_xyz_mm': [float(coords[cut]) for coords, cut in zip(centers, cuts, strict=True)],
                 'indices_xyz': list(map(int, cuts)), 'rms_definition': 'sqrt(mean(|u|^2)-|mean(u)|^2); temporal resolved fluctuations only'},
        'threads': args.threads,
    })
    executable = build_engine(args.csc)
    summary['engine_source_sha256'] = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    output.mkdir(parents=True)
    save_json(output / 'summary.json', summary)
    print(f'{case_label}; tau0={tau:.8g}, dt={dt:.6g} s, warmup={warmup}, average={average}', flush=True)
    with tempfile.TemporaryDirectory(dir=WORK) as temporary:
        temporary = Path(temporary)
        input_bin = temporary / 'input.bin'
        cg_grid = (np.asarray(args.cg_mm) - origin) / dx_mm
        with input_bin.open('wb') as stream_bin:
            stream_bin.write(struct.pack('<I11i4f3d', 0x314D424C, *shape, args.threads, warmup, average,
                                         args.slice_stride, args.report_every, *cuts, tau, args.smagorinsky,
                                         *(stream[[0, 2]] * args.lattice_speed), *cg_grid))
            solid.tofile(stream_bin)
        engine_started = time.perf_counter()
        returncode, guard_tripped = run_engine(executable, input_bin, temporary, output / 'solver.log')
        engine_elapsed = time.perf_counter() - engine_started
        table = load_history(temporary / 'loads.csv', output / 'history.csv', dt, force_scale, moment_scale,
                             stream, up, reference_force, reference_moment)
        checks_path = temporary / 'checks.csv'
        if checks_path.exists():
            (output / 'diagnostics.csv').write_bytes(checks_path.read_bytes())
        summary['runtime'] = {'engine_wall_s': engine_elapsed, 'all_wall_s': time.perf_counter() - started,
                              'completed_steps': len(table), 'engine_wall_MLUPS': cells * len(table) / (1e6 * engine_elapsed)}
        if returncode:
            summary.update(status='unstable' if guard_tripped else 'engine_failed', engine_returncode=returncode)
            save_json(output / 'summary.json', summary)
            raise RuntimeError(f'Native solver failed (exit {returncode}); see {output / "solver.log"} and partial outputs.')
        if len(table) != warmup + average or not np.isfinite(table).all():
            raise RuntimeError('Incomplete or nonfinite solver history.')
        samples = output_slices(output / 'slices.npz', temporary / 'slices.bin', solid, centers, cuts, dx / dt)
        summary['cuts'].update(samples=samples, first_sample_step=warmup + 1,
                               last_sample_step=warmup + 1 + (samples - 1) * args.slice_stride)
    averaged = table[warmup:, 2:]
    first, second = averaged[:average // 2], averaged[average // 2:]
    names = ('Fx_N', 'Fy_N', 'Fz_N', 'Mx_cg_Nm', 'My_cg_Nm', 'Mz_cg_Nm', 'drag_N', 'lift_N', 'nose_up_Nm',
             'body_forward_force_N', 'CD', 'CL', 'Cm_cg')
    summary['loads'] = {name: {'mean': float(all_values.mean()), 'rms_about_mean': float(all_values.std()),
                               'first_half_mean': float(begin.mean()), 'second_half_mean': float(end.mean()),
                               'half_window_drift': float(end.mean() - begin.mean())}
                        for name, all_values, begin, end in zip(names, averaged.T, first.T, second.T, strict=True)}
    checks = np.loadtxt(output / 'diagnostics.csv', skiprows=1, delimiter=',', ndmin=2)
    summary['runtime'].update(march_s=float(checks[-1, 4]), march_MLUPS=float(cells * len(table) / (1e6 * checks[-1, 4])),
                              engine_peak_working_set_MiB=float(checks[:, 6].max()))
    summary['diagnostics'] = {'checkpoint_rho_min_lattice': float(checks[:, 1].min()),
                              'checkpoint_rho_max_lattice': float(checks[:, 2].max()),
                              'checkpoint_max_mach': float(checks[:, 3].max()),
                              'low_mach_warning': bool(np.any(checks[:, 3] > 0.3)),
                              'first_second_half_difference_reported_without_convergence_claim': True}
    summary['status'] = 'completed'
    save_json(output / 'summary.json', summary)
    print(' '.join(f'{name}={summary["loads"][name]["mean"]:.6g}' for name in ('drag_N', 'lift_N', 'nose_up_Nm', 'CD', 'CL', 'Cm_cg')), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--geometry', type=Path, help='NPZ: vertices_mm, faces, face_part, optional labels')
    inputs.add_argument('--mask', type=Path, help='NPZ: solid[nx,ny,nz], origin_mm[3], dx_mm scalar')
    inputs.add_argument('--empty', action='store_true', help='no-obstacle case')
    inputs.add_argument('--self-test', action='store_true', help='ray/units checks and native uniform-flow, reflection, and Poiseuille tests')
    parser.add_argument('--output', type=Path, help='new output directory; needed except for self-test')
    parser.add_argument('--voxelize-only', action='store_true', help='save mask.npz and its rasterization metadata without compiling or stepping')
    parser.add_argument('--dx-mm', type=float, help='isotropic spacing; defaults to 3 mm, ignored only if unspecified with --mask')
    parser.add_argument('--bounds-mm', type=float, nargs=6, metavar=('XMIN', 'XMAX', 'YMIN', 'YMAX', 'ZMIN', 'ZMAX'),
                        help=f'Cartesian bounding faces; when omitted, {BOUNDS_MM}')
    parser.add_argument('--thin-policy', choices=('retain', 'center'), default='retain',
                        help='retain one voxel where a closed-part ray interval misses cell centers, otherwise exact center test')
    parser.add_argument('--alpha-deg', type=float, default=5., help='positive alpha gives the inlet a positive Z component')
    parser.add_argument('--speed', type=float, default=14., help='freestream m/s')
    parser.add_argument('--rho', type=float, default=1.225, help='air density kg/m^3')
    parser.add_argument('--mu', type=float, default=1.81e-5, help='molecular dynamic viscosity Pa s')
    parser.add_argument('--lattice-speed', type=float, default=0.08, help='freestream lattice velocity magnitude')
    parser.add_argument('--smagorinsky', type=float, default=0.16, help='subgrid viscosity coefficient Cs; zero disables it')
    parser.add_argument('--nu-floor-m2-s', type=float, default=0., help='explicit optional numerical floor on the base kinematic viscosity')
    parser.add_argument('--cg-mm', type=float, nargs=3, metavar=('X', 'Y', 'Z'), default=CG_MM, help='moment reference point')
    parser.add_argument('--slice-mm', type=float, nargs=3, metavar=('X', 'Y', 'Z'), default=(204., 0., 4.5),
                        help='requested YZ, XZ, XY cut locations; actual cell centers reported')
    parser.add_argument('--warmup-s', type=float, default=0.04, help='physical warmup time, rounded up to time step')
    parser.add_argument('--average-s', type=float, default=0.025, help='physical averaging duration, rounded up to time step')
    parser.add_argument('--threads', type=int, default=min(4, os.cpu_count() or 1), help='maximum simultaneous CPU worker threads')
    parser.add_argument('--slice-stride', type=int, default=8, help='sample slices every N steps during averaging')
    parser.add_argument('--report-every', type=int, default=200, help='check full-domain density and max Mach every N steps')
    parser.add_argument('--csc', type=Path, help='override Windows .NET Framework 64-bit C# compiler path')
    args = parser.parse_args()
    if not args.self_test and args.output is None:
        parser.error('--output is required for simulation or rasterization')
    try:
        if args.self_test:
            self_test(build_engine(args.csc))
        else:
            run(args)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
