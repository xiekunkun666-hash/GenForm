"""Run with python -B examples/vtol_fixed_wing/aero.py (NumPy and SciPy)."""

import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from platform import python_version
from xml.sax.saxutils import escape

import numpy as np
import scipy
from scipy.linalg import solve


RHO = 1.225
MU = 1.81e-5
SPEED = 14.0
MASS = 0.070
GRAVITY = 9.80665
CG = np.array([0.012, 0.0, 0.0045])
WAKE_AXIS = np.array([1.0, 0.0, 0.0])
Q = 0.5 * RHO * SPEED**2
MESHES = (((20, 3), (12, 2)), ((36, 5), (24, 4)), ((64, 8), (42, 6)))
ALPHAS = np.linspace(-4, 8, 25)
REFINE_ALPHA = 4.0


@dataclass(frozen=True)
class Surface:
    name: str
    airfoil_reference: str
    span_m: float
    root_le_x_m: float
    tip_le_x_m: float
    root_chord_m: float
    tip_chord_m: float
    chord_plane_z_m: float

    @property
    def area(self):
        return self.span_m * (self.root_chord_m + self.tip_chord_m) / 2

    @property
    def mac(self):
        root, tip = self.root_chord_m, self.tip_chord_m
        return (2 / 3) * (root**2 + root * tip + tip**2) / (root + tip)

    def point(self, span, chord_fraction):
        eta = np.abs(span) / (self.span_m / 2)
        leading_edge = self.root_le_x_m + eta * (self.tip_le_x_m - self.root_le_x_m)
        chord = self.root_chord_m + eta * (self.tip_chord_m - self.root_chord_m)
        return np.stack((leading_edge + chord_fraction * chord, span,
                         np.full_like(span, self.chord_plane_z_m)), axis=-1)


WING = Surface("wing", "NACA 0012", 0.290, 0.0, 0.0082, 0.0471, 0.0290, 0.0045)
TAIL = Surface("horizontal_tail", "NACA 0009", 0.145, 0.1332, 0.1360, 0.0272, 0.0190, 0.0130)
SURFACES = (WING, TAIL)


@dataclass
class Lattice:
    surface: Surface
    span_panels: int
    chord_panels: int
    bound_left: np.ndarray
    bound_right: np.ndarray
    control: np.ndarray
    te_edges: np.ndarray

    @classmethod
    def build(cls, surface, span_panels, chord_panels):
        edges = surface.span_m / 2 * np.sin(np.linspace(-np.pi / 2, np.pi / 2, span_panels + 1))
        chord_edges = (1 - np.cos(np.linspace(0, np.pi, chord_panels + 1))) / 2
        widths = np.diff(chord_edges)
        bound = chord_edges[:-1] + 0.25 * widths
        controls = chord_edges[:-1] + 0.75 * widths
        left, right = edges[:-1], edges[1:]
        panel_left = np.tile(left, chord_panels)
        panel_right = np.tile(right, chord_panels)
        panel_bound = np.repeat(bound, span_panels)
        panel_controls = np.repeat(controls, span_panels)
        return cls(surface, span_panels, chord_panels,
                   surface.point(panel_left, panel_bound),
                   surface.point(panel_right, panel_bound),
                   surface.point((panel_left + panel_right) / 2, panel_controls),
                   surface.point(edges, 1.0))

    def te_nodes_for_panels(self):
        return (np.tile(self.te_edges[:-1], (self.chord_panels, 1)),
                np.tile(self.te_edges[1:], (self.chord_panels, 1)))

    def strip_gamma(self, gamma):
        return gamma.reshape(self.chord_panels, self.span_panels).sum(axis=0)


def norm(vectors):
    return np.sqrt(np.einsum("...i,...i->...", vectors, vectors))


def finite_normal(points, starts, ends):
    """Vertical velocity at every point per unit circulation of each finite segment."""
    first = points[:, None, :] - starts[None, :, :]
    second = points[:, None, :] - ends[None, :, :]
    segment = ends - starts
    cross = np.cross(segment[None, :, :], first)
    square = np.einsum("...i,...i->...", cross, cross)
    projection = np.einsum("pvi,vi->pv", first / norm(first)[..., None] - second / norm(second)[..., None], segment)
    numerator = cross[..., 2] * projection
    return np.divide(numerator, 4 * np.pi * square, out=np.zeros_like(square), where=square > 0)


