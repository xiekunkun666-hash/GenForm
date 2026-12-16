"""Check Cloudwing's recessed feet and reinforced skins on the fixed-frame mesh."""

import numpy as np
from scipy.interpolate import PchipInterpolator
from shapely import MultiPoint, Point

from carrera_911 import LANDING_Z
from carrera_open_frame import foil_xy
from cruise_lbm import ray_crossings_at


STEP_MM = .6


def columns(mesh, x_range, y_range, counts):
    xs = np.arange(x_range[0] + .319 * STEP_MM, x_range[1], STEP_MM)
    ys = np.arange(y_range[0] + .431 * STEP_MM, y_range[1], STEP_MM)
    ids, z = ray_crossings_at(mesh.vertices, mesh.faces, xs, ys, half_open=True)
    order = np.lexsort((z, ids))
    ids, z = ids[order], z[order]
    bounds = np.r_[0, np.flatnonzero(np.diff(ids)) + 1, len(ids)]
    for count in counts:
        starts = bounds[:-1][np.diff(bounds) == count]
        x_index, y_index = np.divmod(ids[starts], len(ys))
        yield np.column_stack((xs[x_index], ys[y_index])), z[starts[:, None] + np.arange(count)]


def minimum(xy, thickness, limit, name):
    if len(thickness) < 50:
        raise RuntimeError(f'{name}: too few wall thickness samples.')
    index = int(np.argmin(thickness))
    value = float(thickness[index])
    if value < limit:
        raise RuntimeError(f'{name}: {value:.3f} mm near {xy[index]} is below {limit:.2f} mm.')
    return {'minimum_vertical_mm': value, 'minimum_xy_mm': xy[index].tolist(), 'sample_count': len(thickness)}


def wing_walls(mesh, passages, ports):
    results = {}
    for name, table, shape, _ in passages:
        position, radius, start, end, taper, wall, _ = shape
        (xy, z), = columns(mesh, (table[:, 1].min(), table[:, 2].max()), (-end, end), (4,))
        span = np.abs(xy[:, 1])
        span_ok = (start + .15 < span) & (span < end - .15)
        lead, trail, datum, *_ = PchipInterpolator(table[:, 0], table[:, 1:], axis=0)(span).T
        width = radius * np.minimum(1., (end + 2.5 - span) / taper)
        fraction = (xy[:, 0] - lead) / (trail - lead)
        ok = span_ok & (abs(fraction - position) < width - .005)
        ok &= (z[:, 2] - z[:, 1] > .2) & (abs(z[:, 1:3].mean(axis=1) - datum) < .35)
        for port in ports:
            ok &= np.linalg.norm(xy - port['xy_mm'], axis=1) > port['diameter_mm'] / 2. + .55
        results[name] = {'design_vertical_mm': wall}
        for side, label in ((-1, 'left'), (1, 'right')):
            keep = ok & (xy[:, 1] * side > 0.)
            for index, surface in ((0, 'lower'), (2, 'upper')):
                results[name][f'{label}_{surface}'] = minimum(xy[keep], z[keep, index + 1] - z[keep, index],
                                                               wall - .06, f'{name} {label} {surface}')
    return results


def battery_wall(mesh, nose):
    center_x, center_y, center_z = nose['battery_center_mm']
    length, width, depth = nose['battery_case_xyz_mm']
    roof = center_z + depth / 2.
    xy, thickness = [], []
    for points, z in columns(mesh, (center_x - length / 2., center_x + length / 2.),
                             (center_y - width / 2., center_y + width / 2.), (2, 4, 6)):
        keep = np.isclose(z[:, 0], roof, rtol=0., atol=.015)
        xy.append(points[keep])
        thickness.append(z[keep, 1] - z[keep, 0])
    return minimum(np.concatenate(xy), np.concatenate(thickness), 1.60, 'battery bay roof')


def landing_stance(mesh, centers_x, wing, cg):
    underwing = mesh.slice_plane((0., 0., -8.), (0., 0., -1.), cap=False).vertices
    outline = foil_xy(wing)
    split = np.mean(centers_x)
    soles, sole_centers, feet = [], [], {}
    for front, pair in ((True, 'front'), (False, 'rear')):
        for side, label in ((-1, 'left'), (1, 'right')):
            name = f'{pair}_{label}'
            leg = underwing[((underwing[:, 0] < split) == front) & (underwing[:, 1] * side > 21.)]
            sole = leg[np.isclose(leg[:, 2], LANDING_Z, rtol=0., atol=.008), :2]
            if len(sole) < 12:
                raise RuntimeError(f'{name}: missing flat print sole.')
            planform = MultiPoint(leg[:, :2] * (1., side)).convex_hull
            setback = planform.distance(outline.boundary)
            if not outline.contains(planform) or setback < 2.:
                raise RuntimeError(f'{name}: foot does not fit inside the wing planform with 2 mm clearance.')
            sole_outline = MultiPoint(sole).convex_hull
            soles.append(sole)
            sole_centers.append(sole_outline.centroid.y)
            feet[name] = {'underwing_setback_mm': setback, 'sole_area_mm2': sole_outline.area}
    support = MultiPoint(np.concatenate(soles)).convex_hull
    point = Point(cg[:2])
    margin = support.boundary.distance(point)
    if not support.contains(point) or margin < 10.:
        raise RuntimeError('Projected loaded CG is too close to the edge of the four-foot support polygon.')
    return {'feet': feet, 'loaded_cg_support_margin_mm': margin, 'foot_center_spacing_x_mm': float(np.ptp(centers_x)),
            'foot_center_spacing_y_mm': float(np.ptp(sole_centers))}


def reinforcement_check(mesh, report, passages):
    geometry = report['flight_geometry']
    return {'method': 'Vertical section samples; excludes cleanout mouths and foil edges. Not a global wall minimum.',
            'wall_sample_pitch_mm': STEP_MM,
            'landing_stance': landing_stance(mesh, geometry['foot_centers_x_mm'], np.asarray(geometry['wing_stations']),
                                            report['balance_screen']['example_cg_mm']),
            'wing_cavity_walls': wing_walls(mesh, passages, report['powder_ports']),
            'battery_roof': battery_wall(mesh, report['nose'])}
