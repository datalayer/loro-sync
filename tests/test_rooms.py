# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The room server, driven frame by frame."""

import asyncio

import pytest
from loro import EphemeralStore, LoroDoc

from loro_sync import protocol
from loro_sync.kinds.document import DocumentModel, paragraph
from loro_sync.rooms import ConnectionRefused, MemoryStore, RoomServer

from .helpers import Peer, settle


@pytest.fixture
async def server():
    server = RoomServer(MemoryStore(), autosave_delay=0.05, autosave_max_delay=0.2, idle_timeout=0.2)
    yield server
    await server.shutdown()


async def joined(server, kind="document", room_id="d1", token=None) -> Peer:
    peer = Peer()
    await peer.join(server, kind, room_id, token)
    await peer.sync()
    return peer


async def test_welcome_is_the_first_frame_and_says_the_access(server):
    async def admit(request):
        return request.token

    server.admit = admit
    peer = Peer()
    connection = await server.connect("notebook", "n1", "view", peer.send, peer.close)
    server.receive(connection, protocol.encode(protocol.SYNC_REQUEST))
    await settle()
    assert [f[0] for f in peer.frames] == [protocol.WELCOME, protocol.SYNC_SNAPSHOT, protocol.SYNC_DONE]
    assert protocol.decode_welcome(peer.frames[0][1:]) == ("view", "notebook")
    writer = Peer()
    await writer.join(server, "notebook", "n1", "update")
    assert writer.welcome == ("update", "notebook")


async def test_a_new_client_gets_a_snapshot_then_the_server_version(server):
    peer = Peer()
    await peer.join(server, "document", "d1")
    peer.push(protocol.SYNC_REQUEST)
    await settle()
    assert [f[0] for f in peer.frames] == [protocol.SYNC_SNAPSHOT, protocol.SYNC_DONE]
    await peer.absorb()
    assert protocol.read_kind(peer.doc) == "document"
    assert peer.take(protocol.SYNC_DONE) == [peer.doc.oplog_vv.encode()]
    assert DocumentModel(peer.doc).to_lexical()["root"]["children"][0]["type"] == "paragraph"


async def test_a_returning_client_gets_only_what_it_lacks(server):
    a = await joined(server)
    for i in range(49):
        DocumentModel(a.doc).append_block(paragraph(f"line {i}"))
    await a.commit_and_send()
    b = await joined(server)
    await server.disconnect(b.connection)
    DocumentModel(a.doc).append_block(paragraph("line 49"))
    await a.commit_and_send()
    room = server.get_room("document", "d1")
    snapshot_size = len(room.snapshot())

    # b comes back with its version vector, and with an edit made offline.
    DocumentModel(b.doc).insert_block(0, paragraph("offline"))
    b.doc.commit()
    await b.join(server, "document", "d1")
    b.push(protocol.SYNC_REQUEST, b.doc.oplog_vv.encode())
    await settle()
    assert [f[0] for f in b.frames] == [protocol.UPDATE, protocol.SYNC_DONE]
    assert len(b.frames[0]) < snapshot_size / 10
    b.frames = []
    await b.sync()
    await a.absorb()
    assert DocumentModel(a.doc).text() == DocumentModel(b.doc).text()
    assert DocumentModel(a.doc).text().startswith("offline\n")
    assert "line 49" in DocumentModel(room.doc).text()

    # In step now: a third request brings an update with nothing in it.
    version = b.doc.oplog_vv.encode()
    b.push(protocol.SYNC_REQUEST, version)
    await settle()
    assert await b.absorb() == 1
    assert b.doc.oplog_vv.encode() == version


async def test_updates_are_relayed_as_received(server):
    a, b, c = await joined(server), await joined(server), await joined(server)
    DocumentModel(a.doc).append_block(paragraph("hello"))
    update = await a.commit_and_send()
    assert a.frames == []
    assert b.frames == [protocol.encode(protocol.UPDATE, update)]
    # The very frame, not a copy re-encoded per peer.
    assert b.frames[0] is c.frames[0]
    await b.absorb()
    assert DocumentModel(b.doc).text() == "\nhello"


async def test_an_unsynced_connection_is_not_sent_updates(server):
    a = await joined(server)
    late = Peer()
    await late.join(server, "document", "d1")
    DocumentModel(a.doc).append_block(paragraph("early"))
    await a.commit_and_send()
    assert late.frames == []
    await late.sync()
    assert DocumentModel(late.doc).text() == "\nearly"


