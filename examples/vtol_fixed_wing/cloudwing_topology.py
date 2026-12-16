"""Optimize open-bottom pockets in the solid Cloudwing lift-motor arms."""

from itertools import product

import numpy as np
from scipy import ndimage, sparse
from shapely import Polygon, box, constrained_delaunay_triangles, contains_xy, get_parts, union_all
import trimesh

from carrera_case import LIFT_SEAT_Z_MM
from landing_mesh import HEX_OFFSETS, sample_refined_cells
from one_piece_fea import elasticity_matrix, factor_cholesky
from topology import optimality_update


SPACING = .75
RECHECK_SPACING = .60
FILTER_MM = 1.65
TARGET = .57
ROOF_MM = 1.8
ROUND_MM = .95
COMPLIANCE_LIMIT = 1.22
CASES = {'vertical': (0., 0., 1.45, 0.), 'side_and_torque': (0., .42, .92, 6.),
         'drag_and_reverse_torque': (-.46, 0., .72, -6.)}


def ceiling(station):
    return 5.55 - .051 * (station - 8.)


def brick_stiffness(spacing):
    signs = 2 * HEX_OFFSETS - 1
    stiffness = np.zeros((24, 24))
    gauss = 1 / np.sqrt(3)
    material = elasticity_matrix()
    for point in product((-gauss, gauss), repeat=3):
        factors = 1. + signs * point
        slopes = signs * np.prod(factors, axis=1, keepdims=True) / factors / (4. * spacing)
        strain = np.zeros((6, 24))
        for axis in range(3):
            strain[axis, axis::3] = slopes[:, axis]
        for row, (first, second) in enumerate(((0, 1), (1, 2), (0, 2)), 3):
            strain[row, first::3], strain[row, second::3] = slopes[:, second], slopes[:, first]
        stiffness += strain.T @ material @ strain * (spacing / 2.) ** 3
    modes = np.linalg.eigvalsh(stiffness)
    if np.max(np.abs(modes[:6])) > 1e-8 or modes[6] <= 0.:
        raise RuntimeError('Cloudwing brick failed the six rigid-mode check.')
    return stiffness


