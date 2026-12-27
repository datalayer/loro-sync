# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The `spreadsheet` kind: a workbook, in the schema of `@datalayer/cells`.

Root containers only (two peers creating one nested container at once would
race):

- `meta`, a LoroMap: ``{"kind": "spreadsheet", "schema": 1}``.
- `sheets`, a LoroMovableList of sheet ids, in tab order.
- `sheet:<id>`, a LoroMap: `name`, `frozen`, `dataSource`.
- `rows:<id>` and `cols:<id>`, a LoroMap each: the axis. Every index has an
  implicit id (`b` and the index in base 36) for which nothing is stored;
  the map holds only what an edit changed: an inserted row gets an id of its
  peer (`p<peer>-<counter>`) and an order key between its neighbours' keys,
  a deleted row is marked deleted.
- `cells:<id>`, a LoroMap keyed ``<rowId>.<colId>``: a plain value
  ``{"v": value}``, ``{"f": formula}`` or either with ``"s": style``. A
  formula is stored without its `=` and in id form: each reference names
  the ids of its column and row (``⟦$col|$row⟧``), so a row inserted above
  by another peer moves it, and a deleted one turns it into `#REF!`.
- `sizes-rows:<id>`, `sizes-cols:<id>`, `hidden-rows:<id>`,
  `hidden-cols:<id>`, `merges:<id>`, `charts:<id>`, `code:<id>`.

The workbook's clients own this schema: the server keeps the room's snapshot
and seeds nothing. `SpreadsheetModel` reads and edits a room the way they do:
the seed of an empty room, sheets, cells by A1 reference (values and
formulas), rows and columns inserted and deleted.

The seed is the same whoever writes it: the workbook's own sheet ids, root
containers of fixed names, cells under the implicit ids of their positions.
Two peers that seed one workbook in the same instant write the same thing;
only the list of sheets then names each sheet twice, which every reader
counts once and whoever may write repairs (`SpreadsheetModel.repair`).

A formula cell's result is computed by each client and is not in the room.
Here it is computed on demand by `FormulaEngine` (`spreadsheet_formulas.py`,
the `formulas` extra), and kept until a cell it reads changes.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from loro import LoroDoc, LoroMap, LoroMovableList

from ..protocol import KIND_SPREADSHEET, write_meta
from .document import _Batch

SHEETS_LIST = "sheets"

# The limits of a sheet, as the cells model's.
DEFAULT_LIMITS = {"rows": 1_048_576, "cols": 16_384}

# What an empty room starts from when its workbook is kept nowhere else: the
# cells model's new workbook, in the `.cells` format.
BLANK_WORKBOOK: Dict[str, Any] = {"version": 1, "sheets": [{"id": "s1", "name": "Sheet1", "rows": {}}]}

Value = Any  # int, float, str, bool, None, or {"error": code}
Position = Tuple[int, int]  # (row, column), 0-based

_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
_KEY_WIDTH = 5


###############################################################################
# The axis: ids in an order that concurrent edits cannot shift


def _base36(number: int) -> str:
    out = ""
    while True:
        number, digit = divmod(number, 36)
        out = _DIGITS[digit] + out
        if number == 0:
            return out


def implicit_id(index: int) -> str:
    """The id an index has before any edit names it."""
    return "b" + _base36(index)


def implicit_key(index: int) -> str:
    """The order key of an implicit id."""
    return "1" + _base36(index).rjust(_KEY_WIDTH, "0")


def implicit_index(axis_id: str) -> Optional[int]:
    """The index an implicit id names, or None for an inserted one."""
    if re.fullmatch(r"b[0-9a-z]+", axis_id) is None:
        return None
    return int(axis_id[1:], 36)


def _implicit_before(key: str) -> int:
    """How many implicit keys sort before a key."""
    if key[:1] == "0":
        return 0
    if key[:1] != "1":
        return 2**53 - 1
    head = key[1 : _KEY_WIDTH + 1].ljust(_KEY_WIDTH, "0")
    return int(head, 36) + (1 if len(key) > _KEY_WIDTH + 1 else 0)


