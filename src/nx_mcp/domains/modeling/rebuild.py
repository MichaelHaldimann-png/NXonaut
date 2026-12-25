"""``nx_create_features_from_body``: reverse engineering of imported solids into native
features, in one call.

A STEP or Parasolid import is a dumb body: no sketches, no features, nothing to edit. This
tool reads each body's faces (``kit.recognize``), recognises a turned part (one half-profile
about one axis) or a prismatic part (one profile along one direction) and rebuilds it beside
the original under the call's one undo mark: a fully constrained sketch, one revolve or
extrude, one subtracting extrude per pocket floor or ceiling level and per cross hole, one subtracting
revolve per stepped hole (drill point, countersink, counterbore), then the chamfers and fillets (``blends`` ``add``: the sharp edges at the corners the original
rounded get ``nx_create_blend``, one call per radius). The rebuilt volume is compared with
the original's.

Speed (the goal: an imported part to a finished native part in about 20 seconds): with
``path`` the STEP file is read in Python (``kit.step_faces``) and NX only builds the
features: no import, whose outside translator alone takes 15 to 20 s. The rebuild is then
checked against the file's surfaces (``matches``: the same planes, axes and radii) instead of
a volume. Without ``path`` the agent imports first (``nx_import_model``) and passes the
import's ``bodies`` (or none: every imported body of the work part). Bodies the planner does not rebuild are listed
in ``skipped`` with the reason and faces instead of failing the call, so a mixed import
still gets its turned and prismatic parts in one go.

Without ``bodies`` the call takes the work part's solid bodies without a modelling history:
bodies whose features are all ``UNPARAMETERIZED_FEATURE`` (NX's BREP feature of imports and
of simplified bodies) or that have no feature. The original bodies are left as they are.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Items, Name, PathTo
from nx_mcp.domains.modeling import common
from nx_mcp.kit import facts, geom, measure, recognize, result, step_faces
from nx_mcp.kit import units as kit_units

# Relative volume difference above which the rebuild is reported as not matching.
MATCH_REL = 1e-3
DUMB_FEATURES = ("UNPARAMETERIZED_FEATURE", "BREP")  # FeatureType of an import is BREP
MAX_BODIES = 50


class Blend(TypedDict):
    radius: float
    corner: Annotated[list[float], Doc("The sharp corner the fillet rounds (part coordinates)")]


class Chamfer(TypedDict):
    corner: Annotated[list[float], Doc("A point on the sharp edge (part coordinates)")]
    offset: float
    offset2: float


class Rebuilt(TypedDict, total=False):
    original: result.Row
    kind: Literal["turned", "prismatic"]
    steps: Annotated[list[dict], Doc("The nx_run_batch steps (build false)")]
    sketch: result.Row
    feature: Annotated[result.Row, Doc("The base revolve or extrude")]
    cuts: Annotated[int, Doc("Cut features after it: pockets, steps, cross holes")]
    bodies: list[result.Row]
    volume_original: float | None
    volume_rebuilt: float
    deviation: Annotated[float | None, Doc("Relative volume difference")]
    matches: Annotated[bool | None, Doc("Volume within 0.1 %, or same surfaces")]
    surfaces_off: Annotated[list[str], Doc("Surfaces only one side has (no match)")]
    blends: Annotated[list[Blend], Doc("Fillets: added (blends add) or to add yourself")]
    blended: Annotated[int, Doc("Fillet edges blended")]
    chamfers: Annotated[list[Chamfer], Doc("Chamfers rebuilt on sharp edges")]
    chamfered: Annotated[int, Doc("Edges chamfered")]


class Skipped(TypedDict):
    original: result.Row
    reason: str
    faces: Annotated[list[result.Row], Doc("Faces that do not fit (at most 20)")]


class RebuildData(TypedDict):
    results: list[Rebuilt]
    skipped: Annotated[list[Skipped], Doc("Bodies not rebuilt, with the reason")]


def _summary(a, say) -> str:
    many = a.get("bodies")
    what = f"{len(many)} bodies" if many else (say("body") if a.get("body") else "imported bodies")
    if a.get("path"):
        what = f"the solids of {a['path']}"
    return f"Rebuild {what} as native features"


def _dumb(body) -> bool:
    """No modelling history: only BREP (import) features, or none."""
    try:
        features = list(body.GetFeatures() or [])
    except Exception:  # noqa: BLE001 - a body NX cannot list features of
        return False
    return all(str(getattr(f, "FeatureType", "")) in DUMB_FEATURES for f in features)


def _targets(tx, body, bodies) -> list:
    if body is not None and bodies is not None:
        fail("NX_INVALID_ARGUMENT", "Give body or bodies, not both", field="/bodies")
    if body is not None:
        return [common.solid(tx, body)]
    if bodies is not None:
        return [common.solid(tx, ref, f"/bodies/{i}") for i, ref in enumerate(bodies)]
    found = [b for b in tx.part.Bodies if getattr(b, "IsSolidBody", True) and _dumb(b)]
    if not found:
        fail(
            "NX_NOT_FOUND",
            "The work part has no imported solid body (no body without a modelling history)",
            field="/bodies",
            hint="Import the file with nx_import_model, or pass bodies",
        )
    if len(found) > MAX_BODIES:
        fail("NX_INVALID_ARGUMENT", f"{len(found)} imported bodies: pass at most "
             f"{MAX_BODIES} in bodies", field="/bodies")  # fmt: skip
    return found


def _near(tx, edge, corner, tol, along=None, around=None) -> bool:
    """``edge`` passes through ``corner`` (a line through it, or a circle through it); with
    ``along`` only a line parallel to it, with ``around`` only a circle about that axis."""
    try:
        e = facts.edge(tx, edge)
    except Exception:  # noqa: BLE001 - an edge the evaluator cannot read
        return False
    if e["kind"] == "line":
        if around is not None:
            return False
        a, b = e["start"], e["end"]
        d = geom.sub(b, a)
        length = geom.norm(d)
        if length <= tol:
            return False
        if along is not None and geom.norm(geom.cross(d, along)) > 1e-6 * length * geom.norm(along):
            return False
        v = geom.sub(corner, a)
        return geom.norm(geom.cross(v, d)) / length <= tol
    if e["kind"] == "arc" and e.get("normal") is not None:
        if along is not None:
            return False
        if around is not None:
            ax = geom.unit(around["direction"])
            off = geom.sub(e["center"], around["origin"])
            if (geom.norm(geom.cross(e["normal"], ax)) > 1e-6
                    or geom.norm(geom.cross(off, ax)) > tol):  # fmt: skip
                return False
        v = geom.sub(corner, e["center"])
        h = geom.dot(v, e["normal"])
        radial = geom.norm(geom.sub(v, geom.scale(e["normal"], h)))
        return math.hypot(h, radial - e["radius"]) <= tol
    return False


def _add_blends(tx, made_ref, blends, tol) -> tuple[int, dict | None]:
    """Blend the sharp edges at each fillet corner, one nx_create_blend per radius; returns
    the edges blended and the last blend's result (or None)."""
    by_radius: dict[tuple, list] = {}
    for b in blends:  # edges along the extrusion (order 0) before the end faces' (1)
        by_radius.setdefault((-b.get("order", 0), round(b["radius"], 6)), []).append(b)
    count, last = 0, None
    for (_order, radius), group in sorted(by_radius.items(), reverse=True):
        body = tx.resolve(made_ref, "body")  # edge refs expire after each feature
        edges = [e for e in body.GetEdges()
                 if any(_near(tx, e, b["corner"], tol, b.get("along"), b.get("around"))
                        for b in group)]  # fmt: skip
        if not edges:
            continue
        refs = [tx.ref(e, kind="edge")["id"] for e in edges]
        last = tx.run("nx_create_blend", {"edges": refs, "radius": radius}, mode="batch")
        count += len(refs)
    return count, last


