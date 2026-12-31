# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The frame of a kind's MCP tools and the notebooks' toolset, against a room
server over real WebSockets: what a tool writes, a second client of the room
sees. The tools of the other kinds are tested where they ship."""

import asyncio

import pytest

pytest.importorskip("reactor_mcp_server")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from nbmodel import NotebookModel  # noqa: E402
from reactor_mcp_server import build_host, parse_selection  # noqa: E402

from loro_sync import DocumentModel, MemoryStore, RoomClient, RoomServer  # noqa: E402
from loro_sync.mcp import Caller, DirectLocator, Rooms, RoomUnavailable  # noqa: E402
from loro_sync.rooms import serve_websockets  # noqa: E402

from .helpers import mcp_extensions as extensions  # noqa: E402


class Served:
    """A room server, an MCP host on it, and who the next tool call is for."""

    def __init__(self, listener, server):
        self.listener = listener
        self.server = server
        self.url = f"ws://localhost:{listener.sockets[0].getsockname()[1]}"
        self.who = Caller(credential="editor", user_id="agent:ada", name="Ada's agent")
        self.rooms = Rooms(locator=DirectLocator(self.url), caller=self.caller, open_timeout=3.0)
        self.host_extensions = extensions(self.rooms)
        self.host = build_host(self.host_extensions, name="loro-sync-test")
        self.mcp = self.host.build().server

    async def caller(self) -> Caller:
        return self.who

    async def call(self, tool: str, **arguments):
        result = await self.mcp.call_tool(tool, arguments)
        assert not result.is_error
        return result.structured_content

    def client(self, kind: str, room_id: str, token: str = "editor") -> RoomClient:
        return RoomClient(self.url, kind, room_id, token=token, open_timeout=3.0)


async def admit(request):
    """`viewer` may only view; everybody else edits."""
    return "view" if request.token == "viewer" else "update"


@pytest.fixture
async def served():
    server = RoomServer(MemoryStore(), admit=admit, autosave_delay=0.05, idle_timeout=0.5)
    listener = await serve_websockets(server, "localhost", 0)
    served = Served(listener, server)
    yield served
    await served.rooms.sessions.close()
    listener.close()
    await server.shutdown()
    await listener.wait_closed()


async def until(condition, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("Condition not met in time")
        await asyncio.sleep(0.005)


async def refused(served, tool: str, **arguments) -> str:
    with pytest.raises(ToolError) as caught:
        await served.mcp.call_tool(tool, arguments)
    return str(caught.value)


# -- what is served


async def test_toolsets_of_tools_that_say_what_they_are(served):
    assert sorted(toolset.name for toolset in served.host.declared_toolsets()) == ["documents", "notebooks"]
    built = served.host.build()
    assert built.toolsets == {"documents", "notebooks"}
    tools = await built.server.list_tools()
    assert len(tools) == len(built.tools) == 11
    for tool in tools:
        kind = tool.name.split("_", 1)[0]
        assert kind in ("document", "notebook"), tool.name
        assert tool.title and tool.annotations.title == tool.title, tool.name
        assert "Returns" in tool.description, tool.name
        said = tool.annotations
        assert None not in (said.read_only_hint, said.destructive_hint, said.idempotent_hint), tool.name
        assert said.open_world_hint is False, tool.name
        assert "room_id" in tool.input_schema["required"], tool.name
        reads = tool.name.split("_", 1)[1].startswith(("read", "list", "get"))
        assert said.read_only_hint is reads, tool.name
        if reads:
            assert said.idempotent_hint is True and said.destructive_hint is False, tool.name
    # Destructive is a tool that removes something. An edit that replaces a text is a write.
    assert [tool.name for tool in tools if tool.name.startswith("notebook_") and tool.annotations.destructive_hint] == [
        "notebook_delete_cell"
    ]
    for tool in tools:
        if tool.name.startswith("notebook_") or tool.name.endswith("_get_presence"):
            for name, argument in tool.input_schema["properties"].items():
                assert argument.get("description"), f"{tool.name}.{name}"


async def test_a_kind_is_what_its_extension_says(served):
    """The kind, the toolset, the plugin, the version and the model are the
    extension's: nothing about a kind is written in the frame."""
    from loro_sync.mcp import KindExtension

    documents, notebooks = served.host_extensions
    assert (documents.manifest().name, documents.manifest().version) == ("test-documents", "1.0.0")
    assert notebooks.manifest().name == "loro-sync-notebooks"
    await served.call("document_read", room_id="k1")
    (session,) = served.rooms.sessions._sessions.values()
    assert isinstance(session.model, DocumentModel)

    class Nameless(KindExtension):
        kind = "document"

    with pytest.raises(ValueError, match="names no toolset"):
        Nameless(served.rooms)


