# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Hosts for a `RoomServer`: the `websockets` library, Starlette and Tornado.

All are thin: they find the room in the URL, hand the socket's send and close
to the server, and feed it the frames.

Frames are small and each one matters, so they leave without waiting for
more bytes (TCP_NODELAY). asyncio sets it on every TCP connection it accepts,
which covers `websockets` and Starlette under uvicorn (uvloop does the same);
Tornado does not, so its handler asks for it.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..protocol import CLOSE_UNKNOWN_KIND, ProtocolError, parse_room_path
from .server import ConnectionRefused, RoomServer

logger = logging.getLogger(__name__)

# A snapshot is one frame: allow large ones.
MAX_FRAME_SIZE = 256 * 1024 * 1024


def websockets_handler(server: RoomServer):
    """A connection handler for `websockets.asyncio.server.serve`."""
    from websockets.exceptions import ConnectionClosed

    async def handler(websocket: Any) -> None:
        async def send(frame: bytes) -> None:
            await websocket.send(frame)

        async def close(code: int, reason: str) -> None:
            await websocket.close(code, reason)

        try:
            kind, room_id, token = parse_room_path(websocket.request.path)
        except ProtocolError as error:
            await websocket.close(CLOSE_UNKNOWN_KIND, str(error))
            return
        try:
            connection = await server.connect(kind, room_id, token, send, close, context=websocket)
        except ConnectionRefused:
            return
        try:
            async for frame in websocket:
                server.receive(connection, frame)
        except ConnectionClosed:
            pass
        finally:
            await server.disconnect(connection)

    return handler


async def serve_websockets(server: RoomServer, host: str = "localhost", port: int = 3002, **options: Any):
    """Serve rooms at ``ws://<host>:<port>/<kind>/<id>`` with the `websockets`
    library. Returns its server object (``close()``, ``wait_closed()``).

    Per-message compression is off: Loro bytes are already compact, and
    deflating every frame costs more than it saves.
    """
    from websockets.asyncio.server import serve

    options.setdefault("compression", None)
    options.setdefault("max_size", MAX_FRAME_SIZE)
    return await serve(websockets_handler(server), host, port, **options)


async def starlette_endpoint(
    server: RoomServer,
    websocket: Any,
    kind: str,
    room_id: str,
    token: Optional[str] = None,
    *,
    context: Any = None,
) -> None:
    """Run one Starlette (or FastAPI) WebSocket in a room until it ends.

    The socket is accepted here: an application close code can only be sent
    on an accepted socket.
    """
    await websocket.accept()

    async def send(frame: bytes) -> None:
        await websocket.send_bytes(frame)

    async def close(code: int, reason: str) -> None:
        await websocket.close(code=code, reason=reason)

    try:
        connection = await server.connect(
            kind, room_id, token, send, close, context=context if context is not None else websocket
        )
    except ConnectionRefused:
        return
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            frame = message.get("bytes")
            server.receive(connection, frame if frame is not None else message.get("text"))
    finally:
        await server.disconnect(connection)


def tornado_handler(server: RoomServer):
    """A Tornado `WebSocketHandler` class serving rooms (Jupyter Server hosts
    notebook rooms with it).

    Route it with the kind and the room id as the two groups of the pattern:

        (r"/api/rooms/([^/]+)/([^/]+)", tornado_handler(server))

    With a pattern that has no groups, they are the last two segments of the
    request path. The token is the `token` query argument. Subclass the
    returned class to add what the host needs (`check_origin`, `prepare`,
    authentication); the request handler is the admission callback's
    `request.context`.

    Tornado refuses messages over the application's
    `websocket_max_message_size` (10 MiB by default): raise it for rooms whose
    snapshot is larger.
    """
    import asyncio
    from urllib.parse import unquote

    from tornado.websocket import WebSocketHandler

    class RoomWebSocketHandler(WebSocketHandler):
        room_server = server
        room_connection = None

        async def open(self, *args: str, **kwargs: str) -> None:
            # Tornado leaves Nagle's algorithm on: small frames would wait
            # for the peer's delayed acknowledgement (some 40 ms each).
            self.set_nodelay(True)
            if len(args) >= 2:
                kind, room_id = unquote(args[-2]), unquote(args[-1])
            elif "kind" in kwargs and "room_id" in kwargs:
                kind, room_id = unquote(kwargs["kind"]), unquote(kwargs["room_id"])
            else:
                try:
                    kind, room_id, _ = parse_room_path(self.request.path)
                except ProtocolError as error:
                    self.close(CLOSE_UNKNOWN_KIND, str(error))
                    return
            token = self.get_query_argument("token", None) or None

            async def send(frame: bytes) -> None:
                await self.write_message(frame, binary=True)

            async def close(code: int, reason: str) -> None:
                self.close(code, reason)

            try:
                self.room_connection = await self.room_server.connect(
                    kind, room_id, token, send, close, context=self
                )
            except ConnectionRefused:
                return
            if self.ws_connection is None:
                # The socket ended while the room was loading.
                self.on_close()

        def on_message(self, message: Any) -> None:
            connection = self.room_connection
            if connection is not None:
                self.room_server.receive(connection, message)

        def on_close(self) -> None:
            connection, self.room_connection = self.room_connection, None
            if connection is not None:
                asyncio.ensure_future(self.room_server.disconnect(connection))

    return RoomWebSocketHandler
