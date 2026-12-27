# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The `document` kind: a Lexical document in one LoroTree.

The tree is named `document`. It has one root node (the Lexical root); its
children are the document's blocks, and theirs the inline nodes. Each tree
node's data holds:

- `elementType`: `root`, `text`, `linebreak`, `decorator`, or the Lexical type
  of an element (`paragraph`, `heading`, ...);
- `lexical`: the node's serialized Lexical JSON without its children and
  without any key field. The tree id is the node's identity.

The canonical format is the Lexical editor state: ``{"root": {...}}``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Iterator, List, Optional, Union

from loro import LoroDoc, LoroTree, TreeID

from ..protocol import KIND_DOCUMENT, write_meta
from . import KindHandler

DOCUMENT_TREE = "document"
ELEMENT_TYPE = "elementType"
LEXICAL = "lexical"

# Lexical types stored with the `decorator` element type.
DECORATOR_TYPES = frozenset(
    {"jupyter-output", "image", "excalidraw", "horizontalrule", "youtube", "equation"}
)

# Fields of a Lexical node that are not part of its data in the tree.
_NOT_STORED = frozenset({"__key", "key", "lexicalKey", "children"})

LexicalNode = Dict[str, Any]
LexicalState = Dict[str, Any]


###############################################################################
# Lexical nodes


def text_node(text: str) -> LexicalNode:
    return {
        "type": "text",
        "text": text,
        "format": 0,
        "style": "",
        "mode": "normal",
        "detail": 0,
        "version": 1,
    }


def element(kind: str, text: str = "", **extra: Any) -> LexicalNode:
    """An element block holding one text node (none when the text is empty)."""
    block: LexicalNode = {
        "type": kind,
        "format": "",
        "indent": 0,
        "direction": None,
        "version": 1,
        "children": [text_node(text)] if text else [],
    }
    block.update(extra)
    return block


def paragraph(text: str = "") -> LexicalNode:
    return element("paragraph", text, textFormat=0, textStyle="")


def heading(text: str, level: int = 1) -> LexicalNode:
    return element("heading", text, tag=f"h{min(max(int(level), 1), 6)}")


def quote(text: str) -> LexicalNode:
    return element("quote", text)


def code(source: str, language: str = "python") -> LexicalNode:
    return element("code", source, language=language)


def jupyter_cell(source: str, language: str = "python") -> List[LexicalNode]:
    """A Jupyter cell is two blocks: the input, and the output that follows it."""
    input_uuid = str(uuid.uuid4())
    return [
        element("jupyter-input", source, language=language, jupyterInputNodeUuid=input_uuid),
        {
            "type": "jupyter-output",
            "source": source,
            "outputs": [],
            "jupyterInputNodeUuid": input_uuid,
            "jupyterOutputNodeUuid": str(uuid.uuid4()),
            "version": 1,
        },
    ]


def empty_state() -> LexicalState:
    """A document with one empty paragraph."""
    return {
        "root": {
            "children": [paragraph()],
            "direction": None,
            "format": "",
            "indent": 0,
            "type": "root",
            "version": 1,
        }
    }


def element_type(node: LexicalNode) -> str:
    """The `elementType` stored for a Lexical node."""
    kind = node.get("type", "")
    return "decorator" if kind in DECORATOR_TYPES else kind


###############################################################################
# Tree <-> Lexical JSON


def document_tree(doc: LoroDoc) -> LoroTree:
    tree = doc.get_tree(DOCUMENT_TREE)
    if not tree.is_fractional_index_enabled():
        tree.enable_fractional_index(0)
    return tree


def write_node(tree: LoroTree, node_id: TreeID, node: LexicalNode) -> None:
    """Write a Lexical node, and its children as child tree nodes."""
    if not isinstance(node, dict) or not node.get("type"):
        raise ValueError("A Lexical node needs a 'type'")
    data = tree.get_meta(node_id)
    data.insert(ELEMENT_TYPE, element_type(node))
    data.insert(LEXICAL, {k: v for k, v in node.items() if k not in _NOT_STORED})
    for index, child in enumerate(node.get("children") or []):
        write_node(tree, tree.create_at(index, node_id), child)


