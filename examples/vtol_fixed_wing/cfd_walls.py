"""Lattice-center occupancy and subcell shell intersections for D3Q19 walls."""

import numpy as np

from analysis_job import CLOUDWING_ASSEMBLIES, CLOUDWING_ASSEMBLY
from cruise_lbm import ray_crossings_at
from cruise_opencl import DIRECTIONS


SURFACE_TOL = 1e-9


def cloudwing_profile(folder):
    return any((folder / assembly).is_file() for assembly in CLOUDWING_ASSEMBLIES if assembly != CLOUDWING_ASSEMBLY)


def grid_center_phase(origin, spacing):
    """XYZ center phases relative to model zero, expressed as a fraction of one cell."""
    return np.mod(np.round(np.asarray(origin) / spacing + .5, 12), 1.).tolist()


def _material_intervals(vertices, faces, columns_x, columns_y, part, direction):
    columns, crossings = ray_crossings_at(vertices, faces, columns_x, columns_y, half_open=True)
    order = np.lexsort((crossings, columns))
    columns, crossings = columns[order], crossings[order]
    if len(columns) % 2 or np.any(columns[::2] != columns[1::2]):
        raise ValueError(f'Part {part}: odd surface crossings on D3Q19 direction {tuple(direction)}.')
    start, end = crossings[::2], crossings[1::2]
    nonzero = end - start > SURFACE_TOL
    return columns[::2][nonzero], start[nonzero], end[nonzero]


def surface_walls(vertices, faces, face_part, origin, spacing, shape):
    """Pair watertight-part crossings on exact D3Q19 rays without filling cavities.

    Mark solid centers by vertical parity. Block a fluid–fluid link when its
    segment crosses a positive length of material, even if neither center hits
    the skin. Both link directions will reflect at the midpoint, just as on an
    ordinary voxel wall. The wall location itself is still first-order geometry.
    """
    grid_vertices = (vertices - origin) / spacing - .5
    shape_array = np.asarray(shape)
    extent_vertices = grid_vertices[np.unique(faces)]
    if np.any(extent_vertices.min(axis=0) < 1.5) or np.any(extent_vertices.max(axis=0) > shape_array - 2.5):
        raise ValueError('Input geometry must be at least two cells from every outer domain face.')
    parts = {int(part): faces[face_part == part] for part in np.unique(face_part)}
    part_cells = {}
    solid = np.zeros(shape, dtype=bool)
    subcell = []
    for direction_id in (5, 1, 3, 7, 9, 11, 13, 15, 17):
        direction = DIRECTIONS[direction_id]
        major = int(np.flatnonzero(direction)[0])
        transverse = [axis for axis in range(3) if axis != major]
        slopes = direction[transverse]
        offsets = (shape_array[major] - 1) * np.minimum(-slopes, 0)
        counts = shape_array[transverse] + (shape_array[major] - 1) * abs(slopes)
        rays = [np.arange(offset, offset + count, dtype=float) for offset, count in zip(offsets, counts, strict=True)]
        sheared = grid_vertices[:, [*transverse, major]].copy()
        sheared[:, :2] -= sheared[:, 2, None] * slopes
        candidate_cells = []
        for part, selected in parts.items():
            columns, start, end = _material_intervals(sheared, selected, *rays, part, direction)
            ray_indices = np.column_stack(np.divmod(columns, counts[1])) + offsets
            if major == 2:
                local = np.zeros_like(solid)
                levels = (range(int(np.ceil(start.min() - SURFACE_TOL)), int(np.floor(end.max() + SURFACE_TOL)) + 1)
                          if start.size else ())
                for level in levels:
                    occupied = ray_indices[(start <= level + SURFACE_TOL) & (end >= level - SURFACE_TOL)]
                    local[occupied[:, 0], occupied[:, 1], level] = True
                solid |= local
                part_cells[part] = int(local.sum())
            first = np.floor(start + SURFACE_TOL).astype(np.intp)
            last = np.ceil(end - SURFACE_TOL).astype(np.intp) - 1
            for levels, active in ((first, first <= last), (last, last > first)):
                levels = levels[active]
                nodes = np.empty((len(levels), 3), dtype=np.intp)
                nodes[:, major] = levels
                nodes[:, transverse] = ray_indices[active] + levels[:, None] * slopes
                candidate_cells.append(np.ravel_multi_index(nodes.T, shape))
        candidate = np.unique(np.concatenate(candidate_cells))
        shift = int(direction @ np.array([shape[1] * shape[2], shape[2], 1]))
        flat = solid.ravel()
        candidate = candidate[~flat[candidate] & ~flat[candidate + shift]]
        subcell.append(np.column_stack((candidate, np.full(len(candidate), direction_id))).astype(np.int32))
    return solid, np.concatenate(subcell), part_cells
