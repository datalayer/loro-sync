# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Structure kinds and what a room server needs to know about each.

A kind handler seeds a new room and converts between the room's Loro document
and the kind's canonical format (a document's Lexical JSON, a notebook's
nbformat dict). An opaque kind has neither: its clients own the schema, seed
the room themselves, and the server only keeps the snapshot.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from loro import LoroDoc

from ..protocol import (
    KIND_BOARD,
    KIND_DECK,
    KIND_DOCUMENT,
    KIND_NOTEBOOK,
    KIND_SPREADSHEET,
)


class KindHandler:
    """What a room server does for one kind.

    `seeds` says the server fills a new room (and writes its `meta` map);
    `canonical` says the kind has a canonical format to import and export.
    """

    kind: str = ""
    seeds: bool = False
    canonical: bool = False

    def seed(self, doc: LoroDoc) -> None:
        """Fill a new room. Writes the `meta` map too. The caller commits."""

    def import_canonical(self, doc: LoroDoc, data: Any) -> None:
        """Fill a new room from the canonical format. The caller commits."""
        raise NotImplementedError(f"Kind {self.kind!r} has no canonical format")

    def export_canonical(self, doc: LoroDoc) -> Any:
        """The room in its canonical format."""
        raise NotImplementedError(f"Kind {self.kind!r} has no canonical format")


class OpaqueKindHandler(KindHandler):
    """A kind whose schema belongs to its clients: nothing seeded, snapshot only."""

    def __init__(self, kind: str):
        self.kind = kind


def default_handlers() -> Dict[str, KindHandler]:
    """A handler for each kind of the protocol."""
    from .document import DocumentHandler
    from .notebook import NotebookHandler

    return {
        KIND_DOCUMENT: DocumentHandler(),
        KIND_NOTEBOOK: NotebookHandler(),
        KIND_SPREADSHEET: OpaqueKindHandler(KIND_SPREADSHEET),
        KIND_DECK: OpaqueKindHandler(KIND_DECK),
        KIND_BOARD: OpaqueKindHandler(KIND_BOARD),
    }


def get_handler(kind: str, handlers: Optional[Dict[str, KindHandler]] = None) -> KindHandler:
    """The handler of a kind; `KeyError` for an unknown one."""
    return (handlers if handlers is not None else default_handlers())[kind]


__all__ = ["KindHandler", "OpaqueKindHandler", "default_handlers", "get_handler"]
