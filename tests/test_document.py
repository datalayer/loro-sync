# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The document model and its conversion to and from Lexical JSON."""

import json

import pytest
from loro import ExportMode, LoroDoc

from loro_sync import protocol
from loro_sync.kinds import default_handlers
from loro_sync.kinds.document import (
    DocumentHandler,
    DocumentModel,
    code,
    element_type,
    export_lexical,
    heading,
    import_lexical,
    jupyter_cell,
    paragraph,
    parse_tree_id,
    quote,
    text_node,
)

STATE = {
    "root": {
        "type": "root", "version": 1, "direction": None, "format": "", "indent": 0,
        "children": [
            {"type": "heading", "tag": "h1", "version": 1, "direction": "ltr", "format": "", "indent": 0,
             "children": [{"type": "text", "text": "Title", "format": 1, "style": "", "mode": "normal", "detail": 0, "version": 1}]},
            {"type": "paragraph", "version": 1, "direction": None, "format": "", "indent": 0, "textFormat": 0, "textStyle": "",
             "children": [
                 {"type": "text", "text": "one ", "format": 0, "style": "", "mode": "normal", "detail": 0, "version": 1},
                 {"type": "link", "url": "https://example.org", "version": 1, "direction": None, "format": "", "indent": 0,
                  "children": [{"type": "text", "text": "two", "format": 0, "style": "", "mode": "normal", "detail": 0, "version": 1}]},
                 {"type": "linebreak", "version": 1},
             ]},
            {"type": "horizontalrule", "version": 1},
            {"type": "paragraph", "version": 1, "direction": None, "format": "", "indent": 0, "textFormat": 0, "textStyle": "", "children": []},
        ],
    }
}


def test_lexical_round_trip():
    doc = LoroDoc()
    import_lexical(doc, STATE)
    doc.commit()
    assert export_lexical(doc) == STATE
    # From a JSON string, and through a snapshot.
    other = LoroDoc()
    import_lexical(other, json.dumps(STATE))
    other.commit()
    third = LoroDoc()
    third.import_(other.export(ExportMode.Snapshot()))
    assert export_lexical(third) == STATE


def test_the_stored_structure_is_the_contract():
    doc = LoroDoc()
    DocumentHandler().import_canonical(doc, STATE)
    doc.commit()
    tree = doc.get_tree("document")
    (root,) = tree.roots
    assert tree.get_meta(root).get_deep_value() == {
        "elementType": "root",
        "lexical": {"type": "root", "version": 1, "direction": None, "format": "", "indent": 0},
    }
    blocks = tree.children(root)
    assert [tree.get_meta(b).get("elementType").value for b in blocks] == [
        "heading", "paragraph", "decorator", "paragraph",
    ]
    heading_data = tree.get_meta(blocks[0]).get("lexical").value
    assert heading_data["tag"] == "h1" and "children" not in heading_data
    (text,) = tree.children(blocks[0])
    assert tree.get_meta(text).get_deep_value() == {
        "elementType": "text",
        "lexical": {"type": "text", "text": "Title", "format": 1, "style": "", "mode": "normal", "detail": 0, "version": 1},
    }
    assert doc.get_map("meta").get_deep_value() == {"kind": "document", "schema": 1}


def test_key_fields_are_not_stored():
    state = json.loads(json.dumps(STATE))
    state["root"]["__key"] = "root"
    state["root"]["children"][0]["key"] = "1"
    state["root"]["children"][0]["children"][0]["lexicalKey"] = "2"
    doc = LoroDoc()
    import_lexical(doc, state)
    doc.commit()
    assert export_lexical(doc) == STATE


def test_what_is_not_a_lexical_state_is_refused():
    for bad in ({}, {"root": []}, {"root": {"type": "paragraph"}}, "[]"):
        with pytest.raises(ValueError):
            import_lexical(LoroDoc(), bad)
    with pytest.raises(ValueError):
        import_lexical(LoroDoc(), {"root": {"type": "root", "children": [{"text": "no type"}]}})
    with pytest.raises(ValueError):
        export_lexical(LoroDoc())


def test_the_seed_is_one_empty_paragraph():
    handler = default_handlers()["document"]
    assert handler.kind == "document" and handler.seeds and handler.canonical
    doc = LoroDoc()
    handler.seed(doc)
    doc.commit()
    assert protocol.read_kind(doc) == "document"
    state = handler.export_canonical(doc)
    assert [c["type"] for c in state["root"]["children"]] == ["paragraph"]
    assert state["root"]["children"][0]["children"] == []
    custom = DocumentHandler(initial=STATE)
    doc = LoroDoc()
    custom.seed(doc)
    doc.commit()
    assert custom.export_canonical(doc) == STATE


