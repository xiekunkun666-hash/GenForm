"""Multi-load SIMP for the paired open-frame tail rails, with printable through openings."""

import argparse
import csv
from pathlib import Path

import numpy as np
from scipy import sparse
from scipy.interpolate import PchipInterpolator
from scipy.sparse.linalg import splu
from shapely import box, constrained_delaunay_triangles, contains_xy, get_parts, set_precision, union_all
from shapely.geometry import Polygon
import trimesh

from build import save_json
from carrera_case import DESIGN, load_print_mesh
from carrera_open_frame import RAIL, export_airframe
from one_piece_fea import POISSON, YOUNG
from topology import optimality_update


OPTIMIZED = DESIGN.with_name('carrera_open_frame_topo')
X_LOW, X_HIGH, NX, NZ = 70., 116., 92, 20
CAP_MM, FILTER_MM, RADIUS_MM = 1.5, 1.45, .70
TARGET = .76
CASES = {
    'tail_down_and_pitch': (.04, -.30, 1.2),
    'tail_up_and_pitch': (.04, .30, -.70),
    'pusher_thrust': (-.25, .07, -.60),
    'tail_axial_reverse': (.25, 0., .35),
}
CURVE = PchipInterpolator(RAIL[:, 0], RAIL[:, 1:], axis=0)


def sections(station, eta):
    _, width, datum, depth = np.moveaxis(CURVE(station), -1, 0)
    thickness = 2 * width * np.maximum(0., 1 - abs(eta) ** (2 / .88)) ** (.88 / 2)
    return datum + eta * depth, thickness