def _add_chamfers(tx, made_ref, chamfers, tol) -> tuple[int, dict | None]:
    """Chamfer the sharp edges through each chamfer's corner, one nx_create_chamfer per
    pair of offsets; returns the edges chamfered and the last chamfer's result (or None)."""
    by_size: dict[tuple, list] = {}
    for c in chamfers:
        key = (round(c["offset"], 6), round(c["offset2"], 6))
        by_size.setdefault(key, []).append(c)
    count, last = 0, None
    for (offset, offset2), group in sorted(by_size.items(), reverse=True):
        body = tx.resolve(made_ref, "body")
        edges = [e for e in body.GetEdges()
                 if any(_near(tx, e, c["corner"], tol, c.get("along")) for c in group)]  # fmt: skip
        if not edges:
            continue
        args: dict = {"edges": [tx.ref(e, kind="edge")["id"] for e in edges], "offset": offset}
        if abs(offset - offset2) > tol:
            args["offset2"] = offset2
        last = tx.run("nx_create_chamfer", args, mode="batch")
        count += len(edges)
    return count, last


def _surface_text(x: tuple) -> str:
    """``"cylinder 0,0,1 5,5,0 r5"``: a surface of step_faces.surfaces, short."""
    name = recognize.TYPE_NAMES.get(x[0], "blend" if x[0] == step_faces.BLEND else str(x[0]))
    return " ".join([name, *(f"{round(v, 4):g}" for v in x[1:] if math.isfinite(v))])


