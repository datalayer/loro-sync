# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""A room server for Loro documents, independent of any web framework.

A host (the `websockets` library, Starlette, Tornado, ...) accepts WebSocket
connections and hands them to a `RoomServer`:

    connection = await server.connect(kind, room_id, token, send, close)
    ...
    server.receive(connection, frame)      # for every binary frame
    ...
    await server.disconnect(connection)    # when the socket ends

`send(frame: bytes)` and `close(code: int, reason: str)` are the host's
coroutines for that socket.

What makes it fast:

- `receive` is a plain function: an update is queued, and the updates that
  arrived in the same turn of the event loop are imported together, in one
  pass over the document. One peer's updates are then queued as received
  for every other connection; a burst of several peers is exported once, as
  one update, and that one frame is queued for every connection. No lock,
  no await, nothing encoded per connection, nothing logged. The more a room
  is loaded, the larger its batches and the fewer its frames per edit.
- a room that many peers edit at once is joined: when its history has more
  than `join_heads` concurrent heads the server writes one small change that
  follows them all, so the next edit of every peer names one predecessor,
  not one per peer. Without it each update grows with the number of peers
  editing, and so does the cost of importing it.
- every connection has its own send queue and writer task, so a slow peer
  delays nobody; one that falls too far behind is closed and catches up by
  version vector when it reconnects.
- a joining or reconnecting client gets only what it lacks; the snapshot sent
  to newcomers is exported once and reused until the room changes.
- saving is debounced and happens only when the room changed.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from loro import EphemeralStore, ExportMode, LoroDoc, VersionVector

from .._loro import LoroError, loro_call
from ..kinds import KindHandler, default_handlers
from ..protocol import (
    ACCESS_UPDATE,
    ACCESS_VIEW,
    CLOSE_NO_TOKEN,
    CLOSE_REFUSED,
    CLOSE_ROOM_RESTART,
    CLOSE_TRY_AGAIN,
    CLOSE_UNKNOWN_KIND,
    ERROR_INVALID,
    ERROR_KIND_MISMATCH,
    ERROR_READ_ONLY,
    JOIN_ORIGIN,
    META_JOIN,
    META_MAP,
    PING,
    PONG,
    PRESENCE,
    PRESENCE_REQUEST,
    PRESENCE_TIMEOUT_MS,
    REMOTE_ORIGIN,
    SYNC_DONE,
    SYNC_REQUEST,
    SYNC_SNAPSHOT,
    UPDATE,
    encode_error,
    encode_welcome,
    frontier_heads,
    is_empty_version,
    read_kind,
)
from .store import LocalDirectoryStore, RoomStore

logger = logging.getLogger(__name__)

Send = Callable[[bytes], Awaitable[None]]
Close = Callable[[int, str], Awaitable[None]]
RoomKey = Tuple[str, str]

_SNAPSHOT = bytes((SYNC_SNAPSHOT,))
_UPDATE = bytes((UPDATE,))
_DONE = bytes((SYNC_DONE,))
_PRESENCE = bytes((PRESENCE,))
_PONG = bytes((PONG,))
_READ_ONLY = encode_error(ERROR_READ_ONLY, "This connection may only view the room")

_connection_ids = itertools.count(1)

# More concurrent heads than this in a room's history and the server joins them.
JOIN_HEADS = 8


class ConnectionRefused(Exception):
    """The connection was not admitted; its socket has been closed with `code`.

    An admission callback raises it to choose the close code and reason.
    """

    def __init__(self, code: int, reason: str, error: Optional[str] = None):
        super().__init__(f"{code} {reason}")
        self.code = code
        self.reason = reason
        self.error = error


class KindMismatch(Exception):
    """The room exists with another kind than the one asked for."""


class RoomLoadError(Exception):
    """What is stored for the room cannot be loaded."""


@dataclass
class AdmissionRequest:
    """What an admission callback decides on.

    `context` is whatever the host passed to `connect` (its socket, its
    request). The callback may set `user`: it is kept on the connection.
    """

    kind: str
    room_id: str
    token: Optional[str]
    context: Any = None
    user: Any = None


# Returns the access level, `update` or `view`, or None to refuse (4003). To
# refuse with another close code it raises `ConnectionRefused(code, reason)`:
# 4009 while the room is open elsewhere, which clients retry.
Admit = Callable[[AdmissionRequest], Awaitable[Optional[str]]]