class Web:
    def __init__(self):
        self.stations = np.linspace(X_LOW, X_HIGH, NX + 1)
        self.heights = np.linspace(-1., 1., NZ + 1)
        xx, zz = np.meshgrid(self.stations, self.heights)
        self.points = np.column_stack((xx.ravel(), sections(xx, zz)[0].ravel()))
        nodes = np.arange(xx.size).reshape(zz.shape)
        self.quads = np.stack((nodes[:-1, :-1], nodes[:-1, 1:], nodes[1:, 1:], nodes[1:, :-1]), axis=-1).reshape(-1, 4)
        self.centers = self.points[self.quads].mean(axis=1)
        station = self.centers[:, 0]
        eta = zz.ravel()[self.quads].mean(axis=1)
        lower, upper = sections(station, -1.)[0], sections(station, 1.)[0]
        self.design = (station > 73.) & (station < 113.5) & (np.minimum(self.centers[:, 1] - lower, upper - self.centers[:, 1]) > CAP_MM)
        self.dofs = (2 * self.quads[:, :, None] + np.arange(2)).reshape(-1, 8)
        self.rows = np.repeat(self.dofs, 8, axis=1)
        self.cols = np.tile(self.dofs, (1, 8))
        self.ndof = 2 * len(self.points)
        self.fixed = np.sort(np.r_[2 * nodes[:, 0], 2 * nodes[:, 0] + 1])
        self.loads = np.zeros((self.ndof, len(CASES)))
        end = nodes[2:-2, -1]
        height = self.points[end, 1] - np.mean(self.points[end, 1])
        for index, (axial, vertical, pitch) in enumerate(CASES.values()):
            self.loads[2 * end, index] = axial / len(end) + pitch * height / np.dot(height, height)
            self.loads[2 * end + 1, index] = vertical / len(end)
        self.ke, self.volume = self.elements(eta)

    def elements(self, eta):
        elasticity = YOUNG / (1 - POISSON ** 2) * np.array(((1., POISSON, 0.), (POISSON, 1., 0.), (0., 0., (1 - POISSON) / 2)))
        coordinates = self.points[self.quads]
        stiffness = np.zeros((len(coordinates), 8, 8))
        volume = np.zeros(len(coordinates))
        sign = np.array(((-1., -1.), (1., -1.), (1., 1.), (-1., 1.)))
        gauss = 1 / np.sqrt(3)
        for xi, zeta in ((-gauss, -gauss), (gauss, -gauss), (gauss, gauss), (-gauss, gauss)):
            deriv = np.column_stack((sign[:, 0] * (1 + zeta * sign[:, 1]), sign[:, 1] * (1 + xi * sign[:, 0]))) / 4
            jacobian = coordinates.transpose(0, 2, 1) @ deriv
            gradients = deriv @ np.linalg.inv(jacobian)
            strain = np.zeros((len(coordinates), 3, 8))
            strain[:, 0, 0::2], strain[:, 1, 1::2] = gradients[:, :, 0], gradients[:, :, 1]
            strain[:, 2, 1::2], strain[:, 2, 0::2] = gradients[:, :, 0], gradients[:, :, 1]
            effective_volume = np.linalg.det(jacobian) * sections(self.centers[:, 0], eta + zeta / NZ)[1]
            if np.any(effective_volume <= 0):
                raise RuntimeError('Inverted element in the tail-rail web')
            volume += effective_volume
            stiffness += (strain.transpose(0, 2, 1) @ elasticity @ strain) * effective_volume[:, None, None]
        return stiffness, volume

    def solve(self, density, power=1, mask=None, audit=False):
        active = np.ones(len(self.quads), dtype=bool) if mask is None else mask
        scale = 1e-5 + (1 - 1e-5) * density[active] ** power
        matrix = sparse.coo_matrix(((self.ke[active] * scale[:, None, None]).ravel(),
                                    (self.rows[active].ravel(), self.cols[active].ravel())),
                                   shape=(self.ndof,) * 2).tocsc()
        active_dofs = np.unique(self.dofs[active]) if mask is not None else np.arange(self.ndof)
        if not np.all(np.isin(np.flatnonzero(np.any(self.loads, axis=1)), active_dofs)):
            raise RuntimeError('Optimized geometry lost a loaded fixture')
        free = np.setdiff1d(active_dofs, self.fixed, assume_unique=True)
        move = np.zeros_like(self.loads)
        move[free] = splu(matrix[free, :][:, free]).solve(self.loads[free])
        compliance = np.sum(move * self.loads, axis=0)
        if not np.isfinite(compliance).all() or np.min(compliance) <= 0:
            raise RuntimeError('Invalid compliance in the tail web')
        if audit:
            residual = (matrix @ move - self.loads).reshape(-1, 2, len(CASES))
            balance = (matrix @ move).reshape(residual.shape)
            moment = self.points[:, 1] @ balance[:, 0, :] - self.points[:, 0] @ balance[:, 1, :]
            if max(np.max(abs(residual.reshape(self.ndof, -1)[free])), np.max(abs(balance.sum(axis=0))), np.max(abs(moment))) > 1e-6:
                raise RuntimeError('Tail web failed the equilibrium check')
        return move, compliance


def optimize(web, baseline):
    distances = sparse.csr_matrix(np.maximum(0., FILTER_MM - np.linalg.norm(web.centers[:, None] - web.centers, axis=2)))
    density_filter = sparse.diags(1. / np.asarray(distances.sum(axis=1)).ravel()) @ distances
    shape = web.design
    matrix = density_filter[shape][:, shape].tocsr()
    passive = np.asarray(density_filter[shape][:, ~shape].sum(axis=1)).ravel()
    volume = web.volume / web.volume.sum()
    derivative = matrix.T @ volume[shape]
    free_volume = TARGET - volume[~shape].sum() - passive @ volume[shape]
    raw = np.repeat(free_volume / derivative.sum(), shape.sum())
    density = np.ones(len(shape))
    if not .001 < raw[0] < 1.:
        raise RuntimeError('SIMP volume target is outside the permitted design space')
    history = []
    for power, count in ((1, 16), (2, 25), (3, 210)):
        converged = False
        for iteration in range(1, count + 1):
            density[shape] = matrix @ raw + passive
            move, compliance = web.solve(density, power)
            element = move[web.dofs[shape]]
            energy = (np.sum(element * (web.ke[shape] @ element), axis=1) / baseline).mean(axis=1)
            slope = matrix.T @ (-(1 - 1e-5) * power * density[shape] ** (power - 1) * energy)
            next_raw = optimality_update(raw, slope, derivative, free_volume, .10)
            change = np.max(abs(matrix @ (next_raw - raw)))
            objective = np.mean(compliance / baseline)
            history.append((power, iteration, objective, volume @ density, change))
            if iteration in (1, count) or iteration % 30 == 0:
                print(f'Tail-web SIMP p={power}, i={iteration}: compliance ratio={objective:.4f}, density change={change:.4f}', flush=True)
            if power == 3 and iteration >= 12:
                window = np.asarray(history[-10:])
                if np.ptp(window[:, 2]) / objective < .001 and np.max(window[:, 4]) < .012:
                    converged = True
                    break
            raw = next_raw
    return density, history, converged


