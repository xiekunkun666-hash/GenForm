"""Fixed-body cruise LBM for the latest frame and bonded tail, with an ideal hover estimate."""

import argparse
import hashlib
import math
from pathlib import Path

import numpy as np
import trimesh

from cruise_geometry import tessellate
from cruise_lbm import grid_spec, rasterize, save_json
from cruise_opencl import SOURCE, OpenCL, march
from landing_fea import AUW_KG, DESIGN, GRAVITY, OUTPUT
from mounted_tail import TAIL_FILE
from pusher import ROTOR_DIAMETER, ROTOR_X, ROTOR_Y
from build import solid_of
from genform.document import Document
from one_piece import read_json

DOMAIN = (-72., 312., -216., 216., -90., 90.)
RHO = 1.225


def geometry(output, design=DESIGN):
    stl_path = design / 'tail_pusher_frame.stl'
    source_report = read_json(design / 'pusher_verification.json')
    preview = read_json(design / 'tail_pusher_fast.gasm')
    frame_files = [part for part in preview['parts'] if part['file'] == stl_path.name]
    if len(frame_files) != 1 or frame_files[0]['turn'] != [0, 0, 0]:
        raise RuntimeError('Unexpected frame transform in print assembly')
    frame = trimesh.load_mesh(stl_path, process=True)
    frame.apply_translation(frame_files[0]['move'])
    if not frame.is_volume or frame.body_count != 1 or not np.allclose(frame.extents, source_report['stl']['size_xyz_mm'], atol=1e-4):
        raise RuntimeError('Frame STL does not match the validated source')
    tail_path = design / TAIL_FILE
    tail_doc = Document()
    tail_doc.load_data(read_json(tail_path))
    meshes = [frame, tessellate(solid_of(tail_doc, 'bonded tail'), 'bonded tail')]
    combined = trimesh.util.concatenate(meshes)
    print_shapes = {'vertices_mm': np.asarray(combined.vertices), 'faces': np.asarray(combined.faces, dtype=np.int32),
                    'face_part': np.repeat(np.arange(2, dtype=np.int8), [len(mesh.faces) for mesh in meshes]),
                    'labels': np.asarray(['frame_including_wing_landing_legs_pusher_mount', 'bonded_tail_including_fins'])}
    np.savez_compressed(output / 'cruise_geometry.npz', **print_shapes)
    save_json(output / 'cruise_geometry.json', {'source_sha256': {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                                                for path in (stl_path, tail_path)},
                                               'triangle_count': len(combined.faces), 'bounds_xyz_mm': combined.bounds.tolist()})
    return print_shapes


def ideal_hover(aircraft_mass=AUW_KG, diameter=ROTOR_DIAMETER, rotor_count=len(ROTOR_X) * len(ROTOR_Y)):
    disk_area = math.pi * (diameter / 2000) ** 2
    thrust = aircraft_mass * GRAVITY / rotor_count
    induced = math.sqrt(thrust / (2 * RHO * disk_area))
    return {'model': 'isolated ideal actuator-disk momentum balance; not CFD or a motor power prediction',
            'assumed_takeoff_mass_kg': aircraft_mass, 'rotor_count': rotor_count, 'rotor_diameter_mm': diameter,
            'equal_hover_thrust_per_rotor_N': thrust, 'ideal_induced_velocity_at_disk_m_s': induced,
            'ideal_induced_power_total_W': rotor_count * thrust * induced}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--design', type=Path, default=DESIGN)
    parser.add_argument('--mesh-mm', type=float, nargs='+', default=[3.0, 2.4])
    parser.add_argument('--speed', type=float, default=14.)
    parser.add_argument('--alpha', type=float, default=7.)
    parser.add_argument('--warmup', type=float, default=.060)
    parser.add_argument('--average', type=float, default=.040)
    parser.add_argument('--no-hover', action='store_true')
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    source = geometry(args.output, args.design)
    if not args.no_hover:
        save_json(args.output / 'hover_ideal_estimate.json', ideal_hover())
    for size in args.mesh_mm:
        origin, shape = grid_spec(DOMAIN, size)
        mask, parts = rasterize(source['vertices_mm'], source['faces'], source['face_part'], source['labels'],
                                origin, size, shape, 'retain')
        case = args.output / f'cruise_{size:g}mm'.replace('.', 'p')
        print(f'Cruise {size:g} mm, {shape}, {mask.sum()} solid cells, alpha {args.alpha:g}°, {args.speed:g} m/s', flush=True)
        with OpenCL() as device:
            stats, _ = march(device, mask, origin, size, args.alpha, args.speed, args.warmup, args.average, case)
        stats.update(parts=parts, source_geometry_sha256=hashlib.sha256((args.output / 'cruise_geometry.npz').read_bytes()).hexdigest(),
                     engine_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest())
        save_json(case / 'summary.json', stats)
        print({name: row['mean'] for name, row in stats['loads'].items()}, flush=True)


if __name__ == '__main__':
    main()
