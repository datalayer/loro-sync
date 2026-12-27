# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The deck model, against the schema of the decks binding."""

from pathlib import Path

import pytest
from loro import ExportMode, LoroDoc, LoroMap, LoroMovableList, LoroText

from loro_sync import protocol
from loro_sync.kinds.deck import DECK_COMPONENTS, DECK_TREE, DeckModel, new_slide_id, parse_path

SPEC = {
    "deck": {"title": "Quarterly", "template": "datalayer", "footer": {"note": "Internal"}},
    "slides": [
        {"id": "intro", "type": "title", "title": "Quarterly review", "subtitle": "Q3"},
        {
            "id": "numbers",
            "type": "bullets",
            "title": "Numbers",
            "icon": "graph",
            "fragments": True,
            "items": ["Revenue up", "Churn down"],
            "props": {"series": [1, 2, 3], "axis": {"y": "EUR"}},
        },
        {
            "id": "columns",
            "type": "two-columns",
            "left": {"type": "stack", "heading": "Left", "blocks": [{"type": "text", "content": "Body"}]},
            "right": {"type": "metrics", "metrics": [{"value": "1", "label": "file"}]},
        },
    ],
    "components": [
        {"name": "Bars", "code": "export default () => null", "description": "Bars", "props": {"max": 4}},
        {"name": "Alpha", "code": "export default () => 1"},
    ],
}

# A real deck of the decks repository, when this checkout sits beside it.
EXAMPLES = Path(__file__).resolve().parents[3] / "datalayer" / "decks" / "examples"


def seeded() -> DeckModel:
    model = DeckModel()
    model.seed(SPEC)
    return model


def data(model: DeckModel, slide: str) -> LoroMap:
    return model._data(slide)


def held(container, key):
    return container.get(key).container


def test_a_seeded_deck_reads_back_as_it_was_written():
    model = seeded()
    assert model.seeded and len(model) == 3
    assert model.to_dict() == SPEC
    assert protocol.read_kind(model.doc) == "deck"
    assert model.doc.get_map("meta").get_deep_value() == {"kind": "deck", "schema": 1}
    assert model.slide_ids() == ["intro", "numbers", "columns"]
    assert model.meta == SPEC["deck"]


def test_the_schema_is_the_bindings():
    model = seeded()
    # One tree, one root whose data holds the deck's meta; slides are its children.
    tree = model.doc.get_tree(DECK_TREE)
    assert len(tree.roots) == 1 and tree.is_fractional_index_enabled()
    assert list(tree.get_meta(tree.roots[0]).keys()) == ["deck"]
    numbers = data(model, "numbers")
    # A string under a text key is a LoroText, any other string a plain value.
    assert isinstance(held(numbers, "title"), LoroText)
    assert numbers.get("id").value == "numbers" and numbers.get("type").value == "bullets"
    assert numbers.get("icon").value == "graph" and numbers.get("fragments").value is True
    # An array is a movable list; its string elements are held under the array's key.
    items = held(numbers, "items")
    assert isinstance(items, LoroMovableList) and isinstance(items.get(0).container, LoroText)
    # What is under props is one plain value.
    assert numbers.get("props").value == {"series": [1, 2, 3], "axis": {"y": "EUR"}}
    # An object is a map, at every depth.
    left = held(data(model, "columns"), "left")
    assert isinstance(left, LoroMap) and isinstance(held(left, "heading"), LoroText)
    block = held(left, "blocks").get(0).container
    assert isinstance(block, LoroMap) and isinstance(held(block, "content"), LoroText)
    assert block.get("type").value == "text"
    # The deck's meta by the same rule.
    meta = held(tree.get_meta(tree.roots[0]), "deck")
    assert isinstance(held(meta, "title"), LoroText) and meta.get("template").value == "datalayer"
    # Components: a map by name, with an order beside the component's fields.
    components = model.doc.get_map(DECK_COMPONENTS)
    bars = held(components, "Bars")
    assert bars.get("order").value == 0 and held(components, "Alpha").get("order").value == 1
    assert isinstance(held(bars, "code"), LoroText) and bars.get("name").value == "Bars"
    assert bars.get("props").value == {"max": 4}
    assert [each["name"] for each in model.components()] == ["Bars", "Alpha"]