def openings(web, density, reference):
    vertices = web.points[web.quads]
    clearance = CAP_MM + .03
    band = Polygon(np.vstack((np.column_stack((web.stations, sections(web.stations, -1.)[0] + clearance)),
                              np.column_stack((web.stations, sections(web.stations, 1.)[0] - clearance))[::-1])))
    band = band & box(73., -20., 113.5, 20.)
    ones = np.ones(len(web.quads))
    for threshold in (.55, .50, .45, .40, .36):
        selected = web.design & (density < threshold)
        union = union_all([Polygon(points) for points in vertices[selected]]) & band
        smooth = union.buffer(-RADIUS_MM, quad_segs=4).buffer(RADIUS_MM, quad_segs=4) & band
        smooth = set_precision(smooth, .002).simplify(.021, preserve_topology=True)
        polygons = [polygon for polygon in get_parts(smooth) if polygon.geom_type == 'Polygon' and polygon.area >= 5. and not len(polygon.interiors)]
        if not polygons:
            continue
        candidate = union_all(polygons)
        keep = ~contains_xy(candidate, web.centers[:, 0], web.centers[:, 1])
        _, compliance = web.solve(ones, mask=keep, audit=True)
        if np.max(compliance / reference) <= 1.32:
            return polygons, compliance, threshold, float(web.volume[keep].sum() / web.volume.sum())
    raise RuntimeError('No smooth tail-web opening satisfied the compliance and minimum-size limits')


def cut_mesh(polygon):
    triangles = np.asarray([np.asarray(facet.exterior.coords)[:3] for facet in get_parts(constrained_delaunay_triangles(polygon))])
    vertex, face = np.unique(triangles.reshape(-1, 2), axis=0, return_inverse=True)
    face = face.reshape(-1, 3)
    projected = vertex[face]
    edge, other = projected[:, 1] - projected[:, 0], projected[:, 2] - projected[:, 0]
    reversed_face = edge[:, 0] * other[:, 1] - edge[:, 1] * other[:, 0] < 0
    face[reversed_face] = face[reversed_face, ::-1]
    cutter = trimesh.creation.extrude_triangulation(vertex, face, height=52.)
    cutter.vertices = cutter.vertices[:, [0, 2, 1]]
    cutter.apply_translation((0., -26., 0.))
    if cutter.volume < 0:
        cutter.invert()
    if not cutter.is_volume:
        raise RuntimeError('Non-manifold tool volume from the optimized outline')
    return cutter


def plot(output, web, density, polygons):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new('RGB', (980, 353), '#f2f6fa')
    draw = ImageDraw.Draw(image)
    color_low, color_high = np.array((227, 238, 246)), np.array((22, 54, 84))

    def pixels(outline):
        return [(65 + (station - X_LOW) * 18, 200 - height * 18) for station, height in outline]

    def color(value):
        return tuple(np.rint(color_low + (color_high - color_low) * value).astype(int))

    draw.text((33, 18), 'Tail rails | SIMP density and printable openings', fill='#183047', font=ImageFont.load_default(27))
    for outline, value in zip(web.points[web.quads], density, strict=True):
        draw.polygon(pixels(outline), fill=color(value))
    for polygon in polygons:
        draw.line(pixels(polygon.exterior.coords), fill='#ee7751', width=3, joint='curve')
    draw.line(((65, 263), (893, 263)), fill='#4b6279', width=1)
    for station in (70, 80, 90, 100, 110, 116):
        at = 65 + (station - X_LOW) * 18
        draw.line(((at, 263), (at, 271)), fill='#4b6279')
        draw.text((at, 278), str(station), fill='#4b6279', font=ImageFont.load_default(14), anchor='mt')
    draw.text((448, 296), 'X aft [mm]', fill='#183047', font=ImageFont.load_default(16))
    draw.text((65, 321), 'Low density', fill='#4b6279', font=ImageFont.load_default(14))
    for index in range(175):
        draw.line(((175 + index, 322), (175 + index, 334)), fill=color(index / 174))
    draw.text((360, 321), 'Solid', fill='#4b6279', font=ImageFont.load_default(14))
    draw.text((660, 321), 'Orange: printed through-openings', fill='#b0462c', font=ImageFont.load_default(14))
    image.save(output / 'topology_density.png')


