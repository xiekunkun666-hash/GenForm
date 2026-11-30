"""Structured tetrahedral approximation of the fused STEP's matching print STL."""

import math

import numpy as np
from scipy import ndimage
import trimesh

from cruise_lbm import CELL_LIMIT, ray_crossings, ray_crossings_at
from one_piece_fea import Mesh


HEX_OFFSETS = np.array(((0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0),
                        (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1)))
HEX_TETS = np.array(((0, 1, 3, 7), (0, 1, 5, 7), (0, 2, 3, 7),
                     (0, 2, 6, 7), (0, 4, 5, 7), (0, 4, 6, 7)))
LEFT_FRONT_BOX = np.array(((-23, -43, -27), (-10, -19, 7)))


def step_properties(path):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.TransferRoots():
        raise ValueError(f'Cannot read structural STEP: {path}')
    explorer = TopExp_Explorer(reader.OneShape(), TopAbs_SOLID)
    if not explorer.More():
        raise ValueError('STEP contains no solid.')
    solid = explorer.Current()
    explorer.Next()
    if explorer.More():
        raise ValueError('Expected one fused STEP solid.')
    bounds = Bnd_Box()
    BRepBndLib.AddOptimal_s(solid, bounds, False, False)
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, properties)
    limits = np.asarray([bounds.CornerMin().Coord(), bounds.CornerMax().Coord()])
    return properties.Mass(), limits, np.asarray(properties.CentreOfMass().Coord())


def load_geometry(step, stl):
    part = trimesh.load_mesh(stl)
    if not part.is_volume or part.body_count != 1:
        raise ValueError('Expected one closed, outward-wound printable STL solid.')
    cad_volume, cad_bounds, cad_center = step_properties(step)
    translation = cad_bounds[0] - part.bounds[0]
    part.apply_translation(translation)
    if (cad_volume <= 0 or abs(part.volume / cad_volume - 1) > .01
            or np.max(abs(part.bounds - cad_bounds)) > .2 or np.linalg.norm(part.center_mass - cad_center) > .2):
        raise ValueError('Print STL and STEP disagree in volume, dimensions or centroid. Export a matching STL.')
    return part, {'cad_volume_mm3': cad_volume, 'cad_bounds_mm': cad_bounds.tolist(),
                  'cad_centroid_mm': cad_center.tolist(), 'stl_volume_mm3': float(part.volume),
                  'stl_to_step_translation_mm': translation.tolist()}


