# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The `deck` kind: a deck of slides, in the schema of `@datalayer/decks`.

Three root containers (schema 1):

- `meta`, a LoroMap: ``{"kind": "deck", "schema": 1}``.
- `deck`, a LoroTree with fractional indexes and exactly one root node. The
  root node's data map has one key, `deck`: the deck's meta. The root's
  children are the slides, in order; a slide's data map is the slide, key by
  key. A slide's `id` is a plain string, mandatory and unique in the deck.
- `components`, a LoroMap: one LoroMap per component, by the component's
  name, holding the component's fields and `order` (a number: components
  read in ascending `order`, then by name).

How a value is stored depends on the key it is held under (an element of an
array is held under the key of its array):

| value                                             | stored as                 |
| ------------------------------------------------- | ------------------------- |
| anything under `props`, `visualProps` or `config` | a plain JSON value, whole |
| a string under one of `TEXT_KEYS`                 | a LoroText                |
| an object                                         | a LoroMap                 |
| an array                                          | a LoroMovableList         |
| any other string, a number, a boolean, null       | a plain value             |

The deck's clients own this schema: the server keeps the room's snapshot and
seeds nothing. `DeckModel` reads and edits a room the way they do, the seed
of an empty room included.

Two peers that find a room empty in the same instant each make a root. The
deck is then the root with the lowest id (lowest peer, then lowest counter),
the same for everybody; the others are ignored by every reader and deleted
by whoever may write (`DeckModel.repair`). Slides are never doubled.
"""

from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional, Sequence, Union

from loro import LoroDoc, LoroMap, LoroMovableList, LoroText, LoroTree, TreeID

from ..protocol import KIND_DECK, write_meta
from .document import _Batch

DECK_TREE = "deck"
DECK_COMPONENTS = "components"
DECK_META_KEY = "deck"
COMPONENT_ORDER = "order"

# Keys whose value belongs to a component or to Reveal: stored whole.
OPAQUE_KEYS = frozenset({"props", "visualProps", "config"})

# Keys whose strings are prose people type: stored as LoroText, so that two
# people typing in one merge. The same list as the decks binding's.
TEXT_KEYS = frozenset(
    {
        "title", "subtitle", "description", "notes", "meta", "statement",
        "attribution", "content", "heading", "items", "steps", "line",
        "detail", "label", "value", "caption", "quote", "author", "role",
        "text", "footnote", "coreTitle", "coreDetail", "channels", "kicker",
        "body", "tag", "status", "when", "marker", "cta", "contact", "code",
        "diagram", "columns", "values", "alt", "display", "note",
    }
)

# What an empty room starts from when its deck is kept nowhere else.
BLANK_DECK: Dict[str, Any] = {"deck": {"title": "Untitled"}, "slides": []}

Slide = Dict[str, Any]
SlideRef = Union[int, str]
PathStep = Union[str, int]
Path = Union[str, Sequence[PathStep]]

_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _base36(number: int) -> str:
    out = ""
    while True:
        number, digit = divmod(number, 36)
        out = _DIGITS[digit] + out
        if number == 0:
            return out


def new_slide_id() -> str:
    """An id for a new slide, in the form the decks editor gives its own."""
    return f"s-{_base36(secrets.randbits(32))}{_base36(secrets.randbits(32))}"


def parse_path(path: Path) -> List[PathStep]:
    """A path as steps: ``"items.2.detail"`` is ``["items", 2, "detail"]``."""
    if isinstance(path, str):
        steps: List[PathStep] = [int(part) if part.isdigit() else part for part in path.split(".") if part != ""]
    else:
        steps = list(path)
    if not steps:
        raise ValueError("A path needs at least one step")
    for step in steps:
        if isinstance(step, bool) or not isinstance(step, (str, int)):
            raise ValueError(f"A path step is a key or an index, not {step!r}")
    return steps


def _kind_of(key: str, value: Any) -> str:
    if key in OPAQUE_KEYS:
        return "opaque"
    if isinstance(value, str):
        return "text" if key in TEXT_KEYS else "value"
    if isinstance(value, (list, tuple)):
        return "list"
    return "map" if isinstance(value, dict) else "value"


def _container_for(kind: str) -> Any:
    if kind == "text":
        return LoroText()
    if kind == "map":
        return LoroMap()
    if kind == "list":
        return LoroMovableList()
    return None


def _held(entry: Any) -> Any:
    """The container behind a map or list entry, or None for a plain value."""
    return getattr(entry, "container", None)


def _plain(entry: Any) -> Any:
    return getattr(entry, "value", None)


def _fill(container: Any, key: str, value: Any) -> None:
    if isinstance(container, LoroText):
        if value:
            container.insert(0, value)
    elif isinstance(container, LoroMap):
        _fill_map(container, value)
    else:
        for index, each in enumerate(value):
            _insert_at(container, index, key, each)


def _fill_map(target: LoroMap, value: Dict[str, Any]) -> None:
    for key, each in value.items():
        _write_key(target, key, each)


def _write_key(target: LoroMap, key: str, value: Any) -> None:
    if not isinstance(key, str):
        raise ValueError(f"A key is a string, not {key!r}")
    container = _container_for(_kind_of(key, value))
    if container is None:
        target.insert(key, value)
    else:
        _fill(target.insert_container(key, container), key, value)


def _insert_at(target: LoroMovableList, index: int, key: str, value: Any) -> None:
    container = _container_for(_kind_of(key, value))
    if container is None:
        target.insert(index, value)
    else:
        _fill(target.insert_container(index, container), key, value)


def _set_at(target: LoroMovableList, index: int, key: str, value: Any) -> None:
    container = _container_for(_kind_of(key, value))
    if container is None:
        target.set(index, value)
    else:
        _fill(target.set_container(index, container), key, value)


def _change_into(held: Any, key: str, value: Any) -> bool:
    """Make the container `held` say `value` by editing it in place, so that
    what others change in it meanwhile is kept. False when the value is of
    another kind than the container: it is then written anew."""
    kind = _kind_of(key, value)
    if kind == "text" and isinstance(held, LoroText):
        held.update(value)
        return True
    if kind == "map" and isinstance(held, LoroMap):
        for name in list(held.keys()):
            if name not in value:
                held.delete(name)
        for name, each in value.items():
            _change_entry(held, name, name, each)
        return True
    if kind == "list" and isinstance(held, LoroMovableList):
        count = len(held)
        for index, each in enumerate(value[:count]):
            _change_entry(held, index, key, each)
        if len(value) < count:
            held.delete(len(value), count - len(value))
        for index in range(count, len(value)):
            _insert_at(held, index, key, value[index])
        return True
    return False


def _change_entry(parent: Any, step: PathStep, key: str, value: Any) -> None:
    """Make one entry of a map or a list say `value`, writing only when it
    says something else."""
    entry = parent.get(step)
    held = _held(entry)
    if held is not None and _change_into(held, key, value):
        return
    if entry is not None and held is None and _container_for(_kind_of(key, value)) is None and _plain(entry) == value:
        return
    if isinstance(parent, LoroMap):
        _write_key(parent, step, value)
    else:
        _set_at(parent, step, key, value)


def _put(parent: Any, step: PathStep, key: str, value: Any) -> None:
    """Write `value` at one step of a map or a list."""
    if isinstance(parent, LoroMap):
        if not isinstance(step, str):
            raise ValueError(f"{step!r} is an index, and the value there is an object")
        _change_entry(parent, step, step, value)
        return
    if not isinstance(step, int):
        raise ValueError(f"{step!r} is a key, and the value there is an array")
    count = len(parent)
    if step == count:
        _insert_at(parent, step, key, value)
        return
    if not 0 <= step < count:
        raise IndexError(f"No element at index {step}; the array has {count}")
    _change_entry(parent, step, key, value)


class DeckModel:
    """Read and edit a deck held in a Loro document.

    Works on any LoroDoc of the `deck` kind: a `RoomClient`'s, or one loaded
    from a snapshot. Every edit is committed with the model's origin, which
    is what sends it to the room; group several in `with model.batch():` to
    send them as one update.

    A slide is addressed by its id or by its position. A place inside a slide
    is a path from the slide: ``["title"]``, ``["items", 2, "detail"]``, or
    the same as a dotted string (``"items.2.detail"``).
    """

    def __init__(self, doc: Optional[LoroDoc] = None, *, origin: str = "loro-sync"):
        self.doc = doc if doc is not None else LoroDoc()
        self.origin = origin
        self.tree: LoroTree = self.doc.get_tree(DECK_TREE)
        if not self.tree.is_fractional_index_enabled():
            self.tree.enable_fractional_index(0)
        self._batching = 0

    # -- transactions

    def commit(self) -> None:
        if self._batching == 0:
            self.doc.set_next_commit_origin(self.origin)
            self.doc.commit()

    def batch(self) -> _Batch:
        """Group edits into one commit: ``with model.batch(): ...``."""
        return _Batch(self)

    # -- the whole deck

    @property
    def seeded(self) -> bool:
        """Whether the room holds a deck: False for one nobody seeded yet."""
        return len(self.tree.roots) > 0

    @property
    def root_id(self) -> TreeID:
        roots = self.tree.roots
        if not roots:
            raise ValueError("The room holds no deck yet: seed it first")
        # Seeded twice in the same instant: the deck is the root everybody picks.
        return min(roots, key=lambda root: (root.peer, root.counter))

    def repair(self) -> int:
        """Delete the roots that are not the deck (a second seed made in the
        same instant): the same ones whoever does it. Returns how many."""
        roots = self.tree.roots
        if len(roots) < 2:
            return 0
        deck = self.root_id
        others = [root for root in roots if (root.peer, root.counter) != (deck.peer, deck.counter)]
        for root in others:
            self.tree.delete(root)
        self.commit()
        return len(others)

    def seed(self, spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Write a deck (``{"deck", "slides", "components"?}``) into an empty
        room, with the room's `meta`: what the deck's editor does when it is
        first in. Without a deck, a blank one. Slides without an id get one.
        Returns the deck as the room holds it."""
        if self.seeded:
            raise ValueError("The room already holds a deck")
        if spec is None:
            spec = BLANK_DECK
        if not isinstance(spec, dict) or not isinstance(spec.get("deck"), dict):
            raise ValueError("A deck needs a 'deck' object")
        slides = [self._with_id(slide) for slide in spec.get("slides") or []]
        self._check_unique([slide["id"] for slide in slides])
        write_meta(self.doc, KIND_DECK)
        root = self.tree.create()
        _fill_map(self.tree.get_meta(root).insert_container(DECK_META_KEY, LoroMap()), spec["deck"])
        for index, slide in enumerate(slides):
            _fill_map(self.tree.get_meta(self.tree.create_at(index, root)), slide)
        for order, component in enumerate(spec.get("components") or []):
            self._create_component(component, order)
        self.commit()
        return self.to_dict()

    def to_dict(self) -> Dict[str, Any]:
        """The deck: ``{"deck", "slides"}``, and `components` when it has some."""
        root = self.root_id
        roots = self.tree.get_value_with_meta()
        node = next(each for each in roots if each["id"] == _tree_id(root))
        out: Dict[str, Any] = {
            "deck": node["meta"].get(DECK_META_KEY) or {},
            "slides": [child["meta"] for child in node.get("children") or []],
        }
        components = self.components()
        if components:
            out["components"] = components
        return out

    @property
    def meta(self) -> Dict[str, Any]:
        """The deck's meta (its title, its template, ...)."""
        return _held(self.tree.get_meta(self.root_id).get(DECK_META_KEY)).get_deep_value()

    def set_meta_field(self, path: Path, value: Any) -> None:
        """Set a field of the deck's meta."""
        self._set(_held(self.tree.get_meta(self.root_id).get(DECK_META_KEY)), parse_path(path), value)
        self.commit()

    # -- slides

    def _nodes(self) -> List[TreeID]:
        return list(self.tree.children(self.root_id) or [])

    def __len__(self) -> int:
        return self.tree.children_num(self.root_id) or 0 if self.seeded else 0

    def slide_ids(self) -> List[str]:
        """The ids of the slides, in order."""
        return [_plain(self.tree.get_meta(node).get("id")) for node in self._nodes()]

    def slides(self) -> List[Slide]:
        """Every slide, in order."""
        return [self.tree.get_meta(node).get_deep_value() for node in self._nodes()]

    def index_of(self, slide_id: str) -> int:
        try:
            return self.slide_ids().index(slide_id)
        except ValueError:
            raise KeyError(f"No slide with id {slide_id!r}") from None

    def _node(self, ref: SlideRef) -> TreeID:
        nodes = self._nodes()
        if isinstance(ref, str):
            for node in nodes:
                if _plain(self.tree.get_meta(node).get("id")) == ref:
                    return node
            raise KeyError(f"No slide with id {ref!r}")
        if isinstance(ref, bool) or not -len(nodes) <= ref < len(nodes):
            raise IndexError(f"No slide at index {ref}; the deck has {len(nodes)}")
        return nodes[ref]

    def _data(self, ref: SlideRef) -> LoroMap:
        return self.tree.get_meta(self._node(ref))

    def get_slide(self, ref: SlideRef) -> Slide:
        """A slide, by its id or its position."""
        return self._data(ref).get_deep_value()

    @staticmethod
    def _with_id(slide: Any) -> Slide:
        if not isinstance(slide, dict):
            raise ValueError("A slide is an object")
        slide_id = slide.get("id")
        if slide_id is None or slide_id == "":
            return {**slide, "id": new_slide_id()}
        if not isinstance(slide_id, str):
            raise ValueError("A slide's id is a string")
        return slide

    @staticmethod
    def _check_unique(ids: List[str]) -> None:
        seen = set()
        for slide_id in ids:
            if slide_id in seen:
                raise ValueError(f"Two slides have the id {slide_id!r}")
            seen.add(slide_id)

    def insert_slide(self, index: Optional[int], slide: Slide) -> str:
        """Insert a slide; `None`, a negative or an oversized index appends.
        A slide without an id gets one. Returns the slide's id."""
        slide = self._with_id(slide)
        if slide["id"] in self.slide_ids():
            raise ValueError(f"The deck already has a slide with id {slide['id']!r}")
        count = len(self)
        at = count if index is None or index < 0 or index > count else index
        _fill_map(self.tree.get_meta(self.tree.create_at(at, self.root_id)), slide)
        self.commit()
        return slide["id"]

    def duplicate_slide(self, ref: SlideRef, index: Optional[int] = None) -> str:
        """Copy a slide under a new id, right after it by default. Returns
        the copy's id."""
        node = self._node(ref)
        copy = {**self.tree.get_meta(node).get_deep_value(), "id": new_slide_id()}
        at = self._nodes().index(node) + 1 if index is None else index
        return self.insert_slide(at, copy)

    def delete_slide(self, ref: SlideRef) -> None:
        self.tree.delete(self._node(ref))
        self.commit()

    def move_slide(self, ref: SlideRef, to_index: int) -> None:
        """Move a slide so that it ends at `to_index`."""
        count = len(self)
        if not 0 <= to_index < count:
            raise IndexError(f"No slide position {to_index}; the deck has {count}")
        self.tree.mov_to(self._node(ref), to_index, self.root_id)
        self.commit()

    # -- inside a slide

    @staticmethod
    def _walk(container: Any, steps: List[PathStep]) -> Any:
        """The map or list entry a path leads to, from a slide's data map.
        Returns ``(parent, last step, key the value is held under, opaque)``,
        where `opaque` is the rest of the path inside a plain JSON value."""
        key = ""
        for position, step in enumerate(steps[:-1]):
            if isinstance(container, LoroMap):
                if not isinstance(step, str):
                    raise ValueError(f"{step!r} is an index, and the value there is an object")
                key = step
                if step in OPAQUE_KEYS:
                    return container, step, key, steps[position + 1 :]
                entry = container.get(step)
            else:
                if not isinstance(step, int) or not 0 <= step < len(container):
                    raise IndexError(f"No element {step!r} in the array of {len(container)}")
                entry = container.get(step)
            held = _held(entry)
            if not isinstance(held, (LoroMap, LoroMovableList)):
                raise KeyError(f"Nothing to go into at {'.'.join(map(str, steps[: position + 1]))}")
            container = held
        return container, steps[-1], key if not isinstance(steps[-1], str) else steps[-1], None

    def _set(self, data: LoroMap, steps: List[PathStep], value: Any) -> None:
        parent, step, key, opaque = self._walk(data, steps)
        if opaque is None:
            if isinstance(parent, LoroMap) and step == "id" and parent.id == data.id:
                raise ValueError("A slide's id is not changed")
            _put(parent, step, key, value)
            return
        # Inside `props`, `visualProps` or `config`: a plain value, written whole.
        whole = _plain(parent.get(step))
        target = whole = _copy(whole) if isinstance(whole, (dict, list)) else {}
        for position, each in enumerate(opaque[:-1]):
            try:
                following = target[each]
            except (KeyError, IndexError, TypeError):
                raise KeyError(f"Nothing to go into at {'.'.join(map(str, opaque[: position + 1]))}") from None
            target = following
        last = opaque[-1]
        if isinstance(target, list) and last == len(target):
            target.append(value)
        elif isinstance(target, (dict, list)):
            target[last] = value
        else:
            raise KeyError(f"Nothing to set {last!r} in")
        parent.insert(step, whole)

    def get_slide_field(self, ref: SlideRef, path: Path) -> Any:
        """The value at a path of a slide."""
        value: Any = self._data(ref).get_deep_value()
        for step in parse_path(path):
            try:
                value = value[step]
            except (KeyError, IndexError, TypeError):
                raise KeyError(f"The slide has nothing at {path!r}") from None
        return value

    def set_slide_field(self, ref: SlideRef, path: Path, value: Any) -> None:
        """Set the value at a path of a slide: a text is changed where it
        differs, an object key by key, an array element by element. A path
        ending at an array's length appends."""
        self._set(self._data(ref), parse_path(path), value)
        self.commit()

    def delete_slide_field(self, ref: SlideRef, path: Path) -> None:
        """Remove a key of a slide, or an element of one of its arrays."""
        data = self._data(ref)
        steps = parse_path(path)
        parent, step, _, opaque = self._walk(data, steps)
        if opaque is not None:
            raise ValueError("What is inside props, visualProps or config is set whole, not deleted in part")
        if isinstance(parent, LoroMap):
            if step == "id" and parent.id == data.id:
                raise ValueError("A slide keeps its id")
            if parent.get(step) is None:
                raise KeyError(f"The slide has nothing at {path!r}")
            parent.delete(step)
        else:
            if not isinstance(step, int) or not 0 <= step < len(parent):
                raise IndexError(f"No element {step!r} in the array of {len(parent)}")
            parent.delete(step, 1)
        self.commit()

    def _text(self, ref: SlideRef, path: Path) -> LoroText:
        parent, step, _, opaque = self._walk(self._data(ref), parse_path(path))
        if opaque is not None:
            raise ValueError("What is inside props, visualProps or config is not a text")
        if isinstance(parent, LoroMap):
            entry = parent.get(step) if isinstance(step, str) else None
        else:
            entry = parent.get(step) if isinstance(step, int) and 0 <= step < len(parent) else None
        held = _held(entry)
        if not isinstance(held, LoroText):
            raise ValueError(f"The slide has no text at {path!r}")
        return held

    def get_slide_text(self, ref: SlideRef, path: Path) -> str:
        return self._text(ref, path).to_string()

    def splice_slide_text(self, ref: SlideRef, path: Path, position: int, delete: int = 0, insert: str = "") -> str:
        """Edit a text of a slide in place: at a character index, remove
        `delete` characters and insert `insert`. Returns the text afterwards."""
        text = self._text(ref, path)
        length = text.len_unicode
        if not 0 <= position <= length or delete < 0 or position + delete > length:
            raise IndexError(f"No characters {position}..{position + delete}; the text has {length}")
        if delete:
            text.delete(position, delete)
        if insert:
            text.insert(position, insert)
        self.commit()
        return text.to_string()

    # -- components

    def _components(self) -> LoroMap:
        return self.doc.get_map(DECK_COMPONENTS)

    def components(self) -> List[Dict[str, Any]]:
        """The components the deck carries, in order."""
        entries = [each for each in self._components().get_deep_value().values() if isinstance(each, dict)]
        entries.sort(key=lambda each: (each.get(COMPONENT_ORDER) or 0, each.get("name") or ""))
        return [{key: value for key, value in each.items() if key != COMPONENT_ORDER} for each in entries]

    def get_component(self, name: str) -> Dict[str, Any]:
        held = _held(self._components().get(name))
        if not isinstance(held, LoroMap):
            raise KeyError(f"No component named {name!r}")
        return {key: value for key, value in held.get_deep_value().items() if key != COMPONENT_ORDER}

    def _create_component(self, component: Any, order: int) -> None:
        if not isinstance(component, dict) or not isinstance(component.get("name"), str) or not component["name"]:
            raise ValueError("A component needs a 'name'")
        if self._components().get(component["name"]) is not None:
            raise ValueError(f"Two components have the name {component['name']!r}")
        entry = self._components().insert_container(component["name"], LoroMap())
        entry.insert(COMPONENT_ORDER, order)
        _fill_map(entry, component)

    def set_component(self, component: Dict[str, Any]) -> bool:
        """Add a component, or change the one of that name where it differs.
        Returns whether it was added."""
        if not isinstance(component, dict) or not isinstance(component.get("name"), str) or not component["name"]:
            raise ValueError("A component needs a 'name'")
        held = _held(self._components().get(component["name"]))
        if isinstance(held, LoroMap):
            order = _plain(held.get(COMPONENT_ORDER))
            _change_into(held, "", {**component, COMPONENT_ORDER: order or 0})
            added = False
        else:
            orders = [
                each.get(COMPONENT_ORDER) or 0
                for each in self._components().get_deep_value().values()
                if isinstance(each, dict)
            ]
            self._create_component(component, max(orders) + 1 if orders else 0)
            added = True
        self.commit()
        return added

    def delete_component(self, name: str) -> None:
        if self._components().get(name) is None:
            raise KeyError(f"No component named {name!r}")
        self._components().delete(name)
        self.commit()


def _tree_id(node: TreeID) -> str:
    return f"{node.counter}@{node.peer}"


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_copy(each) for each in value]
    return value


__all__ = [
    "BLANK_DECK",
    "DECK_COMPONENTS",
    "DECK_TREE",
    "OPAQUE_KEYS",
    "TEXT_KEYS",
    "DeckModel",
    "new_slide_id",
    "parse_path",
]