def solve_web():
    web = Web()
    _, baseline = web.solve(np.ones(len(web.quads)), audit=True)
    density, history, converged = optimize(web, baseline)
    polygons, compliance, threshold, fraction = openings(web, density, baseline)
    return web, baseline, density, history, converged, polygons, compliance, threshold, fraction


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--design', type=Path, default=DESIGN)
    parser.add_argument('--output', type=Path, default=OPTIMIZED)
    args = parser.parse_args(argv)
    if args.output.resolve() == args.design.resolve() or (args.output / 'print_check.json').exists():
        parser.error('Use a fresh output folder; the input model will not be overwritten.')
    original, facts = load_print_mesh(args.design)
    web, baseline, density, history, converged, polygons, compliance, threshold, fraction = solve_web()
    if not converged:
        raise RuntimeError('Tail-rail SIMP did not converge to the density and compliance tolerances')
    result = export_airframe(args.output, [cut_mesh(polygon) for polygon in polygons])
    stripped, final = load_print_mesh(args.output)
    removed = float(original.volume - stripped.volume)
    if not .5 < removed * .00101 < 5. or not np.allclose(original.extents, stripped.extents, rtol=0., atol=.001):
        raise RuntimeError('The optimized frame did not remove the intended amount of material at constant envelope')
    with (args.output / 'topology_history.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('penalty', 'iteration', 'normalized_compliance', 'physical_volume_fraction', 'density_step_max'))
        writer.writerows(history)
    report = {'method': 'Multi-load density-filtered SIMP on the XZ web of one actual tail rail with varying local Y thickness, mirrored to both rails.',
              'source_stl_sha256': facts['source_stl_sha256'], 'result_stl_sha256': final['source_stl_sha256'],
              'original_PA12_g': original.volume * .00101, 'optimized_PA12_g': result['estimated_PA12_g'],
              'material_removed_g': removed * .00101, 'rail_segment_retained_volume_fraction_2d_recheck': fraction,
              'density_iterations': len(history), 'density_converged': converged, 'volume_fraction_target': TARGET,
              'density_filter_radius_mm': FILTER_MM, 'preserved_vertical_cap_mm': CAP_MM, 'selected_cut_density_threshold': threshold,
              'windows_per_rail': len(polygons), 'opening_contours_xz_mm': [list(polygon.exterior.coords) for polygon in polygons],
              'cases': {name: {'Fx_N_Fz_N_My_Nmm': list(load), 'original_compliance_Nmm': before, 'optimized_compliance_Nmm': after,
                                'compliance_increase_fraction': after / before - 1}
                        for (name, load), before, after in zip(CASES.items(), baseline, compliance, strict=True)},
              'limitations': 'Local plane stress with fixed leading rail section; excludes lateral bending, torsion and the rest of the aircraft. '
                             'Openings are thickened and smoothed for printing, then rechecked with an element mask; whole-frame results are separate.'}
    save_json(args.output / 'topology_report.json', report)
    plot(args.output, web, density, polygons)
    print(f'Tail rails: {len(polygons)} opening(s) per rail, {removed * .00101:.3f} g removed, '
          f'worst local compliance increase {np.max(compliance / baseline) - 1:.1%}.', flush=True)


if __name__ == '__main__':
    main()
