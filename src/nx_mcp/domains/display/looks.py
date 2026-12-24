"""``nx_set_looks``: realistic materials on a whole part or assembly in one call.

Each entry names a look (an everyday word, ``look_names``, or an exact library name) and
what gets it: refs, or components by name with wildcards ('SCREW*'). ``rest`` covers every
other body. Unlike ``nx_set_visual_material``, which works in the part that owns the
bodies, components take their look in the assembly: the material is copied into the
assembly part and assigned to the components' occurrence bodies, so the component files
stay unmodified and the same part can look different elsewhere.

An object named twice takes the last entry's look; a face's own look wins over its body's.
Every assignment is read back (UF ``Disp.AskMaterial``), so an NX that ignores a material
on an occurrence fails the call instead of leaving a grey picture. True shading hides
visual materials (see ``visual``): a note says so when it is on.
"""

from __future__ import annotations

import fnmatch
import time
from typing import Annotated, Any, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, listed_names, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, RefTo, Text, forbid_extra
from nx_mcp.domains.display import visual
from nx_mcp.domains.display.common import kind_of, targets
from nx_mcp.kit import bodies, display, parts, readback, select

KINDS = ("component", "body", "face", "feature")
LookName = Annotated[
    str,
    Text(96),
    Doc("chrome, brushed steel, 'red paint', or a library name"),
]

HIDDEN_NOTE = (
    "True shading is on and hides visual materials: nx_set_true_shading(enabled=false) shows them"
)


class _LookRequired(TypedDict):
    look: LookName


class Look(_LookRequired, total=False):
    objects: Annotated[list[Annotated[str, RefTo(*KINDS)]], Items(1, 200)]
    components: Annotated[
        list[Annotated[str, Text(132)]], Items(1, 50), Doc("Component names, any case: 'SCREW*'")
    ]


forbid_extra(Look)


class LookRow(TypedDict):
    look: str
    material: str
    category: str | None
    objects: Annotated[int, Doc("Bodies and faces that carry it")]
    seconds: Annotated[float, Doc("NX's time to load and assign the material")]


class LooksData(TypedDict):
    looks: list[LookRow]
    count: int


def component_bodies(tx, found, patterns, field) -> list:
    """Bodies of the components ``patterns`` match by name (children included)."""
    out: list = []
    for i, pattern in enumerate(patterns):
        key = pattern.strip().casefold()
        hits = [c for c, path in found if fnmatch.fnmatchcase(path[-1].casefold(), key)]
        if not hits:
            names = sorted({path[-1] for _c, path in found})
            fail(
                "NX_NOT_FOUND",
                f"No component is named {pattern!r}",
                field=f"{field}/{i}",
                hint=f"Close names: {listed_names(pattern, names)}"
                if names
                else "The part has no components: pass objects",
                details={"components": names[:50]},
            )
        for component in hits:
            out.extend(bodies.of(tx, component))
    if not out:
        fail(
            "NX_WRONG_GEOMETRY",
            "Those components show no bodies",
            field=field,
            hint=parts.LOAD_HINT,
        )
    return out


def _plan(tx, looks, rest) -> tuple[list[dict], dict[int, tuple[Any, int]]]:
    """``(rows, {tag: (object, row index)})``: what gets which look, checked before NX
    changes; the last entry naming an object wins, ``rest`` only fills the others."""
    rows: list[dict] = []
    wanted: dict[int, tuple[Any, int]] = {}
    tree = parts.components(tx.part) if any(e.get("components") for e in looks) else []
    for i, entry in enumerate(looks):
        field = f"/looks/{i}"
        refs, names = entry.get("objects"), entry.get("components")
        if not refs and not names:
            fail("NX_INVALID_ARGUMENT", "Give objects or components for this look", field=field)
        values: list = []
        if refs:
            values = targets(tx, refs, field=f"{field}/objects", expand=True, kinds=KINDS)
            values = display.in_assembly(tx.part, values)
        if names:
            values += component_bodies(tx, tree, names, f"{field}/components")
        rows.append(_row(tx, entry["look"], f"{field}/look"))
        for obj in values:
            if kind_of(tx, obj) not in ("body", "face"):
                fail("NX_WRONG_KIND", "Looks go on components, bodies and faces", field=field)
            wanted[int(obj.Tag)] = (obj, i)
    if rest is not None:
        rows.append(_row(tx, rest, "/rest"))
        for body in bodies.scope(tx, "assembly"):
            wanted.setdefault(int(body.Tag), (body, len(rows) - 1))
    if len(wanted) > display.MAX_RECORDS:
        fail("NX_TOO_MANY_OBJECTS", f"More than {display.MAX_RECORDS} objects", field="/looks")
    return rows, wanted


