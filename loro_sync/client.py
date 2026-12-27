# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""An asyncio client of a loro-sync room, for agents and tools.

    async with RoomClient("ws://localhost:3002", "notebook", "nb-1", token=token) as client:
        notebook = nbmodel.NotebookModel(client.doc)
        notebook.add_code_cell("print('hello')")     # committed, so sent
        await client.flush()

The client keeps `client.doc` in step with the room: it sends every local
commit, imports what the room sends, and after a lost connection reconnects
and exchanges only what each side lacks (by version vector).

Updates that arrive together are imported together, in one pass over the
document: a burst from many peers costs one import, not one per update. An
observer of the document sees a lone update as an import with the origin
`loro-sync:remote`, and a burst as one event that Loro reports as a checkout
(origin `checkout`); neither is local.

A token that expires is given as a callable: the client asks it for a token
when it first connects, keeps that token for its reconnections, and asks
again once when the server refuses it (close 1008 or 4003).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import threading
import time
from contextlib import contextmanager
from typing import Any, Awaitable, Callable, Dict, Iterator, Mapping, Optional, Tuple, Union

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
    RENEWABLE_CLOSE_CODES,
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
    """The server closed the connection for good: 4001, 4003 or 4004, or
    1008 for a client whose renewed token was refused too. A token provider
    raises it to say the token will not be given, so the client stops."""

    def __init__(self, code: int, reason: str):
        super().__init__(f"Refused by the room server: {code} {reason}")
        self.code = code
        self.reason = reason


class KindMismatchError(RoomError):
    """The room is of another kind than the one this client asked for."""


