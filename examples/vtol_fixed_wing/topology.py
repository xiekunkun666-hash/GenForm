"""Generate a conceptual VTOL side plate with multi-case, plane-stress SIMP.

Run from any directory with Python, NumPy, SciPy, and Shapely 2:
    python -B examples/vtol_fixed_wing/topology.py
"""

import argparse
import csv
import json
import os
from pathlib import Path

for thread_variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(thread_variable, "1")

import numpy as np
from scipy import ndimage, sparse
from scipy.linalg import solveh_banded
from scipy.sparse.linalg import splu
from shapely import box, contains_xy, union_all
from shapely.geometry import Point, Polygon
from shapely.geometry.polygon import orient


XMIN, XMAX, ZMIN, ZMAX = -24, 60, -17, 1.5
CELL, THICKNESS, YOUNG, POISSON, DENSITY = 0.5, 2.2, 1500.0, 0.39, 1010.0
PAD_RADIUS, FOOTPRINT_RADIUS, HOLE_DIAMETER = 2.5, 1.5, 2.1
VOLUME_TARGET, FILTER_RADIUS, ERSATZ, THRESHOLD = 0.53, 2.0, 1e-6, 0.48
ROUND_RADIUS, SIMPLIFY_TOLERANCE = 0.75, 0.06
DISPLACEMENT_LIMIT, STRESS_LIMIT = 0.75, 12.0
OBJECTIVE_TOL, DENSITY_TOL, STOP_WINDOW = 2e-4, 5e-3, 8
SIMP_STAGES = [(1, 30, 0.14), (2, 45, 0.12), (3, 700, 0.08)]
AIRCRAFT_MASS, GRAVITY = 0.070, 9.80665
PADS = {
    "front_lift": (-18, -4), "rear_lift": (51, -4),
    "front_wing": (8, -2), "rear_wing": (33, -2),
    "front_cradle": (12, -13), "rear_cradle": (28, -13),
}
CASES = {
    "rotors_balanced_3g": (3, [("front_lift", 0, 0.5), ("rear_lift", 0, 0.5)]),
    "rotors_front_heavy_2g": (2, [("front_lift", 0, 0.7), ("rear_lift", 0, 0.3)]),
    "rotors_rear_heavy_2g": (2, [("front_lift", 0, 0.3), ("rear_lift", 0, 0.7)]),
    "wing_lift_and_drag_2g": (2, [("front_wing", 0.1, 0.5), ("rear_wing", 0.1, 0.5)]),
}
NX, NZ = round((XMAX - XMIN) / CELL), round((ZMAX - ZMIN) / CELL)
NELEM = NX * NZ


def element_matrices():
    constitutive = YOUNG / (1 - POISSON**2) * np.array([
        [1, POISSON, 0], [POISSON, 1, 0], [0, 0, (1 - POISSON) / 2],
    ])
    gauss = (-1 / np.sqrt(3), 1 / np.sqrt(3))
    signs_x, signs_z = np.array([-1, 1, 1, -1]), np.array([-1, -1, 1, 1])
    stiffness = np.zeros((8, 8))
    stress_matrices = []
    for xi in gauss:
        for eta in gauss:
            deriv_x = signs_x * (1 + signs_z * eta) / (2 * CELL)
            deriv_z = signs_z * (1 + signs_x * xi) / (2 * CELL)
            strain = np.zeros((3, 8))
            strain[0, 0::2], strain[1, 1::2] = deriv_x, deriv_z
            strain[2, 0::2], strain[2, 1::2] = deriv_z, deriv_x
            stress = constitutive @ strain
            stress_matrices.append(stress)
            stiffness += THICKNESS * (CELL / 2)**2 * strain.T @ stress
    eigenvalues = np.linalg.eigvalsh(stiffness)
    if max(abs(eigenvalues[:3])) > 1e-8 or eigenvalues[3] <= 0:
        raise RuntimeError("Q4 element failed its rigid-mode check")
    return stiffness, np.stack(stress_matrices)


