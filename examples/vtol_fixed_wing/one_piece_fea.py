"""Small-strain, linear-elastic tetrahedral FEA of the one-piece PA12 chassis.

PowerShell: set PYTHONPATH to .venv/cad-deps if using local Gmsh, set
OPENBLAS_NUM_THREADS=1, and run this script with the GenPack Python and -B.
Use --self-test for analytical checks and --self-test-step to also exercise
the Gmsh/OpenCASCADE STEP import with a temporary solid. See --help for sizes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import scipy
from scipy import sparse
from scipy.sparse import csgraph, linalg


ROOT = Path(__file__).resolve().parents[2]
STEP = ROOT / 'models/vtol_fixed_wing/one_piece/micro_vtol_one_piece.step'
OUTPUT = STEP.with_name('structural.json')
YOUNG, POISSON, DENSITY = 1500.0, 0.39, 1.01
MASS, GRAVITY = 0.070, 9.80665
MAX_TETS = 450_000
DIRECT_DOFS = 100_000
MOTOR_NAMES = ('front_negative_y', 'front_positive_y', 'rear_negative_y', 'rear_positive_y')
CASE_DATA = (
    ('symmetric_3g', 3, (.25, .25, .25, .25)),
    ('front_heavy_2g', 2, (.35, .35, .15, .15)),
    ('diagonal_2g', 2, (.40, .10, .10, .40)),
)
FACE_VERTICES = np.array(((1, 2, 3), (0, 2, 3), (0, 1, 3), (0, 1, 2)))
EDGES = np.array(((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)))


@dataclass
class Mesh:
    points: np.ndarray
    tets: np.ndarray


@dataclass
class Footprint:
    name: str
    polygon: np.ndarray
    z: float
    search_mm: float
    direction: int
    min_area_mm2: float
    plane_band_mm: float = 0.35


@dataclass
class Patch:
    name: str
    nodes: np.ndarray
    weights_mm2: np.ndarray
    details: dict

    def force(self, node_count, vector):
        force = np.zeros((node_count, 3))
        force[self.nodes] = (self.weights_mm2 / self.details['area_mm2'])[:, None] * vector
        return force

    def mean(self, field):
        return np.average(field[self.nodes], axis=0, weights=self.weights_mm2)


def log(message):
    print(message, file=sys.stderr, flush=True)


def circle(x, y, radius):
    angles = np.arange(48) * (2 * np.pi / 48)
    return np.column_stack((x + radius * np.cos(angles), y + radius * np.sin(angles)))


def rectangle(x, y, half_x, half_y):
    return np.array(((x-half_x, y-half_y), (x+half_x, y-half_y),
                     (x+half_x, y+half_y), (x-half_x, y+half_y)))


def chassis_footprints(tail=False):
    centers = ((-18, -52), (-18, 52), (51, -52), (51, 52))
    motors = [Footprint(name, circle(x, y, 5.5), 10.9, 1.6, 1, 12)
              for name, (x, y) in zip(MOTOR_NAMES, centers)]
    supports = [Footprint(name, rectangle(x, 0, 3, 5), -16, 3, -1, 5)
                for name, x in (('front_cradle', 12), ('rear_cradle', 28))]
    tail_patch = Footprint('tail', circle(143, 0, 5), 7.5, 7, 1, 8) if tail else None
    return motors, supports, tail_patch


def import_gmsh():
    try:
        import gmsh
    except (ImportError, OSError, TypeError) as error:
        raise RuntimeError('Gmsh Python bindings/DLL unavailable. Install gmsh in the local CAD '
                           'dependency directory and add it to PYTHONPATH. With a Windows target install, '
                           'ensure the wheel\'s DLL is next to gmsh.py or under its lib directory.') from error
    return gmsh


def mesh_step(path, size_mm, footprints, max_tets, algorithm=1):
    gmsh = import_gmsh()
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        for option, value in {'General.Terminal': 0, 'General.NumThreads': 1, 'Mesh.Algorithm3D': algorithm,
                              'Mesh.Algorithm': 6,
                              'Mesh.MeshSizeMin': min(0.3, size_mm / 4), 'Mesh.MeshSizeMax': size_mm,
                              'Mesh.MeshSizeFromPoints': 0, 'Mesh.MeshSizeFromCurvature': 16,
                              'Mesh.MeshSizeExtendFromBoundary': 0, 'Mesh.ElementOrder': 1,
                              'Mesh.Optimize': 1, 'Mesh.RandomSeed': 1}.items():
            gmsh.option.setNumber(option, value)
        gmsh.option.setString('Geometry.OCCTargetUnit', 'MM')
        gmsh.model.add('step_solid')
        gmsh.model.occ.importShapes(str(path), highestDimOnly=True)
        gmsh.model.occ.synchronize()
        solids = gmsh.model.getEntities(3)
        if len(solids) != 1:
            raise ValueError(f'Expected one fused STEP solid; found {len(solids)} volume entities.')
        volume = gmsh.model.occ.getMass(*solids[0])
        fields = []
        for footprint in footprints:
            lower = footprint.polygon.min(axis=0) - 1
            upper = footprint.polygon.max(axis=0) + 1
            field = gmsh.model.mesh.field.add('Box')
            options = {'VIn': min(1.5, size_mm * .38), 'VOut': size_mm, 'Thickness': 3,
                       'XMin': lower[0], 'XMax': upper[0], 'YMin': lower[1], 'YMax': upper[1],
                       'ZMin': footprint.z - footprint.search_mm - 1,
                       'ZMax': footprint.z + footprint.search_mm + 1}
            for key, value in options.items():
                gmsh.model.mesh.field.setNumber(field, key, value)
            fields.append(field)
        if fields:
            field = gmsh.model.mesh.field.add('Min')
            gmsh.model.mesh.field.setNumbers(field, 'FieldsList', fields)
            gmsh.model.mesh.field.setAsBackgroundMesh(field)
        gmsh.model.mesh.generate(3)
        types, element_tags, corner_tags = gmsh.model.mesh.getElements(3, solids[0][1])
        if list(types) != [4] or not len(element_tags[0]):
            raise ValueError(f'Expected only linear four-node tetrahedra; got Gmsh types {list(types)}.')
        count = len(element_tags[0])
        if count > max_tets:
            raise ValueError(f'Generated {count:,} tetrahedra, exceeding --max-tets {max_tets:,}; '
                             'increase the requested mesh size or explicitly raise the cap.')
        node_tags, coords, _ = gmsh.model.mesh.getNodes()
        used, inverse = np.unique(corner_tags[0], return_inverse=True)
        order = np.argsort(node_tags)
        positions = np.searchsorted(node_tags[order], used)
        if np.any(positions >= len(order)) or not np.array_equal(node_tags[order[positions]], used):
            raise ValueError('Gmsh connectivity references a missing node.')
        mesh = Mesh(np.asarray(coords).reshape(-1, 3)[order[positions]], inverse.reshape(-1, 4).astype(np.int32))
        cad_bounds = np.asarray(gmsh.model.getBoundingBox(*solids[0])).reshape(2, 3).tolist()
        return mesh, {'gmsh': gmsh.__version__, 'cad_volume_mm3': volume, 'cad_bounds_mm': cad_bounds}
    finally:
        gmsh.finalize()


def exterior_faces(mesh):
    if len(mesh.tets) == 0:
        raise ValueError('Empty tetrahedral mesh.')
    faces = mesh.tets[:, FACE_VERTICES].reshape(-1, 3)
    keys = np.sort(faces, axis=1)
    order = np.lexsort((keys[:, 2], keys[:, 1], keys[:, 0]))
    ordered = keys[order]
    same = (ordered[1:] == ordered[:-1]).all(axis=1)
    if np.any(same[:-1] & same[1:]):
        raise ValueError('Non-manifold tetrahedral face: more than two incident elements.')
    pairs = np.flatnonzero(same)
    left, right = order[pairs] // 4, order[pairs + 1] // 4
    graph = sparse.coo_matrix((np.ones(len(left), dtype=np.int8), (left, right)),
                              shape=(len(mesh.tets),) * 2).tocsr()
    if csgraph.connected_components(graph, directed=False, return_labels=False) != 1:
        raise ValueError('Tetrahedra do not make a single face-connected solid.')
    surface = order[~(np.r_[same, False] | np.r_[False, same])]
    triangles = faces[surface]
    opposite = mesh.points[mesh.tets[surface // 4, surface % 4]]
    vertices = mesh.points[triangles]
    normals = np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
    flip = np.einsum('ij,ij->i', normals, opposite - vertices[:, 0]) > 0
    normals[flip] *= -1
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    return triangles, vertices, normals


def compact_surface(mesh):
    triangles, vertices, normals = exterior_faces(mesh)
    cross = np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
    flipped = np.einsum('ij,ij->i', cross, normals) < 0
    triangles[flipped] = triangles[flipped][:, (0, 2, 1)]
    nodes, indices = np.unique(triangles, return_inverse=True)
    return nodes, indices.reshape(-1, 3).astype(np.int32)


def clip_triangle(vertices, polygon):
    def clip(values, distances):
        result = []
        for index in range(len(values)):
            old_value, new_value = values[index - 1], values[index]
            old_dist, new_dist = distances[index - 1], distances[index]
            if (old_dist >= 0) != (new_dist >= 0):
                result.append(old_value + (new_value - old_value) * (old_dist / (old_dist - new_dist)))
            if new_dist >= 0:
                result.append(new_value)
        return np.asarray(result)

    weights = np.eye(3)
    for index, begin in enumerate(polygon):
        edge = polygon[(index + 1) % len(polygon)] - begin
        offset = (weights @ vertices)[:, :2] - begin
        distances = edge[0] * offset[:, 1] - edge[1] * offset[:, 0]
        if np.any(distances < 0):
            weights = clip(weights, distances)
            if len(weights) < 3:
                return np.zeros(3), np.empty((0, 3))
    points = weights @ vertices
    sub_areas = .5 * np.linalg.norm(np.cross(points[1:-1] - points[0], points[2:] - points[0]), axis=1)
    nodal_integral = sub_areas @ ((weights[0] + weights[1:-1] + weights[2:]) / 3)
    return nodal_integral, points


def bounds(points):
    return np.array((points.min(axis=0), points.max(axis=0))).tolist()


def locate_patch(mesh, surface, spec):
    triangles, vertices, normals = surface
    lower, upper = spec.polygon.min(axis=0), spec.polygon.max(axis=0)
    levels = vertices[:, :, 2].mean(axis=1)
    keep = ((normals[:, 2] * spec.direction > .65) & (abs(levels - spec.z) <= spec.search_mm)
            & (np.ptp(vertices[:, :, 2], axis=1) <= spec.plane_band_mm)
            & (vertices[:, :, :2].max(axis=1) >= lower).all(axis=1)
            & (vertices[:, :, :2].min(axis=1) <= upper).all(axis=1))
    candidates = []
    for index in np.flatnonzero(keep):
        nodal_integral, clipped = clip_triangle(vertices[index], spec.polygon)
        if nodal_integral.sum() > 1e-5:
            candidates.append((int(index), nodal_integral, clipped))
    if not candidates:
        raise ValueError(f'{spec.name}: no near-horizontal exterior facets overlap XY bounds '
                         f'{[lower.tolist(), upper.tolist()]} at Z={spec.z:g}±{spec.search_mm:g} mm.')
    candidates.sort(key=lambda item: -spec.direction * levels[item[0]])
    indices = np.asarray([item[0] for item in candidates])
    ordered_levels = -spec.direction * levels[indices]
    areas = np.asarray([item[1].sum() for item in candidates])
    first = np.searchsorted(ordered_levels, ordered_levels - spec.plane_band_mm)
    last = np.searchsorted(ordered_levels, ordered_levels + spec.plane_band_mm, side='right')
    cumulative = np.r_[0, areas.cumsum()]
    band_areas = cumulative[last] - cumulative[first]
    supported = np.flatnonzero(band_areas >= spec.min_area_mm2)
    if not len(supported):
        raise ValueError(f'{spec.name}: best face band has {band_areas.max():.3f} '
                         f'mm², below required {spec.min_area_mm2:g} mm² near nominal Z={spec.z:g} mm.')
    selected = supported[0]
    entries = candidates[first[selected]:last[selected]]
    raw_nodes = triangles[[entry[0] for entry in entries]].ravel()
    nodes, mapping = np.unique(raw_nodes, return_inverse=True)
    weights = np.bincount(mapping, weights=np.concatenate([entry[1] for entry in entries]))
    clipped_bounds = bounds(np.vstack([entry[2] for entry in entries]))
    centroid = np.average(mesh.points[nodes], axis=0, weights=weights)
    area = float(weights.sum())
    if len(entries) < 2 or len(nodes) < 4 or np.max(weights) >= .7 * area:
        raise ValueError(f'{spec.name}: patch resolution too low ({len(entries)} facets, {len(nodes)} nodes).')
    details = {'area_mm2': area, 'triangle_count': len(entries), 'node_count': len(nodes),
               'clipped_bounds_mm': clipped_bounds, 'participating_node_bounds_mm': bounds(mesh.points[nodes]),
               'xy_footprint_bounds_mm': [lower.tolist(), upper.tolist()], 'selected_seed_z_mm': float(levels[indices[selected]]),
               'centroid_mm': centroid.tolist(), 'nominal_z_mm': spec.z, 'z_search_half_width_mm': spec.search_mm,
               'facet_z_band_from_seed_mm': spec.plane_band_mm, 'minimum_area_mm2': spec.min_area_mm2,
               'max_nodal_weight_fraction': float(weights.max() / area)}
    log(f'  {spec.name}: {area:.2f} mm², {len(entries)} faces/{len(nodes)} nodes, '
        f'XYZ bounds {np.round(clipped_bounds, 2).tolist()} mm')
    return Patch(spec.name, nodes, weights, details)


def patch_from_triangles(mesh, name, triangles):
    vertices = mesh.points[triangles]
    areas = .5 * np.linalg.norm(np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0]), axis=1)
    nodes, mapping = np.unique(triangles.ravel(), return_inverse=True)
    weights = np.bincount(mapping, weights=np.repeat(areas / 3, 3))
    return Patch(name, nodes, weights, {'area_mm2': float(weights.sum())})


def elasticity_matrix():
    shear = YOUNG / (2 * (1 + POISSON))
    lame = YOUNG * POISSON / ((1 + POISSON) * (1 - 2 * POISSON))
    matrix = np.diag([2 * shear] * 3 + [shear] * 3)
    matrix[:3, :3] += lame
    return matrix


def element_geometry(mesh):
    vertices = mesh.points[mesh.tets]
    jacobian = vertices[:, 1:] - vertices[:, :1]
    determinants = np.linalg.det(jacobian)
    edge_sq_sum = np.square(vertices[:, EDGES[:, 0]] - vertices[:, EDGES[:, 1]]).sum(axis=(1, 2))
    volumes = np.abs(determinants) / 6
    quality = 12 * (3 * volumes) ** (2 / 3) / edge_sq_sum
    if not np.isfinite(quality).all() or quality.min() < 1e-5:
        raise ValueError(f'Degenerate or nearly collapsed tetrahedron; min mean-ratio={quality.min():.3e}.')
    gradients = np.empty((len(vertices), 4, 3))
    gradients[:, 1:] = np.linalg.inv(jacobian).transpose(0, 2, 1)
    gradients[:, 0] = -gradients[:, 1:].sum(axis=1)
    return gradients, volumes, quality


def strain_matrix(gradients):
    matrix = np.zeros((len(gradients), 6, 12))
    matrix[:, 0, 0::3] = gradients[:, :, 0]
    matrix[:, 1, 1::3] = gradients[:, :, 1]
    matrix[:, 2, 2::3] = gradients[:, :, 2]
    matrix[:, 3, 0::3] = gradients[:, :, 1]
    matrix[:, 3, 1::3] = gradients[:, :, 0]
    matrix[:, 4, 1::3] = gradients[:, :, 2]
    matrix[:, 4, 2::3] = gradients[:, :, 1]
    matrix[:, 5, 0::3] = gradients[:, :, 2]
    matrix[:, 5, 2::3] = gradients[:, :, 0]
    return matrix


def assemble(mesh, gradients, volumes, constitutive):
    ndof = 3 * len(mesh.points)
    stiffness = sparse.csr_matrix((ndof, ndof))
    for start in range(0, len(mesh.tets), 24_000):
        part = slice(start, start + 24_000)
        strain = strain_matrix(gradients[part])
        element = (strain.transpose(0, 2, 1) @ (constitutive @ strain)) * volumes[part, None, None]
        dofs = (3 * mesh.tets[part, :, None] + np.arange(3, dtype=np.int32)).reshape(-1, 12)
        rows = np.broadcast_to(dofs[:, :, None], element.shape).ravel()
        cols = np.broadcast_to(dofs[:, None, :], element.shape).ravel()
        stiffness += sparse.coo_matrix((element.ravel(), (rows, cols)), shape=(ndof, ndof)).tocsr()
    return stiffness


def volume_percentile(values, volumes, fraction):
    sort = np.argsort(values)
    accumulated = np.cumsum(volumes[sort])
    return float(values[sort[np.searchsorted(accumulated, fraction * accumulated[-1])]])


def factor_cholesky(stiffness):
    try:
        from cvxopt import cholmod, matrix, spmatrix
    except ImportError as error:
        raise RuntimeError('Install cvxopt with CHOLMOD in the Python environment used to run the solver.') from error

    lower = sparse.tril(stiffness, format='coo')
    lower.eliminate_zeros()
    system = spmatrix(matrix(lower.data), matrix(lower.row.astype(np.int64), tc='i'),
                      matrix(lower.col.astype(np.int64), tc='i'), size=stiffness.shape)
    factor = cholmod.symbolic(system, uplo='L')
    try:
        cholmod.numeric(system, factor)
    except ArithmeticError as error:
        raise ValueError('CHOLMOD could not factor the constrained stiffness; check mesh and supports.') from error

    def solve(rhs):
        result = matrix(rhs)
        cholmod.solve(factor, result)
        array = np.asarray(result)
        return array.ravel() if np.ndim(rhs) == 1 else array

    return solve


class Elasticity:
    def __init__(self, mesh, fixed_dofs, direct_dofs=DIRECT_DOFS, cg_maxiter=12_000, *,
                 system=None, cholesky=False):
        self.mesh = mesh
        self.fixed = np.unique(fixed_dofs)
        self.free = np.setdiff1d(np.arange(3 * len(mesh.points)), self.fixed)
        if len(self.fixed) < 6 or not len(self.free):
            raise ValueError('Invalid fixture: need rigid-body restraints and a nonempty free DOF set.')
        fixture_pts = mesh.points[self.fixed // 3]
        relative = fixture_pts - fixture_pts.mean(axis=0)
        rigid = np.hstack((np.eye(3)[self.fixed % 3], np.cross(relative, np.eye(3)[self.fixed % 3])))
        if np.linalg.matrix_rank(rigid) != 6:
            raise ValueError('Fixture does not restrain all six rigid-body modes.')
        if system is None:
            system = prepare_elasticity(mesh)
        self.gradients, self.volumes, self.quality, self.constitutive, self.stiffness = system
        self.reduced = self.stiffness[self.free][:, self.free].tocsr()
        self.cg_maxiter = cg_maxiter
        self.method = ('CHOLMOD sparse Cholesky' if cholesky else 'SuperLU sparse direct' if len(self.free) <= direct_dofs
                       else 'CG with Jacobi preconditioner')
        log(f'  {len(mesh.points):,} nodes, {len(mesh.tets):,} tets, {len(self.free):,} free DOFs; {self.method}')
        if cholesky:
            self.direct = factor_cholesky(self.reduced)
            self.preconditioner = None
        elif len(self.free) <= direct_dofs:
            self.direct = linalg.splu(self.reduced.tocsc()).solve
            self.preconditioner = None
        else:
            self.direct = None
            diagonal = self.reduced.diagonal()
            if np.any(diagonal <= 0):
                raise ValueError('Nonpositive stiffness diagonal.')
            self.preconditioner = linalg.LinearOperator(self.reduced.shape, matvec=lambda vector: vector / diagonal)

    def solve(self, applied):
        rhs = applied.ravel()[self.free]
        rhs_norm = np.linalg.norm(rhs)
        if rhs_norm <= 0 or np.any(applied.ravel()[self.fixed]):
            raise ValueError('Need nonzero loading on free DOFs and no applied nodal forces at fixed DOFs.')
        dof_displacement = np.zeros(applied.size)
        iterations = 0

        def count(_):
            nonlocal iterations
            iterations += 1

        if self.direct is not None:
            displacement = self.direct(rhs)
        else:
            displacement, info = linalg.cg(self.reduced, rhs, M=self.preconditioner, rtol=5e-9,
                                           atol=0, maxiter=self.cg_maxiter, callback=count)
            if info:
                raise ValueError(f'CG did not converge (info={info}, iter={iterations}); use a coarser '
                                 'mesh, adjust --cg-maxiter or raise --direct-dofs if memory permits.')
        dof_displacement[self.free] = displacement
        residual = self.stiffness @ dof_displacement - applied.ravel()
        free_residual = np.linalg.norm(residual[self.free]) / rhs_norm
        if not np.isfinite(free_residual) or free_residual > 1e-7:
            raise ValueError(f'Free residual {free_residual:.3e} exceeds 1e-7 of applied nodal force L2 norm.')
        reaction = np.zeros_like(residual)
        reaction[self.fixed] = residual[self.fixed]
        return dof_displacement.reshape(-1, 3), reaction.reshape(-1, 3), free_residual, iterations

    def stresses(self, displacement):
        stress = np.empty((len(self.mesh.tets), 6))
        for start in range(0, len(self.mesh.tets), 48_000):
            part = slice(start, start + 48_000)
            nodal = displacement[self.mesh.tets[part]].reshape(-1, 12, 1)
            strain = (strain_matrix(self.gradients[part]) @ nodal)[:, :, 0]
            stress[part] = strain @ self.constitutive.T
        return stress


def prepare_elasticity(mesh):
    gradients, volumes, quality = element_geometry(mesh)
    constitutive = elasticity_matrix()
    return gradients, volumes, quality, constitutive, assemble(mesh, gradients, volumes, constitutive)


def von_mises(stress):
    xx, yy, zz, xy, yz, zx = stress.T
    return np.sqrt(.5 * ((xx - yy)**2 + (yy - zz)**2 + (zz - xx)**2) + 3 * (xy**2 + yz**2 + zx**2))


def fixed_xyz(nodes):
    return (3 * nodes[:, None] + np.arange(3)).ravel()


def roll_angle(negative, positive, displacement, points):
    original = positive.mean(points) - negative.mean(points)
    current = original + positive.mean(displacement) - negative.mean(displacement)
    return math.degrees(math.atan2(current[2], current[1]) - math.atan2(original[2], original[1]))


def evaluate(solver, applied, motors, supports):
    points = solver.mesh.points
    displacement, reaction, residual, iterations = solver.solve(applied)
    stress = von_mises(solver.stresses(displacement))
    magnitude = np.linalg.norm(displacement, axis=1)
    peak_displacement, peak_stress = np.argmax(magnitude), np.argmax(stress)
    origin = np.zeros(3)
    force_scale = np.linalg.norm(applied, axis=1).sum()
    moment_scale = force_scale * np.linalg.norm(points - origin, axis=1).max()
    applied_moment = np.cross(points - origin, applied).sum(axis=0)
    reaction_moment = np.cross(points - origin, reaction).sum(axis=0)
    force_error = applied.sum(axis=0) + reaction.sum(axis=0)
    moment_error = applied_moment + reaction_moment
    errors = np.array([np.linalg.norm(force_error) / force_scale, np.linalg.norm(moment_error) / moment_scale])
    if not np.isfinite(errors).all() or errors.max() > 5e-6:
        raise ValueError(f'Reaction equilibrium failed: relative force/moment errors {errors.tolist()} exceed 5e-6.')
    front_roll = roll_angle(*motors[:2], displacement, points)
    rear_roll = roll_angle(*motors[2:], displacement, points)
    fixtures = {}
    for support in supports:
        fixtures[support.name] = {'force_N': reaction[support.nodes].sum(axis=0).tolist(),
                                  'moment_about_origin_Nmm': np.cross(points[support.nodes] - origin,
                                                                      reaction[support.nodes]).sum(axis=0).tolist()}
    return {
        'max_displacement_mm': float(magnitude[peak_displacement]),
        'max_displacement_location_mm': points[peak_displacement].tolist(),
        'motor_pad_area_weighted_mean_displacement_mm': {patch.name: patch.mean(displacement).tolist()
                                                         for patch in motors},
        'front_motor_pair_roll_deg': front_roll, 'rear_motor_pair_roll_deg': rear_roll,
        'front_minus_rear_roll_deg': front_roll - rear_roll,
        'peak_element_von_mises_MPa': float(stress[peak_stress]),
        'peak_stress_element_centroid_mm': points[solver.mesh.tets[peak_stress]].mean(axis=0).tolist(),
        'volume_weighted_p99_von_mises_MPa': volume_percentile(stress, solver.volumes, .99),
        'applied_force_N': applied.sum(axis=0).tolist(), 'applied_moment_about_origin_Nmm': applied_moment.tolist(),
        'fixture_reaction_force_N': reaction.sum(axis=0).tolist(),
        'fixture_reaction_moment_about_origin_Nmm': reaction_moment.tolist(), 'by_fixture': fixtures,
        'moment_origin_mm': origin.tolist(), 'force_balance_error_N': force_error.tolist(),
        'moment_balance_error_Nmm': moment_error.tolist(), 'relative_force_balance_error': float(errors[0]),
        'relative_moment_balance_error': float(errors[1]), 'relative_free_residual_l2': float(residual),
        'cg_iterations': iterations if solver.direct is None else None,
        'strain_energy_Nmm': float(.5 * np.sum(applied * displacement)),
    }


def analyze(step, size_mm, args):
    motor_specs, support_specs, tail_spec = chassis_footprints(args.tail_force_newtons is not None)
    specs = motor_specs + support_specs + ([tail_spec] if tail_spec else [])
    log(f'Meshing exact STEP at requested maximum size {size_mm:g} mm...')
    mesh, mesh_info = mesh_step(step, size_mm, specs, args.max_tets)
    surface = exterior_faces(mesh)
    patches = {spec.name: locate_patch(mesh, surface, spec) for spec in specs}
    motors = [patches[spec.name] for spec in motor_specs]
    supports = [patches[spec.name] for spec in support_specs]
    participating = np.concatenate([patch.nodes for patch in patches.values()])
    if len(np.unique(participating)) != len(participating):
        raise ValueError('Fixture and load patches must be disjoint at the node level; refine the mesh.')
    fixed_nodes = np.concatenate([patch.nodes for patch in supports])
    solver = Elasticity(mesh, fixed_xyz(fixed_nodes), args.direct_dofs, args.cg_maxiter)
    fem_volume = float(solver.volumes.sum())
    volume_error = abs(fem_volume / mesh_info['cad_volume_mm3'] - 1)
    if volume_error > .08:
        raise ValueError(f'Tetrahedral mesh volume differs from the STEP solid by {volume_error:.1%}; refine.')
    cases = {}
    loads = [(name, [(motor, MASS * GRAVITY * acceleration * fraction) for motor, fraction in zip(motors, split)])
             for name, acceleration, split in CASE_DATA]
    if tail_spec:
        loads.append(('tail_downward', [(patches[tail_spec.name], -args.tail_force_newtons)]))
    for name, patch_forces in loads:
        applied = np.zeros_like(mesh.points)
        for patch, force in patch_forces:
            applied += patch.force(len(mesh.points), (0, 0, force))
        cases[name] = {'patch_z_forces_N': {patch.name: force for patch, force in patch_forces},
                       **evaluate(solver, applied, motors, supports)}
        result = cases[name]
        log(f'  {name}: {result["max_displacement_mm"]:.5g} mm max U, '
            f'{result["volume_weighted_p99_von_mises_MPa"]:.5g} MPa P99, '
            f'{result["front_minus_rear_roll_deg"]:.5g}° front minus rear roll')
    mesh_info.update({'requested_global_max_size_mm': size_mm, 'node_count': len(mesh.points),
                      'tetra_count': len(mesh.tets), 'boundary_face_count': len(surface[0]),
                      'mesh_bounds_mm': bounds(mesh.points), 'mesh_volume_mm3': fem_volume,
                      'mesh_relative_volume_error': volume_error, 'cad_pa12_mass_g': mesh_info['cad_volume_mm3'] * DENSITY / 1000,
                      'fixed_node_count': len(fixed_nodes), 'free_dof_count': len(solver.free),
                      'solver': solver.method, 'min_tet_mean_ratio': float(solver.quality.min()),
                      'p01_tet_mean_ratio': float(np.quantile(solver.quality, .01)),
                      'mean_tet_mean_ratio': float(solver.quality.mean())})
    return {'mesh': mesh_info, 'patches': {name: patch.details for name, patch in patches.items()}, 'cases': cases}


def convergence(coarse, fine):
    targets = {'max_displacement_mm': (.12, 1e-5), 'volume_weighted_p99_von_mises_MPa': (.20, 1e-5),
               'front_minus_rear_roll_deg': (.20, .02)}
    report = {}
    for name, refined in fine['cases'].items():
        baseline = coarse['cases'][name]
        metrics = {}
        for key, (relative, floor) in targets.items():
            difference = abs(baseline[key] - refined[key])
            scale = abs(refined[key])
            limit = max(relative * scale, floor)
            metrics[key] = {'coarse': baseline[key], 'fine': refined[key], 'abs_change': difference,
                            'rel_change_to_fine': difference / scale if scale > 1e-12 else None,
                            'comparison_limit': limit, 'within_target': difference <= limit}
        pad_key = 'motor_pad_area_weighted_mean_displacement_mm'
        delta = np.asarray(list(refined[pad_key].values())) - np.asarray(list(baseline[pad_key].values()))
        pad_deltas = np.linalg.norm(delta, axis=1)
        pad_limit = max(.12 * refined['max_displacement_mm'], 1e-5)
        metrics[pad_key] = {'abs_change_by_pad_mm': dict(zip(refined[pad_key], pad_deltas.tolist())),
                            'comparison_limit_mm': pad_limit, 'within_target': bool(pad_deltas.max() <= pad_limit)}
        peak_key = 'peak_element_von_mises_MPa'
        report[name] = {'within_targets': all(metric['within_target'] for metric in metrics.values()),
                        'metrics': metrics, 'peak_von_mises_MPa_diagnostic_only': [baseline[peak_key], refined[peak_key]]}
    fine_has_more = fine['mesh']['tetra_count'] > coarse['mesh']['tetra_count']
    return {'status': 'comparison_available' if fine_has_more else 'refinement_not_demonstrated',
            'fine_has_more_tetrahedra': fine_has_more,
            'all_cases_within_targets': fine_has_more and all(case['within_targets'] for case in report.values()),
            'cases': report,
            'interpretation': 'Two-mesh sensitivity targets, not design allowables or proof of asymptotic convergence.'}


def synthetic_box(length, width, height, divisions):
    axes = [np.linspace(0, extent, count + 1) for extent, count in zip((length, width, height), divisions)]
    points = np.stack(np.meshgrid(*axes, indexing='ij'), axis=-1).reshape(-1, 3)
    ids = np.arange(len(points), dtype=np.int32).reshape(*(count + 1 for count in divisions))
    offsets = ((0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0),
               (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1))
    cells = np.stack([ids[x:x+divisions[0], y:y+divisions[1], z:z+divisions[2]].ravel()
                      for x, y, z in offsets], axis=-1)
    patterns = np.array(((0, 1, 3, 7), (0, 1, 5, 7), (0, 2, 3, 7),
                         (0, 2, 6, 7), (0, 4, 5, 7), (0, 4, 6, 7)))
    return Mesh(points, cells[:, patterns].reshape(-1, 4))


def test_axial(mesh, direct_dofs):
    points = mesh.points
    upper = points.max(axis=0)
    length, width, height = upper
    triangles, vertices, _ = exterior_faces(mesh)
    loaded = patch_from_triangles(mesh, 'axial_end', triangles[np.isclose(vertices[:, :, 0], length).all(axis=1)])
    origin = np.flatnonzero(np.linalg.norm(points, axis=1) < 1e-8)[0]
    y_corner = np.flatnonzero(np.linalg.norm(points - [0, width, 0], axis=1) < 1e-8)[0]
    x_plane = np.flatnonzero(np.isclose(points[:, 0], 0))
    fixed = np.r_[3 * x_plane, 3 * origin + 1, 3 * origin + 2, 3 * y_corner + 2]
    axial_force = 4.0
    applied = loaded.force(len(points), (axial_force, 0, 0))
    solver = Elasticity(mesh, fixed, direct_dofs)
    result, reaction, residual, _ = solver.solve(applied)
    axial_stress = axial_force / (width * height)
    expected = points * np.array([1, -POISSON, -POISSON]) * axial_stress / YOUNG
    displacement_error = np.max(abs(result - expected)) / np.max(abs(expected))
    stress_error = np.max(abs(solver.stresses(result) - [axial_stress, 0, 0, 0, 0, 0])) / axial_stress
    reaction_error = np.linalg.norm(reaction.sum(axis=0) + applied.sum(axis=0)) / axial_force
    moment_error = np.linalg.norm(np.cross(points, reaction + applied).sum(axis=0)) / (axial_force * length)
    if max(displacement_error, stress_error, reaction_error, moment_error) > 1e-6:
        raise ValueError('Analytical axial patch check failed.')
    return {'displacement_rel_linf': float(displacement_error), 'stress_rel_linf': float(stress_error),
            'force_balance_rel': float(reaction_error), 'moment_balance_rel': float(moment_error),
            'free_residual_rel': float(residual)}


def test_bending(mesh):
    length, width, height = mesh.points.max(axis=0)
    surface = exterior_faces(mesh)
    footprint = Footprint('tip_traction', rectangle(length - width / 4, width / 2, width / 4, width / 4),
                          height, .1, 1, .1)
    pad = locate_patch(mesh, surface, footprint)
    force = .3
    applied = pad.force(len(mesh.points), (0, 0, -force))
    area_expected = width * width / 4
    x_load = length - width / 4
    if not np.isclose(pad.details['area_mm2'], area_expected) or not np.isclose(pad.mean(mesh.points)[0], x_load):
        raise ValueError('Clipped traction area or first moment is incorrect.')
    fixture = np.flatnonzero(np.isclose(mesh.points[:, 0], 0))
    solver = Elasticity(mesh, fixed_xyz(fixture))
    result, reaction, residual, _ = solver.solve(applied)
    tip = np.flatnonzero(np.isclose(mesh.points[:, 0], length))
    actual = -result[tip, 2].mean()
    inertia = width * height**3 / 12
    load_location_variance = (width / 2)**2 / 12
    expected = force * (3 * length * (x_load**2 + load_location_variance)
                        - (x_load**3 + 3 * x_load * load_location_variance)) / (6 * YOUNG * inertia)
    force_error = np.linalg.norm(reaction.sum(axis=0) + applied.sum(axis=0)) / force
    moment_error = np.linalg.norm(np.cross(mesh.points, reaction + applied).sum(axis=0)) / (force * length)
    if max(force_error, moment_error) > 1e-7:
        raise ValueError('Cantilever force or moment balance failed.')
    return {'tip_FE_mm': float(actual), 'tip_Euler_Bernoulli_mm': expected,
            'tip_relative_error': float(abs(actual / expected - 1)), 'force_balance_rel': float(force_error),
            'moment_balance_rel': float(moment_error), 'free_residual_rel': float(residual)}


def self_test(with_step):
    box = synthetic_box(8, 3, 2, (5, 4, 3))
    results = {'axial_direct': test_axial(box, 40_000), 'axial_cg': test_axial(box, 0)}
    shape = (48, 4, 4)
    coarse = test_bending(synthetic_box(*shape, (28, 5, 5)))
    fine = test_bending(synthetic_box(*shape, (56, 9, 9)))
    if not fine['tip_relative_error'] < min(coarse['tip_relative_error'], .12):
        raise ValueError(f'Cantilever failed refinement check: coarse {coarse}, fine {fine}.')
    results.update({'cantilever_coarse': coarse, 'cantilever_fine': fine})
    if with_step:
        gmsh = import_gmsh()
        with tempfile.TemporaryDirectory(prefix='one-piece-fea-') as directory:
            path = Path(directory) / 'cantilever.step'
            gmsh.initialize(readConfigFiles=False, interruptible=False)
            try:
                gmsh.option.setNumber('General.Terminal', 0)
                gmsh.model.add('cantilever')
                gmsh.model.occ.addBox(0, 0, 0, *shape)
                gmsh.model.occ.synchronize()
                gmsh.write(str(path))
            finally:
                gmsh.finalize()
            places = [Footprint('tip_traction', rectangle(47, 2, 1, 1), 4, .1, 1, .1)]
            mesh, info = mesh_step(path, .65, places, MAX_TETS)
            if not np.isclose(info['cad_volume_mm3'], np.prod(shape)):
                raise ValueError('Wrong CAD volume or units after STEP import.')
            results['step_axial'] = test_axial(mesh, 40_000)
            results['step_cantilever'] = test_bending(mesh)
            if results['step_cantilever']['tip_relative_error'] > .13:
                raise ValueError(f'STEP cantilever differs from the beam estimate: {results["step_cantilever"]}.')
            results['step_tetra_count'] = len(mesh.tets)
            results['step_gmsh'] = info['gmsh']
    print(json.dumps(results, indent=2, allow_nan=False))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--step', type=Path, default=STEP, help='single fused solid STEP file')
    parser.add_argument('--output', type=Path, default=OUTPUT, help='JSON output path')
    parser.add_argument('--coarse', type=float, default=4.0, metavar='MM', help='coarse global mesh size (default 4 mm)')
    parser.add_argument('--fine', type=float, default=2.8, metavar='MM', help='fine global mesh size (default 2.8 mm)')
    single = parser.add_mutually_exclusive_group()
    single.add_argument('--mesh', '--mesh-mm', type=float, metavar='MM', help='run only one mesh of this global size')
    single.add_argument('--coarse-only', action='store_true', help='run only the coarse mesh')
    parser.add_argument('--tail-force-newtons', type=float, metavar='N', help='positive magnitude of optional separate downward force')
    parser.add_argument('--max-tets', type=int, default=MAX_TETS, help='limit tetrahedra entering FEA after meshing')
    parser.add_argument('--direct-dofs', type=int, default=DIRECT_DOFS,
                        help='use SuperLU up to this many free DOFs (default %(default)s; 0: force CG)')
    parser.add_argument('--cg-maxiter', type=int, default=12_000, help='maximum iterations per CG load case')
    tests = parser.add_mutually_exclusive_group()
    tests.add_argument('--self-test', action='store_true', help='analytical axial patch and bending tests; no Gmsh needed')
    tests.add_argument('--self-test-step', action='store_true', help='also test Gmsh exact STEP import and remeshing')
    args = parser.parse_args()
    for key in ('coarse', 'fine', 'mesh', 'tail_force_newtons'):
        value = getattr(args, key)
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error(f'--{key.replace("_", "-")} must be finite and positive')
    if args.mesh is None and not args.coarse_only and not 0 < args.fine < args.coarse:
        parser.error('--fine must be smaller than --coarse for a two-mesh run')
    if args.max_tets <= 0 or args.direct_dofs < 0 or args.cg_maxiter <= 0:
        parser.error('mesh/iteration limits must be positive and --direct-dofs may be zero')
    return args


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    args = parse_args()
    if args.self_test or args.self_test_step:
        self_test(args.self_test_step)
        return
    step = args.step.resolve(strict=True)
    output = args.output.resolve()
    if output.suffix.lower() != '.json' or output == step or (output.exists() and step.samefile(output)):
        raise ValueError('Output must be a .json file distinct from the source STEP.')
    digest = file_digest(step)
    sizes = [args.mesh] if args.mesh else [args.coarse] if args.coarse_only else [args.coarse, args.fine]
    mesh_results = [analyze(step, size, args) for size in sizes]
    if file_digest(step) != digest:
        raise ValueError('Source STEP changed during analysis; rerun on a stable file.')
    if step.is_relative_to(ROOT):
        step = step.relative_to(ROOT)
    report = {
        'schema_version': 1, 'source_step': step.as_posix(), 'source_step_sha256': digest,
        'coordinates': {'x': 'aft', 'y': 'span', 'z': 'up'},
        'units': {'force': 'N', 'length': 'mm', 'stress': 'MPa', 'mass': 'g unless suffixed kg', 'angles': 'deg'},
        'material': {'name': 'nominal SLS PA12', 'Young_MPa': YOUNG, 'Poisson_ratio': POISSON,
                     'density_g_per_cm3': DENSITY},
        'reference_aircraft_mass_kg': MASS, 'gravity_m_per_s2': GRAVITY,
        'method': {'elements': 'constant-strain four-node tetrahedra, full linear elasticity',
                   'traction': 'uniform vector traction over clipped exterior facets, consistent nodal forces',
                   'fixture': 'all XYZ displacement DOFs on nodes of two selected underside cradle patches fixed',
                   'p99': 'element volume-weighted von Mises percentile, including fixtures',
                   'reaction_checks': {'free_residual_relative_l2_limit': 1e-7, 'force_relative_limit': 5e-6,
                                       'moment_relative_limit': 5e-6},
                   'mesh_volume_relative_error_limit': .08,
                   'python': sys.version.split()[0], 'numpy': np.__version__, 'scipy': scipy.__version__},
        'limitations': [
            'Static linear elastic screening, not strength qualification; no yield or design allowable is assumed.',
            'Idealized perfectly fixed cradle; edge stress peaks are mesh-sensitive. P99 can miss small hot spots.',
            'Uniform isotropic nominal PA12; ignores build anisotropy, aging, defects and imperfections.',
            'No body gravity, inertial relief, rotor dynamics, assembly/contact, or distributed aerodynamic loads.',
            'Mass times g defines applied motor loads, not a self-equilibrated free-flight acceleration state.',
            'The screw holes are retained if present in the STEP; the model does not resolve fastener contact or preload.',
            'Four-node tetrahedra can be overly stiff in bending; check the two mesh results before comparing designs.',
        ],
        'motor_pad_reference': {'footprint_radius_mm': 5.5, 'nominal_top_z_mm': 10.9,
                                'nominal_screw_diameter_mm': 1.7, 'nominal_screw_xy_offsets_mm': [-3.3, 3.3]},
        'motor_cases': {name: {'reference_load_g': acceleration, 'fractions_by_motor': dict(zip(MOTOR_NAMES, split))}
                        for name, acceleration, split in CASE_DATA},
        'run_controls': {'max_tets_after_gmsh': args.max_tets, 'direct_dof_limit': args.direct_dofs,
                         'cg_maxiter': args.cg_maxiter, 'mesh_sizes_mm': sizes},
        'meshes': mesh_results,
        'convergence': convergence(*mesh_results) if len(mesh_results) == 2 else {'status': 'not_run_single_mesh'},
    }
    contents = json.dumps(report, indent=2, allow_nan=False) + '\n'
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=output.parent,
                                         delete=False, suffix='.tmp') as stream:
            temporary = Path(stream.name)
            stream.write(contents)
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    log(f'Wrote {output}')
    if len(mesh_results) == 2 and not report['convergence']['all_cases_within_targets']:
        log('Two-mesh sensitivity targets were not all met; see convergence in the JSON before using these values.')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        raise SystemExit(f'FEA error: {exc}') from exc