def semi_infinite_normal(points, starts, stream):
    """Vertical velocity of lines issuing downstream from their origins."""
    offset = points[:, None, :] - starts[None, :, :]
    cross = np.cross(stream, offset)
    square = np.einsum("...i,...i->...", cross, cross)
    alignment = np.einsum("...i,i->...", offset, stream) / norm(offset)
    return cross[..., 2] * (1 + alignment) / (4 * np.pi * square)


def wind_axes(alpha_deg):
    alpha = np.deg2rad(alpha_deg)
    return np.array([np.cos(alpha), 0.0, np.sin(alpha)]), np.array([-np.sin(alpha), 0.0, np.cos(alpha)])


def trefftz_loads(wake, density):
    """Drag from crossflow in a far-wake plane; wake elements are (TE nodes, strip circulation)."""
    nodes = [edges[:, 1:] for edges, _ in wake]
    strengths = np.concatenate([-np.diff(np.pad(gamma, 1)) for _, gamma in wake])
    centers = np.concatenate([(edge[:-1] + edge[1:]) / 2 for edge in nodes])
    widths = np.concatenate([np.diff(edge, axis=0) for edge in nodes])
    offset = centers[:, None, :] - np.concatenate(nodes)[None, :, :]
    distance_squared = np.einsum("...i,...i->...", offset, offset)
    swirl = strengths / (2 * np.pi * distance_squared)
    vertical = np.sum(swirl * offset[..., 0], axis=1)
    lateral = -np.sum(swirl * offset[..., 1], axis=1)
    all_gamma = np.concatenate([gamma for _, gamma in wake])
    drag = 0.5 * density * all_gamma * (lateral * widths[:, 1] - vertical * widths[:, 0])
    breaks = np.cumsum([len(gamma) for _, gamma in wake])[:-1]
    return np.split(drag, breaks), vertical


