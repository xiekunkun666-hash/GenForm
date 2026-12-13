"""曲面样条的特征入口；面参数、曲线几何和等距算法各在独立模块中处理。"""
from ..build import FeatureError
from .surface_curve_geometry import spline2d
from .surface_curve_offsets import curve_surface_offset
from .surface_curve_patch import FacePatch, selected_face
from .surface_curve_sphere import SPHERE_POLE, sphere_offset


_sphere_offset = sphere_offset


def surface_spline(patch, spots):
    curve = spline2d(spots)
    patch.check_trim(curve)
    return patch.wire(curve)


def curve_surface(body, params, ctx, identifier):
    face, _ = selected_face(body, params.get('faces'), ctx)
    patch = FacePatch(face)
    spots = patch.spots(params.get('points') or [], params.get('wrap'))
    shape = surface_spline(patch, spots)
    ctx.surface_paths[identifier] = (face, spots)
    return shape
