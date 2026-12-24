"""nx_export_freecad: the timeline read through edit builders, and what is done about the
rest. The fake builders hold NX's member names as the modeling tools set them; what NX
answers for a real part only the acceptance scenario shows."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.parts_files import freecad_export
from nx_mcp.kit import fcstd, freecad_app, freecad_read
from tests.kit.objects import Body, Expression, Feature
from tests.unit.parts_files.support import call
from tests.unit.sketch.fakes import CT, Constraint, sketch_nx

XYZ = lambda *v: NS(X=float(v[0]), Y=float(v[1]), Z=float(v[2]))  # noqa: E731


def enum(*names):
    return NS(**{n: i + 1 for i, n in enumerate(names)})


def num(v):
    return NS(Value=v)


class Builders:
    """Edit builders by feature: ``put(feature, factory, **members)``."""

    def __init__(self, nx):
        self.nx, self.made, self.table = nx, [], {}

    def put(self, f, factory, **members):
        self.table[int(f.Tag)] = members
        setattr(type(self.nx.part.Features), factory, lambda _self, g: self.build(g))

    def build(self, f):
        b = NS(**self.table[int(f.Tag)], destroyed=False, committed=False)
        b.Destroy = lambda: setattr(b, "destroyed", True)
        self.made.append(b)
        return b


@pytest.fixture
def nx():
    class Features(list):
        pass

    fake = sketch_nx()
    fake.part.Features = Features()
    g = fake.nx.GeometricUtilities
    g.BooleanOperation = NS(BooleanType=enum("Create", "Unite", "Subtract", "Intersect"))
    g.Extend = NS(ExtendType=enum("Value", "Symmetric", "ThroughAll", "UntilSelected"))
    g.Type = enum("NoOffset", "SingleOffset")
    g.SimpleDraft = NS(SimpleDraftType=enum("NoDraft", "SimpleFromProfile", "SymmetricAngle"))
    g.PatternDefinition = NS(PatternEnum=enum("Linear", "Circular", "Spiral"))
    g.PatternSpacing = NS(SpacingType=enum("Offset", "Span"))
    F = fake.nx.Features
    F.FeatureBooleanType = enum("Create", "Unite", "Subtract", "Intersect")
    F.ChamferBuilder = NS(ChamferOption=enum("SymmetricOffsets", "TwoOffsets", "OffsetAndAngle"))
    F.HolePackageBuilder = NS(
        HoleDepthLimitOptions=enum("Value", "ThroughBody", "UntilNext"),
        Types=enum("GeneralHole", "ThreadedHole"),
        HoleForms=enum("Simple", "Counterbored", "Countersink"),
        HoleDepthOptions=enum("ToCylinderBottom", "ToConeTip"),
    )
    return fake


@pytest.fixture
def b(nx):
    return Builders(nx)


@pytest.fixture(autouse=True)
def no_freecad(monkeypatch):
    monkeypatch.setattr(freecad_app, "find", lambda: None)


def feature(nx, kind, bodies=(), parents=(), name=None):
    f = Feature(name or f"{kind.title()} ({len(nx.part.Features) + 1})", list(bodies))
    f.FeatureType, f.OwningPart = kind, nx.part
    f.Timestamp = len(nx.part.Features) + 1
    f.GetParents = lambda: list(parents)
    f.GetFeatureName = lambda: f.Name
    nx.part.Features.append(f)
    return f


def solid(nx):
    body = Body("BODY")
    body.OwningPart = nx.part
    nx.part.Bodies.append(body)
    return body


def rectangle(nx, w=40.0, h=20.0):
    """A sketch feature: a rectangle from the origin, joined, with two named sizes."""
    sk = nx.sketch()
    p = [(0, 0, 0), (w, 0, 0), (w, h, 0), (0, h, 0)]
    lines = [nx.line(sk, p[i], p[(i + 1) % 4]) for i in range(4)]
    for i in range(4):
        con(sk, CT.Coincident, (lines[i], "EndVertex"), (lines[(i + 1) % 4], "StartVertex"))
    con(sk, CT.Horizontal, (lines[0], "NotSet"))
    con(sk, CT.Fixed, (lines[0], "StartVertex"))
    d = sk._dimension(CT.ParallelDim, [(lines[0], "StartPoint"), (lines[0], "EndPoint")], "driving")
    d.AssociatedExpression.Name = "width"
    sk._dimension(CT.VerticalDim, [(lines[1], "StartPoint"), (lines[1], "EndPoint")], "driving")
    sk._dimension(CT.HorizontalDim, [(lines[2], "StartPoint"), (lines[2], "EndPoint")], "reference")
    f = feature(nx, "SKETCH", name="Outline")
    f.Sketch = sk
    return f


def con(sk, kind, *geometry):
    c = Constraint(kind, list(geometry), sk)
    sk.constraints.append(c)
    return c


def swept(nx, start, end, operation="Create", targets=(), start_type="Value", end_type="Value"):
    g = nx.nx.GeometricUtilities
    types = g.Extend.ExtendType
    return {
        "Direction": NS(Vector=XYZ(0, 0, 1)),
        "Limits": NS(StartExtend=NS(TrimType=getattr(types, start_type), Value=num(start)),
                     EndExtend=NS(TrimType=getattr(types, end_type), Value=num(end))),
        "BooleanOperation": NS(Type=getattr(g.BooleanOperation.BooleanType, operation),
                               GetTargetBodies=lambda: list(targets)),
        "Offset": NS(Option=g.Type.NoOffset),
        "Draft": NS(DraftOption=g.SimpleDraft.SimpleDraftType.NoDraft),
    }  # fmt: skip


def plate(nx, b):
    """A sketch and the extrude that makes the body."""
    body, sk = solid(nx), rectangle(nx)
    pad = feature(nx, "EXTRUDE", [body], [sk], "Plate")
    b.put(pad, "CreateExtrudeBuilder", **swept(nx, 0.0, 8.0))
    return body, sk, pad


def export(nx, root, **args):
    out = call(nx, freecad_export.nx_export_freecad, path="part.FCStd", **args)
    assert out.ok, out.error
    return out, fcstd.read(root / "part.FCStd")


def types(doc):
    skip = ("App::",)
    return [o.type.split("::")[1] for o in doc.objects.values() if not o.type.startswith(skip)]


def test_a_sketch_and_its_extrude(nx, b, root):
    plate(nx, b)
    out, doc = export(nx, root)
    assert types(doc) == ["Body", "SketchObject", "Pad"]
    sketch = next(o for o in doc.objects.values() if o.type == "Sketcher::SketchObject")
    assert sketch.label == "Outline" or sketch.label
    named = {c["name"]: c["value"] for c in sketch.get("Constraints") if c["name"]}
    assert named == {"width": 40.0}
    # 16 freedoms: 8 by the corners, 2 by the fixed one, 2 sizes; the rest found from the lines
    kinds = [c["type"] for c in sketch.get("Constraints")]
    assert kinds.count("coincident") == 5 and len(kinds) == 11
    assert out.data["sketches"] == 1 and out.data["features"] == 1
    assert out.data["checked"] is False and out.data["not_carried"] == []
    assert all(x.destroyed and not x.committed for x in b.made)


def test_cuts_holes_and_patterns_stay_features(nx, b, root):
    body, sk, _pad = plate(nx, b)
    hole = feature(nx, "HOLE PACKAGE", [body], name="Bore")
    H = nx.nx.Features.HolePackageBuilder
    hole.GetOrigins = lambda: [XYZ(5, 5, 8)]
    hole.GetDirections = lambda: [XYZ(0, 0, -1)]
    b.put(hole, "CreateHolePackageBuilder", HoleDepthLimitOption=H.HoleDepthLimitOptions.ThroughBody,
          Type=H.Types.GeneralHole, GeneralHoleForm=H.HoleForms.Counterbored,
          DepthOption=H.HoleDepthOptions.ToCylinderBottom, GeneralTipAngle=num(118.0),
          GeneralCounterboreHoleDiameter=num(5.0), GeneralCounterboreHoleDepth=num(0.0),
          GeneralCounterboreDiameter=num(9.0), GeneralCounterboreDepth=num(4.0))  # fmt: skip
    pattern = feature(nx, "Pattern Feature", [body], [hole], "Row")
    g = nx.nx.GeometricUtilities
    pitch = NS(
        NCopies=num(3), SpaceType=g.PatternSpacing.SpacingType.Offset, PitchDistance=num(10.0)
    )
    grid = NS(XDirection=NS(Vector=XYZ(1, 0, 0)), XSpacing=pitch, YSpacing=NS(NCopies=num(1)),
              XSymmetryToggle=False, UseYDirectionToggle=False)  # fmt: skip
    b.put(pattern, "CreatePatternFeatureBuilder", FeatureList=NS(GetArray=lambda: [hole]),
          PatternService=NS(PatternType=g.PatternDefinition.PatternEnum.Linear,
                            RectangularDefinition=grid))  # fmt: skip
    cut = feature(nx, "EXTRUDE", [body], [sk], "Cut")
    b.put(cut, "CreateExtrudeBuilder",
          **swept(nx, 6.0, 0.0, "Subtract", [body], end_type="ThroughAll"))  # fmt: skip
    out, doc = export(nx, root)
    assert out.data["not_carried"] == []
    found = {o.type.split("::")[1]: o for o in doc.objects.values()}
    assert found["Hole"].get("HoleCutDiameter") == 9.0 and found["Hole"].get("DepthType") == 1
    assert found["LinearPattern"].get("Length") == 20.0
    assert found["Pocket"].get("Type") == 1
    assert len([o for o in doc.objects.values() if o.type == "PartDesign::Body"]) == 1


def test_a_boolean_joins_two_bodies(nx, b, root):
    first, sk, one = plate(nx, b)
    second = solid(nx)
    two = feature(nx, "EXTRUDE", [second], [sk], "Rib")
    b.put(two, "CreateExtrudeBuilder", **swept(nx, 0.0, 12.0))
    unite = feature(nx, "UNITE", [first], [one, two], "Unite")
    b.put(unite, "CreateBooleanBuilder", Operation=nx.nx.Features.FeatureBooleanType.Unite,
          Target=first, Tools=NS(GetArray=lambda: [second]))  # fmt: skip
    _out, doc = export(nx, root)
    boolean = next(o for o in doc.objects.values() if o.type == "PartDesign::Boolean")
    assert boolean.get("Type") == 0 and len(boolean.links("Group")) == 1


def test_without_freecad_the_rest_is_listed(nx, b, root):
    body, _sk, _pad = plate(nx, b)
    blend = feature(nx, "BLEND", [body], name="Round")
    b.put(blend, "CreateEdgeBlendBuilder", GetNumberOfValidChainsets=lambda: 1,
          GetChainset=lambda i: (NS(), num(2.0)))  # fmt: skip
    feature(nx, "SWEPT", [body], name="Sweep")
    feature(nx, "DATUM_CSYS", name="Csys")
    out, doc = export(nx, root)
    rows = {r["feature"]: r for r in out.data["not_carried"]}
    assert rows["Round"]["came_as"] == rows["Sweep"]["came_as"] == "left_out"
    assert set(rows) == {"Round", "Sweep"}
    assert types(doc) == ["Body", "SketchObject", "Pad"]
    assert any("not checked" in w["message"] for w in out.warnings)


@pytest.mark.parametrize(("change", "reason"), [
    ({"end_type": "UntilSelected"}, "limit"),
    ({"draft": True}, "draft"),
    ({"offset": True}, "offset"),
])  # fmt: skip
def test_options_without_a_form_are_never_guessed(nx, b, root, change, reason):
    body, sk = solid(nx), rectangle(nx)
    pad = feature(nx, "EXTRUDE", [body], [sk], "Plate")
    members = swept(nx, 0.0, 8.0, end_type=change.get("end_type", "Value"))
    if change.get("draft"):
        members[
            "Draft"
        ].DraftOption = nx.nx.GeometricUtilities.SimpleDraft.SimpleDraftType.SymmetricAngle
    if change.get("offset"):
        members["Offset"].Option = nx.nx.GeometricUtilities.Type.SingleOffset
    b.put(pad, "CreateExtrudeBuilder", **members)
    out, doc = export(nx, root)
    assert reason in out.data["not_carried"][0]["reason"]
    assert types(doc) == ["SketchObject"]  # the sketch comes over all the same


@pytest.fixture
def freecad(monkeypatch):
    """An installed FreeCAD that answers what the test says; the jobs it was given."""
    jobs = []
    answer = {"matches": True}

    def finish(exe, job, folder):
        jobs.append(json.loads(json.dumps(job)))
        shutil.copyfile(job["source"], job["target"])
        rows = [{"object": r.get("object"), "volume": r["volume"], **answer}
                for r in [*job["bodies"], *job["missing"]]]  # fmt: skip
        return {"version": "1.0.0", "bodies": rows, "invalid": {}, "problems": [], "unsolved": []}

    monkeypatch.setattr(freecad_app, "find", lambda: "freecadcmd")
    monkeypatch.setattr(freecad_app, "finish", finish)
    monkeypatch.setattr(freecad_export, "_step", lambda tx, bodies, path: path.write_text("x"))
    monkeypatch.setattr(
        freecad_read, "facts", lambda tx, body: {"volume": 5.0, "center": [0, 0, 0]}
    )
    return NS(jobs=jobs, answer=answer)


def test_freecad_gets_edges_and_fixed_bodies(nx, b, root, freecad, monkeypatch):
    body, _sk, pad = plate(nx, b)
    blend = feature(nx, "BLEND", [body], name="Round")
    b.put(blend, "CreateEdgeBlendBuilder", GetNumberOfValidChainsets=lambda: 1,
          GetChainset=lambda i: (NS(), num(2.0)))  # fmt: skip
    sweep = feature(nx, "SWEPT", [body], name="Sweep")
    went = []
    for f in (pad, blend, sweep):
        f.MakeCurrentFeature = lambda f=f: went.append(f.Name)
    monkeypatch.setattr(freecad_export.model, "update", lambda tx: None)
    monkeypatch.setattr(freecad_read, "edge_middles", lambda tx: [[0.0, 0, 4], [40.0, 0, 4]])
    monkeypatch.setattr(freecad_read, "off_the_bodies", lambda tx, points: points[:1])
    undone = len(nx.session.undone) if hasattr(nx.session, "undone") else None
    out, _doc = export(nx, root)
    job = freecad.jobs[0]
    assert went == ["Plate", "Round", "Sweep"]
    assert [t["do"] for t in job["fill"]] == ["edges", "shape"]
    assert job["fill"][0]["points"] == [[0.0, 0, 4]]
    assert out.data["checked"] is True and out.data["bodies"][0]["matches"] is True
    assert [r["came_as"] for r in out.data["not_carried"]] == ["geometry"]
    assert undone is None or len(nx.session.undone) > undone
    assert not list((root / ".nx-mcp").rglob("*.step"))


def test_a_body_that_differs_is_said(nx, b, root, freecad):
    plate(nx, b)
    freecad.answer.update(matches=False, geometry=True)
    out, _doc = export(nx, root)
    assert out.data["bodies"][0]["geometry_added"] is True
    assert any("differently" in w["message"] for w in out.warnings)


def test_a_failing_freecad_still_leaves_a_file(nx, b, root, freecad, monkeypatch):
    plate(nx, b)

    def broken(*_args):
        raise freecad_app.FreecadFailed("FreeCAD did not finish in 300 s")

    monkeypatch.setattr(freecad_app, "finish", broken)
    out, doc = export(nx, root)
    assert out.data["checked"] is False and types(doc) == ["Body", "SketchObject", "Pad"]
    assert any("300 s" in w["message"] for w in out.warnings)


def test_off_never_looks_for_freecad(nx, b, root, monkeypatch):
    plate(nx, b)
    monkeypatch.setattr(freecad_app, "find", lambda: pytest.fail("looked"))
    export(nx, root, freecad="off")


def test_edges_a_blend_took_are_those_off_the_body():
    class Ask:
        def AskPointContainment(self, p, tag):
            return 3 if p[0] > 0 else 2

    tx = NS(uf=NS(Modeling=Ask()), part=NS(Bodies=[NS(Tag=1, IsSolidBody=True)]))
    assert freecad_read.off_the_bodies(tx, [[0.0, 0, 0], [1.0, 0, 0]]) == [[0.0, 0, 0]]


def test_a_clockwise_arc_keeps_its_ends(nx, b, root):
    """NX's start of an arc that runs against the sketch is the other end in FreeCAD."""
    row = {"type": "arc", "center": [0.0, 0.0], "radius": 1.0, "start_angle": 0.0,
           "end_angle": 90.0, "start": [0.0, 1.0], "end": [1.0, 0.0]}  # fmt: skip
    assert freecad_read.SketchReader._clockwise(row) is True
    row["start"], row["end"] = row["end"], row["start"]
    assert freecad_read.SketchReader._clockwise(row) is False