def test_element_types():
    assert element_type({"type": "text"}) == "text"
    assert element_type({"type": "linebreak"}) == "linebreak"
    assert element_type({"type": "image"}) == "decorator"
    assert element_type({"type": "jupyter-output"}) == "decorator"
    assert element_type({"type": "jupyter-input"}) == "jupyter-input"
    assert element_type({"type": "root"}) == "root"


@pytest.fixture
def model() -> DocumentModel:
    model = DocumentModel()
    model.load_lexical(STATE)
    return model


def test_reading(model):
    assert len(model) == 4 and not model.is_empty
    assert [b["type"] for b in model.blocks()] == ["heading", "paragraph", "horizontalrule", "paragraph"]
    assert model.get_block(0) == STATE["root"]["children"][0]
    assert model.get_block(-1)["children"] == []
    assert model.text() == "Title\none two\n\n\n"
    assert model.find_blocks("paragraph") == [1, 3]
    assert model.to_lexical() == STATE
    with pytest.raises(IndexError):
        model.get_block(4)
    with_ids = model.get_block(0, with_ids=True)
    node_id = parse_tree_id(with_ids["id"])
    assert node_id == model.block_ids()[0]
    assert with_ids["children"][0]["id"] != with_ids["id"]


def test_block_operations(model):
    assert model.insert_block(1, quote("quoted")) == 1
    assert model.append_block(code("x = 1", "python")) == 5
    assert model.insert_block(99, paragraph("last")) == 6
    assert model.insert_blocks(0, jupyter_cell("1+1")) == 0
    types = [b["type"] for b in model.blocks()]
    assert types == [
        "jupyter-input", "jupyter-output", "heading", "quote", "paragraph",
        "horizontalrule", "paragraph", "code", "paragraph",
    ]
    cell_input, cell_output = model.get_block(0), model.get_block(1)
    assert cell_input["jupyterInputNodeUuid"] == cell_output["jupyterInputNodeUuid"]
    assert cell_output["outputs"] == [] and "children" not in cell_output

    model.set_block_text(2, "New title")
    assert model.get_block(2)["children"] == [text_node("New title")]
    assert model.get_block(2)["tag"] == "h1"
    model.set_block_text(3, "")
    assert model.get_block(3)["children"] == []
    with pytest.raises(ValueError):
        model.set_block_text(5, "a rule has no text")

    model.replace_block(3, heading("Second", 2))
    assert model.get_block(3)["tag"] == "h2" and len(model) == 9
    model.move_block(8, 0)
    assert model.get_block(0)["children"][0]["text"] == "last"
    model.move_block(0, 8)
    assert model.get_block(8)["children"][0]["text"] == "last"
    model.delete_block(0)
    model.delete_block(0)
    model.delete_block(-1)
    assert [b["type"] for b in model.blocks()] == ["heading", "heading", "paragraph", "horizontalrule", "paragraph", "code"]
    with pytest.raises(IndexError):
        model.delete_block(6)
    with pytest.raises(ValueError):
        model.append_block({"no": "type"})


def test_edits_merge_between_peers(model):
    other = DocumentModel(origin="agent")
    other.doc.import_(model.doc.export(ExportMode.Snapshot()))
    model.insert_block(0, paragraph("from one"))
    other.append_block(paragraph("from the other"))
    with other.batch():
        other.set_block_text(0, "Retitled")
        other.delete_block(2)
    model.doc.import_(other.doc.export(ExportMode.Updates(model.doc.oplog_vv)))
    other.doc.import_(model.doc.export(ExportMode.Updates(other.doc.oplog_vv)))
    assert model.to_lexical() == other.to_lexical()
    assert model.text() == "from one\nRetitled\none two\n\n\nfrom the other"


def test_a_batch_is_one_update(model):
    updates = []
    subscription = model.doc.subscribe_local_update(lambda update: (updates.append(update), True)[1])
    with model.batch():
        for i in range(10):
            model.append_block(paragraph(f"{i}"))
    assert len(updates) == 1
    model.append_block(paragraph("alone"))
    assert len(updates) == 2
    subscription.unsubscribe()
