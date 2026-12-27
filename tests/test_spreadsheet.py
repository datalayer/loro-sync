# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The spreadsheet model, against the schema of the cells binding."""

import random

import pytest
from loro import ExportMode, LoroDoc

from loro_sync import protocol
from loro_sync.kinds.spreadsheet import (
    AxisOrder,
    SpreadsheetModel,
    between,
    cell_ref,
    column_index,
    column_letters,
    implicit_id,
    implicit_key,
    parse_cell,
    parse_range,
    tokenize,
)


def workbook() -> SpreadsheetModel:
    """A room as the cells binding seeds it: the ids are a model's (`s1`),
    the cells keyed by implicit row and column ids."""
    doc = LoroDoc()
    protocol.write_meta(doc, "spreadsheet")
    doc.get_movable_list("sheets").push("s1")
    doc.get_movable_list("sheets").push("s2")
    for sheet, name in (("s1", "Sheet1"), ("s2", "Other data")):
        doc.get_map(f"sheet:{sheet}").insert("name", name)
        doc.get_map(f"sheet:{sheet}").insert("frozen", {"rows": 0, "cols": 0})
    cells = doc.get_map("cells:s1")
    cells.insert("b0.b0", {"v": "Item"})
    cells.insert("b0.b1", {"v": "Price", "s": {"bold": True}})
    cells.insert("b1.b0", {"v": "Tea"})
    cells.insert("b1.b1", {"v": 3.5})
    cells.insert("b2.b0", {"v": "Coffee"})
    cells.insert("b2.b1", {"v": 4})
    cells.insert("b3.b1", {"f": "SUM(⟦b1|b1⟧:⟦b1|b2⟧)"})  # =SUM(B2:B3)
    cells.insert("b3.b2", {"f": "'Other data'!⟦$b0|$b0⟧*2"})  # ='Other data'!$A$1*2
    cells.insert("b9.b9", {"s": {"fill": "red"}})  # a style and nothing else: no content
    doc.get_map("cells:s2").insert("b0.b0", {"v": 21})
    doc.commit()
    return SpreadsheetModel(doc)


def stored(model: SpreadsheetModel, sheet: str = "s1") -> dict:
    return model.doc.get_map(f"cells:{sheet}").get_value()


def test_sheets_and_cells_read_by_a1_reference():
    model = workbook()
    assert model.seeded
    assert model.sheets() == [{"id": "s1", "name": "Sheet1"}, {"id": "s2", "name": "Other data"}]
    assert model.sheet_id() == "s1" and model.sheet_id("other DATA") == "s2" and model.sheet_id("s2") == "s2"
    with pytest.raises(KeyError, match="No sheet"):
        model.sheet_id("Nope")
    assert model.used_range() == "A1:C4" and model.used_range("s2") == "A1:A1"
    assert model.read_range(None, "A1:C4") == [
        ["Item", "Price", None],
        ["Tea", 3.5, None],
        ["Coffee", 4, None],
        [None, "=SUM(B2:B3)", "='Other data'!$A$1*2"],
    ]
    # Without formulas: a formula cell as its result.
    pytest.importorskip("formulas")
    assert model.read_range("Sheet1", "B3:C4", formulas=False) == [[4, None], [7.5, 42]]
    assert model.get_cell("s1", "b2") == 3.5 and model.get_cell("s2", "A1") == 21
    assert model.read_range(None, "J10") == [[None]]


def test_cells_are_written_as_the_binding_stores_them():
    model = workbook()
    assert model.set_range(None, "A5", [["Total", "=B4*2", True], [None, 12, "=Other data!A1"]]) == "A5:C6"
    cells = stored(model)
    assert cells["b4.b0"] == {"v": "Total"} and cells["b4.b2"] == {"v": True} and cells["b5.b1"] == {"v": 12}
    # A formula: without its `=`, its references by the ids of column and row.
    assert cells["b4.b1"] == {"f": "⟦b1|b3⟧*2"}
    assert model.get_cell(None, "B5") == "=B4*2"
    # A style is kept under a new value, and under an emptied cell.
    model.set_cells(None, {"B1": "Cost", "J10": 7})
    assert stored(model)["b0.b1"] == {"s": {"bold": True}, "v": "Cost"}
    assert stored(model)["b9.b9"] == {"s": {"fill": "red"}, "v": 7}
    model.set_cells(None, {"J10": None, "A2": None, (2, 0): ""})
    assert stored(model)["b9.b9"] == {"s": {"fill": "red"}}
    assert "b1.b0" not in stored(model) and "b2.b0" not in stored(model)
    # Absolute references, ranges, whole columns and rows, another sheet.
    model.set_cells(None, {"E1": "=SUM($A$1:B2)+SUM(A:A)+SUM(1:2)+s2!A1+LOG10(A1)"})
    assert stored(model)["b0.b4"]["f"] == (
        "SUM(⟦$b0|$b0⟧:⟦b1|b1⟧)+SUM(⟦b0|⟧:⟦b0|⟧)+SUM(⟦|b0⟧:⟦|b1⟧)+s2!⟦b0|b0⟧+LOG10(⟦b0|b0⟧)"
    )
    assert model.get_cell(None, "E1") == "=SUM($A$1:B2)+SUM(A:A)+SUM(1:2)+s2!A1+LOG10(A1)"
    with pytest.raises(ValueError, match="not a cell value"):
        model.set_cells(None, {"A1": [1]})
    with pytest.raises(ValueError, match="not a cell reference"):
        model.set_cells(None, {"1A": 1})


