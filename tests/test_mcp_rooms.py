# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Where rooms live and how long they stay open: the locators, the sessions,
the command line and the entry points."""

import asyncio
import sys
from pathlib import Path

import pytest

pytest.importorskip("reactor_mcp_server")
httpx = pytest.importorskip("httpx")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from reactor_mcp_server import McpExtension, build_host  # noqa: E402

import loro_sync.mcp as loro_mcp  # noqa: E402
from loro_sync import DeckModel, MemoryStore, RoomServer  # noqa: E402
from loro_sync.mcp import (  # noqa: E402
    Caller,
    DirectLocator,
    DoorLocator,
    RoomLocation,
    Rooms,
    RoomSessions,
    RoomUnavailable,
)
from loro_sync.mcp import extension as extension_module  # noqa: E402
from loro_sync.mcp.__main__ import parser, rooms_of  # noqa: E402
from loro_sync.rooms import serve_websockets  # noqa: E402

from .helpers import mcp_extensions as extensions  # noqa: E402

ROOM_TOKENS = {"room-token-editor": "update", "room-token-viewer": "view"}


class Door:
    """A door in front of a room server: asked with the caller's bearer
    token, it answers the room's endpoint and a room token."""

    def __init__(self, port: int):
        self.port = port
        self.calls = []
        self.exchanged = []
        self.editor_token = "room-token-editor"

    async def exchange(self, credential: str) -> str:
        self.exchanged.append(credential)
        return f"for-the-door:{credential}"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.url.path, request.headers.get("authorization")))
        _, _, kind, room_id = request.url.path.rsplit("/", 3)
        bearer = (request.headers.get("authorization") or "").removeprefix("Bearer ")
        if bearer == "for-the-door:alice":
            token = self.editor_token
        elif bearer == "for-the-door:bob":
            token = "room-token-viewer"
        else:
            return httpx.Response(403, json={"detail": "Not authorized to access this item."})
        if room_id == "missing":
            return httpx.Response(404, json={"detail": "No item."})
        return httpx.Response(
            200,
            json={
                "endpoint": f"ws://localhost:{self.port}",
                "kind": kind,
                "token": token,
                "access": "view" if token == "room-token-viewer" else "update",
            },
        )

    def locator(self, **options) -> DoorLocator:
        return DoorLocator(
            "http://door.test/api/rooms/{kind}/{id}",
            exchange=self.exchange,
            transport=httpx.MockTransport(self),
            **options,
        )


async def admit(request):
    return ROOM_TOKENS.get(request.token)


@pytest.fixture
async def room_server():
    server = RoomServer(MemoryStore(), admit=admit, require_token=True, autosave_delay=0.05, idle_timeout=0.5)
    listener = await serve_websockets(server, "localhost", 0)
    server.port = listener.sockets[0].getsockname()[1]
    yield server
    listener.close()
    await server.shutdown()
    await listener.wait_closed()


class Host:
    def __init__(self, rooms: Rooms):
        self.rooms = rooms
        self.who = Caller(credential="alice", user_id="agent:alice", name="Alice's agent")
        rooms.caller = self.caller
        self.mcp = build_host(extensions(rooms), name="loro-sync-test").build().server

    async def caller(self) -> Caller:
        return self.who

    async def call(self, tool: str, **arguments):
        return (await self.mcp.call_tool(tool, arguments)).structured_content


# -- the door


async def test_a_door_is_asked_once_for_many_calls(room_server):
    door = Door(room_server.port)
    host = Host(Rooms(locator=door.locator(), open_timeout=3.0))
    try:
        for number in range(8):
            await host.call("document_insert_paragraph", room_id="d1", text=str(number))
        assert (await host.call("document_read", room_id="d1"))["total_blocks"] == 9
        assert door.calls == [("/api/rooms/document/d1", "Bearer for-the-door:alice")]
        assert door.exchanged == ["alice"]
        (connection,) = room_server.get_room("document", "d1").connections.values()
        assert connection.token == "room-token-editor"
        assert host.rooms.sessions.opened == 1
    finally:
        await host.rooms.sessions.close()


