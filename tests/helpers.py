# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""A socket that is not one: what a host gives a RoomServer, kept in lists."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Sequence, Tuple

from loro import ExportMode, LoroDoc, VersionVector

from loro_sync import protocol
from loro_sync.rooms import Connection, RoomServer


async def settle(rounds: int = 5) -> None:
    """Let queued frames reach their sockets."""
    for _ in range(rounds):
        await asyncio.sleep(0)


class Peer:
    """A client driven by hand: frames it received, a LoroDoc of its own."""

    def __init__(self) -> None:
        self.doc = LoroDoc()
        self.frames: List[bytes] = []
        self.closed: Optional[Tuple[int, str]] = None
        self.connection: Optional[Connection] = None
        self.server: Optional[RoomServer] = None
        self.local_updates: List[bytes] = []
        self._subscription = self.doc.subscribe_local_update(self._collect)

    def _collect(self, update: bytes) -> bool:
        self.local_updates.append(bytes(update))
        return True

    async def send(self, frame: bytes) -> None:
        self.frames.append(frame)

    async def close(self, code: int, reason: str) -> None:
        self.closed = (code, reason)

    async def join(self, server: RoomServer, kind: str, room_id: str, token: Optional[str] = None) -> Connection:
        self.server = server
        self.connection = await server.connect(kind, room_id, token, self.send, self.close)
        # The first frame of an admitted connection.
        await settle()
        (self.welcome,) = [protocol.decode_welcome(p) for p in self.take(protocol.WELCOME)]
        return self.connection

    def push(self, message_type: int, payload: bytes = b"") -> None:
        self.server.receive(self.connection, protocol.encode(message_type, payload))

    def take(self, message_type: int) -> List[bytes]:
        """The payloads received of one type, removed from the list."""
        taken = [f[1:] for f in self.frames if f[0] == message_type]
        self.frames = [f for f in self.frames if f[0] != message_type]
        return taken

    def errors(self) -> List[str]:
        return [protocol.decode_error(p)[0] for p in self.take(protocol.ERROR)]

    async def sync(self) -> None:
        """The handshake: request, import what comes, send what the server lacks."""
        self.doc.commit()
        version = self.doc.oplog_vv.encode()
        self.push(protocol.SYNC_REQUEST, b"" if protocol.is_empty_version(version) else version)
        await settle()
        await self.absorb()
        (done,) = self.take(protocol.SYNC_DONE)
        server_version = VersionVector.decode(done)
        if not server_version.includes_vv(self.doc.oplog_vv):
            self.push(protocol.UPDATE, self.doc.export(ExportMode.Updates(server_version)))
            await settle()
        self.local_updates = []

    async def absorb(self) -> int:
        """Import the snapshots and updates received so far."""
        await settle()
        payloads = [f[1:] for f in self.frames if f[0] in (protocol.SYNC_SNAPSHOT, protocol.UPDATE)]
        self.frames = [f for f in self.frames if f[0] not in (protocol.SYNC_SNAPSHOT, protocol.UPDATE)]
        for payload in payloads:
            self.doc.import_(payload)
        return len(payloads)

    async def commit_and_send(self) -> bytes:
        """Commit the local edits and send each local update; returns the last."""
        self.doc.commit()
        updates, self.local_updates = self.local_updates, []
        for update in updates:
            self.push(protocol.UPDATE, update)
        await settle()
        return updates[-1]


def mcp_extensions(rooms):
    """The toolsets the MCP tests serve: the notebooks' own, and a documents
    toolset written the way a package that owns a kind writes one."""
    from loro_sync import DocumentModel
    from loro_sync.kinds.document import node_text, paragraph
    from loro_sync.mcp import KindExtension, NotebooksExtension, page

    class Documents(KindExtension):
        kind = "document"
        toolset = "documents"
        plugin = "test-documents"
        version = "1.0.0"
        model = DocumentModel
        where = "the block they are in"
        description = "Read a document and add paragraphs to it."

        def tools(self) -> Sequence[Any]:
            async def read(room_id: str, offset: int = 0, limit: int = 50) -> Dict[str, Any]:
                """Read a document's blocks. Returns `total_blocks` and the `blocks` of the page."""
                async with self.read(room_id) as session:
                    blocks = session.model.blocks()
                    return {
                        "total_blocks": len(blocks),
                        "blocks": [
                            {"index": at, "type": blocks[at].get("type"), "text": node_text(blocks[at])}
                            for at in page(len(blocks), offset, limit)
                        ],
                    }

            async def insert_paragraph(room_id: str, text: str) -> Dict[str, Any]:
                """Append a paragraph. Returns its `index`."""
                async with self.write(room_id) as session:
                    return {"index": session.model.insert_blocks(None, [paragraph(text)])}

            return [
                self.spec("read", read, "Read Document", read_only=True),
                self.spec("insert_paragraph", insert_paragraph, "Insert Paragraph"),
                *self.shared(),
            ]

    return [Documents(rooms), NotebooksExtension(rooms)]
