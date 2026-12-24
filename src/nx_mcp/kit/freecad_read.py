"""The work part's timeline as the steps ``freecad_write`` takes.

``Reader(tx).run()`` goes through the active features in order. Sketches give their curves,
constraints and driving dimensions; features give their numbers through their edit builder,
which is destroyed uncommitted; a number keeps the name of its NX expression
(``core.types.Formula``), and ``Found.expressions`` says what each expression is. Nothing is guessed: a feature or option without a reader
here becomes a ``fixed`` step, whose exact body is exported from NX (``states``).

A ``Chain`` is one body on its way through the timeline. NX keeps the body's tag while
features change it; a consumed body is found through the features the step depends on.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from typing import Any

from nx_mcp.core.errors import NXError
from nx_mcp.core.types import CountFormula, Formula
from nx_mcp.kit import (
    builders,
    curve,
    expr,
    features,
    freecad_constraints,
    freecad_form,
    geom,
    measure,
    readback,
)
from nx_mcp.kit import (
    facts as kfacts,
)
from nx_mcp.kit import sketch as ksketch
from nx_mcp.kit.freecad_expressions import MARKED, Book
from nx_mcp.kit.freecad_sketch import H_AXIS, V_AXIS, point_of
from nx_mcp.kit.result import enum_name

# Features that hold no shape of their own.
QUIET = re.compile(r"DATUM|CSYS|POINT|GROUP|NOTE|SYMBOL|THREAD", re.IGNORECASE)


class NoReader(Exception):
    """A feature or option this module does not read (the text says why)."""


@dataclass
class Chain:
    label: str
    key: str = ""
    tags: set[int] = field(default_factory=set)


@dataclass
class Found:
    steps: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)  # {"feature", "type", "reason", "as"}
    chains: list[Chain] = field(default_factory=list)
    native: dict[str, Any] = field(default_factory=dict)  # step key -> NX feature
    dropped: list[str] = field(default_factory=list)
    expressions: dict[str, dict] = field(default_factory=dict)


def _value(expression) -> float:
    """The number of a builder's expression, which remembers the expression's name."""
    value, name = float(expression.Value), str(getattr(expression, "Name", "") or "")
    return Formula(value, name) if expr.NAME.fullmatch(name) else value


def _count(expression) -> int:
    value = _value(expression)
    text = getattr(value, "formula", None)
    return CountFormula(round(value), text) if text else round(value)


def expressions(tx) -> dict[str, dict]:
    """``{name: {"formula", "value", "units"}}`` of the part's number expressions."""
    out = {}
    for e in getattr(tx.part, "Expressions", None) or []:
        value = expr.value_or_none(tx, e)
        if value is not None:
            out[str(e.Name)] = {"formula": str(e.RightHandSide), "value": float(value),
                                "units": expr.units(e)}  # fmt: skip
    return out


def _vector(v) -> list[float]:
    return geom.unit(geom.xyz(v))


def kind_of(f) -> str:
    """The feature's reader name: NXOpen's class, else its FeatureType."""
    names = {
        "Extrude": "extrude", "Revolve": "revolve", "HolePackage": "hole", "SketchFeature": "sketch",
        "BooleanFeature": "boolean", "EdgeBlend": "blend", "Chamfer": "chamfer",
        "PatternFeature": "pattern", "Mirror": "mirror", "Shell": "shell", "Draft": "draft",
        "ThroughCurves": "loft", "SweepAlongGuide": "sweep",
    }  # fmt: skip
    types = {
        "SKETCH": "sketch", "EXTRUDE": "extrude", "REVOLVED": "revolve", "REVOLVE": "revolve",
        "SWP104": "revolve", "HOLE PACKAGE": "hole", "HOLE_PACKAGE": "hole", "UNITE": "boolean",
        "SUBTRACT": "boolean", "INTERSECT": "boolean", "BLEND": "blend", "CHAMFER": "chamfer",
        "PATTERN FEATURE": "pattern", "PATTERN_FEATURE": "pattern", "MIRROR": "mirror",
        "MIRROR FEATURE": "mirror", "SHELL": "shell", "DRAFT": "draft", "TAPER": "draft",
        "THROUGH_CURVES": "loft", "THROUGH CURVES": "loft", "THRU_CURVES": "loft",
        "SWEEP_ALONG_GUIDE": "sweep", "SWEEP ALONG GUIDE": "sweep",
    }  # fmt: skip
    text = str(getattr(f, "FeatureType", "") or "").upper()
    return names.get(type(f).__name__) or types.get(text) or ""


