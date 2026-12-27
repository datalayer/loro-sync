# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""What the four toolsets share: the rooms of a deployment, and the frame of
a tool call (who calls, which session, read or write, one commit)."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Iterator, List, Mapping, Optional, Sequence

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from reactor import PluginCompatibility, PluginManifest
from reactor_mcp_server import McpExtension, Toolset, ToolSpec

from ..__version__ import __version__
from ..client import RoomError
from ..constants import DEFAULT_WEBSOCKET_HOST, DEFAULT_WEBSOCKET_PORT
from ..protocol import KIND_DECK, KIND_DOCUMENT, KIND_NOTEBOOK, KIND_SPREADSHEET
from .locator import DirectLocator, DoorLocator, RoomLocator, RoomUnavailable
from .sessions import ORIGIN, Admit, Caller, ReadOnlyRoom, RoomSession, RoomSessions

# The toolset of each kind. A notebook's is `notebooks`: its tools
# edit the notebook in its Loro room and run nothing. The Jupyter MCP
# server names its default toolset, the one on Loro, the same way, so a host
# that loads both offers one toolset, with the tools that run cells in it.
TOOLSETS: Dict[str, str] = {
    KIND_DOCUMENT: "documents",
    KIND_DECK: "decks",
    KIND_SPREADSHEET: "spreadsheets",
    KIND_NOTEBOOK: "notebooks",
}

# A deployment that keeps its rooms elsewhere than a URL in the environment
# says so with one entry point in this group: a callable returning a `Rooms`.
ROOMS_ENTRY_POINT_GROUP = "loro_sync.mcp.rooms"

WEBSOCKET_URL_ENV = "LORO_SYNC_WEBSOCKET_URL"
TOKEN_ENV = "LORO_SYNC_TOKEN"
DOOR_URL_ENV = "LORO_SYNC_DOOR_URL"
AGENT_NAME_ENV = "LORO_SYNC_AGENT_NAME"
IDLE_TIMEOUT_ENV = "LORO_SYNC_IDLE_TIMEOUT"

DEFAULT_WEBSOCKET_URL = f"ws://{DEFAULT_WEBSOCKET_HOST}:{DEFAULT_WEBSOCKET_PORT}"


async def access_token_caller() -> Caller:
    """The caller as the server's OAuth verified it; nobody in particular
    where nothing authenticates (stdio, a server without OAuth)."""
    from reactor_mcp_server.oauth import current_access_token

    token = current_access_token()
    if token is None:
        return Caller()
    subject = token.subject or token.client_id
    return Caller(credential=token.token, user_id=f"agent:{subject}" if subject else None)


# Refuses a call, in memory: raises with the sentence the agent reads.
Authorize = Callable[[RoomSession, str], None]

# What an empty room of a kind its clients seed (a deck, a spreadsheet)
# starts from, for a kind, a room id and a caller: the content its editor
# would load into it (a deck `{"deck", "slides", "components"?}`, a workbook
# in the `.cells` format), or None for a blank one. Raises `RoomUnavailable`
# with the sentence the agent reads when the content cannot be had.
Seed = Callable[[str, str, Caller], Awaitable[Optional[Dict[str, Any]]]]


async def blank_seed(kind: str, room_id: str, caller: Caller) -> Optional[Dict[str, Any]]:
    """The seed of rooms whose content is kept nowhere else: an empty room
    starts blank."""
    return None


