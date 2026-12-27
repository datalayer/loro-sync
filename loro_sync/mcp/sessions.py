# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The rooms an MCP server has open: one websocket per room and caller, kept.

A tool call asks for the session of a room. The first call locates the room
(`RoomLocator`), connects a `RoomClient` and waits for the first sync; every
later call of the same caller on the same room finds the session in a
dictionary and works on its in-memory document. A session nobody used for
`idle_timeout` seconds is closed.

So a tool call costs no door call and no reconnect: a read answers from the
synced document, a write is one Loro commit sent on the open socket.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from loro import LoroDoc

from ..client import KindMismatchError, RoomClient, RoomError, RoomRefused
from ..kinds.deck import DeckModel
from ..kinds.document import DocumentModel
from ..kinds.notebook import NotebookModel
from ..kinds.spreadsheet import SpreadsheetModel
from ..protocol import (
    CLOSE_NO_TOKEN,
    CLOSE_REFUSED,
    CLOSE_UNKNOWN_KIND,
    KIND_DECK,
    KIND_DOCUMENT,
    KIND_NOTEBOOK,
    KIND_SPREADSHEET,
)
from .locator import RoomLocator, RoomUnavailable

logger = logging.getLogger(__name__)

# The origin of the commits the tools make.
ORIGIN = "loro-sync-mcp"

MODELS: Dict[str, Callable[..., Any]] = {
    KIND_DOCUMENT: DocumentModel,
    KIND_DECK: DeckModel,
    KIND_SPREADSHEET: SpreadsheetModel,
    KIND_NOTEBOOK: NotebookModel,
}

_COLORS = (
    "#8250df", "#0969da", "#1a7f37", "#bf8700", "#cf222e",
    "#bc4c00", "#0550ae", "#6639ba", "#116329", "#a40e26",
)


@dataclass(frozen=True)
class Caller:
    """Who a tool call is made for.

    `credential` is what the locator presents for the caller; sessions are
    kept per credential, so two callers never share a socket. `user_id` and
    `name` are how the caller shows in the room's presence: an agent is given
    an id of its own, since peers of one user id show as one collaborator.
    `context` is whatever the host wants its admission to read.
    """

    credential: Optional[str] = None
    user_id: Optional[str] = None
    name: Optional[str] = None
    avatar_url: Optional[str] = None
    context: Any = None


class ReadOnlyRoom(Exception):
    """A write was asked of a room the caller may only view."""


# Called once when a session opens, before the room is located. Raises to
# refuse; what it returns is kept as the session's `admission`.
Admit = Callable[[str, str, Caller], Awaitable[Any]]

SessionKey = Tuple[str, str, str]


class RoomSession:
    """One caller in one room: the client, its document's model, a lock that
    serializes the writes of that caller."""

    def __init__(self, kind: str, room_id: str, client: RoomClient, model: Any, admission: Any = None):
        self.kind = kind
        self.room_id = room_id
        self.client = client
        self.model = model
        self.admission = admission
        self.lock = asyncio.Lock()
        self.opened_at = time.monotonic()
        self.last_used = self.opened_at
        self.calls = 0
        self._shown_at = 0
        self._showing: Optional[asyncio.TimerHandle] = None

    @property
    def read_only(self) -> bool:
        return self.client.read_only

    def require_write(self) -> None:
        if self.client.read_only:
            raise ReadOnlyRoom(
                f"You may only view the {self.kind} {self.room_id}: it is read-only for you, nothing was changed."
            )

    def touch(self) -> None:
        self.last_used = time.monotonic()
        self.calls += 1

    async def close(self) -> None:
        if self._showing is not None:
            self._showing.cancel()
            self._showing = None
        await self.client.close()

    def show(self, selection: Any = None) -> None:
        """Publish where the caller is in the room (the kind's own selection,
        or None for "here, nowhere in particular").

        Presence is last-writer-wins on a millisecond clock: of two values
        published in one millisecond, peers keep the first. So a value that
        follows another too closely is published a moment later.
        """
        if self._showing is not None:
            self._showing.cancel()
            self._showing = None
        now = time.time_ns() // 1_000_000
        if now > self._shown_at:
            self._shown_at = now
            self.client.set_presence(selection)
        else:
            self._showing = asyncio.get_running_loop().call_later(0.002, self.show, selection)


