# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Many peers editing one room at once: what the room puts on the wire and
what importing it costs stay in step with the number of edits."""

import asyncio

from loro import ExportMode, LoroDoc

from loro_sync import RoomClient, protocol
from loro_sync.rooms import MemoryStore, RoomServer, serve_websockets

from .helpers import Peer, settle

PEERS = 24
ROUNDS = 4


async def _room(server: RoomServer, peers: int) -> list:
    joined = []
    for _ in range(peers):
        peer = Peer()
        await peer.join(server, "document", "d1")
        await peer.sync()
        joined.append(peer)
    return joined


async def _round(peers: list, number: int) -> list:
    """Every peer types one character at once; returns the frames each sent."""
    for index, peer in enumerate(peers):
        peer.doc.get_text("stress").insert(0, chr(97 + (index + number) % 26))
        peer.doc.commit()
    sent = []
    for peer in peers:
        updates, peer.local_updates = peer.local_updates, []
        sent.append([protocol.encode(protocol.UPDATE, update) for update in updates])
        for update in updates:
            peer.push(protocol.UPDATE, update)
    await settle()
    return sent


async def test_concurrent_edits_reach_every_peer_once_and_stay_small():
    server = RoomServer(MemoryStore(), autosave_delay=60, idle_timeout=60)
    try:
        peers = await _room(server, PEERS)
        room = server.get_room("document", "d1")
        sizes = []
        for number in range(ROUNDS):
            sent = await _round(peers, number)
            own = {id(peer): {frame for frame in frames} for peer, frames in zip(peers, sent)}
            edits = [frame for frames in sent for frame in frames]
            assert len(edits) == PEERS
            sizes.append(sum(len(frame) for frame in edits) / len(edits))
            for peer in peers:
                received = [frame for frame in peer.frames if frame[0] == protocol.UPDATE]
                # No echo, and every other peer's edit exactly once, as it was sent.
                assert not own[id(peer)] & set(received)
                theirs = [frame for frame in received if frame in set(edits)]
                assert sorted(theirs) == sorted(set(edits) - own[id(peer)])
                # Besides the edits, only the server's joins: a few per round.
                assert len(received) - len(theirs) <= 2
                await peer.absorb()
                assert peer.doc.oplog_vv == room.doc.oplog_vv
        # An update names the heads its author knew. Without the server's join
        # that is one per peer after the first round: here some 60 bytes more.
        assert sizes[-1] <= sizes[0] + 2 * server.join_heads + 16, sizes
        assert protocol.frontier_heads(room.doc.oplog_frontiers) <= server.join_heads
        text = room.doc.get_text("stress").to_string()
        assert len(text) == PEERS * ROUNDS

        # A late joiner still gets everything.
        late = Peer()
        await late.join(server, "document", "d1")
        await late.sync()
        assert late.doc.get_text("stress").to_string() == text
        assert all(peer.doc.get_text("stress").to_string() == text for peer in peers)
    finally:
        await server.shutdown()


async def test_a_room_with_few_heads_is_not_joined():
    server = RoomServer(MemoryStore(), autosave_delay=60, idle_timeout=60)
    try:
        peers = await _room(server, 3)
        for number in range(ROUNDS):
            await _round(peers, number)
            for peer in peers:
                await peer.absorb()
        room = server.get_room("document", "d1")
        assert room.doc.get_map(protocol.META_MAP).get(protocol.META_JOIN) is None
    finally:
        await server.shutdown()


async def test_updates_received_in_one_turn_are_imported_in_one_pass():
    server = RoomServer(MemoryStore(), autosave_delay=60, idle_timeout=60)
    try:
        peers = await _room(server, PEERS)
        room = server.get_room("document", "d1")
        imports = []
        subscription = room._doc.subscribe_root(lambda event: imports.append(event.origin))
        for peer in peers:
            peer.doc.get_text("stress").insert(0, "x")
            peer.doc.commit()
            peer.push(protocol.UPDATE, peer.local_updates.pop())
        # Queued: nothing is imported one by one.
        assert imports == []
        # Whoever reads the document finds everything that was received.
        assert len(room.doc.get_text("stress").to_string()) == PEERS
        # One pass for the updates, one event for the join.
        assert imports == [protocol.BATCH_ORIGIN, protocol.JOIN_ORIGIN]
        subscription.unsubscribe()
        await settle()
        for peer in peers:
            await peer.absorb()
            assert peer.doc.oplog_vv == room.doc.oplog_vv
    finally:
        await server.shutdown()


async def test_a_bad_update_in_a_burst_is_refused_alone():
    server = RoomServer(MemoryStore(), autosave_delay=60, idle_timeout=60)
    try:
        a, b, c = await _room(server, 3)
        a.doc.get_text("stress").insert(0, "a")
        a.doc.commit()
        a.push(protocol.UPDATE, a.local_updates.pop())
        b.push(protocol.UPDATE, b"not loro")
        c.doc.get_text("stress").insert(0, "c")
        c.doc.commit()
        c.push(protocol.UPDATE, c.local_updates.pop())
        await settle()
        assert b.errors() == [protocol.ERROR_INVALID]
        assert a.errors() == [] and c.errors() == []
        room = server.get_room("document", "d1")
        assert sorted(room.doc.get_text("stress").to_string()) == ["a", "c"]
        await b.absorb()
        assert sorted(b.doc.get_text("stress").to_string()) == ["a", "c"]
    finally:
        await server.shutdown()


async def test_a_client_imports_a_burst_in_one_pass():
    server = RoomServer(MemoryStore(), autosave_delay=60, idle_timeout=60)
    listener = await serve_websockets(server, "localhost", 0)
    url = f"ws://localhost:{listener.sockets[0].getsockname()[1]}"
    try:
        async with RoomClient(url, "document", "d1", open_timeout=3.0) as client:
            source = LoroDoc()
            source.import_(client.doc.export(ExportMode.Snapshot()))
            updates = []
            subscription = source.subscribe_local_update(lambda update: (updates.append(update), True)[1])
            for index in range(PEERS):
                source.get_text("stress").insert(index, "x")
                source.commit()
            events = []
            watching = client.doc.subscribe_root(lambda event: events.append(event.origin))
            for update in updates:
                client._receive(protocol.encode(protocol.UPDATE, update))
            assert events == []
            await asyncio.sleep(0)
            assert events == [protocol.BATCH_ORIGIN]
            assert client.doc.get_text("stress").to_string() == "x" * PEERS
            # A lone update keeps the origin of what the room sends.
            source.get_text("stress").insert(0, "y")
            source.commit()
            client._receive(protocol.encode(protocol.UPDATE, updates[-1]))
            await asyncio.sleep(0)
            assert events == [protocol.BATCH_ORIGIN, protocol.REMOTE_ORIGIN]
            subscription.unsubscribe()
            watching.unsubscribe()
    finally:
        listener.close()
        await server.shutdown()
        await listener.wait_closed()