class Connection:
    """One socket in a room."""

    __slots__ = (
        "id",
        "room",
        "access",
        "request",
        "user",
        "opened_at",
        "last_seen_at",
        "synced",
        "closed",
        "presence_keys",
        "_send",
        "_close",
        "_queue",
        "_queued_bytes",
        "_max_queued_bytes",
        "_writer",
    )

    def __init__(
        self,
        room: "Room",
        access: str,
        request: AdmissionRequest,
        send: Send,
        close: Close,
        max_queued_bytes: int,
    ):
        self.id = f"c{next(_connection_ids)}"
        self.room = room
        self.access = access
        self.request = request
        self.user = request.user
        self.opened_at = time.time()
        self.last_seen_at = time.monotonic()
        self.synced = False
        self.closed = False
        # The presence keys this connection brought in: removed when it leaves.
        self.presence_keys: Set[str] = set()
        self._send = send
        self._close = close
        self._queue: "asyncio.Queue[Any]" = asyncio.Queue()
        self._queued_bytes = 0
        self._max_queued_bytes = max_queued_bytes
        self._writer = asyncio.get_running_loop().create_task(self._write())

    @property
    def token(self) -> Optional[str]:
        return self.request.token

    @property
    def can_update(self) -> bool:
        return self.access == ACCESS_UPDATE

    def send(self, frame: bytes) -> None:
        """Queue a frame for this socket. Never blocks."""
        if self.closed:
            return
        self._queued_bytes += len(frame)
        if self._queued_bytes > self._max_queued_bytes:
            # Too far behind to be worth feeding: drop what is queued and let
            # the client come back and catch up by version vector.
            logger.warning(
                "Connection %s of room %s/%s is too slow, closing it",
                self.id, self.room.kind, self.room.id,
            )
            self._end(CLOSE_TRY_AGAIN, "too slow", drop_queued=True)
            # Not from here: this may run inside a Loro callback.
            self.room._loop.call_soon(self.room._detach, self)
            return
        self._queue.put_nowait(frame)

    def _end(self, code: int, reason: str, drop_queued: bool = False) -> None:
        """Stop accepting frames; the writer sends what is queued, then closes."""
        if self.closed:
            return
        self.closed = True
        if drop_queued:
            while not self._queue.empty():
                self._queue.get_nowait()
        self._queue.put_nowait((code, reason))

    async def _write(self) -> None:
        queue = self._queue
        try:
            while True:
                item = await queue.get()
                if type(item) is tuple:
                    await self._close(item[0], item[1])
                    return
                self._queued_bytes -= len(item)
                await self._send(item)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # The socket is gone; the host's read loop ends and disconnects.
            self.closed = True
            logger.debug("Connection %s stopped sending: %s", self.id, error)

    async def _finish(self, timeout: float = 5.0) -> None:
        """Wait for the writer to send what is queued and close the socket."""
        writer = self._writer
        if writer.done():
            return
        # `wait` does not raise when the writer was cancelled meanwhile (the
        # host saw the socket end and disconnected).
        _, pending = await asyncio.wait({writer}, timeout=timeout)
        if pending:
            writer.cancel()