class PlateFE:
    def __init__(self):
        node_ids = np.arange((NX + 1) * (NZ + 1)).reshape(NZ + 1, NX + 1)
        self.element_nodes = np.stack([
            node_ids[:-1, :-1], node_ids[:-1, 1:], node_ids[1:, 1:], node_ids[1:, :-1],
        ], axis=-1).reshape(NELEM, 4)
        self.edofs = (2 * self.element_nodes[..., None] + np.arange(2)).reshape(NELEM, 8)
        self.rows = np.repeat(self.edofs, 8, axis=1)
        self.cols = np.tile(self.edofs, (1, 8))
        self.node_x, self.node_z = [grid.ravel() for grid in np.meshgrid(
            XMIN + CELL * np.arange(NX + 1), ZMIN + CELL * np.arange(NZ + 1),
        )]
        self.center_x, self.center_z = [grid.ravel() for grid in np.meshgrid(
            XMIN + CELL * (np.arange(NX) + 0.5), ZMIN + CELL * (np.arange(NZ) + 0.5),
        )]
        self.ndof = 2 * node_ids.size
        self.ke, self.stress_matrices = element_matrices()
        self.footprints = {
            name: np.flatnonzero((self.node_x - pos[0])**2 + (self.node_z - pos[1])**2
                                 <= FOOTPRINT_RADIUS**2)
            for name, pos in PADS.items()
        }
        self.support_dofs = {
            "front_cradle": (2 * self.footprints["front_cradle"][:, None] + np.arange(2)).ravel(),
            "rear_cradle": 2 * self.footprints["rear_cradle"] + 1,
        }
        self.fixed = np.concatenate(list(self.support_dofs.values()))
        permutation = np.arange(self.ndof).reshape(NZ + 1, NX + 1, 2).transpose(1, 0, 2).ravel()
        self.band_order = permutation
        self.band_inverse = np.argsort(permutation)
        band_rows, band_cols = self.band_inverse[self.rows], self.band_inverse[self.cols]
        self.band_width = int((band_rows - band_cols).max()) + 1
        self.band_fixed = self.band_inverse[self.fixed]
        band_free = np.ones(self.ndof, dtype=bool)
        band_free[self.band_fixed] = False
        keep = (band_rows >= band_cols) & band_free[band_rows] & band_free[band_cols]
        self.band_addresses = self.band_width * band_cols[keep] + band_rows[keep] - band_cols[keep]
        self.band_elements, coefficient_ids = np.nonzero(keep)
        self.band_coefficients = self.ke.ravel()[coefficient_ids]
        self.loads = np.zeros((self.ndof, len(CASES)))
        self.loads_by_pad = {}
        for index, (name, (load_factor, loads)) in enumerate(CASES.items()):
            per_side = AIRCRAFT_MASS * GRAVITY * load_factor / 2
            self.loads_by_pad[name] = {}
            for pad, x_fraction, z_fraction in loads:
                force_x, force_z = per_side * x_fraction, per_side * z_fraction
                self.loads_by_pad[name][pad] = [force_x, force_z]
                nodes = self.footprints[pad]
                self.loads[2 * nodes, index] += force_x / len(nodes)
                self.loads[2 * nodes + 1, index] += force_z / len(nodes)
        self.passive = np.zeros(NELEM, dtype=bool)
        self.disk_centers = np.zeros(NELEM, dtype=bool)
        for center_x, center_z in PADS.values():
            delta_x = np.maximum(abs(self.center_x - center_x) - CELL / 2, 0)
            delta_z = np.maximum(abs(self.center_z - center_z) - CELL / 2, 0)
            self.passive |= delta_x**2 + delta_z**2 <= PAD_RADIUS**2
            self.disk_centers |= ((self.center_x - center_x)**2 + (self.center_z - center_z)**2 <= PAD_RADIUS**2)

    def solve_simp(self, moduli):
        packed = np.bincount(self.band_addresses, weights=moduli[self.band_elements] * self.band_coefficients,
                             minlength=self.ndof * self.band_width)
        stiffness = packed.reshape(self.ndof, self.band_width).T
        stiffness[0, self.band_fixed] = YOUNG * THICKNESS
        reordered = solveh_banded(stiffness, self.loads[self.band_order], lower=True, overwrite_ab=True,
                                   check_finite=False)
        displacements = reordered[self.band_inverse]
        return displacements, np.sum(self.loads * displacements, axis=0)

    def solve(self, moduli, mask=None, check=False):
        if mask is None:
            mask = np.ones(NELEM, dtype=bool)
        active = np.unique(self.edofs[mask])
        required = np.union1d(self.fixed, np.flatnonzero(np.any(self.loads, axis=1)))
        if not np.all(np.isin(required, active)):
            raise RuntimeError("An attachment footprint has nodes outside the analyzed plate")
        free = np.setdiff1d(active, self.fixed, assume_unique=False)
        data = (moduli[mask, None] * self.ke.ravel()).ravel()
        stiffness = sparse.coo_matrix(
            (data, (self.rows[mask].ravel(), self.cols[mask].ravel())),
            shape=(self.ndof, self.ndof),
        ).tocsc()
        displacements = np.zeros_like(self.loads)
        displacements[free] = splu(stiffness[free, :][:, free]).solve(self.loads[free])
        compliance = np.sum(self.loads * displacements, axis=0)
        if np.any(~np.isfinite(compliance)) or np.any(compliance <= 0):
            raise RuntimeError("Invalid FEA compliance")
        if not check:
            return displacements, compliance
        residual = stiffness @ displacements - self.loads
        nodal_reactions = np.zeros_like(residual)
        nodal_reactions[self.fixed] = residual[self.fixed]
        equilibrated = (nodal_reactions + self.loads).reshape(-1, 2, len(CASES))
        force_error = np.sum(equilibrated, axis=0)
        moment_error = self.node_x @ equilibrated[:, 1, :] - self.node_z @ equilibrated[:, 0, :]
        if (np.max(abs(residual[free])) > 1e-6 or np.max(abs(force_error)) > 1e-5
                or np.max(abs(moment_error)) > 1e-3):
            raise RuntimeError("FEA failed residual or force/moment equilibrium checks")
        energy = np.sum(displacements * (stiffness @ displacements), axis=0)
        if not np.allclose(energy, compliance, rtol=1e-8, atol=1e-8):
            raise RuntimeError("FEA failed strain-energy/work balance")
        stress = np.einsum("gsi,eic->egsc", self.stress_matrices, displacements[self.edofs[mask]])
        sigma_x, sigma_z, shear = np.moveaxis(stress, 2, 0)
        von_mises = np.sqrt(sigma_x**2 - sigma_x * sigma_z + sigma_z**2 + 3 * shear**2)
        nodal_magnitude = np.linalg.norm(displacements.reshape(-1, 2, len(CASES)), axis=1)
        results = {}
        for index, name in enumerate(CASES):
            results[name] = {
                "compliance_n_mm": float(compliance[index]),
                "max_resultant_displacement_mm": float(nodal_magnitude[:, index].max()),
                "peak_gauss_von_mises_mpa": float(von_mises[:, :, index].max()),
                "max_loaded_pad_displacement_mm": {
                    pad: float(nodal_magnitude[self.footprints[pad], index].max())
                    for pad in self.loads_by_pad[name]
                },
                "support_reactions_xz_n": {
                    pad: [float(residual[dofs[dofs % 2 == axis], index].sum()) for axis in range(2)]
                    for pad, dofs in self.support_dofs.items()
                },
                "force_balance_error_n": float(np.max(abs(force_error[:, index]))),
                "moment_balance_error_n_mm": float(abs(moment_error[index])),
            }
        return results


