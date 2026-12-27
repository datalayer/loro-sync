# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""An MCP server for rooms of every kind, built on `reactor_mcp_server`.

Four extensions, one toolset each: `documents`, `decks`, `spreadsheets` and
`notebooks-loro`. Their tools join the room they are asked about as a peer and
keep it open, so an agent edits a document, a deck, a spreadsheet or a
notebook with the people who have it open.

Where rooms live is a `Rooms` (`loro_sync.mcp.extension`): at one websocket
URL, or behind a door. `loro-sync-mcp-server` builds one from its options;
the extensions loaded from the `reactor.mcp.extensions` entry points take
theirs from the `loro_sync.mcp.rooms` entry point, or the environment.
"""

from __future__ import annotations

from typing import List

from .decks import DecksExtension
from .documents import DocumentsExtension
from .extension import (
    ROOMS_ENTRY_POINT_GROUP,
    TOOLSETS,
    KindExtension,
    Rooms,
    Seed,
    access_token_caller,
    blank_seed,
    discover_rooms,
)
from .locator import DirectLocator, DoorLocator, RoomLocation, RoomLocator, RoomUnavailable
from .notebooks import NotebooksExtension
from .sessions import Caller, ReadOnlyRoom, RoomSession, RoomSessions
from .spreadsheets import SpreadsheetsExtension


def extensions(rooms: Rooms) -> List[KindExtension]:
    """The four extensions, on the same rooms."""
    return [
        DocumentsExtension(rooms),
        DecksExtension(rooms),
        SpreadsheetsExtension(rooms),
        NotebooksExtension(rooms),
    ]


# The `reactor.mcp.extensions` entry points: each on the rooms of the process.


def documents() -> DocumentsExtension:
    return DocumentsExtension(discover_rooms())


def decks() -> DecksExtension:
    return DecksExtension(discover_rooms())


def spreadsheets() -> SpreadsheetsExtension:
    return SpreadsheetsExtension(discover_rooms())


def notebooks() -> NotebooksExtension:
    return NotebooksExtension(discover_rooms())


__all__ = [
    "ROOMS_ENTRY_POINT_GROUP",
    "TOOLSETS",
    "Caller",
    "DecksExtension",
    "DirectLocator",
    "DocumentsExtension",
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
    "SpreadsheetsExtension",
    "access_token_caller",
    "blank_seed",
    "decks",
    "discover_rooms",
    "documents",
    "extensions",
    "notebooks",
    "spreadsheets",
]