def _row(tx, look, field) -> dict:
    name, category = visual.resolve_material(tx, look, field=field)
    return {"look": look, "material": name, "category": category, "objects": 0, "seconds": 0.0}


def _assign(tx, groups: dict[str | None, list]) -> dict[str | None, float]:
    """Assign each material to all its objects in one NX call (None removes theirs), read
    all back and return the seconds per material."""
    collection = tx.part.VisualMaterialCollection
    seconds: dict[str | None, float] = {}
    for name, objs in groups.items():
        tx.checkpoint()
        start = time.perf_counter()
        with native(default="NX_BUILD_FAILED"):
            if name is None:
                collection.RemoveMaterial(objs)
            else:
                collection.AssignMaterial(collection.CreateMaterial(name)[0], objs)
        seconds[name] = round(time.perf_counter() - start, 2)
    for name, objs in groups.items():
        for obj in objs:
            got = visual.own_material(tx, obj)
            readback.expect(got == name, "visual_material", tag=int(obj.Tag), material=got)
    return seconds


@tool(
    target="assembly",
    effect="model",
    label="Set looks",
    summary=lambda a, say: (
        "Realistic materials: "
        + ", ".join([str(e.get("look")) for e in a.get("looks") or []][:6])
        + (f", {a['rest']} on the rest" if a.get("rest") else "")
    ),
    keywords=(
        "realistic material",
        "chrome",
        "brushed steel",
        "material look",
        "render assembly",
        "rubber",
        "paint",
        "Material Aussehen",
    ),
    requires=("work_part",),
    cost="light",
    batchable=True,
    invalidates="deleted",  # display data only: every reference stays valid
    example={
        "looks": [
            {"look": "chrome", "components": ["SHAFT*"]},
            {"look": "black rubber", "objects": ["b:3"]},
        ],
        "rest": "cast iron",
    },
)
def nx_set_looks(
    tx: Tx,
    *,
    looks: Annotated[list[Look], Items(1, 50)],
    rest: Annotated[str, Text(96), Doc("Look of every body not named in looks")] | None = None,
) -> LooksData:
    """Give a part or whole assembly realistic materials in one call: chrome, brushed steel,
    cast iron, rubber, paint. Components take theirs in the assembly only; a face's look wins
    over its body's, a later entry over an earlier one. See it: nx_capture_studio_views.
    Only the look, not density."""
    with tx.checks():
        rows, wanted = _plan(tx, looks, rest)
        before = [
            {
                "object": tx.ref(obj, kind_of(tx, obj))["id"],
                "before": visual.own_material(tx, obj),
                "after": rows[i]["material"],
            }
            for obj, i in wanted.values()
        ]
        with native(default="NX_ERROR"):
            hidden = bool(tx.part.SHEDObjs.IsTrueShadeEnabled())
    groups: dict[str | None, list] = {}
    for obj, i in wanted.values():
        groups.setdefault(rows[i]["material"], []).append(obj)
        rows[i]["objects"] += 1
    seconds = _assign(tx, groups)
    for row in rows:
        row["seconds"] = seconds.get(row["material"], 0.0)
    tx.note_restore({"rows": before})
    if hidden:
        tx.warn("NX_NOTE", HIDDEN_NOTE)
    return {"looks": rows, "count": len(wanted)}  # type: ignore[typeddict-item]


@restorer("nx_set_looks")
def _restore_looks(tx, data: dict, *, apply: bool) -> str:
    """Give each object its previous material again (or none); refused when one carries
    another material since."""
    groups: dict[str | None, list] = {}
    for row in data["rows"]:
        obj = select.resolve(tx, row["object"], "body", "face", field="/looks")
        now = visual.own_material(tx, obj)
        if now != row["after"]:
            fail(
                "NX_DEPENDENCY_ORDER",
                f"{row['object']} carries {now!r} since, not {row['after']!r}",
                details={"object": row["object"], "material": now},
            )
        groups.setdefault(row["before"], []).append(obj)
    if apply:
        _assign(tx, groups)
    return f"the previous looks of {len(data['rows'])} objects"