async def test_a_catalogue_gives_every_kind_its_list(served):
    assert "document_list" not in {tool.name for tool in served.host.build().tools}
    asked = []

    async def catalogue(kind, caller, space):
        asked.append((kind, caller.credential, space))
        if space == "elsewhere":
            raise RoomUnavailable("No Space elsewhere.")
        return [{"id": f"d{number}", "name": f"Note {number}"} for number in range(5)]

    rooms = Rooms(locator=DirectLocator(served.url), caller=served.caller, catalogue=catalogue)
    host = build_host(extensions(rooms), name="listed")
    mcp = host.build().server
    listed = {tool.name: tool for tool in await mcp.list_tools()}
    assert listed["document_list"].annotations.read_only_hint is True and "Returns" in listed["document_list"].description
    # The notebooks' toolset lists nothing: a host has its own tools for that.
    assert "notebook_list" not in listed
    answer = (await mcp.call_tool("document_list", {"space": "team", "offset": 3, "limit": 10})).structured_content
    assert answer == {"total": 5, "offset": 3, "documents": [{"id": "d3", "name": "Note 3"}, {"id": "d4", "name": "Note 4"}]}
    assert asked == [("document", "editor", "team")]
    with pytest.raises(ToolError, match="No Space elsewhere"):
        await mcp.call_tool("document_list", {"space": "elsewhere"})
    # Listing opens no room.
    assert len(rooms.sessions) == 0
    host.stop()


async def test_a_url_picks_toolsets(served):
    only = served.host.build(parse_selection("only=documents"))
    assert only.toolsets == {"documents"} and len(only.tools) == 3
    assert all(tool.name.startswith("document_") for tool in only.tools)
    without = served.host.build(parse_selection("without=documents"))
    assert without.toolsets == {"notebooks"}


async def test_opt_in_rooms_serve_nothing_until_asked():
    rooms = Rooms(locator=DirectLocator("ws://localhost:1"), default=False)
    host = build_host(extensions(rooms), name="opt-in")
    assert host.build().tools == ()
    assert host.build(parse_selection("notebooks")).toolsets == {"notebooks"}
    host.stop()


# -- documents


async def test_notebook_tools_edit_what_a_second_client_sees(served):
    async with served.client("notebook", "n1") as other:
        notebook = NotebookModel(other.doc)
        first = await served.call("notebook_insert_cell", room_id="n1", source="import math")
        assert first["index"] == 0 and first["total_cells"] == 1
        second = await served.call("notebook_insert_cell", room_id="n1", source="# Title", cell_type="markdown", index=0)
        third = await served.call("notebook_insert_cell", room_id="n1", source="print(math.pi)")
        await until(lambda: notebook.cell_ids() == [second["id"], first["id"], third["id"]])

        await served.call("notebook_set_cell_source", room_id="n1", cell=first["id"], source="import math\nimport os")
        edited = await served.call(
            "notebook_edit_cell_source", room_id="n1", cell=2, position=6, delete=7, insert="math.tau"
        )
        assert edited == {"id": third["id"], "length": len("print(math.tau)")}
        await until(lambda: notebook.get_cell_source(third["id"]) == "print(math.tau)")
        assert notebook.get_cell_source(first["id"]) == "import math\nimport os"

        # What another peer writes, the tools read: outputs are not theirs to make.
        notebook.append_output(third["id"], {"output_type": "stream", "name": "stdout", "text": "6.28\n" * 2000})
        read = await served.call("notebook_read", room_id="n1", limit=2)
        assert read["total_cells"] == 3 and read["next_offset"] == 2
        assert read["cells"][1] == {
            "index": 1, "id": first["id"], "cell_type": "code", "source": "import math\nimport os",
            "execution_count": None, "outputs": 0,
        }
        async def outputs():
            return (await served.call("notebook_read_cell", room_id="n1", cell=third["id"]))["outputs"]
        await until_async(outputs)
        cell = await served.call("notebook_read_cell", room_id="n1", cell=third["id"], max_output_chars=20)
        assert cell["index"] == 2 and cell["source"] == "print(math.tau)"
        assert cell["outputs"][0]["text"].startswith("6.28\n6.28\n") and "more characters" in cell["outputs"][0]["text"]
        assert (await served.call("notebook_read_cell", room_id="n1", cell=2, include_outputs=False))["outputs"] == 1

        moved = await served.call("notebook_move_cell", room_id="n1", cell=third["id"], to_index=0)
        assert moved["index"] == 0
        deleted = await served.call("notebook_delete_cell", room_id="n1", cell=second["id"])
        assert deleted == {"deleted": {"id": second["id"], "cell_type": "markdown"}, "total_cells": 2}
        await until(lambda: notebook.cell_ids() == [third["id"], first["id"]])

        assert "No cell with id 'nope'" in await refused(served, "notebook_delete_cell", room_id="n1", cell="nope")
        assert "No characters" in await refused(
            served, "notebook_edit_cell_source", room_id="n1", cell=0, position=90, delete=1
        )