def density_filter():
    ids = np.arange(NELEM).reshape(NZ, NX)
    rows, cols, weights = [], [], []
    reach = int(np.ceil(FILTER_RADIUS / CELL))
    for delta_z in range(-reach, reach + 1):
        for delta_x in range(-reach, reach + 1):
            weight = FILTER_RADIUS - CELL * np.hypot(delta_x, delta_z)
            if weight <= 0:
                continue
            row_z = slice(max(0, -delta_z), min(NZ, NZ - delta_z))
            row_x = slice(max(0, -delta_x), min(NX, NX - delta_x))
            col_z = slice(max(0, delta_z), min(NZ, NZ + delta_z))
            col_x = slice(max(0, delta_x), min(NX, NX + delta_x))
            row_ids = ids[row_z, row_x].ravel()
            rows.append(row_ids)
            cols.append(ids[col_z, col_x].ravel())
            weights.append(np.full(row_ids.size, weight))
    matrix = sparse.csr_matrix((np.concatenate(weights), (np.concatenate(rows), np.concatenate(cols))),
                               shape=(NELEM, NELEM))
    return (sparse.diags(1 / np.asarray(matrix.sum(axis=1)).ravel()) @ matrix).tocsr()


def optimality_update(raw, slope, volume_slope, target, move):
    ratio = np.maximum(-slope / volume_slope, 1e-30)
    low, high = 0.0, float(ratio.max()) * 4
    minimum, maximum = np.maximum(0.001, raw - move), np.minimum(1.0, raw + move)
    for _ in range(72):
        multiplier = (low + high) / 2
        candidate = np.clip(raw * (ratio / multiplier)**0.4, minimum, maximum)
        error = float(volume_slope @ candidate) - target
        if abs(error) < 2e-8:
            return candidate
        if error > 0:
            low = multiplier
        else:
            high = multiplier
    raise RuntimeError("Optimality-criteria update did not meet its volume budget")