class ArmGrid:
    def __init__(self, mesh, center, inward, reach, spacing):
        local = mesh.copy()
        transform = np.eye(4)
        transform[0, 0], transform[:2, 3] = inward, (-inward * center[0], -center[1])
        local.apply_transform(transform)
        lower = np.array((-8.4, -10.2, LIFT_SEAT_Z_MM - spacing * np.ceil(15. / spacing)))
        shape = np.ceil((np.array((reach + 7., 10.2, LIFT_SEAT_Z_MM + 1.)) - lower) / spacing).astype(int)
        material = sample_refined_cells(local, lower, spacing, tuple(shape))
        labels, count = ndimage.label(material)
        sizes = np.bincount(labels[material])
        if not count or sizes.max() < .995 * material.sum():
            raise ValueError('Cloudwing arm grid has a detached section; refine the sampling.')
        material = labels == sizes.argmax()
        cells = np.argwhere(material)
        self.spacing = spacing
        self.centers = lower + spacing * (cells + .5)
        self.origin = lower
        self.cells = cells
        self.xy = (cells[:, :2] + .5) * spacing + lower[:2]
        node_lattice, index = np.unique((cells[:, None] + HEX_OFFSETS).reshape(-1, 3), axis=0, return_inverse=True)
        self.points = lower + spacing * node_lattice
        self.dofs = (3 * index.reshape(-1, 8, 1) + np.arange(3)).reshape(-1, 24)
        self.rows = np.repeat(self.dofs, 24, axis=1)
        self.cols = np.tile(self.dofs, (1, 24))
        self.fixed = (3 * np.flatnonzero(node_lattice[:, 0] == shape[0])[:, None] + np.arange(3)).ravel()
        station, span, height = self.points.T
        loaded = np.flatnonzero((np.hypot(station, span) <= 6.55) & np.isclose(height, LIFT_SEAT_Z_MM, atol=1e-8))
        if len(loaded) < 20 or len(self.fixed) < 18:
            raise ValueError('Cloudwing arm grid missed the wing fixture or motor seat.')
        points = self.points[loaded, :2] - self.points[loaded, :2].mean(axis=0)
        tangent = np.column_stack((-points[:, 1], points[:, 0], np.zeros(len(points))))
        self.loads = np.zeros((len(self.points), 3, len(CASES)))
        for index, (*force, twist) in enumerate(CASES.values()):
            self.loads[loaded, :, index] = np.asarray(force) / len(loaded) + twist * tangent / np.square(points).sum()
        self.loads = self.loads.reshape(-1, len(CASES))
        self.element = brick_stiffness(spacing)
        self.matrix_shape = (len(self.loads),) * 2
        self.full = self.assemble(np.arange(len(cells)), np.ones(len(cells)))
        self.free = np.setdiff1d(np.arange(len(self.loads)), self.fixed, assume_unique=True)
        station, span, height = self.centers.T
        roof = material & ((lower[2] + spacing * (np.arange(shape[2]) + .5))[None, None, :]
                           >= ceiling(lower[0] + spacing * (np.arange(shape[0]) + .5))[:, None, None])
        thick = roof.sum(axis=2) >= np.ceil(ROOF_MM / spacing)
        inset = ndimage.binary_erosion(thick, iterations=1)
        self.eligible = np.flatnonzero((station > 8.7) & (station < reach - 4.2)
                                       & (np.abs(span) < 4.25) & (height < ceiling(station))
                                       & inset[tuple(cells[:, :2].T)])

    def assemble(self, elements, scales):
        values = scales[:, None] * self.element.ravel()[None, :]
        return sparse.coo_matrix((values.ravel(), (self.rows[elements].ravel(), self.cols[elements].ravel())),
                                 shape=self.matrix_shape).tocsr()

    def solve(self, stiffness, free=None, audit=False):
        free = self.free if free is None else free
        move = np.zeros_like(self.loads)
        move[free] = factor_cholesky(stiffness[free][:, free])(self.loads[free])
        compliance = (move * self.loads).sum(axis=0)
        if not np.isfinite(compliance).all() or np.any(compliance <= 0.):
            raise RuntimeError('Invalid structural compliance in the lift-arm pocket study.')
        if audit:
            internal = stiffness @ move
            np.testing.assert_allclose(internal[free], self.loads[free], atol=2e-8, rtol=0.)
            forces = internal.reshape(len(self.points), 3, -1)
            np.testing.assert_allclose(forces.sum(axis=0), 0., atol=2e-8, rtol=0.)
            np.testing.assert_allclose(np.cross(self.points[:, None, :], forces.transpose(0, 2, 1)).sum(axis=0),
                                       0., atol=2e-7, rtol=0.)
        return move, compliance

    def check_cut(self, polygon):
        station, span, height = self.centers.T
        removed = (height < ceiling(station)) & contains_xy(polygon, station, span)
        active = np.flatnonzero(~removed)
        retained_dofs = np.unique(self.dofs[active])
        if not np.all(np.isin(np.flatnonzero(np.any(self.loads, axis=1)), retained_dofs)):
            raise ValueError('Cloudwing pocket overlaps the loaded interface.')
        retained = self.assemble(active, np.ones(len(active)))
        _, compliance = self.solve(retained, np.setdiff1d(retained_dofs, self.fixed), audit=True)
        return compliance, np.count_nonzero(removed) * self.spacing ** 3


