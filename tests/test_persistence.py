# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Cold loads, autosave, eviction, and the local directory store."""

import asyncio
import json

import pytest
from loro import ExportMode, LoroDoc

from loro_sync import protocol
from loro_sync.kinds.document import DocumentModel, heading, paragraph
from loro_sync.kinds.notebook import NotebookModel
from loro_sync.rooms import (
    ConnectionRefused,
    LocalDirectoryStore,
    MemoryStore,
    RoomLoadError,
    RoomServer,
)

from .helpers import Peer, settle


class CountingStore(MemoryStore):
    def __init__(self):
        super().__init__()
        self.snapshot_saves = 0
        self.canonical_saves = 0
        self.fail = False

    async def save_snapshot(self, kind, room_id, snapshot):
        if self.fail:
            raise OSError("disk full")
        self.snapshot_saves += 1
        await super().save_snapshot(kind, room_id, snapshot)

    async def save_canonical(self, kind, room_id, data):
        self.canonical_saves += 1
        await super().save_canonical(kind, room_id, data)


@pytest.fixture
async def server():
    server = RoomServer(CountingStore(), autosave_delay=0.05, autosave_max_delay=0.25, idle_timeout=0.15)
    yield server
    await server.shutdown()


async def joined(server, kind="document", room_id="d1") -> Peer:
    peer = Peer()
    await peer.join(server, kind, room_id)
    await peer.sync()
    return peer


LEXICAL = {
    "root": {
        "type": "root", "version": 1, "direction": None, "format": "", "indent": 0,
        "children": [heading("Stored", 1), paragraph("as Lexical JSON")],
    }
}

NOTEBOOK = {
    "cells": [
        {"id": "a", "cell_type": "markdown", "source": "# Title", "metadata": {}},
        {"id": "b", "cell_type": "code", "source": "1+1", "metadata": {}, "execution_count": 1,
         "outputs": [{"output_type": "execute_result", "data": {"text/plain": "2"}, "metadata": {}, "execution_count": 1}]},
    ],
    "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3"}},
    "nbformat": 4,
    "nbformat_minor": 5,
}


