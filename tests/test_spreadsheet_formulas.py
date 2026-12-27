# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Formula results: computed when read, kept until what they read changes."""

import pytest

pytest.importorskip("formulas")

from loro import ExportMode, LoroDoc  # noqa: E402

from loro_sync.kinds import spreadsheet_formulas  # noqa: E402
from loro_sync.kinds.spreadsheet import SpreadsheetModel  # noqa: E402

WORKBOOK = {
    "version": 1,
    "sheets": [
        {"id": "s1", "name": "Sheet1", "rows": {}},
        {"id": "s2", "name": "Other data", "rows": {"0": {"cells": {"0": {"v": 21}, "1": {"f": "A1/3"}}}}},
    ],
}


def workbook(rows=None) -> SpreadsheetModel:
    model = SpreadsheetModel()
    model.seed(WORKBOOK)
    if rows:
        model.set_range(None, "A1", rows)
    return model


def values(model, ref, sheet=None):
    return model.read_range(sheet, ref, formulas=False)


def test_arithmetic_text_and_logic():
    model = workbook([[2, 3, "=A1+B1*2", "=(A1+B1)/4", "=A1^B1-1", '=A1&"-"&B1', '=IF(A1<B1,"less","more")', "=A1>B1"]])
    assert values(model, "A1:H1") == [[2, 3, 8, 1.25, 7, "2-3", "less", False]]
    # An empty cell counts for nothing, and a formula that reads one is a number.
    assert values(model, "A2:B2") == [[None, None]]
    model.set_cells(None, {"A3": "=A2+1", "B3": "=Z99"})
    assert values(model, "A3:B3") == [[1, 0]]


def test_ranges_read_values_and_other_formulas():
    model = workbook([[1, "=A1*10"], [2, "=A2*10"], [3, "=A3*10"], ["=SUM(A1:A3)", "=SUM(B1:B3)"], ["=AVERAGE(A1:B3)", "=MAX(A:A)"]])
    assert values(model, "A4:B5") == [[6, 60], [11, 11]]
    # A whole column that holds the formula itself is a cycle.
    model.set_cells(None, {"A6": "=SUM(A:A)"})
    assert values(model, "A6") == [[{"error": "#CYCLE!"}]]
    model.set_cells(None, {"A6": None})
    model.set_cells(None, {"B5": "=COUNT(E:E)", "C5": "=SUM(1:1)", "D5": "=VLOOKUP(2,A1:B3,2,FALSE)"})
    assert values(model, "B5:D5") == [[0, 11, 20]]
    # One cell reads as its formula and its result.
    assert model.engine.values("s1", 3, 0, 3, 0, formulas=True) == [[{"formula": "=SUM(A1:A3)", "value": 6}]]


def test_cross_sheet_references():
    model = workbook([["='Other data'!A1*2", "=SUM('Other data'!A1:B1)", "=Gone!A1", "='other DATA'!B1"]])
    assert values(model, "A1:D1") == [[42, 28, {"error": "#REF!"}, 7]]
    assert values(model, "A1:B1", "Other data") == [[21, 7]]
    # A sheet renamed is still the sheet the formula reads.
    model.rename_sheet("Other data", "Data")
    assert model.read_range(None, "A1") == [["=Data!A1*2"]] and values(model, "A1") == [[42]]
    # A change on the other sheet reaches the formulas that read it.
    model.set_cells("Data", {"A1": 3})
    assert values(model, "A1:B1") == [[6, 4]]


def test_a_cycle_is_an_error_on_each_of_its_cells_and_nowhere_else():
    model = workbook([["=B1+1", "=C1+1", "=A1+1", "=A1", 5, "=E1*2", "=G1"]])
    assert values(model, "A1:G1") == [
        [{"error": "#CYCLE!"}, {"error": "#CYCLE!"}, {"error": "#CYCLE!"}, {"error": "#CYCLE!"}, 5, 10, {"error": "#CYCLE!"}]
    ]
    # Broken, the cycle computes.
    model.set_cells(None, {"C1": 1})
    assert values(model, "A1:D1") == [[3, 2, 1, 3]]


