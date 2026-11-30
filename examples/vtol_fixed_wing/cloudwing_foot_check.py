"""Compare local left-front landing-root stiffness on the two Cloudwing STL revisions."""

import argparse
from pathlib import Path

import numpy as np
from scipy import ndimage

from build import save_json
from carrera_case import load_print_mesh
from landing_fea import mesh_patch, verify_and_measure
from landing_mesh import HEX_OFFSETS, HEX_TETS, sample_refined_cells
from one_piece_fea import GRAVITY, POISSON, YOUNG, Elasticity, Footprint, Mesh, Patch, exterior_faces, fixed_xyz, rectangle


ROOT_REGION = ((3., -30.5, -7.), (21., -19.5, 5.))
LOWER = np.array((-1.5, -42., -28.))
UPPER = np.array((26.5, -18.0, 17.))
GRIDS_MM = (.65, .48)


def local_mesh(part, spacing):
    shape = np.ceil((UPPER - LOWER) / spacing).astype(int)
    origin = LOWER.copy()
    origin[1] = UPPER[1] - spacing * shape[1]
    material = sample_refined_cells(part, origin, spacing, tuple(shape))
    labels, count = ndimage.label(material)
    if not count:
        raise ValueError('No material in the left-front root window')
    sizes = np.bincount(labels[material])
    chosen = int(np.argmax(sizes))
    if sizes[chosen] < .99 * material.sum():
        raise ValueError('The local foot and wing did not voxelize as one connected part')
    cells = np.argwhere(labels == chosen)
    lattice = (cells[:, None, :] + HEX_OFFSETS)[:, HEX_TETS].reshape(-1, 4, 3)
    node_shape = tuple(shape + 1)
    keys = np.ravel_multi_index(tuple(lattice.transpose(2, 0, 1)), node_shape)
    unique, mapping = np.unique(keys, return_inverse=True)
    points = origin + spacing * np.column_stack(np.unravel_index(unique, node_shape))
    mesh = Mesh(points, mapping.reshape(keys.shape).astype(np.int32))
    return mesh, (origin + spacing * shape).tolist(), int(material.sum() - len(cells))


def run(part, source, load_n, spacing):
    mesh, upper, discarded = local_mesh(part, spacing)
    surface = exterior_faces(mesh)
    pad = mesh_patch(mesh, surface, Footprint('left_front_sole', rectangle(7., -35., 6., 4.), -26., .016, -1, 40., .04), part, spacing)
    clamp = np.flatnonzero(np.isclose(mesh.points[:, 1], UPPER[1]))
    if len(clamp) < 12 or np.intersect1d(clamp, pad.nodes).size:
        raise ValueError('Local wing cut does not provide a separate inboard clamp')
    support = Patch('inboard_cut', clamp, np.ones(len(clamp)), {'area_mm2': float(len(clamp))})
    solver = Elasticity(mesh, fixed_xyz(clamp), cholesky=True)
    nodes = mesh.points[mesh.tets].mean(axis=1)
    low, high = np.asarray(ROOT_REGION)
    inside = ((nodes >= low) & (nodes <= high)).all(axis=1)
    applied = np.zeros_like(mesh.points)
    applied[pad.nodes, 2] = load_n * pad.weights_mm2 / pad.details['area_mm2']
    measures, _, _ = verify_and_measure(solver, applied, pad, inside, nodes, [support])
    print(f'{spacing:g} mm | root P95 {measures["target_zone_p95_von_mises_MPa"]:.3f} MPa | '
          f'sole Z {measures["observed_patch_displacement_xyz_mm"][2]:.4f} mm', flush=True)
    return {'dx_mm': spacing, 'nodes': len(mesh.points), 'tets': len(mesh.tets), 'volume_mm3': float(solver.volumes.sum()),
            'discarded_small_isolated_voxels': discarded, 'sample_bounds_mm': [LOWER.tolist(), upper],
            'fixture_nodes': len(clamp), 'sole_area_mm2': pad.details['area_mm2'],
            'verified_frame_sha256': source['source_stl_sha256'], **measures}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--design', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error('Use a new report file.')
    old_frame, old_source = load_print_mesh(args.baseline)
    new_frame, new_source = load_print_mesh(args.design)
    baseline_mass = sum(component['mass_g'] for component in old_source['loaded_components'])
    force = baseline_mass * .001 * 3. * GRAVITY
    cases = {}
    for label, frame, facts in (('baseline', old_frame, old_source), ('refined', new_frame, new_source)):
        print(label, flush=True)
        cases[label] = [run(frame, facts, force, spacing) for spacing in GRIDS_MM]
    metrics = {'sole_displacement_z_mm': lambda row: row['observed_patch_displacement_xyz_mm'][2],
               'root_p95_MPa': lambda row: row['target_zone_p95_von_mises_MPa']}
    comparisons = {name: {'refined_minus_baseline_fraction': [measure(new) / measure(old) - 1.
                                                               for old, new in zip(*cases.values(), strict=True)],
                          'within_grid_screen': all(abs(measure(fine) / measure(coarse) - 1.) <= .15
                                                    for coarse, fine in cases.values())}
                   for name, measure in metrics.items()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    save_json(args.output, {'status': 'completed', 'method': 'Linear isotropic PA12 on center-sampled local tetrahedra.',
                            'E_MPa': YOUNG, 'Poisson_ratio': POISSON, 'sole_load_N': force, 'nominal_mass_g': baseline_mass,
                            'root_region_mm': ROOT_REGION, 'inboard_cut_y_mm': UPPER[1], 'cases': cases, 'comparison': comparisons,
                            'scope': 'Local left-front foot with a clamped wing cut and identical sole forces; not whole-frame gravity, contact, or drop.'})


if __name__ == '__main__':
    main()
