# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Loro Sync: real-time sync of Loro CRDT documents, for several structure
kinds (document, deck, spreadsheet, notebook).

- `loro_sync.protocol`: the binary wire protocol.
- `loro_sync.rooms`: the room server, usable as a library by any host.
- `loro_sync.client`: an asyncio client of a room.
- `loro_sync.kinds`: what each kind stores, and a model to read and edit
  each: `DocumentModel`, `DeckModel`, `SpreadsheetModel`. A notebook's is
  `nbmodel.NotebookModel`: the notebook mapping is the `nbmodel` package.
"""

from .client import KindMismatchError, RoomClient, RoomError, RoomRefused
from .kinds.deck import DeckModel
from .kinds.document import DocumentModel
from .kinds.spreadsheet import SpreadsheetModel
from .rooms import LocalDirectoryStore, MemoryStore, Room, RoomServer, RoomStore

__all__ = [
    "DeckModel",
    "DocumentModel",
    "KindMismatchError",
    "LocalDirectoryStore",
    "MemoryStore",
    "Room",
    "RoomClient",
    "RoomError",
    "RoomRefused",
    "RoomServer",
    "RoomStore",
    "SpreadsheetModel",
]