class VortexSystem:
    """Thin-surface horseshoes closed along panel edges to the physical trailing edges."""

    def __init__(self, surfaces, mesh):
        self.lattices = [Lattice.build(surface, *size) for surface, size in zip(surfaces, mesh, strict=True)]
        self.left = np.concatenate([lattice.bound_left for lattice in self.lattices])
        self.right = np.concatenate([lattice.bound_right for lattice in self.lattices])
        points = np.concatenate([lattice.control for lattice in self.lattices])
        trailing = [lattice.te_nodes_for_panels() for lattice in self.lattices]
        te_left = np.concatenate([pair[0] for pair in trailing])
        te_right = np.concatenate([pair[1] for pair in trailing])
        self.surface_cuts = np.cumsum([len(lattice.control) for lattice in self.lattices])[:-1]
        self.matrix = (finite_normal(points, self.left, self.right)
                       + finite_normal(points, self.right, te_right)
                       + finite_normal(points, te_left, self.left)
                       + semi_infinite_normal(points, te_right, WAKE_AXIS)
                       - semi_infinite_normal(points, te_left, WAKE_AXIS))
        self.unit_rhs = np.full(len(points), -SPEED)
        self.gamma_per_sin_alpha = solve(self.matrix, self.unit_rhs)

    def evaluate(self, alpha_deg, check_isolated=False):
        stream, lift_axis = wind_axes(alpha_deg)
        rhs = self.unit_rhs * stream[2]
        gamma = self.gamma_per_sin_alpha * stream[2]
        separate_gamma = np.split(gamma, self.surface_cuts)
        wake = [(lattice.te_edges, lattice.strip_gamma(surface_gamma))
                for lattice, surface_gamma in zip(self.lattices, separate_gamma)]
        drag, _ = trefftz_loads(wake, RHO)
        bound_mid = (self.left + self.right) / 2
        panel_force = (RHO * SPEED * gamma[:, None]) * np.cross(stream, self.right - self.left)
        panel_moment = np.cross(bound_mid - CG, panel_force)[:, 1]
        lift = panel_force @ lift_axis
        lift_by_surface = [float(forces.sum()) for forces in np.split(lift, self.surface_cuts)]
        moment_by_surface = [float(moments.sum()) for moments in np.split(panel_moment, self.surface_cuts)]
        total_lift, total_drag, total_moment = sum(lift_by_surface), float(sum(part.sum() for part in drag)), sum(moment_by_surface)
        values = {
            "alpha_deg": float(alpha_deg),
            "CL": total_lift / (Q * WING.area),
            "CDi": total_drag / (Q * WING.area),
            "Cm_cg": total_moment / (Q * WING.area * WING.mac),
            "lift_N": total_lift,
            "induced_drag_N": total_drag,
            "pitching_moment_cg_Nm": total_moment,
            "wing_lift_N": lift_by_surface[0],
            "tail_lift_N": lift_by_surface[1],
            "wing_pitching_moment_cg_Nm": moment_by_surface[0],
            "tail_pitching_moment_cg_Nm": moment_by_surface[1],
        }
        spanload = {}
        for lattice, (edges, strip_gamma), strip_drag in zip(self.lattices, wake, drag):
            spanload[lattice.surface.name] = {
                "y_m": ((edges[1:, 1] + edges[:-1, 1]) / 2).tolist(),
                "circulation_m2_s": strip_gamma.tolist(),
                "lift_per_span_N_m": (RHO * SPEED * strip_gamma).tolist(),
                "trefftz_strip_drag_N": strip_drag.tolist(),
            }
        peak_gamma = max(np.max(np.abs(gamma)), 1e-15)
        mirror_error = max(np.max(np.abs(block - block[:, ::-1]))
                           for lattice, part in zip(self.lattices, separate_gamma)
                           for block in [part.reshape(lattice.chord_panels, lattice.span_panels)])
        checks = {"max_normal_residual_over_U": float(np.max(np.abs(self.matrix @ gamma - rhs)) / SPEED),
                  "max_mirror_gamma_error_over_peak": float(mirror_error / peak_gamma)}
        if check_isolated:
            cuts = (0, *self.surface_cuts, len(gamma))
            isolated = []
            for start, stop in zip(cuts[:-1], cuts[1:]):
                indices = slice(start, stop)
                isolated_gamma = solve(self.matrix[indices, indices], rhs[indices])
                isolated.append(float(RHO * SPEED * isolated_gamma @ (self.right[indices, 1] - self.left[indices, 1])))
            checks["isolated_lift_N"] = dict(zip((lattice.surface.name for lattice in self.lattices), isolated))
            checks["coupled_lift_N"] = dict(zip((lattice.surface.name for lattice in self.lattices), lift_by_surface))
            checks["coupled_minus_isolated_lift_N"] = dict(zip(
                (lattice.surface.name for lattice in self.lattices), np.subtract(lift_by_surface, isolated).tolist()))
        return values, spanload, checks


def analytical_checks():
    rectangle = Surface("check_rectangle", "ideal flat plate", 2.0, 0.0, 0.0, 1.0, 1.0, 0.0)
    single = VortexSystem((rectangle,), ((1, 1),))
    actual = float(single.matrix[0, 0])
    distance, semispan = 0.5, rectangle.span_m / 2
    expected = -(np.hypot(distance, semispan) + distance) / (2 * np.pi * distance * semispan)
    if not np.isclose(actual, expected, rtol=1e-12, atol=0):
        raise RuntimeError("The single-horseshoe influence disagrees with Biot–Savart.")
    span, peak_gamma = 1.6, 2.0
    axis = np.linspace(-np.pi / 2, np.pi / 2, 513)
    y_edges = span / 2 * np.sin(axis)
    y_mid = (y_edges[1:] + y_edges[:-1]) / 2
    gamma = peak_gamma * np.sqrt(1 - (2 * y_mid / span)**2)
    zeros = np.zeros_like(y_edges)
    edges = np.column_stack((zeros, y_edges, zeros))
    strip_drag, vertical = trefftz_loads([(edges, gamma)], RHO)
    elliptic_actual = float(strip_drag[0].sum())
    elliptic_expected = float(RHO * np.pi * peak_gamma**2 / 8)
    drag_error = abs(elliptic_actual / elliptic_expected - 1)
    downwash_expected = -peak_gamma / span
    downwash_actual = float(np.mean(vertical[np.abs(y_mid) < 0.4 * span]))
    downwash_error = abs(downwash_actual / downwash_expected - 1)
    if drag_error > 0.003 or downwash_error > 0.003:
        raise RuntimeError("Trefftz downwash or drag fails the analytical elliptical-load check.")
    return {
        "single_horseshoe_vertical_velocity_per_gamma_1_m": {"computed": actual, "analytical": float(expected)},
        "elliptic_trefftz_drag_N": {"computed": elliptic_actual, "analytical": elliptic_expected,
                                    "relative_error": drag_error, "span_strips": len(gamma)},
        "elliptic_far_wake_vertical_velocity_m_s": {"computed_inner_80_percent_mean": downwash_actual,
                                                     "analytical": downwash_expected, "relative_error": downwash_error},
    }


