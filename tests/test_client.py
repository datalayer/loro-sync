# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""RoomClient against a room server, over real WebSockets."""

import asyncio
import json
import socket
import threading

import pytest
from click.testing import CliRunner
from nbmodel import NotebookModel

from loro_sync import (
    DocumentModel,
    KindMismatchError,
    MemoryStore,
    RoomClient,
    RoomError,
    RoomRefused,
    RoomServer,
    protocol,
)
from loro_sync.cli import main, run
from loro_sync.kinds.document import paragraph
from loro_sync.rooms import ConnectionRefused, serve_websockets


class Served:
    def __init__(self, server, listener):
        self.server = server
        self.listener = listener
        self.port = listener.sockets[0].getsockname()[1]
        self.url = f"ws://localhost:{self.port}"

    def client(self, kind="document", room_id="d1", **options) -> RoomClient:
        options.setdefault("open_timeout", 3.0)
        return RoomClient(self.url, kind, room_id, **options)


@pytest.fixture
async def served():
    server = RoomServer(MemoryStore(), autosave_delay=0.05, idle_timeout=0.5)
    listener = await serve_websockets(server, "localhost", 0)
    yield Served(server, listener)
    listener.close()
    await server.shutdown()
    await listener.wait_closed()


async def until(condition, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("Condition not met in time")
        await asyncio.sleep(0.005)


def record_types(client: RoomClient) -> list:
    """The types of the frames a client receives from now on."""
    received = []
    receive = client._receive

    def recording(frame):
        received.append(frame[0])
        receive(frame)

    client._receive = recording
    return received


async def test_two_clients_edit_one_document(served):
    async with served.client() as a, served.client() as b:
        assert a.synced and a.seeded and protocol.read_kind(a.doc) == "document"
        one, two = DocumentModel(a.doc), DocumentModel(b.doc)
        one.append_block(paragraph("from a"))
        two.append_block(paragraph("from b"))
        await until(lambda: len(one) == 3 and len(two) == 3)
        assert one.to_lexical() == two.to_lexical()
        room = served.server.get_room("document", "d1")
        assert DocumentModel(room.doc).to_lexical() == one.to_lexical()
        assert len(room.connections) == 2
    await until(lambda: served.server.get_room("document", "d1").connections == {})


async def test_a_notebook_shared_by_an_agent_and_a_watcher(served):
    async with served.client("notebook", "n1") as agent, served.client("notebook", "n1") as watcher:
        seen = NotebookModel(watcher.doc)
        changes = []
        subscription = seen.observe(lambda change: changes.append((change.local, change.origin)))
        notebook = NotebookModel(agent.doc, origin="agent")
        cell = notebook.add_code_cell("print('hi')")
        notebook.append_output(cell, {"output_type": "stream", "name": "stdout", "text": ""})
        notebook.append_stream_text(cell, 0, "hi\n")
        notebook.set_execution_count(cell, 1)
        await until(lambda: len(seen) == 1 and seen[0]["execution_count"] == 1)
        assert seen.as_dict() == notebook.as_dict()
        assert seen[0]["outputs"] == [{"output_type": "stream", "name": "stdout", "text": "hi\n"}]
        assert changes and all(not local and origin in protocol.REMOTE_ORIGINS for local, origin in changes)
        subscription.unsubscribe()


async def test_reconnecting_exchanges_only_what_is_missing(served):
    async with served.client() as a, served.client(token="b") as b:
        one, two = DocumentModel(a.doc), DocumentModel(b.doc)
        for i in range(30):
            one.append_block(paragraph(f"line {i}"))
        await until(lambda: len(two) == 31)

        # b's socket is closed under it; it edits while away, and so does a.
        received = record_types(b)
        (connection,) = [c for c in served.server.connections() if c.token == "b"]
        await served.server.close_connection(connection, 1012, "restart")
        await until(lambda: not b.synced)
        two.insert_block(0, paragraph("written offline"))
        one.append_block(paragraph("meanwhile"))
        await b.wait_synced(3.0)
        await until(lambda: len(one) == 33 and len(two) == 33)
        assert one.to_lexical() == two.to_lexical()
        assert one.get_block(0)["children"][0]["text"] == "written offline"
        assert b.connection_count == 2
        # Caught up by version vector: an update, never the snapshot again.
        assert protocol.SYNC_SNAPSHOT not in received
        assert received[:3] == [protocol.WELCOME, protocol.UPDATE, protocol.SYNC_DONE]


async def test_a_client_survives_a_server_restart(served):
    client = served.client("notebook", "n1")
    await client.connect()
    notebook = NotebookModel(client.doc)
    notebook.add_code_cell("before")
    await client.flush()
    await until(lambda: len(NotebookModel(served.server.get_room("notebook", "n1").doc)) == 1)

    served.listener.close()
    await served.server.shutdown()
    await served.listener.wait_closed()
    await until(lambda: not client.synced)
    notebook.add_code_cell("while down")

    again = RoomServer(served.server.store)
    listener = await serve_websockets(again, "localhost", served.port)
    try:
        await client.wait_synced(5.0)
        await until(lambda: again.get_room("notebook", "n1") is not None
                    and len(NotebookModel(again.get_room("notebook", "n1").doc)) == 2)
        room = again.get_room("notebook", "n1")
        assert [c["source"] for c in NotebookModel(room.doc).cells()] == ["before", "while down"]
    finally:
        await client.close()
        listener.close()
        await again.shutdown()
        await listener.wait_closed()


async def test_a_viewer_is_told_it_is_read_only(served):
    async def admit(request):
        return "view" if request.token == "viewer" else "update"

    served.server.admit = admit
    errors = []
    async with served.client(token="viewer", on_error=lambda code, message: errors.append(code)) as viewer:
        async with served.client(token="writer") as writer:
            # Known from the WELCOME frame, before any update is refused.
            assert viewer.read_only and viewer.access == "view" and errors == []
            assert not writer.read_only and writer.access == "update"
            DocumentModel(viewer.doc).append_block(paragraph("refused"))
            await until(lambda: errors)
            assert errors == ["read_only"] and viewer.last_error[0] == "read_only"
            DocumentModel(writer.doc).append_block(paragraph("accepted"))
            await until(lambda: "accepted" in DocumentModel(viewer.doc).text())
            room = served.server.get_room("document", "d1")
            assert DocumentModel(room.doc).text() == "\naccepted"
            assert not writer.read_only


async def test_a_changed_access_level_reaches_the_client(served):
    levels = {"t": "update"}

    async def admit(request):
        return levels.get(request.token)

    served.server.admit = admit
    async with served.client(token="t") as client:
        assert client.access == "update" and not client.read_only
        levels["t"] = "view"
        await served.server.recheck_room("document", "d1")
        await until(lambda: client.read_only and client.access == "view")
        levels["t"] = "update"
        await served.server.recheck_room("document", "d1")
        await until(lambda: not client.read_only)
        DocumentModel(client.doc).append_block(paragraph("allowed again"))
        room = served.server.get_room("document", "d1")
        await until(lambda: "allowed again" in DocumentModel(room.doc).text())


async def test_rooms_hosted_by_tornado():
    tornado = pytest.importorskip("tornado")
    from tornado.httpserver import HTTPServer
    from tornado.netutil import bind_sockets
    from tornado.web import Application

    from loro_sync.rooms import tornado_handler

    async def admit(request):
        assert isinstance(request.context, tornado.web.RequestHandler)
        return {"w": "update", "v": "view"}.get(request.token)

    server = RoomServer(MemoryStore(), admit=admit, require_token=True)
    handler = tornado_handler(server)
    application = Application([
        (r"/api/rooms/([^/]+)/([^/]+)", handler),
        (r"/plain/.*", handler),
    ])
    sockets = bind_sockets(0, "localhost")
    http = HTTPServer(application)
    http.add_sockets(sockets)
    port = sockets[0].getsockname()[1]
    try:
        url = f"ws://localhost:{port}/api/rooms"
        async with RoomClient(url, "notebook", "n 1", token="w") as writer, \
                RoomClient(f"ws://localhost:{port}/plain", "notebook", "n 1", token="v") as viewer:
            assert viewer.read_only and not writer.read_only
            NotebookModel(writer.doc).add_code_cell("print('tornado')")
            await until(lambda: len(NotebookModel(viewer.doc)) == 1)
            room = server.get_room("notebook", "n 1")
            assert len(room.connections) == 2
            # Frames leave at once: Tornado does not ask for it by itself.
            for connection in room.connections.values():
                stream = connection.request.context.ws_connection.stream
                assert stream.socket.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
            writer.set_presence({"cell": NotebookModel(writer.doc).cell_ids()[0]})
            await until(lambda: writer.peer_id in viewer.peers())
        await until(lambda: room.connections == {})
        for token, kind, code in ((None, "notebook", 4001), ("x", "notebook", 4003), ("w", "drawing", 4004)):
            with pytest.raises(RoomRefused) as refused:
                await RoomClient(url, kind, "n1", token=token, open_timeout=3.0).connect()
            assert refused.value.code == code
    finally:
        http.stop()
        await http.close_all_connections()
        await server.shutdown()


async def test_refusals_raise(served):
    async def admit(request):
        return "update" if request.token == "good" else None

    served.server.admit = admit
    served.server.require_token = True
    with pytest.raises(RoomRefused) as refused:
        await served.client().connect()
    assert refused.value.code == 4001
    with pytest.raises(RoomRefused) as refused:
        await served.client(token="bad").connect()
    assert refused.value.code == 4003
    with pytest.raises(RoomRefused) as refused:
        await served.client("drawing", "x", token="good").connect()
    assert refused.value.code == 4004
    async with served.client(token="good") as client:
        assert client.synced


async def test_a_room_of_another_kind_raises(served):
    async with served.client("notebook", "n1"):
        await asyncio.sleep(0.1)
    served.server.store.snapshots[("document", "n1")] = served.server.store.snapshots[("notebook", "n1")]
    with pytest.raises((KindMismatchError, RoomRefused)) as error:
        await served.client("document", "n1").connect()
    assert isinstance(error.value, KindMismatchError)


async def test_no_server_times_out():
    port = socket.socket()
    port.bind(("localhost", 0))
    free = port.getsockname()[1]
    port.close()
    client = RoomClient(f"ws://localhost:{free}", "document", "d1")
    with pytest.raises(asyncio.TimeoutError):
        await client.connect(timeout=0.3)


async def test_presence_is_shared_and_removed_on_close(served):
    user = {"id": "u1", "name": "Ada", "color": "#f00", "avatarUrl": "https://example.org/a.png"}
    async with served.client("spreadsheet", "s1") as watcher:
        a = served.client("spreadsheet", "s1", user=user, presence_interval=0.05)
        await a.connect()
        selection = {"sheet": "sheet-1", "zones": [[0, 0, 0, 0]], "active": [0, 0]}
        a.set_presence(selection)
        await until(lambda: a.peer_id in watcher.peers())
        state = watcher.peers()[a.peer_id]
        assert state["user"] == user and state["kind"] == "spreadsheet"
        assert state["selection"] == selection and state["focused"] is True
        assert isinstance(state["at"], int)
        assert a.peers() == {}

        # Refreshed on a timer, so that it does not expire.
        at = state["at"]
        await until(lambda: watcher.peers()[a.peer_id]["at"] > at)

        # A newcomer learns it at once (it asks for everybody's presence).
        async with served.client("spreadsheet", "s1") as late:
            await until(lambda: a.peer_id in late.peers())

        a.set_presence({"sheet": "sheet-2", "zones": [], "active": [1, 1]}, focused=False)
        await until(lambda: watcher.peers()[a.peer_id]["focused"] is False)
        await a.close()
        await until(lambda: watcher.peers() == {})


async def test_presence_written_twice_in_one_tick_shows_the_last(served):
    async with served.client() as watcher, served.client() as a:
        seen = []
        receive = watcher._receive

        def receiving(frame):
            receive(frame)
            if frame[0] == protocol.PRESENCE:
                seen.append(watcher.peers().get(a.peer_id, {}).get("selection"))

        watcher._receive = receiving
        # Three writes without a pause: the store keeps one per millisecond.
        a.set_presence({"at": 1})
        a.set_presence({"at": 2})
        a.set_presence({"at": 3})
        await until(lambda: watcher.peers().get(a.peer_id, {}).get("selection") == {"at": 3})
        assert seen[0] == {"at": 1} and {"at": 2} not in seen

        # A lone write is written at once: nothing waits.
        await asyncio.sleep(0.003)
        a.set_presence({"at": 4})
        assert a.presence.get(a.peer_id)["selection"] == {"at": 4} and not a._presence_timer
        await until(lambda: watcher.peers()[a.peer_id]["selection"] == {"at": 4})

        # Withdrawn right after a write: gone for the peers too.
        a.set_presence({"at": 5})
        a.clear_presence()
        await until(lambda: watcher.peers() == {})
        a.clear_presence()
        a.set_presence({"at": 6})
        await until(lambda: watcher.peers().get(a.peer_id, {}).get("selection") == {"at": 6})

        # From another thread too.
        def write():
            a.set_presence({"at": 7})
            a.set_presence({"at": 8})

        await asyncio.to_thread(write)
        await until(lambda: watcher.peers()[a.peer_id]["selection"] == {"at": 8})

        # Closing right after a write still says goodbye.
        a.set_presence({"at": 9})
        await a.close()
        await until(lambda: watcher.peers() == {})


async def test_a_refused_token_is_renewed_once(served):
    valid = {"t1"}
    asked = []

    async def admit(request):
        return "update" if request.token in valid else None

    async def token():
        asked.append(f"t{len(asked) + 1}")
        return asked[-1]

    def connection_of(client):
        (connection,) = [c for c in served.server.connections() if c.token == client._token]
        return connection

    served.server.admit = admit
    client = served.client(token=token)
    await client.connect()
    try:
        assert asked == ["t1"] and client.last_close is None

        # A restart is rejoined with the token the client has.
        await served.server.evict("document", "d1", code=1012, reason="restart")
        await until(lambda: client.connection_count == 2 and client.synced)
        assert asked == ["t1"] and client.last_close == (1012, "restart")

        # Its hour is over: the room refuses it, the client asks for another.
        valid.clear()
        valid.add("t2")
        await served.server.close_connection(connection_of(client), 4003, "token expired")
        await until(lambda: client.connection_count == 3 and client.synced)
        assert asked == ["t1", "t2"] and client.last_close == (4003, "token expired")
        assert connection_of(client).token == "t2"

        # The same for a policy close.
        valid.add("t3")
        valid.discard("t2")
        await served.server.close_connection(connection_of(client), 1008, "token revoked")
        await until(lambda: client.connection_count == 4 and client.synced)
        assert asked == ["t1", "t2", "t3"] and client.last_close == (1008, "token revoked")

        # Refused with the new token too: final, and the client says why.
        valid.clear()
        await served.server.close_connection(connection_of(client), 4003, "access revoked")
        await until(lambda: client._task.done())
        with pytest.raises(RoomRefused) as refused:
            await client.wait_synced(1.0)
        assert refused.value.code == 4003
        assert asked == ["t1", "t2", "t3", "t4"] and client.connection_count == 5
        assert client.last_close == (4003, "refused")
    finally:
        await client.close()


async def test_a_static_token_refused_is_final(served):
    valid = {"good"}

    async def admit(request):
        return "update" if request.token in valid else None

    served.server.admit = admit
    client = served.client(token="good")
    await client.connect()
    try:
        (connection,) = served.server.connections()
        await served.server.close_connection(connection, 4003, "token expired")
        await until(lambda: client._task.done())
        with pytest.raises(RoomRefused) as refused:
            await client.wait_synced(1.0)
        assert refused.value.code == 4003 and client.connection_count == 1
        assert client.last_close == (4003, "token expired")
    finally:
        await client.close()


async def test_a_token_provider_that_refuses_or_fails(served):
    def refuses():
        raise RoomRefused(4003, "the door said no")

    with pytest.raises(RoomRefused, match="the door said no"):
        await served.client(token=refuses).connect()
    with pytest.raises(RoomError, match="gave no token"):
        await served.client(token=lambda: "").connect()

    # Any other failure is retried like a lost connection.
    answers = [OSError("door unreachable"), "t1"]

    def flaky():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async with served.client(token=flaky) as client:
        assert client.synced and client.last_error == ("token", "door unreachable") and not answers


async def test_a_room_open_elsewhere_is_retried_until_it_is_free(served):
    elsewhere = True
    attempts = []

    async def admit(request):
        attempts.append(elsewhere)
        if elsewhere:
            # What a host says while the room is open in another mode.
            raise ConnectionRefused(protocol.CLOSE_OPEN_ELSEWHERE, "open elsewhere")
        return "update"

    served.server.admit = admit
    client = served.client("notebook", "n1", max_backoff=0.05)
    task = asyncio.ensure_future(client.connect(timeout=5.0))
    try:
        await until(lambda: len(attempts) >= 3)
        # Not final: the client keeps trying, and says why it waits.
        assert not task.done() and client._fatal is None
        assert client.last_close == (4009, "open elsewhere") and not client.synced
        elsewhere = False
        await task
        assert client.synced and client.last_close == (4009, "open elsewhere")
    finally:
        await client.close()


async def test_handshake_headers_reach_the_host(served):
    seen = {}

    async def admit(request):
        headers = request.context.request.headers
        seen.update(cookie=headers.get("Cookie"), xsrf=headers.get("X-XSRFToken"))
        return "update"

    served.server.admit = admit
    async with served.client(headers={"Cookie": "_xsrf=abc; session=1", "X-XSRFToken": "abc"}):
        assert seen == {"cookie": "_xsrf=abc; session=1", "xsrf": "abc"}


async def test_a_transaction_that_raises_changes_nothing(served):
    async with served.client() as a, served.client() as b:
        one, two = DocumentModel(a.doc), DocumentModel(b.doc)
        received = record_types(b)
        before = one.to_lexical()

        with pytest.raises(ValueError, match="halfway"):
            with a.transaction():
                one.append_block(paragraph("first"))
                one.append_block(paragraph("second"))
                raise ValueError("halfway")
        assert one.to_lexical() == before
        await a.flush()
        # One update that changes nothing: the peer never holds half of it.
        await until(lambda: received.count(protocol.UPDATE) == 1)
        assert b.doc.oplog_vv == a.doc.oplog_vv and two.to_lexical() == before

        # One that ends well is one update, whatever it committed inside.
        with a.transaction("tool"):
            one.append_block(paragraph("first"))
            one.append_block(paragraph("second"))
        await until(lambda: len(two) == 3)
        assert received.count(protocol.UPDATE) == 2

        # Nested: the inner failure undoes its own edits only.
        with a.transaction():
            one.append_block(paragraph("third"))
            with pytest.raises(KeyError):
                with a.transaction():
                    one.append_block(paragraph("never"))
                    raise KeyError("inner")
        await until(lambda: len(two) == 4)
        assert two.text().splitlines()[-1] == "third" and received.count(protocol.UPDATE) == 3


async def test_presence_is_removed_when_a_connection_drops(served):
    async with served.client() as watcher, served.client() as a:
        a.set_presence({"anchor": "AAA=", "focus": "AAA="})
        await until(lambda: a.peer_id in watcher.peers())
        await asyncio.sleep(0.005)
        # No goodbye from a: its socket is closed by the server.
        a.reconnect = False
        (connection,) = [c for c in served.server.connections() if c.presence_keys]
        await served.server.close_connection(connection, 1012, "dropped")
        await until(lambda: watcher.peers() == {})


async def test_an_opaque_room_is_seeded_by_the_first_client(served):
    async with served.client("deck", "k1") as first:
        assert not first.seeded
        first.write_meta()
        first.doc.get_map("components").insert("c1", {"type": "title"})
        first.commit("seed")
        await first.flush()
        async with served.client("deck", "k1") as second:
            assert second.seeded
            assert second.doc.get_map("components").get_deep_value() == {"c1": {"type": "title"}}
    with pytest.raises(KindMismatchError):
        await served.client("spreadsheet", "x1", doc=first.doc.fork()).connect()


async def test_commits_from_another_thread_are_sent(served):
    async with served.client("notebook", "n1") as client:
        notebook = NotebookModel(client.doc)
        thread = threading.Thread(target=lambda: notebook.add_code_cell("from a thread"))
        thread.start()
        await asyncio.to_thread(thread.join)
        room = served.server.get_room("notebook", "n1")
        await until(lambda: len(NotebookModel(room.doc)) == 1)


async def test_pings_keep_a_quiet_connection(served):
    async with served.client(ping_interval=0.03, ping_timeout=0.03) as client:
        received = record_types(client)
        await asyncio.sleep(0.2)
        assert client.synced and client.connection_count == 1
        assert received.count(protocol.PONG) >= 3


async def test_the_command_serves_every_kind_from_a_directory(tmp_path):
    port = socket.socket()
    port.bind(("localhost", 0))
    free = port.getsockname()[1]
    port.close()
    serving = asyncio.ensure_future(run("localhost", free, str(tmp_path), 0.1, 60.0))
    try:
        url = f"ws://localhost:{free}"
        async with RoomClient(url, "document", "d1") as document, RoomClient(url, "notebook", "n1") as notebook:
            DocumentModel(document.doc).append_block(paragraph("on disk"))
            NotebookModel(notebook.doc).add_code_cell("1+1")
            await document.flush()
            await notebook.flush()
            async with RoomClient(url, "spreadsheet", "s1") as sheet:
                assert not sheet.seeded
        await until(lambda: (tmp_path / "document" / "d1.json").exists()
                    and (tmp_path / "notebook" / "n1.ipynb").exists())
    finally:
        serving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await serving
    stored = json.loads((tmp_path / "document" / "d1.json").read_text())
    assert stored["root"]["children"][1]["children"][0]["text"] == "on disk"
    assert json.loads((tmp_path / "notebook" / "n1.ipynb").read_text())["cells"][0]["source"] == "1+1"
    assert (tmp_path / "document" / "d1.loro").stat().st_size > 0
    assert not (tmp_path / "spreadsheet").exists()


def test_the_command_line():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    for option in ("--port", "--host", "--store", "--autosave-interval", "--idle-timeout", "--log-level"):
        assert option in result.output