@pytest.mark.parametrize("name", ["welcome/welcome.yaml", "components/components.yaml"])
def test_a_real_deck_round_trips(name):
    yaml = pytest.importorskip("yaml")
    path = EXAMPLES / name
    if not path.exists():
        pytest.skip(f"No decks checkout at {EXAMPLES}")
    spec = yaml.safe_load(path.read_text())
    model = DeckModel()
    model.seed(spec)
    assert model.to_dict() == spec
    # A peer that loads the snapshot reads the same deck.
    other = LoroDoc()
    other.import_(model.doc.export(ExportMode.Snapshot()))
    assert DeckModel(other).to_dict() == spec


def test_a_room_is_seeded_once_and_slides_get_ids():
    model = DeckModel()
    assert not model.seeded and len(model) == 0
    with pytest.raises(ValueError, match="no deck yet"):
        model.slides()
    out = model.seed({"deck": {"title": "T"}, "slides": [{"type": "title", "title": "A"}]})
    assert out["slides"][0]["id"].startswith("s-")
    with pytest.raises(ValueError, match="already holds a deck"):
        model.seed(SPEC)
    with pytest.raises(ValueError, match="Two slides"):
        DeckModel().seed({"deck": {}, "slides": [{"id": "a"}, {"id": "a"}]})


def test_slides_are_inserted_duplicated_moved_and_deleted():
    model = seeded()
    new = model.insert_slide(1, {"type": "statement", "statement": "Ship it"})
    assert new.startswith("s-") and model.slide_ids() == ["intro", new, "numbers", "columns"]
    assert model.insert_slide(None, {"id": "end", "type": "title", "title": "End"}) == "end"
    with pytest.raises(ValueError, match="already has a slide"):
        model.insert_slide(0, {"id": "end", "type": "title"})
    copy = model.duplicate_slide("numbers")
    assert model.index_of(copy) == model.index_of("numbers") + 1
    assert {**model.get_slide(copy), "id": "numbers"} == model.get_slide("numbers")
    assert isinstance(held(data(model, copy), "title"), LoroText)
    model.move_slide("end", 0)
    assert model.slide_ids()[0] == "end" and model.get_slide(0)["id"] == "end"
    model.delete_slide(copy)
    model.delete_slide(new)
    assert model.slide_ids() == ["end", "intro", "numbers", "columns"]
    with pytest.raises(KeyError):
        model.get_slide("gone")
    with pytest.raises(IndexError):
        model.get_slide(9)
    with pytest.raises(IndexError):
        model.move_slide("intro", 9)


def test_a_field_is_set_by_the_rule_of_its_key():
    model = seeded()
    # A text keeps its container and is changed where it differs.
    title = held(data(model, "numbers"), "title")
    model.set_slide_field("numbers", "title", "The numbers")
    assert held(data(model, "numbers"), "title").id == title.id and title.to_string() == "The numbers"
    # A new text key is a LoroText, a new plain key a plain value.
    model.set_slide_field("numbers", "notes", "Say it slowly")
    model.set_slide_field("numbers", "layout", "wide")
    assert isinstance(held(data(model, "numbers"), "notes"), LoroText)
    assert data(model, "numbers").get("layout").value == "wide"
    # An element of an array, and one appended at its length.
    model.set_slide_field("numbers", "items.1", "Churn halved")
    model.set_slide_field("numbers", ["items", 2], "Margin up")
    assert model.get_slide_field("numbers", "items") == ["Revenue up", "Churn halved", "Margin up"]
    assert isinstance(held(data(model, "numbers"), "items").get(2).container, LoroText)
    # Deep in an object, and an object replaced key by key.
    model.set_slide_field("columns", "left.blocks.0.content", "New body")
    assert model.get_slide("columns")["left"]["blocks"][0]["content"] == "New body"
    left = held(data(model, "columns"), "left")
    model.set_slide_field("columns", "left", {"type": "stack", "heading": "Left side", "blocks": []})
    assert held(data(model, "columns"), "left").id == left.id
    assert model.get_slide("columns")["left"] == {"type": "stack", "heading": "Left side", "blocks": []}
    # Under props a value is plain, and written whole.
    model.set_slide_field("numbers", "props.axis.y", "USD")
    model.set_slide_field("numbers", "props.series.3", 4)
    assert data(model, "numbers").get("props").value == {"series": [1, 2, 3, 4], "axis": {"y": "USD"}}
    # The deck's meta.
    model.set_meta_field("footer.note", "Public")
    assert model.meta["footer"] == {"note": "Public"}
    # What is refused.
    with pytest.raises(ValueError, match="id is not changed"):
        model.set_slide_field("numbers", "id", "other")
    with pytest.raises(KeyError):
        model.set_slide_field("numbers", "nowhere.deep", 1)
    with pytest.raises(IndexError):
        model.set_slide_field("numbers", "items.9", "far")


