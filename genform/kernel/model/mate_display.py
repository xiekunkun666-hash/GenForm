"""把模型显示面映射成可重建的配合基准。"""
import hashlib
import json


def mate_face_table(faces, supports):
    table = {}
    for face in faces:
        kind, index = face['type'], face['id']
        if kind == 'plane':
            point, axis = face['center'], face['normal']
        elif kind == 'cylinder':
            point, axis = face['axis_point'], face['axis']
        else:
            continue
        support = supports.get(index)
        if support is not None:
            ref = {'support': support['ref']}
        else:
            numbers = (*point, *axis, *face['center'], *face['box'][0], *face['box'][1], face['area'],
                       face.get('radius', 0.0))
            key = [kind, face.get('feature'), face.get('origin'), [round(float(value), 6) + 0.0 for value in numbers]]
            ref = {'geometry': hashlib.sha256(json.dumps(key).encode()).hexdigest()}
        table[index] = {'kind': kind, 'point': list(point), 'axis': list(axis), 'ref': ref}
    return table