def solve_pocket(arm):
    _, baseline = arm.solve(arm.full, audit=True)
    editable = arm.eligible
    if len(editable) < 24:
        raise RuntimeError('The motor-arm study does not have enough printable pocket volume.')
    xy, group = np.unique(arm.xy[editable], axis=0, return_inverse=True)
    volume = np.bincount(group) / len(group)
    distance = np.linalg.norm(xy[:, None] - xy[None, :], axis=2)
    weights = np.maximum(0., FILTER_MM - distance)
    weights /= weights.sum(axis=1, keepdims=True)
    volume_slope = weights.T @ volume
    raw = np.full(len(xy), TARGET)
    history = []
    converged = False
    for power, count in ((1, 8), (2, 10), (3, 64)):
        for iteration in range(1, count + 1):
            physical = weights @ raw
            density = physical[group]
            scale = (1. - 1e-5) * (density ** power - 1.)
            move, compliance = arm.solve(arm.full + arm.assemble(editable, scale))
            values = move[arm.dofs[editable]]
            energy = (np.sum(values * (arm.element @ values), axis=1) / baseline).mean(axis=1)
            gradient = -power * (1. - 1e-5) * density ** (power - 1.) * energy
            next_raw = optimality_update(raw, weights.T @ np.bincount(group, weights=gradient), volume_slope, TARGET, .12)
            change = float(np.max(abs(weights @ (next_raw - raw))))
            ratio = float(np.mean(compliance / baseline))
            history.append({'penalty': power, 'iteration': iteration, 'mean_compliance_ratio': ratio,
                            'pocket_design_volume_fraction': float(volume @ physical), 'density_change': change})
            recent = history[-8:]
            if power == 3 and iteration >= 8 and max(row['density_change'] for row in recent) < .022 and (
                    np.ptp([row['mean_compliance_ratio'] for row in recent]) / ratio < .003):
                converged = True
                break
            raw = next_raw
    if not converged:
        raise RuntimeError('Cloudwing arm SIMP did not settle; do not use the resulting pocket.')

    half = arm.spacing / 2.
    for threshold in (.68, .63, .58, .52, .46, .40):
        selected = xy[physical < threshold]
        raw_polygon = union_all([box(station - half, span - half, station + half, span + half)
                                 for station, span in selected])
        smooth = raw_polygon.buffer(-ROUND_MM, quad_segs=5).buffer(ROUND_MM, quad_segs=5).simplify(.025)
        pockets = [polygon for polygon in get_parts(smooth) if polygon.geom_type == 'Polygon'
                   and polygon.area >= 6. and not polygon.interiors]
        if not pockets:
            continue
        polygon = union_all(pockets)
        compliance, removed = arm.check_cut(polygon)
        if removed >= 8. and max(compliance / baseline) <= COMPLIANCE_LIMIT:
            return pockets, xy, physical, baseline, compliance, threshold, history
    raise RuntimeError('No rounded Cloudwing arm pocket meets the size and stiffness checks.')