def optimize(fe, baseline):
    matrix = density_filter()
    design = ~fe.passive
    design_matrix = matrix[design][:, design].tocsr()
    passive_contribution = np.asarray(matrix[design][:, fe.passive].sum(axis=1)).ravel()
    volume_slope = np.asarray(design_matrix.sum(axis=0)).ravel() / NELEM
    fixed_volume = (fe.passive.sum() + passive_contribution.sum()) / NELEM
    free_volume = VOLUME_TARGET - fixed_volume
    raw = np.full(design.sum(), free_volume / volume_slope.sum())
    normalization = np.array([baseline[name]["compliance_n_mm"] for name in CASES])
    history = []
    for power, max_iterations, move in SIMP_STAGES:
        stage_objectives = []
        stage_changes = []
        for iteration in range(1, max_iterations + 1):
            physical = np.ones(NELEM)
            physical[design] = design_matrix @ raw + passive_contribution
            moduli = ERSATZ + (1 - ERSATZ) * physical**power
            displacements, compliance = fe.solve_simp(moduli)
            element_displacements = displacements[fe.edofs[design]]
            energies = np.sum(element_displacements * (fe.ke @ element_displacements), axis=1)
            energy = (energies / normalization).mean(axis=1)
            slope = design_matrix.T @ (-(1 - ERSATZ) * power * physical[design]**(power - 1) * energy)
            next_raw = optimality_update(raw, slope, volume_slope, free_volume, move)
            objective = float(np.mean(compliance / normalization))
            density_change = float(np.max(abs(design_matrix @ (next_raw - raw))))
            history.append([len(history) + 1, power, iteration, objective, physical.mean(),
                            density_change, *compliance])
            stage_objectives.append(objective)
            stage_changes.append(density_change)
            if iteration == 1 or iteration % 25 == 0:
                print(f"p={power} iteration={iteration}: J={objective:.6f}, "
                      f"volume={physical.mean():.6f}, dx={density_change:.5f}", flush=True)
            if power == 3 and len(stage_objectives) >= STOP_WINDOW:
                recent = stage_objectives[-STOP_WINDOW:]
                objective_span = (max(recent) - min(recent)) / objective
                if objective_span <= OBJECTIVE_TOL and max(stage_changes[-STOP_WINDOW:]) <= DENSITY_TOL:
                    print(f"Converged at p={power} iteration={iteration}: J={objective:.6f}, "
                          f"relative window span={objective_span:.3g}, dx={density_change:.5f}", flush=True)
                    return physical, history, objective_span
            raw = next_raw
    raise RuntimeError("Final SIMP stage did not meet the convergence criteria")