def label_of(f) -> str:
    """The name in the Part Navigator, without NX's quotes."""
    name = ""
    with contextlib.suppress(Exception):
        name = str(f.GetFeatureName() or "")
    return name.replace('"', "").strip() or str(getattr(f, "JournalIdentifier", "") or "Feature")


def solids_of(f) -> list:
    get = getattr(f, "GetBodies", None)
    if get is None:
        return []
    return [b for b in get() if getattr(b, "IsSolidBody", True)]


class Reader:
    def __init__(self, tx) -> None:
        self.tx = tx
        self.found = Found()
        self.at: dict[int, str] = {}  # feature tag -> step key
        self.chain: dict[int, Chain] = {}  # feature tag -> the body it left
        self.sheets = 0

    def run(self) -> Found:
        self.found.expressions = expressions(self.tx)
        book = Book(self.found.expressions)
        self.told = {name for name in self.found.expressions if book.telling(name)}
        for tag, (f, suppressed, active) in features.states(self.tx, self.tx.part).items():
            if not active or suppressed:
                continue
            self.tx.checkpoint()
            kind, key = kind_of(f), f"f{tag}"
            try:
                if kind == "sketch":
                    self.sketch(f, key)
                    continue
                if not kind:
                    if not solids_of(f) or QUIET.search(str(getattr(f, "FeatureType", ""))):
                        self.quiet(f)
                        continue
                    raise NoReader("this kind of feature")
                step = getattr(self, "_" + kind)(f)
            except NoReader as reason:
                self.fixed(f, key, str(reason))
                continue
            except NXError as error:
                self.fixed(f, key, f"NX does not show its inputs: {error.message}"[:200])
                continue
            self.add(f, key, step)
        return self.found

    def quiet(self, f) -> None:
        text = str(getattr(f, "FeatureType", "") or "")
        if not QUIET.search(text):
            self.note(f, "it has no solid body", "left_out")

    def note(self, f, reason: str, how: str) -> None:
        self.found.notes.append({"feature": label_of(f), "type": str(getattr(f, "FeatureType", "")),
                                 "reason": reason, "as": how})  # fmt: skip

    def add(self, f, key: str, step: dict) -> None:
        """Append a step and move its body's chain on to it."""
        chain: Chain | None = step.pop("chain", None)
        if chain is None:
            chain = Chain(label_of(f))
            self.found.chains.append(chain)
            step["body_label"] = chain.label
        chain.key = key
        chain.tags |= {int(b.Tag) for b in solids_of(f)}
        self.at[int(f.Tag)], self.chain[int(f.Tag)] = key, chain
        self.found.native[key] = f
        self.found.steps.append({**step, "key": key, "label": label_of(f)})

    def fixed(self, f, key: str, reason: str) -> None:
        """The bodies the feature leaves, as exact geometry."""
        bodies = solids_of(f)
        if not bodies:
            self.note(f, reason, "left_out")
            return
        self.note(f, reason, "geometry")
        for i, body in enumerate(bodies):
            chain = next((c for c in self.found.chains if int(body.Tag) in c.tags), None)
            if chain is None and len(bodies) == 1:
                chain = self.sole(f)
            step = {"op": "fixed", "body": chain.key if chain else None, "index": i,
                    "chain": chain}  # fmt: skip
            self.add(f, f"{key}.{i}" if i else key, step)
            if chain is None:
                self.found.chains[-1].tags = {int(body.Tag)}

    # -- bodies ------------------------------------------------------------------------

    def sole(self, f) -> Chain | None:
        """The one body the feature's parents leave."""
        chains = {id(c): c for p in f.GetParents() if (c := self.chain.get(int(p.Tag)))}
        return next(iter(chains.values())) if len(chains) == 1 else None

    def host(self, f, targets=()) -> Chain:
        for body in [*targets, *solids_of(f)]:
            for c in self.found.chains:
                if int(body.Tag) in c.tags:
                    return c
        found = self.sole(f)
        if found is None and len(self.found.chains) == 1:
            found = self.found.chains[0]
        if found is None:
            raise NoReader("the body it changes is not clear")
        return found

    def combine(self, f, b) -> tuple[Any, Chain | None]:
        """``(combine, chain)`` of a feature builder's Boolean."""
        types = self.tx.nx.GeometricUtilities.BooleanOperation.BooleanType
        name = enum_name(b.BooleanOperation.Type, types,
                         ["Create", "Unite", "Subtract", "Intersect"], "other")  # fmt: skip
        if name == "Create":
            if len(solids_of(f)) > 1:
                raise NoReader("it makes several bodies")
            return None, None
        if name == "other":
            raise NoReader("its Boolean option")
        targets: list = []
        with contextlib.suppress(Exception):
            targets = list(b.BooleanOperation.GetTargetBodies() or [])
        if len(targets) > 1:
            raise NoReader("it changes several bodies")
        chain = self.host(f, targets)
        return (name.lower(), chain.key), chain

    # -- sketches ----------------------------------------------------------------------

    def sketch(self, f, key: str) -> None:
        sk = getattr(f, "Sketch", None)
        if sk is None:
            sk = next((s for s in self.tx.part.Sketches
                       if int(getattr(getattr(s, "Feature", None), "Tag", 0)) == int(f.Tag)), None)  # fmt: skip
        if sk is None:
            self.note(f, "its sketch is not in the work part", "left_out")
            return
        frame = ksketch.frame(sk)
        made, unread, dropped = SketchReader(self.tx, sk, frame, self.told).run()
        label = str(getattr(sk, "Name", "") or "") or label_of(f)
        if dropped:
            self.found.dropped.append(f"{label}: {', '.join(sorted(set(dropped)))}"[:300])
        if unread:
            self.note(f, f"{unread} curve(s) FreeCAD's sketcher gets no form of here (splines, "
                         "arcs of ellipses)", "partly")  # fmt: skip
        self.at[int(f.Tag)] = key
        self.found.native[key] = f
        self.found.steps.append({
            "op": "sketch", "key": key, "label": label, "made": made, "unread": unread,
            "frame": {"origin": frame["origin"], "x": frame["x_axis"], "y": frame["y_axis"],
                      "normal": frame["normal"]},
        })  # fmt: skip

    def sketches(self, f) -> list[dict]:
        """The steps of the sketches the feature uses."""
        parents = [p for p in f.GetParents() if kind_of(p) == "sketch"]
        if any(int(p.Tag) not in self.at for p in parents):
            raise NoReader("a sketch of it is not in the work part")
        keys = list(dict.fromkeys(self.at[int(p.Tag)] for p in parents))
        steps = [next(s for s in self.found.steps if s["key"] == key) for key in keys]
        if any(s["unread"] for s in steps):
            raise NoReader("its sketch has a spline or an arc of an ellipse")
        return steps

    def profile(self, f) -> str:
        """The key of the one sketch the feature sweeps."""
        steps = self.sketches(f)
        if len(steps) != 1:
            raise NoReader("its profile is not one sketch")
        return steps[0]["key"]

    # -- features ----------------------------------------------------------------------

    def _edit(self, factory: str, f):
        return builders.build(self.tx, getattr(self.tx.part.Features, factory), f)

    def limits(self, b) -> tuple[float | None, float | None]:
        types = self.tx.nx.GeometricUtilities.Extend.ExtendType
        names = ["Value", "Symmetric", "ThroughAll"]
        kinds = [enum_name(e.TrimType, types, names, "other")
                 for e in (b.Limits.StartExtend, b.Limits.EndExtend)]  # fmt: skip
        if "other" in kinds:
            raise NoReader("a limit up to a face or body")
        end = None if kinds[1] == "ThroughAll" else _value(b.Limits.EndExtend.Value)
        if "Symmetric" in kinds:
            if end is None:
                raise NoReader("its limits")
            return -end, end
        start = None if kinds[0] == "ThroughAll" else _value(b.Limits.StartExtend.Value)
        if start is not None and end is not None and start > end:
            start, end = end, start
        return start, end

    def plain(self, b) -> float:
        """The draft angle (0: none); offsets and drafts of another kind are refused."""
        gu = self.tx.nx.GeometricUtilities
        offsets = getattr(gu, "Type", None) or getattr(
            getattr(gu, "FeatureOffset", None), "Type", None
        )
        drafts = getattr(getattr(gu, "SimpleDraft", None), "SimpleDraftType", None)
        if b.has("Offset") and offsets is not None and enum_name(
                b.Offset.Option, offsets, ["NoOffset"], "other") != "NoOffset":  # fmt: skip
            raise NoReader("an offset")
        if not b.has("Draft") or drafts is None:
            return 0.0
        kind = enum_name(b.Draft.DraftOption, drafts, ["NoDraft", "SimpleFromProfile"], "other")
        if kind == "other":
            raise NoReader("a draft that does not start at its sketch")
        return _value(b.Draft.FrontDraftAngle) if kind == "SimpleFromProfile" else 0.0

    def _extrude(self, f) -> dict:
        if not solids_of(f) and not f.GetParents():
            raise NoReader("it has no solid body")
        sketch = self.profile(f)
        with self._edit("CreateExtrudeBuilder", f) as b:
            draft = self.plain(b)
            start, end = self.limits(b)
            combine, chain = self.combine(f, b)
            direction = _vector(b.Direction.Vector)
        return {"op": "extrude", "sketch": sketch, "direction": direction, "start": start,
                "end": end, "combine": combine, "chain": chain, "draft": draft}  # fmt: skip

    def _revolve(self, f) -> dict:
        sketch = self.profile(f)
        with self._edit("CreateRevolveBuilder", f) as b:
            if self.plain(b):
                raise NoReader("a draft")
            start, end = self.limits(b)
            if start is None or end is None:
                raise NoReader("its limits")
            combine, chain = self.combine(f, b)
            origin, direction = _line(b.Axis)
        return {"op": "revolve", "sketch": sketch, "origin": origin, "direction": direction,
                "start": start, "end": end, "combine": combine, "chain": chain}  # fmt: skip

    def _loft(self, f) -> dict:
        steps = self.sketches(f)
        with self._edit("CreateThroughCurvesBuilder", f) as b:
            count = None
            with contextlib.suppress(Exception):
                count = len(b.SectionsList.GetContents())
        if len(steps) < 2 or count not in (None, len(steps)):
            raise NoReader("its sections are not all sketches")
        if len(solids_of(f)) != 1:
            raise NoReader("it leaves no body of its own")
        if len(steps) > 2:  # NX does not say which parent is which section
            n = steps[0]["frame"]["normal"]
            if any(geom.norm(geom.cross(n, s["frame"]["normal"])) > 1e-6 for s in steps):
                raise NoReader("the order of its sections is not clear")
            steps = sorted(steps, key=lambda s: geom.dot(s["frame"]["origin"], n))
        return {"op": "loft", "sketches": [s["key"] for s in steps], "combine": None,
                "chain": None}  # fmt: skip

    def _sweep(self, f) -> dict:
        steps = self.sketches(f)
        with self._edit("CreateSweepAlongGuideBuilder", f) as b:
            if abs(_value(b.FirstOffset)) > 1e-9 or abs(_value(b.SecondOffset)) > 1e-9:
                raise NoReader("an offset")
            combine, chain = self.combine(f, b)
        closed = [s for s in steps if freecad_form.one_loop(_drawn(s))]
        guides = [s for s in steps if s not in closed]
        if len(steps) != 2 or len(closed) != 1:
            raise NoReader("its section and its path are not one sketch each")
        return {"op": "sweep", "sketch": closed[0]["key"], "guide": guides[0]["key"],
                "combine": combine, "chain": chain}  # fmt: skip

    def _shell(self, f) -> dict:
        with self._edit("CreateShellBuilder", f) as b:
            size, outward = _value(b.DefaultThickness), not b.DefaultThicknessFlip
            zones = b.FaceThicknesses.Length if b.has("FaceThicknesses") else 0
        if zones:
            raise NoReader("a shell with several thicknesses")
        chain = self.host(f)
        return {"op": "shell", "body": chain.key, "size": size, "outward": outward,
                "faces": None, "chain": chain}  # fmt: skip

    def _draft(self, f) -> dict:
        with self._edit("CreateDraftBuilder", f) as b:
            if b.TypeOfDraft != b.Type.Face or b.FaceSetAngleExpressionList.Length != 1:
                raise NoReader("a draft of another kind or with several angles")
            direction = _vector(b.Direction.Vector)
        angle = _value(expr.alias(f, "angle"))
        if not 0 < abs(angle) < 45:
            raise NoReader("its angle")
        chain = self.host(f)
        return {"op": "draft", "body": chain.key, "direction": direction, "angle": angle,
                "faces": None, "neutral": None, "chain": chain}  # fmt: skip

    def _hole(self, f) -> dict:
        got = hole(self.tx, f)
        drills = [_vector(d) for d in f.GetDirections()]
        spots = [geom.xyz(p) for p in f.GetOrigins()]
        if not spots or any(geom.dist(d, drills[0]) > 1e-6 for d in drills):
            raise NoReader("holes in several directions")
        n = geom.scale(drills[0], -1.0)
        if any(abs(geom.dot(geom.sub(p, spots[0]), n)) > 1e-6 for p in spots):
            raise NoReader("holes that start at several heights")
        chain = self.host(f)
        if got.pop("thread", None):
            self.note(f, "the hole is there at its tap drill size, its thread is not",
                      "without_thread")  # fmt: skip
        return {"op": "hole", "positions": spots, "normal": n, "body": chain.key, "chain": chain,
                **got}  # fmt: skip

    def _boolean(self, f) -> dict:
        kinds = ["Unite", "Subtract", "Intersect"]
        with self._edit("CreateBooleanBuilder", f) as b:
            name = enum_name(b.Operation, self.tx.nx.Features.FeatureBooleanType, kinds, "other")
            target, tools = b.Target, list(b.Tools.GetArray())
        if name == "other":
            raise NoReader("its Boolean option")
        chains = {id(c): c for p in f.GetParents() if (c := self.chain.get(int(p.Tag)))}
        by_tag = [next((c for c in self.found.chains if int(x.Tag) in c.tags), None)
                  for x in (target, *tools)]  # fmt: skip
        if by_tag[0] is None:
            by_tag[0] = self.host(f)
        rest = [c for c in chains.values() if c not in by_tag]
        found = [c or (rest.pop() if len(rest) == 1 else None) for c in by_tag]
        if None in found or len({id(c) for c in found}) != len(found):
            raise NoReader("the bodies it joins are not clear")
        first, others = found[0], [c for c in found[1:] if c]
        assert first is not None
        for c in others:  # used up: whatever holds their tags now is the target
            self.found.chains.remove(c)
            for tag, held in list(self.chain.items()):
                if held is c:
                    self.chain[tag] = first
        return {"op": "boolean", "operation": name.lower(), "target": first.key,
                "tools": [c.key for c in others], "chain": first}  # fmt: skip

    def _blend(self, f) -> dict:
        with self._edit("CreateEdgeBlendBuilder", f) as b:
            sizes = [_value(b.GetChainset(i)[1]) for i in range(int(b.GetNumberOfValidChainsets()))]
        if not sizes or max(sizes) - min(sizes) > 1e-9:
            raise NoReader("a blend with several radii")
        chain = self.host(f)
        return {"op": "blend", "body": chain.key, "size": sizes[0], "points": [], "chain": chain}

    def _chamfer(self, f) -> dict:
        kinds = self.tx.nx.Features.ChamferBuilder.ChamferOption
        with self._edit("CreateChamferBuilder", f) as b:
            option = enum_name(b.Option, kinds, ["SymmetricOffsets"], "other")
            size = _value(b.FirstOffsetExp)
        if option == "other":
            raise NoReader("a chamfer with two sizes: FreeCAD may swap its sides")
        chain = self.host(f)
        return {"op": "chamfer", "body": chain.key, "size": size, "points": [], "chain": chain}

    def seeds(self, b, f) -> tuple[list[str], Chain]:
        keys, chain = [], self.host(f)
        for seed in b.FeatureList.GetArray():
            key = self.at.get(int(seed.Tag))
            step = next((s for s in self.found.steps if s["key"] == key), None)
            if step is None or step["op"] not in ("extrude", "revolve", "hole"):
                raise NoReader("it repeats a feature that is not a sketched one or a hole")
            if step["op"] != "hole" and step["combine"] is None:
                raise NoReader("it repeats a feature with a body of its own")
            keys.append(step["key"])
        return keys, chain

    def _pattern(self, f) -> dict:
        g = self.tx.nx.GeometricUtilities
        with self._edit("CreatePatternFeatureBuilder", f) as b:
            keys, chain = self.seeds(b, f)
            service = b.PatternService
            layout = enum_name(service.PatternType, g.PatternDefinition.PatternEnum,
                               ["Linear", "Circular"], "other")  # fmt: skip
            if layout == "other":
                raise NoReader("its pattern layout")
            d = service.RectangularDefinition if layout == "Linear" else service.CircularDefinition
            types = g.PatternSpacing.SpacingType

            def pitch(spacing, name) -> float:
                if enum_name(spacing.SpaceType, types, ["Offset"], "other") == "other":
                    raise NoReader("its pattern spacing")
                return _value(getattr(spacing, name))

            if layout == "Circular":
                if _value(d.RadialSpacing.NCopies) > 1:
                    raise NoReader("a circular pattern with several rings")
                origin, direction = _line(d.RotationAxis)
                p: dict = {"axis": {"origin": origin, "direction": direction},
                           "count": _count(d.AngularSpacing.NCopies),
                           "angle": pitch(d.AngularSpacing, "PitchAngle")}  # fmt: skip
            else:
                if getattr(d, "XSymmetryToggle", False) is True:
                    raise NoReader("a symmetric pattern")
                p = {"direction": _vector(d.XDirection.Vector),
                     "count": _count(d.XSpacing.NCopies),
                     "spacing": pitch(d.XSpacing, "PitchDistance")}  # fmt: skip
                if d.UseYDirectionToggle is True and round(_value(d.YSpacing.NCopies)) > 1:
                    p.update(direction2=_vector(d.YDirection.Vector),
                             count2=_count(d.YSpacing.NCopies),
                             spacing2=pitch(d.YSpacing, "PitchDistance"))  # fmt: skip
        if p["count"] * p.get("count2", 1) < 2:
            raise NoReader("a pattern of one")
        return {"op": "pattern", "layout": layout.lower(), "features": keys, "body": chain.key,
                "parameters": p, "chain": chain}  # fmt: skip

    def _mirror(self, f) -> dict:
        with self._edit("CreateMirrorBuilder", f) as b:
            keys, chain = self.seeds(b, f)
            plane = b.PatternService.MirrorDefinition.ExistingPlane.Value
            if plane is None or not hasattr(plane, "Normal"):
                raise NoReader("a mirror plane of its own")
            origin, normal = geom.xyz(plane.Origin), _vector(plane.Normal)
        return {"op": "mirror", "features": keys, "body": chain.key, "origin": origin,
                "normal": normal, "chain": chain}  # fmt: skip