def test_a_field_is_deleted():
    model = seeded()
    model.delete_slide_field("numbers", "icon")
    model.delete_slide_field("numbers", "items.0")
    slide = model.get_slide("numbers")
    assert "icon" not in slide and slide["items"] == ["Churn down"]
    with pytest.raises(KeyError):
        model.delete_slide_field("numbers", "icon")
    with pytest.raises(ValueError, match="keeps its id"):
        model.delete_slide_field("numbers", "id")


def test_a_text_is_spliced_and_two_peers_typing_in_it_merge():
    model = seeded()
    assert model.splice_slide_text("intro", "title", 9, 0, "ly") == "Quarterlyly review"
    assert model.splice_slide_text("intro", ["title"], 9, 2) == "Quarterly review"
    with pytest.raises(IndexError):
        model.splice_slide_text("intro", "title", 99, 0, "x")
    with pytest.raises(ValueError, match="no text"):
        model.splice_slide_text("intro", "type", 0, 0, "x")
    other = DeckModel(LoroDoc())
    other.doc.import_(model.doc.export(ExportMode.Snapshot()))
    model.splice_slide_text("intro", "title", 0, 0, "Our ")
    other.set_slide_field("intro", "title", "Quarterly review, final")
    model.doc.import_(other.doc.export(ExportMode.Snapshot()))
    other.doc.import_(model.doc.export(ExportMode.Snapshot()))
    assert model.get_slide_text("intro", "title") == other.get_slide_text("intro", "title") == "Our Quarterly review, final"


def test_components_are_set_and_deleted():
    model = seeded()
    assert model.get_component("Bars") == SPEC["components"][0]
    assert model.set_component({"name": "Zeta", "code": "z", "props": {"a": 1}}) is True
    assert [each["name"] for each in model.components()] == ["Bars", "Alpha", "Zeta"]
    code = held(held(model.doc.get_map(DECK_COMPONENTS), "Bars"), "code")
    assert model.set_component({"name": "Bars", "code": "export default () => 2"}) is False
    assert code.to_string() == "export default () => 2"
    assert model.get_component("Bars") == {"name": "Bars", "code": "export default () => 2"}
    assert [each["name"] for each in model.components()] == ["Bars", "Alpha", "Zeta"]
    model.delete_component("Alpha")
    with pytest.raises(KeyError):
        model.get_component("Alpha")
    with pytest.raises(ValueError):
        model.set_component({"code": "nameless"})


def test_an_edit_is_one_commit_and_a_batch_is_one_too():
    model = seeded()
    updates = []
    subscription = model.doc.subscribe_local_update(lambda update: updates.append(update) or True)
    model.set_slide_field("intro", "title", "One")
    assert len(updates) == 1
    with model.batch():
        model.set_slide_field("intro", "subtitle", "Two")
        model.insert_slide(None, {"type": "title", "title": "Three"})
        model.move_slide("numbers", 0)
    assert len(updates) == 2
    subscription.unsubscribe()


def test_paths_and_ids():
    assert parse_path("items.2.detail") == ["items", 2, "detail"]
    assert parse_path(["left", "blocks", 0]) == ["left", "blocks", 0]
    with pytest.raises(ValueError):
        parse_path("")
    assert new_slide_id() != new_slide_id()