async def until_async(read, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not await read():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("Condition not met in time")
        await asyncio.sleep(0.005)


# -- decks


async def test_a_tool_that_fails_midway_changes_nothing(served):
    documents = served.host_extensions[0]
    with pytest.raises(ToolError, match="halfway"):
        async with documents.write("f2") as session:
            session.model.append_block({"type": "paragraph", "children": []})
            raise ValueError("halfway")
    assert (await served.call("document_read", room_id="f2"))["total_blocks"] == 1
    room = served.server.get_room("document", "f2")
    await until(lambda: room.doc.oplog_vv == session.client.doc.oplog_vv)
    assert len(DocumentModel(room.doc)) == 1


# -- read-only rooms, presence, sessions


@pytest.mark.parametrize(
    "kind, read, write",
    [
        ("document", ("document_read", {}), ("document_insert_paragraph", {"text": "no"})),
        ("notebook", ("notebook_read", {}), ("notebook_insert_cell", {"source": "no"})),
    ],
)
async def test_a_read_only_room_reads_and_refuses_writes(served, kind, read, write):
    async with served.client(kind, "r1") as owner:
        await owner.flush()
        served.who = Caller(credential="viewer")
        await served.call(read[0], room_id="r1", **read[1])
        version = owner.doc.oplog_vv.encode()
        message = await refused(served, write[0], room_id="r1", **write[1])
        assert f"You may only view the {kind} r1" in message and "nothing was changed" in message
        (session,) = served.rooms.sessions._sessions.values()
        assert session.read_only and session.client.access == "view"
        await asyncio.sleep(0.05)
        assert owner.doc.oplog_vv.encode() == version
        assert (await served.call(f"{kind}_get_presence", room_id="r1"))["access"] == "view"


async def test_the_agent_shows_in_the_room_where_it_edits(served):
    async with served.client("notebook", "p1") as other:
        other.set_presence({"cell": None})
        await served.call("notebook_read", room_id="p1")
        await until(lambda: len(other.peers()) == 1)
        (agent,) = other.peers().values()
        assert agent["user"]["id"] == "agent:ada" and agent["user"]["name"] == "Ada's agent" and agent["user"]["color"]
        assert agent["kind"] == "notebook" and agent["selection"] is None
        cell = await served.call("notebook_insert_cell", room_id="p1", source="x = 1")
        await until(lambda: next(iter(other.peers().values()))["selection"] == {"cell": cell["id"]})
        presence = await served.call("notebook_get_presence", room_id="p1")
        assert presence["you"]["name"] == "Ada's agent" and presence["access"] == "update"
        assert [peer["selection"] for peer in presence["peers"]] == [{"cell": None}]


async def test_a_caller_without_a_name_is_the_configured_agent(served):
    served.rooms.sessions.agent_name = "Review bot"
    served.who = Caller()
    async with served.client("document", "p3") as other:
        await served.call("document_read", room_id="p3")
        await until(lambda: len(other.peers()) == 1)
        (agent,) = other.peers().values()
        assert agent["user"]["name"] == "Review bot" and agent["user"]["id"].startswith("agent-")


async def test_one_socket_per_room_and_caller_kept_between_calls(served):
    sessions = served.rooms.sessions
    await asyncio.gather(*(served.call("document_insert_paragraph", room_id="x1", text=str(n)) for n in range(5)))
    for _ in range(10):
        await served.call("document_read", room_id="x1")
    assert sessions.opened == 1 and len(sessions) == 1
    (session,) = sessions._sessions.values()
    assert session.calls == 15 and session.client.connection_count == 1
    assert len(served.server.get_room("document", "x1").connections) == 1
    assert (await served.call("document_read", room_id="x1"))["total_blocks"] == 6
    # Another room, another caller: a session each.
    await served.call("notebook_read", room_id="x1")
    served.who = Caller(credential="someone-else")
    await served.call("document_read", room_id="x1")
    assert sessions.opened == 3 and len(served.server.get_room("document", "x1").connections) == 2


async def test_a_tool_call_is_one_update_on_the_wire(served):
    async with served.client("document", "u1") as other:
        await served.call("document_read", room_id="u1")
        frames = []
        receive = other._receive
        other._receive = lambda frame: (frames.append(frame[0]), receive(frame))[1]
        await served.call("document_insert_paragraph", room_id="u1", text="1")
        await until(lambda: len(DocumentModel(other.doc)) == 2)
        await asyncio.sleep(0.05)
        assert frames.count(0x03) == 1