class Room:
    """A live room: one Loro document, its presence, its connections.

    To edit the room in process, change `room.doc` and call `room.commit()`:
    the update goes to every connection and the room is saved like after any
    other change.
    """

    def __init__(
        self,
        server: "RoomServer",
        kind: str,
        room_id: str,
        handler: KindHandler,
        doc: LoroDoc,
    ):
        self.server = server
        self.kind = kind
        self.id = room_id
        self.handler = handler
        self._doc = doc
        # Update frames received and not imported yet, with their connection.
        self._incoming: List[Tuple[Connection, bytes]] = []
        self._drain_scheduled = False
        self.presence = EphemeralStore(server.presence_timeout_ms)
        self.connections: Dict[str, Connection] = {}
        # An always-on room is never evicted for being idle.
        self.always_on = False
        self.closed = False
        self.dirty = False
        self.canonical_dirty = False
        self.kind_confirmed = read_kind(doc) == kind
        self.opened_at = time.time()
        self.last_change_at = 0.0
        self.last_saved_at = 0.0
        self.last_canonical_at = 0.0
        self._first_dirty_at = 0.0
        self._snapshot_frame: Optional[bytes] = None
        self._presence_sender: Optional[Connection] = None
        self._flush_lock = asyncio.Lock()
        self._autosave_handle: Optional[asyncio.TimerHandle] = None
        self._evict_handle: Optional[asyncio.TimerHandle] = None
        self._loop = asyncio.get_running_loop()
        self._thread = threading.get_ident()
        self._subscriptions = [
            doc.subscribe_local_update(self._on_local_update),
            self.presence.subscribe(self._on_presence_event),
            self.presence.subscribe_local_updates(self._on_local_presence),
        ]

    @property
    def key(self) -> RoomKey:
        return (self.kind, self.id)

    @property
    def doc(self) -> LoroDoc:
        """The room's document, with every update received so far."""
        if self._incoming and threading.get_ident() == self._thread:
            self._drain()
        return self._doc

    # -- document

    def version(self) -> bytes:
        """The room's encoded version vector."""
        return self.doc.oplog_vv.encode()

    def snapshot(self) -> bytes:
        """The room's Loro snapshot (full history, so that any client's later
        updates still apply)."""
        return self._snapshot()[1:]

    def _snapshot(self) -> bytes:
        doc = self.doc  # with what was received: that drops a snapshot kept from before
        frame = self._snapshot_frame
        if frame is None:
            frame = self._snapshot_frame = _SNAPSHOT + doc.export(ExportMode.Snapshot())
        return frame

    def updates_since(self, version: bytes) -> bytes:
        """The updates a peer at `version` (an encoded version vector) lacks."""
        return loro_call(self.doc.export, ExportMode.Updates(loro_call(VersionVector.decode, version)))

    def export_canonical(self) -> Any:
        """The room in its kind's canonical format."""
        return self.handler.export_canonical(self.doc)

    def commit(self, origin: Optional[str] = None) -> None:
        """Commit an in-process edit of `room.doc` and send it to the room."""
        if origin is not None:
            self.doc.set_next_commit_origin(origin)
        self.doc.commit()

    def apply_update(self, update: bytes) -> None:
        """Import Loro update bytes made elsewhere and send them to the room."""
        loro_call(self.doc.import_with, update, REMOTE_ORIGIN)
        self._changed()
        self.broadcast(_UPDATE + update)

    def broadcast(self, frame: bytes, exclude: Optional[Connection] = None) -> None:
        """Queue a frame for every synced connection but `exclude`."""
        for connection in self.connections.values():
            if connection is not exclude and connection.synced:
                connection.send(frame)

    # -- updates from the connections

    def _receive_update(self, connection: Connection, frame: bytes) -> None:
        """Queue an UPDATE frame: imported with the others of this turn of the loop."""
        self._incoming.append((connection, frame))
        if not self.kind_confirmed:
            # Its kind is checked before anything else is taken.
            self._drain()
        elif not self._drain_scheduled:
            self._drain_scheduled = True
            self._loop.call_soon(self._drain_due)

    def _drain_due(self) -> None:
        self._drain_scheduled = False
        self._drain()

    def _drain(self) -> None:
        """Import the queued updates in one pass and relay them."""
        incoming = self._incoming
        if not incoming:
            return
        self._incoming = []
        if self.closed:
            return
        doc = self._doc
        accepted = incoming
        merged: Optional[bytes] = None
        if len(incoming) > 1 and self.kind_confirmed:
            before = doc.oplog_vv
            try:
                loro_call(doc.import_batch, [frame[1:] for _, frame in incoming])
                # What the merge of a burst needed is not kept until the next one.
                doc.free_diff_calculator()
            except LoroError:
                # One of them does not import: one by one says which. Those
                # the batch took are imported again, which changes nothing.
                accepted = self._import_each(incoming)
            else:
                first = incoming[0][0]
                if any(sender is not first for sender, _ in incoming):
                    # A burst of several peers leaves as one update, encoded
                    # once: a frame per connection, not one per update.
                    merged = _UPDATE + doc.export(ExportMode.Updates(before))
        else:
            accepted = self._import_each(incoming)
        if not accepted:
            return
        self._changed()
        if merged is not None:
            self.broadcast(merged)
        else:
            connections = self.connections.values()
            for sender, frame in accepted:
                for connection in connections:
                    if connection is not sender and connection.synced:
                        connection.send(frame)
        self._join()

    def _import_each(self, incoming: List[Tuple[Connection, bytes]]) -> List[Tuple[Connection, bytes]]:
        doc = self._doc
        accepted = []
        for item in incoming:
            connection, frame = item
            try:
                loro_call(doc.import_with, frame[1:], REMOTE_ORIGIN)
            except LoroError as error:
                connection.send(encode_error(ERROR_INVALID, str(error)))
                continue
            if not self.kind_confirmed and not self.server._confirm_kind(self, connection):
                # The room is dropped: nothing of it is relayed.
                return []
            accepted.append(item)
        return accepted

    def _join(self) -> None:
        """Write the change that follows every head, when there are too many.

        A peer's next edit names the heads it knows as its predecessors: with
        N peers editing at once that is N of them in every update. After this
        change it is one.
        """
        limit = self.server.join_heads
        if not limit or not self.kind_confirmed:
            return
        doc = self._doc
        if frontier_heads(doc.oplog_frontiers) <= limit:
            return
        meta = doc.get_map(META_MAP)
        count = getattr(meta.get(META_JOIN), "value", None)
        # A new value each time: writing the same one again makes no change.
        meta.insert(META_JOIN, count + 1 if isinstance(count, int) else 1)
        self.commit(JOIN_ORIGIN)

    # -- subscriptions

    def _on_local_update(self, update: bytes) -> bool:
        if threading.get_ident() == self._thread:
            self._relay_local(update)
        else:
            self._loop.call_soon_threadsafe(self._relay_local, update)
        return True

    def _relay_local(self, update: bytes) -> None:
        self._changed()
        self.broadcast(_UPDATE + update)

    def _on_presence_event(self, event: Any) -> bool:
        sender = self._presence_sender
        if sender is not None:
            if event.added:
                sender.presence_keys.update(event.added)
            if event.updated:
                sender.presence_keys.update(event.updated)
        return True

    def _on_local_presence(self, update: bytes) -> bool:
        # A state the server removed itself (its connection left).
        frame = _PRESENCE + update
        if threading.get_ident() == self._thread:
            self.broadcast(frame)
        else:
            self._loop.call_soon_threadsafe(self.broadcast, frame)
        return True

    # -- change tracking and autosave

    def _changed(self) -> None:
        self.dirty = True
        self.canonical_dirty = True
        self._snapshot_frame = None
        now = time.monotonic()
        self.last_change_at = now
        if self._autosave_handle is None and not self.closed:
            self._first_dirty_at = now
            self._autosave_handle = self._loop.call_later(
                self.server.autosave_delay, self._autosave_due
            )

    def _autosave_due(self) -> None:
        self._autosave_handle = None
        if not self.dirty or self.closed:
            return
        server = self.server
        now = time.monotonic()
        quiet = now - self.last_change_at
        waited = now - self._first_dirty_at
        if quiet < server.autosave_delay and waited < server.autosave_max_delay:
            # Still being edited: wait for a pause, but not forever.
            self._autosave_handle = self._loop.call_later(
                min(server.autosave_delay - quiet, server.autosave_max_delay - waited),
                self._autosave_due,
            )
            return
        server._spawn(server._autosave(self))

    def _cancel_timers(self) -> None:
        for handle in (self._autosave_handle, self._evict_handle):
            if handle is not None:
                handle.cancel()
        self._autosave_handle = None
        self._evict_handle = None

    # -- connections

    def _detach(self, connection: Connection) -> bool:
        """Take a connection out of the room and remove its presence."""
        if self.connections.pop(connection.id, None) is None:
            return False
        for key in connection.presence_keys:
            self.presence.delete(key)
        connection.presence_keys.clear()
        if not self.connections and not self.closed:
            self.server._room_emptied(self)
        return True