def _drawn(step: dict) -> list[dict]:
    """The profile curves of a sketch step."""
    made = step["made"]
    return [c for i, c in enumerate(made["geometry"]) if i not in made["construction"]]


def _line(axis) -> tuple[list[float], list[float]]:
    return geom.xyz(axis.Point.Coordinates), _vector(axis.DirectionVector)


def hole(tx, f) -> dict:
    """The numbers of a Hole feature, from its edit builder."""
    kinds = tx.nx.Features.HolePackageBuilder
    with builders.build(tx, tx.part.Features.CreateHolePackageBuilder, f) as b:
        limit = enum_name(b.HoleDepthLimitOption, kinds.HoleDepthLimitOptions,
                          ["Value", "ThroughBody"], "other")  # fmt: skip
        if limit == "other":
            raise NoReader("a hole up to a face or the next wall")
        blind = limit == "Value"
        kind = enum_name(b.Type, kinds.Types, ["GeneralHole", "ThreadedHole"], "other")
        if kind == "ThreadedHole":
            return {"form": "simple", "diameter": _value(b.TapDrillDiameter), "thread": True,
                    "depth": _value(b.ThreadedHoleDepth) if blind else None,
                    "tip_angle": _value(b.ThreadedTipAngle)}  # fmt: skip
        form = enum_name(b.GeneralHoleForm, kinds.HoleForms,
                         ["Simple", "Counterbored", "Countersink"], "other")  # fmt: skip
        if kind == "other" or form == "other":
            raise NoReader("this kind of hole")
        if blind and enum_name(b.DepthOption, kinds.HoleDepthOptions,
                               ["ToCylinderBottom"], "other") == "other":  # fmt: skip
            raise NoReader("a hole depth counted to its tip")
        stem = {"Simple": "GeneralSimple", "Counterbored": "GeneralCounterbore",
                "Countersink": "GeneralCountersink"}[form]  # fmt: skip
        out: dict = {"form": "simple", "diameter": _value(getattr(b, stem + "HoleDiameter")),
                     "depth": _value(getattr(b, stem + "HoleDepth")) if blind else None,
                     "tip_angle": _value(b.GeneralTipAngle)}  # fmt: skip
        if form == "Counterbored":
            out.update(form="counterbore",
                       counterbore={"diameter": _value(b.GeneralCounterboreDiameter),
                                    "depth": _value(b.GeneralCounterboreDepth)})  # fmt: skip
        if form == "Countersink":
            out.update(form="countersink",
                       countersink={"diameter": _value(b.GeneralCountersinkDiameter),
                                    "angle": _value(b.GeneralCountersinkAngle)})  # fmt: skip
        if blind and not out["tip_angle"]:
            raise NoReader("a hole with a flat bottom")
        return out


