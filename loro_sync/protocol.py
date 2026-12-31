# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The loro-sync wire protocol.

Every message is one binary WebSocket frame: byte 0 is the message type, the
rest is the payload. Loro bytes travel as they are, so a relay passes a peer's
frame on without touching it.

Room URL: ``<base>/<kind>/<id>?token=<token>``.
"""

from __future__ import annotations

import json
from typing import Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlsplit

from loro import Frontiers, LoroDoc

# Message types (byte 0 of a frame).
SYNC_REQUEST = 0x01  # client -> server: the client's version vector, empty when it has nothing
SYNC_SNAPSHOT = 0x02  # server -> client: a Loro snapshot
UPDATE = 0x03  # both ways: Loro update bytes
SYNC_DONE = 0x04  # server -> client: the server's version vector
PRESENCE = 0x05  # both ways: EphemeralStore encoded bytes
PRESENCE_REQUEST = 0x06  # client -> server, empty: answered with PRESENCE (all states)
PING = 0x07
PONG = 0x08
ERROR = 0x09  # server -> client: UTF-8 JSON {"code", "message"}
# server -> client: UTF-8 JSON {"access", "kind"}. The first frame of an admitted
# connection, sent again when its access level changes.
WELCOME = 0x0A

MESSAGE_NAMES = {
    SYNC_REQUEST: "SYNC_REQUEST",
    SYNC_SNAPSHOT: "SYNC_SNAPSHOT",
    UPDATE: "UPDATE",
    SYNC_DONE: "SYNC_DONE",
    PRESENCE: "PRESENCE",
    PRESENCE_REQUEST: "PRESENCE_REQUEST",
    PING: "PING",
    PONG: "PONG",
    ERROR: "ERROR",
    WELCOME: "WELCOME",
}

# Error codes carried by an ERROR frame.
ERROR_READ_ONLY = "read_only"
ERROR_KIND_MISMATCH = "kind_mismatch"
ERROR_INVALID = "invalid"

# WebSocket close codes.
CLOSE_NO_TOKEN = 4001
CLOSE_REFUSED = 4003
CLOSE_UNKNOWN_KIND = 4004
# Standard codes: the server is shutting down (1001), the room is going away
# and may be joined again (1012), this connection cannot keep up with the
# room (1013). A client reconnects after each of them.
CLOSE_GOING_AWAY = 1001
CLOSE_ROOM_RESTART = 1012
CLOSE_TRY_AGAIN = 1013
# What a host closes a connection with when its token expired or was revoked
# while it was connected (`RoomServer.close_connection`).
CLOSE_TOKEN_EXPIRED = 1008
# The room is open elsewhere, in a way that excludes this one (a notebook
# open in another collaboration mode): a host refuses the connection with it
# until the other room empties. A client keeps reconnecting.
CLOSE_OPEN_ELSEWHERE = 4009
# A client never reconnects after one of these.
FATAL_CLOSE_CODES = frozenset({CLOSE_NO_TOKEN, CLOSE_REFUSED, CLOSE_UNKNOWN_KIND})
# After one of these a client whose token can be renewed asks for a new one
# and retries, once.
RENEWABLE_CLOSE_CODES = frozenset({CLOSE_TOKEN_EXPIRED, CLOSE_REFUSED})

# Structure kinds.
KIND_DOCUMENT = "document"
KIND_DECK = "deck"
KIND_SPREADSHEET = "spreadsheet"
KIND_NOTEBOOK = "notebook"
KIND_BOARD = "board"
KINDS = (KIND_DOCUMENT, KIND_DECK, KIND_SPREADSHEET, KIND_NOTEBOOK, KIND_BOARD)

# Access levels of a connection.
ACCESS_UPDATE = "update"
ACCESS_VIEW = "view"

# Every room has a root LoroMap `meta` = {"kind", "schema"}.
META_MAP = "meta"
META_KIND = "kind"
META_SCHEMA = "schema"
SCHEMA_VERSION = 1
# A room server may add `join`, a counter: it writes it to give a history with
# many concurrent heads a single one (see `RoomServer(join_heads=...)`). It
# says nothing about the content.
META_JOIN = "join"

# Presence states expire when their peer stays silent this long.
PRESENCE_TIMEOUT_MS = 30_000

# Origin given to what is imported from the network, so an observer can tell
# it from a local commit.
REMOTE_ORIGIN = "loro-sync:remote"
# Several updates imported in one pass are reported by Loro as a checkout,
# with this origin of its own.
BATCH_ORIGIN = "checkout"
# The origins of what came from the network.
REMOTE_ORIGINS = frozenset({REMOTE_ORIGIN, BATCH_ORIGIN})
# Origin of the server's commit that joins the heads of a room. Undo managers
# exclude the `sync-` prefix.
JOIN_ORIGIN = "sync-join"

# An empty version vector encodes to this single byte.
_EMPTY_VERSION = b"\x00"

_ERROR_PREFIX = bytes((ERROR,))


class ProtocolError(ValueError):
    """A frame that is not part of the protocol."""


def encode(message_type: int, payload: bytes = b"") -> bytes:
    """A frame: the type byte followed by the payload."""
    return bytes((message_type,)) + payload


def decode(frame: bytes) -> Tuple[int, bytes]:
    """The type and payload of a frame."""
    if not isinstance(frame, (bytes, bytearray, memoryview)):
        raise ProtocolError("Frames are binary")
    if len(frame) == 0:
        raise ProtocolError("Empty frame")
    message_type = frame[0]
    if message_type not in MESSAGE_NAMES:
        raise ProtocolError(f"Unknown message type {message_type:#04x}")
    return message_type, bytes(frame[1:])


def encode_error(code: str, message: str = "") -> bytes:
    """An ERROR frame."""
    return _ERROR_PREFIX + json.dumps(
        {"code": code, "message": message}, separators=(",", ":")
    ).encode("utf-8")


def decode_error(payload: bytes) -> Tuple[str, str]:
    """The code and message of an ERROR payload."""
    try:
        data = json.loads(bytes(payload).decode("utf-8"))
        return str(data["code"]), str(data.get("message", ""))
    except (ValueError, KeyError, TypeError) as error:
        raise ProtocolError(f"Malformed ERROR payload: {error}") from error


def encode_welcome(access: str, kind: str) -> bytes:
    """A WELCOME frame."""
    return bytes((WELCOME,)) + json.dumps(
        {"access": access, "kind": kind}, separators=(",", ":")
    ).encode("utf-8")


def decode_welcome(payload: bytes) -> Tuple[str, str]:
    """The access level and kind of a WELCOME payload."""
    try:
        data = json.loads(bytes(payload).decode("utf-8"))
        access, kind = data["access"], data["kind"]
    except (ValueError, KeyError, TypeError) as error:
        raise ProtocolError(f"Malformed WELCOME payload: {error}") from error
    if access not in (ACCESS_UPDATE, ACCESS_VIEW) or not isinstance(kind, str):
        raise ProtocolError(f"Malformed WELCOME payload: {data!r}")
    return access, kind


def is_empty_version(payload: bytes) -> bool:
    """Whether a SYNC_REQUEST payload says the client has nothing."""
    return len(payload) == 0 or payload == _EMPTY_VERSION


def frontier_heads(frontiers: Frontiers) -> int:
    """How many heads a history has: the changes nothing follows yet."""
    # Frontiers encode as a list of ids, its length first (LEB128).
    count = shift = 0
    for byte in frontiers.encode():
        count |= (byte & 0x7F) << shift
        if byte < 0x80:
            return count
        shift += 7
    raise ProtocolError("Unreadable frontiers")


def room_url(base: str, kind: str, room_id: str, token: Optional[str] = None) -> str:
    """The URL of a room: ``<base>/<kind>/<id>?token=<token>``."""
    url = f"{base.rstrip('/')}/{quote(kind, safe='')}/{quote(room_id, safe='')}"
    if token:
        url += f"?token={quote(token, safe='')}"
    return url


def parse_room_path(path: str) -> Tuple[str, str, Optional[str]]:
    """The kind, id and token of a request path (its last two segments and query).

    The kind is returned as written: whether it is a known one is the server's
    answer to give (close code 4004).
    """
    parts = urlsplit(path)
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if len(segments) < 2:
        raise ProtocolError(f"Not a room path: {parts.path!r}")
    token = parse_qs(parts.query).get("token", [None])[0]
    return segments[-2], segments[-1], token or None


def write_meta(doc: LoroDoc, kind: str) -> None:
    """Write the room's `meta` map. The caller commits."""
    meta = doc.get_map(META_MAP)
    meta.insert(META_KIND, kind)
    meta.insert(META_SCHEMA, SCHEMA_VERSION)


def read_kind(doc: LoroDoc) -> Optional[str]:
    """The kind recorded in the room's `meta` map, if it was seeded."""
    value = doc.get_map(META_MAP).get(META_KIND)
    if value is None:
        return None
    kind = getattr(value, "value", None)
    return kind if isinstance(kind, str) else None