def between(low: str, high: Optional[str]) -> str:
    """A key strictly between two others (no upper bound when `high` is
    None), and no prefix of `high`."""
    prefix = ""
    index = 0
    while True:
        digit_low = _DIGITS.index(low[index]) if index < len(low) else 0
        digit_high = _DIGITS.index(high[index]) if high is not None and index < len(high) else len(_DIGITS)
        if digit_low == digit_high:
            prefix += _DIGITS[digit_low]
            index += 1
            continue
        if digit_high - digit_low > 1:
            return prefix + _DIGITS[(digit_low + digit_high) // 2]
        return prefix + _DIGITS[digit_low] + between(low[index + 1 :], None)


def _suffix(peer: str, counter: int) -> str:
    """A key's suffix of its peer and counter: two keys never meet."""
    hashed = 7
    for character in peer:
        hashed = (hashed * 31 + ord(character)) % 36**4
    return _base36(hashed).rjust(4, "0") + _base36(counter).rjust(6, "0")


class AxisOrder:
    """The live order of an axis: its ids by position. The explicit entries
    of its map, sorted by key, among the untouched implicit ones."""

    def __init__(self, entries: Dict[str, Any], count: int):
        self.count = count
        explicit: List[Tuple[str, str]] = []
        touched: List[int] = []
        for axis_id, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            index = implicit_index(axis_id)
            if index is not None:
                touched.append(index)
            if not entry.get("deleted") and entry.get("key") is not None:
                explicit.append((entry["key"], axis_id))
        explicit.sort()
        self._explicit = explicit  # (key, id), by key
        self._touched = sorted(touched)
        self._position: Dict[str, int] = {}
        for rank, (key, axis_id) in enumerate(explicit):
            self._position[axis_id] = self._untouched_before(key) + rank

    def _touched_below(self, index: int) -> int:
        count = 0
        for each in self._touched:
            if each < index:
                count += 1
            else:
                break
        return count

    def _untouched_before(self, key: str) -> int:
        number = _implicit_before(key)
        return number - self._touched_below(number)

    def _untouched_at(self, rank: int) -> int:
        index = rank
        for each in self._touched:
            if each <= index:
                index += 1
            else:
                break
        return index

    def id_at(self, position: int) -> str:
        """The id at a live position."""
        if position < 0:
            raise IndexError(f"No position {position}")
        for rank, (key, axis_id) in enumerate(self._explicit):
            before = self._position[axis_id]
            if position < before:
                return implicit_id(self._untouched_at(position - rank))
            if position == before:
                return axis_id
        return implicit_id(self._untouched_at(position - len(self._explicit)))

    def position_of(self, axis_id: str) -> Optional[int]:
        """The live position of an id, or None when it is deleted."""
        found = self._position.get(axis_id)
        if found is not None:
            return found
        index = implicit_index(axis_id)
        if index is None or index in self._touched:
            return None
        key = implicit_key(index)
        rank = 0
        while rank < len(self._explicit) and self._explicit[rank][0] < key:
            rank += 1
        return index - self._touched_below(index) + rank

    def key_at(self, position: int) -> str:
        """The order key at a live position."""
        axis_id = self.id_at(position)
        for key, each in self._explicit:
            if each == axis_id:
                return key
        return implicit_key(implicit_index(axis_id))  # type: ignore[arg-type]


###############################################################################
# A1 references


def column_index(letters: str) -> int:
    """Column letters to an index: `A` is 0."""
    number = 0
    for character in letters.upper():
        number = number * 26 + (ord(character) - 64)
    return number - 1


def column_letters(index: int) -> str:
    out = ""
    number = index + 1
    while number > 0:
        number, remainder = divmod(number - 1, 26)
        out = chr(65 + remainder) + out
    return out


def cell_ref(row: int, column: int) -> str:
    """The A1 reference of a position: ``(0, 0)`` is ``A1``."""
    return f"{column_letters(column)}{row + 1}"


_CELL_REF = re.compile(r"\$?([A-Za-z]{1,3})\$?([0-9]{1,7})")


def parse_cell(ref: str) -> Position:
    """The position of an A1 reference: ``B3`` is ``(2, 1)``."""
    match = _CELL_REF.fullmatch(ref.strip())
    if match is None:
        raise ValueError(f"{ref!r} is not a cell reference such as B3")
    row = int(match[2]) - 1
    if row < 0:
        raise ValueError(f"{ref!r} is not a cell reference: rows start at 1")
    return row, column_index(match[1])


def parse_range(ref: str) -> Tuple[int, int, int, int]:
    """``(top, left, bottom, right)`` of ``A1:C4`` or of one cell."""
    first, _, second = ref.partition(":")
    top, left = parse_cell(first)
    bottom, right = parse_cell(second) if second else (top, left)
    return min(top, bottom), min(left, right), max(top, bottom), max(left, right)


def range_ref(top: int, left: int, bottom: int, right: int) -> str:
    return f"{cell_ref(top, left)}:{cell_ref(bottom, right)}"


###############################################################################
# Formulas: where their references are (the cells tokenizer's rules)

_ERRORS = (
    "#DIV/0!", "#REF!", "#NAME?", "#VALUE!", "#N/A", "#NUM!", "#NULL!",
    "#CYCLE!", "#BUSY!", "#SPILL!", "#ERROR!", "#GETTING_DATA",
)
_OPERATORS = ("<>", "<=", ">=", "+", "-", "*", "/", "^", "&", "=", "<", ">", "%", ":")
_CELL = re.compile(r"\$?[A-Za-z]{1,3}\$?[0-9]{1,7}")
_COLUMN = re.compile(r"\$?[A-Za-z]{1,3}(?=\s*:)")
_NUMBER = re.compile(r"[0-9]*(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?")
_ROW = re.compile(r"\$?[0-9]{1,7}(?=\s*:)")
_ROW_AFTER_COLON = re.compile(r"\$?[0-9]{1,7}(?![0-9.eE%A-Za-z(])")
_ABS_ROW = re.compile(r"\$[0-9]{1,7}")
_WORD = re.compile(r"[A-Za-z_\\][A-Za-z0-9_.\\]*")
_COLUMN_AFTER_COLON = re.compile(r"\$?[A-Za-z]{1,3}(?![A-Za-z0-9_(])")
_REFERENCE = re.compile(r"(\$?)([A-Za-z]{1,3})?(\$?)([0-9]{1,7})?")
# A reference in id form: ⟦$col|$row⟧, either part empty for whole rows or columns.
_ID_FORM = re.compile(r"⟦(\$?)([^|⟧]*)\|(\$?)([^⟧]*)⟧")
_SHEET_PREFIX = re.compile(r"(?:'((?:[^']|'')+)'|([A-Za-z_][A-Za-z0-9_.]*))!$")
_SHEET_BEFORE_REFERENCE = re.compile(r"(?:'((?:[^']|'')+)'|([A-Za-z_][A-Za-z0-9_.]*))!(?=⟦)")
_PLAIN_SHEET_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_GONE = re.compile(r"#REF!:[$A-Za-z0-9]+|[$A-Za-z0-9]+:#REF!|#REF!:#REF!")


def _match(pattern: "re.Pattern[str]", text: str, at: int) -> int:
    found = pattern.match(text, at)
    return -1 if found is None else len(found[0])


def _is_letter(character: str) -> bool:
    return "A" <= character <= "Z" or "a" <= character <= "z" or character in "_\\"


def _quoted_end(text: str, at: int, quote: str) -> int:
    index = at + 1
    while index < len(text):
        if text[index] == quote:
            if text[index + 1 : index + 2] == quote:
                index += 2
            else:
                return index + 1
        else:
            index += 1
    return index


def tokenize(text: str) -> List[Tuple[str, str]]:
    """A formula (without its `=`) as ``(kind, text)`` tokens. The kinds that
    matter here are `ref` (a cell, a column or a row of a reference), `sheet`
    (a sheet prefix), `whitespace` and `operator`; the rest is `other`."""
    tokens: List[Tuple[str, str]] = []
    index = 0

    def after_colon() -> bool:
        for kind, each in reversed(tokens):
            if kind == "whitespace":
                continue
            return kind == "operator" and each == ":"
        return False

    def push(kind: str, end: int) -> None:
        nonlocal index
        tokens.append((kind, text[index:end]))
        index = end

    while index < len(text):
        character = text[index]
        following = text[index + 1 : index + 2]
        if character.isspace():
            end = index + 1
            while end < len(text) and text[end].isspace():
                end += 1
            push("whitespace", end)
        elif character == '"':
            push("other", _quoted_end(text, index, '"'))
        elif character == "'":
            end = _quoted_end(text, index, "'")
            if text[end : end + 1] == "!":
                push("sheet", end + 1)
            else:
                push("other", end)
        elif character == "#":
            error = next((each for each in _ERRORS if text[index : index + len(each)].upper() == each), None)
            push("other", index + (len(error) if error else 1))
        elif character in "(){},;":
            push("other", index + 1)
        elif character.isdigit() and character.isascii() or (character == "." and following.isdigit()):
            row = _match(_ROW, text, index)
            if row >= 0:
                push("ref", index + row)
                continue
            if after_colon():
                row = _match(_ROW_AFTER_COLON, text, index)
                if row >= 0:
                    push("ref", index + row)
                    continue
            push("other", index + max(1, _match(_NUMBER, text, index)))
        elif character == "$" or _is_letter(character):
            cell = _match(_CELL, text, index)
            word = max(0, _match(_WORD, text, index))
            column = _match(_COLUMN, text, index)
            if word > 0 and text[index + word : index + word + 1] == "!":
                push("sheet", index + word + 1)
            elif cell >= 0 and cell >= word and text[index + cell : index + cell + 1] != "(":
                push("ref", index + cell)
            elif character == "$" and following.isdigit():
                push("ref", index + _match(_ABS_ROW, text, index))
            elif column >= 0 and (word == 0 or column >= word):
                push("ref", index + column)
            elif after_colon() and _match(_COLUMN_AFTER_COLON, text, index) >= 0:
                push("ref", index + _match(_COLUMN_AFTER_COLON, text, index))
            elif word > 0:
                push("other", index + word)
            else:
                push("other", index + 1)
        else:
            operator = next((each for each in _OPERATORS if text.startswith(each, index)), None)
            push("operator" if operator else "other", index + (len(operator) if operator else 1))
    return tokens


def _is_reference(text: str) -> bool:
    """Whether a text is one cell or one range, a sheet before it or not."""
    kinds = [kind for kind, each in tokenize(text) if kind != "whitespace" and not (kind == "operator" and each == ":")]
    return bool(kinds) and kinds.count("ref") in (1, 2) and all(kind in ("ref", "sheet") for kind in kinds)


###############################################################################
# Model


class SpreadsheetModel:
    """Read and edit a workbook held in a Loro document.

    Works on any LoroDoc of the `spreadsheet` kind: a `RoomClient`'s, or one
    loaded from a snapshot. Every edit is committed with the model's origin,
    which is what sends it to the room; group several in `with
    model.batch():` to send them as one update.

    A sheet is named by its id or by its name (names compare in any case).
    Cells are addressed by A1 reference, or by 0-based ``(row, column)``.
    """

    def __init__(
        self,
        doc: Optional[LoroDoc] = None,
        *,
        origin: str = "loro-sync",
        limits: Optional[Dict[str, int]] = None,
    ):
        self.doc = doc if doc is not None else LoroDoc()
        self.origin = origin
        self.limits = {**DEFAULT_LIMITS, **(limits or {})}
        self.peer = str(self.doc.peer_id)
        self._counter: Optional[int] = None
        self._batching = 0
        self._engine: Any = None

    # -- transactions

    def commit(self) -> None:
        if self._batching == 0:
            self.doc.set_next_commit_origin(self.origin)
            self.doc.commit()

    def batch(self) -> _Batch:
        """Group edits into one commit: ``with model.batch(): ...``."""
        return _Batch(self)

    # -- containers

    def _sheet_map(self, sheet: str) -> LoroMap:
        return self.doc.get_map(f"sheet:{sheet}")

    def _axis_map(self, sheet: str, axis: str) -> LoroMap:
        return self.doc.get_map(f"{axis}:{sheet}")

    def _cells(self, sheet: str) -> LoroMap:
        return self.doc.get_map(f"cells:{sheet}")

    def _order(self, sheet: str, axis: str) -> AxisOrder:
        return AxisOrder(self._axis_map(sheet, axis).get_value(), self.limits[axis])

    def _next(self) -> int:
        """A number no id or key of this peer has used in this document."""
        if self._counter is None:
            highest = -1
            prefix = f"p{self.peer}-"
            for sheet in self.sheet_ids():
                for axis in ("rows", "cols"):
                    for axis_id in self._axis_map(sheet, axis).keys():
                        if axis_id.startswith(prefix):
                            try:
                                highest = max(highest, int(axis_id[len(prefix) :], 36))
                            except ValueError:
                                pass
            self._counter = highest + 1
        number = self._counter
        self._counter += 1
        return number

    # -- sheets

    @property
    def seeded(self) -> bool:
        """Whether the room holds a workbook: False for one nobody seeded yet."""
        return len(self.doc.get_movable_list(SHEETS_LIST)) > 0

    def seed(self, workbook: Optional[Dict[str, Any]] = None) -> List[str]:
        """Write a workbook (the `.cells` format: ``{"version": 1, "sheets",
        "styles"?}``) into an empty room, with the room's `meta`: what the
        workbook's editor does when it is first in, operation for operation.
        Without a workbook, a blank one. Returns the ids of its sheets."""
        if self.seeded:
            raise ValueError("The room already holds a workbook")
        if workbook is None:
            workbook = BLANK_WORKBOOK
        sheets = workbook.get("sheets") if isinstance(workbook, dict) else None
        if not isinstance(sheets, list) or not sheets:
            raise ValueError("A workbook needs at least one sheet")
        ids: List[str] = []
        names: List[str] = []
        for sheet in sheets:
            if not isinstance(sheet, dict) or not isinstance(sheet.get("id"), str) or not sheet["id"]:
                raise ValueError("A sheet of a workbook needs an id")
            if not isinstance(sheet.get("name"), str) or not sheet["name"].strip():
                raise ValueError("A sheet needs a name")
            if sheet["id"] in ids or sheet["name"].lower() in names:
                raise ValueError(f"Two sheets are named or identified alike: {sheet['name']!r}")
            ids.append(sheet["id"])
            names.append(sheet["name"].lower())
        styles = workbook.get("styles") or [{}]
        write_meta(self.doc, KIND_SPREADSHEET)
        listed = self.doc.get_movable_list(SHEETS_LIST)
        # The sheets first: a formula of one names the others.
        for sheet in sheets:
            listed.push(sheet["id"])
            held = self._sheet_map(sheet["id"])
            held.insert("name", sheet["name"])
            held.insert("frozen", sheet.get("frozen") or {"rows": 0, "cols": 0})
        for sheet in sheets:
            self._seed_sheet(sheet, styles)
        self.commit()
        return ids

    def _seed_sheet(self, sheet: Dict[str, Any], styles: List[Any]) -> None:
        """A sheet of the `.cells` format into its containers: every index
        under its implicit id, every reference in id form."""
        sheet_id = sheet["id"]
        source = sheet.get("dataSource")
        if source is not None:
            self._sheet_map(sheet_id).insert(
                "dataSource",
                {
                    "id": source["id"],
                    "r": implicit_id(source["row"]),
                    "c": implicit_id(source["col"]),
                    "rows": source["rows"],
                    "cols": source["cols"],
                },
            )
        table = self._cells(sheet_id)
        for row, held in (sheet.get("rows") or {}).items():
            for column, cell in (held.get("cells") or {}).items():
                stored: Dict[str, Any] = {}
                if cell.get("f") is not None:
                    stored["f"] = self._to_id_form(cell["f"], sheet_id)
                elif "v" in cell:
                    stored["v"] = cell["v"]
                if cell.get("s"):
                    stored["s"] = styles[cell["s"]]
                table.insert(f"{implicit_id(int(row))}.{implicit_id(int(column))}", stored)
        for axis in ("rows", "cols"):
            sizes = self.doc.get_map(f"sizes-{axis}:{sheet_id}")
            for index, pixels in ((sheet.get("sizes") or {}).get(axis) or {}).items():
                sizes.insert(implicit_id(int(index)), pixels)
            hidden = self.doc.get_map(f"hidden-{axis}:{sheet_id}")
            for index in (sheet.get("hidden") or {}).get(axis) or []:
                hidden.insert(implicit_id(index), True)
        merges = self.doc.get_map(f"merges:{sheet_id}")
        for zone in sheet.get("merges") or []:
            corners = {
                "r0": implicit_id(zone["top"]),
                "c0": implicit_id(zone["left"]),
                "r1": implicit_id(zone["bottom"]),
                "c1": implicit_id(zone["right"]),
            }
            merges.insert(f"{corners['r0']}.{corners['c0']}", corners)
        charts = self.doc.get_map(f"charts:{sheet_id}")
        for chart in (sheet.get("charts") or {}).values():
            self._seed_chart(charts.insert_container(chart["id"], LoroMap()), chart, sheet_id)
        code = self.doc.get_map(f"code:{sheet_id}")
        for ref, held in (sheet.get("code") or {}).items():
            row, column = parse_cell(ref)
            code.insert(f"{implicit_id(row)}.{implicit_id(column)}", held)

    def _seed_chart(self, held: LoroMap, chart: Dict[str, Any], sheet_id: str) -> None:
        """A chart field by field, its anchor on ids, its series a movable
        list of references in id form."""
        for name in ("type", "variant", "title", "legend", "axes", "labels"):
            if chart.get(name) is not None:
                held.insert(name, chart[name])
        data = chart.get("data") or {}
        for name in ("by", "headers", "blanks"):
            if data.get(name) is not None:
                held.insert(name, data[name])
        anchor = chart["anchor"]
        if anchor.get("kind") != "absolute":

            def corner(at: Dict[str, Any]) -> Dict[str, Any]:
                return {"r": implicit_id(at["row"]), "c": implicit_id(at["col"]), "dx": at["dx"], "dy": at["dy"]}

            if anchor["kind"] == "cell":
                anchor = {"kind": "cell", "from": corner(anchor["from"]), "width": anchor["width"], "height": anchor["height"]}
            else:
                anchor = {"kind": "cells", "from": corner(anchor["from"]), "to": corner(anchor["to"])}
        held.insert("anchor", anchor)
        series = held.insert_container("series", LoroMovableList())
        for index, each in enumerate(data.get("series") or []):
            out: Dict[str, Any] = {"values": self._to_id_form(each["values"], sheet_id)}
            if each.get("name") is not None:
                # A name that is a reference is stored on ids; one that is text stays text.
                out["name"] = self._to_id_form(each["name"], sheet_id) if _is_reference(each["name"]) else each["name"]
            for name in ("categories", "x"):
                if each.get(name) is not None:
                    out[name] = self._to_id_form(each[name], sheet_id)
            for name in ("type", "axis", "color"):
                if each.get(name) is not None:
                    out[name] = each[name]
            series.insert(index, out)

    def repair(self) -> int:
        """A sheet id listed more than once (two peers seeding at once)
        keeps its first entry: the same entries dropped whoever does it.
        Returns how many were dropped."""
        listed = self.doc.get_movable_list(SHEETS_LIST)
        seen: set = set()
        extra: List[int] = []
        for index, each in enumerate(listed.get_value()):
            if each in seen:
                extra.append(index)
            else:
                seen.add(each)
        for index in reversed(extra):
            listed.delete(index, 1)
        if extra:
            self.commit()
        return len(extra)

    def sheet_ids(self) -> List[str]:
        """The ids of the sheets, in tab order."""
        ids = self.doc.get_movable_list(SHEETS_LIST).get_value()
        # An id listed twice (two peers putting one sheet back at once) is one sheet.
        return list(dict.fromkeys(each for each in ids if isinstance(each, str)))

    def sheet_name(self, sheet_id: str) -> str:
        name = self._sheet_map(sheet_id).get_value().get("name")
        return name if isinstance(name, str) else "Sheet1"

    def sheets(self) -> List[Dict[str, str]]:
        """The sheets, in tab order: ``[{"id", "name"}]``."""
        return [{"id": each, "name": self.sheet_name(each)} for each in self.sheet_ids()]

    def _sheet_by_name(self, name: str) -> Optional[str]:
        lowered = name.lower()
        for each in self.sheet_ids():
            if self.sheet_name(each).lower() == lowered:
                return each
        return None

    def sheet_id(self, sheet: Optional[str] = None) -> str:
        """The id of a sheet given by id or by name; the first sheet for None."""
        ids = self.sheet_ids()
        if not ids:
            raise ValueError("The room holds no workbook yet: seed it first")
        if sheet is None:
            return ids[0]
        if sheet in ids:
            return sheet
        found = self._sheet_by_name(sheet)
        if found is None:
            raise KeyError(f"No sheet {sheet!r}; the workbook has {', '.join(self.sheet_name(i) for i in ids)}")
        return found

    def add_sheet(self, name: str, index: Optional[int] = None) -> str:
        """Add an empty sheet; at the end by default. Returns its id."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A sheet needs a name")
        if self._sheet_by_name(name) is not None:
            raise ValueError(f"The workbook already has a sheet named {name!r}")
        ids = self.sheet_ids()
        number = 1
        while f"p{self.peer}-s{number}" in ids:
            number += 1
        sheet_id = f"p{self.peer}-s{number}"
        sheets = self.doc.get_movable_list(SHEETS_LIST)
        count = len(sheets)
        sheets.insert(count if index is None or not 0 <= index <= count else index, sheet_id)
        sheet = self._sheet_map(sheet_id)
        sheet.insert("name", name)
        sheet.insert("frozen", {"rows": 0, "cols": 0})
        self.commit()
        return sheet_id

    def rename_sheet(self, sheet: str, name: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A sheet needs a name")
        sheet_id = self.sheet_id(sheet)
        other = self._sheet_by_name(name)
        if other is not None and other != sheet_id:
            raise ValueError(f"The workbook already has a sheet named {name!r}")
        old = self.sheet_name(sheet_id)
        self._sheet_map(sheet_id).insert("name", name)
        self._rename_in_formulas(old, name)
        self.commit()

    def _rename_in_formulas(self, old: str, new: str) -> None:
        """The formulas that name a sheet name it by its new name: a sheet
        prefix is stored as text, before the reference's ids."""
        lowered = old.lower()
        quoted = new if _PLAIN_SHEET_NAME.fullmatch(new) else "'" + new.replace("'", "''") + "'"

        def renamed(match: "re.Match[str]") -> str:
            named = match[1].replace("''", "'") if match[1] is not None else match[2]
            return f"{quoted}!" if named.lower() == lowered else match[0]

        for each in self.sheet_ids():
            table = self._cells(each)
            for key, stored in table.get_value().items():
                if isinstance(stored, dict) and isinstance(stored.get("f"), str) and "!" in stored["f"]:
                    formula = _SHEET_BEFORE_REFERENCE.sub(renamed, stored["f"])
                    if formula != stored["f"]:
                        table.insert(key, {**stored, "f": formula})

    # -- formulas

    def _to_id_form(self, formula: str, sheet: str) -> str:
        """A formula as typed, its references in id form for the sheet it is on."""
        out = ""
        target = sheet
        orders: Dict[Tuple[str, str], AxisOrder] = {}

        def order(of: str, axis: str) -> AxisOrder:
            if (of, axis) not in orders:
                orders[(of, axis)] = self._order(of, axis)
            return orders[(of, axis)]

        for kind, text in tokenize(formula):
            if kind == "sheet":
                raw = text[:-1]
                name = raw[1:-1].replace("''", "'") if raw.startswith("'") else raw
                target = self._sheet_by_name(name) or sheet
                out += text
                continue
            if kind == "ref":
                match = _REFERENCE.fullmatch(text)
                if match is not None:
                    column = "" if match[2] is None else order(target, "cols").id_at(column_index(match[2]))
                    row = "" if match[4] is None else order(target, "rows").id_at(int(match[4]) - 1)
                    out += f"⟦{match[1]}{column}|{match[3]}{row}⟧"
                    continue
            if kind != "whitespace" and not (kind == "operator" and text == ":"):
                target = sheet
            out += text
        return out

    def _from_id_form(self, formula: str, sheet: str, orders: Dict[Tuple[str, str], AxisOrder]) -> str:
        """A formula in id form as A1 text at the current positions; a
        reference whose row or column is gone is `#REF!`."""

        def order(of: str, axis: str) -> AxisOrder:
            if (of, axis) not in orders:
                orders[(of, axis)] = self._order(of, axis)
            return orders[(of, axis)]

        out = ""
        last = 0
        previous = sheet
        for match in _ID_FORM.finditer(formula):
            before = formula[last : match.start()]
            out += before
            prefix = _SHEET_PREFIX.search(out)
            named = None if prefix is None else (prefix[1].replace("''", "'") if prefix[1] else prefix[2])
            if named is not None:
                target = self._sheet_by_name(named) or sheet
            elif before == ":":
                target = previous
            else:
                target = sheet
            previous = target
            column_absolute, column_id, row_absolute, row_id = match.groups()
            column = None if column_id == "" else order(target, "cols").position_of(column_id)
            row = None if row_id == "" else order(target, "rows").position_of(row_id)
            if (column_id != "" and column is None) or (row_id != "" and row is None):
                if prefix is not None:
                    out = out[: len(out) - len(prefix[0])]
                out += "#REF!"
            else:
                out += ("" if column is None else f"{column_absolute}{column_letters(column)}") + (
                    "" if row is None else f"{row_absolute}{row + 1}"
                )
            last = match.end()
        out += formula[last:]
        return _GONE.sub("#REF!", out)

    # -- reading cells

    def _positions(self, sheet_id: str) -> Dict[Position, Dict[str, Any]]:
        rows = self._order(sheet_id, "rows")
        columns = self._order(sheet_id, "cols")
        row_of: Dict[str, Optional[int]] = {}
        column_of: Dict[str, Optional[int]] = {}
        out: Dict[Position, Dict[str, Any]] = {}
        for key, stored in self._cells(sheet_id).get_value().items():
            if not isinstance(stored, dict) or ("v" not in stored and "f" not in stored):
                continue
            row_id, _, column_id = key.partition(".")
            if row_id not in row_of:
                row_of[row_id] = rows.position_of(row_id)
            if column_id not in column_of:
                column_of[column_id] = columns.position_of(column_id)
            row, column = row_of[row_id], column_of[column_id]
            if row is None or column is None or row >= self.limits["rows"] or column >= self.limits["cols"]:
                continue
            out[(row, column)] = stored
        return out

    def used_range(self, sheet: Optional[str] = None) -> Optional[str]:
        """The smallest range holding every cell with content, or None for an
        empty sheet."""
        cells = self._positions(self.sheet_id(sheet))
        if not cells:
            return None
        rows = [row for row, _ in cells]
        columns = [column for _, column in cells]
        return range_ref(min(rows), min(columns), max(rows), max(columns))

    @property
    def engine(self) -> Any:
        """The formula engine of this workbook, made when first asked for."""
        if self._engine is None:
            from .spreadsheet_formulas import FormulaEngine

            self._engine = FormulaEngine(self)
        return self._engine

    def read_range(self, sheet: Optional[str], ref: str, *, formulas: bool = True) -> List[List[Value]]:
        """The cells of a range, row by row. With `formulas`, a formula cell
        reads as typed (``"=SUM(A1:A3)"``); without, as its result, computed
        here (``{"error": "#DIV/0!"}`` for one that fails)."""
        sheet_id = self.sheet_id(sheet)
        top, left, bottom, right = parse_range(ref)
        self._check_inside(bottom, right)
        if not formulas:
            return self.engine.values(sheet_id, top, left, bottom, right)
        rows = self._order(sheet_id, "rows")
        columns = self._order(sheet_id, "cols")
        orders = {(sheet_id, "rows"): rows, (sheet_id, "cols"): columns}
        cells = self._cells(sheet_id)
        column_ids = [columns.id_at(column) for column in range(left, right + 1)]
        out: List[List[Value]] = []
        for row in range(top, bottom + 1):
            row_id = rows.id_at(row)
            line: List[Value] = []
            for column_id in column_ids:
                stored = getattr(cells.get(f"{row_id}.{column_id}"), "value", None)
                if not isinstance(stored, dict):
                    line.append(None)
                elif "f" in stored:
                    line.append("=" + self._from_id_form(stored["f"], sheet_id, orders))
                else:
                    line.append(stored.get("v"))
            out.append(line)
        return out

    def get_cell(self, sheet: Optional[str], ref: str, *, formulas: bool = True) -> Value:
        return self.read_range(sheet, ref, formulas=formulas)[0][0]

    def _check_inside(self, row: int, column: int) -> None:
        if row >= self.limits["rows"] or column >= self.limits["cols"]:
            raise IndexError(f"{cell_ref(row, column)} is outside the sheet")

    # -- writing cells

    def set_cells(self, sheet: Optional[str], cells: Dict[Any, Value]) -> int:
        """Write cells, given by A1 reference or by ``(row, column)``. A
        string starting with `=` is a formula; None empties the cell. A
        cell's style is kept. Returns how many cells were written."""
        sheet_id = self.sheet_id(sheet)
        rows = self._order(sheet_id, "rows")
        columns = self._order(sheet_id, "cols")
        table = self._cells(sheet_id)
        for where, value in cells.items():
            row, column = parse_cell(where) if isinstance(where, str) else where
            self._check_inside(row, column)
            key = f"{rows.id_at(row)}.{columns.id_at(column)}"
            stored = getattr(table.get(key), "value", None)
            kept = {"s": stored["s"]} if isinstance(stored, dict) and "s" in stored else {}
            if value is None or value == "":
                if kept:
                    table.insert(key, kept)
                elif stored is not None:
                    table.delete(key)
            elif isinstance(value, str) and value.startswith("=") and len(value) > 1:
                table.insert(key, {**kept, "f": self._to_id_form(value[1:], sheet_id)})
            elif isinstance(value, (str, bool, int, float)):
                table.insert(key, {**kept, "v": value})
            elif isinstance(value, dict) and set(value) == {"error"} and isinstance(value["error"], str):
                table.insert(key, {**kept, "v": value})
            else:
                raise ValueError(f"{value!r} is not a cell value (a number, a string, a boolean or null)")
        self.commit()
        return len(cells)

    def set_range(self, sheet: Optional[str], top_left: str, rows: List[List[Value]]) -> str:
        """Write rows of values from a top-left cell. Returns the range written."""
        if not rows or not all(isinstance(row, (list, tuple)) for row in rows):
            raise ValueError("Rows are lists of values")
        top, left = parse_cell(top_left)
        cells = {
            (top + offset_row, left + offset_column): value
            for offset_row, row in enumerate(rows)
            for offset_column, value in enumerate(row)
        }
        self.set_cells(sheet, cells)
        return range_ref(top, left, top + len(rows) - 1, left + max(len(row) for row in rows) - 1)

    # -- rows and columns

    def _insert(self, sheet: Optional[str], axis: str, at: int, count: int) -> List[str]:
        sheet_id = self.sheet_id(sheet)
        if count < 1 or at < 0 or at + count > self.limits[axis]:
            raise IndexError(f"Cannot insert {count} at position {at}")
        entries = self._axis_map(sheet_id, axis)
        order = AxisOrder(entries.get_value(), self.limits[axis])
        low = "" if at == 0 else order.key_at(at - 1)
        high = order.key_at(at)
        keys = []
        for _ in range(count):
            low = between(low, high) + _suffix(self.peer, self._next())
            keys.append(low)
        ids = []
        for key in keys:
            axis_id = f"p{self.peer}-{_base36(self._next())}"
            entries.insert(axis_id, {"key": key})
            ids.append(axis_id)
        self.commit()
        return ids

    def _delete(self, sheet: Optional[str], axis: str, at: int, count: int) -> List[str]:
        sheet_id = self.sheet_id(sheet)
        if count < 1 or at < 0 or at + count > self.limits[axis]:
            raise IndexError(f"Cannot delete {count} at position {at}")
        entries = self._axis_map(sheet_id, axis)
        current = entries.get_value()
        order = AxisOrder(current, self.limits[axis])
        ids = [order.id_at(at + offset) for offset in range(count)]
        self._shrink_merges(sheet_id, axis, order, at, count)
        for axis_id in ids:
            entry = current.get(axis_id)
            entries.insert(axis_id, {**(entry if isinstance(entry, dict) else {}), "deleted": True})
        self.commit()
        return ids

    def _shrink_merges(self, sheet_id: str, axis: str, order: AxisOrder, at: int, count: int) -> None:
        """A merge that loses a corner to a delete keeps what is left of it."""
        merges = self.doc.get_map(f"merges:{sheet_id}")
        first, last = ("r0", "r1") if axis == "rows" else ("c0", "c1")
        for key, corners in merges.get_value().items():
            if not isinstance(corners, dict):
                continue
            start, end = order.position_of(corners.get(first, "")), order.position_of(corners.get(last, ""))
            if start is None or end is None:
                continue
            low, high = min(start, end), max(start, end)
            if high < at or low >= at + count:
                continue
            left = [each for each in range(low, high + 1) if not at <= each < at + count]
            merges.delete(key)
            if not left:
                continue
            kept = {**corners, first: order.id_at(left[0]), last: order.id_at(left[-1])}
            if kept["r0"] == kept["r1"] and kept["c0"] == kept["c1"]:
                continue
            merges.insert(f"{kept['r0']}.{kept['c0']}", kept)

    def insert_rows(self, sheet: Optional[str], at: int, count: int = 1) -> List[str]:
        """Insert rows before the 0-based row `at`. Returns their ids."""
        return self._insert(sheet, "rows", at, count)

    def insert_columns(self, sheet: Optional[str], at: int, count: int = 1) -> List[str]:
        """Insert columns before the 0-based column `at`. Returns their ids."""
        return self._insert(sheet, "cols", at, count)

    def delete_rows(self, sheet: Optional[str], at: int, count: int = 1) -> List[str]:
        """Delete rows from the 0-based row `at`. Returns their ids."""
        return self._delete(sheet, "rows", at, count)

    def delete_columns(self, sheet: Optional[str], at: int, count: int = 1) -> List[str]:
        """Delete columns from the 0-based column `at`. Returns their ids."""
        return self._delete(sheet, "cols", at, count)

    # -- presence

    def selection(self, sheet: Optional[str], ref: str) -> Dict[str, Any]:
        """A range as a presence selection, in id form: what the workbook's
        clients publish and paint."""
        sheet_id = self.sheet_id(sheet)
        top, left, bottom, right = parse_range(ref)
        rows = self._order(sheet_id, "rows")
        columns = self._order(sheet_id, "cols")
        return {
            "sheet": sheet_id,
            "zones": [[rows.id_at(top), columns.id_at(left), rows.id_at(bottom), columns.id_at(right)]],
            "active": [rows.id_at(top), columns.id_at(left)],
        }


__all__ = [
    "AxisOrder",
    "BLANK_WORKBOOK",
    "DEFAULT_LIMITS",
    "SpreadsheetModel",
    "cell_ref",
    "column_index",
    "column_letters",
    "parse_cell",
    "parse_range",
    "range_ref",
    "tokenize",
]