def _original(tx, solid, source) -> result.Row:
    if solid is not None:
        return tx.ref(solid, kind="body")
    return {"kind": "file_solid", "name": source["name"]}


def _file_solids(tx, path) -> list[dict]:
    """The solids of the STEP file ``path``, in the work part's units."""
    try:
        return step_faces.read(Path(path).read_bytes(), kit_units.part_units(tx))
    except ValueError as error:
        fail("NX_INVALID_ARGUMENT", f"The STEP file cannot be rebuilt directly: {error}",
             field="/path", hint="Import it with nx_import_model and pass its bodies")  # fmt: skip
    raise AssertionError  # fail raises


def _rebuild(tx, solid, shape, name, blends_mode, source=None) -> Rebuilt:
    """Build one plan; ``solid`` is the NX original, or None with ``source`` (the file
    solid's ``{"name", "faces"}``), which the rebuild's surfaces are checked against."""
    steps = recognize.plan(shape, name)
    blends = [Blend(radius=b["radius"], corner=b["corner"]) for b in shape["blends"]]
    before = measure.volume(tx, solid) if solid is not None else None
    first = len(tx.children)
    for step in steps:  # "$0" in a step names this body's first step
        tx.run(step["tool"], step["arguments"], mode="batch", prior=tx.children[first:])
    mine = tx.children[first:]
    features = [c for c in mine if c["tool"] in ("nx_create_revolve", "nx_create_extrude")]
    sketch = next(c for c in mine if c["tool"] == "nx_create_sketch")["data"]  # after a datum
    base, made = features[0]["data"], features[-1]["data"]
    rows = made.get("bodies") or base.get("bodies") or []
    blended, after = 0, float(made.get("volume") or 0.0)
    chamfers = shape.get("chamfers") or []
    chamfered = 0
    if chamfers and blends_mode == "add" and rows:
        chamfered, last = _add_chamfers(tx, rows[0]["id"], chamfers, shape["tol"] * 100)
        if last is not None:
            after = float(last["data"].get("volume") or after)
    if blends and blends_mode == "add" and rows:
        blended, last = _add_blends(tx, rows[0]["id"], shape["blends"], shape["tol"] * 100)
        if last is not None:
            after = float(last["data"].get("volume") or after)
    deviation: float | None = None
    off: list[tuple] = []
    if before is not None:
        deviation = abs(after - before) / before if before else 0.0
        matches: bool | None = deviation <= MATCH_REL
    elif rows and (blends_mode == "add" or not (blends or chamfers)):
        made_faces = recognize.read_faces(tx, tx.resolve(rows[0]["id"], "body"))
        off = step_faces.differing_surfaces(source["faces"], made_faces, shape["tol"] * 100)
        matches = not off
    else:
        matches = None  # fillets listed, not added: the surfaces differ by design
    return {
        "original": _original(tx, solid, source),
        "kind": shape["kind"],
        "sketch": sketch["sketch"],
        "feature": base["feature"],
        "cuts": len(features) - 1,
        "bodies": rows,
        "volume_original": None if before is None else result.denoise(before),
        "volume_rebuilt": result.denoise(after),
        "deviation": None if deviation is None else result.denoise(deviation),
        "matches": matches,
        **({"surfaces_off": [_surface_text(x) for x in off[:6]]} if off else {}),
        "blends": blends,
        "blended": blended,
        "chamfers": [
            Chamfer(corner=c["corner"], offset=c["offset"], offset2=c["offset2"]) for c in chamfers
        ],  # fmt: skip
        "chamfered": chamfered,
    }