def _parse_state(state: Union[str, bytes, LexicalState]) -> LexicalState:
    if isinstance(state, (str, bytes, bytearray)):
        state = json.loads(state)
    if not isinstance(state, dict) or not isinstance(state.get("root"), dict):
        raise ValueError("A Lexical state needs a 'root' object")
    if state["root"].get("type") != "root":
        raise ValueError("The Lexical root must have type 'root'")
    return state


def import_lexical(doc: LoroDoc, state: Union[str, bytes, LexicalState]) -> TreeID:
    """Replace the document's content with a Lexical state. The caller commits."""
    state = _parse_state(state)
    tree = document_tree(doc)
    for root in tree.roots:
        tree.delete(root)
    root_id = tree.create()
    write_node(tree, root_id, state["root"])
    return root_id


def _export_node(node: Dict[str, Any], with_ids: bool) -> LexicalNode:
    meta = node.get("meta") or {}
    lexical = meta.get(LEXICAL)
    out: LexicalNode = dict(lexical) if isinstance(lexical, dict) else {}
    if "type" not in out:
        out["type"] = meta.get(ELEMENT_TYPE) or "unknown"
    if with_ids:
        out["id"] = node["id"]
    children = node.get("children")
    if children:
        out["children"] = [_export_node(child, with_ids) for child in children]
    elif out["type"] not in ("text", "linebreak") and out["type"] not in DECORATOR_TYPES:
        out["children"] = []
    return out


def _root_value(doc: LoroDoc) -> Optional[Dict[str, Any]]:
    # One call into Loro returns the whole tree, nested and ordered.
    roots = doc.get_tree(DOCUMENT_TREE).get_value_with_meta()
    return roots[0] if roots else None


def export_lexical(doc: LoroDoc, *, with_ids: bool = False) -> LexicalState:
    """The document as a Lexical state.

    With `with_ids`, every node carries the `id` of its tree node
    (``<counter>@<peer>``), which is not part of the Lexical format.
    """
    root = _root_value(doc)
    if root is None:
        raise ValueError("The document has no root node")
    return {"root": _export_node(root, with_ids)}


def node_text(node: LexicalNode) -> str:
    """The plain text of a Lexical node."""
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "linebreak":
        return "\n"
    return "".join(node_text(child) for child in node.get("children") or [])


def parse_tree_id(node_id: str) -> TreeID:
    """A tree id from its ``<counter>@<peer>`` form."""
    counter, _, peer = node_id.partition("@")
    return TreeID(int(peer), int(counter))


###############################################################################
# Model


