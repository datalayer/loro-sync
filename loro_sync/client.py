# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""An asyncio client of a loro-sync room, for agents and tools.

    async with RoomClient("ws://localhost:3002", "notebook", "nb-1", token=token) as client:
        notebook = NotebookModel(client.doc)
        notebook.add_code_cell("print('hello')")     # committed, so sent
        await client.flush()

The client keeps `client.doc` in step with the room: it sends every local
commit, imports what the room sends, and after a lost connection reconnects
and exchanges only what each side lacks (by version vector).
"""

from __future__ import annotations

import asyncio
import logging
import random
import threading
import time
from typing import Any, Callable, Dict, Optional

from loro import EphemeralStore, ExportMode, LoroDoc, VersionVector

from ._loro import LoroError, loro_call
from .protocol import (
    ACCESS_VIEW,
    ERROR,
    ERROR_KIND_MISMATCH,
    ERROR_READ_ONLY,
    FATAL_CLOSE_CODES,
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
    WELCOME,
    decode_error,
    decode_welcome,
    is_empty_version,
    read_kind,
    room_url,
    write_meta,
)

logger = logging.getLogger(__name__)

MAX_FRAME_SIZE = 256 * 1024 * 1024

_SYNC_REQUEST = bytes((SYNC_REQUEST,))
_UPDATE = bytes((UPDATE,))
_PRESENCE = bytes((PRESENCE,))
_PRESENCE_REQUEST = bytes((PRESENCE_REQUEST,))
_PING = bytes((PING,))
_PONG = bytes((PONG,))

_COLORS = (
    "#ff6b6b", "#4ecdc4", "#45b7d1", "#96ceb4", "#feca57",
    "#ff9ff3", "#54a0ff", "#5f27cd", "#00d2d3", "#ff9f43",
)


class RoomError(Exception):
    """The room cannot be used by this client."""


class RoomRefused(RoomError):
    """The server closed the connection for good (4001, 4003, 4004)."""

    def __init__(self, code: int, reason: str):
        super().__init__(f"Refused by the room server: {code} {reason}")
        self.code = code
        self.reason = reason


class KindMismatchError(RoomError):
    """The room is of another kind than the one this client asked for."""


class RoomClient:
    """A connection to one room, kept alive.

    Args:
        base_url: the server's base URL (``ws://host:port`` or deeper).
        kind: `document`, `deck`, `spreadsheet` or `notebook`.
        room_id: the room's id.
        token: sent as the `token` query parameter.
        doc: the LoroDoc to sync; a new one by default. One that already has
            content catches up instead of loading a snapshot.
        user: this client's identity in presence:
            ``{"id", "name", "color", "avatarUrl"?}``.
        reconnect: reconnect after a lost connection.
        ping_interval: seconds between PING frames; a connection that stays
            silent for `ping_interval + ping_timeout` is dropped and reopened.
        presence_interval: seconds between refreshes of this client's
            presence (states expire after 30 s of silence).
        on_error: called with ``(code, message)`` for every ERROR frame.

    Attributes:
        doc: the synced LoroDoc. Edit it and commit (`client.commit()`, or a
            model's own commit): the update is sent.
        presence: the room's EphemeralStore (peer id as decimal string ->
            presence value).
        synced: whether the handshake with the server is done on the current
            connection.
        access: the access level the server gave this connection (`update`
            or `view`), None before it said.
        read_only: whether the connection may only view the room. Set from
            the server's WELCOME frame, and again whenever the level changes;
            local edits made while read-only are not accepted by the room.
    """

    def __init__(
        self,
        base_url: str,
        kind: str,
        room_id: str,
        *,
        token: Optional[str] = None,
        doc: Optional[LoroDoc] = None,
        user: Optional[Dict[str, Any]] = None,
        reconnect: bool = True,
        ping_interval: float = 20.0,
        ping_timeout: float = 20.0,
        presence_interval: float = 10.0,
        open_timeout: float = 10.0,
        max_backoff: float = 5.0,
        on_error: Optional[Callable[[str, str], None]] = None,
    ):
        self.kind = kind
        self.room_id = room_id
        self.url = room_url(base_url, kind, room_id, token)
        self.doc = doc if doc is not None else LoroDoc()
        self.presence = EphemeralStore(PRESENCE_TIMEOUT_MS)
        self.peer_id = str(self.doc.peer_id)
        self.user = user or {
            "id": self.peer_id,
            "name": "Agent",
            "color": _COLORS[self.doc.peer_id % len(_COLORS)],
        }
        self.reconnect = reconnect
        self.ping_interval = ping_interval
        self.ping_timeout = ping_timeout
        self.presence_interval = presence_interval
        self.open_timeout = open_timeout
        self.max_backoff = max_backoff
        self.on_error = on_error
        self.synced = False
        self.read_only = False
        self.access: Optional[str] = None
        self.last_error: Optional[tuple] = None
        self.connection_count = 0

        self._presence_value: Optional[Dict[str, Any]] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread = 0
        self._task: Optional["asyncio.Task[None]"] = None
        self._heartbeat: Optional["asyncio.Task[None]"] = None
        self._outbox: "asyncio.Queue[bytes]" = asyncio.Queue()
        self._websocket: Any = None
        self._closing = False
        self._fatal: Optional[BaseException] = None
        self._ready: Optional["asyncio.Future[None]"] = None
        self._synced_event = asyncio.Event()
        self._last_received = 0.0
        self._subscriptions = [
            self.doc.subscribe_local_update(self._on_local_update),
            self.presence.subscribe_local_updates(self._on_local_presence),
        ]

    # -- lifecycle

    async def connect(self, timeout: Optional[float] = None) -> "RoomClient":
        """Connect and wait for the first sync.

        Raises `RoomRefused`, `KindMismatchError`, or `TimeoutError` when the
        room is not synced within `timeout` (default: `open_timeout`).
        """
        if self._task is not None:
            raise RuntimeError("Already connected")
        self._loop = asyncio.get_running_loop()
        self._thread = threading.get_ident()
        self._ready = self._loop.create_future()
        self._task = self._loop.create_task(self._run())
        self._heartbeat = self._loop.create_task(self._refresh_presence())
        try:
            await asyncio.wait_for(
                asyncio.shield(self._ready), self.open_timeout if timeout is None else timeout
            )
        except BaseException:
            await self.close()
            raise
        return self

    async def close(self) -> None:
        """Remove this client's presence, send what is queued, disconnect."""
        if self._closing:
            return
        self._closing = True
        if self.synced:
            if self._presence_value is not None:
                self.presence.delete(self.peer_id)
            try:
                await asyncio.wait_for(self._outbox.join(), 2.0)
            except asyncio.TimeoutError:
                pass
        self.synced = False
        self._synced_event.clear()
        for subscription in self._subscriptions:
            subscription.unsubscribe()
        websocket = self._websocket
        if websocket is not None:
            try:
                await websocket.close()
            except Exception:
                pass
        for task in (self._task, self._heartbeat):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass

    async def __aenter__(self) -> "RoomClient":
        return await self.connect()

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def wait_synced(self, timeout: Optional[float] = None) -> None:
        """Wait until the current connection is synced (after a reconnect too)."""
        if self._fatal is not None:
            raise self._fatal
        await asyncio.wait_for(self._synced_event.wait(), timeout)

    async def flush(self, timeout: Optional[float] = None) -> None:
        """Wait until every queued frame was written to the socket."""
        await asyncio.wait_for(self._outbox.join(), timeout)

    # -- document

    def commit(self, origin: Optional[str] = None) -> None:
        """Commit the pending edits of `client.doc`; the update is sent."""
        if origin is not None:
            self.doc.set_next_commit_origin(origin)
        self.doc.commit()

    @property
    def seeded(self) -> bool:
        """Whether the room has its `meta` map (somebody seeded it)."""
        return read_kind(self.doc) is not None

    def write_meta(self) -> None:
        """Write the room's `meta` map: for the client that seeds a room of a
        kind the server does not seed (spreadsheet, deck). The caller commits."""
        write_meta(self.doc, self.kind)

    # -- presence

    def set_presence(self, selection: Any = None, *, focused: bool = True) -> None:
        """Publish this client's presence. `selection` is the kind's own JSON
        (or None); the server never looks at it."""
        self._presence_value = {
            "user": self.user,
            "kind": self.kind,
            "selection": selection,
            "focused": focused,
            "at": int(time.time() * 1000),
        }
        self.presence.set(self.peer_id, self._presence_value)

    def clear_presence(self) -> None:
        """Stop publishing this client's presence."""
        if self._presence_value is not None:
            self._presence_value = None
            self.presence.delete(self.peer_id)

    def peers(self) -> Dict[str, Dict[str, Any]]:
        """The presence of the other peers, by peer id."""
        self.presence.remove_outdated()
        return {
            key: value
            for key, value in self.presence.get_all_states().items()
            if key != self.peer_id
        }

    async def _refresh_presence(self) -> None:
        while True:
            await asyncio.sleep(self.presence_interval)
            if self._presence_value is not None and self.synced:
                self._presence_value["at"] = int(time.time() * 1000)
                self.presence.set(self.peer_id, self._presence_value)

    # -- outgoing

    def _post(self, frame: bytes) -> None:
        if threading.get_ident() == self._thread:
            self._outbox.put_nowait(frame)
        elif self._loop is not None:
            self._loop.call_soon_threadsafe(self._outbox.put_nowait, frame)

    def _on_local_update(self, update: bytes) -> bool:
        # While not synced nothing is queued: the handshake sends what the
        # server lacks.
        if self.synced:
            self._post(_UPDATE + update)
        return True

    def _on_local_presence(self, update: bytes) -> bool:
        if self.synced:
            self._post(_PRESENCE + update)
        return True

    def _drop_outbox(self) -> None:
        while not self._outbox.empty():
            self._outbox.get_nowait()
            self._outbox.task_done()

    async def _write(self, websocket: Any) -> None:
        outbox = self._outbox
        while True:
            frame = await outbox.get()
            try:
                await websocket.send(frame)
            finally:
                outbox.task_done()

    async def _ping(self, websocket: Any) -> None:
        while True:
            await asyncio.sleep(self.ping_interval)
            if time.monotonic() - self._last_received > self.ping_interval + self.ping_timeout:
                logger.debug("Room %s/%s is silent, reconnecting", self.kind, self.room_id)
                await websocket.close()
                return
            self._post(_PING)

    # -- connection

    async def _run(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed, InvalidHandshake

        backoff = 0.1
        while not self._closing:
            websocket = None
            try:
                websocket = await connect(
                    self.url,
                    compression=None,
                    max_size=MAX_FRAME_SIZE,
                    ping_interval=None,
                    open_timeout=self.open_timeout,
                )
            except (OSError, asyncio.TimeoutError, InvalidHandshake) as error:
                logger.debug("Connecting to room %s/%s failed: %s", self.kind, self.room_id, error)
            if websocket is not None:
                self._websocket = websocket
                self.connection_count += 1
                try:
                    await self._session(websocket)
                except ConnectionClosed:
                    pass
                finally:
                    was_synced = self.synced
                    self.synced = False
                    self._synced_event.clear()
                    self._websocket = None
                    self._drop_outbox()
                    await websocket.close()
                if was_synced:
                    backoff = 0.1
                code = websocket.close_code
                if code in FATAL_CLOSE_CODES and self._fatal is None:
                    self._fail(RoomRefused(code, websocket.close_reason or ""))
            if self._fatal is not None or self._closing:
                return
            if not self.reconnect:
                self._fail(RoomError("Connection lost"))
                return
            await asyncio.sleep(backoff * (0.5 + random.random()))
            backoff = min(backoff * 2, self.max_backoff)

    def _fail(self, error: BaseException) -> None:
        self._fatal = error
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(error)

    async def _session(self, websocket: Any) -> None:
        from websockets.exceptions import ConnectionClosed

        self.doc.commit()
        version = self.doc.oplog_vv.encode()
        try:
            await websocket.send(_SYNC_REQUEST + (b"" if is_empty_version(version) else version))
        except ConnectionClosed:
            # Refused already: what the server said before closing is still
            # to be read.
            pass
        self._last_received = time.monotonic()
        helpers = [
            asyncio.ensure_future(self._write(websocket)),
            asyncio.ensure_future(self._ping(websocket)),
        ]
        try:
            async for frame in websocket:
                self._last_received = time.monotonic()
                if isinstance(frame, bytes) and frame:
                    self._receive(frame)
                if self._fatal is not None:
                    return
        finally:
            for helper in helpers:
                helper.cancel()

    def _receive(self, frame: bytes) -> None:
        message_type = frame[0]
        if message_type == UPDATE or message_type == SYNC_SNAPSHOT:
            try:
                loro_call(self.doc.import_with, frame[1:], REMOTE_ORIGIN)
            except LoroError as error:
                logger.error("Room %s/%s sent bytes that do not import: %s", self.kind, self.room_id, error)
                self.last_error = ("invalid", str(error))
        elif message_type == PRESENCE:
            try:
                loro_call(self.presence.apply, frame[1:])
            except LoroError as error:
                logger.debug("Room %s/%s sent presence that does not apply: %s", self.kind, self.room_id, error)
        elif message_type == SYNC_DONE:
            self._sync_done(frame[1:])
        elif message_type == WELCOME:
            access, kind = decode_welcome(frame[1:])
            self.access = access
            self.read_only = access == ACCESS_VIEW
            if kind != self.kind:
                self._fail(KindMismatchError(f"Room {self.room_id} is a {kind}, not a {self.kind}"))
        elif message_type == PING:
            self._post(_PONG + frame[1:])
        elif message_type == PONG:
            pass
        elif message_type == ERROR:
            code, message = decode_error(frame[1:])
            self.last_error = (code, message)
            if code == ERROR_READ_ONLY:
                self.read_only = True
            elif code == ERROR_KIND_MISMATCH:
                self._fail(KindMismatchError(message))
            if self.on_error is not None:
                self.on_error(code, message)

    def _sync_done(self, payload: bytes) -> None:
        recorded = read_kind(self.doc)
        if recorded is not None and recorded != self.kind:
            self._fail(KindMismatchError(f"Room {self.room_id} is a {recorded}, not a {self.kind}"))
            return
        server_version = loro_call(VersionVector.decode, payload)
        self.doc.commit()
        if not server_version.includes_vv(self.doc.oplog_vv):
            # What was written here while disconnected, in one update.
            self._outbox.put_nowait(_UPDATE + self.doc.export(ExportMode.Updates(server_version)))
        self.synced = True
        self._outbox.put_nowait(_PRESENCE_REQUEST)
        if self._presence_value is not None:
            self._presence_value["at"] = int(time.time() * 1000)
            self.presence.set(self.peer_id, self._presence_value)
        self._synced_event.set()
        if self._ready is not None and not self._ready.done():
            self._ready.set_result(None)
