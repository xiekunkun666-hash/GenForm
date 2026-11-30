"""Build the Studio 911 styling revision as a continuous, printable airframe."""

import math

import numpy as np
import trimesh
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.gp import gp_Ax2, gp_Dir, gp_Elips, gp_Pnt

from build import OUT, ROTOR_DIAMETER, ROTOR_PLANE_Z, ROTOR_X, ROTOR_Y, box, move_body, save_json, stl
from genform.kernel.occ_compat import _PointHandleArray
from genform.kernel.ops.solid_validation import mass
from integrated_wing import cylinder
from one_piece import assert_solid, export_step, intersection_volume, verify_step
from pusher import verify_propulsion


SOURCE = OUT / 'integrated_wing' / 'tail_pusher_landing'
OUTPUT = SOURCE.with_name('studio_911')
BODY_SECTIONS = (
    (-46, 2.0, 4.0, 7.2), (-43, 8.2, 2.6, 9.0), (-37, 13.8, 1.4, 11.1),
    (-27, 17.8, .2, 13.3), (-15, 19.5, -1.5, 16.0), (-5, 20.8, -3.0, 20.0),
    (10, 22.5, -4.7, 26.3), (27, 23.6, -5.5, 27.3), (43, 22.9, -4.0, 25.4),
    (57, 20.7, -1.2, 22.1), (72, 16.8, 1.1, 18.4), (90, 11.2, 2.9, 15.9),
    (109, 7.4, 5.0, 13.9), (125, 5.9, 6.5, 12.6), (137, 4.9, 7.7, 12.1),
    (144, 3.1, 8.8, 11.9),
)
TAIL_SECTIONS = ((-70., 146., 164., 15.4, .090), (-53., 140.5, 165., 14.6, .100),
                 (-29., 132.8, 164.6, 13.7, .105), (0., 127.5, 163.2, 13.2, .115),
                 (29., 132.8, 164.6, 13.7, .105), (53., 140.5, 165., 14.6, .100),
                 (70., 146., 164., 15.4, .090))


def oval(x, width, bottom, top):
    center = gp_Pnt(x, 0, (top + bottom) / 2)
    height = (top - bottom) / 2
    horizontal = width >= height
    axis = gp_Ax2(center, gp_Dir(1, 0, 0), gp_Dir(0, 1, 0) if horizontal else gp_Dir(0, 0, 1))
    ellipse = gp_Elips(axis, max(width, height), min(width, height))
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(ellipse).Edge()).Wire()


def loft(wires):
    tool = BRepOffsetAPI_ThruSections(True, False, 1e-6)
    tool.SetMaxDegree(4)
    for wire in wires:
        tool.AddWire(wire)
    tool.Build()
    if not tool.IsDone():
        raise RuntimeError('Smooth loft failed')
    shape = tool.Shape()
    assert_solid(shape, 'Smooth loft')
    return shape


def blend(operation, first, second, label):
    tool = operation(first, second)
    if not tool.IsDone():
        raise RuntimeError(f'{label}: boolean failed')
    tool.SimplifyResult()
    body = tool.Shape()
    assert_solid(body, label)
    return body


def fastback():
    outside = loft(oval(*section) for section in BODY_SECTIONS)
    inside = loft(oval(x, max(1.2, width - 1.10), min(bottom - 2., -6.2), top - 1.05)
                  for x, width, bottom, top in BODY_SECTIONS[1:-1])
    shell = blend(BRepAlgoAPI_Cut, outside, inside, 'Open-bottom fastback shell')
    return shell


def curved_wire(points):
    samples = _PointHandleArray(1, len(points))
    for index, point in enumerate(points, 1):
        samples.SetValue(index, gp_Pnt(*map(float, point)))
    curve = GeomAPI_Interpolate(samples, True, 1e-7)
    curve.Perform()
    if not curve.IsDone():
        raise RuntimeError('Periodic aerofoil spline failed')
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(curve.Curve()).Edge()).Wire()


def foil(leading, trailing, datum, thickness, location, flip=False, ducktail=False):
    chord = trailing - leading
    samples = (1 - np.cos(np.linspace(0, math.pi, 22))) / 2
    thickness_y = 5 * thickness * (.2969 * np.sqrt(samples) - .1260 * samples - .3516 * samples**2
                                   + .2843 * samples**3 - .1005 * samples**4) * chord
    camber = (np.maximum(0, samples - .67) / .33) ** 2 * (1.5 if ducktail else 0.)
    lines = np.column_stack((leading + chord * samples, camber + thickness_y))
    bottom = np.column_stack((leading + chord * samples[:0:-1], (camber - thickness_y)[:0:-1]))
    profile = np.vstack((lines, bottom))
    if flip:
        points = [(station, location + delta, datum) for station, delta in profile]
    else:
        points = [(station, datum, location + delta) for station, delta in profile]
    return curved_wire(points)