# What gives a room token when asked: a function or a coroutine function.
TokenProvider = Callable[[], Union[str, Awaitable[str]]]


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class RoomClient:
    """A connection to one room, kept alive.

    Args:
        base_url: the server's base URL (``ws://host:port`` or deeper).
        kind: `document`, `deck`, `spreadsheet` or `notebook`.
        room_id: the room's id.
        token: sent as the `token` query parameter. A string is used as it
            is, for every connection: a refusal (4003) is final. A callable
            (it may be a coroutine function) is a token that can be renewed:
            it is called before the first connection, its token is kept for
            the reconnections, and it is called again, once, when the server
            closes with 1008 or 4003; the client then retries at once, and a
            second refusal is final. It raises `RoomRefused` to stop the
            client; any other exception is retried like a lost connection.
        headers: extra HTTP headers of the WebSocket handshake (a cookie and
            an XSRF token for a Jupyter Server, an `Authorization`).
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
        last_close: the WebSocket close ``(code, reason)`` the last
            connection ended with (see the close codes of the protocol), None
            while no connection ended. It says why a client stopped or is
            reconnecting.
        last_error: the ``(code, message)`` of the last error: an ERROR
            frame, or ``("token", ...)`` when the token provider raised.
    """

    def __init__(
        self,
        base_url: str,
        kind: str,
        room_id: str,
        *,
        token: Union[None, str, TokenProvider] = None,
        headers: Optional[Mapping[str, str]] = None,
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
        self.base_url = base_url
        self.headers = dict(headers) if headers else None
        self._token_provider: Optional[TokenProvider] = token if callable(token) else None
        self._token: Optional[str] = None if callable(token) else token
        # Whether the provider is to be asked before the next connection, and
        # whether it was already asked again since the last sync.
        self._ask_token = self._token_provider is not None
        self._token_renewed = False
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
        self.last_close: Optional[Tuple[int, str]] = None
        self.connection_count = 0

        self._presence_value: Optional[Dict[str, Any]] = None
        # Presence writes: see `_write_presence`.
        self._presence_lock = threading.Lock()
        self._presence_written_ms = 0
        self._presence_waiting: Optional[Tuple[Optional[Dict[str, Any]]]] = None
        self._presence_timer = False
        # Local updates held back by `transaction()`.
        self._holding = 0
        self._held: list = []
        # Updates received and not imported yet: see `_import_incoming`.
        self._incoming: list = []
        self._import_scheduled = False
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
                self._presence_value = None
                self._write_presence(None)
            try:
                await asyncio.wait_for(self.flush(), 2.0)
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
        await asyncio.wait_for(self._flush(), timeout)

    async def _flush(self) -> None:
        while self._presence_timer:
            # A presence value is waiting for its millisecond.
            await asyncio.sleep(0.001)
        await self._outbox.join()

    # -- document

    def commit(self, origin: Optional[str] = None) -> None:
        """Commit the pending edits of `client.doc`; the update is sent."""
        if origin is not None:
            self.doc.set_next_commit_origin(origin)
        self.doc.commit()

    @contextmanager
    def transaction(self, origin: Optional[str] = None) -> Iterator[LoroDoc]:
        """Edit the document all or nothing: ``with client.transaction(): ...``.

        What the block changes is sent as one update when the block ends. If
        the block raises, its edits are undone before anything is sent, and
        the exception goes on: the document is what it was. Loro cannot drop
        operations once made, so the edits and what undoes them travel
        together, in one update: a peer never holds the half-made change (its
        document is the same before and after, though an observer may be
        told of a node made and removed).

        The block does not await: an update received in the middle of it
        would be undone with it. Blocks may be nested; the outermost decides.
        """
        doc = self.doc
        # Committed first: what is pending is not in the frontiers.
        doc.commit()
        before = doc.oplog_frontiers
        version = doc.oplog_vv
        self._holding += 1
        try:
            yield doc
        except BaseException:
            doc.commit()
            if doc.oplog_frontiers != before:
                doc.revert_to(before)
            raise
        finally:
            if origin is not None:
                doc.set_next_commit_origin(origin)
            doc.commit()
            self._holding -= 1
            if self._holding == 0:
                held, self._held = self._held, []
                if held and self.synced:
                    # One commit is sent as Loro made it; several, as one export.
                    self._post(_UPDATE + (held[0] if len(held) == 1 else doc.export(ExportMode.Updates(version))))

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
            "at": _now_ms(),
        }
        self._write_presence(self._presence_value)

    def clear_presence(self) -> None:
        """Stop publishing this client's presence."""
        if self._presence_value is not None:
            self._presence_value = None
            self._write_presence(None)

    def _write_presence(self, value: Optional[Dict[str, Any]]) -> None:
        """Write this client's presence in the store (None withdraws it).

        The store is last-writer-wins on a millisecond clock: of two writes
        of one key in the same millisecond, peers keep the first. So a write
        goes to the store at once when the millisecond of the previous one is
        over, which is the case of a lone write; otherwise it waits for the
        next millisecond, and a later write replaces the one waiting. The
        last value is always the one published.
        """
        with self._presence_lock:
            loop = self._loop
            if loop is None or loop.is_closed():
                # Not connected: nothing is sent, and the value is published
                # when the room is synced.
                self._store_presence(value)
                return
            if not self._presence_timer and _now_ms() > self._presence_written_ms:
                self._store_presence(value)
                return
            self._presence_waiting = (value,)
            if self._presence_timer:
                return
            self._presence_timer = True
        if threading.get_ident() == self._thread:
            loop.call_later(0.001, self._write_waiting_presence)
        else:
            loop.call_soon_threadsafe(loop.call_later, 0.001, self._write_waiting_presence)

    def _write_waiting_presence(self) -> None:
        with self._presence_lock:
            if _now_ms() > self._presence_written_ms:
                waiting, self._presence_waiting = self._presence_waiting, None
                self._presence_timer = False
                if waiting is not None:
                    self._store_presence(waiting[0])
                return
        self._loop.call_later(0.001, self._write_waiting_presence)

    def _store_presence(self, value: Optional[Dict[str, Any]]) -> None:
        if value is None:
            self.presence.delete(self.peer_id)
        else:
            self.presence.set(self.peer_id, value)
        # Read after the write: the store's own clock is not ahead of it.
        self._presence_written_ms = _now_ms()

    def peers(self) -> Dict[str, Dict[str, Any]]:
        """The presence of the other connections in the room, by peer id:
        ``{"user", "kind", "selection", "focused", "at"}`` each.

        One entry per connection, not per person: a user with the room open
        in two tabs has two entries with the same ``user["id"]``, and another
        connection of this client's own user is listed like any other. Only
        this client's own entry is left out.
        """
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
                self._presence_value["at"] = _now_ms()
                self._write_presence(self._presence_value)

    # -- outgoing

    def _post(self, frame: bytes) -> None:
        if threading.get_ident() == self._thread:
            self._outbox.put_nowait(frame)
        elif self._loop is not None:
            self._loop.call_soon_threadsafe(self._outbox.put_nowait, frame)

    def _on_local_update(self, update: bytes) -> bool:
        # While not synced nothing is queued: the handshake sends what the
        # server lacks.
        if self._holding:
            self._held.append(update)
        elif self.synced:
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
            renew = False
            try:
                if self._ask_token:
                    self._token = await self._new_token()
                    self._ask_token = False
            except RoomError as error:
                # The token provider said no.
                self._fail(error)
            except Exception as error:
                logger.warning("No token for room %s/%s: %s", self.kind, self.room_id, error)
                self.last_error = ("token", str(error))
            else:
                try:
                    websocket = await connect(
                        room_url(self.base_url, self.kind, self.room_id, self._token),
                        additional_headers=self.headers,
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
                code, reason = websocket.close_code, websocket.close_reason or ""
                if code is not None and not self._closing:
                    self.last_close = (code, reason)
                if self._fatal is None and code in RENEWABLE_CLOSE_CODES and self._token_provider is not None:
                    if self._token_renewed:
                        # The token asked for after a refusal is refused too.
                        self._fail(RoomRefused(code, reason))
                    else:
                        self._token_renewed = self._ask_token = renew = True
                elif self._fatal is None and code in FATAL_CLOSE_CODES:
                    self._fail(RoomRefused(code, reason))
            if self._fatal is not None or self._closing:
                return
            if renew:
                # Once, at once, with a new token.
                continue
            if not self.reconnect:
                self._fail(RoomError("Connection lost"))
                return
            await asyncio.sleep(backoff * (0.5 + random.random()))
            backoff = min(backoff * 2, self.max_backoff)

    async def _new_token(self) -> str:
        token = self._token_provider()
        if inspect.isawaitable(token):
            token = await token
        if not isinstance(token, str) or not token:
            raise RoomError(f"The token provider of room {self.kind}/{self.room_id} gave no token")
        return token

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
            # Imported when the socket has nothing more to give in this turn
            # of the loop, with whatever else it gave.
            self._incoming.append(frame[1:])
            if not self._import_scheduled:
                self._import_scheduled = True
                self._loop.call_soon(self._import_due)
            return
        if self._incoming:
            # In the order received: what follows may rely on the document.
            self._import_incoming()
        if message_type == PRESENCE:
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

    def _import_due(self) -> None:
        self._import_scheduled = False
        self._import_incoming()

    def _import_incoming(self) -> None:
        """Import the updates received since the last call, in one pass."""
        payloads = self._incoming
        if not payloads:
            return
        self._incoming = []
        if len(payloads) > 1:
            try:
                loro_call(self.doc.import_batch, payloads)
                # What the merge of a burst needed is not kept until the next one.
                self.doc.free_diff_calculator()
                return
            except LoroError:
                # One of them does not import: one by one says which. Those
                # the batch took are imported again, which changes nothing.
                pass
        for payload in payloads:
            try:
                loro_call(self.doc.import_with, payload, REMOTE_ORIGIN)
            except LoroError as error:
                logger.error("Room %s/%s sent bytes that do not import: %s", self.kind, self.room_id, error)
                self.last_error = ("invalid", str(error))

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
        self._token_renewed = False
        self._outbox.put_nowait(_PRESENCE_REQUEST)
        if self._presence_value is not None:
            self._presence_value["at"] = _now_ms()
            self._write_presence(self._presence_value)
        self._synced_event.set()
        if self._ready is not None and not self._ready.done():
            self._ready.set_result(None)