def edge_components(mask):
    labels, count = ndimage.label(mask.reshape(NZ, NX))
    return labels.ravel(), count


def outline_ring(ring):
    return [[round(coord_x, 4), round(coord_z, 4)] for coord_x, coord_z in ring.coords[:-1]]


def recover_geometry(fe, physical):
    mask = physical >= THRESHOLD
    labels, component_count = edge_components(mask)
    pad_labels = np.unique(labels[fe.passive])
    if len(pad_labels) != 1 or pad_labels[0] == 0:
        raise RuntimeError("Thresholding separated one or more mounting pads")
    retained = labels == pad_labels[0]
    runs = []
    for row, material in enumerate(retained.reshape(NZ, NX)):
        transitions = np.flatnonzero(np.diff(np.r_[False, material, False]))
        for first, last in transitions.reshape(-1, 2):
            low_z = ZMIN + row * CELL
            runs.append(box(XMIN + first * CELL, low_z, XMIN + last * CELL, low_z + CELL))
    raw_polygon = union_all(runs)
    if raw_polygon.geom_type != "Polygon" or not raw_polygon.is_valid:
        raise RuntimeError("Retained grid union is not a single valid polygon")
    rounded = (raw_polygon.buffer(-ROUND_RADIUS, quad_segs=8).buffer(ROUND_RADIUS, quad_segs=8)
               .buffer(ROUND_RADIUS, quad_segs=8).buffer(-ROUND_RADIUS, quad_segs=8))
    pad_disks = [Point(pos).buffer(PAD_RADIUS + SIMPLIFY_TOLERANCE + 0.02, quad_segs=32) for pos in PADS.values()]
    geometry = union_all([rounded, *pad_disks]).intersection(box(XMIN, ZMIN, XMAX, ZMAX))
    geometry = geometry.simplify(SIMPLIFY_TOLERANCE, preserve_topology=True)
    if geometry.geom_type != "Polygon" or not geometry.is_valid:
        raise RuntimeError("Rounded profile is not a single valid polygon")
    geometry = orient(geometry, sign=1)
    outside = outline_ring(geometry.exterior)
    cutouts = [outline_ring(ring) for ring in geometry.interiors]
    geometry = Polygon(outside, cutouts)
    if not geometry.is_valid or not all(geometry.covers(Point(pos).buffer(PAD_RADIUS, quad_segs=64))
                                        for pos in PADS.values()):
        raise RuntimeError("Final coordinates fail the validity or mounting-pad coverage check")
    raster = contains_xy(geometry, fe.center_x, fe.center_z)
    if edge_components(raster)[1] != 1 or not np.all(raster[fe.disk_centers]):
        raise RuntimeError("Revoxelized profile is disconnected or lost a pad interior element")
    return geometry, outside, cutouts, retained, raster, component_count, int(mask.sum() - retained.sum())


def mass_properties(area):
    kg = area * THICKNESS * DENSITY / 1e9
    full_area = (XMAX - XMIN) * (ZMAX - ZMIN)
    return {"area_mm2": float(area), "one_plate_kg": float(kg), "two_plates_kg": float(2 * kg),
            "mass_reduction_vs_full_fraction": float(1 - area / full_area)}


