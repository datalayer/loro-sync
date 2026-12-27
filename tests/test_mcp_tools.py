# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The MCP tools of each kind, against a room server over real WebSockets:
what a tool writes, a second client of the room sees."""

import asyncio

import pytest

pytest.importorskip("reactor_mcp_server")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from nbmodel import NotebookModel  # noqa: E402
from reactor_mcp_server import build_host, parse_selection  # noqa: E402

from loro_sync import (  # noqa: E402
    DeckModel,
    DocumentModel,
    MemoryStore,
    RoomClient,
    RoomServer,
    SpreadsheetModel,
)
from loro_sync.mcp import Caller, DirectLocator, Rooms, extensions  # noqa: E402
from loro_sync.rooms import serve_websockets  # noqa: E402

DECK = {
    "deck": {"title": "Review"},
    "slides": [
        {"id": "intro", "type": "title", "title": "Review", "subtitle": "Q3"},
        {"id": "points", "type": "bullets", "title": "Points", "items": ["One", "Two"]},
    ],
    "components": [{"name": "Bars", "code": "export default () => null"}],
}


class Served:
    """A room server, an MCP host on it, and who the next tool call is for."""

    def __init__(self, listener, server):
        self.listener = listener
        self.server = server
        self.url = f"ws://localhost:{listener.sockets[0].getsockname()[1]}"
        self.who = Caller(credential="editor", user_id="agent:ada", name="Ada's agent")
        self.rooms = Rooms(locator=DirectLocator(self.url), caller=self.caller, open_timeout=3.0)
        self.host = build_host(extensions(self.rooms), name="loro-sync-test")
        self.mcp = self.host.build().server

    async def caller(self) -> Caller:
        return self.who

    async def call(self, tool: str, **arguments):
        result = await self.mcp.call_tool(tool, arguments)
        assert not result.is_error
        return result.structured_content["result"]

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


async def test_four_toolsets_of_tools_that_say_what_they_are(served):
    assert sorted(toolset.name for toolset in served.host.declared_toolsets()) == [
        "decks",
        "documents",
        "notebooks-loro",
        "spreadsheets",
    ]
    built = served.host.build()
    assert built.toolsets == {"decks", "documents", "notebooks-loro", "spreadsheets"}
    tools = await built.server.list_tools()
    assert len(tools) == len(built.tools) == 44
    for tool in tools:
        kind = tool.name.split("_", 1)[0]
        assert kind in ("document", "deck", "spreadsheet", "notebook"), tool.name
        assert tool.title and tool.annotations.title == tool.title, tool.name
        assert "Returns" in tool.description, tool.name
        said = tool.annotations
        assert None not in (said.read_only_hint, said.destructive_hint, said.idempotent_hint), tool.name
        assert said.open_world_hint is False, tool.name
        assert "room_id" in tool.input_schema["required"], tool.name
        for name, argument in tool.input_schema["properties"].items():
            assert argument.get("description"), f"{tool.name}.{name}"
        reads = tool.name.split("_", 1)[1].startswith(("read", "list", "get"))
        assert said.read_only_hint is reads, tool.name
        if reads:
            assert said.idempotent_hint is True and said.destructive_hint is False, tool.name


async def test_a_url_picks_toolsets(served):
    only = served.host.build(parse_selection("only=documents"))
    assert only.toolsets == {"documents"} and len(only.tools) == 12
    assert all(tool.name.startswith("document_") for tool in only.tools)
    without = served.host.build(parse_selection("without=spreadsheets,decks"))
    assert without.toolsets == {"documents", "notebooks-loro"}


async def test_opt_in_rooms_serve_nothing_until_asked():
    rooms = Rooms(locator=DirectLocator("ws://localhost:1"), default=False)
    host = build_host(extensions(rooms), name="opt-in")
    assert host.build().tools == ()
    assert host.build(parse_selection("notebooks-loro")).toolsets == {"notebooks-loro"}
    host.stop()


# -- documents


async def test_document_tools_edit_what_a_second_client_sees(served):
    async with served.client("document", "d1") as other:
        document = DocumentModel(other.doc)
        inserted = await served.call("document_insert_paragraph", room_id="d1", text="Hello")
        assert inserted == {"index": 1, "inserted": 1, "total_blocks": 2}
        await served.call("document_insert_heading", room_id="d1", text="Title", level=2, index=0)
        await served.call("document_insert_quote", room_id="d1", text="Quoted")
        await served.call("document_insert_code", room_id="d1", source="print(1)", language="python")
        cell = await served.call("document_insert_jupyter_cell", room_id="d1", source="1 + 1")
        assert cell["inserted"] == 2
        await served.call(
            "document_insert_block", room_id="d1", block={"type": "horizontalrule", "version": 1}, index=1
        )
        await until(lambda: len(document) == 8)
        assert [block["type"] for block in document.blocks()] == [
            "heading", "horizontalrule", "paragraph", "paragraph", "quote", "code", "jupyter-input", "jupyter-output",
        ]
        assert document.get_block(0)["tag"] == "h2"

        read = await served.call("document_read", room_id="d1", limit=3)
        assert read["total_blocks"] == 8 and read["next_offset"] == 3
        assert read["blocks"][0] == {"index": 0, "type": "heading", "tag": "h2", "text": "Title"}
        page = await served.call("document_read", room_id="d1", offset=6, format="lexical")
        assert [each["index"] for each in page["blocks"]] == [6, 7] and "next_offset" not in page
        assert page["blocks"][0]["block"]["type"] == "jupyter-input"

        assert (await served.call("document_set_block_text", room_id="d1", index=3, text="Hello, all"))["text"] == "Hello, all"
        assert (await served.call("document_read_block", room_id="d1", index=3))["block"]["children"][0]["text"] == "Hello, all"
        await served.call("document_move_block", room_id="d1", from_index=3, to_index=0)
        deleted = await served.call("document_delete_block", room_id="d1", index=2)
        assert deleted["deleted"]["type"] == "horizontalrule" and deleted["total_blocks"] == 7
        await until(lambda: len(document) == 7 and document.text().startswith("Hello, all\nTitle\n"))

        assert "No block at index 40" in await refused(served, "document_delete_block", room_id="d1", index=40)


# -- notebooks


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


async def test_deck_tools_edit_what_a_second_client_sees(served):
    assert "room is empty" in await refused(served, "deck_read", room_id="k1")
    async with served.client("deck", "k1") as other:
        deck = DeckModel(other.doc)
        deck.seed(DECK)
        async def seeded():
            try:
                return await served.call("deck_read", room_id="k1")
            except ToolError:
                return None
        await until_async(seeded)

        read = await served.call("deck_read", room_id="k1", limit=1)
        assert read["deck"] == {"title": "Review"} and read["total_slides"] == 2 and read["next_offset"] == 1
        assert read["slides"] == [{"index": 0, "id": "intro", "type": "title", "title": "Review"}]
        assert read["components"] == ["Bars"]
        assert (await served.call("deck_read_slide", room_id="k1", slide=1))["slide"] == DECK["slides"][1]

        added = await served.call(
            "deck_insert_slide", room_id="k1", slide={"type": "statement", "statement": "Ship it"}, index=1
        )
        assert added["index"] == 1 and added["total_slides"] == 3
        copy = await served.call("deck_duplicate_slide", room_id="k1", slide="points")
        assert copy["index"] == 3
        await served.call("deck_move_slide", room_id="k1", slide=copy["id"], to_index=0)
        await served.call("deck_set_slide_field", room_id="k1", slide="points", path="items.2", value="Three")
        field = await served.call("deck_set_slide_field", room_id="k1", slide="intro", path="title", value="The review")
        assert field == {"id": "intro", "path": "title", "value": "The review"}
        text = await served.call(
            "deck_edit_slide_text", room_id="k1", slide="intro", path="subtitle", position=2, insert=" 2026"
        )
        assert text["text"] == "Q3 2026"
        await served.call("deck_delete_slide_field", room_id="k1", slide="points", path="items.0")
        await served.call("deck_set_meta_field", room_id="k1", path="title", value="Board review")
        await served.call("deck_delete_slide", room_id="k1", slide=added["id"])
        await until(lambda: deck.slide_ids() == [copy["id"], "intro", "points"] and deck.meta["title"] == "Board review")
        assert deck.get_slide("intro") == {"id": "intro", "type": "title", "title": "The review", "subtitle": "Q3 2026"}
        assert deck.get_slide("points")["items"] == ["Two", "Three"]
        assert deck.get_slide(copy["id"])["items"] == ["One", "Two"]

        assert (await served.call("deck_set_component", room_id="k1", component={"name": "Line", "code": "l"}))["added"]
        assert (await served.call("deck_read_component", room_id="k1", name="Line")) == {"name": "Line", "code": "l"}
        await served.call("deck_delete_component", room_id="k1", name="Bars")
        await until(lambda: [each["name"] for each in deck.components()] == ["Line"])

        assert "No slide with id 'gone'" in await refused(served, "deck_read_slide", room_id="k1", slide="gone")
        assert "no text" in await refused(
            served, "deck_edit_slide_text", room_id="k1", slide="intro", path="type", position=0
        )


# -- spreadsheets


async def test_spreadsheet_tools_edit_what_a_second_client_sees(served):
    assert "room is empty" in await refused(served, "spreadsheet_list_sheets", room_id="s1")
    async with served.client("spreadsheet", "s1") as other:
        other.write_meta()
        workbook = SpreadsheetModel(other.doc)
        (sheet,) = workbook.seed()
        async def seeded():
            try:
                return await served.call("spreadsheet_list_sheets", room_id="s1")
            except ToolError:
                return None
        await until_async(seeded)
        assert (await served.call("spreadsheet_list_sheets", room_id="s1")) == {
            "sheets": [{"id": sheet, "name": "Sheet1", "used_range": None}]
        }
        assert (await served.call("spreadsheet_read_range", room_id="s1"))["rows"] == []

        written = await served.call(
            "spreadsheet_set_cells", room_id="s1", rows=[["Item", "Price"], ["Tea", 3.5], ["Coffee", 4], [None, "=SUM(B2:B3)"]]
        )
        assert written == {"sheet": "Sheet1", "range": "A1:B4", "cells": 8}
        await until(lambda: workbook.used_range() == "A1:B4")
        assert workbook.get_cell(None, "B4") == "=SUM(B2:B3)"

        await served.call("spreadsheet_insert_rows", room_id="s1", row=2, count=2)
        await served.call("spreadsheet_set_cells", room_id="s1", rows=[["Milk", 1]], top_left="A2")
        await served.call("spreadsheet_insert_columns", room_id="s1", column="B")
        read = await served.call("spreadsheet_read_range", room_id="s1")
        assert read["range"] == "A1:C6" and read["rows"] == [
            ["Item", None, "Price"],
            ["Milk", None, 1],
            [None, None, None],
            ["Tea", None, 3.5],
            ["Coffee", None, 4],
            [None, None, {"formula": "=SUM(C4:C5)", "value": 7.5}],
        ]
        paged = await served.call("spreadsheet_read_range", room_id="s1", range="A1:C6", max_rows=2, formulas=False)
        assert paged["range"] == "A1:C2" and paged["next_range"] == "A3:C6"
        await served.call("spreadsheet_delete_rows", room_id="s1", row=3)
        await served.call("spreadsheet_delete_columns", room_id="s1", column="B")
        await until(lambda: workbook.read_range(None, "A1:B5") == [
            ["Item", "Price"], ["Milk", 1], ["Tea", 3.5], ["Coffee", 4], [None, "=SUM(B3:B4)"],
        ])

        added = await served.call("spreadsheet_add_sheet", room_id="s1", name="Budget")
        assert [each["name"] for each in added["sheets"]] == ["Sheet1", "Budget"]
        await served.call("spreadsheet_set_cells", room_id="s1", rows=[["=Sheet1!B5"]], sheet="Budget")
        await served.call("spreadsheet_rename_sheet", room_id="s1", sheet="Sheet1", name="Prices")
        await until(lambda: [each["name"] for each in workbook.sheets()] == ["Prices", "Budget"])
        await until(lambda: workbook.get_cell("Budget", "A1") == "=Prices!B5")

        assert "No sheet 'Nope'" in await refused(served, "spreadsheet_read_range", room_id="s1", sheet="Nope")
        assert "not a column" in await refused(served, "spreadsheet_insert_columns", room_id="s1", column="7")


async def test_a_tool_that_fails_midway_changes_nothing(served):
    async with served.client("spreadsheet", "f1") as other:
        other.write_meta()
        workbook = SpreadsheetModel(other.doc)
        workbook.seed()
        await other.flush()
        await until_async(lambda: listed(served, "f1"))
        await served.call("spreadsheet_set_cells", room_id="f1", rows=[["kept", 1]])
        await until(lambda: workbook.used_range() == "A1:B1")
        states = []
        subscription = other.doc.subscribe_root(
            lambda event: states.append(workbook.read_range(None, "A1:B2"))
        )

        # The first cells are written before the bad one is met.
        message = await refused(
            served, "spreadsheet_set_cells", room_id="f1", rows=[["changed", 2], ["more", {"not": "a value"}]]
        )
        assert "is not a cell value" in message
        (session,) = served.rooms.sessions._sessions.values()
        assert session.model.read_range(None, "A1:B2") == [["kept", 1], [None, None]]
        await session.client.flush()
        await until(lambda: other.doc.oplog_vv == session.client.doc.oplog_vv)
        assert workbook.read_range(None, "A1:B2") == [["kept", 1], [None, None]]
        # Whatever the peer was told, it never held the half-written cells.
        assert all(state == [["kept", 1], [None, None]] for state in states)

        # And the room goes on.
        await served.call("spreadsheet_set_cells", room_id="f1", rows=[["after"]], top_left="A2")
        await until(lambda: workbook.get_cell(None, "A2") == "after")
        subscription.unsubscribe()

    # A failure after an edit of a document's tree.
    from loro_sync.mcp import DocumentsExtension

    documents = DocumentsExtension(served.rooms)
    with pytest.raises(ToolError, match="halfway"):
        async with documents.write("f2") as session:
            session.model.append_block({"type": "paragraph", "children": []})
            raise ValueError("halfway")
    assert (await served.call("document_read", room_id="f2"))["total_blocks"] == 1
    room = served.server.get_room("document", "f2")
    await until(lambda: room.doc.oplog_vv == session.client.doc.oplog_vv)
    assert len(DocumentModel(room.doc)) == 1


async def listed(served, room_id):
    try:
        return await served.call("spreadsheet_list_sheets", room_id=room_id)
    except ToolError:
        return None


# -- read-only rooms, presence, sessions


@pytest.mark.parametrize(
    "kind, read, write",
    [
        ("document", ("document_read", {}), ("document_insert_paragraph", {"text": "no"})),
        ("notebook", ("notebook_read", {}), ("notebook_insert_cell", {"source": "no"})),
        ("deck", ("deck_read", {}), ("deck_insert_slide", {"slide": {"type": "title"}})),
        ("spreadsheet", ("spreadsheet_read_range", {}), ("spreadsheet_set_cells", {"rows": [["no"]]})),
    ],
)
async def test_a_read_only_room_reads_and_refuses_writes(served, kind, read, write):
    async with served.client(kind, "r1") as owner:
        if kind == "deck":
            DeckModel(owner.doc).seed(DECK)
        elif kind == "spreadsheet":
            SpreadsheetModel(owner.doc).seed()
        await owner.flush()
        served.who = Caller(credential="viewer")
        async def readable():
            try:
                return await served.call(read[0], room_id="r1", **read[1])
            except ToolError:
                return None
        await until_async(readable)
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

    async with served.client("deck", "p2") as other:
        DeckModel(other.doc).seed(DECK)
        await other.flush()
        async def edited():
            try:
                return await served.call("deck_set_slide_field", room_id="p2", slide="points", path="items.0", value="1")
            except ToolError:
                return None
        await until_async(edited)
        await until(lambda: any(
            peer["selection"] == {"slide": "points", "path": ["items", 0]} for peer in other.peers().values()
        ))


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
        await served.call("document_insert_jupyter_cell", room_id="u1", source="1")
        await until(lambda: len(DocumentModel(other.doc)) == 3)
        await asyncio.sleep(0.05)
        assert frames.count(0x03) == 1
