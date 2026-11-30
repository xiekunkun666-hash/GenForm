"""Fast lofted preview and optional mesh union for the Studio 911 airframe."""

import argparse
import math
import os
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator
import trimesh

from build import ROTOR_DIAMETER, ROTOR_PLANE_Z, ROTOR_X, ROTOR_Y, save_json
from pusher import AXIS_Z, FACE_X, MOTOR_BACK_X, MOTOR_DIAMETER, PROP_AXIAL_HALF, PROP_DIAMETER, PROP_PLANE_X, motor_bores
from studio_911 import BODY_SECTIONS, OUTPUT, SOURCE, TAIL_SECTIONS


def loft(stations, sections, spacing):
    positions = np.unique(np.round(np.r_[stations, np.linspace(stations[0], stations[-1], math.ceil(np.ptp(stations) / spacing) + 1)], 8))
    rings = PchipInterpolator(stations, sections, axis=0)(positions)
    rings[:, :, np.flatnonzero(np.ptp(sections[0], axis=0) < 1e-9)[0]] = positions[:, None]
    return rings


def skin(rings, cap=True):
    rows, width, _ = rings.shape
    corners = np.arange(rows * width).reshape(rows, width)
    around = np.roll(corners, -1, axis=1)
    lower, lower_next = corners[:-1].ravel(), around[:-1].ravel()
    upper, upper_next = corners[1:].ravel(), around[1:].ravel()
    faces = [np.column_stack((lower, lower_next, upper_next)), np.column_stack((lower, upper_next, upper))]
    vertices = rings.reshape(-1, 3)
    if cap == 'strip':
        for end, ring in enumerate((corners[0], corners[-1])):
            outer, inner = ring[:width // 2], ring[width // 2:][::-1]
            cap_faces = np.vstack((np.column_stack((outer[:-1], outer[1:], inner[1:])),
                                   np.column_stack((outer[:-1], inner[1:], inner[:-1]))))
            faces.append(cap_faces if end else cap_faces[:, ::-1])
    elif cap:
        vertices = np.vstack((vertices, rings[0].mean(axis=0), rings[-1].mean(axis=0)))
        faces.extend((np.column_stack((np.full(width, rows * width), around[0], corners[0])),
                      np.column_stack((np.full(width, rows * width + 1), corners[-1], around[-1]))))
    mesh = trimesh.Trimesh(vertices, np.vstack(faces), process=False)
    if mesh.volume < 0:
        mesh.invert()
    if not mesh.is_volume:
        raise RuntimeError('Loft did not form a positive closed volume')
    return mesh


def fastback():
    sections = np.array(BODY_SECTIONS)
    angles = np.linspace(-.21 * np.pi, 1.21 * np.pi, 81)
    perimeter = []
    for x, width, bottom, top in sections:
        center = (top + bottom) / 2
        height = (top - bottom) / 2
        outer = np.column_stack((width * np.cos(angles), center + height * np.sin(angles)))
        inner = np.column_stack(((width - .95) * np.cos(angles), center + (height - .9) * np.sin(angles)))
        perimeter.append(np.column_stack((np.full(2 * len(angles), x), np.vstack((outer, inner[::-1])))))
    return skin(loft(sections[:, 0], np.asarray(perimeter), 1.75), cap='strip')


def airfoil(leading, trailing, height, thickness, lip):
    fraction = (1 - np.cos(np.linspace(0, math.pi, 36))) / 2
    chord = trailing - leading
    side = 5 * thickness * chord * (.2969 * np.sqrt(fraction) - .1260 * fraction - .3516 * fraction**2
                                    + .2843 * fraction**3 - .1005 * fraction**4)
    camber = lip * (np.maximum(0, fraction - .67) / .33) ** 2
    station = leading + fraction * chord
    return np.vstack((np.column_stack((station, height + camber + side)),
                      np.column_stack((station[:0:-1], (height + camber - side)[:0:-1]))))


def tail_meshes():
    horizontal = []
    for span, leading, trailing, height, thickness in TAIL_SECTIONS:
        profile = airfoil(leading, trailing, height, thickness, 1.5)
        horizontal.append(np.column_stack((profile[:, 0], np.full(len(profile), span), profile[:, 1])))
    yield skin(loft(np.asarray(TAIL_SECTIONS)[:, 0], np.asarray(horizontal), 1.7))
    for side in (-1, 1):
        fins = []
        for height, leading, trailing, span, thickness in ((13., 137.5, 162.5, 40., .14),
                (17.8, 141.8, 163., 41., .129), (23.5, 146.2, 162.7, 42.7, .124),
                (28.6, 151., 162., 44.4, .119), (31.1, 154.3, 160.5, 45., .122), (31.6, 156., 159., 45.1, .15)):
            profile = airfoil(leading, trailing, side * span, thickness, 0.)
            fins.append(np.column_stack((profile[:, 0], profile[:, 1], np.full(len(profile), height))))
        yield skin(loft(np.asarray(fins)[:, 0, 2], np.asarray(fins), .8))
    yield trimesh.creation.box((11.4, 11.2, 2.75), trimesh.transformations.translation_matrix((143.5, 0, 11.825)))


def part(name, filename, move=(0., 0., 0.)):
    return {'name': name, 'file': filename, 'move': list(move), 'turn': [0, 0, 0]}


def x_cylinder(start, end, span, height, radius):
    return trimesh.creation.cylinder(radius, segment=((start, span, height), (end, span, height)), sections=80)


def mesh_check(frame, full):
    rear = [(label, x_cylinder(start, end, 0, AXIS_Z, diameter / 2)) for label, start, end, diameter in (
        ('tail_motor', FACE_X + .03, MOTOR_BACK_X, MOTOR_DIAMETER),
        ('tail_prop', PROP_PLANE_X - PROP_AXIAL_HALF, PROP_PLANE_X + PROP_AXIAL_HALF, PROP_DIAMETER))]
    lift = [(f'lift_prop_{i}', trimesh.creation.cylinder(ROTOR_DIAMETER / 2,
             segment=((x, y, ROTOR_PLANE_Z - 1), (x, y, ROTOR_PLANE_Z + 1)), sections=96))
            for i, (x, y) in enumerate((x, y) for x in ROTOR_X for y in ROTOR_Y)]
    bores = [(f'tail_bore_{i}', x_cylinder(162.08, FACE_X + .1, span, height, diameter / 2 - .025))
             for i, (span, height, diameter) in enumerate(motor_bores())]
    result = {}
    for label, gauge in (*rear, *lift, *bores):
        original = trimesh.boolean.intersection([frame, gauge], engine='manifold').volume
        after = trimesh.boolean.intersection([full, gauge], engine='manifold').volume
        if after > max(.025, original + .005):
            raise RuntimeError(f'{label} has {after:.5f} mm³ interference (original {original:.5f})')
        result[label] = float(after)
    return result


def enable_local_manifold():
    try:
        import manifold3d
    except ImportError:
        for dlls in (Path(__file__).resolve().parents[2] / '.venv/cad-deps').glob('manifold3d-*.data/platlib'):
            with os.add_dll_directory(str(dlls)):
                import manifold3d
                return manifold3d
        raise
    return manifold3d


def build_mesh(merge):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    envelope_translation = np.array((-25.5000001, -145.0000001, -26.))
    frame = trimesh.load_mesh(SOURCE / 'tail_pusher_frame.stl')
    frame.apply_translation(envelope_translation)
    body = fastback()
    tail = list(tail_meshes())
    if not merge:
        body.export(OUTPUT / 'studio_911_coupe_preview.stl')
        trimesh.util.concatenate(tail).export(OUTPUT / 'studio_911_ducktail_preview.stl')
        parts = [part('一体主翼、机架和起落脚', '../tail_pusher_landing/tail_pusher_frame.stl', envelope_translation),
                 part('911 快背整流壳', 'studio_911_coupe_preview.stl'),
                 part('鸭尾平尾和双垂尾', 'studio_911_ducktail_preview.stl')]
        save_json(OUTPUT / 'studio_911_preview.gasm', {'format': 'genform-assembly', 'version': 1, 'parts': parts})
        print('GenForm preview assembled', flush=True)
        return
    enable_local_manifold()
    merged = trimesh.boolean.union([frame, body, *tail], engine='manifold')
    holes = [x_cylinder(162.05, FACE_X + .25, span, height, diameter / 2 + .025)
             for span, height, diameter in motor_bores()]
    merged = trimesh.boolean.difference([merged, *holes], engine='manifold')
    if not merged.is_volume or merged.body_count != 1:
        raise RuntimeError('Fusion did not produce one watertight shell')
    dimensions = merged.extents
    if dimensions.max() > 300 or abs(merged.bounds[0, 2] + 26) > .01:
        raise RuntimeError(f'Unexpected print dimensions or landing plane: {dimensions}')
    keepouts = mesh_check(frame, merged)
    trim = merged.bounds[0].copy()
    merged.apply_translation(-trim)
    path = OUTPUT / 'studio_911.stl'
    merged.export(path)
    readback = trimesh.load_mesh(path)
    if (not readback.is_volume or readback.body_count != 1 or abs(readback.volume / merged.volume - 1) > 1e-5
            or min(readback.area_faces) <= 0):
        raise RuntimeError('Exported STL failed read-back')
    save_json(OUTPUT / 'studio_911.gasm', {'format': 'genform-assembly', 'version': 1,
              'parts': [part('Studio 911 · 一体机身、主翼和鸭尾', path.name, trim)]})
    save_json(OUTPUT / 'mesh_verification.json', {'size_xyz_mm': dimensions.tolist(), 'closed_shells': 1,
              'estimated_PA12_g': merged.volume * 1.01e-3, 'original_frame_PA12_g': frame.volume * 1.01e-3,
              'gauge_intersections_mm3': keepouts, 'original_frame_reused': True, 'styling_revision_not_simulated': True})
    print(np.round(dimensions, 2), 'mm', merged.volume * 1.01e-3, 'g PA12', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--merge', action='store_true')
    build_mesh(parser.parse_args().merge)
