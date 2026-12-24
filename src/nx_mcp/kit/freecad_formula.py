"""FreeCAD's formulas as NX formulas (NX-free; nothing is executed).

    book = freecad_formula.Book(document)
    found = book.of(obj, "Length", 12.0, "length")   # None: no formula, or not one for NX
    found.text                                       # "{0}*2", names of found.refs go in {n}

A formula is read by a small parser of its own: numbers with units, ``+ - * / ^``,
parentheses, a few functions, and references to named sketch dimensions, spreadsheet cells
and ``VarSet`` values. It is worked out here too, and only a formula that gives the value
FreeCAD saved is handed on; anything else stays the number it is.

``Book.cells`` are the spreadsheet and ``VarSet`` values the formulas use, each after the
ones it needs, to be made as NX expressions before the features.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from nx_mcp.kit.fcstd import Document, Obj

# unit: (factor to mm or degrees, exponents of length and angle)
UNITS: dict[str, tuple[float, tuple[int, int]]] = {
    "mm": (1.0, (1, 0)), "cm": (10.0, (1, 0)), "m": (1000.0, (1, 0)), "um": (0.001, (1, 0)),
    "in": (25.4, (1, 0)), "deg": (1.0, (0, 1)), "°": (1.0, (0, 1)),
    "rad": (180 / math.pi, (0, 1)),
}  # fmt: skip
PLAIN, LENGTH, ANGLE = (0, 0), (1, 0), (0, 1)
DIMS = {"length": LENGTH, "angle": ANGLE, "count": PLAIN}
MAX_TEXT, MAX_DEPTH = 80, 30
TOKEN = re.compile(
    r"\s*(?:(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
    r"|(?P<ref>(?:<<[^<>]*>>|\.?[^\W\d]\w*)(?:\[\d+\]|\.(?:<<[^<>]*>>|[^\W\d]\w*))*|°)"
    r"|(?P<op>[-+*/^(),;]))"
)


class NoFormula(Exception):
    """The formula has no NX form here."""


@dataclass
class Part:
    """A piece of a formula: NX text, its value and dimension in FreeCAD; ``level`` is how
    tightly it binds (0: a sum, 1: a product, 2: a power, 3: a value). ``nx`` is what NX
    makes of it: numbers carry no unit there (None: only numbers)."""

    text: str
    value: float
    dim: tuple[int, int] = PLAIN
    level: int = 3
    nx: tuple[int, int] | None = None

    def inside(self, level: int) -> str:
        return self.text if self.level >= level else f"({self.text})"


@dataclass
class Formula:
    text: str
    refs: list[str]
    value: float


def join(template: str, *parts: Formula) -> Formula:
    """Formulas put together: ``join("({0})/2", f)``. Its value is worked out by the caller
    (``value`` stays the first one's)."""
    refs: list[str] = []
    for part in parts:
        refs += [r for r in part.refs if r not in refs]
    texts = [fill(p.text, [f"{{{refs.index(r)}}}" for r in p.refs]) for p in parts]
    return Formula(fill(template, texts), refs, parts[0].value)


def fill(text: str, names: list[str]) -> str:
    """The formula with ``names`` in the places ``{0}``, ``{1}`` ..."""
    return re.sub(r"\{(\d+)\}", lambda m: names[int(m.group(1))], text)


@dataclass
class Cell:
    """A value that becomes an NX expression. ``units``: ``mm``, ``deg`` or ``unitless``."""

    key: str
    name: str
    formula: Formula
    units: str
    fixed: bool = False  # its unit is relied on


def _same(a: Part, b: Part) -> tuple[int, int] | None:
    if a.nx is not None and b.nx is not None and a.nx != b.nx:
        raise NoFormula("NX would add a number and a length or angle")
    return b.nx if a.nx is None else a.nx


def _times(a, b, sign: int):
    if b is None:
        return a
    a = a or PLAIN
    return a[0] + sign * b[0], a[1] + sign * b[1]


@dataclass
class _Reader:
    book: Book
    home: Obj
    depth: int
    refs: list[str] = field(default_factory=list)
    tokens: list[tuple[str, str]] = field(default_factory=list)

    def read(self, text: str) -> Part:
        at = 0
        text = text.strip()
        while at < len(text):
            m = TOKEN.match(text, at)
            if m is None:
                raise NoFormula("a part of it is not arithmetic")
            self.tokens.append((m.lastgroup or "", m.group(m.lastgroup or 0)))
            at = m.end()
        self.tokens.reverse()
        made = self.sum()
        if self.tokens:
            raise NoFormula("it does not end where it should")
        return made

    def next(self, *wanted: str) -> str | None:
        if self.tokens and self.tokens[-1][0] == "op" and self.tokens[-1][1] in wanted:
            return self.tokens.pop()[1]
        return None

    def sum(self) -> Part:
        left = self.product()
        while op := self.next("+", "-"):
            right = self.product()
            if left.dim != right.dim and PLAIN not in (left.dim, right.dim):
                raise NoFormula("it adds a length and an angle")
            value = left.value + right.value if op == "+" else left.value - right.value
            left = Part(
                f"{left.text}{op}{right.inside(1)}",
                value,
                max(left.dim, right.dim),
                0,
                _same(left, right),
            )
        return left

    def product(self) -> Part:
        left = self.signed()
        while op := self.next("*", "/"):
            right = self.signed()
            sign = 1 if op == "*" else -1
            if op == "/" and right.value == 0:
                raise NoFormula("it divides by zero")
            text = left.inside(1)
            if op == "/" and text.isdigit():
                text += ".0"  # never a division of whole numbers
            value = left.value * right.value if op == "*" else left.value / right.value
            left = Part(f"{text}{op}{right.inside(2)}", value,
                        (left.dim[0] + sign * right.dim[0], left.dim[1] + sign * right.dim[1]), 1,
                        _times(left.nx, right.nx, sign))  # fmt: skip
        return left

    def signed(self) -> Part:
        if self.next("-"):
            inner = self.signed()
            return Part(f"-{inner.inside(2)}", -inner.value, inner.dim, 0, inner.nx)
        self.next("+")
        base = self.value()
        if self.next("^"):
            power = self.value()
            if (
                power.nx is not None
                or power.dim != PLAIN
                or power.value != int(power.value)
                or abs(power.value) > 9
            ):
                raise NoFormula("a power that is no small whole number")
            n = int(power.value)
            if base.value == 0 and n < 0:
                raise NoFormula("it divides by zero")
            return Part(f"{base.inside(3)}^{power.inside(3)}", base.value**n,
                        (base.dim[0] * n, base.dim[1] * n), 2,
                        base.nx and (base.nx[0] * n, base.nx[1] * n))  # fmt: skip
        return base

    def value(self) -> Part:
        if self.next("("):
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise NoFormula("it is nested too deep")
            inner = self.sum()
            if not self.next(")"):
                raise NoFormula("a parenthesis is open")
            return inner
        if not self.tokens or self.tokens[-1][0] == "op":
            raise NoFormula("a value is missing")
        kind, text = self.tokens.pop()
        if kind == "number":
            number, dim = float(text), PLAIN
            if self.tokens and self.tokens[-1][0] == "ref" and self.tokens[-1][1] in UNITS:
                factor, dim = UNITS[self.tokens.pop()[1]]
                number *= factor
            return Part(f"{number:.12g}", number, dim)
        if self.tokens and self.tokens[-1] == ("op", "("):
            return self.function(text)
        if text == "pi":
            return Part("3.14159265358979", math.pi)
        if text in UNITS:
            raise NoFormula("a unit without a number")
        key, value, dim = self.book.look(text, self.home, self.depth + 1)
        cell = self.book.known.get(key)
        if key not in self.refs:
            self.refs.append(key)
        return Part(
            "{" + str(self.refs.index(key)) + "}",
            value,
            dim,
            nx=self.book.dim_of(cell) if cell else dim,
        )

    def function(self, name: str) -> Part:
        self.next("(")
        given = [self.sum()]
        while self.next(",", ";"):
            given.append(self.sum())
        if not self.next(")"):
            raise NoFormula("a parenthesis is open")
        a = given[0]
        inside = ", ".join(p.text for p in given)
        if name in ("min", "max") and all(p.dim == a.dim for p in given):
            value = (min if name == "min" else max)(p.value for p in given)
            nx = a.nx
            for p in given[1:]:
                nx = _same(Part("", 0.0, nx=nx), p)
            return Part(f"{name}({inside})", value, a.dim, nx=nx)
        if len(given) == 1:
            if name == "abs":
                return Part(f"abs({inside})", abs(a.value), a.dim, nx=a.nx)
            nx = a.nx or PLAIN
            if name == "sqrt" and a.value >= 0 and not any(n % 2 for n in (*a.dim, *nx)):
                return Part(f"sqrt({inside})", math.sqrt(a.value), (a.dim[0] // 2, a.dim[1] // 2),
                            nx=a.nx and (nx[0] // 2, nx[1] // 2))  # fmt: skip
            if name in ("sin", "cos", "tan") and a.dim == ANGLE and nx in (PLAIN, ANGLE):
                value = getattr(math, name)(math.radians(a.value))  # both take degrees
                return Part(f"{name}({inside})", value, nx=a.nx and PLAIN)
        raise NoFormula(f"the function {name}")


class Book:
    def __init__(self, doc: Document) -> None:
        self.doc = doc
        self.cells: list[Cell] = []
        self.known: dict[str, Cell | None] = {}  # None: being worked out
        self.labels: dict[str, list[Obj]] = {}
        for o in doc.objects.values():
            self.labels.setdefault(o.label, []).append(o)

    def of(self, obj: Obj, path: str, value: float, dim: str) -> Formula | None:
        """The formula behind a property, None when it has none NX can hold."""
        text = self.expression(obj, path)
        return None if text is None else self.formula(text, obj, value, dim)

    def tie(self, obj: Obj, path: str, given: float, value: float, dim: str) -> Formula | None:
        """The formula for an NX ``value`` that is the property's (``given``), its half, its
        double or one of these turned round; None when it is none of them."""
        if value == 0 or given == 0 or self.expression(obj, path) is None:
            return None
        for template, factor in (("{0}", 1.0), ("({0})/2.0", 0.5), ("({0})*2", 2.0)):
            for form, sign in ((template, 1.0), (f"-({template})", -1.0)):
                if abs(given * factor * sign - value) <= 1e-6 * abs(value):
                    found = self.of(obj, path, given, dim)
                    if found is None or form == "{0}":
                        return found
                    made = join(form, found)
                    made.value = value
                    return made
        return None

    @staticmethod
    def expression(obj: Obj, path: str) -> str | None:
        for name, text in obj.get("ExpressionEngine") or []:
            if name.lstrip(".") == path:
                return text
        return None

    def formula(self, text: str, obj: Obj, value: float, dim: str) -> Formula | None:
        marks = len(self.cells), dict(self.known), [(c, c.units) for c in self.cells]
        try:
            reader = _Reader(self, obj, 0)
            part = reader.read(text)
            if not reader.refs:
                return None  # only numbers: the value says it all
            if part.dim not in (DIMS[dim], PLAIN):
                raise NoFormula("its dimension")
            if part.nx != DIMS[dim]:  # a cell without a unit may be a length for NX
                self.settle(reader.refs, dim)
                part = _Reader(self, obj, 0).read(text)
                if part.nx != DIMS[dim]:
                    raise NoFormula("its dimension in NX")
            if abs(part.value - value) > 1e-6 * max(1.0, abs(value)):
                raise NoFormula("it does not give the saved value")
            if len(part.text) > MAX_TEXT // 2:
                raise NoFormula("it is too long")
        except (NoFormula, OverflowError, RecursionError):
            del self.cells[marks[0] :]
            self.known = marks[1]
            for cell, units in marks[2]:
                cell.units = units
            return None
        self.rely(reader.refs)
        return Formula(part.text, reader.refs, value)

    def rely(self, refs: list[str]) -> None:
        for key in refs:
            cell = self.known.get(key)
            if cell is not None and not cell.fixed:
                cell.fixed = True
                self.rely(cell.formula.refs)

    def settle(self, refs: list[str], dim: str) -> None:
        for key in refs:
            cell = self.known.get(key)
            if cell is not None and cell.units == "unitless" and dim != "count":
                if cell.fixed:
                    raise NoFormula("NX would need its cell with and without a unit")
                cell.units = "mm" if dim == "length" else "deg"
                self.settle(cell.formula.refs, dim)

    # -- references ------------------------------------------------------------------

    def look(self, text: str, home: Obj, depth: int) -> tuple[str, float, tuple[int, int]]:
        """``(key, value, dimension)`` of what a reference names."""
        if depth > MAX_DEPTH:
            raise NoFormula("it is nested too deep")
        steps = re.findall(r"<<([^<>]*)>>|(\w+)|\[(\d+)\]", text)
        words = [a or b or f"[{c}]" for a, b, c in steps]
        target = home
        if not text.startswith(".") and len(words) > 1 and words[0] != "Constraints":
            named = self.labels.get(words[0], []) if text.startswith("<<") else []
            found = self.doc.objects.get(words[0]) if not text.startswith("<<") else (
                named[0] if len(named) == 1 else None)  # fmt: skip
            if found is None:
                raise NoFormula("it names an object that is not there")
            target, words = found, words[1:]
        if words[0] == "Constraints" and len(words) == 2:
            return self.constraint(target, words[1])
        if len(words) == 1 and target.type in ("Spreadsheet::Sheet", "App::VarSet"):
            return self.cell(target, words[0], depth)
        raise NoFormula("it names something that is no NX expression")

    def constraint(self, sketch: Obj, name: str):
        for i, c in enumerate(sketch.get("Constraints") or []):
            if c["name"] and name in (c["name"], f"[{i}]") and c["driving"]:
                if c["value"] <= 0:
                    break  # NX's dimensions are positive
                if c["type"] == "angle":
                    return f"{sketch.name}.{c['name']}", math.degrees(c["value"]), ANGLE
                return f"{sketch.name}.{c['name']}", float(c["value"]), LENGTH
        raise NoFormula("it names a dimension without a name")

    def cell(self, sheet: Obj, name: str, depth: int):
        key = f"{sheet.name}.{name}"
        if key in self.known:
            known = self.known[key]
            if known is None:
                raise NoFormula("it goes in a circle")
            return key, known.formula.value, self.dim_of(known)
        text: Any = None
        for address, content, alias in sheet.get("cells") or []:
            if name in (address, alias):
                text = content
                key = f"{sheet.name}.{alias or address}"
        if sheet.type == "App::VarSet":
            text = self.expression(sheet, name)
            if text is None:
                saved = sheet.get(name)
                if isinstance(saved, bool) or not isinstance(saved, (int, float)):
                    raise NoFormula("it uses a value that is no number")
                kind = sheet.types.get(name, "")
                unit = " deg" if "Angle" in kind else (
                    " mm" if any(k in kind for k in ("Length", "Distance")) else "")  # fmt: skip
                text = f"{float(saved)!r}{unit}"
        if text is None:
            raise NoFormula("it names an empty cell")
        if key in self.known and self.known[key] is not None:
            return self.cell(sheet, key.split(".", 1)[1], depth)
        self.known[key] = None
        reader = _Reader(self, sheet, depth)
        part = reader.read(text.lstrip("="))
        if (
            part.dim not in (PLAIN, LENGTH, ANGLE)
            or (part.nx or part.dim) != part.dim
            or not math.isfinite(part.value)
        ):
            raise NoFormula("a cell of another dimension")
        units = {PLAIN: "unitless", LENGTH: "mm", ANGLE: "deg"}[part.dim]
        made = Cell(key, key.split(".", 1)[1], Formula(part.text, reader.refs, part.value), units)
        self.known[key] = made
        self.cells.append(made)
        return key, part.value, part.dim

    @staticmethod
    def dim_of(cell: Cell) -> tuple[int, int]:
        return {"unitless": PLAIN, "mm": LENGTH, "deg": ANGLE}[cell.units]
