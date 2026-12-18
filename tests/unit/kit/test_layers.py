"""kit.layers: sketches, curves and datums on layers of their own."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

from nx_mcp.kit import builders, layers


class Obj:
    _tag = 100

    def __init__(self, layer=1):
        Obj._tag += 1
        self.Tag = Obj._tag
        self.Layer = layer


class Sketch(Obj):
    def __init__(self, curves=(), layer=1):
        super().__init__(layer)
        self.curves = list(curves)

    def GetAllGeometry(self):
        return self.curves


class DatumPlane(Obj):
    pass


class CartesianCoordinateSystem(Obj):
    pass


class DatumCsys(Obj):
    def __init__(self, entities):
        super().__init__()
        self.entities = entities

    def GetEntities(self):
        return self.entities


class Manager:
    def __init__(self):
        self.calls = []

    def MoveDisplayableObjects(self, layer, objects):
        self.calls.append((layer, len(objects)))
        for o in objects:
            o.Layer = layer


def _tx(root=None, **part):
    warnings = []
    tx = NS(
        part=NS(Layers=Manager(), **part),
        workspace=NS(root=root) if root else None,
        uf=NS(View=NS(AskViewDependentStatus=lambda _t: (0,))),
        warn=lambda code, text: warnings.append((code, text)),
    )
    tx.warnings = warnings
    return tx


def test_defaults_without_workspace():
    assert layers.scheme(_tx()) == {"sketches": 21, "curves": 41, "datums": 61}


def test_place_sketch_with_curves_and_datum_feature():
    tx = _tx()
    curve = Obj()
    sketch = Sketch([curve])
    assert layers.place(tx, sketch) == 2
    assert sketch.Layer == curve.Layer == 21
    plane, csys = DatumPlane(), CartesianCoordinateSystem()
    assert layers.place(tx, DatumCsys([plane, csys, Obj()])) == 2
    assert plane.Layer == csys.Layer == 61
    assert layers.place(tx, Obj()) == 0  # a body or other feature stays


def test_follow_puts_new_curves_on_the_sketch_layer():
    tx = _tx()
    curve = Obj()
    assert layers.follow(tx, Sketch(layer=21), [curve]) == 1 and curve.Layer == 21


def test_tidy_moves_only_objects_sharing_a_body_layer():
    curve, loose, apart = Obj(), Obj(), DatumPlane(layer=70)
    sketch, plane = Sketch([curve]), DatumPlane()
    tx = _tx(
        Bodies=[Obj()],
        Sketches=[sketch],
        Curves=[curve, loose],
        Datums=[plane, apart],
        CoordinateSystems=[],
    )
    assert layers.tidy(tx) == {21: 2, 41: 1, 61: 1}
    assert (sketch.Layer, curve.Layer, loose.Layer, plane.Layer, apart.Layer) == (
        21,
        21,
        41,
        61,
        70,
    )
    assert layers.tidy(tx) == {}


def test_user_rule_changes_and_turns_off(tmp_path, monkeypatch):
    from nx_mcp import design_rules

    monkeypatch.setattr(layers, "RULES", design_rules.merged)
    (tmp_path / "nxonaut-rules.json").write_text(
        json.dumps({"topics": {"layers": {"rules": {"sketches": "off", "datums": "62 datums"}}}})
    )
    tx = _tx(tmp_path)
    assert layers.scheme(tx) == {"sketches": None, "curves": 41, "datums": 62}
    sketch = Sketch()
    assert layers.place(tx, sketch) == 0 and sketch.Layer == 1


def test_no_layer_manager_leaves_objects():
    tx = NS(part=NS(), workspace=None)
    assert layers.place(tx, Sketch()) == 0 and layers.tidy(tx) == {}


def test_builder_commit_places_the_result():
    tx = _tx()
    sketch = Sketch()
    native = NS(Commit=lambda: sketch, Destroy=lambda: None)
    with builders.build(tx, lambda: native) as b:
        b.commit()
    assert sketch.Layer == 21


def test_refused_move_is_a_note():
    tx = _tx()

    def refuse(*_):
        raise RuntimeError("no")

    tx.part.Layers.MoveDisplayableObjects = refuse
    assert layers.place(tx, Sketch()) == 0
    assert tx.warnings and tx.warnings[0][0] == "NX_NOTE"
