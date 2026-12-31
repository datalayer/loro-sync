# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Tools on rooms, over MCP, built on `reactor_mcp_server`: the frame every
kind's toolset is written in, and the notebooks' toolset.

A toolset joins the room it is asked about as a peer and keeps it open, so an
agent edits a document, a deck, a spreadsheet, a board or a notebook with the
people who have it open. Each kind's toolset ships with the package that owns
the kind, as a `KindExtension` (`loro_sync.mcp.extension`) on the
`reactor.mcp.extensions` entry points: documents with `datalayer_docs`,
decks with `datalayer_decks`, spreadsheets with `datalayer_cells`, boards
with `datalayer_boards`. A notebook's is here.

Where rooms live is a `Rooms`: at one websocket URL, or behind a door.
`loro-sync-mcp-server` builds one from its options; the extensions loaded
from their entry points take theirs from `use_rooms`, the
`loro_sync.mcp.rooms` entry point, or the environment.
"""

from __future__ import annotations

from typing import List

from .extension import (
    ROOMS_ENTRY_POINT_GROUP,
    Catalogue,
    KindExtension,
    Rooms,
    Seed,
    access_token_caller,
    blank_seed,
    discover_rooms,
    page,
    use_rooms,
)
from .locator import (
    DirectLocator,
    DoorLocator,
    RoomLocation,
    RoomLocator,
    RoomUnavailable,
)
from .notebooks import NotebooksExtension
from .sessions import Caller, ReadOnlyRoom, RoomSession, RoomSessions


def kind_extensions(rooms: Rooms) -> List[KindExtension]:
    """Every kind's toolset installed in this environment, on `rooms`: the
    `KindExtension` among the `reactor.mcp.extensions` entry points."""
    from reactor_mcp_server import load_extensions

    use_rooms(rooms)
    return [extension for extension in load_extensions() if isinstance(extension, KindExtension)]


# The `reactor.mcp.extensions` entry point: on the rooms of the process.


def notebooks() -> NotebooksExtension:
    return NotebooksExtension(discover_rooms())


__all__ = [
    "ROOMS_ENTRY_POINT_GROUP",
    "Caller",
    "Catalogue",
    "DirectLocator",
    "DoorLocator",
    "KindExtension",
    "NotebooksExtension",
    "ReadOnlyRoom",
    "RoomLocation",
    "RoomLocator",
    "RoomSession",
    "RoomSessions",
    "RoomUnavailable",
    "Rooms",
    "Seed",
    "access_token_caller",
    "blank_seed",
    "discover_rooms",
    "kind_extensions",
    "notebooks",
    "page",
    "use_rooms",
]