@tool(
    effect="model",
    label="Rebuild body as features",
    summary=_summary,
    keywords=(
        "reverse engineering",
        "rebuild",
        "imported body",
        "step file",
        "dumb solid",
        "native features",
        "parametric",
        "recognise features",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    example={"bodies": ["b:3"]},
)
def nx_create_features_from_body(
    tx: Tx,
    *,
    path: Annotated[str, PathTo("read", ".step", ".stp")] | None = None,
    body: BodyRef | None = None,
    bodies: Annotated[
        list[BodyRef], Items(1, MAX_BODIES), Doc("Default: every imported body of the work part")
    ]
    | None = None,
    build: Annotated[bool, Doc("false: return the plans (nx_run_batch steps) only")] = True,
    blends: Annotated[
        Literal["add", "list"], Doc("add: also blend fillets and chamfer edges; list: only list")
    ] = "add",
    name: Name | None = None,
) -> RebuildData:
    """Rebuild imported solids, or a STEP file's (path, fastest), as native features.
    Turned parts: a constrained half-profile revolved; milled parts: a profile extruded, one
    cut per pocket or step level; then holes, chamfers, fillets. Checked against the
    original; other shapes are listed in skipped."""
    with tx.checks():
        if path is not None and (body is not None or bodies is not None):
            fail("NX_INVALID_ARGUMENT", "Give path or body/bodies, not both", field="/path")
        if path is not None:
            sources: list = _file_solids(tx, path)
            if not sources:
                fail("NX_NOT_FOUND", "The STEP file has no solid", field="/path")
            solids: list = [None] * len(sources)
        else:
            solids = _targets(tx, body, bodies)
            sources = [None] * len(solids)
        plans, skipped = [], []
        for solid, source in zip(solids, sources, strict=True):
            try:
                read = source["faces"] if source else recognize.read_faces(tx, solid)
                shape = recognize.recognise(read)
                recognize.plan(shape)  # a profile the sketch cannot constrain is refused here
                plans.append((solid, source, shape))
            except recognize.Unsupported as error:
                faces = list(solid.GetFaces()) if solid is not None else []
                skipped.append(
                    Skipped(
                        original=_original(tx, solid, source),
                        reason=str(error),
                        faces=[tx.ref(faces[i]) for i in error.faces[:20] if 0 <= i < len(faces)],
                    )
                )
        if not plans:
            fail(
                "NX_UNSUPPORTED_GEOMETRY",
                f"Not rebuilt: {skipped[0]['reason']}"
                + (f" (and {len(skipped) - 1} more bodies)" if len(skipped) > 1 else ""),
                field="/path" if path else "/bodies" if body is None else "/body",
                hint="Rebuild such parts step by step (nx_find_geometry, nx_create_sketch, "
                "nx_create_extrude, nx_create_hole); details.skipped lists the faces that do "
                "not fit",
                details={"skipped": skipped},
            )
    many = len(plans) > 1
    names = [f"{name}_{i + 1}" if name and many else name for i in range(len(plans))]
    if not build:
        return {
            "results": [
                {
                    "original": _original(tx, solid, source),
                    "kind": shape["kind"],
                    "steps": recognize.plan(shape, nm),
                    "blends": [
                        Blend(radius=b["radius"], corner=b["corner"]) for b in shape["blends"]
                    ],  # fmt: skip
                }
                for (solid, source, shape), nm in zip(plans, names, strict=True)
            ],
            "skipped": skipped,
        }
    done: list[Rebuilt] = []
    tx.checkpoint(done=0, total=len(plans))
    for i, ((solid, source, shape), nm) in enumerate(zip(plans, names, strict=True)):
        done.append(_rebuild(tx, solid, shape, nm, blends, source))
        tx.checkpoint(done=i + 1, total=len(plans))
    off = [r for r in done if r["matches"] is False]
    if off:
        tx.warn(
            "NX_NOTE",
            f"{len(off)} rebuilt bodies differ from their originals (volume by more than "
            "0.1 %, or other surfaces than the file's): check them",
        )
    if skipped:
        tx.warn("NX_NOTE", f"{len(skipped)} bodies were not rebuilt: skipped lists why")
    return {"results": done, "skipped": skipped}
