"""装配体文件、实例编号和摆放表达式，三维装配和工程图共用。"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from uuid import NAMESPACE_URL, uuid5

from . import assembly_mates as mating
from .document import file_stamp


FORMAT = 'genform-assembly'
MATE_KINDS = {'coaxial': '同轴', 'offset': '距离'}
AXES = 'XYZ'


def valid_id(identifier):
    return isinstance(identifier, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identifier) is not None


def read(path):
    with open(path, encoding='utf-8') as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise ValueError('不是 GenForm 装配体文件')
    rows = data['parts']
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get('file'), str)
                                        or not row['file'].strip() for row in rows):
        raise ValueError('装配体的零件列表不完整')
    return data


def source_stamp(path):
    stamp = file_stamp(path)
    try:
        folder = os.path.dirname(os.path.abspath(path))
        files = {os.path.normcase(os.path.normpath(os.path.join(folder, row['file']))) for row in read(path)['parts']}
    except (OSError, ValueError, TypeError, KeyError):
        files = ()
    return path, stamp, tuple((file, file_stamp(file)) for file in sorted(files))


def _placement(row, field):
    values, formulas = [0.0] * 3, [None] * 3
    for axis, value in enumerate(list(row.get(field) or (0, 0, 0))[:3]):
        if isinstance(value, str) and value.strip().startswith('='):
            formulas[axis] = value.strip()
        else:
            values[axis] = float(value)
    if not all(map(math.isfinite, values)):
        raise ValueError('零件位置和转角必须是有限数字')
    return values, formulas


def components(data, path):
    folder = os.path.dirname(os.path.abspath(path))
    rows = data['parts']
    keys = [os.path.normcase(os.path.normpath(row['file'])).replace(os.sep, '/') for row in rows]
    copies = Counter(keys)
    explicit = Counter(row['id'] for row in rows if valid_id(row.get('id')))
    appearances, used, parts = Counter(), set(explicit), []
    for row, key in zip(rows, keys):
        target = os.path.normpath(os.path.join(folder, row['file']))
        move, move_formula = _placement(row, 'move')
        turn, turn_formula = _placement(row, 'turn')
        mirror = bool(row.get('mirror'))
        identifier = row.get('id')
        if not valid_id(identifier) or explicit[identifier] != 1:
            identity = [key] if copies[key] == 1 else [key, move, turn, move_formula, turn_formula, mirror]
            seed = json.dumps(identity, ensure_ascii=False, separators=(',', ':'))
            while True:
                appearances[seed] += 1
                identifier = uuid5(NAMESPACE_URL, f'genform/assembly/{seed}/{appearances[seed]}').hex
                if identifier not in used:
                    used.add(identifier)
                    break
        part = dict(id=identifier, path=target, name=str(row.get('name') or os.path.splitext(os.path.basename(target))[0]),
                    move=move, turn=turn, mirror=mirror)
        if any(move_formula + turn_formula):
            part['formula'] = {'move': move_formula, 'turn': turn_formula}
        parts.append(part)
    return parts


def configuration(data, count):
    params = data.get('params') if isinstance(data.get('params'), dict) else {}
    params = {name: value for name, value in params.items() if name.isidentifier()}
    rows = []
    for mate in data.get('mates') or ():
        try:
            row = dict(kind=str(mate['kind']), part=int(mate['part']), to=int(mate['to']), value=mate.get('value', 0.0))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not (0 <= row['part'] < count and 0 <= row['to'] < count and row['part'] != row['to']):
            continue
        if row['kind'] in mating.FACE_KINDS:
            row.update(face=mate.get('face'), target=mate.get('target'), flip=mate.get('flip') is True)
            if row['kind'] in mating.LIMIT_KINDS:
                row.update(min=mate.get('min'), max=mate.get('max'))
        elif row['kind'] in MATE_KINDS:
            row['axis'] = str(mate.get('axis', 'Z')).upper()
            if row['axis'] not in tuple(AXES):
                continue
        else:
            continue
        rows.append(row)
    return params, rows


def joint_members(data):
    members = set()
    for row in data.get('joints') or ():
        try:
            members.update(int(index) for index in row['parts'])
        except (TypeError, KeyError, ValueError, OverflowError):
            continue
    return members


def param_values(params):
    known, problems = {}, []
    for name, text in params.items():
        try:
            known[name] = mating.gap_value(text, known)
        except (ValueError, TypeError, ArithmeticError) as error:
            problems.append(f'{name}：{error}')
    return known, problems


def place(parts, mates, known):
    problems, moved = [], False

    def value_of(text, where):
        try:
            return mating.gap_value(text, known)
        except (ValueError, TypeError, ArithmeticError) as error:
            problems.append(f'{where}：{error}')
            return None

    for part in parts:
        for field, formulas in (part.get('formula') or {}).items():
            for axis, formula in enumerate(formulas or ()):
                if formula:
                    label = '位置' if field == 'move' else '转角'
                    value = value_of(formula, f'{part["name"]} 的{label} {AXES[axis]}')
                    if value is not None and abs(part[field][axis] - value) > 1e-9:
                        part[field][axis], moved = value, True
    face_members = mating.mate_members(mates, mating.FACE_KINDS)
    for mate in mates:
        if mate['kind'] not in MATE_KINDS or not (0 <= mate['part'] < len(parts) and 0 <= mate['to'] < len(parts)):
            continue
        part, base, axis = parts[mate['part']], parts[mate['to']], AXES.index(mate['axis'])
        if mate['kind'] == 'coaxial':
            targets = {other: base['move'][other] for other in range(3) if other != axis}
        else:
            gap = value_of(mate['value'], f'配合 {part["name"]} → {base["name"]}')
            targets = {axis: base['move'][axis] + gap} if gap is not None else {}
        if mate['part'] in face_members:
            continue
        for other, value in targets.items():
            if abs(part['move'][other] - value) > 1e-9:
                part['move'][other], moved = float(value), True
    return moved, problems