def svg_document(geometry, baseline, checks, mass):
    scale = 460 / (XMAX - XMIN)
    frame_height = (ZMAX - ZMIN) * scale
    def screen_x(value):
        return (value - XMIN) * scale + 25

    def screen_z(value, top):
        return (ZMAX - value) * scale + top

    def svg_ring(ring, top):
        coordinates = " ".join(f"{screen_x(xx):.2f},{screen_z(zz, top):.2f}" for xx, zz in ring.coords[:-1])
        return f"M {coordinates} Z"

    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 510 392" width="1020" height="784">',
           '<rect width="510" height="392" fill="#f3f6f7"/>',
           '<g font-family="sans-serif" fill="#203444">',
           '<text x="25" y="26" font-size="18" font-weight="bold">VTOL side plate | Multi-case topology</text>',
           f'<text x="25" y="43" font-size="9">{XMAX-XMIN:g} × {ZMAX-ZMIN:g} mm envelope · {THICKNESS:g} mm SLS PA12 · aft → / up ↑ · one of two identical plates</text>',
           '<text x="25" y="65" font-size="12" font-weight="bold">01  Full envelope and assumed load locations</text>',
           f'<rect x="25" y="76" width="460" height="{frame_height:.2f}" rx="1" fill="#d8e3e8" stroke="#8a9fa9"/>',
           f'<text x="25" y="190" font-size="12" font-weight="bold">02  Connected rounded profile and Ø{HOLE_DIAMETER:g} CAD hole centres</text>',
           f'<rect x="25" y="201" width="460" height="{frame_height:.2f}" fill="none" stroke="#b0bec3" stroke-dasharray="3 3"/>']
    outline = " ".join(svg_ring(ring, 201) for ring in [geometry.exterior, *geometry.interiors])
    svg.append(f'<path d="{outline}" fill="#254b5c" stroke="#163645" stroke-width="0.6" fill-rule="evenodd"/>')
    for name, (coord_x, coord_z) in PADS.items():
        cx, cy = screen_x(coord_x), screen_z(coord_z, 76)
        color = "#b34e20" if "lift" in name else "#087d75" if "wing" in name else "#5e4d91"
        svg.append(f'<circle cx="{cx}" cy="{cy}" r="{PAD_RADIUS * scale:.2f}" fill="none" stroke="{color}" stroke-width="1"/>')
        if "cradle" in name:
            svg.append(f'<path d="M {cx},{cy} l -4,6 h 8 Z M {cx-6},{cy+8} h 12" fill="none" stroke="{color}"/>')
        else:
            svg.append(f'<path d="M {cx},{cy+3} v -21 m -3,4 l 3,-4 3,4" fill="none" stroke="{color}" stroke-width="1.4"/>')
        if "wing" in name:
            svg.append(f'<path d="M {cx+2},{cy} h 15 m -4,-3 l 4,3 -4,3" fill="none" stroke="{color}" stroke-width="1.4"/>')
        svg.append(f'<circle cx="{cx}" cy="{screen_z(coord_z, 201)}" r="{HOLE_DIAMETER * scale / 2:.2f}" fill="#f3f6f7" stroke="{color}"/>')
    max_deflection = max(case["max_resultant_displacement_mm"] for case in checks.values())
    base_deflection = max(case["max_resultant_displacement_mm"] for case in baseline.values())
    svg.extend([
        '<text x="25" y="309" font-size="9"><tspan fill="#b34e20">Rotor thrust ↑</tspan>'
        ' · <tspan fill="#087d75">Wing lift ↑ / drag →</tspan> · <tspan fill="#5e4d91">Cradle pin / Z support</tspan></text>',
        f'<text x="25" y="328" font-size="11">Mass per plate: {mass_properties((XMAX - XMIN) * (ZMAX - ZMIN))["one_plate_kg"]*1000:.2f} g → {mass["one_plate_kg"]*1000:.2f} g '
        f'({mass["mass_reduction_vs_full_fraction"]:.1%} less; before printing holes)</text>',
        f'<text x="25" y="346" font-size="11">Worst case deflection: {base_deflection:.3f} → {max_deflection:.3f} mm '
        f'({DISPLACEMENT_LIMIT:g} mm screening limit)</text>',
        '<text x="25" y="367" font-size="9">Concept-level in-plane analysis only. Loads and supports are assumed; holes are omitted in FEA.</text>',
        '</g></svg>',
    ])
    return "\n".join(svg) + "\n"