@dataclass
class Rooms:
    """What a deployment configures: where rooms live, who calls, what is
    served by default.

    Args:
        locator: where rooms live (`DirectLocator`, `DoorLocator`).
        caller: who the tool call being served is made for.
        admit: called once per new session, before the room is located; what
            it returns is the session's `admission`.
        authorize: called at every tool call with the session and `read` or
            `write`, in memory; raises to refuse.
        seed: what an empty deck or spreadsheet room starts from, asked once
            when a tool call finds the room empty: the content its editor
            would load (see `Seed`). `blank_seed` where rooms are the only
            place their content is kept. Without one, the tools refuse an
            empty room: seeding it blank would hide what is saved elsewhere.
        default: whether the toolsets are served to a client whose URL names
            none. Off, a client asks for them (``/mcp?documents,decks``).
    """

    locator: RoomLocator
    caller: Callable[[], Awaitable[Caller]] = access_token_caller
    admit: Optional[Admit] = None
    authorize: Optional[Authorize] = None
    seed: Optional[Seed] = None
    default: bool = True
    agent_name: str = "Agent"
    idle_timeout: float = 300.0
    open_timeout: float = 10.0
    sessions: RoomSessions = field(init=False)

    def __post_init__(self) -> None:
        self.sessions = RoomSessions(
            self.locator,
            admit=self.admit,
            idle_timeout=self.idle_timeout,
            open_timeout=self.open_timeout,
            agent_name=self.agent_name,
        )

    @classmethod
    def from_environment(cls, environ: Optional[Mapping[str, str]] = None) -> "Rooms":
        """Rooms at `LORO_SYNC_WEBSOCKET_URL` (a local `loro-sync-ws-server`
        by default), or behind the door at `LORO_SYNC_DOOR_URL`. An empty
        deck or spreadsheet room at the URL starts blank; behind a door it is
        left to its editor.

        The toolsets are opt-in: this configures the extensions a host
        discovered beside its own, and a host that merely has loro-sync
        installed does not grow forty tools nobody asked for."""
        environ = os.environ if environ is None else environ
        door = (environ.get(DOOR_URL_ENV) or "").strip()
        websocket_url = (environ.get(WEBSOCKET_URL_ENV) or "").strip()
        locator: RoomLocator
        if door:
            locator = DoorLocator(door)
        else:
            locator = DirectLocator(websocket_url or DEFAULT_WEBSOCKET_URL, (environ.get(TOKEN_ENV) or "").strip() or None)
        return cls(
            locator=locator,
            # Rooms at one URL keep their content themselves; what is behind
            # a door may be saved elsewhere, which only its deployment knows.
            seed=None if door else blank_seed,
            default=False,
            agent_name=(environ.get(AGENT_NAME_ENV) or "").strip() or "Agent",
            idle_timeout=float(environ.get(IDLE_TIMEOUT_ENV) or 300.0),
        )


@lru_cache(maxsize=1)
def discover_rooms() -> Rooms:
    """The rooms of this process, for the extensions loaded from their entry
    points: what the one `loro_sync.mcp.rooms` entry point installed says,
    or else the environment. Read once."""
    from importlib import metadata

    points = list(metadata.entry_points(group=ROOMS_ENTRY_POINT_GROUP))
    if len(points) > 1:
        raise RuntimeError(
            f"Several distributions configure the rooms ({', '.join(sorted(point.value for point in points))}): "
            f"one entry point in {ROOMS_ENTRY_POINT_GROUP} at most"
        )
    if not points:
        return Rooms.from_environment()
    rooms = points[0].load()()
    if not isinstance(rooms, Rooms):
        raise RuntimeError(f"{points[0].value} returned {rooms!r}, not a Rooms")
    return rooms


def annotations(title: str, *, read_only: bool = False, destructive: bool = False, idempotent: bool = False) -> ToolAnnotations:
    """What a tool says of itself. Every tool reaches one room server."""
    return ToolAnnotations(
        title=title,
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent or read_only,
        open_world_hint=False,
    )


READ = "read"
WRITE = "write"