class DocumentModel:
    """Read and edit a Lexical document held in a Loro document.

    Works on any LoroDoc of the `document` kind: a room's on the server, or a
    `RoomClient`'s. Every edit is committed with the model's origin, which is
    what sends it to the room; group several in `with model.batch():` to send
    them as one update.

    Blocks are the root's children, addressed by position.
    """

    def __init__(self, doc: Optional[LoroDoc] = None, *, origin: str = "loro-sync"):
        self.doc = doc if doc is not None else LoroDoc()
        self.origin = origin
        self.tree = document_tree(self.doc)
        self._batching = 0

    # -- transactions

    def commit(self) -> None:
        if self._batching == 0:
            self.doc.set_next_commit_origin(self.origin)
            self.doc.commit()

    def batch(self) -> "_Batch":
        """Group edits into one commit: ``with model.batch(): ...``."""
        return _Batch(self)

    # -- whole document

    @property
    def root_id(self) -> TreeID:
        roots = self.tree.roots
        if not roots:
            raise ValueError("The document has no root node")
        return roots[0]

    @property
    def is_empty(self) -> bool:
        return len(self.tree.roots) == 0

    def to_lexical(self, *, with_ids: bool = False) -> LexicalState:
        return export_lexical(self.doc, with_ids=with_ids)

    def load_lexical(self, state: Union[str, bytes, LexicalState]) -> None:
        """Replace the whole content with a Lexical state."""
        import_lexical(self.doc, state)
        self.commit()

    def text(self) -> str:
        """The document's plain text, one line per block."""
        return "\n".join(node_text(block) for block in self.blocks())

    # -- blocks

    def block_ids(self) -> List[TreeID]:
        return list(self.tree.children(self.root_id) or [])

    def __len__(self) -> int:
        return self.tree.children_num(self.root_id) or 0

    def __iter__(self) -> Iterator[LexicalNode]:
        return iter(self.blocks())

    def blocks(self, *, with_ids: bool = False) -> List[LexicalNode]:
        """Every block as Lexical JSON."""
        root = _root_value(self.doc)
        if root is None:
            return []
        return [_export_node(child, with_ids) for child in root.get("children") or []]

    def get_block(self, index: int, *, with_ids: bool = False) -> LexicalNode:
        blocks = self.blocks(with_ids=with_ids)
        if not -len(blocks) <= index < len(blocks):
            raise IndexError(f"No block at index {index}; the document has {len(blocks)}")
        return blocks[index]

    def find_blocks(self, block_type: str) -> List[int]:
        """The positions of the blocks of a Lexical type."""
        return [i for i, block in enumerate(self.blocks()) if block.get("type") == block_type]

    def _block_id(self, index: int) -> TreeID:
        ids = self.block_ids()
        if not -len(ids) <= index < len(ids):
            raise IndexError(f"No block at index {index}; the document has {len(ids)}")
        return ids[index]

    def insert_block(self, index: Optional[int], block: LexicalNode) -> int:
        """Insert a block; `None`, a negative or an oversized index appends.

        Returns the position the block took.
        """
        return self.insert_blocks(index, [block])

    def insert_blocks(self, index: Optional[int], blocks: List[LexicalNode]) -> int:
        """Insert consecutive blocks; returns the position of the first."""
        for block in blocks:
            if not isinstance(block, dict) or not block.get("type"):
                raise ValueError("A block needs a 'type'")
        root = self.root_id
        count = len(self)
        at = count if index is None or index < 0 or index > count else index
        for offset, block in enumerate(blocks):
            write_node(self.tree, self.tree.create_at(at + offset, root), block)
        self.commit()
        return at

    def append_block(self, block: LexicalNode) -> int:
        return self.insert_block(None, block)

    def replace_block(self, index: int, block: LexicalNode) -> None:
        """Put another block at a position."""
        if not isinstance(block, dict) or not block.get("type"):
            raise ValueError("A block needs a 'type'")
        ids = self.block_ids()
        old = self._block_id(index)
        at = index if index >= 0 else len(ids) + index
        self.tree.delete(old)
        write_node(self.tree, self.tree.create_at(at, self.root_id), block)
        self.commit()

    def set_block_text(self, index: int, text: str) -> None:
        """Replace a block's inline content with one text node, keeping the block."""
        node_id = self._block_id(index)
        raw = self.tree.get_meta(node_id).get(LEXICAL)
        data = getattr(raw, "value", None)
        kind = data.get("type", "") if isinstance(data, dict) else ""
        if kind in DECORATOR_TYPES:
            raise ValueError(f"Block {index} is a {kind}; it has no text to replace")
        for child in list(self.tree.children(node_id) or []):
            self.tree.delete(child)
        if text:
            write_node(self.tree, self.tree.create_at(0, node_id), text_node(text))
        self.commit()

    def delete_block(self, index: int) -> None:
        self.tree.delete(self._block_id(index))
        self.commit()

    def move_block(self, from_index: int, to_index: int) -> None:
        """Move a block so that it ends at `to_index`."""
        count = len(self)
        if not 0 <= to_index < count:
            raise IndexError(f"No block position {to_index}; the document has {count}")
        self.tree.mov_to(self._block_id(from_index), to_index, self.root_id)
        self.commit()


class _Batch:
    def __init__(self, model: Any):
        self._model = model

    def __enter__(self) -> Any:
        self._model._batching += 1
        return self._model

    def __exit__(self, *exc: Any) -> None:
        self._model._batching -= 1
        self._model.commit()


###############################################################################
# Kind handler


class DocumentHandler(KindHandler):
    """Seeds a document room and converts it to and from Lexical JSON."""

    kind = KIND_DOCUMENT
    seeds = True
    canonical = True

    def __init__(self, initial: Optional[LexicalState] = None):
        self.initial = initial

    def seed(self, doc: LoroDoc) -> None:
        self.import_canonical(doc, self.initial if self.initial is not None else empty_state())

    def import_canonical(self, doc: LoroDoc, data: Any) -> None:
        import_lexical(doc, data)
        write_meta(doc, KIND_DOCUMENT)

    def export_canonical(self, doc: LoroDoc) -> LexicalState:
        return export_lexical(doc)