async def test_a_new_room_is_seeded_and_saved(server):
    room = await server.open_room("document", "d1")
    assert protocol.read_kind(room.doc) == "document"
    assert [b["type"] for b in DocumentModel(room.doc).blocks()] == ["paragraph"]
    notebook = await server.open_room("notebook", "n1")
    assert NotebookModel(notebook.doc).as_dict() == {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    assert notebook.doc.get_map("meta").get_deep_value() == {"kind": "notebook", "schema": 1}
    await asyncio.sleep(0.02)
    assert set(server.store.snapshots) == {("document", "d1"), ("notebook", "n1")}


async def test_an_opaque_room_is_not_seeded(server):
    room = await server.open_room("spreadsheet", "s1")
    assert room.doc.get_deep_value() == {} or protocol.read_kind(room.doc) is None
    assert not room.dirty
    await server.evict("spreadsheet", "s1")
    assert server.store.snapshots == {} and server.store.canonicals == {}


async def test_cold_load_from_the_canonical_format(server):
    server.store.canonicals[("document", "d1")] = LEXICAL
    server.store.canonicals[("notebook", "n1")] = NOTEBOOK
    document = await server.open_room("document", "d1")
    assert DocumentModel(document.doc).text() == "Stored\nas Lexical JSON"
    assert protocol.read_kind(document.doc) == "document"
    notebook = await server.open_room("notebook", "n1")
    assert NotebookModel(notebook.doc).as_dict() == NOTEBOOK
    # The snapshot is saved at once, so that the next load has this history.
    await asyncio.sleep(0.02)
    assert set(server.store.snapshots) == {("document", "d1"), ("notebook", "n1")}
    # What was just read is not written back.
    assert server.store.canonical_saves == 0


async def test_cold_load_prefers_the_snapshot_and_keeps_the_history(server):
    a = await joined(server)
    DocumentModel(a.doc).append_block(paragraph("kept"))
    await a.commit_and_send()
    version = a.doc.oplog_vv.encode()
    await server.evict("document", "d1")
    assert a.closed[0] == 1012 and server.get_room("document", "d1") is None
    # A stale canonical copy does not win over the snapshot.
    server.store.canonicals[("document", "d1")] = LEXICAL

    # The same client comes back: the room is the one it knew.
    await a.join(server, "document", "d1")
    a.push(protocol.SYNC_REQUEST, version)
    await settle()
    room = server.get_room("document", "d1")
    assert room.version() == version
    assert a.take(protocol.SYNC_DONE) == [version]
    assert DocumentModel(room.doc).text() == "\nkept"
    assert not room.dirty


async def test_a_snapshot_without_meta_is_refused_for_a_seeded_kind(server):
    doc = LoroDoc()
    doc.get_text("t").insert(0, "x")
    doc.commit()
    server.store.snapshots[("document", "d1")] = doc.export(ExportMode.Snapshot())
    with pytest.raises(RoomLoadError):
        await server.open_room("document", "d1")
    peer = Peer()
    with pytest.raises(ConnectionRefused):
        await peer.join(server, "document", "d1")
    assert peer.errors() == ["invalid"] and peer.closed[0] == 4003
    server.store.snapshots[("document", "d2")] = b"not a snapshot"
    with pytest.raises(RoomLoadError):
        await server.open_room("document", "d2")


async def test_autosave_is_debounced_and_only_when_dirty(server):
    a = await joined(server)
    await asyncio.sleep(0.1)
    saves = server.store.snapshot_saves
    assert saves == 1  # the seed

    # A burst of updates is one save, after the room went quiet.
    for i in range(20):
        DocumentModel(a.doc).append_block(paragraph(f"{i}"))
        await a.commit_and_send()
    room = server.get_room("document", "d1")
    assert room.dirty and server.store.snapshot_saves == saves
    await asyncio.sleep(0.12)
    assert not room.dirty and server.store.snapshot_saves == saves + 1
    stored = LoroDoc()
    stored.import_(server.store.snapshots[("document", "d1")])
    assert DocumentModel(stored).text() == DocumentModel(a.doc).text()

    # Nothing changed: nothing saved, however long it lasts.
    await asyncio.sleep(0.15)
    assert server.store.snapshot_saves == saves + 1
    assert await server.flush("document", "d1")
    assert server.store.snapshot_saves == saves + 1


async def test_a_room_that_never_goes_quiet_is_still_saved(server):
    a = await joined(server)
    await asyncio.sleep(0.1)
    saves = server.store.snapshot_saves
    for i in range(20):
        DocumentModel(a.doc).append_block(paragraph(f"{i}"))
        await a.commit_and_send()
        await asyncio.sleep(0.02)
    # 0.4 s of edits 20 ms apart, max delay 0.25 s: saved along the way.
    assert server.store.snapshot_saves > saves


async def test_the_canonical_format_is_saved_when_the_room_empties(server):
    a = await joined(server)
    await asyncio.sleep(0.1)
    canonical_saves = server.store.canonical_saves
    DocumentModel(a.doc).append_block(paragraph("final"))
    await a.commit_and_send()
    await asyncio.sleep(0.1)
    # Autosave kept to the snapshot: the canonical interval has not passed.
    assert server.store.canonical_saves == canonical_saves
    await server.disconnect(a.connection)
    await asyncio.sleep(0.02)
    assert server.store.canonical_saves == canonical_saves + 1
    stored = server.store.canonicals[("document", "d1")]
    assert [c["type"] for c in stored["root"]["children"]] == ["paragraph", "paragraph"]
    assert stored["root"]["children"][1]["children"][0]["text"] == "final"


async def test_an_empty_room_is_evicted_after_the_idle_timeout(server):
    a = await joined(server)
    always_on = await server.pin_room("notebook", "n1")
    await server.disconnect(a.connection)
    await asyncio.sleep(0.05)
    assert server.get_room("document", "d1") is not None

    # Coming back in time keeps the room.
    b = await joined(server)
    await asyncio.sleep(0.25)
    assert server.get_room("document", "d1") is not None
    await server.disconnect(b.connection)
    await asyncio.sleep(0.25)
    assert server.get_room("document", "d1") is None
    assert server.get_room("notebook", "n1") is always_on
    assert ("document", "d1") in server.store.snapshots


async def test_a_pinned_room_stays_until_it_is_unpinned(server):
    assert server.unpin_room("notebook", "n1") is False
    room = await server.pin_room("notebook", "n1")
    assert room.always_on and await server.pin_room("notebook", "n1") is room
    NotebookModel(room.doc).add_code_cell("kept")
    await asyncio.sleep(0.3)
    assert server.get_room("notebook", "n1") is room

    # Pinning a room that was about to leave keeps it.
    a = await joined(server)
    await server.disconnect(a.connection)
    document = await server.pin_room("document", "d1")
    await asyncio.sleep(0.3)
    assert server.get_room("document", "d1") is document

    # Unpinned while somebody is in: it leaves when they do.
    b = await joined(server)
    assert server.unpin_room("document", "d1") is True and not document.always_on
    await asyncio.sleep(0.3)
    assert server.get_room("document", "d1") is document
    await server.disconnect(b.connection)
    await asyncio.sleep(0.3)
    assert server.get_room("document", "d1") is None

    # Unpinned with nobody in: saved at once, gone after the idle timeout.
    assert server.unpin_room("notebook", "n1") is True
    await asyncio.sleep(0.05)
    assert ("notebook", "n1") in server.store.snapshots and server.get_room("notebook", "n1") is room
    await asyncio.sleep(0.3)
    assert server.get_room("notebook", "n1") is None
    reloaded = await server.open_room("notebook", "n1")
    assert NotebookModel(reloaded.doc).get_cell(0)["source"] == "kept"


async def test_a_failed_save_keeps_the_room_dirty_and_is_retried(server):
    a = await joined(server)
    await asyncio.sleep(0.1)
    server.store.fail = True
    DocumentModel(a.doc).append_block(paragraph("precious"))
    await a.commit_and_send()
    await asyncio.sleep(0.12)
    room = server.get_room("document", "d1")
    assert room.dirty
    with pytest.raises(OSError):
        await server.flush("document", "d1")
    with pytest.raises(OSError):
        await server.evict("document", "d1")
    assert server.get_room("document", "d1") is room and room.dirty
    server.store.fail = False
    await asyncio.sleep(0.3)
    assert not room.dirty
    stored = LoroDoc()
    stored.import_(server.store.snapshots[("document", "d1")])
    assert "precious" in DocumentModel(stored).text()


async def test_evict_without_saving_discards(server):
    a = await joined(server)
    await asyncio.sleep(0.1)
    before = server.store.snapshots[("document", "d1")]
    DocumentModel(a.doc).append_block(paragraph("discarded"))
    await a.commit_and_send()
    assert await server.evict("document", "d1", save=False, code=4003, reason="deleted")
    assert a.closed == (4003, "deleted")
    assert server.store.snapshots[("document", "d1")] == before
    assert not await server.evict("document", "d1")


async def test_local_directory_store(tmp_path):
    store = LocalDirectoryStore(tmp_path)
    assert await store.load_snapshot("document", "d1") is None
    assert await store.load_canonical("document", "d1") is None
    await store.save_snapshot("document", "d1", b"\x01\x02")
    await store.save_canonical("document", "d1", LEXICAL)
    await store.save_canonical("notebook", "n1", NOTEBOOK)
    assert (tmp_path / "document" / "d1.loro").read_bytes() == b"\x01\x02"
    assert json.loads((tmp_path / "document" / "d1.json").read_text()) == LEXICAL
    assert json.loads((tmp_path / "notebook" / "n1.ipynb").read_text()) == NOTEBOOK
    assert await store.load_snapshot("document", "d1") == b"\x01\x02"
    assert await store.load_canonical("notebook", "n1") == NOTEBOOK
    assert sorted(p.name for p in (tmp_path / "document").iterdir()) == ["d1.json", "d1.loro"]
    for bad in ("../x", "a/b", ".hidden", ""):
        with pytest.raises(ValueError):
            await store.load_snapshot("document", bad)


async def test_rooms_survive_a_server_restart_on_disk(tmp_path):
    first = RoomServer(LocalDirectoryStore(tmp_path), autosave_delay=0.05)
    a = await joined(first, "notebook", "n1")
    NotebookModel(a.doc).add_code_cell("print('hi')")
    await a.commit_and_send()
    await first.shutdown()
    assert a.closed[0] == 1001
    assert json.loads((tmp_path / "notebook" / "n1.ipynb").read_text())["cells"][0]["source"] == "print('hi')"

    second = RoomServer(LocalDirectoryStore(tmp_path))
    try:
        await a.join(second, "notebook", "n1")
        NotebookModel(a.doc).add_markdown_cell("offline")
        await a.sync()
        room = second.get_room("notebook", "n1")
        assert [c["source"] for c in NotebookModel(room.doc).cells()] == ["print('hi')", "offline"]
        # A name the store cannot keep is refused, not written somewhere else.
        peer = Peer()
        with pytest.raises(ConnectionRefused):
            await peer.join(second, "notebook", "..")
        assert peer.closed[0] == 4003
    finally:
        await second.shutdown()
