"""实体网格化和按面复用的显示网格缓存。"""
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.GProp import GProp_GProps

from ..occ_compat import _as_edge, _as_face
from .base import ANGULAR_DEFLECTION, FeatureError, display_deflection
from .faces import _face_signature, _surface_name
from .solids import _indexed, bounds


_FACE_MESHES = {}


def tessellate(shape, owners=None, origins=None):
    BRepMesh_IncrementalMesh(shape, display_deflection(shape), False, ANGULAR_DEFLECTION, True)
    mapping = _indexed(shape, TopAbs_FACE)
    edge_map = _indexed(shape, TopAbs_EDGE)
    all_verts, all_normals, all_tris, all_owner, infos = [], [], [], [], []
    base, used = 0, {}
    for index in range(1, mapping.Extent() + 1):
        face = _as_face(mapping.FindKey(index))
        key = (hash(face), face.Orientation())
        record = next((entry for entry in _FACE_MESHES.get(key, ()) if entry[0].IsEqual(face)), None)
        if record is None:
            record = (face,) + _face_mesh(face)
        used.setdefault(key, []).append(record)
        _, info, verts, normals, tris = record
        info = dict(info, id=index - 1)
        if owners is not None:
            info['feature'] = owners.get(index - 1, owners.get(info['signature']))
            if origins and origins.get(index - 1):
                info['origin'] = origins[index - 1]
            around = _indexed(face, TopAbs_EDGE)
            info['edges'] = sorted({edge_map.FindIndex(around.FindKey(number)) - 1
                                    for number in range(1, around.Extent() + 1)
                                    if not BRep_Tool.Degenerated_s(_as_edge(around.FindKey(number)))})
        infos.append(info)
        if verts is None:
            continue
        all_verts.append(verts)
        all_normals.append(normals)
        all_tris.append(tris + base)
        all_owner.append(np.full(len(tris), index - 1, dtype=np.uint32))
        base += len(verts)
    _FACE_MESHES.clear()
    _FACE_MESHES.update(used)
    if not all_verts:
        empty = np.zeros((0, 3), dtype=np.float32)
        return empty, empty, np.zeros((0, 3), dtype=np.uint32), np.zeros(0, dtype=np.uint32), infos
    return (np.concatenate(all_verts).astype(np.float32), np.concatenate(all_normals).astype(np.float32),
            np.concatenate(all_tris).astype(np.uint32), np.concatenate(all_owner), infos)


def _drop_stale_meshes(body):
    from OCP.BRepTools import BRepTools
    BRepTools.Clean_s(body)


def _face_mesh(face):
    location = TopLoc_Location()
    triangulation = BRep_Tool.Triangulation_s(face, location)
    surface = BRepAdaptor_Surface(face)
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    centre = props.CentreOfMass()
    info = {'id': -1, 'type': _surface_name(surface.GetType()), 'center': (centre.X(), centre.Y(), centre.Z()),
            'area': float(props.Mass()), 'normal': None}
    reverse = face.Orientation() == TopAbs_REVERSED
    if surface.GetType() == GeomAbs_Plane:
        direction = surface.Plane().Axis().Direction()
        sign = -1.0 if reverse else 1.0
        info['normal'] = (direction.X() * sign, direction.Y() * sign, direction.Z() * sign)
    elif surface.GetType() == GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        axis, point = cylinder.Axis().Direction(), cylinder.Location()
        direction = np.array(axis.Coord())
        direction *= 1 if direction[np.argmax(np.abs(direction))] >= 0 else -1
        foot = np.asarray(point.Coord(), dtype=float)
        foot -= (foot @ direction) * direction
        info.update(radius=float(cylinder.Radius()), axis=tuple(direction), axis_point=tuple(foot))
    info['signature'], info['box'] = _face_signature(face), bounds(face)
    if triangulation is None:
        return info, None, None, None
    transform = location.Transformation()
    verts = np.asarray([triangulation.Node(node).Transformed(transform).Coord()
                        for node in range(1, triangulation.NbNodes() + 1)], dtype=np.float64)
    tris = np.asarray([triangulation.Triangle(number).Get()
                       for number in range(1, triangulation.NbTriangles() + 1)], dtype=np.int64) - 1
    if reverse:
        tris = tris[:, ::-1]
    corners = verts[tris]
    flat = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals = np.zeros_like(verts)
    for corner in range(3):
        np.add.at(normals, tris[:, corner], flat)
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    normals /= np.where(length > 0, length, 1.0)
    return info, verts, normals, tris