class KindExtension(McpExtension):
    """One kind's toolset. Subclasses give `kind`, a description and tools."""

    kind: str = ""
    description: str = ""
    instructions: str = ""
    # The kind's clients seed its rooms (a deck, a spreadsheet): an empty
    # one is seeded here as they would, and its model has `seeded`, `seed`
    # and `repair`.
    seeds: bool = False

    def __init__(self, rooms: Rooms):
        self.rooms = rooms
        self.toolset = TOOLSETS[self.kind]

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            name=f"loro-sync-{self.kind}s",
            version=__version__,
            description=self.description,
            author="Datalayer",
            tags=["loro-sync", "collaboration", self.kind],
            compatibility=PluginCompatibility(api_version="v1"),
        )

    def toolsets(self) -> Sequence[Toolset]:
        return (
            Toolset(
                name=self.toolset,
                description=self.description,
                instructions=self.instructions,
                default=self.rooms.default,
            ),
        )

    def on_stop(self) -> None:
        self.rooms.sessions.shutdown()

    # -- a tool call

    async def _session(self, room_id: str, action: str) -> RoomSession:
        try:
            session = await self.rooms.sessions.session(self.kind, room_id, await self.rooms.caller())
            if self.rooms.authorize is not None:
                self.rooms.authorize(session, action)
        except (RoomUnavailable, ValueError) as error:
            raise ToolError(str(error)) from error
        return session

    async def _load(self, session: RoomSession, action: str) -> None:
        """Seed an empty room of a kind its clients seed, the way its editor
        does when it is first in: with what `Rooms.seed` answers, by a caller
        who may write. An editor that joins later finds the room seeded; one
        that seeds in the same instant writes what converges with this (see
        the kind's model). Costs nothing once the room holds something."""
        if not self.seeds or session.model.seeded:
            return
        named = f"This {self.kind}'s room is empty"
        if self.rooms.seed is None:
            raise ToolError(
                f"{named}: nobody has opened the {self.kind} in its editor yet, and this server is not told "
                "what an empty room starts from. Open it there, then call again."
            )
        writes = not session.read_only
        if writes and action == READ and self.rooms.authorize is not None:
            try:
                self.rooms.authorize(session, WRITE)
            except ValueError:
                writes = False
        if not writes:
            raise ToolError(
                f"{named} and you may only view it: it is loaded by the first who may edit it, in its "
                "editor or with these tools. There is nothing to read yet."
            )
        try:
            content = await self.rooms.seed(self.kind, session.room_id, await self.rooms.caller())
        except (RoomUnavailable, ValueError) as error:
            raise ToolError(str(error)) from error
        async with session.lock:
            if session.model.seeded:
                return  # somebody's seed arrived meanwhile
            with _refusals(), session.client.transaction(ORIGIN), session.model.batch():
                session.model.seed(content)
            await session.client.flush(self.rooms.open_timeout)

    @asynccontextmanager
    async def read(self, room_id: str, *, load: bool = True) -> AsyncIterator[RoomSession]:
        """The session to read from: its `model` is the synced document.
        Nothing is committed, but the seed of an empty room (`_load`);
        `load=False` reads the room without its content (who is in it)."""
        session = await self._session(room_id, READ)
        if load:
            await self._load(session, READ)
        with _refusals():
            yield session

    @asynccontextmanager
    async def write(self, room_id: str) -> AsyncIterator[RoomSession]:
        """The session to write in. What the block changes is one update,
        sent before the tool answers; a block that raises changes nothing
        (`RoomClient.transaction`), so it does not await. Refuses a
        read-only room."""
        session = await self._session(room_id, WRITE)
        try:
            session.require_write()
        except ReadOnlyRoom as error:
            raise ToolError(str(error)) from error
        await self._load(session, WRITE)
        async with session.lock:
            with _refusals(), session.client.transaction(ORIGIN), session.model.batch():
                if self.seeds:
                    # What two seeds made in the same instant left double.
                    session.model.repair()
                yield session
            await session.client.flush(self.rooms.open_timeout)

    def spec(self, name: str, handler: Any, title: str, **hints: bool) -> ToolSpec:
        """A tool of this kind: named ``<kind>_<name>``, in the kind's toolset."""
        return ToolSpec(
            name=f"{self.kind}_{name}",
            handler=handler,
            title=title,
            annotations=annotations(title, **hints),
            toolset=self.toolset,
        )

    async def get_presence(self, room_id: str) -> Dict[str, Any]:
        async with self.read(room_id, load=False) as session:
            client = session.client
            peers: List[Dict[str, Any]] = []
            for peer_id, state in sorted(client.peers().items()):
                if isinstance(state, dict):
                    peers.append(
                        {
                            "peer_id": peer_id,
                            "user": state.get("user"),
                            "selection": state.get("selection"),
                            "focused": bool(state.get("focused")),
                        }
                    )
            return {"you": client.user, "access": client.access, "peers": peers}


@contextmanager
def _refusals() -> Iterator[None]:
    """What a model refuses (no such cell, a bad path), as a failure the
    agent reads: its sentence, not a crash."""
    try:
        yield
    except KeyError as error:
        raise ToolError(str(error.args[0]) if error.args else "Not found") from error
    except (IndexError, ValueError, RoomError) as error:
        raise ToolError(str(error)) from error


def page(total: int, offset: int, limit: int) -> range:
    """The positions of one page of a listing."""
    if offset < 0 or limit < 1:
        raise ValueError("offset is 0 or more, limit 1 or more")
    return range(min(offset, total), min(offset + limit, total))


__all__ = [
    "READ",
    "ROOMS_ENTRY_POINT_GROUP",
    "TOOLSETS",
    "WRITE",
    "Authorize",
    "KindExtension",
    "Rooms",
    "Seed",
    "access_token_caller",
    "annotations",
    "blank_seed",
    "discover_rooms",
    "page",
]