async def test_the_door_decides_who_edits_who_views_and_who_stays_out(room_server):
    door = Door(room_server.port)
    host = Host(Rooms(locator=door.locator(), open_timeout=3.0))
    try:
        await host.call("notebook_insert_cell", room_id="n1", source="1")
        host.who = Caller(credential="bob")
        assert (await host.call("notebook_read", room_id="n1"))["total_cells"] == 1
        with pytest.raises(ToolError, match="You may only view the notebook n1"):
            await host.mcp.call_tool("notebook_insert_cell", {"room_id": "n1", "source": "2"})
        host.who = Caller(credential="mallory")
        with pytest.raises(ToolError, match="You may not open the notebook n1"):
            await host.mcp.call_tool("notebook_read", {"room_id": "n1"})
        host.who = Caller()
        with pytest.raises(ToolError, match="carried no credential"):
            await host.mcp.call_tool("notebook_read", {"room_id": "n1"})
        host.who = Caller(credential="alice")
        with pytest.raises(ToolError, match="No notebook missing"):
            await host.mcp.call_tool("notebook_read", {"room_id": "missing"})
        # Each caller has a session of their own; a refusal leaves none.
        assert len(host.rooms.sessions) == 2
    finally:
        await host.rooms.sessions.close()


async def test_a_door_answer_is_checked():
    def answering(payload, status=200):
        return DoorLocator(
            "https://door.test/sync/{kind}/{id}",
            transport=httpx.MockTransport(lambda request: httpx.Response(status, json=payload)),
        )

    good = {"endpoint": "/sync/ws", "kind": "deck", "token": "t", "access": "update"}
    locator = answering(good)
    # A path is on the door's own origin, with wss for https.
    assert await locator.locate("deck", "k 1", "c") == RoomLocation("wss://door.test/sync/ws", "t")
    await locator.close()
    absolute = answering({**good, "endpoint": "ws://rooms.test:3002/ws/"})
    assert (await absolute.locate("deck", "k 1", "c")).base_url == "ws://rooms.test:3002/ws"
    for wrong, said in [
        ({**good, "endpoint": "https://rooms.test/ws"}, "no websocket URL"),
        ({**good, "token": ""}, "no endpoint or no token"),
        ({**good, "kind": "notebook"}, "is a notebook, not a deck"),
    ]:
        with pytest.raises(RoomUnavailable, match=said):
            await answering(wrong).locate("deck", "k 1", "c")
    with pytest.raises(RoomUnavailable, match="answered 500"):
        await answering({}, 500).locate("deck", "k 1", "c")
    with pytest.raises(ValueError, match="names {kind} and {id}"):
        DoorLocator("https://door.test/sync")


async def test_a_direct_locator_sends_its_token_or_the_callers():
    assert await DirectLocator("ws://rooms.test:3002/").locate("deck", "k", None) == RoomLocation("ws://rooms.test:3002", None)
    assert (await DirectLocator("ws://rooms.test").locate("deck", "k", "caller")).token == "caller"
    assert (await DirectLocator("ws://rooms.test", "static").locate("deck", "k", "caller")).token == "static"
    with pytest.raises(ValueError, match="ws://"):
        DirectLocator("http://rooms.test")


# -- sessions


async def test_an_idle_session_is_closed_and_the_next_call_opens_one(room_server):
    door = Door(room_server.port)
    host = Host(Rooms(locator=door.locator(), idle_timeout=0.1, open_timeout=3.0))
    try:
        await host.call("document_insert_paragraph", room_id="i1", text="kept")
        assert len(host.rooms.sessions) == 1
        for _ in range(100):
            if not len(host.rooms.sessions) and not room_server.connections():
                break
            await asyncio.sleep(0.02)
        assert len(host.rooms.sessions) == 0 and room_server.connections() == []
        assert (await host.call("document_read", room_id="i1"))["blocks"][1]["text"] == "kept"
        assert host.rooms.sessions.opened == 2 and len(door.calls) == 2
    finally:
        await host.rooms.sessions.close()


