"""Build and check the bonded tail assembly for the faired PA12 frame."""

import math

from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from build import OUT, assembly_clearance, prism, save_json
from genform.document import Document
from genform.kernel.ops.solid_validation import mass
from integrated_wing import rebuild_count
from one_piece import TAIL_LOAD_TOP, assert_solid, intersection_volume, read_json, rectangle, verify_interfaces

FRAME = OUT / 'integrated_wing' / 'faired_rail'
OUTPUT = FRAME / 'mounted_tail'
TAIL_NAME = '轻质尾翼总成（底座胶接尾梁）'
TAIL_FILE = 'bonded_tail.gform'
SHOE_LOW_X, SHOE_HIGH_X, SHOE_HALF_WIDTH, SHOE_RADIUS = 137.5, 149.5, 5.7, 0.8
SHOE_THICKNESS = 1.05


def tail_document():
    document = Document()
    document.load_data(read_json(OUT / 'parts' / 'tailplane.gform'))
    document.set_prop('name', TAIL_NAME)
    shoe_feature = prism(document, '平尾底部胶接座', 'XY', TAIL_LOAD_TOP,
                         rectangle(SHOE_LOW_X, SHOE_HIGH_X, SHOE_HALF_WIDTH, SHOE_RADIUS), SHOE_THICKNESS)
    fins = []
    for label, span in [('左', -45), ('右', 45)]:
        shapes = read_json(OUT / 'parts' / 'fin.gform')['features'][0]['params']['shapes']
        for point in shapes[0]['points']:
            if point[1] == 14.3:
                point[1] = 13.0
        fins.append(prism(document, f'{label}垂尾与平尾融合', 'XZ', -span - 0.43, shapes, 0.86))
    return document, shoe_feature, fins


def contact_area(shape, region):
    common = BRepAlgoAPI_Common(region, shape)
    if not common.IsDone():
        raise RuntimeError('Tail seating face intersection failed')
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(common.Shape(), props)
    return props.Mass()


def verify_tail_fit(frame, document, shoe_feature, fins):
    tail, context = rebuild_count(document)
    old_tail, _ = rebuild_count(document, 4)
    shoe, _ = context.tools[shoe_feature]
    fin_volumes = [intersection_volume(old_tail, context.tools[feature][0]) for feature in fins]
    shoe_overlap = intersection_volume(old_tail, shoe)
    if shoe_overlap < 25 or min(fin_volumes) < 5 or abs(fin_volumes[0] - fin_volumes[1]) > 1e-5:
        raise RuntimeError(f'Insufficient tail-part overlaps: {shoe_overlap}, {fin_volumes}')
    region = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0, 0, TAIL_LOAD_TOP), gp_Dir(0, 0, 1)),
                                     SHOE_LOW_X - 1, SHOE_HIGH_X + 1, -7, 7).Face()
    shoe_area = contact_area(shoe, region)
    shoe_footprint = (SHOE_HIGH_X - SHOE_LOW_X) * 2 * SHOE_HALF_WIDTH - (4 - math.pi) * SHOE_RADIUS**2
    if abs(shoe_area - shoe_footprint) > 0.001:
        raise RuntimeError(f'Unexpected shoe contact face area: {shoe_area}')
    seating = BRepAlgoAPI_Common(region, shoe)
    if not seating.IsDone():
        raise RuntimeError('Could not capture shoe seating footprint')
    frame_area = contact_area(frame, seating.Shape())
    if abs(frame_area - shoe_area) > 0.001:
        raise RuntimeError(f'Shoe overhang or gap: {frame_area} of {shoe_area} mm² seated')
    items = [('PA12 主翼与机架', 'frame', [0, 0, 0]), (TAIL_NAME, 'tail', [0, 0, 0])]
    envelope = assembly_clearance(items, {'frame': frame, 'tail': tail})
    return tail, {'nominal_bond_contact_mm2': frame_area, 'tail_seating_plane_z_mm': TAIL_LOAD_TOP,
                  'tail_shoe_overlap_mm3': shoe_overlap, 'fin_root_overlaps_mm3': fin_volumes,
                  'interference_free_assembly_envelope_xyz_mm': envelope, 'tail_cad_volume_mm3': mass(tail)[0]}


def main():
    reader = STEPControl_Reader()
    if reader.ReadFile(str(FRAME / 'integrated_wing_frame.step')) != IFSelect_RetDone or reader.TransferRoots() != 1:
        raise RuntimeError('Could not read the faired frame STEP')
    frame = reader.OneShape()
    assert_solid(frame, 'Frame STEP')
    interfaces = verify_interfaces(frame)
    document, shoe_feature, fins = tail_document()
    _, report = verify_tail_fit(frame, document, shoe_feature, fins)
    editable = read_json(FRAME / 'integrated_wing_frame.gasm')['parts'][0]
    preview = {**editable, 'file': 'integrated_wing_frame.step'}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    save_json(OUTPUT / TAIL_FILE, document.to_data())
    for name, frame_part in [('mounted_tail.gasm', editable), ('mounted_tail_preview.gasm', preview)]:
        save_json(OUTPUT / name, {'format': 'genform-assembly', 'version': 1, 'parts': [
            {**frame_part, 'file': '../' + frame_part['file']},
            {'name': TAIL_NAME, 'file': TAIL_FILE, 'move': [0, 0, 0], 'turn': [0, 0, 0]}]})
    report.update(propulsion_layout='nose tractor', nose_motor_through_bores=interfaces['nose_through_bores'])
    save_json(OUTPUT / 'tail_fit_verification.json', report)
    print(report, flush=True)


if __name__ == '__main__':
    main()