class RoomSessions:
    """The open rooms of a server.

    Args:
        locator: where rooms live.
        admit: called once per new session, before the room is located.
        idle_timeout: seconds a session stays open without a call.
        open_timeout: seconds to wait for a room's first sync.
        resync_timeout: seconds a call waits for a session that lost its
            connection to be synced again, before the room is opened anew.
        agent_name: the name in presence of a caller that brings none.
    """

    def __init__(
        self,
        locator: RoomLocator,
        *,
        admit: Optional[Admit] = None,
        idle_timeout: float = 300.0,
        open_timeout: float = 10.0,
        resync_timeout: float = 3.0,
        agent_name: str = "Agent",
    ):
        self.locator = locator
        self.admit = admit
        self.idle_timeout = idle_timeout
        self.open_timeout = open_timeout
        self.resync_timeout = resync_timeout
        self.agent_name = agent_name
        self.opened = 0
        self._sessions: Dict[SessionKey, RoomSession] = {}
        self._opening: Dict[SessionKey, "asyncio.Future[RoomSession]"] = {}
        self._reaper: Optional["asyncio.Task[None]"] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def __len__(self) -> int:
        return len(self._sessions)

    @staticmethod
    def _key(kind: str, room_id: str, caller: Caller) -> SessionKey:
        digest = hashlib.sha256(caller.credential.encode("utf-8")).hexdigest() if caller.credential else ""
        return kind, room_id, digest

    async def session(self, kind: str, room_id: str, caller: Caller) -> RoomSession:
        """The caller's session in a room: the open one, or a new one."""
        if kind not in MODELS:
            raise RoomUnavailable(f"No kind of room {kind!r}.")
        if not isinstance(room_id, str) or not room_id.strip():
            raise RoomUnavailable(f"A {kind} is named by its id.")
        key = self._key(kind, room_id, caller)
        session = self._sessions.get(key)
        doc: Optional[LoroDoc] = None
        if session is not None:
            if await self._alive(session):
                session.touch()
                return session
            # Its document goes to the session that replaces it: an edit the
            # room closed on before taking it is sent with the first sync.
            doc = session.client.doc
            await self._drop(key, session)
        pending = self._opening.get(key)
        if pending is None:
            pending = asyncio.ensure_future(self._open(key, kind, room_id, caller, doc))
            self._opening[key] = pending
            pending.add_done_callback(lambda _: self._opening.pop(key, None))
        session = await asyncio.shield(pending)
        session.touch()
        return session

    async def _alive(self, session: RoomSession) -> bool:
        client = session.client
        if client.synced:
            return True
        # The client reconnects with its token by itself (a room restarting,
        # 1012 or 1013): wait a little for it. A room that refused the token
        # (4003, once the token's hour is over) is fatal to the client and
        # raises at once; a policy close (1008) keeps it retrying in vain and
        # times out here. Either way the room is opened anew through the
        # locator, which asks the door for a new token.
        try:
            await client.wait_synced(self.resync_timeout)
            return True
        except (RoomError, asyncio.TimeoutError):
            return False

    def _user(self, caller: Caller, peer_id: str) -> Dict[str, Any]:
        user_id = caller.user_id or f"agent-{peer_id}"
        user: Dict[str, Any] = {
            "id": user_id,
            "name": caller.name or self.agent_name,
            "color": _COLORS[int(hashlib.sha256(user_id.encode("utf-8")).hexdigest(), 16) % len(_COLORS)],
        }
        if caller.avatar_url:
            user["avatarUrl"] = caller.avatar_url
        return user

    async def _open(
        self, key: SessionKey, kind: str, room_id: str, caller: Caller, doc: Optional[LoroDoc] = None
    ) -> RoomSession:
        admission = await self.admit(kind, room_id, caller) if self.admit is not None else None
        location = await self.locator.locate(kind, room_id, caller.credential)
        doc = doc if doc is not None else LoroDoc()
        client = RoomClient(
            location.base_url,
            kind,
            room_id,
            token=location.token,
            doc=doc,
            user=self._user(caller, str(doc.peer_id)),
            open_timeout=self.open_timeout,
        )
        try:
            await client.connect()
        except RoomRefused as error:
            reason = {
                CLOSE_NO_TOKEN: "a token is required",
                CLOSE_REFUSED: "you may not open it",
                CLOSE_UNKNOWN_KIND: "there is no such room",
            }.get(error.code, error.reason)
            raise RoomUnavailable(f"The {kind} {room_id} cannot be opened: {reason}.") from error
        except KindMismatchError as error:
            raise RoomUnavailable(f"{room_id} is not a {kind}: {error}.") from error
        except (RoomError, asyncio.TimeoutError, OSError) as error:
            raise RoomUnavailable(f"The {kind} {room_id} did not answer in time.") from error
        # In the room: people see the agent before it edits anything.
        session = RoomSession(kind, room_id, client, MODELS[kind](client.doc, origin=ORIGIN), admission)
        session.show(None)
        self._sessions[key] = session
        self.opened += 1
        self._watch()
        return session

    async def _drop(self, key: SessionKey, session: RoomSession) -> None:
        if self._sessions.get(key) is session:
            del self._sessions[key]
        try:
            await session.close()
        except Exception as error:  # a socket that is gone already
            logger.debug("Closing the session of %s/%s failed: %s", session.kind, session.room_id, error)

    # -- idle sessions

    def _watch(self) -> None:
        if self._reaper is None or self._reaper.done():
            self._loop = asyncio.get_running_loop()
            self._reaper = self._loop.create_task(self._reap())

    async def _reap(self) -> None:
        while self._sessions:
            await asyncio.sleep(max(0.01, min(self.idle_timeout / 2, 30.0)))
            now = time.monotonic()
            for key, session in list(self._sessions.items()):
                if now - session.last_used >= self.idle_timeout and not session.lock.locked():
                    await self._drop(key, session)

    # -- the end

    async def close(self) -> None:
        """Close every session and what the locator holds."""
        reaper, self._reaper = self._reaper, None
        if reaper is not None and not reaper.done() and reaper is not asyncio.current_task():
            reaper.cancel()
        sessions, self._sessions = self._sessions, {}
        await asyncio.gather(*(session.close() for session in sessions.values()), return_exceptions=True)
        await self.locator.close()

    def shutdown(self) -> None:
        """`close()` for a caller that is not a coroutine (an extension's
        `on_stop`). On a running loop the close is scheduled; on a stopped
        one it is run; on a closed one the sockets went with the loop."""
        if not self._sessions and self._reaper is None:
            return
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None:
            running.create_task(self.close())
        elif loop is not None and not loop.is_closed():
            loop.run_until_complete(self.close())
        else:
            self._sessions = {}
            self._reaper = None


__all__ = ["Admit", "Caller", "MODELS", "ORIGIN", "ReadOnlyRoom", "RoomSession", "RoomSessions"]