async def test_a_session_that_lost_its_room_is_opened_anew(room_server):
    door = Door(room_server.port)
    rooms = Rooms(locator=door.locator(), open_timeout=3.0)
    rooms.sessions.resync_timeout = 0.05
    host = Host(rooms)
    try:
        await host.call("document_insert_paragraph", room_id="l1", text="before")
        (session,) = rooms.sessions._sessions.values()
        # The room token is refused from now on: reconnecting with it fails.
        ROOM_TOKENS["room-token-renewed"] = ROOM_TOKENS.pop("room-token-editor")
        await session.client.close()
        with pytest.raises(ToolError, match="cannot be opened: you may not open it"):
            await host.mcp.call_tool("document_read", {"room_id": "l1"})
        assert len(rooms.sessions) == 0
        ROOM_TOKENS["room-token-editor"] = ROOM_TOKENS.pop("room-token-renewed")
        assert (await host.call("document_read", room_id="l1"))["total_blocks"] == 2
        assert rooms.sessions.opened == 2 and len(door.calls) == 3
    finally:
        ROOM_TOKENS.setdefault("room-token-editor", "update")
        ROOM_TOKENS.pop("room-token-renewed", None)
        await rooms.sessions.close()


async def test_admission_runs_once_per_session_and_authorization_at_every_call(room_server):
    admitted, authorized = [], []

    async def admit_caller(kind, room_id, caller):
        admitted.append((kind, room_id, caller.credential))
        if room_id == "forbidden":
            raise RoomUnavailable("This room is not yours to open.")
        return {"space": "s1"}

    def authorize(session, action):
        authorized.append((session.admission, action))
        if action == "write" and session.room_id == "frozen":
            raise ValueError("You may read only in s1.")

    door = Door(room_server.port)
    host = Host(Rooms(locator=door.locator(), admit=admit_caller, authorize=authorize, open_timeout=3.0))
    try:
        await host.call("document_read", room_id="a1")
        await host.call("document_insert_paragraph", room_id="a1", text="x")
        assert admitted == [("document", "a1", "alice")]
        assert authorized == [({"space": "s1"}, "read"), ({"space": "s1"}, "write")]
        with pytest.raises(ToolError, match="not yours to open"):
            await host.mcp.call_tool("document_read", {"room_id": "forbidden"})
        assert door.calls == [("/api/rooms/document/a1", "Bearer for-the-door:alice")]
        await host.call("document_read", room_id="frozen")
        with pytest.raises(ToolError, match="You may read only in s1"):
            await host.mcp.call_tool("document_insert_paragraph", {"room_id": "frozen", "text": "x"})
        assert len(room_server.get_room("document", "frozen").doc.get_tree("document").children(
            room_server.get_room("document", "frozen").doc.get_tree("document").roots[0]
        )) == 1
    finally:
        await host.rooms.sessions.close()


async def test_stopping_the_host_closes_the_rooms(room_server):
    door = Door(room_server.port)
    rooms = Rooms(locator=door.locator(), open_timeout=3.0)

    async def alice() -> Caller:
        return Caller(credential="alice")

    rooms.caller = alice
    host = build_host(extensions(rooms), name="loro-sync-test")
    await host.build().server.call_tool("document_read", {"room_id": "z1"})
    assert len(room_server.connections()) == 1
    host.stop()
    for _ in range(100):
        if not room_server.connections():
            break
        await asyncio.sleep(0.02)
    assert room_server.connections() == [] and len(rooms.sessions) == 0


async def test_a_room_open_elsewhere_says_so(room_server):
    from loro_sync.rooms import ConnectionRefused

    async def elsewhere(request):
        raise ConnectionRefused(4009, "open elsewhere")

    room_server.admit = elsewhere
    door = Door(room_server.port)
    host = Host(Rooms(locator=door.locator(), open_timeout=0.4))
    try:
        with pytest.raises(ToolError, match="open in another mode"):
            await host.call("notebook_read", room_id="e1")
        # Free again: the next call opens it.
        room_server.admit = admit
        assert (await host.call("notebook_read", room_id="e1"))["total_cells"] == 0
    finally:
        await host.rooms.sessions.close()


async def test_a_nameless_room_is_refused():
    sessions = RoomSessions(DirectLocator("ws://localhost:1"))
    with pytest.raises(RoomUnavailable, match="named by its id"):
        await sessions.session("deck", " ", Caller(), DeckModel)


async def test_a_room_server_that_is_not_there_says_so():
    sessions = RoomSessions(DirectLocator("ws://localhost:1"), open_timeout=0.3)
    with pytest.raises(RoomUnavailable, match="did not answer in time"):
        await sessions.session("deck", "k", Caller(), DeckModel)
    assert len(sessions) == 0


