"""Runs inside FreeCAD (``freecadcmd``), never in NX or the sidecar: completes a file
``freecad_write`` wrote. A fixed script of NXonaut's own; the job is data, never code.

It fills in what only FreeCAD can give (the numbers of the edges a blend rounds and of the
faces a shell opens or a draft tilts, the shape of a fixed body), computes every feature, compares each body with the NX body and saves,
so the file opens ready. A body that differs gets the exact NX geometry beside it.

``NXONAUT_JOB`` names a JSON file: ``source``, ``target``, ``result`` (paths), ``fill`` (the
writer's job), ``bodies`` ([{"object", "label", "volume", "center"}]), ``missing`` (NX bodies
the tree has none for) and ``solids`` (a STEP file with the NX bodies). The answer is
written to ``result``.
"""

from __future__ import annotations

import json
import os
import traceback
from typing import Any

FAR = 1e-3  # how far a point may lie from its edge, mm
SAME = 1e-3  # relative volume difference that counts as equal


def main() -> None:
    with open(os.environ["NXONAUT_JOB"], encoding="utf-8") as f:
        job = json.load(f)
    try:
        answer = run(job)
    except Exception:
        answer = {"error": traceback.format_exc()[-2000:]}
    temp = job["result"] + ".part"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(answer, f)
    os.replace(temp, job["result"])


def solids(path: str) -> list:
    import Part  # type: ignore[import-not-found]

    shape = Part.Shape()
    shape.read(path)
    return list(shape.Solids)


def matching(found: list, volume, center) -> Any:
    """The solid with this volume and centre of mass (no volume: the only one)."""
    if volume is None:
        return found[0] if len(found) == 1 else None
    near = [s for s in found if abs(s.Volume - volume) <= SAME * abs(volume)]
    if center is not None and near:
        near.sort(key=lambda s: sum((a - b) ** 2 for a, b in
                                    zip(s.CenterOfMass, center, strict=True)))  # fmt: skip
    return near[0] if near else None


def edges_at(shape, points) -> list[str]:
    """The names of the edges the points lie on."""
    import FreeCAD  # type: ignore[import-not-found]
    import Part

    names = []
    for p in points:
        spot = Part.Vertex(FreeCAD.Vector(*p))
        far, number = min((e.distToShape(spot)[0], i) for i, e in enumerate(shape.Edges, 1))
        if far > FAR:
            raise ValueError(f"no edge at {p}")
        if f"Edge{number}" not in names:
            names.append(f"Edge{number}")
    return names


def face_at(shape, want: dict) -> str:
    """The name of the flat face with this normal (either way round) that holds the points."""
    import FreeCAD
    import Part

    spots = [Part.Vertex(FreeCAD.Vector(*p)) for p in want["points"]]
    n = FreeCAD.Vector(*want["normal"])
    for i, face in enumerate(shape.Faces, 1):
        flat = face.findPlane()
        if flat is None or flat.Axis.cross(n).Length > 1e-6:
            continue
        if all(face.distToShape(s)[0] <= FAR for s in spots):
            return f"Face{i}"
    raise ValueError(f"no face at {want['points'][0]}")


def open_or_tilt(o, base, task: dict) -> None:
    """The faces of a shell or draft; a draft's plane, and which way it is pulled."""
    import FreeCAD

    o.Base = (base, [face_at(base.Shape, f) for f in task["faces"]])
    if task.get("neutral"):
        name = face_at(base.Shape, task["neutral"])
        o.NeutralPlane = (base, [name])
        axis = base.Shape.getElement(name).Surface.Axis
        o.Reversed = axis.dot(FreeCAD.Vector(*task["pull"])) < 0


def run(job: dict) -> dict:
    import FreeCAD

    doc = FreeCAD.openDocument(job["source"], True)
    problems = []
    try:
        for task in job["fill"]:  # in timeline order
            o = doc.getObject(task["object"])
            try:
                if task["do"] == "shape":
                    solid = matching(solids(task["file"]), task["volume"], task["center"])
                    if solid is None:
                        raise ValueError("the solid is not in the STEP file")
                    o.Shape = solid
                else:
                    doc.recompute()
                    base = doc.getObject(task["base"])
                    if task["do"] == "faces":
                        open_or_tilt(o, base, task)
                        continue
                    o.Base = (base, edges_at(base.Shape, task["points"]))
            except Exception as error:
                problems.append({"object": task["object"], "reason": str(error)[:200]})
        doc.recompute()
        invalid = {o.Name: o.getStatusString() for o in doc.Objects if not o.isValid()}
        rows = []
        exact = solids(job["solids"]) if job.get("solids") else []
        for want in job["bodies"]:
            shape = doc.getObject(want["object"]).Shape
            volume = 0.0 if shape.isNull() else shape.Volume
            same = abs(volume - want["volume"]) <= SAME * abs(want["volume"])
            if same and want.get("center") and len(shape.Solids) == 1:
                reach = SAME * max(shape.BoundBox.DiagonalLength, 1.0)
                same = all(abs(a - b) <= reach for a, b in
                           zip(shape.Solids[0].CenterOfMass, want["center"], strict=True))  # fmt: skip
            row = {"object": want["object"], "volume": volume, "matches": same}
            if not same:
                row["geometry"] = beside(doc, want, exact)
            rows.append(row)
        for spare in job.get("missing", []):
            rows.append({"object": None, "label": spare["label"], "matches": False,
                         "geometry": beside(doc, spare, exact)})  # fmt: skip
        sketches = [o for o in doc.Objects if o.TypeId == "Sketcher::SketchObject"]
        unsolved = [o.Name for o in sketches if o.solve() != 0]
        doc.recompute()
        doc.saveAs(job["target"])
    finally:
        FreeCAD.closeDocument(doc.Name)
    return {"version": ".".join(FreeCAD.Version()[:3]), "bodies": rows, "invalid": invalid,
            "problems": problems, "unsolved": unsolved}  # fmt: skip


def beside(doc, want: dict, exact: list) -> bool:
    """The exact NX body as an object of its own; the differing body is hidden."""
    solid = matching(exact, want["volume"], want.get("center"))
    if solid is None:
        return False
    o = doc.addObject("Part::Feature", "Exact")
    o.Label = f"{want['label']} (NX geometry)"
    o.Shape = solid
    if want.get("object"):
        doc.getObject(want["object"]).Visibility = False
    return True


if os.environ.get("NXONAUT_JOB"):
    main()