def mesh_definition(mesh):
    return {surface.name: {"span_panels": span, "chord_panels": chord}
            for surface, (span, chord) in zip(SURFACES, mesh)}


def make_results():
    verification = analytical_checks()
    refinement = []
    refined_lattices = []
    for level, mesh in enumerate(MESHES):
        lattice = VortexSystem(SURFACES, mesh)
        if level > 0:
            refined_lattices.append(lattice)
        state, _, checks = lattice.evaluate(REFINE_ALPHA, check_isolated=(mesh == MESHES[-1]))
        refinement.append({"mesh": mesh_definition(mesh), "unknowns": len(lattice.left), **state,
                           "numerical_checks": checks})
    refined_metrics = ("CL", "CDi", "Cm_cg", "tail_lift_N")
    changes = {key: abs(refinement[-1][key] / refinement[-2][key] - 1) for key in refined_metrics}
    coupled_checks = refinement[-1]["numerical_checks"]["coupled_minus_isolated_lift_N"]
    if coupled_checks[TAIL.name] >= 0 or abs(coupled_checks[WING.name]) < 1e-4 * refinement[-1]["lift_N"]:
        raise RuntimeError("The wing–tail interaction check did not recover tail downwash and wing feedback.")

    medium, fine = refined_lattices
    states = [fine.evaluate(alpha) for alpha in ALPHAS]
    polar = [row for row, _, _ in states]
    zero = next(row for row in polar if row["alpha_deg"] == 0)
    nonzero = [row for row in polar if row["alpha_deg"] != 0]
    medium_nonzero = [medium.evaluate(row["alpha_deg"])[0] for row in nonzero]
    max_polar_changes = {key: max(abs(fine_row[key] / medium_row[key] - 1)
                                  for fine_row, medium_row in zip(nonzero, medium_nonzero)) for key in refined_metrics}
    if max(max_polar_changes.values()) > 0.02:
        raise RuntimeError(f"Medium and fine meshes differ by more than 2% in the polar: {max_polar_changes}")
    if any(abs(zero[key]) > 1e-12 for key in ("CL", "CDi", "Cm_cg")):
        raise RuntimeError("The symmetric zero-incidence system is not unloaded at zero alpha.")
    if any(row["CDi"] <= 0 or row["CL"] * row["alpha_deg"] <= 0 for row in nonzero):
        raise RuntimeError("A nonzero-alpha case failed the lift/induced-drag sign check.")
    if np.any(np.diff([row["lift_N"] for row in polar]) <= 0):
        raise RuntimeError("The lift curve is not strictly increasing.")
    worst_checks = {key: max(check[key] for _, _, check in states) for key in states[0][2]}
    if max(worst_checks.values()) > 1e-10:
        raise RuntimeError(f"Boundary condition or reflection symmetry check failed: {worst_checks}")
    weight = MASS * GRAVITY
    index = int(np.searchsorted([row["lift_N"] for row in polar], weight))
    if not 0 < index < len(polar):
        raise RuntimeError("The required lift is outside the alpha sweep.")
    bracket = polar[index - 1:index + 1]
    alpha = float(np.interp(weight, [row["lift_N"] for row in bracket], [row["alpha_deg"] for row in bracket]))
    at_weight, spanload, _ = fine.evaluate(alpha)
    small_angle = [row for row in polar if abs(row["alpha_deg"]) <= 2.0]
    slope = float(np.polyfit(np.deg2rad([row["alpha_deg"] for row in small_angle]),
                             [row["CL"] for row in small_angle], 1)[0])
    if not 0 < slope < 2 * np.pi:
        raise RuntimeError("The finite-system lift slope is outside the expected bounds.")
    if abs(at_weight["lift_N"] - weight) > 0.005 * weight:
        raise RuntimeError("The direct solve at the interpolated alpha misses the lift target.")
    return {
        "method": {
            "name": "Steady incompressible 3D horseshoe vortex lattice, fixed controls",
            "lattice": "Cosine edge spacing in span and chord; quarter-panel bound vortex and three-quarter-panel collocation. A coupled dense no-penetration solve includes both surfaces.",
            "wake": "Each horseshoe connects in the chord plane to the physical trailing edge. Semi-infinite legs stay parallel to body +X for all alpha, a standard linearized wake approximation. Chordwise contributions merge at shared trailing-edge nodes. The matrix is fixed, so circulation scales with sin(alpha).",
            "force_and_moment": "Freestream Kutta–Joukowski lift on spanwise bounds and its moment about CG (leading-order inviscid circulation estimate; induced-force moment omitted). Positive Cm is nose-up.",
            "induced_drag": "Far-wake Trefftz plane: project the trailing edges into the YZ plane normal to the fixed wake, sum shared wake-node strengths and both surfaces' induced crossflow, and integrate circulation times the downstream component of the crossflow crossed with each projected strip, weighted by rho/2. The factor 1/2 is from the Trefftz-plane drag relation using far-wake velocities. This is the second-order small-angle induced drag; +X approximates the freestream axis to that order.",
            "limitations": [
                "No control input or trim solution and no longitudinal stability assurance. Matching weight balances only the lift target.",
                "NACA designations identify the CAD airfoils; this symmetric zero-camber model represents only their chord planes, without thickness.",
                "The two vertical fins (left and right) are omitted; intended for zero sideslip only.",
                "The prescribed wake cannot resolve wake deflection, roll-up, or wake impingement on the tail.",
                "No proprotors, propwash, fuselage, viscous/profile drag, stall, or separation. Not full CFD; the polar has attached-flow assumptions across the entire sweep.",
                "At Reynolds numbers of only tens of thousands, laminar separation and transition may materially change real lift and drag. This inviscid result is for screening only.",
            ],
        },
        "conditions": {"speed_m_s": SPEED, "rho_kg_m3": RHO, "mu_Pa_s": MU, "dynamic_pressure_Pa": Q,
                       "sideslip_deg": 0.0, "control_deflection_deg": 0.0, "gravity_m_s2": GRAVITY},
        "reference": {
            "axes": "X downstream, Y span, Z up; positive alpha gives a positive Z component of incident flow.",
            "cg_assumed_xyz_m": CG.tolist(), "area_m2": WING.area, "chord_MAC_m": WING.mac,
            "span_m": WING.span_m, "wing_aspect_ratio": WING.span_m**2 / WING.area,
            "coefficients": "Main-wing area for CL and CDi; main-wing area times mean aerodynamic chord for Cm; all use freestream dynamic pressure.",
        },
        "surfaces": [{**asdict(surface), "area_m2": surface.area, "MAC_m": surface.mac, "incidence_deg": 0.0,
                      "dihedral_deg": 0.0, "Re_root": RHO * SPEED * surface.root_chord_m / MU,
                      "Re_tip": RHO * SPEED * surface.tip_chord_m / MU} for surface in SURFACES],
        "polar": polar,
        "CL_alpha_per_rad": slope,
        "CL_alpha_per_deg": slope * np.pi / 180,
        "CL_alpha_fit_range_deg": [-2.0, 2.0],
        "level_lift_no_trim": {"assumed_mass_kg": MASS, "target_lift_N": weight, "target_CL": weight / (Q * WING.area),
                               "interpolation_bracket_deg": [row["alpha_deg"] for row in bracket],
                               "evaluation": "Alpha is linearly interpolated from the polar; reported loads are evaluated with the fine lattice at that alpha, without interpolating the loads.",
                               "lift_error_N": at_weight["lift_N"] - weight, **at_weight, "spanload": spanload},
        "refinement": {"alpha_deg": REFINE_ALPHA, "cases": refinement, "fine_vs_medium_relative_change": changes,
                       "max_fine_vs_medium_relative_change_over_nonzero_polar": max_polar_changes},
        "verification": {**verification, **worst_checks, "zero_alpha_unloaded": True,
                         "nonzero_alpha_positive_induced_drag": True, "lift_curve_strictly_increasing": True},
        "runtime": {"python": python_version(), "numpy": np.__version__, "scipy": scipy.__version__},
    }