# ---------------------------------------------------------------------------
# Sketch contents

# NX constraint types with a FreeCAD form, by what they hold on to.
ON_CURVES = {"horizontal": 1, "vertical": 1, "parallel": 2, "perpendicular": 2, "collinear": 2,
             "equal_length": 2, "equal_radius": 2, "tangent": 2, "concentric": 2}  # fmt: skip
SIZES = {"horizontal_dim": "horizontal", "vertical_dim": "vertical", "radius_dim": "radius",
         "diameter_dim": "diameter"}  # fmt: skip
ANGLES = ("angular_dim", "minor_angular_dim", "major_angular_dim")


class _Skip(Exception):
    """A constraint without a form here."""


class SketchReader:
    """The curves, constraints and driving dimensions of a sketch as the items of
    ``freecad_constraints.back``."""

    def __init__(self, tx, sk, frame, told=frozenset()) -> None:
        self.tx, self.sk, self.frame = tx, sk, frame
        self.told = told  # expressions whose name matters
        self.curves: list[dict] = []
        self.construction: list[int] = []
        self.index: dict[int, int] = {}
        self.swapped: set[int] = set()

    def run(self) -> tuple[dict, int, list[str]]:
        """``(made, profile curves not read, kinds of constraints not carried over)``."""
        unread = 0
        for c in ksketch.geometry(self.sk):
            kind = ksketch.curve_kind(self.tx, c)
            if kind not in ("line", "arc", "circle", "ellipse"):
                unread += bool(kind != "other" and not getattr(c, "IsReference", False))
                continue
            row = ksketch.read(self.tx, self.frame, c)
            if kind == "ellipse" and not row.get("closed"):
                unread += not row["construction"]
                continue
            self.index[int(c.Tag)] = len(self.curves)
            if kind == "arc" and self._clockwise(row):
                self.swapped.add(len(self.curves))
            if row["construction"]:
                self.construction.append(len(self.curves))
            self.curves.append(row)
        rules: list[dict] = []
        sizes: list[dict] = []
        dropped: list[str] = []
        for c in ksketch.constraints(self.tx, self.sk):
            if not ksketch.driving(self.tx, c):
                continue
            kind = ksketch.constraint_type(self.tx, c)
            try:
                item = self.item(kind, c)
            except _Skip:
                dropped.append(kind.replace("_", " "))
                continue
            (sizes if "kind" in item else rules).append(item)
        made = freecad_constraints.back(self.curves, rules, sizes, self.construction, infer=True)
        return made, unread, dropped + made["dropped"]

    @staticmethod
    def _clockwise(row: dict) -> bool:
        """NX runs the arc against the sketch: its start is the counterclockwise end."""
        a = point_of(row, "start")
        return geom.dist(a, row["start"]) > geom.dist(a, row["end"])

    def one(self, obj) -> int:
        found = self.index.get(int(getattr(obj, "Tag", 0)))
        if found is not None:
            return found
        direction = getattr(obj, "Direction", None)  # a datum axis along a sketch axis
        origin = getattr(obj, "Origin", None)
        if direction is not None and origin is not None and hasattr(direction, "X"):
            d, f = _vector(direction), self.frame
            away = geom.sub(geom.xyz(origin), f["origin"])
            if geom.norm(geom.cross(away, d)) < 1e-6:
                for n, axis in ((H_AXIS, "x_axis"), (V_AXIS, "y_axis")):
                    if geom.norm(geom.cross(d, f[axis])) < 1e-9:
                        return n
        raise _Skip

    def point(self, obj, name: str) -> dict:
        if int(getattr(obj, "Tag", 0)) not in self.index:
            where = getattr(obj, "Coordinates", None)
            if where is not None and geom.dist(geom.xyz(where), self.frame["origin"]) < 1e-6:
                return {"curve": H_AXIS, "point": "start"}  # the origin
            raise _Skip
        k = self.one(obj)
        kind = self.curves[k]["type"]
        if name == "curve" and kind != "line":
            name = "center"
        allowed = {"line": ("start", "end"), "arc": ("start", "end", "center")}
        if name not in allowed.get(kind, ("center",)):
            raise _Skip
        if k in self.swapped and name != "center":
            name = "end" if name == "start" else "start"
        return {"curve": k, "point": name}

    def line(self, obj) -> int:
        k = self.one(obj)
        if k >= 0 and self.curves[k]["type"] != "line":
            raise _Skip
        return k

    def item(self, kind: str, c) -> dict:
        uses = ksketch.constraint_uses(self.tx, c) or []
        objs = [o for o, _ in uses]
        if kind in ON_CURVES:
            if len(objs) != ON_CURVES[kind]:
                raise _Skip
            return {"type": kind, "curves": [self.one(o) for o in objs]}
        if kind == "fixed" and len(uses) == 1:
            if uses[0][1] == "curve":
                return {"type": kind, "curves": [self.one(objs[0])]}
            return {"type": kind, "points": [self.point(*uses[0])]}
        if len(uses) == 2 and kind == "coincident":
            return {"type": kind, "points": [self.point(*u) for u in uses]}
        if len(uses) == 2 and kind in ("point_on_curve", "midpoint"):
            wholes = [i for i, (_, p) in enumerate(uses) if p == "curve"]
            if len(wholes) != 1:
                raise _Skip
            host = wholes[0]
            return {"type": kind, "curves": [self.one(objs[host])],
                    "points": [self.point(*uses[1 - host])]}  # fmt: skip
        return self.size(kind, c, uses)

    def size(self, kind: str, c, uses) -> dict:
        exp = getattr(c, "AssociatedExpression", None)
        name = str(getattr(exp, "Name", "") or "")
        item: dict[str, Any] = {
            "name": "" if MARKED.match(name) and name not in self.told else name
        }
        if kind in ("radius_dim", "diameter_dim") and uses:
            return {**item, "kind": SIZES[kind], "first": self.one(uses[0][0])}
        if kind in ANGLES and len(uses) >= 2:
            return {**item, "kind": "angle", "first": self.line(uses[0][0]),
                    "second": self.line(uses[1][0])}  # fmt: skip
        if kind in ("horizontal_dim", "vertical_dim", "parallel_dim"):
            if len(uses) == 1 and uses[0][1] == "curve":
                plain = "length" if kind == "parallel_dim" else SIZES[kind]
                return {**item, "kind": plain, "first": self.line(uses[0][0])}
            if len(uses) == 2:
                first, second = (self.point(*u) for u in uses)
                return {**item, "kind": SIZES.get(kind, "distance"), "first": first,
                        "second": second}  # fmt: skip
        if kind == "perpendicular_dim" and len(uses) == 2:
            flat = [i for i, (o, p) in enumerate(uses) if p == "curve" and self._is_line(o)]
            if len(flat) == 2:
                return {**item, "kind": "parallel_distance", "first": self.line(uses[0][0]),
                        "second": self.line(uses[1][0])}  # fmt: skip
            if len(flat) == 1:
                return {**item, "kind": "perpendicular_distance",
                        "first": self.line(uses[flat[0]][0]),
                        "second": self.point(*uses[1 - flat[0]])}  # fmt: skip
        raise _Skip

    def _is_line(self, obj) -> bool:
        with contextlib.suppress(_Skip):
            self.line(obj)
            return True
        return False