def cutter(polygon, center, inward):
    triangles = np.array([np.asarray(piece.exterior.coords)[:3]
                          for piece in get_parts(constrained_delaunay_triangles(polygon))])
    vertices, inverse = np.unique(triangles.reshape(-1, 2), axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    edge, diagonal = (vertices[faces[:, index]] - vertices[faces[:, 0]] for index in (1, 2))
    flip = edge[:, 0] * diagonal[:, 1] < edge[:, 1] * diagonal[:, 0]
    faces[flip] = faces[flip, ::-1]
    mesh = trimesh.creation.extrude_triangulation(vertices, faces, height=1.)
    local_station = mesh.vertices[:, 0].copy()
    mesh.vertices[:, 2] = -6. + mesh.vertices[:, 2] * (6. + ceiling(local_station))
    mesh.vertices[:, 0] = center[0] + inward * local_station
    mesh.vertices[:, 1] += center[1]
    if mesh.volume < 0.:
        mesh.invert()
    if not mesh.is_volume:
        raise RuntimeError('Cloudwing topology cutter is not a closed subtractive volume.')
    return mesh


def optimize_arms(geo, body, centers, reaches, *, reference=None):
    baseline = geo.mesh(body, 'uncut lift arm design space')
    records, cuts = [], []
    referenced = {row['arm_pair']: row for row in reference['arms']} if reference is not None else None
    if referenced is not None and (len(reference['arms']) != 2 or referenced.keys() != {'front', 'rear'}):
        raise ValueError('Expected two verified Cloudwing lift-arm pocket records.')
    for label, indices, inward, reach in zip(('front', 'rear'), ((0, 1), (2, 3)), (1., -1.), reaches, strict=True):
        if referenced is None:
            arm = ArmGrid(baseline, centers[indices[0]], inward, reach, SPACING)
            pockets, xy, density, full, result, threshold, history = solve_pocket(arm)
            record = {'arm_pair': label, 'load_cases_local_Fx_Fy_Fz_N_Mz_Nmm': CASES,
                      'local_axis': 'X from motor toward wing, Y model span, Z up',
                      'grid_mm': SPACING, 'threshold': threshold, 'uncut_compliance_Nmm': full.tolist(),
                      'rounded_mask_compliance_Nmm': result.tolist(), 'density_iterations': history,
                      'pocket_outlines_local_xy_mm': [list(pocket.exterior.coords) for pocket in pockets],
                      'design_columns_xy_mm': xy.tolist(), 'filtered_density': density.tolist()}
            detail = f'worst local compliance +{max(result / full) - 1:.1%}'
        else:
            record = dict(referenced[label])
            pockets = [Polygon(outline) for outline in record['pocket_outlines_local_xy_mm']]
            domain = box(8.7 - SPACING / 2., -4.25 - SPACING / 2., reach - 4.2 + SPACING / 2., 4.25 + SPACING / 2.)
            if not pockets or any(not pocket.is_valid or pocket.area < 6. or not domain.covers(pocket) for pocket in pockets):
                raise ValueError(f'{label}: reference pockets exceed the lift-arm design space.')
            detail = 'retained reference pocket outlines'
        tools = [geo.solid(cutter(pocket, centers[index], inward)) for index in indices for pocket in pockets]
        cut_volumes = [float((body ^ tool).volume()) for tool in tools]
        if min(cut_volumes) < 6.:
            raise RuntimeError(f'{label}: the cut does not intersect the designed arm pocket.')
        cuts.extend(tools)
        record['removed_mm3_by_pocket'] = cut_volumes
        records.append(record)
        print(f'{label} arm pair: {sum(cut_volumes):.1f} mm³ removed; {detail}', flush=True)
    optimized = geo.cut(body, cuts)
    checked = geo.mesh(optimized, 'topology-optimized frame')
    for record, center, reach, inward in zip(records, centers[::2], reaches, (1., -1.), strict=True):
        audited = []
        for spacing in (SPACING, RECHECK_SPACING):
            before, after = (ArmGrid(mesh, center, inward, reach, spacing) for mesh in (baseline, checked))
            _, uncut = before.solve(before.full, audit=True)
            _, cut = after.solve(after.full, audit=True)
            if max(cut / uncut) > COMPLIANCE_LIMIT:
                raise RuntimeError(f'{record["arm_pair"]}: the actual CAD pocket exceeds the local compliance screen.')
            audited.append({'grid_mm': spacing, 'uncut_Nmm': uncut.tolist(), 'cut_Nmm': cut.tolist(),
                            'compliance_change_fraction': (cut / uncut - 1.).tolist()})
        record['actual_cad_rechecks'] = audited
    method = ('3D hexahedral multi-load density-filtered SIMP; projected open-bottom tool paths' if reference is None else
              'Source SIMP contours retained; actual revised CAD checked at both local grid spacings')
    return optimized, {'status': 'completed', 'method': method,
                        'density_reference_assembly': ((reference.get('density_reference_assembly') or reference['result_assembly'])
                                                       if reference is not None else None),
                       'fixture': 'Local wing section clamped; forces and axial torque distributed over the actual motor seat.',
                       'design_domain': 'Columns below a sloping cap, inboard of each motor seat and outboard of the wing joint.',
                       'filter_radius_mm': FILTER_MM, 'design_volume_fraction_target': TARGET,
                       'roof_grid_reserve_mm': ROOF_MM, 'minimum_rounding_radius_mm': ROUND_MM,
                       'local_compliance_increase_limit_fraction': COMPLIANCE_LIMIT - 1.,
                       'uncut_frame_g': float(baseline.volume * .00101), 'cut_frame_g': float(checked.volume * .00101),
                       'material_removed_g': float((baseline.volume - checked.volume) * .00101), 'arms': records,
                       'scope': 'Local linear screen of paired motor arms; no motor vibration spectrum, print allowables or fatigue. '
                                'Whole-frame landing, airflow and loaded flight balance are separate cases.'}


def plot_density(report, path):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new('RGB', (900, 445), '#edf3f7')
    draw = ImageDraw.Draw(image)
    ink, accent = '#1f3448', '#c04e32'
    draw.text((38, 22), 'Cloudwing 288 | lift-arm SIMP', fill=ink, font=ImageFont.load_default(26))
    for index, record in enumerate(report['arms']):
        top = 129 + 157 * index

        def view(station, span):
            return 50 + (station - 7.) * 23., top - span * 11.

        draw.text((38, top - 74), f'{record["arm_pair"].title()} pair | motor to wing', fill=ink, font=ImageFont.load_default(17))
        for (station, span), value in zip(record['design_columns_xy_mm'], record['filtered_density'], strict=True):
            rgb = tuple(np.rint(np.array((223, 235, 241)) + value * np.array((-190, -163, -144))).astype(int))
            half = SPACING / 2.
            draw.rectangle((*view(station - half, span + half), *view(station + half, span - half)), fill=rgb)
        for outline in record['pocket_outlines_local_xy_mm']:
            draw.line([view(*point) for point in outline], width=3, fill=accent, joint='curve')
    draw.text((38, 400), 'Dark: retained material. Orange: rounded, open-bottom pocket boundary.',
              fill=ink, font=ImageFont.load_default(16))
    image.save(path)
