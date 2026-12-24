"""NX formulas as FreeCAD expressions (NX-free; nothing is executed), ``freecad_formula`` back.

    book = freecad_expressions.Book({"wide": {"formula": "40", "value": 40.0, "units": "mm"}})
    book.tie(Formula(20.0, "wide/2"))      # "(Expressions.wide / 2)", or None: a number
    book.cells                             # [(name, alias, content)] of the spreadsheet

NX counts in plain numbers (a length plus 5 is fine, sin takes degrees), FreeCAD in
quantities. So the spreadsheet holds plain numbers, meant in mm or degrees, a named sketch
dimension is divided by its unit, and the result is a plain number, which FreeCAD takes for
a length or an angle. Every formula is worked out here too: one that does not give NX's
value stays a number.

FreeCAD wants objects without circles: a sketch may follow the spreadsheet, so the
spreadsheet never follows a sketch. An NX expression that rests on a sketch dimension is
written out where it is used instead of becoming a cell.
"""

from __future__ import annotations

import ast
import math
import re
from typing import Any

UNITS = {"mm": "mm", "deg": "deg", "unitless": ""}
MARKED = re.compile(r"p\d+(_\w+)?$")  # NX's own expression names
NUMBER = re.compile(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$")
WORD = re.compile(r"(?<![\w.])[^\W\d]\w*")
# FreeCAD reads short words as units (m, in, kPa) and A1 or ab12 as a cell's address.
PLAIN_ALIAS = re.compile(r"(?![A-Za-z]{1,2}\d+$)[A-Za-z][A-Za-z0-9_]{4,}$", re.ASCII)
RESERVED = {"average", "count", "create", "floor", "hypot", "minvert", "round", "stddev",
            "trunc", "vector", "placement", "rotation", "matrix", "false", "hidden"}  # fmt: skip
MAX_TEXT, MAX_DEPTH = 1000, 20
OPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Pow: "^"}
TURNS = ("sin", "cos", "tan")


class NoForm(Exception):
    """The formula has no FreeCAD form here."""


def words(formula: str) -> set[str]:
    return set(WORD.findall(formula))