# ---------------------------------------------------------------------------
# States of the part along its timeline


def edge_middles(tx) -> list[list[float]]:
    """The middle of every edge of the part's solid bodies, as they are now."""
    out = []
    for body in tx.part.Bodies:
        if getattr(body, "IsSolidBody", True):
            for edge in body.GetEdges():
                with curve.evaluator(tx, edge) as e:
                    out.append(e.at(0.5)[0])
    return out


def off_the_bodies(tx, points) -> list[list[float]]:
    """The points no longer on the boundary of a solid body: edges a blend took away."""
    ask = tx.uf.Modeling.AskPointContainment
    tags = [b.Tag for b in tx.part.Bodies if getattr(b, "IsSolidBody", True)]
    return [p for p in points if not any(int(ask(list(p), t)) == 3 for t in tags)]


def flat_faces(tx) -> list[dict]:
    """The flat faces of the solid bodies as they are now: ``normal``, a point inside
    (``middle``), ``points`` on the outline and the middle of each ``edges`` by its tag."""
    out = []
    for body in tx.part.Bodies:
        if not getattr(body, "IsSolidBody", True):
            continue
        for face in body.GetFaces():
            frame = readback.face_frame(tx, face)
            if frame is None or frame["type"] != readback.PLANE:
                continue
            points, edges = [], {}
            for edge in face.GetEdges():
                with curve.evaluator(tx, edge) as e:
                    points += [e.at(k)[0] for k in (0.25, 0.75)]
                    edges[int(edge.Tag)] = e.at(0.5)[0]
            out.append({"normal": frame["dir"], "middle": kfacts.face_point(tx, face),
                        "points": points[:: max(1, len(points) // 12)], "edges": edges})  # fmt: skip
    return out


def opened(tx, before: list[dict]) -> list[dict]:
    """The faces a shell took away: their middle is no longer on a body."""
    return [_face(f) for f in before if off_the_bodies(tx, [f["middle"]])]


def tilted(tx, before: list[dict], direction) -> tuple[list[dict], dict | None]:
    """``(walls, neutral)`` of a draft: the walls along the pull ``direction`` that moved,
    and the face across it whose edges with them stayed where they were."""
    walls = [f for f in before if abs(geom.dot(f["normal"], direction)) < 0.7
             and off_the_bodies(tx, [f["middle"]])]  # fmt: skip
    for f in before:
        if geom.norm(geom.cross(f["normal"], direction)) > 1e-6:
            continue
        shared = [p for tag, p in f["edges"].items() if any(tag in w["edges"] for w in walls)]
        if shared and not off_the_bodies(tx, shared):
            return [_face(w) for w in walls], _face(f)
    return [_face(w) for w in walls], None


def _face(f: dict) -> dict:
    return {"normal": f["normal"], "points": f["points"]}


def facts(tx, body) -> dict:
    """What a body is recognised by: its volume and centre of mass."""
    got = measure.mass(tx, [body])
    return {"volume": got["volume"], "center": got["centroid"]}
