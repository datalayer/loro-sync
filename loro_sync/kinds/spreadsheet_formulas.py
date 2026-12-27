# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Formula results of a workbook, computed on demand.

A formula's result is not in the room: each client computes it. Here the
`formulas` library does (the `formulas` extra), one cell at a time:

- **Lazy.** Nothing is computed until a cell is read. Reading a formula cell
  computes it and the formula cells it reads, and nothing else of the sheet.
- **Kept.** A result is kept with the zones it read. A change to a cell
  drops the results that read it, and theirs in turn; a row or a column
  inserted or deleted, a sheet added or renamed, drop them all. What is
  dropped is computed again only when it is next read.
- **Compiled once.** A formula is compiled without its references: the
  formulas of a filled-down column are one compilation.
- **Bounded.** One read computes at most `MAX_EVALUATIONS` formulas and
  visits at most `MAX_VISITS` cells, and says so past that.

What differs from the workbook's editor: a formula that returns an array
reads as its first value (nothing spills); a whole column or row is read up
to its last cell with content; `INDIRECT`, `OFFSET`, and the functions that
need a cell's address rather than its value (`ROW`, `COLUMN`, `CELL`…) read
`#NAME?`, as any function the library does not know.
"""

from __future__ import annotations

import math
import re
import weakref
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from loro import ContainerID

from .spreadsheet import _ID_FORM, _SHEET_PREFIX, SHEETS_LIST, AxisOrder, range_ref

MISSING = 'Formula results need the `formulas` library: pip install "loro-sync[formulas]".'

# The most formulas one read computes, and the most cells it visits for them.
MAX_EVALUATIONS = 20_000
MAX_VISITS = 2_000_000
# A zone of at most this many cells is indexed cell by cell; a larger one as a zone.
SMALL_ZONE = 64
# A change of more cells than this in one update drops every result of the workbook.
BULK_CHANGE = 256
# The most zone checks one change makes before every result is dropped instead.
MAX_INVALIDATION = 100_000
MAX_COMPILED = 5_000

CYCLE = "#CYCLE!"
# Functions that make a reference, or whose answer is a cell's address and
# not its value: not computed here.
_BY_ADDRESS = re.compile(
    r"\b(?:INDIRECT|OFFSET|ROW|COLUMN|CELL|AREAS|SHEET|SHEETS|FORMULATEXT|ISFORMULA|ISREF)\s*\(", re.IGNORECASE
)
_PLACEHOLDER = re.compile(r"A([0-9]+)")

Cell = Tuple[str, str]  # (sheet id, cell key `<rowId>.<colId>`)
Position = Tuple[int, int]
# (sheet id, top, left, bottom, right, one cell); None for a reference that is gone.
Zone = Tuple[str, int, int, int, int, bool]

_LIBRARY: Any = None


class _Library:
    """The `formulas` library, loaded when a formula is first computed."""

    def __init__(self) -> None:
        try:
            import formulas
            import numpy
            import schedula
            from formulas.errors import FormulaError
            from formulas.tokens.function import Function
            from formulas.tokens.operand import XlError
        except ImportError as error:
            raise ValueError(MISSING) from error
        self.numpy = numpy
        self.parser = formulas.Parser()
        self.functions = set(formulas.get_functions())
        self.Function = Function
        self.FormulaError = FormulaError
        self.XlError = XlError
        self.EMPTY = schedula.EMPTY


def _library() -> _Library:
    global _LIBRARY
    if _LIBRARY is None:
        _LIBRARY = _Library()
    return _LIBRARY


class _Compiled:
    """A formula compiled without its references: `call` takes the value of
    each, in `order` (indexes into the formula's references)."""

    __slots__ = ("call", "order", "error")

    def __init__(self, call: Any = None, order: Tuple[int, ...] = (), error: Optional[str] = None):
        self.call = call
        self.order = order
        self.error = error


class _Frame:
    __slots__ = ("cell", "where", "formula", "waiting", "compiled", "zones", "cyclic")

    def __init__(self, cell: Cell, where: Position, formula: str):
        self.cell = cell
        self.where = where
        self.formula = formula
        self.waiting = False
        self.compiled: Optional[_Compiled] = None
        self.zones: Tuple[Optional[Zone], ...] = ()
        self.cyclic = False


class FormulaEngine:
    """The results of a `SpreadsheetModel`'s formulas, kept while they hold."""

    def __init__(self, model: Any):
        self.model = model
        self.evaluations = 0  # how many formulas were computed, in all
        self._compiled: Dict[str, _Compiled] = {}
        self._orders: Dict[Tuple[str, str], AxisOrder] = {}
        # Per sheet, its cells with content by position: (key, stored).
        self._grids: Dict[str, Dict[Position, Tuple[str, Dict[str, Any]]]] = {}
        self._results: Dict[Cell, Any] = {}
        self._where: Dict[Cell, Position] = {}
        self._zones: Dict[Cell, Tuple[Zone, ...]] = {}
        # Who reads what: cell by cell for small zones, zone by zone for the others.
        self._points: Dict[Tuple[str, int, int], Set[Cell]] = {}
        self._wide: Dict[str, Dict[Tuple[int, int, int, int], Set[Cell]]] = {}
        self._left = [0, 0]
        # The document holds the callback: it must not hold the engine.
        this = weakref.ref(self)

        def changed(event: Any) -> None:
            engine = this()
            if engine is None:
                return
            try:
                engine._on_change(event)
            except Exception:  # never into the import that told of the change
                engine.clear()

        self._subscription = model.doc.subscribe_root(changed)

    # -- what the document says

    def clear(self) -> None:
        """Drop every result and every reading of the document."""
        self._orders.clear()
        self._grids.clear()
        self._forget_all()

    def _forget_all(self) -> None:
        self._results.clear()
        self._where.clear()
        self._zones.clear()
        self._points.clear()
        self._wide.clear()

    def _order(self, sheet: str, axis: str) -> AxisOrder:
        order = self._orders.get((sheet, axis))
        if order is None:
            order = self._orders[(sheet, axis)] = self.model._order(sheet, axis)
        return order

    def _position(self, sheet: str, key: str) -> Optional[Position]:
        row_id, _, column_id = key.partition(".")
        row = self._order(sheet, "rows").position_of(row_id)
        column = self._order(sheet, "cols").position_of(column_id)
        if row is None or column is None or row >= self.model.limits["rows"] or column >= self.model.limits["cols"]:
            return None
        return row, column

    def _grid(self, sheet: str) -> Dict[Position, Tuple[str, Dict[str, Any]]]:
        grid = self._grids.get(sheet)
        if grid is None:
            grid = {}
            rows = self._order(sheet, "rows")
            columns = self._order(sheet, "cols")
            row_of: Dict[str, Optional[int]] = {}
            column_of: Dict[str, Optional[int]] = {}
            limits = self.model.limits
            for key, stored in self.model._cells(sheet).get_value().items():
                if not isinstance(stored, dict) or ("v" not in stored and "f" not in stored):
                    continue
                row_id, _, column_id = key.partition(".")
                if row_id not in row_of:
                    row_of[row_id] = rows.position_of(row_id)
                if column_id not in column_of:
                    column_of[column_id] = columns.position_of(column_id)
                row, column = row_of[row_id], column_of[column_id]
                if row is None or column is None or row >= limits["rows"] or column >= limits["cols"]:
                    continue
                grid[(row, column)] = (key, stored)
            self._grids[sheet] = grid
        return grid

    def _on_change(self, event: Any) -> None:
        for each in event.events:
            target = each.target
            if not isinstance(target, ContainerID.Root):
                continue
            kind, _, sheet = target.name.partition(":")
            if kind in ("rows", "cols", "sheet") or target.name == SHEETS_LIST:
                # Positions or names moved: every reading of the document is stale.
                self.clear()
                return
            if kind != "cells" or sheet not in self._grids:
                continue  # a sheet never read here: no result reads it
            updated = getattr(getattr(each.diff, "diff", None), "updated", None)
            if updated is None or len(updated) > BULK_CHANGE:
                self.clear()
                return
            grid = self._grids[sheet]
            for key, value in updated.items():
                stored = getattr(value, "value", None)
                position = self._position(sheet, key)
                self._forget((sheet, key))
                if position is None:
                    continue
                if isinstance(stored, dict) and ("v" in stored or "f" in stored):
                    grid[position] = (key, stored)
                else:
                    grid.pop(position, None)
                self._invalidate(sheet, position)

    # -- results kept, and dropped when what they read changes

    def _remember(self, cell: Cell, where: Position, value: Any, zones: Tuple[Optional[Zone], ...]) -> None:
        read = tuple(zone for zone in zones if zone is not None)
        self._results[cell] = value
        self._where[cell] = where
        self._zones[cell] = read
        for sheet, top, left, bottom, right, _ in read:
            if (bottom - top + 1) * (right - left + 1) <= SMALL_ZONE:
                for row in range(top, bottom + 1):
                    for column in range(left, right + 1):
                        self._points.setdefault((sheet, row, column), set()).add(cell)
            else:
                self._wide.setdefault(sheet, {}).setdefault((top, left, bottom, right), set()).add(cell)

    def _forget(self, cell: Cell) -> Optional[Position]:
        if cell not in self._results:
            return None
        del self._results[cell]
        for sheet, top, left, bottom, right, _ in self._zones.pop(cell):
            if (bottom - top + 1) * (right - left + 1) <= SMALL_ZONE:
                for row in range(top, bottom + 1):
                    for column in range(left, right + 1):
                        readers = self._points.get((sheet, row, column))
                        if readers is not None:
                            readers.discard(cell)
                            if not readers:
                                del self._points[(sheet, row, column)]
            else:
                wide = self._wide.get(sheet, {})
                readers = wide.get((top, left, bottom, right))
                if readers is not None:
                    readers.discard(cell)
                    if not readers:
                        del wide[(top, left, bottom, right)]
        return self._where.pop(cell)

    def _invalidate(self, sheet: str, position: Position) -> None:
        """Drop the results that read a cell, and those that read them."""
        stack = [(sheet, position[0], position[1])]
        checks = 0
        while stack:
            sheet, row, column = stack.pop()
            readers = list(self._points.get((sheet, row, column), ()))
            wide = self._wide.get(sheet)
            if wide:
                checks += len(wide)
                if checks > MAX_INVALIDATION:
                    self._forget_all()
                    return
                for (top, left, bottom, right), cells in wide.items():
                    if top <= row <= bottom and left <= column <= right:
                        readers.extend(cells)
            for cell in readers:
                where = self._forget(cell)
                if where is not None:
                    stack.append((cell[0], where[0], where[1]))

    # -- reading

    def used_range(self, sheet: str) -> Optional[str]:
        """The smallest range holding every cell with content of a sheet (by
        id), from the cells kept here: the document is not read again."""
        grid = self._grid(sheet)
        if not grid:
            return None
        rows = [row for row, _ in grid]
        columns = [column for _, column in grid]
        return range_ref(min(rows), min(columns), max(rows), max(columns))

    def values(
        self, sheet: str, top: int, left: int, bottom: int, right: int, *, formulas: bool = False
    ) -> List[List[Any]]:
        """The values of a zone of a sheet (by id), row by row: a formula
        cell as its result (``{"error": code}`` for one that fails). With
        `formulas`, a formula cell is ``{"formula", "value"}`` or
        ``{"formula", "error"}``."""
        self._left = [MAX_EVALUATIONS, MAX_VISITS]
        grid = self._grid(sheet)
        typed: Dict[Tuple[str, str], AxisOrder] = self._orders
        out: List[List[Any]] = []
        for row in range(top, bottom + 1):
            line: List[Any] = []
            for column in range(left, right + 1):
                held = grid.get((row, column))
                if held is None:
                    line.append(None)
                    continue
                key, stored = held
                if "f" not in stored:
                    line.append(stored.get("v"))
                    continue
                cell = (sheet, key)
                value = self._results[cell] if cell in self._results else self._evaluate(cell, (row, column), stored["f"])
                if not formulas:
                    line.append(value)
                    continue
                shown: Dict[str, Any] = {"formula": "=" + self.model._from_id_form(stored["f"], sheet, typed)}
                if isinstance(value, dict) and set(value) == {"error"}:
                    shown["error"] = value["error"]
                else:
                    shown["value"] = value
                line.append(shown)
            out.append(line)
        return out

    def value(self, sheet: str, row: int, column: int) -> Any:
        return self.values(sheet, row, column, row, column)[0][0]

    def _spend(self, evaluations: int = 0, visits: int = 0) -> None:
        self._left[0] -= evaluations
        self._left[1] -= visits
        if self._left[0] < 0 or self._left[1] < 0:
            raise ValueError(
                "These cells read more formulas or more cells than one read computes "
                f"({MAX_EVALUATIONS} formulas, {MAX_VISITS} cells): read a smaller range."
            )

    # -- a formula, without its references

    def _plan(self, sheet: str, formula: str) -> Tuple[_Compiled, Tuple[Optional[Zone], ...]]:
        """A stored formula as what to call and the zones to call it with."""
        parts: List[str] = ["="]
        ends: List[List[Any]] = []  # per reference: [sheet id or None, first ids, second ids or None]
        last = 0
        for match in _ID_FORM.finditer(formula):
            before = formula[last : match.start()]
            last = match.end()
            ids = (match[2], match[4])
            if before == ":" and ends and parts[-1] is None:
                ends[-1][2] = ids  # the second end of a range
                continue
            target: Optional[str] = sheet
            prefix = _SHEET_PREFIX.search(before)
            if prefix is not None:
                named = prefix[1].replace("''", "'") if prefix[1] else prefix[2]
                target = self.model._sheet_by_name(named)
                before = before[: len(before) - len(prefix[0])]
            parts.append(before)
            parts.append(None)  # type: ignore[arg-type]
            ends.append([target, ids, None])
        parts.append(formula[last:])
        zones = tuple(self._zone(*each) for each in ends)
        text = ""
        at = 0
        for part in parts:
            if part is not None:
                text += part
                continue
            zone = zones[at]
            if zone is None:
                text += "#REF!"
            elif zone[5]:
                text += f"A{2 * at + 1}"
            else:
                text += f"A{2 * at + 1}:A{2 * at + 2}"
            at += 1
        compiled = self._compile(text)
        if any(index >= len(zones) for index in compiled.order):
            # The library found a reference that is none of the formula's.
            compiled = _Compiled(error="#ERROR!")
        return compiled, zones

    def _zone(self, sheet: Optional[str], first: Tuple[str, str], second: Optional[Tuple[str, str]]) -> Optional[Zone]:
        if sheet is None:
            return None
        limits = self.model.limits
        rows: List[int] = []
        columns: List[int] = []
        for column_id, row_id in (first,) if second is None else (first, second):
            if column_id == "":
                columns += [0, limits["cols"] - 1]
            else:
                column = self._order(sheet, "cols").position_of(column_id)
                if column is None:
                    return None
                columns.append(column)
            if row_id == "":
                rows += [0, limits["rows"] - 1]
            else:
                row = self._order(sheet, "rows").position_of(row_id)
                if row is None:
                    return None
                rows.append(row)
        one = second is None and first[0] != "" and first[1] != ""
        return sheet, min(rows), min(columns), max(rows), max(columns), one

    def _compile(self, text: str) -> _Compiled:
        compiled = self._compiled.get(text)
        if compiled is not None:
            return compiled
        library = _library()
        try:
            tokens, builder = library.parser.ast(text)
            names = {token.name.upper() for token in tokens if isinstance(token, library.Function)}
            if _BY_ADDRESS.search(text) or not names <= library.functions:
                compiled = _Compiled(error="#NAME?")
            else:
                call = builder.compile()
                order = []
                for name in call.inputs:
                    found = _PLACEHOLDER.match(name)
                    if found is None:
                        raise library.FormulaError(name)
                    order.append((int(found[1]) - 1) // 2)
                compiled = _Compiled(call, tuple(order))
        except library.FormulaError:
            compiled = _Compiled(error="#ERROR!")
        except Exception:  # what the library cannot build is a formula that fails, not a crash
            compiled = _Compiled(error="#ERROR!")
        if len(self._compiled) >= MAX_COMPILED:
            self._compiled.clear()
        self._compiled[text] = compiled
        return compiled

    # -- computing

    def _within(self, zone: Zone) -> Iterator[Tuple[Position, Tuple[str, Dict[str, Any]]]]:
        """The cells with content of a zone."""
        sheet, top, left, bottom, right, _ = zone
        grid = self._grid(sheet)
        area = (bottom - top + 1) * (right - left + 1)
        if area <= 4 * len(grid):
            self._spend(visits=area)
            for row in range(top, bottom + 1):
                for column in range(left, right + 1):
                    held = grid.get((row, column))
                    if held is not None:
                        yield (row, column), held
        else:
            self._spend(visits=len(grid))
            for (row, column), held in grid.items():
                if top <= row <= bottom and left <= column <= right:
                    yield (row, column), held

    def _evaluate(self, cell: Cell, where: Position, formula: str) -> Any:
        """Compute a formula cell and the formula cells it reads, each once,
        without recursion: a chain as long as a column is no deeper a stack."""
        stack = [_Frame(cell, where, formula)]
        waiting: Set[Cell] = set()
        while stack:
            frame = stack[-1]
            if not frame.waiting:
                if frame.cell in self._results:
                    stack.pop()
                    continue
                self._spend(evaluations=1)
                frame.compiled, frame.zones = self._plan(frame.cell[0], frame.formula)
                frame.waiting = True
                waiting.add(frame.cell)
                if frame.compiled.error is None:
                    self._expand(frame, stack, waiting)
                continue
            stack.pop()
            waiting.discard(frame.cell)
            value = {"error": CYCLE} if frame.cyclic else self._compute(frame)
            self.evaluations += 1
            self._remember(frame.cell, frame.where, value, frame.zones)
        return self._results[cell]

    def _expand(self, frame: _Frame, stack: List[_Frame], waiting: Set[Cell]) -> None:
        """Queue the formula cells a formula reads that have no result yet."""
        for zone in frame.zones:
            if zone is None:
                continue
            for position, (key, stored) in self._within(zone):
                if "f" not in stored:
                    continue
                read = (zone[0], key)
                if read in self._results:
                    continue
                if read not in waiting:
                    stack.append(_Frame(read, position, stored["f"]))
                    continue
                # It reads a cell that is waiting for it: all between them are a cycle.
                for index in range(len(stack) - 1, -1, -1):
                    if stack[index].waiting:
                        stack[index].cyclic = True
                        if stack[index].cell == read:
                            break

    def _compute(self, frame: _Frame) -> Any:
        compiled = frame.compiled
        assert compiled is not None
        if compiled.error is not None:
            return {"error": compiled.error}
        library = _library()
        arguments = []
        for index in compiled.order:
            zone = frame.zones[index]
            assert zone is not None
            arguments.append(self._argument(zone, library))
        try:
            return self._result(compiled.call(*arguments), library)
        except NotImplementedError:
            return {"error": "#NAME?"}
        except Exception as error:
            unknown = any(isinstance(each, NotImplementedError) for each in error.args)
            return {"error": "#NAME?" if unknown else "#VALUE!"}

    def _argument(self, zone: Zone, library: _Library) -> Any:
        sheet, top, left, bottom, right, one = zone
        if one:
            return self._given(sheet, self._grid(sheet).get((top, left)), library)
        found = [(position, self._given(sheet, held, library)) for position, held in self._within(zone)]
        # A whole column or row is read up to its last cell with content.
        height = min(bottom, max((row for (row, _), _ in found), default=top)) - top + 1
        width = min(right, max((column for (_, column), _ in found), default=left)) - left + 1
        values = library.numpy.full((height, width), library.EMPTY, dtype=object)
        for (row, column), value in found:
            values[row - top, column - left] = value
        return values

    def _given(self, sheet: str, held: Optional[Tuple[str, Dict[str, Any]]], library: _Library) -> Any:
        """A cell's value as the library takes it."""
        if held is None:
            return library.EMPTY
        key, stored = held
        value = self._results.get((sheet, key), {"error": CYCLE}) if "f" in stored else stored.get("v")
        if value is None:
            return library.EMPTY
        if isinstance(value, dict):
            return library.XlError(str(value.get("error") or "#VALUE!"))
        return value

    @staticmethod
    def _result(value: Any, library: _Library) -> Any:
        """What the library answers as a cell value."""
        if isinstance(value, library.numpy.ndarray):
            value = value.flat[0] if value.size else None
        if value is None or value is library.EMPTY:
            return 0
        if isinstance(value, library.XlError):
            return {"error": str(value)}
        if isinstance(value, (bool, library.numpy.bool_)):
            return bool(value)
        if isinstance(value, (int, library.numpy.integer)):
            return int(value)
        if isinstance(value, (float, library.numpy.floating)):
            number = float(value)
            if math.isnan(number) or math.isinf(number):
                return {"error": "#NUM!"}
            return int(number) if number.is_integer() and abs(number) < 2**53 else number
        return str(value)


__all__ = ["MAX_EVALUATIONS", "MAX_VISITS", "MISSING", "FormulaEngine"]