def main(output=None):
    output = output or Path(__file__).resolve().parents[2] / "models" / "vtol_fixed_wing"
    output.mkdir(parents=True, exist_ok=True)
    fe = PlateFE()
    full_moduli = np.ones(NELEM)
    baseline = fe.solve(full_moduli, check=True)
    _, independent_compliance = fe.solve_simp(full_moduli)
    if not np.allclose(independent_compliance, [case["compliance_n_mm"] for case in baseline.values()], rtol=1e-9):
        raise RuntimeError("Banded and sparse solvers disagree on the full plate")
    physical, history, objective_span = optimize(fe, baseline)
    geometry, outside, cutouts, retained, raster, original_components, dropped = recover_geometry(fe, physical)
    raw_checks = fe.solve(full_moduli, mask=retained, check=True)
    polygon_checks = fe.solve(full_moduli, mask=raster, check=True)
    for name, results in [("thresholded", raw_checks), ("rounded polygon raster", polygon_checks)]:
        for case, result in results.items():
            if (result["max_resultant_displacement_mm"] > DISPLACEMENT_LIMIT
                    or result["peak_gauss_von_mises_mpa"] > STRESS_LIMIT):
                raise RuntimeError(f"{name}, {case} failed its screening limits: {result}")
    mass = mass_properties(geometry.area)
    document = {
        "outline_mm": outside,
        "cutouts_mm": cutouts,
        "mount_holes_mm": [[*pos, HOLE_DIAMETER] for pos in PADS.values()],
        "plate": {"axis_convention": "X aft; Z up", "identical_plate_count": 2, "thickness_mm": THICKNESS,
                  "domain_xz_mm": [[XMIN, XMAX], [ZMIN, ZMAX]], "material": "SLS PA12 (nominal isotropic values)",
                  "youngs_modulus_mpa": YOUNG, "poisson_ratio": POISSON, "density_kg_m3": DENSITY},
        "mounting_pads": {"centers_xz_mm": PADS, "solid_radius_mm": PAD_RADIUS,
                          "nodal_force_and_support_footprint_radius_mm": FOOTPRINT_RADIUS},
        "load_model": {"aircraft_mass_kg_assumed": AIRCRAFT_MASS, "share_per_plate": 0.5, "gravity_m_s2": GRAVITY,
                       "front_cradle": "All nodes in circle fixed in X and Z (distributed pin idealization).",
                       "rear_cradle": "All nodes in circle fixed in Z only (distributed roller idealization).",
                       "distribution": "Uniform nodal forces inside each loaded mounting footprint.",
                       "cases": {name: {"vertical_load_factor": CASES[name][0], "pad_forces_xz_n": loads}
                                 for name, loads in fe.loads_by_pad.items()}},
        "optimization": {"method": "Plane stress with fully integrated bilinear Q4 elements; banded Cholesky in SIMP, "
                                    "sparse direct solve in verification, density filter with exact adjoint sensitivity "
                                    "and optimality criteria.",
                         "objective": "Equal-weight mean of each load-case compliance divided by its full-plate compliance",
                         "cell_mm": CELL, "element_count_xz": [NX, NZ], "filter_radius_mm": FILTER_RADIUS,
                         "target_filtered_volume_fraction_including_pads": VOLUME_TARGET,
                         "final_filtered_volume_fraction": float(physical.mean()),
                         "penalty_sequence": [stage[0] for stage in SIMP_STAGES],
                         "iterations_per_penalty": [sum(row[1] == stage[0] for row in history) for stage in SIMP_STAGES],
                         "ersatz_modulus_ratio_in_simp_only": ERSATZ, "final_normalized_compliance": history[-1][3],
                         "final_compliance_n_mm": dict(zip(CASES, map(float, history[-1][6:]))),
                         "convergence": {"window_iterations": STOP_WINDOW, "objective_relative_span_limit": OBJECTIVE_TOL,
                                         "actual_objective_relative_span": objective_span,
                                         "filtered_density_step_max_limit": DENSITY_TOL,
                                         "actual_max_density_step_over_window": max(row[5] for row in history[-STOP_WINDOW:])}},
        "geometry": {"threshold": THRESHOLD, "components_before_island_removal": original_components,
                     "discarded_island_elements": dropped, "edge_connected_components_retained_mask": 1,
                     "edge_connected_components_polygon_center_raster": 1, "polygon_valid": True,
                     "all_mount_pad_disks_covered": True, "rounding_buffer_radius_mm": ROUND_RADIUS,
                     "simplification_tolerance_mm": SIMPLIFY_TOLERANCE,
                     "cells_changed_by_polygon_center_raster": int(np.count_nonzero(raster != retained)),
                     "representation": "Connected cell union rounded and simplified; outer CCW, interior rings CW, "
                                       "all rings open in JSON. Polygon area is used for CAD mass. The final profile is "
                                       "separately sampled at Q4 cell centers; its FEA remains rectilinear."},
        "mass_before_drilling": {"full_plate": mass_properties(NELEM * CELL**2),
                                 "retained_binary_grid": mass_properties(retained.sum() * CELL**2),
                                 "rounded_cad_profile": mass},
        "fea": {"full_plate": baseline, "retained_binary_grid": raw_checks,
                "rounded_cad_profile_center_raster": polygon_checks},
        "screening": {"max_resultant_displacement_limit_mm": DISPLACEMENT_LIMIT,
                      "peak_gauss_von_mises_limit_mpa": STRESS_LIMIT, "all_binary_cases_pass": True,
                      "basis": "Illustrative concept screening limits, not aircraft requirements or material allowables. "
                               "Stress is a sampled gross-section result and is mesh/constraint dependent."},
        "limitations": ["Mount holes are CAD drill locations only; omitted from the FEA, pad stiffness and reported mass.",
                        "Idealized distributed supports introduce artificial local stiffness; reactions are not a joint model.",
                        "Linear static, in-plane loading only; no bending out of plane, buckling, joints, fatigue, "
                        "crash, dynamic, thermal or flightworthiness assessment."],
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "topology.json").write_text(json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (output / "topology.svg").write_text(svg_document(geometry, baseline, polygon_checks, mass), encoding="utf-8")
    with (output / "topology_convergence.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["iteration", "penalty", "stage_iteration", "normalized_compliance", "volume_fraction",
                         "max_filtered_density_step", *(f"{name}_n_mm" for name in CASES)])
        writer.writerows(history)
    print(f"Wrote JSON/SVG/CSV: {len(outside)} outer vertices, {len(cutouts)} cutouts, "
          f"{mass['one_plate_kg']*1000:.2f} g per plate ({mass['mass_reduction_vs_full_fraction']:.2%} less).")
    for name, result in polygon_checks.items():
        print(f"{name}: C={result['compliance_n_mm']:.3f} N mm, "
              f"max displacement={result['max_resultant_displacement_mm']:.3f} mm, "
              f"peak von Mises={result['peak_gauss_von_mises_mpa']:.2f} MPa")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    main(parser.parse_args().output)