def test_a_host_that_builds_its_rooms_says_them_once(monkeypatch):
    """A host with rooms of its own (a command line, a package's server)
    says them before its extensions load: they are the rooms of the process."""
    monkeypatch.setattr(extension_module, "_PROCESS_ROOMS", [])
    mine = Rooms(locator=DirectLocator("ws://mine.test"))
    loro_mcp.use_rooms(mine)
    loro_mcp.use_rooms(mine)
    assert loro_mcp.discover_rooms() is mine and loro_mcp.notebooks().rooms is mine
    with pytest.raises(RuntimeError, match="said once"):
        loro_mcp.use_rooms(Rooms(locator=DirectLocator("ws://other.test")))


# -- configuration


def test_rooms_from_the_environment():
    local = Rooms.from_environment({})
    assert isinstance(local.locator, DirectLocator) and local.locator.websocket_url == "ws://localhost:3002"
    # Discovered beside a host's own extensions: opt-in.
    assert local.default is False and local.agent_name == "Agent" and local.idle_timeout == 300.0
    direct = Rooms.from_environment(
        {"LORO_SYNC_WEBSOCKET_URL": "wss://rooms.test", "LORO_SYNC_TOKEN": "t", "LORO_SYNC_AGENT_NAME": "Bot",
         "LORO_SYNC_IDLE_TIMEOUT": "60"}
    )
    assert direct.locator.websocket_url == "wss://rooms.test" and direct.locator.token == "t"
    assert direct.agent_name == "Bot" and direct.sessions.agent_name == "Bot" and direct.sessions.idle_timeout == 60.0
    door = Rooms.from_environment({"LORO_SYNC_DOOR_URL": "https://door.test/sync/{kind}/{id}"})
    assert isinstance(door.locator, DoorLocator) and door.locator.websocket_origin == "wss://door.test"


def test_the_command_line_names_the_rooms():
    arguments = parser().parse_args([])
    assert (arguments.transport, arguments.port, arguments.path) == ("streamable-http", 3001, "/mcp")
    rooms = rooms_of(arguments)
    assert rooms.locator.websocket_url == "ws://localhost:3002" and rooms.default is True
    rooms = rooms_of(parser().parse_args(["--websocket-url", "ws://rooms.test:9", "--token", "t", "--agent-name", "Bot"]))
    assert (rooms.locator.websocket_url, rooms.locator.token, rooms.agent_name) == ("ws://rooms.test:9", "t", "Bot")
    rooms = rooms_of(parser().parse_args(["--door-url", "http://door.test/{kind}/{id}", "--idle-timeout", "5"]))
    assert isinstance(rooms.locator, DoorLocator) and rooms.idle_timeout == 5.0
    with pytest.raises(SystemExit):
        rooms_of(parser().parse_args(["--door-url", "http://door.test/{kind}/{id}", "--websocket-url", "ws://rooms.test"]))
    with pytest.raises(SystemExit):
        rooms_of(parser().parse_args(["--door-url", "http://door.test/{kind}/{id}", "--token", "t"]))
    with pytest.raises(SystemExit):
        parser().parse_args(["--transport", "sse"])


def test_the_entry_point_is_the_notebooks_extension(monkeypatch):
    if sys.version_info < (3, 11):
        pytest.skip("tomllib")
    import tomllib

    project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]
    assert project["scripts"]["loro-sync-mcp-server"] == "loro_sync.mcp.__main__:main"
    points = project["entry-points"]["reactor.mcp.extensions"]
    assert sorted(points) == ["loro-sync-notebooks"]

    # Whatever another distribution of this environment configures is not read.
    from importlib import metadata

    monkeypatch.setattr(metadata, "entry_points", lambda group=None: [])
    monkeypatch.delenv("LORO_SYNC_DOOR_URL", raising=False)
    monkeypatch.setenv("LORO_SYNC_WEBSOCKET_URL", "ws://rooms.test:7")
    extension_module._configured_rooms.cache_clear()
    try:
        loaded = []
        for name, value in sorted(points.items()):
            module, _, attribute = value.partition(":")
            assert module == "loro_sync.mcp"
            extension = getattr(loro_mcp, attribute)()
            assert isinstance(extension, McpExtension) and extension.manifest().name == name
            loaded.append(extension)
        # One configuration for the process, so one set of open rooms.
        assert len({id(extension.rooms) for extension in loaded}) == 1
        assert loaded[0].rooms.locator.websocket_url == "ws://rooms.test:7"
        host = build_host(loaded, name="discovered")
        assert host.build().tools == ()
        assert [toolset.default for toolset in host.declared_toolsets()] == [False]
        host.stop()
    finally:
        extension_module._configured_rooms.cache_clear()