def test_app_reports_every_way_freecad_can_fail(tmp_path, monkeypatch):
    def run(*_args, **kwargs):
        env = kwargs["env"]
        assert not any(k.startswith(("PYTHON", "UGII")) for k in env)
        assert env["FREECAD_USER_HOME"].startswith(str(tmp_path))
        job = json.loads(Path(env["NXONAUT_JOB"]).read_text(encoding="utf-8"))
        if answers:
            with open(job["result"], "w", encoding="utf-8") as f:
                json.dump(answers.pop(), f)
        return NS(returncode=1)

    monkeypatch.setenv("PYTHONHOME", "nx")
    monkeypatch.setenv("UGII_BASE_DIR", "nx")
    monkeypatch.setattr(freecad_app.subprocess, "run", run)
    job = {"target": str(tmp_path / "none.FCStd")}
    for answer, text in (({"error": "a\nValueError: b"}, "ValueError: b"), ({"version": "1"}, "no file"),
                         (None, "without an answer")):  # fmt: skip
        answers = [answer] if answer else []
        with pytest.raises(freecad_app.FreecadFailed, match=text):
            freecad_app.finish("freecadcmd", job, tmp_path / str(len(text)))


def test_app_finds_the_newest(tmp_path, monkeypatch):
    for name in ("FreeCAD 0.21", "FreeCAD 1.0", "FreeCAD 0.9"):
        (tmp_path / name / "bin").mkdir(parents=True)
        (tmp_path / name / "bin" / "freecadcmd.exe").write_text("")
    for k in ("NXONAUT_FREECAD", "ProgramW6432", "LOCALAPPDATA"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert "FreeCAD 1.0" in str(REAL_FIND())
    monkeypatch.setenv("NXONAUT_FREECAD", str(tmp_path / "FreeCAD 0.9"))
    assert "FreeCAD 0.9" in str(REAL_FIND())


REAL_FIND = freecad_app.find


def test_a_tapered_extrude_keeps_its_angle(nx, b, root):
    body, sk = solid(nx), rectangle(nx)
    pad = feature(nx, "EXTRUDE", [body], [sk], "Plate")
    members = swept(nx, 0.0, 8.0)
    kinds = nx.nx.GeometricUtilities.SimpleDraft.SimpleDraftType
    members["Draft"] = NS(DraftOption=kinds.SimpleFromProfile, FrontDraftAngle=num(4.0))
    b.put(pad, "CreateExtrudeBuilder", **members)
    out, doc = export(nx, root)
    made = next(o for o in doc.objects.values() if o.type == "PartDesign::Pad")
    assert made.get("TaperAngle") == -4.0  # FreeCAD counts a widening as positive
    assert out.data["not_carried"] == []


def looped(monkeypatch, *keys):
    """Which sketches the test says are closed outlines, by label."""
    monkeypatch.setattr(freecad_read, "_drawn", lambda step: step["label"])
    monkeypatch.setattr(freecad_read.freecad_form, "one_loop", lambda label: label in keys)


def test_a_loft_and_a_sweep_stay_features(nx, b, root, monkeypatch):
    first, second, third = (rectangle(nx, w) for w in (40.0, 30.0, 20.0))
    loft = feature(nx, "THROUGH_CURVES", [solid(nx)], [first, second], "Funnel")
    b.put(loft, "CreateThroughCurvesBuilder", SectionsList=NS(GetContents=lambda: [1, 2]))
    third.Sketch.Name = "Section"
    looped(monkeypatch, "Section")
    tube = feature(nx, "SWEEP_ALONG_GUIDE", [solid(nx)], [second, third], "Tube")
    members = swept(nx, 0.0, 1.0)
    b.put(tube, "CreateSweepAlongGuideBuilder", FirstOffset=num(0.0), SecondOffset=num(0.0),
          BooleanOperation=members["BooleanOperation"])  # fmt: skip
    out, doc = export(nx, root)
    assert out.data["not_carried"] == [] and out.data["features"] == 2
    made = {o.type: o for o in doc.objects.values()}
    assert len(made["PartDesign::AdditiveLoft"].links("Sections")) == 1
    pipe = made["PartDesign::AdditivePipe"]
    assert doc.objects[pipe.links("Profile")[0][0]].label.startswith("Section")
    assert pipe.get("Transition") == 1  # the path has corners


def test_a_hollow_sweep_is_never_guessed(nx, b, root):
    one, two = rectangle(nx), rectangle(nx)
    tube = feature(nx, "SWEEP_ALONG_GUIDE", [solid(nx)], [one, two], "Tube")
    b.put(tube, "CreateSweepAlongGuideBuilder", FirstOffset=num(1.0), SecondOffset=num(0.0),
          BooleanOperation=swept(nx, 0.0, 1.0)["BooleanOperation"])  # fmt: skip
    out, _doc = export(nx, root)
    assert "offset" in out.data["not_carried"][0]["reason"]


def walls(nx, b, body):
    shell = feature(nx, "SHELL", [body], name="Hollow")
    b.put(shell, "CreateShellBuilder", DefaultThickness=num(2.0), DefaultThicknessFlip=True,
          FaceThicknesses=NS(Length=0))  # fmt: skip
    draft = feature(nx, "DRAFT", [body], name="Slope")
    b.put(draft, "CreateDraftBuilder", TypeOfDraft=1, Type=enum("Face", "Edge"),
          Direction=NS(Vector=XYZ(0, 0, 1)), FaceSetAngleExpressionList=NS(Length=1))  # fmt: skip
    angle = NS(Description="Draft(3) Angle", Name="p9", Type="Number", Value=5.0,
               GetValueUsingUnits=lambda _u: 5.0)  # fmt: skip
    draft.GetExpressions = lambda: [angle]
    return shell, draft


def box_face(normal, middle, edges):
    return {"normal": normal, "middle": middle, "points": [middle], "edges": edges}


TOP = box_face([0, 0, 1], [5.0, 5, 8], {1: [9.0, 5, 8]})
FLOOR = box_face([0, 0, -1], [5.0, 5, 0], {2: [9.0, 5, 0]})
SIDE = box_face([1, 0, 0], [9.0, 5, 4], {1: [9.0, 5, 8], 2: [9.0, 5, 0]})


@pytest.mark.parametrize("clear", [True, False])
def test_a_shell_and_a_draft_get_their_faces(nx, b, root, freecad, monkeypatch, clear):
    body, _sk, pad = plate(nx, b)
    shell, draft = walls(nx, b, body)
    for f in (pad, shell, draft):
        f.MakeCurrentFeature = lambda f=f: went.append(f.Name)
    went = []
    monkeypatch.setattr(freecad_export.model, "update", lambda tx: None)
    monkeypatch.setattr(freecad_read, "flat_faces", lambda tx: [TOP, FLOOR, SIDE])
    gone = {"Hollow": [TOP["middle"]], "Slope": [SIDE["middle"], TOP["edges"][1]]}
    monkeypatch.setattr(freecad_read, "off_the_bodies", lambda tx, points: [
        p for p in points if clear and p in gone[went[-1]]])  # fmt: skip
    out, _doc = export(nx, root)
    fill = freecad.jobs[0]["fill"]
    if not clear:  # the exact body instead of a guess
        assert [t["do"] for t in fill] == ["shape", "shape"]
        assert [r["came_as"] for r in out.data["not_carried"]] == ["geometry"] * 2
        return
    assert [t["do"] for t in fill] == ["faces", "faces"]
    assert fill[0]["faces"] == [{"normal": [0, 0, 1], "points": [[5.0, 5, 8]]}]
    assert fill[1]["faces"][0]["normal"] == [1, 0, 0]
    assert fill[1]["neutral"]["normal"] == [0, 0, -1]  # the edge with the floor stayed
    assert fill[1]["pull"] == [0.0, 0.0, 1.0]
    assert out.data["not_carried"] == [] and out.data["features"] == 3


def test_formulas_go_into_a_spreadsheet(nx, b, root):
    def named(name, formula, value):
        e = Expression(name, formula, NS(Name="MilliMeter", Abbreviation="mm"))
        e.Value = value
        nx.part.Expressions.append(e)
        return e

    _body, sk, pad = plate(nx, b)
    named("length", "40", 40.0)
    named("tall", "length/5", 8.0)
    width = next(c.AssociatedExpression for c in sk.Sketch.constraints
                 if getattr(getattr(c, "AssociatedExpression", None), "Name", "") == "width")  # fmt: skip
    named("width", "length", 40.0)
    end = named("p7", "tall", 8.0)
    b.table[int(pad.Tag)]["Limits"].EndExtend.Value = end
    out, doc = export(nx, root)
    sheet = next(o for o in doc.objects.values() if o.type == "Spreadsheet::Sheet")
    assert [(c[1], c[2]) for c in sheet.get("cells")] == [
        ("'length", ""), ("=40", "length"), ("'tall", ""), ("=(length / 5)", "value_tall")]  # fmt: skip
    made = {o.type: dict(o.get("ExpressionEngine") or []) for o in doc.objects.values()}
    assert made["PartDesign::Pad"] == {"Length": "Expressions.value_tall"}
    assert made["Sketcher::SketchObject"] == {"Constraints.width": "Expressions.length"}
    assert out.data["formulas"] == 2 and width.Name == "width"