class Book:
    """The part's expressions: ``{name: {"formula", "value", "units"}}``."""

    def __init__(self, expressions: dict[str, dict], sheet: str = "Expressions") -> None:
        self.known, self.sheet = expressions, sheet
        self.used_by_others: set[str] = set()
        for name, row in expressions.items():
            self.used_by_others |= words(row["formula"]) - {name}
        self.dims: dict[str, tuple[str, str]] = {}  # expression -> (sketch object, unit)
        self.pending: set[str] = set()  # names of dimensions of sketches not written yet
        self.cells: list[tuple[str, str, str]] = []
        self.aliases: dict[str, str] = {}
        self.made = self.kept = 0

    def telling(self, name: str) -> bool:
        """Whether a value called ``name`` is more than its number: named by someone, worked
        out by a formula, or used by one."""
        row = self.known.get(name)
        return row is not None and (not MARKED.match(name) or name in self.used_by_others
                                    or not NUMBER.match(row["formula"]))  # fmt: skip

    def tie(self, value: Any, home: str = "") -> str | None:
        """The FreeCAD expression of a number that carries an NX formula, else None.
        ``home``: the sketch object it is written in."""
        text = getattr(value, "formula", None)
        if not text or not any(self.telling(w) for w in words(text)):
            return None
        return self.said(text, float(value), home)

    def dimension(self, name: str, value: float, home: str) -> str | None:
        """The FreeCAD expression of the sketch dimension NX calls ``name``."""
        row = self.known.get(name)
        if row is None or NUMBER.match(row["formula"]):
            return None
        return self.said(row["formula"], value, home)

    def said(self, text: str, value: float, home: str) -> str | None:
        marks = len(self.cells), dict(self.aliases)
        try:
            made, found = self.read(text, home, False, 0)
            if abs(found - value) > 1e-6 * max(1.0, abs(value)):
                raise NoForm("it does not give NX's value")
        except (NoForm, SyntaxError, ValueError, OverflowError, ZeroDivisionError, RecursionError,
                MemoryError):  # fmt: skip
            del self.cells[marks[0] :]
            self.aliases = marks[1]
            self.kept += 1
            return None
        self.made += 1
        return made

    # -- reading -----------------------------------------------------------------------

    def read(self, text: str, home: str, in_sheet: bool, depth: int) -> tuple[str, float]:
        text = text.split("//", 1)[0].strip()
        if len(text) > MAX_TEXT or depth > MAX_DEPTH or "**" in text:
            raise NoForm("too long or deep")
        tree = ast.parse(text.replace("^", "**"), mode="eval")
        return self.node(tree.body, home, in_sheet, depth)

    def node(self, n: ast.expr, home: str, in_sheet: bool, depth: int) -> tuple[str, float]:
        def inner(child: ast.expr) -> tuple[str, float]:
            return self.node(child, home, in_sheet, depth)

        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            if isinstance(n.value, bool):
                raise NoForm("it is not arithmetic")
            return f"{float(n.value):.15g}", float(n.value)
        if isinstance(n, ast.Name):
            return self.name(n.id, home, in_sheet, depth)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            text, value = inner(n.operand)
            return (f"(0 - {text})", -value) if isinstance(n.op, ast.USub) else (text, value)
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            (a, x), (b, y) = inner(n.left), inner(n.right)
            if isinstance(n.op, ast.Pow) and (abs(y) > 9 or (x < 0 and y != int(y))):
                raise NoForm("a power")
            op = OPS[type(n.op)]
            value = {"+": lambda: x + y, "-": lambda: x - y, "*": lambda: x * y,
                     "/": lambda: x / y, "^": lambda: x**y}[op]()  # fmt: skip
            return f"({a} {op} {b})", float(value)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            return self.function(n.func.id.lower(), [inner(a) for a in n.args])
        raise NoForm("it is not arithmetic")

    @staticmethod
    def function(name: str, given: list[tuple[str, float]]) -> tuple[str, float]:
        texts, values = [t for t, _ in given], [v for _, v in given]
        if name == "pi" and not given:
            return "pi", math.pi
        if name in ("min", "max") and len(given) > 1:
            return f"{name}({'; '.join(texts)})", (min if name == "min" else max)(values)
        if len(given) == 1:
            if name in TURNS:
                return f"{name}({texts[0]} * 1 deg)", getattr(math, name)(math.radians(values[0]))
            if name == "sqrt":
                return f"sqrt({texts[0]})", math.sqrt(values[0])
            if name == "abs":
                return f"abs({texts[0]})", abs(values[0])
        raise NoForm(f"the function {name}")

    def on_sketch(self, name: str, depth: int = 0) -> bool:
        """Whether an expression rests on a sketch dimension."""
        if name in self.dims or name in self.pending:
            return True
        row = self.known.get(name)
        if row is None or depth > MAX_DEPTH:
            return False
        return any(self.on_sketch(w, depth + 1) for w in words(row["formula"]))

    def name(self, name: str, home: str, in_sheet: bool, depth: int) -> tuple[str, float]:
        row = self.known.get(name)
        if row is None or row["units"] not in UNITS:
            raise NoForm("a name of another kind")
        value = float(row["value"])
        if name in self.dims:
            sketch, unit = self.dims[name]
            where = "" if sketch == home else sketch
            return f"({where}.Constraints.{name} / 1 {unit})", value
        if name in self.pending:
            raise NoForm("a dimension of a later sketch")
        own = MARKED.match(name) and name not in self.used_by_others  # used here only
        if self.on_sketch(name) or own:
            return self.checked(name, row, home, in_sheet, depth)
        if name not in self.aliases:
            content, _ = self.checked(name, row, home, True, depth)
            alias = name if PLAIN_ALIAS.match(name) and name.lower() not in RESERVED else ""
            stem = "value_" + re.sub(r"\W", "_", name, flags=re.ASCII)
            alias, n = alias or stem, 1
            while alias in self.aliases.values():
                n += 1
                alias = f"{stem}_{n}"
            self.aliases[name] = alias
            self.cells.append((name, alias, content))
        alias = self.aliases[name]
        return alias if in_sheet else f"{self.sheet}.{alias}", value

    def checked(self, name: str, row: dict, home: str, in_sheet: bool, depth: int):
        text, value = self.read(row["formula"], home, in_sheet, depth + 1)
        if abs(value - row["value"]) > 1e-6 * max(1.0, abs(value)):
            raise NoForm(f"{name} has another value")
        return text, value