def test_one_deployment_configures_the_rooms(monkeypatch):
    from importlib import metadata

    configured = Rooms(locator=DirectLocator("ws://deployment.test"), default=False)

    class Point:
        def __init__(self, value, loaded):
            self.value, self._loaded = value, loaded

        def load(self):
            return self._loaded

    def entry_points(points):
        return lambda group=None: points if group == "loro_sync.mcp.rooms" else []

    extension_module._configured_rooms.cache_clear()
    try:
        monkeypatch.setattr(metadata, "entry_points", entry_points([Point("deployment:rooms", lambda: configured)]))
        assert loro_mcp.notebooks().rooms is configured
        extension_module._configured_rooms.cache_clear()
        monkeypatch.setattr(
            metadata, "entry_points", entry_points([Point("a:rooms", lambda: configured), Point("b:rooms", lambda: configured)])
        )
        with pytest.raises(RuntimeError, match="one entry point"):
            loro_mcp.notebooks()
        monkeypatch.setattr(metadata, "entry_points", entry_points([Point("a:rooms", lambda: "nothing")]))
        with pytest.raises(RuntimeError, match="not a Rooms"):
            loro_mcp.notebooks()
    finally:
        extension_module._configured_rooms.cache_clear()


async def test_calls_arriving_together_open_one_session(room_server):
    door = Door(room_server.port)
    host = Host(Rooms(locator=door.locator(), open_timeout=3.0))
    try:
        await asyncio.gather(*(host.call("document_insert_paragraph", room_id="c1", text=str(n)) for n in range(6)))
        assert host.rooms.sessions.opened == 1 and len(door.calls) == 1
        assert len(room_server.get_room("document", "c1").connections) == 1
        assert (await host.call("document_read", room_id="c1"))["total_blocks"] == 7
    finally:
        await host.rooms.sessions.close()


async def test_a_closed_room_is_rejoined_as_its_close_code_says(room_server):
    """A restart (1012) is rejoined with the same token, the door not asked;
    a refused token (4003) and a policy close (1008) go back to the door."""
    door = Door(room_server.port)
    rooms = Rooms(locator=door.locator(), open_timeout=3.0)
    rooms.sessions.resync_timeout = 2.0
    host = Host(rooms)
    try:
        await host.call("document_insert_paragraph", room_id="r1", text="kept")
        (session,) = rooms.sessions._sessions.values()

        await room_server.evict("document", "r1", code=1012, reason="restart")
        assert (await host.call("document_read", room_id="r1"))["total_blocks"] == 2
        assert len(door.calls) == 1 and rooms.sessions.opened == 1 and session.client.connection_count == 2

        (connection,) = room_server.get_room("document", "r1").connections.values()
        await room_server.close_connection(connection, 4003, "token expired")
        assert (await host.call("document_read", room_id="r1"))["total_blocks"] == 2
        assert len(door.calls) == 2 and rooms.sessions.opened == 2

        # A policy close: the client retries with its token, which the room
        # no longer takes; the next call gets a new one at the door.
        ROOM_TOKENS["room-token-renewed"] = ROOM_TOKENS.pop("room-token-editor")
        door.editor_token = "room-token-renewed"
        (connection,) = room_server.get_room("document", "r1").connections.values()
        await room_server.close_connection(connection, 1008, "policy")
        assert (await host.call("document_read", room_id="r1"))["total_blocks"] == 2
        assert len(door.calls) == 3 and rooms.sessions.opened == 3
        (connection,) = room_server.get_room("document", "r1").connections.values()
        assert connection.token == "room-token-renewed"
    finally:
        ROOM_TOKENS.setdefault("room-token-editor", "update")
        ROOM_TOKENS.pop("room-token-renewed", None)
        await rooms.sessions.close()