def svg_chart(left, top, width, height, x_range, y_range, x_ticks, y_ticks, x_label, y_label):
    def position(x_value, y_value):
        return (left + width * (x_value - x_range[0]) / (x_range[1] - x_range[0]),
                top + height * (y_range[1] - y_value) / (y_range[1] - y_range[0]))

    svg = []
    for value in x_ticks:
        xp, _ = position(value, y_range[0])
        svg.extend((f'<path class="grid" d="M {xp:.2f} {top} v {height}"/>',
                    f'<text class="tick" x="{xp:.2f}" y="{top + height + 20}" text-anchor="middle">{value:g}</text>'))
    for value in y_ticks:
        _, yp = position(x_range[0], value)
        svg.extend((f'<path class="grid" d="M {left} {yp:.2f} h {width}"/>',
                    f'<text class="tick" x="{left - 10}" y="{yp + 4:.2f}" text-anchor="end">{value:g}</text>'))
    svg.extend((f'<path class="axis" d="M {left} {top} v {height} h {width}"/>',
                f'<text class="axis-label" x="{left + width / 2}" y="{top + height + 41}" text-anchor="middle">{escape(x_label)}</text>',
                f'<text class="axis-label" transform="translate({left - 54} {top + height / 2}) rotate(-90)" text-anchor="middle">{escape(y_label)}</text>'))
    return svg, position