def test_rows_inserted_move_the_cells_and_the_formulas_below():
    model = workbook()
    (row_id,) = model.insert_rows(None, 2)
    assert row_id.startswith(f"p{model.peer}-")
    assert model.read_range(None, "A1:B5") == [
        ["Item", "Price"],
        ["Tea", 3.5],
        [None, None],
        ["Coffee", 4],
        [None, "=SUM(B2:B4)"],
    ]
    # Nothing but the axis map changed: the cells are where their ids are.
    assert stored(model)["b2.b1"] == {"v": 4}
    entry = model.doc.get_map("rows:s1").get_value()[row_id]
    assert implicit_key(1) < entry["key"] < implicit_key(2)
    model.set_cells(None, {"A3": "Milk"})
    assert stored(model)[f"{row_id}.b0"] == {"v": "Milk"}
    # Above the first row, and several at once, in order.
    first, second = model.insert_rows(None, 0, 2)
    keys = model.doc.get_map("rows:s1").get_value()
    assert keys[first]["key"] < keys[second]["key"] < implicit_key(0)
    assert model.get_cell(None, "A3") == "Item" and model.get_cell(None, "B7") == "=SUM(B4:B6)"


def test_rows_deleted_take_their_cells_and_break_the_formulas_naming_them():
    model = workbook()
    assert model.delete_rows(None, 1) == ["b1"]
    assert model.doc.get_map("rows:s1").get_value() == {"b1": {"deleted": True}}
    assert model.read_range(None, "A1:B3") == [["Item", "Price"], ["Coffee", 4], [None, "=SUM(#REF!)"]]
    assert model.used_range() == "A1:C3"
    # An inserted row deleted keeps its key and is gone.
    (row_id,) = model.insert_rows(None, 1)
    model.set_cells(None, {"A2": "kept?"})
    model.delete_rows(None, 1)
    assert model.doc.get_map("rows:s1").get_value()[row_id]["deleted"] is True
    assert model.get_cell(None, "A2") == "Coffee"


def test_columns_are_inserted_and_deleted_like_rows():
    model = workbook()
    model.insert_columns(None, 1, 2)
    assert model.read_range(None, "A1:D2") == [["Item", None, None, "Price"], ["Tea", None, None, 3.5]]
    assert model.get_cell(None, "D4") == "=SUM(D2:D3)"
    model.delete_columns(None, 0, 3)
    assert model.read_range(None, "A1:A4") == [["Price"], [3.5], [4], ["=SUM(A2:A3)"]]
    assert model.get_cell(None, "B4") == "=#REF!*2" or model.get_cell(None, "B4") == "='Other data'!$A$1*2"


def test_two_peers_inserting_at_one_place_keep_both_rows_in_one_order():
    one = workbook()
    two = SpreadsheetModel(LoroDoc())
    two.doc.import_(one.doc.export(ExportMode.Snapshot()))
    (a,) = one.insert_rows(None, 1)
    (b,) = two.insert_rows(None, 1)
    one.set_cells(None, {"A2": "from one"})
    two.set_cells(None, {"A2": "from two"})
    one.doc.import_(two.doc.export(ExportMode.Snapshot()))
    two.doc.import_(one.doc.export(ExportMode.Snapshot()))
    rows = one.read_range(None, "A1:A4")
    assert rows == two.read_range(None, "A1:A4")
    assert sorted(row[0] for row in rows[1:3]) == ["from one", "from two"] and rows[3] == ["Tea"]


def test_a_merge_that_loses_a_corner_keeps_what_is_left():
    model = workbook()
    merges = model.doc.get_map("merges:s1")
    merges.insert("b1.b0", {"r0": "b1", "c0": "b0", "r1": "b3", "c1": "b1"})  # A2:B4
    merges.insert("b5.b0", {"r0": "b5", "c0": "b0", "r1": "b6", "c1": "b0"})  # A6:A7
    model.doc.commit()
    model.delete_rows(None, 1)
    assert merges.get_value()["b2.b0"] == {"r0": "b2", "c0": "b0", "r1": "b3", "c1": "b1"}
    assert "b1.b0" not in merges.get_value()
    # One row left of a one-column merge: no merge any more.
    model.delete_rows(None, 4)
    assert "b5.b0" not in merges.get_value() and len(merges.get_value()) == 1


