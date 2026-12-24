"""The standard parts one call places: loaded, beside the assembly, copied from the library
(``fastener_library``) or modelled in a new file next to the assembly.

An :class:`Item` says what a part is (its designation and file name) and how it is modelled;
``fastener_parts`` and ``bearing_parts`` make them. Parts are found again by file name and the
attribute ``NXONAUT_STANDARD_PART``.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Annotated, TypedDict

from nx_mcp.core.errors import fail, native
from nx_mcp.core.types import Doc
from nx_mcp.domains.assembly import common, structure
from nx_mcp.domains.assembly import fastener_library as library
from nx_mcp.domains.assembly.standard_item import REFERENCE_SET, Item
from nx_mcp.kit import builders, facts, parts, readback, records, result

MARK = library.MARK
EDGE_TOL = 1e-3


class PlacedPart(TypedDict, total=False):
    designation: str
    quantity: int
    part: result.Row
    part_path: str
    created: Annotated[bool, Doc("Modelled by this call; false: reused")]


class Stock:
    """The standard parts of this call: found (loaded or beside the assembly) or modelled."""

    def __init__(self, tx, folder: Path):
        self.tx, self.folder = tx, folder
        self.rows: dict[str, dict] = {}

    def check(self, item: Item) -> None:
        """Refuse a file name another part uses, before anything is built."""
        path = self._path(item)
        loaded = self._loaded(path)
        if loaded is None:
            return
        if records.get_text(self.tx, loaded, MARK) != item.name:
            fail("NX_NAME_CONFLICT", f"A loaded part named {path.name} is not the {item.name} "
                 "NXonaut makes", hint="Close or rename that part",
                 details={"loaded_part_path": parts.file_of(loaded)})  # fmt: skip

    def _path(self, item: Item) -> Path:
        return self.folder / (item.stem + ".prt")

    def _loaded(self, path):
        """The loaded part with this file name (NX allows one, whatever its folder)."""
        stem = path.stem.casefold()
        return next((p for p in self.tx.session.Parts
                     if Path(parts.file_of(p)).stem.casefold() == stem), None)  # fmt: skip

    def add(self, item: Item, pose):
        """An occurrence of the part at ``pose``."""
        tx = self.tx
        name = item.name
        path = self._path(item)
        row = self.rows.get(name)
        if row is None:
            row = self.rows[name] = {"quantity": 0, "part": self._loaded(path), "created": False}
            if row["part"] is not None:
                with contextlib.suppress(Exception):  # saved since: the library may want it
                    library.keep(tx, row["part"])
        if row["part"] is not None:
            component = self._occurrence(row["part"], path.stem, pose)
        elif path.is_file() or library.fetch(tx, path):
            made = tx.run("nx_create_component", {
                "mode": "from_file", "path": str(path), "pose": _pose_args(pose)}, mode="batch")  # fmt: skip
            component = tx.resolve(made["data"]["component"]["id"], "component")
            row["part"] = component.Prototype
            self.check(item)  # the file may be another part
            _show_body(tx, component)
        else:
            component = self._model(item, path, pose)
            row.update(part=component.Prototype, created=True)
        row["quantity"] += 1
        return component

    def _occurrence(self, part, name, pose):
        tx = self.tx
        sets = [str(r.Name) for r in part.GetAllReferenceSets()]
        shown = REFERENCE_SET
        with native(default="NX_BUILD_FAILED"):
            made = tx.part.ComponentAssembly.AddComponent(
                part, shown if shown in sets else "Entire Part",
                common.free_name(name, common.sibling_names(tx.part)),
                tx.nx.Point3d(*pose[0]), builders.matrix(tx, pose[1]), -1,
            )  # fmt: skip
        component = made[0] if isinstance(made, (tuple, list)) else made
        readback.expect(component is not None, "component", "NX added no component")
        structure.expect_pose(structure.pose(component), pose)
        return component

    def _model(self, item: Item, path, pose):
        """Model the part in a new file, as a component at ``pose``."""
        tx = self.tx
        made = tx.run("nx_create_component", {
            "mode": "new_in_context", "new_path": str(path), "units": "mm",
            "pose": _pose_args(pose)}, mode="batch")  # fmt: skip
        component = tx.resolve(made["data"]["component"]["id"], "component")
        part = component.Prototype
        where = made["data"]["part"]["id"]
        done: list[dict] = []
        with _working_in(tx, part):
            for step in item.steps():
                tx.checkpoint()
                arguments = {**step["arguments"], "part": where}
                if "circles" in step:
                    arguments["edges"] = _circles(tx, done, step["circles"])
                done.append(tx.run(step["tool"], arguments, prior=done, mode="batch"))
        name = item.name
        with native(default="NX_BUILD_FAILED"):
            library.sign(tx, part, name)
        readback.expect(records.get_text(tx, part, MARK) == name, "attributes")
        _show_body(tx, component)
        return component

    def data(self) -> list[PlacedPart]:
        tx = self.tx
        return [
            {
                "designation": name,
                "quantity": row["quantity"],
                "part": tx.ref(row["part"], "part"),
                "part_path": common.relative_path(tx, parts.file_of(row["part"])),
                "created": row["created"],
            }
            for name, row in self.rows.items()
        ]


@contextlib.contextmanager
def _working_in(tx, part):
    """``part`` displayed and the work part for several steps. The work part alone is not
    enough: the sketch tools are display-bound, and each would switch there and back (24 times
    a part, a third of the time in live NX 2512)."""
    switch = tx.services.switch(part, "display")
    try:
        yield
    finally:
        failure = switch.restore() if switch is not None else None
        if failure:
            tx.warn("NX_UPDATE_WARNING", f"NX did not take the assembly back: {failure}")


def _circles(tx, done, wanted) -> list[str]:
    """The circular edges about z of an earlier step's body at the given ``[radius, z]``."""
    body = tx.resolve(done[wanted["body"]]["data"]["bodies"][0]["id"], "body")
    found: dict[int, str] = {}
    for edge in body.GetEdges():
        row = facts.edge(tx, edge)
        if row["kind"] != "arc":
            continue
        x, y, z = row["center"]
        for i, (radius, level) in enumerate(wanted["at"]):
            if max(abs(x), abs(y), abs(z - level), abs(row["radius"] - radius)) <= EDGE_TOL:
                found[i] = tx.ref(edge, "edge")["id"]
    readback.expect(len(found) == len(wanted["at"]), "edges", "A ring edge to round is missing")
    return [found[i] for i in sorted(found)]


def _pose_args(pose) -> dict:
    return {"translation": list(pose[0]), "rotation": [list(row) for row in pose[1]]}


def _show_body(tx, component) -> None:
    """The occurrence shows the part's body only, not its sketches."""
    with native(default="NX_BUILD_FAILED"):
        tx.part.ComponentAssembly.ReplaceReferenceSet(component, REFERENCE_SET)
