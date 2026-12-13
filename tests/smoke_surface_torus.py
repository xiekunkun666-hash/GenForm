"""环面曲线等距的离屏界面流程。"""
from pathlib import Path

import numpy as np
from PySide6.QtTest import QTest


def torus_offset_workflow(app, view, folder):
    session = app.session

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[-1]['ok'], replies[-1]
        return replies[-1].get('id')

    app.newOf('part')
    profile = execute('sketch', plane='XZ', shapes=[dict(type='circle', cx=14, cy=0, r=4)])
    execute('revolve', sketch=profile, axis='SY', angle=360)
    face = next(face for face in session.model['faces'] if face['type'] == 'torus')
    reference = {'point': face['center'], 'area': face['area'], 'type': face['type'],
                 'owner': face.get('feature'), 'index': face['id']}
    path = execute('curve_surface', faces=[reference], wrap=True,
                   points=[[0.94, 0.42], [0.99, 0.48], [0.06, 0.54]])
    app.selectFeature(path)
    app.startCommand('curve_surface_offset')
    if next(field for field in app._form['fields'] if field['key'] == 'path')['value'] != path:
        app.setField('path', path)
    QTest.qWait(250)
    preview = view._curve_preview.copy()
    assert len(preview) > 10 and not app.previewNote, app.previewNote
    app.acceptForm()
    offset = session.document.features[-1]['id']
    assert session.model['status'][offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][offset], preview)
    target = str(Path(folder) / 'surface-torus-offset.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert session.model['status'][offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][offset], preview)