def sculpted_tail():
    plane = loft(foil(leading, trailing, span, thickness, height, ducktail=True)
                 for span, leading, trailing, height, thickness in TAIL_SECTIONS)
    base = BRepPrimAPI_MakeBox(gp_Pnt(137.8, -5.6, 10.45), 11.4, 11.2, 2.75).Shape()
    tail = blend(BRepAlgoAPI_Fuse, plane, base, 'Ducktail seat')
    contacts = []
    for side in (-1, 1):
        fin = loft(foil(leading, trailing, height, thickness, side * span, flip=True)
                   for height, leading, trailing, span, thickness in (
                       (13.35, 140, 163.0, 40.0, .135), (17.8, 141.8, 163.0, 41.0, .129),
                       (23.5, 146.2, 162.7, 42.7, .124), (28.6, 151.0, 162.0, 44.4, .119),
                       (30.25, 154.0, 161.0, 45.0, .122)))
        contacts.append(intersection_volume(tail, fin))
        tail = blend(BRepAlgoAPI_Fuse, tail, fin, 'Swept fin connected to ducktail')
    return tail, contacts


def clearances(body):
    gauges = [cylinder(np.array((station, span, ROTOR_PLANE_Z - 1)), np.array((station, span, ROTOR_PLANE_Z + 1)),
                       ROTOR_DIAMETER / 2) for station in ROTOR_X for span in ROTOR_Y]
    collisions = [intersection_volume(body, gauge) for gauge in gauges]
    if max(collisions) > 1e-5:
        raise RuntimeError(f'Lift propeller gauge blocked: {collisions}')
    return collisions


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    reader = STEPControl_Reader()
    if reader.ReadFile(str(SOURCE / 'tail_pusher_frame.step')) != IFSelect_RetDone or not reader.TransferRoots():
        raise RuntimeError('Could not read the original airframe STEP')
    frame = reader.OneShape()
    assert_solid(frame, 'Original frame')
    print('Lofting closed-section coupe surfaces and open-bottom liner', flush=True)
    shell = fastback()
    shell_overlap = intersection_volume(frame, shell)
    if shell_overlap < 5.:
        raise RuntimeError(f'Fairing roots lack attachment: {shell_overlap:g} mm³')
    print(f'Fairing-to-frame overlap {shell_overlap:.2f} mm³; fusing', flush=True)
    faired = blend(BRepAlgoAPI_Fuse, frame, shell, 'Fastback fused to main wing and frame')
    print('Lofting full-span ducktail and twin swept fins', flush=True)
    tail, fin_joints = sculpted_tail()
    tail_overlap = intersection_volume(faired, tail)
    if tail_overlap < 35. or min(fin_joints) < 8.:
        raise RuntimeError(f'Tail joints are undersized: {tail_overlap}, {fin_joints}')
    body = blend(BRepAlgoAPI_Fuse, faired, tail, 'Studio 911 one-piece airframe')
    envelope = box(body)
    dimensions = envelope[1] - envelope[0]
    if dimensions.max() > 300. or abs(envelope[0, 2] + 26) > 1e-5:
        raise RuntimeError(f'Airframe size or landing-foot datum changed: {envelope}')
    lift = clearances(body)
    propulsion = verify_propulsion(body, tail)
    print('Exporting and validating one-piece STEP and STL', flush=True)
    step = OUTPUT / 'studio_911.step'
    export_step(step, body)
    _, step_bounds_error, step_volume_error = verify_step(step, body)
    stl_path = OUTPUT / 'studio_911.stl'
    stl_metrics = stl(stl_path, move_body(body, -envelope[0]), 1)
    mesh = trimesh.load_mesh(stl_path)
    volume, center = mass(body)
    if abs(mesh.volume / volume - 1) > .005 or max(abs(mesh.extents - dimensions)) > .08:
        raise RuntimeError('Print mesh does not match checked CAD')
    save_json(OUTPUT / 'studio_911.gasm', {'format': 'genform-assembly', 'version': 1, 'parts': [{
        'name': 'Studio 911 · 连体主翼／快背机身／鸭尾', 'file': stl_path.name,
        'move': envelope[0].tolist(), 'turn': [0, 0, 0]}]})
    save_json(OUTPUT / 'verification.json', {'one_closed_CAD_solid': True, 'stl': stl_metrics,
              'size_xyz_mm': dimensions.tolist(), 'CAD_volume_mm3': volume, 'estimated_PA12_g': volume * 1.01e-3,
              'original_frame_PA12_g': mass(frame)[0] * 1.01e-3, 'centroid_xyz_mm': list(center),
              'fairing_to_frame_overlap_mm3': shell_overlap, 'tail_to_frame_overlap_mm3': tail_overlap,
              'vertical_fin_root_overlaps_mm3': fin_joints, 'lift_propeller_sweep_overlaps_mm3': lift,
              'pusher_checks': propulsion, 'step_bounds_error_mm': step_bounds_error,
              'step_volume_error_mm3': step_volume_error,
              'status': 'Styling revision; previous aerodynamic and structural results do not apply.'})
    print(f'Studio 911: {np.round(dimensions, 2)} mm; {volume * 1.01e-3:.2f} g PA12', flush=True)


if __name__ == '__main__':
    main()