def svg_series(position, pairs, color):
    points = " ".join(f"{xp:.2f},{yp:.2f}" for xp, yp in (position(*pair) for pair in pairs))
    return f'<polyline fill="none" stroke="{color}" stroke-width="2.8" stroke-linejoin="round" stroke-linecap="round" points="{points}"/>'


def svg_marker(position, row, x_key, y_key):
    xp, yp = position(row[x_key], row[y_key])
    return f'<circle cx="{xp:.2f}" cy="{yp:.2f}" r="5.5" fill="#f49a37" stroke="#7c4009" stroke-width="1.25"/>'


def make_svg(data):
    blue, teal, orange = "#195f9e", "#007e78", "#f49a37"
    polar, level = data["polar"], data["level_lift_no_trim"]
    slope = data["CL_alpha_per_rad"]
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1160" height="810" viewBox="0 0 1160 810" role="img" aria-labelledby="title desc">',
        '<title id="title">Fixed-wing VTOL lifting-surface aerodynamics</title>',
        '<desc id="desc">Computed lift curve, induced drag polar and wing plus horizontal tail span loads at the untrimmed weight-matching angle.</desc>',
        '<style>text{font-family:Inter,Segoe UI,Arial,sans-serif;fill:#13253b}.title{font-size:30px;font-weight:700}.subtitle{font-size:15px;fill:#445a71}.heading{font-size:19px;font-weight:700}.tick{font-size:12px;fill:#445a71}.axis-label{font-size:13px;font-weight:600}.grid{stroke:#e1e8f0;stroke-width:1}.axis{fill:none;stroke:#8ba0b5;stroke-width:1}.stat{font-size:16px;font-weight:700}.note{font-size:13px;fill:#445a71}</style>',
        '<rect width="1160" height="810" fill="#f2f6fb"/>',
        '<text class="title" x="36" y="46">Fixed-wing VTOL | Lifting-surface aerodynamics</text>',
        f'<text class="subtitle" x="36" y="73">Coupled 3D vortex lattice  •  {SPEED:g} m/s  •  Air density {RHO:g} kg/m³  •  Wing + horizontal tail</text>',
        '<rect x="36" y="92" width="1088" height="53" rx="10" fill="#e2edf8"/>',
        f'<circle cx="56" cy="118" r="5.5" fill="{orange}" stroke="#7c4009"/>',
        f'<text class="stat" x="71" y="123">{MASS * 1000:g} g lift target: α {level["alpha_deg"]:.2f}° (no trim)</text>',
        f'<text class="stat" x="451" y="123">Cₗ {level["CL"]:.3f}</text>',
        f'<text class="stat" x="575" y="123">Cᴅᵢ {level["CDi"]:.4f}</text>',
        f'<text class="stat" x="738" y="123">Lift slope {slope:.2f} rad⁻¹</text>',
        '<rect x="36" y="162" width="534" height="307" rx="12" fill="white"/>',
        '<rect x="590" y="162" width="534" height="307" rx="12" fill="white"/>',
        '<rect x="36" y="486" width="1088" height="254" rx="12" fill="white"/>',
        '<text class="heading" x="57" y="195">01  Lift curve</text>',
        '<text class="heading" x="611" y="195">02  Induced drag polar</text>',
        '<text class="heading" x="57" y="521">03  Span load at the lift target</text>',
        f'<path d="M 704 515 h 20" stroke="{blue}" stroke-width="3"/>',
        '<text class="note" x="731" y="520">Main wing</text>',
        f'<path d="M 829 515 h 20" stroke="{teal}" stroke-width="3"/>',
        '<text class="note" x="856" y="520">Horizontal tail</text>',
    ]
    min_cl = min(row["CL"] for row in polar)
    max_cl = max(row["CL"] for row in polar)
    step_cl = 0.2
    cl_ticks = np.arange(np.floor(min_cl / step_cl), np.ceil(max_cl / step_cl) + 1) * step_cl
    cl_range = (cl_ticks[0], cl_ticks[-1])
    drag_step = 0.005
    drag_ticks = np.arange(np.ceil(max(row["CDi"] for row in polar) / drag_step) + 1) * drag_step
    chart, position = svg_chart(119, 219, 414, 192, (-4, 8), cl_range, range(-4, 9, 2), cl_ticks,
                                "Angle of attack α (deg)", "Lift coefficient Cₗ")
    svg.extend(chart)
    svg.extend((svg_series(position, [(row["alpha_deg"], row["CL"]) for row in polar], blue),
                svg_marker(position, level, "alpha_deg", "CL")))
    chart, position = svg_chart(673, 219, 414, 192, cl_range, (0, drag_ticks[-1]), cl_ticks, drag_ticks,
                                "Lift coefficient Cₗ", "Induced drag coefficient Cᴅᵢ")
    svg.extend(chart)
    svg.extend((svg_series(position, [(row["CL"], row["CDi"]) for row in polar], blue),
                svg_marker(position, level, "CL", "CDi")))
    loads = [value for surface in level["spanload"].values() for value in surface["lift_per_span_N_m"]]
    load_ticks = np.arange(np.floor(min(0, *loads) / 10), np.ceil(max(loads) / 10) + 1) * 10
    chart, position = svg_chart(119, 543, 968, 141, (-0.8, 0.8), (load_ticks[0], load_ticks[-1]),
                                np.linspace(-0.8, 0.8, 9), load_ticks, "Span station y (m)", "Lift per span (N/m)")
    svg.extend(chart)
    for surface, color in zip(SURFACES, (blue, teal)):
        spanload = level["spanload"][surface.name]
        pairs = [(-surface.span_m / 2, 0), *zip(spanload["y_m"], spanload["lift_per_span_N_m"]), (surface.span_m / 2, 0)]
        svg.append(svg_series(position, pairs, color))
    svg.extend((
        '<text class="note" x="36" y="765">Main-wing reference area and chord. Fixed controls; matching lift to weight does not trim pitching moment.</text>',
        '<text class="note" x="36" y="786">Attached inviscid flow only; no stall, profile drag, proprotors, fuselage or vertical fins.</text>',
        '</svg>',
    ))
    return "\n".join(svg) + "\n"


def main():
    result = make_results()
    svg = make_svg(result)
    output = Path(__file__).resolve().parents[2] / "models" / "vtol_fixed_wing"
    output.mkdir(parents=True, exist_ok=True)
    (output / "aero.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    with (output / "aero_polar.csv").open("w", newline="", encoding="utf-8") as file:
        polar = result["polar"]
        writer = csv.DictWriter(file, fieldnames=list(polar[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(polar)
    (output / "aero.svg").write_text(svg, encoding="utf-8", newline="\n")
    level = result["level_lift_no_trim"]
    print(f"Lift = {level['lift_N']:.3f} N at alpha {level['alpha_deg']:.4f} deg (no trim); "
          f"CL = {level['CL']:.5f}, CDi = {level['CDi']:.6f}, Cm = {level['Cm_cg']:.5f}.")
    print(f"CL_alpha = {result['CL_alpha_per_rad']:.4f} /rad; wrote aero.json, aero_polar.csv and aero.svg to {output}")


if __name__ == "__main__":
    main()