async def test_a_viewer_cannot_update_but_is_seen(server):
    async def admit(request):
        return {"writer": "update", "viewer": "view"}.get(request.token)

    server.admit = admit
    writer = await joined(server, token="writer")
    viewer = await joined(server, token="viewer")
    assert viewer.connection.access == "view" and not viewer.connection.can_update

    DocumentModel(viewer.doc).append_block(paragraph("not allowed"))
    await viewer.commit_and_send()
    assert viewer.errors() == ["read_only"]
    assert writer.frames == []
    assert "not allowed" not in DocumentModel(server.get_room("document", "d1").doc).text()

    # Its presence is relayed all the same.
    store = EphemeralStore(30000)
    store.set("7", {"user": {"id": "v", "name": "Viewer", "color": "#000"}, "selection": None})
    viewer.push(protocol.PRESENCE, store.encode("7"))
    await settle()
    assert writer.take(protocol.PRESENCE) == [store.encode("7")]

    # And it still receives the writer's updates.
    DocumentModel(writer.doc).append_block(paragraph("allowed"))
    await writer.commit_and_send()
    assert len(viewer.take(protocol.UPDATE)) == 1


async def test_admission_refusals_use_the_close_codes(server):
    async def admit(request):
        request.user = {"id": request.token}
        return "update" if request.token == "good" else None

    server.admit = admit
    server.require_token = True

    peer = Peer()
    with pytest.raises(ConnectionRefused) as refused:
        await peer.join(server, "document", "d1")
    assert refused.value.code == 4001 and peer.closed[0] == 4001

    peer = Peer()
    with pytest.raises(ConnectionRefused):
        await peer.join(server, "document", "d1", "bad")
    assert peer.closed[0] == 4003

    peer = Peer()
    with pytest.raises(ConnectionRefused):
        await peer.join(server, "drawing", "d1", "good")
    assert peer.closed[0] == 4004
    assert server.live_rooms() == []

    peer = await joined(server, token="good")
    assert peer.connection.user == {"id": "good"}


async def test_recheck_changes_the_access_or_closes(server):
    levels = {"t": "update"}

    async def admit(request):
        return levels.get(request.token)

    server.admit = admit
    peer = await joined(server, token="t")
    levels["t"] = "view"
    assert await server.recheck(peer.connection) == "view"
    await settle()
    assert [protocol.decode_welcome(p) for p in peer.take(protocol.WELCOME)] == [("view", "document")]
    # Unchanged: nothing is sent again.
    assert await server.recheck(peer.connection) == "view"
    await settle()
    assert peer.take(protocol.WELCOME) == []
    DocumentModel(peer.doc).append_block(paragraph("x"))
    await peer.commit_and_send()
    assert peer.errors() == ["read_only"]

    del levels["t"]
    assert await server.recheck_room("document", "d1") == {peer.connection.id: None}
    assert peer.closed == (4003, "access revoked")
    assert server.get_room("document", "d1").connections == {}


async def test_a_room_stored_with_another_kind_is_a_mismatch(server):
    # The store answers by id whatever the kind: the id is a notebook's.
    notebook = await joined(server, "notebook", "n1")
    await server.evict("notebook", "n1")
    server.store.snapshots[("document", "n1")] = server.store.snapshots[("notebook", "n1")]

    peer = Peer()
    with pytest.raises(ConnectionRefused) as refused:
        await peer.join(server, "document", "n1")
    assert refused.value.error == "kind_mismatch"
    assert peer.errors() == ["kind_mismatch"]
    assert peer.closed[0] == 4003
    assert notebook.closed[0] == 1012


async def test_an_opaque_room_is_seeded_by_its_client(server):
    a = await joined(server, "spreadsheet", "s1")
    room = server.get_room("spreadsheet", "s1")
    assert not room.kind_confirmed and protocol.read_kind(a.doc) is None

    protocol.write_meta(a.doc, "spreadsheet")
    a.doc.get_movable_list("sheets").push("sheet-1")
    await a.commit_and_send()
    assert room.kind_confirmed
    b = await joined(server, "spreadsheet", "s1")
    assert b.doc.get_movable_list("sheets").to_vec() == ["sheet-1"]


async def test_seeding_an_opaque_room_with_another_kind_is_a_mismatch(server):
    a = await joined(server, "spreadsheet", "s1")
    bystander = await joined(server, "spreadsheet", "s1")
    protocol.write_meta(a.doc, "deck")
    await a.commit_and_send()
    await asyncio.sleep(0.01)
    assert a.errors() == ["kind_mismatch"]
    assert a.closed[0] == 4003
    assert bystander.closed[0] == 1012 and bystander.frames == []
    assert server.get_room("spreadsheet", "s1") is None
    assert server.store.snapshots == {}


async def test_bytes_that_are_not_loro_are_answered_invalid(server):
    peer = await joined(server)
    peer.push(protocol.UPDATE, b"garbage")
    peer.push(protocol.PRESENCE, b"\xff\xff")
    peer.push(protocol.SYNC_REQUEST, b"\xff\xff\xfe")
    server.receive(peer.connection, b"\x2a")
    server.receive(peer.connection, "text")
    await settle()
    assert peer.errors() == ["invalid"] * 5
    assert peer.closed is None