def center_cells(part, size_mm, *, align_x_mm=None, align_z_mm=None):
    if not math.isfinite(size_mm) or size_mm <= 0:
        raise ValueError('Mesh spacing must be finite and positive.')
    origin = part.bounds[0] - 2.137 * size_mm
    origin[1] = math.floor(origin[1] / size_mm) * size_mm
    if align_x_mm is not None:
        origin[0] = align_x_mm + math.floor((origin[0] - align_x_mm) / size_mm) * size_mm
    if align_z_mm is not None:
        origin[2] = align_z_mm + math.floor((origin[2] - align_z_mm) / size_mm) * size_mm
    shape = tuple(np.ceil((part.bounds[1] - origin) / size_mm + 2).astype(int))
    if math.prod(shape) > CELL_LIMIT:
        raise ValueError(f'Structural voxel grid {shape} exceeds {CELL_LIMIT:,} cells.')
    columns, heights = ray_crossings(part.vertices, part.faces, origin, size_mm, shape)
    order = np.lexsort((heights, columns))
    columns, heights = columns[order], heights[order]
    if not len(columns):
        raise ValueError('No STL ray intersections.')
    breaks = np.flatnonzero(np.r_[True, columns[1:] != columns[:-1], True])
    if np.any(np.diff(breaks) % 2):
        raise ValueError('Odd STL ray crossings; check the closed print surface.')
    lower, upper = heights[::2], heights[1::2]
    thickness = np.bincount(columns[::2], weights=(upper - lower) / size_mm,
                            minlength=shape[0] * shape[1]).reshape(shape[:2])
    station, span = np.divmod(columns[::2], shape[1])
    bins = (np.arange(shape[0])[:, None] // max(1, round(12 / size_mm))) * shape[1]
    bins = bins + np.arange(shape[1])[None, :] // max(1, round(16 / size_mm))
    reference = np.bincount(bins.ravel(), weights=thickness.ravel())
    best = None
    phases = (0,) if align_z_mm is not None else (0, .1, .2, .3, .4, .5, .6, .7, .8, .9)
    for phase in phases:
        candidate = origin.copy()
        candidate[2] -= phase * size_mm
        first = np.ceil((lower - candidate[2]) / size_mm - .5).astype(int)
        last = np.floor((upper - candidate[2]) / size_mm - .5).astype(int)
        sizes = np.maximum(last - first + 1, 0)
        grouped = np.bincount(bins[station, span], weights=sizes, minlength=len(reference))
        regional_error = abs(grouped - reference).sum() / reference.sum()
        volume_error = abs(sizes.sum() * size_mm ** 3 / part.volume - 1)
        score = regional_error + 2 * volume_error
        if best is None or score < best[0]:
            best = score, candidate, first, last, float(regional_error)
    _, origin, first, last, regional_error = best
    mask = np.zeros(shape, dtype=bool)
    for ix, iy, start, end in zip(station, span, first, last, strict=True):
        if end >= start:
            mask[ix, iy, start:end + 1] = True
    return origin, mask, regional_error


def sample_refined_cells(part, origin, size, shape):
    xs = origin[0] + (np.arange(shape[0]) + .50037) * size
    ys = origin[1] + (np.arange(shape[1]) + .50061) * size
    columns, heights = ray_crossings_at(part.vertices, part.faces, xs, ys)
    order = np.lexsort((heights, columns))
    columns, heights = columns[order], heights[order]
    breaks = np.flatnonzero(np.r_[True, columns[1:] != columns[:-1], True])
    if not len(columns) or np.any(np.diff(breaks) % 2):
        raise ValueError('Unexpected STL surface crossings on the refined grid.')
    z = origin[2] + (np.arange(shape[2]) + .5) * size
    lower = np.searchsorted(z, heights[::2], side='left')
    upper = np.searchsorted(z, heights[1::2], side='right')
    mask = np.zeros(shape, dtype=bool)
    for column, first, last in zip(columns[::2], lower, upper, strict=True):
        station, span = divmod(int(column), shape[1])
        mask[station, span, first:last] = True
    return mask


def transition_tets(cell, low, high, divisions):
    step = 2 * divisions
    base = cell * step
    center = base + divisions
    corners_2d = np.array(((0, 0), (1, 0), (1, 1), (0, 1)))
    tets = []
    for axis in range(3):
        tangents = [other for other in range(3) if other != axis]
        for side in (0, 1):
            face = cell.copy()
            face[axis] += side
            corners = np.repeat(face[None, :], 4, axis=0)
            corners[:, tangents] += corners_2d
            in_box = np.all((corners >= low) & (corners <= high), axis=1)
            vertices = corners * step
            if in_box.all():
                for row in range(divisions):
                    for column in range(divisions):
                        quad = np.repeat(vertices[0][None, :], 4, axis=0)
                        quad[:, tangents] += 2 * (corners_2d + (row, column))
                        tets.extend(((center, *quad[[0, 1, 2]]), (center, *quad[[0, 2, 3]])))
                continue
            split = in_box & np.roll(in_box, -1)
            if not split.any():
                tets.extend(((center, *vertices[[0, 1, 2]]), (center, *vertices[[0, 2, 3]])))
                continue
            face_center = (vertices[0] + vertices[2]) // 2
            for index in range(4):
                start, end = vertices[index], vertices[(index + 1) % 4]
                parts = divisions if split[index] else 1
                stride = (end - start) // parts
                tets.extend((center, face_center, start + piece * stride, start + (piece + 1) * stride)
                            for piece in range(parts))
    return tets


def adaptive_tetrahedra(part, origin, size, cells, divisions, *, refinement_box=LEFT_FRONT_BOX):
    low = np.floor((refinement_box[0] - origin) / size).astype(int)
    high = np.ceil((refinement_box[1] - origin) / size).astype(int)
    low = np.maximum(low, 0)
    local = sample_refined_cells(part, origin + size * low, size / divisions, tuple((high - low) * divisions))
    fine = np.argwhere(local)
    if not len(fine):
        raise ValueError('Left-front refinement region has no interior material.')
    inside = np.all((cells >= low) & (cells < high), axis=1)
    ring = ~inside & np.all((cells >= low - 1) & (cells <= high), axis=1)
    regular = cells[~(inside | ring)]
    step = 2 * divisions
    blocks = [(regular[:, None, :] + HEX_OFFSETS)[:, HEX_TETS].reshape(-1, 4, 3) * step,
              ((fine[:, None, :] + HEX_OFFSETS)[:, HEX_TETS].reshape(-1, 4, 3) + low * divisions) * 2]
    if ring.any():
        blocks.append(np.asarray([tet for cell in cells[ring] for tet in transition_tets(cell, low, high, divisions)]))
    volume = size ** 3 * (np.count_nonzero(~inside) + len(fine) / divisions ** 3)
    return np.concatenate(blocks), volume, {'fine_voxels': len(fine), 'transition_voxels': int(ring.sum()),
                                            'refinement_box_mm': (origin + size * np.stack((low, high))).tolist()}


def voxel_mesh(part, size_mm, max_tets, *, refine_divisions=1, refinement_box=LEFT_FRONT_BOX,
               align_x_mm=None, align_z_mm=None):
    origin, mask, regional_error = center_cells(part, size_mm, align_x_mm=align_x_mm, align_z_mm=align_z_mm)
    labels, count = ndimage.label(mask)
    if not count:
        raise ValueError('No interior cells in structural grid.')
    sizes = np.bincount(labels[mask])
    main = sizes.argmax()
    dropped = int(sizes.sum() - sizes[main])
    detached_volume = dropped * size_mm ** 3
    if detached_volume / part.volume > .0005 or np.max(np.delete(sizes, (0, main)), initial=0) > 3:
        raise ValueError('Voxel grid broke a structural feature into detached components; use finer spacing.')
    cells = np.argwhere(labels == main)
    refine_info = {}
    if refine_divisions > 1:
        lattice, volume, refine_info = adaptive_tetrahedra(part, origin, size_mm, cells, refine_divisions,
                                                          refinement_box=refinement_box)
        node_shape = 2 * refine_divisions * np.asarray(mask.shape) + 1
        resolution = size_mm / (2 * refine_divisions)
    else:
        lattice = (cells[:, None, :] + HEX_OFFSETS)[:, HEX_TETS].reshape(-1, 4, 3)
        node_shape = np.asarray(mask.shape) + 1
        resolution = size_mm
        volume = len(cells) * size_mm ** 3
    if len(lattice) > max_tets:
        raise ValueError(f'Structural grid exceeds {max_tets:,} tetrahedra.')
    keys = np.ravel_multi_index(tuple(lattice.transpose(2, 0, 1)), node_shape)
    unique, inverse = np.unique(keys, return_inverse=True)
    points = origin + resolution * np.column_stack(np.unravel_index(unique, node_shape))
    tets = np.reshape(inverse, keys.shape).astype(np.int32)
    if np.max(abs(np.stack((points.min(axis=0), points.max(axis=0))) - part.bounds)) > size_mm:
        raise ValueError('Structural grid lost a feature at the outer bounds.')
    vertices = points[tets]
    volumes = abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
    if abs(volumes.sum() / volume - 1) > 1e-10:
        raise ValueError('Transition tetrahedra do not cover the expected cell volume.')
    center = np.average(vertices.mean(axis=1), axis=0, weights=volumes)
    if np.linalg.norm(center - part.center_mass) > size_mm:
        raise ValueError('Structural grid centroid differs from the print geometry by over one cell.')
    return Mesh(points, tets), {'method': 'Center-sampled STL; conforming local block refinement' if refine_info
                                          else 'Center-sampled STL; six tetrahedra per voxel',
                                'voxel_count': len(cells), 'detached_voxels_discarded': dropped,
                                'detached_volume_mm3': detached_volume, 'grid_volume_mm3': float(volume),
                                'refine_divisions': refine_divisions, 'local_spacing_mm': size_mm / refine_divisions,
                                'grid_origin_mm': origin.tolist(), 'regional_column_volume_l1_error': regional_error,
                                'grid_centroid_mm': center.tolist(), **refine_info}