class RoomServer:
    """Rooms of Loro documents, their connections and their persistence.

    Args:
        store: where rooms are kept; a `LocalDirectoryStore` by default.
        admit: decides the access level of a connection (`update`, `view`) or
            refuses it (None). Without one, everybody may update.
        handlers: the kind handlers, by kind; `default_handlers()` by default.
        require_token: refuse (4001) a connection that brings no token.
        autosave_delay: seconds of quiet after a change before the room is saved.
        autosave_max_delay: a room that never goes quiet is saved this often.
        canonical_interval: during editing, the canonical format is saved at
            most this often; it is always saved when the room empties, is
            flushed or evicted.
        idle_timeout: seconds an empty room stays in memory.
        max_queued_bytes: what may wait in one connection's send queue before
            the connection is closed as too slow.
        join_heads: a room whose history has more concurrent heads than this
            is joined by a change of the server's (`meta.join`), so that
            updates stay small however many peers edit at once. 0 never joins.
    """

    def __init__(
        self,
        store: Optional[RoomStore] = None,
        *,
        admit: Optional[Admit] = None,
        handlers: Optional[Dict[str, KindHandler]] = None,
        require_token: bool = False,
        autosave_delay: float = 2.0,
        autosave_max_delay: float = 30.0,
        canonical_interval: float = 60.0,
        idle_timeout: float = 60.0,
        presence_timeout_ms: int = PRESENCE_TIMEOUT_MS,
        max_queued_bytes: int = 64 * 1024 * 1024,
        join_heads: int = JOIN_HEADS,
    ):
        self.store: RoomStore = store if store is not None else LocalDirectoryStore()
        self.admit = admit
        self.handlers = handlers if handlers is not None else default_handlers()
        self.require_token = require_token
        self.autosave_delay = autosave_delay
        self.autosave_max_delay = autosave_max_delay
        self.canonical_interval = canonical_interval
        self.idle_timeout = idle_timeout
        self.presence_timeout_ms = presence_timeout_ms
        self.max_queued_bytes = max_queued_bytes
        self.join_heads = join_heads
        self.rooms: Dict[RoomKey, Room] = {}
        self._opening: Dict[RoomKey, "asyncio.Future[Room]"] = {}
        self._tasks: Set["asyncio.Task[Any]"] = set()

    # -- rooms

    def get_room(self, kind: str, room_id: str) -> Optional[Room]:
        """The live room, if it is in memory."""
        return self.rooms.get((kind, room_id))

    def live_rooms(self) -> List[Room]:
        return list(self.rooms.values())

    async def open_room(self, kind: str, room_id: str) -> Room:
        """The live room, loaded if it is not in memory.

        Cold load: the stored snapshot if there is one, else the stored
        canonical format, else the kind's seed. Concurrent opens of one room
        share one load. Raises `KeyError` for an unknown kind, `KindMismatch`,
        `RoomLoadError`.
        """
        key = (kind, room_id)
        room = self.rooms.get(key)
        if room is None:
            opening = self._opening.get(key)
            if opening is None:
                opening = asyncio.get_running_loop().create_future()
                self._opening[key] = opening
                try:
                    room = await self._load(kind, room_id)
                except BaseException as error:
                    opening.set_exception(error)
                    opening.exception()  # retrieved: nobody else may be waiting
                    raise
                else:
                    self.rooms[key] = room
                    opening.set_result(room)
                finally:
                    del self._opening[key]
                if not room.connections:
                    self._room_emptied(room)
            else:
                room = await asyncio.shield(opening)
        return room

    async def pin_room(self, kind: str, room_id: str) -> Room:
        """Keep a room in memory, loaded if it is not, while nobody is
        connected to it: for a host that works on the room itself (a kernel
        writing a notebook's outputs). Its `always_on` is True until
        `unpin_room`. Raises what `open_room` raises.
        """
        room = await self.open_room(kind, room_id)
        room.always_on = True
        if room._evict_handle is not None:
            room._evict_handle.cancel()
            room._evict_handle = None
        return room

    def unpin_room(self, kind: str, room_id: str) -> bool:
        """Let a pinned room go: with nobody connected it is saved at once
        and leaves memory after the idle timeout, like any room that empties.
        False when the room is not in memory.
        """
        room = self.rooms.get((kind, room_id))
        if room is None:
            return False
        if room.always_on:
            room.always_on = False
            if not room.connections:
                self._room_emptied(room)
        return True

    async def _load(self, kind: str, room_id: str) -> Room:
        handler = self.handlers[kind]
        doc = LoroDoc()
        seeded = False
        snapshot = await self.store.load_snapshot(kind, room_id)
        if snapshot:
            try:
                loro_call(doc.import_, snapshot)
            except LoroError as error:
                raise RoomLoadError(f"Snapshot of {kind}/{room_id} does not load: {error}") from error
            recorded = read_kind(doc)
            if recorded is not None and recorded != kind:
                raise KindMismatch(f"Room {room_id} is a {recorded}, not a {kind}")
            if recorded is None and handler.seeds:
                raise RoomLoadError(f"Snapshot of {kind}/{room_id} has no meta map")
        else:
            data = await self.store.load_canonical(kind, room_id) if handler.canonical else None
            if data is not None:
                try:
                    handler.import_canonical(doc, data)
                except (ValueError, TypeError, KeyError) as error:
                    raise RoomLoadError(
                        f"Canonical format of {kind}/{room_id} does not load: {error}"
                    ) from error
                seeded = True
            elif handler.seeds:
                handler.seed(doc)
                seeded = True
            doc.commit()
        room = Room(self, kind, room_id, handler, doc)
        if seeded:
            # Saved soon, so that the next cold load finds the same history.
            room._changed()
            room.canonical_dirty = data is None
        logger.debug("Opened room %s/%s", kind, room_id)
        return room

    async def flush(self, kind: str, room_id: str, *, canonical: bool = True) -> bool:
        """Save a live room now if it changed. False when it is not in memory."""
        room = self.rooms.get((kind, room_id))
        if room is None:
            return False
        await self.flush_room(room, canonical=canonical)
        return True

    async def flush_room(self, room: Room, *, canonical: bool = True) -> None:
        """Save a room now if it changed. Raises what the store raises."""
        handler = room.handler
        async with room._flush_lock:
            room._drain()
            if room.dirty:
                snapshot = room.snapshot()
                # Cleared before the save: a change made during it marks the
                # room again.
                room.dirty = False
                try:
                    await self.store.save_snapshot(room.kind, room.id, snapshot)
                except BaseException:
                    room.dirty = True
                    raise
                room.last_saved_at = time.time()
            if canonical and room.canonical_dirty and handler.canonical:
                data = handler.export_canonical(room.doc)
                room.canonical_dirty = False
                try:
                    await self.store.save_canonical(room.kind, room.id, data)
                except BaseException:
                    room.canonical_dirty = True
                    raise
                room.last_canonical_at = time.monotonic()

    async def flush_all(self, *, canonical: bool = True) -> Dict[RoomKey, bool]:
        """Save every live room that changed; the result says which succeeded."""
        results: Dict[RoomKey, bool] = {}
        for room in list(self.rooms.values()):
            try:
                await self.flush_room(room, canonical=canonical)
                results[room.key] = True
            except Exception:
                logger.exception("Saving room %s/%s failed", room.kind, room.id)
                results[room.key] = False
        return results

    async def evict(
        self,
        kind: str,
        room_id: str,
        *,
        save: bool = True,
        code: int = CLOSE_ROOM_RESTART,
        reason: str = "room closed",
    ) -> bool:
        """Close a live room: close its connections, save it, forget it.

        With `save=False` what was not saved yet is discarded. If saving
        fails the error is raised and the room stays in memory, without its
        connections. False when the room is not in memory.
        """
        key = (kind, room_id)
        room = self.rooms.get(key)
        if room is None:
            return False
        if save:
            # What was received is relayed and saved before anybody is closed.
            room._drain()
        closing = self._detach_all(room, code, reason)
        try:
            if save:
                try:
                    await self.flush_room(room, canonical=True)
                except BaseException:
                    # Still dirty and still in memory: tried again later.
                    if not room.always_on and room._evict_handle is None:
                        room._evict_handle = room._loop.call_later(
                            self.idle_timeout, self._evict_if_idle, room
                        )
                    raise
            if self.rooms.get(key) is room:
                del self.rooms[key]
            room.closed = True
            room._cancel_timers()
            # Whoever joined while the room was being saved goes too.
            closing += self._detach_all(room, code, reason)
            for subscription in room._subscriptions:
                subscription.unsubscribe()
        finally:
            if closing:
                await asyncio.gather(*(connection._finish() for connection in closing))
        logger.debug("Evicted room %s/%s", kind, room_id)
        return True

    close_room = evict

    def _detach_all(self, room: Room, code: int, reason: str) -> List[Connection]:
        connections = list(room.connections.values())
        room.connections.clear()
        for connection in connections:
            connection.presence_keys.clear()
            connection._end(code, reason)
        return connections

    def _room_emptied(self, room: Room) -> None:
        self._spawn(self._idle(room))

    async def _idle(self, room: Room) -> None:
        """An empty room is saved at once and forgotten after the idle timeout."""
        try:
            await self.flush_room(room, canonical=True)
        except Exception:
            logger.exception("Saving room %s/%s failed", room.kind, room.id)
        if room.closed or room.connections or room.always_on:
            return
        if room._evict_handle is not None:
            room._evict_handle.cancel()
        room._evict_handle = room._loop.call_later(self.idle_timeout, self._evict_if_idle, room)

    def _evict_if_idle(self, room: Room) -> None:
        room._evict_handle = None
        if room.closed or room.connections or room.always_on:
            return
        if self.rooms.get(room.key) is room:
            self._spawn(self._evict_idle(room))

    async def _evict_idle(self, room: Room) -> None:
        try:
            await self.evict(room.kind, room.id, save=True)
        except Exception:
            logger.exception("Saving room %s/%s failed", room.kind, room.id)

    async def _autosave(self, room: Room) -> None:
        canonical = time.monotonic() - room.last_canonical_at >= self.canonical_interval
        try:
            await self.flush_room(room, canonical=canonical)
        except Exception:
            logger.exception("Saving room %s/%s failed", room.kind, room.id)
        if room.dirty and room._autosave_handle is None and not room.closed:
            # Failed, or changed while it was being saved.
            room._first_dirty_at = time.monotonic()
            room._autosave_handle = room._loop.call_later(self.autosave_delay, room._autosave_due)

    def _spawn(self, coroutine: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- connections

    async def connect(
        self,
        kind: str,
        room_id: str,
        token: Optional[str],
        send: Send,
        close: Close,
        *,
        context: Any = None,
    ) -> Connection:
        """Admit a socket into a room.

        When it is refused, the socket is closed with the protocol's code
        (after an ERROR frame when the protocol has one for the case) and
        `ConnectionRefused` is raised: the host only has to stop.
        """
        if kind not in self.handlers:
            await self._refuse(send, close, CLOSE_UNKNOWN_KIND, f"unknown kind {kind!r}")
        if self.require_token and not token:
            await self._refuse(send, close, CLOSE_NO_TOKEN, "no token")
        request = AdmissionRequest(kind=kind, room_id=room_id, token=token, context=context)
        try:
            access = await self._access(request)
        except ConnectionRefused as refusal:
            # The admission callback's own close code and reason.
            await self._refuse(send, close, refusal.code, refusal.reason, refusal.error)
        if access is None:
            await self._refuse(send, close, CLOSE_REFUSED, "refused")
        while True:
            try:
                room = await self.open_room(kind, room_id)
            except KindMismatch as error:
                await self._refuse(send, close, CLOSE_REFUSED, "kind mismatch", ERROR_KIND_MISMATCH, str(error))
            except (RoomLoadError, ValueError) as error:
                logger.error("Room %s/%s cannot be opened: %s", kind, room_id, error)
                await self._refuse(send, close, CLOSE_REFUSED, "invalid room", ERROR_INVALID, str(error))
            # Evicted between the load and here: load it again.
            if not room.closed and self.rooms.get(room.key) is room:
                break
        connection = Connection(room, access, request, send, close, self.max_queued_bytes)
        room.connections[connection.id] = connection
        # First frame: the client knows its access level before it syncs.
        connection.send(encode_welcome(access, kind))
        if room._evict_handle is not None:
            room._evict_handle.cancel()
            room._evict_handle = None
        return connection

    async def _access(self, request: AdmissionRequest) -> Optional[str]:
        if self.admit is None:
            return ACCESS_UPDATE
        access = await self.admit(request)
        if access is None:
            return None
        if access not in (ACCESS_UPDATE, ACCESS_VIEW):
            raise ValueError(f"Unknown access level {access!r}")
        return access

    @staticmethod
    async def _refuse(
        send: Send,
        close: Close,
        code: int,
        reason: str,
        error: Optional[str] = None,
        message: str = "",
    ) -> None:
        try:
            if error is not None:
                await send(encode_error(error, message))
            await close(code, reason)
        except Exception as failure:
            logger.debug("Closing a refused socket failed: %s", failure)
        raise ConnectionRefused(code, reason, error)

    def receive(self, connection: Connection, frame: bytes) -> None:
        """Handle one frame from a connection. Never blocks, never raises for
        what a client sent: a bad frame is answered with an ERROR frame."""
        if connection.closed:
            return
        connection.last_seen_at = time.monotonic()
        if not isinstance(frame, bytes) or not frame:
            connection.send(encode_error(ERROR_INVALID, "Frames are binary and start with a type byte"))
            return
        message_type = frame[0]
        room = connection.room

        if message_type == UPDATE:
            if connection.access != ACCESS_UPDATE:
                connection.send(_READ_ONLY)
                return
            room._receive_update(connection, frame)

        elif message_type == PRESENCE:
            room._presence_sender = connection
            try:
                loro_call(room.presence.apply, frame[1:])
            except LoroError as error:
                connection.send(encode_error(ERROR_INVALID, str(error)))
                return
            finally:
                room._presence_sender = None
            for other in room.connections.values():
                if other is not connection and other.synced:
                    other.send(frame)

        elif message_type == SYNC_REQUEST:
            payload = frame[1:]
            if is_empty_version(payload):
                connection.send(room._snapshot())
            else:
                try:
                    updates = room.updates_since(payload)
                except LoroError as error:
                    connection.send(encode_error(ERROR_INVALID, str(error)))
                    return
                connection.send(_UPDATE + updates)
            connection.send(_DONE + room.version())
            connection.synced = True

        elif message_type == PRESENCE_REQUEST:
            room.presence.remove_outdated()
            connection.send(_PRESENCE + room.presence.encode_all())

        elif message_type == PING:
            if room._incoming:
                # Answered once the updates received before it are imported
                # (their drain was scheduled first): the PONG says the room
                # holds them, a client's confirmation of its edits.
                room._loop.call_soon(connection.send, _PONG + frame[1:])
            else:
                connection.send(_PONG + frame[1:])

        elif message_type == PONG:
            pass

        else:
            connection.send(encode_error(ERROR_INVALID, f"Unknown message type {message_type:#04x}"))

    def _confirm_kind(self, room: Room, connection: Connection) -> bool:
        """After an update to a room nobody had seeded: is it of the room's kind?"""
        recorded = read_kind(room.doc)
        if recorded is None:
            return True
        if recorded == room.kind:
            room.kind_confirmed = True
            return True
        # The update is already in the document: drop the room unsaved, so
        # that the next connection finds what the store has.
        connection.send(encode_error(ERROR_KIND_MISMATCH, f"Room {room.id} is a {room.kind}, not a {recorded}"))
        room._detach(connection)
        connection._end(CLOSE_REFUSED, "kind mismatch")
        self._spawn(self.evict(room.kind, room.id, save=False))
        return False

    async def disconnect(self, connection: Connection) -> None:
        """The socket ended: take the connection out of its room."""
        connection.room._detach(connection)
        connection.closed = True
        if not connection._writer.done():
            connection._writer.cancel()

    async def close_connection(
        self, connection: Connection, code: int = CLOSE_REFUSED, reason: str = "closed"
    ) -> None:
        """Close a connection's socket and take it out of its room."""
        connection.room._detach(connection)
        connection._end(code, reason)
        await connection._finish()

    async def recheck(self, connection: Connection) -> Optional[str]:
        """Ask the admission callback again for a live connection.

        Its access level is updated, and told to the client with a WELCOME
        frame when it changed; when it is refused now, the connection is
        closed with 4003, or with the code the callback raised. Returns the
        access level, None when refused.
        """
        if connection.closed:
            return None
        request = connection.request
        request.user = None
        try:
            access = await self._access(request)
        except ConnectionRefused as refusal:
            await self.close_connection(connection, refusal.code, refusal.reason)
            return None
        if access is None:
            await self.close_connection(connection, CLOSE_REFUSED, "access revoked")
            return None
        changed = access != connection.access
        connection.access = access
        connection.user = request.user
        if changed:
            connection.send(encode_welcome(access, connection.room.kind))
        return access

    async def recheck_room(self, kind: str, room_id: str) -> Dict[str, Optional[str]]:
        """Recheck every connection of a live room; access level by connection id."""
        room = self.rooms.get((kind, room_id))
        if room is None:
            return {}
        return {c.id: await self.recheck(c) for c in list(room.connections.values())}

    def connections(self) -> List[Connection]:
        """Every live connection, across rooms."""
        return [c for room in self.rooms.values() for c in room.connections.values()]

    def stale_connections(self, idle_seconds: float) -> List[Connection]:
        """The connections that sent nothing for `idle_seconds`. A live client
        pings every 20 seconds, so a long silence is a dead socket the host
        never reported; close them with `close_connection`."""
        limit = time.monotonic() - idle_seconds
        return [c for c in self.connections() if c.last_seen_at < limit]

    # -- shutdown

    async def shutdown(self, *, code: int = 1001, reason: str = "server shutdown") -> None:
        """Close every connection, save every room, forget them all."""
        for room in list(self.rooms.values()):
            try:
                await self.evict(room.kind, room.id, save=True, code=code, reason=reason)
            except Exception:
                logger.exception("Saving room %s/%s failed", room.kind, room.id)
                self.rooms.pop(room.key, None)
                room.closed = True
                room._cancel_timers()
        pending = [task for task in self._tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