def test_sheets_are_added_and_renamed():
    model = workbook()
    sheet = model.add_sheet("Budget")
    assert sheet == f"p{model.peer}-s1" and model.sheets()[-1] == {"id": sheet, "name": "Budget"}
    assert model.doc.get_map(f"sheet:{sheet}").get_value() == {"name": "Budget", "frozen": {"rows": 0, "cols": 0}}
    assert model.add_sheet("First", 0) == f"p{model.peer}-s2" and model.sheet_ids()[0] == f"p{model.peer}-s2"
    with pytest.raises(ValueError, match="already has a sheet"):
        model.add_sheet("budget")
    # A formula names a sheet by its name: it follows the rename.
    model.rename_sheet("Other data", "Data")
    assert model.sheet_name("s2") == "Data"
    assert model.get_cell("s1", "C4") == "=Data!$A$1*2"
    model.rename_sheet("Data", "Q3 data")
    assert model.get_cell("s1", "C4") == "='Q3 data'!$A$1*2"
    with pytest.raises(ValueError, match="already has a sheet"):
        model.rename_sheet("Budget", "sheet1")


def test_an_empty_room_is_seeded_once():
    model = SpreadsheetModel()
    assert not model.seeded and model.sheets() == []
    with pytest.raises(ValueError, match="no workbook yet"):
        model.sheet_id()
    (sheet,) = model.seed()
    assert model.sheets() == [{"id": sheet, "name": "Sheet1"}] and protocol.read_kind(model.doc) == "spreadsheet"
    assert model.used_range() is None
    with pytest.raises(ValueError, match="already holds"):
        model.seed()


def test_an_edit_is_one_commit():
    model = workbook()
    updates = []
    subscription = model.doc.subscribe_local_update(lambda update: updates.append(update) or True)
    model.set_range(None, "A10", [[1, 2, 3], [4, 5, "=A10"]])
    model.insert_rows(None, 0, 3)
    with model.batch():
        model.delete_columns(None, 0)
        model.set_cells(None, {"A1": 1})
    assert len(updates) == 3
    subscription.unsubscribe()


def test_a_selection_is_in_id_form():
    model = workbook()
    model.insert_rows(None, 1)
    selection = model.selection(None, "B2:C3")
    inserted = [each for each in model.doc.get_map("rows:s1").get_value()][0]
    assert selection == {"sheet": "s1", "zones": [[inserted, "b1", "b1", "b2"]], "active": [inserted, "b1"]}


def test_references():
    assert [column_letters(each) for each in (0, 25, 26, 701, 702)] == ["A", "Z", "AA", "ZZ", "AAA"]
    assert [column_index(each) for each in ("A", "z", "AA", "ZZ", "AAA")] == [0, 25, 26, 701, 702]
    assert parse_cell("$C$7") == (6, 2) and cell_ref(6, 2) == "C7"
    assert parse_range("C4:A1") == (0, 0, 3, 2) and parse_range("B2") == (1, 1, 1, 1)
    with pytest.raises(ValueError):
        parse_cell("A0")


def test_the_tokenizer_finds_references_and_nothing_else():
    def references(formula):
        return [text for kind, text in tokenize(formula) if kind in ("ref", "sheet")]

    assert references("SUM(A1:B2)+$C$3") == ["A1", "B2", "$C$3"]
    assert references("Sheet2!D4+'My sheet'!A1") == ["Sheet2!", "D4", "'My sheet'!", "A1"]
    assert references('"A1"&A2') == ["A2"]
    assert references("A:A+1:3+$B:$C+$2:$4") == ["A", "A", "1", "3", "$B", "$C", "$2", "$4"]
    assert references("LOG10(5)+ABC1+A1B+TRUE+1.5e3") == ["ABC1"]
    assert references("rate*2+#REF!") == []
    assert "".join(text for _, text in tokenize("IF(A1>=2, \"x\", {1,2;3,4})")) == 'IF(A1>=2, "x", {1,2;3,4})'


def test_keys_between_two_others():
    assert implicit_id(37) == "b11" and implicit_key(37) == "100011"
    low, high = implicit_key(4), implicit_key(5)
    key = low
    for _ in range(50):
        key = between(key, high)
        assert low < key < high and not high.startswith(key)
    assert "" < between("", implicit_key(0)) < implicit_key(0)
    assert between(implicit_key(3), None) > implicit_key(3)


def test_the_axis_order_agrees_with_the_cells_package():
    live = pytest.importorskip("datalayer_cells.live")
    generator = random.Random(7)
    for _ in range(200):
        entries = {}
        for index in generator.sample(range(40), generator.randint(0, 8)):
            at = generator.randint(0, 30)
            entries[implicit_id(index)] = generator.choice(
                [{"deleted": True}, {"key": between(implicit_key(at), implicit_key(at + 1)) + f"zz{index}"}]
            )
        for number in range(generator.randint(0, 6)):
            at = generator.randint(0, 30)
            entry = {"key": between(implicit_key(at), implicit_key(at + 1)) + f"000{number}"}
            if generator.random() < 0.2:
                entry["deleted"] = True
            entries[f"p9-{number}"] = entry
        mine, theirs = AxisOrder(entries, 1000), live.AxisOrder(entries, 1000)
        ids = [mine.id_at(position) for position in range(60)]
        assert ids == [theirs.id_at(position) for position in range(60)]
        assert len(set(ids)) == 60
        assert [mine.position_of(each) for each in ids] == list(range(60))
        for each in entries:
            assert mine.position_of(each) == theirs.position_of(each)