def test_what_fails_says_how():
    model = workbook([[1, 0, "=A1/B1", "=NOPE(A1)", "=SUM(", "=C1+1", "=IFERROR(C1,9)", "=INDIRECT(\"A1\")", "=ROW()", '=A1+"x"']])
    assert values(model, "C1:J1") == [
        [
            {"error": "#DIV/0!"},
            {"error": "#NAME?"},
            {"error": "#ERROR!"},
            {"error": "#DIV/0!"},
            9,
            {"error": "#NAME?"},
            {"error": "#NAME?"},
            {"error": "#VALUE!"},
        ]
    ]
    shown = model.engine.values("s1", 0, 2, 0, 3, formulas=True)
    assert shown == [[{"formula": "=A1/B1", "error": "#DIV/0!"}, {"formula": "=NOPE(A1)", "error": "#NAME?"}]]
    # A deleted row is `#REF!` in the formula, and in its result.
    model.set_cells(None, {"A3": 4, "A4": "=A3*2"})
    model.delete_rows(None, 2)
    assert model.read_range(None, "A3") == [["=#REF!*2"]] and values(model, "A3") == [[{"error": "#REF!"}]]


def test_a_result_is_kept_until_a_cell_it_reads_changes():
    model = workbook([[1, "=A1*2", "=B1+1"], [2, "=A2*2", "=SUM(A1:A200)"], [3, "=A3*2", "=C1+C2"]])
    engine = model.engine
    assert values(model, "A1:C3") == [[1, 2, 3], [2, 4, 6], [3, 6, 9]]
    assert engine.evaluations == 6
    # Read again: nothing is computed.
    assert values(model, "A1:C3")[2] == [3, 6, 9] and engine.evaluations == 6
    # A2 changes: B2 reads it, the sum reads it, C3 reads the sum. B1, C1 and B3 are kept.
    model.set_cells(None, {"A2": 20})
    assert values(model, "A1:C3") == [[1, 2, 3], [20, 40, 24], [3, 6, 27]]
    assert engine.evaluations == 9
    # A cell nothing reads changes nothing.
    model.set_cells(None, {"F9": "x"})
    values(model, "A1:C3")
    assert engine.evaluations == 9
    # A formula rewritten is computed again, and so is what reads it.
    model.set_cells(None, {"B1": "=A1*5"})
    assert values(model, "A1:C3")[0] == [1, 5, 6] and values(model, "C3") == [[30]]
    assert engine.evaluations == 12


def test_a_change_from_a_peer_drops_what_read_it():
    model = workbook([[1, "=A1+1"]])
    assert values(model, "B1") == [[2]]
    peer = LoroDoc()
    peer.import_(model.doc.export(ExportMode.Snapshot()))
    other = SpreadsheetModel(peer)
    other.set_cells(None, {"A1": 41})
    model.doc.import_(peer.export(ExportMode.Updates(model.doc.oplog_vv)))
    assert values(model, "B1") == [[42]]


def test_rows_inserted_and_deleted_move_what_formulas_read():
    model = workbook([[1], [2], ["=SUM(A1:A2)"]])
    assert values(model, "A3") == [[3]]
    model.insert_rows(None, 1, 1)
    model.set_cells(None, {"A2": 10})
    assert model.read_range(None, "A4") == [["=SUM(A1:A3)"]] and values(model, "A4") == [[13]]
    model.delete_rows(None, 1, 1)
    assert model.read_range(None, "A3") == [["=SUM(A1:A2)"]] and values(model, "A3") == [[3]]
    # An end of the range deleted: the range is gone, as in the editor.
    model.delete_rows(None, 0, 1)
    assert values(model, "A2") == [[{"error": "#REF!"}]]


def test_a_long_chain_and_a_filled_column_compile_once():
    model = workbook()
    count = 3000
    model.set_range(None, "A1", [[1, "=A1"]] + [[1, f"=B{row}+A{row + 1}"] for row in range(1, count)])
    assert values(model, f"B{count}") == [[count]]
    assert model.engine.evaluations == count and len(model.engine._compiled) == 2
    # One cell at the top changes: the chain below it is dropped, and computed when read.
    model.set_cells(None, {"A1": 11})
    assert values(model, "B5") == [[15]] and model.engine.evaluations == count + 5


def test_a_read_is_bounded(monkeypatch):
    model = workbook([[1, "=A1"]] + [[1, f"=B{row}+A{row + 1}"] for row in range(1, 50)])
    monkeypatch.setattr(spreadsheet_formulas, "MAX_EVALUATIONS", 10)
    with pytest.raises(ValueError, match="read a smaller range"):
        values(model, "B50")
    # What was computed is kept: smaller reads get there.
    assert values(model, "B10") == [[10]]
    assert values(model, "B20") == [[20]]