async def test_ping_is_answered_with_pong(server):
    peer = await joined(server)
    peer.push(protocol.PING, b"abc")
    await settle()
    assert peer.take(protocol.PONG) == [b"abc"]


async def test_pong_waits_for_the_updates_received_before_it(server):
    """A PING after updates is answered once the room imported them: a client's confirmation."""
    peer = await joined(server)
    room = server.get_room("document", "d1")
    held_at_pong = []
    queue = peer.connection._queue
    put = queue.put_nowait

    def spy(frame) -> None:
        if isinstance(frame, bytes) and frame[:1] == bytes((protocol.PONG,)):
            held_at_pong.append("edited" in DocumentModel(room._doc).text())
        put(frame)

    queue.put_nowait = spy
    DocumentModel(peer.doc).append_block(paragraph("edited"))
    peer.doc.commit()
    updates, peer.local_updates = peer.local_updates, []
    for update in updates:
        peer.push(protocol.UPDATE, update)
    peer.push(protocol.PING, b"\x00\x00\x00\x01")
    await settle()
    assert held_at_pong == [True]
    assert peer.take(protocol.PONG) == [b"\x00\x00\x00\x01"]


async def test_presence_is_relayed_kept_and_removed_with_its_connection(server):
    a, b = await joined(server), await joined(server)
    store = EphemeralStore(30000)
    value = {
        "user": {"id": "u1", "name": "Ada", "color": "#f00"},
        "kind": "document",
        "selection": {"anchor": "AAA=", "focus": "AAA="},
        "focused": True,
        "at": 1,
    }
    store.set("42", value)
    encoded = store.encode("42")
    a.push(protocol.PRESENCE, encoded)
    await settle()
    assert a.frames == []
    assert b.take(protocol.PRESENCE) == [encoded]

    # A newcomer asks for everybody's presence.
    c = await joined(server)
    c.push(protocol.PRESENCE_REQUEST)
    await settle()
    seen = EphemeralStore(30000)
    for payload in c.take(protocol.PRESENCE):
        seen.apply(payload)
    assert seen.get_all_states() == {"42": value}

    # When a leaves, the others are told its state is gone.
    await asyncio.sleep(0.005)
    await server.disconnect(a.connection)
    await settle()
    for payload in c.take(protocol.PRESENCE):
        seen.apply(payload)
    assert seen.get_all_states() == {}
    assert len(b.take(protocol.PRESENCE)) == 1


async def test_in_process_edits_reach_the_connections(server):
    peer = await joined(server)
    room = await server.open_room("document", "d1")
    DocumentModel(room.doc).append_block(paragraph("from the server"))
    await peer.absorb()
    assert DocumentModel(peer.doc).text() == "\nfrom the server"
    assert room.dirty

    other = LoroDoc()
    other.import_(room.snapshot())
    DocumentModel(other).append_block(paragraph("from elsewhere"))
    from loro import ExportMode, VersionVector

    room.apply_update(other.export(ExportMode.Updates(VersionVector.decode(room.version()))))
    await peer.absorb()
    assert DocumentModel(peer.doc).text() == "\nfrom the server\nfrom elsewhere"


async def test_a_slow_connection_is_closed_and_the_others_go_on(server):
    server.max_queued_bytes = 2000
    a, b = await joined(server), await joined(server)
    gate = asyncio.Event()

    async def stuck(frame):
        await gate.wait()

    b.connection._send = stuck
    for _ in range(40):
        DocumentModel(a.doc).append_block(paragraph("x" * 100))
        await a.commit_and_send()
    assert b.connection.closed
    assert list(server.get_room("document", "d1").connections) == [a.connection.id]
    assert a.closed is None
    gate.set()
    await asyncio.sleep(0.01)
    assert b.closed == (1013, "too slow")


async def test_concurrent_opens_share_one_load(server):
    loads = 0
    load_snapshot = server.store.load_snapshot

    async def slow(kind, room_id):
        nonlocal loads
        loads += 1
        await asyncio.sleep(0.01)
        return await load_snapshot(kind, room_id)

    server.store.load_snapshot = slow
    rooms = await asyncio.gather(*(server.open_room("document", "d1") for _ in range(5)))
    assert loads == 1
    assert all(room is rooms[0] for room in rooms)


async def test_live_rooms_and_connections_are_listed(server):
    a = await joined(server, "document", "d1")
    b = await joined(server, "notebook", "n1")
    assert {room.key for room in server.live_rooms()} == {("document", "d1"), ("notebook", "n1")}
    assert {c.id for c in server.connections()} == {a.connection.id, b.connection.id}
    assert server.get_room("document", "d1").connections[a.connection.id] is a.connection
    assert server.get_room("deck", "nope") is None
