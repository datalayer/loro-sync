# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""`loro-sync-mcp-server`: the toolsets of the kinds installed (notebooks, and
those of `datalayer_docs`, `datalayer_decks`, `datalayer_cells` and
`datalayer_boards` when they are), over streamable HTTP or stdio.

    loro-sync-mcp-server --websocket-url ws://localhost:3002

A client picks toolsets in the URL, as on any `reactor_mcp_server`:
``/mcp`` serves them all, ``/mcp?only=documents`` the documents' tools only,
``/mcp?without=spreadsheets`` all but the spreadsheets'. `--toolsets` says
what a URL naming none gets; over stdio it is the selection.
"""

from __future__ import annotations

import argparse
import logging
import os
from typing import List, Optional

from ..constants import DEFAULT_MCP_HOST, DEFAULT_MCP_PORT
from . import kind_extensions
from .extension import (
    AGENT_NAME_ENV,
    DEFAULT_WEBSOCKET_URL,
    DOOR_URL_ENV,
    IDLE_TIMEOUT_ENV,
    TOKEN_ENV,
    WEBSOCKET_URL_ENV,
    Rooms,
    blank_seed,
)
from .locator import DirectLocator, DoorLocator, RoomLocator


def parser() -> argparse.ArgumentParser:
    parsed = argparse.ArgumentParser(
        prog="loro-sync-mcp-server",
        description="Serve tools on loro-sync rooms over MCP: the toolset of each kind installed.",
    )
    parsed.add_argument("--transport", choices=("streamable-http", "stdio"), default="streamable-http")
    parsed.add_argument("--host", default=DEFAULT_MCP_HOST)
    parsed.add_argument("--port", type=int, default=DEFAULT_MCP_PORT)
    parsed.add_argument("--path", default="/mcp")
    parsed.add_argument(
        "--websocket-url",
        default=os.environ.get(WEBSOCKET_URL_ENV, ""),
        help=f"Where the rooms are served (a loro-sync-ws-server); {DEFAULT_WEBSOCKET_URL} by default.",
    )
    parsed.add_argument(
        "--token",
        default=os.environ.get(TOKEN_ENV, ""),
        help=f"The token sent to the room server for every caller (or {TOKEN_ENV}).",
    )
    parsed.add_argument(
        "--door-url",
        default=os.environ.get(DOOR_URL_ENV, ""),
        help="Rooms are behind a door: its URL with {kind} and {id}, asked with the caller's bearer token; "
        "it answers where the rooms are and the room's token.",
    )
    parsed.add_argument(
        "--agent-name",
        default=os.environ.get(AGENT_NAME_ENV, "Agent"),
        help="The name people see in the room for a caller that brings none.",
    )
    parsed.add_argument(
        "--idle-timeout",
        type=float,
        default=float(os.environ.get(IDLE_TIMEOUT_ENV) or 300.0),
        help="Seconds a room stays open after its last tool call.",
    )
    parsed.add_argument(
        "--toolsets",
        default="",
        help="What a client naming no toolset gets, in the URL's spelling: 'only=documents,decks', "
        "'without=spreadsheets'. Over stdio, the selection.",
    )
    parsed.add_argument(
        "--cors-origin",
        action="append",
        default=None,
        help="An origin browsers may call from; repeatable. Any origin by default; 'none' for no CORS.",
    )
    parsed.add_argument("--log-level", default="info")
    return parsed


def rooms_of(arguments: argparse.Namespace) -> Rooms:
    """The rooms the command line names."""
    locator: RoomLocator
    if arguments.door_url:
        if arguments.token:
            raise SystemExit("--token is for --websocket-url: a door answers the room's token itself")
        if arguments.websocket_url:
            raise SystemExit("--websocket-url is for rooms without a door: a door answers where its rooms are")
        locator = DoorLocator(arguments.door_url)
    else:
        locator = DirectLocator(arguments.websocket_url or DEFAULT_WEBSOCKET_URL, arguments.token or None)
    return Rooms(
        locator=locator,
        # Rooms at one URL keep their content themselves: an empty one starts
        # blank. What is behind a door may be saved elsewhere: left to its editor.
        seed=None if arguments.door_url else blank_seed,
        agent_name=arguments.agent_name,
        idle_timeout=arguments.idle_timeout,
    )


def main(argv: Optional[List[str]] = None) -> None:
    from reactor_mcp_server import build_host, parse_selection
    from reactor_mcp_server.app import create_mcp_app
    from reactor_mcp_server.extensions import apps

    arguments = parser().parse_args(argv)
    # Logs go to stderr: over stdio, stdout is the protocol.
    logging.basicConfig(level=arguments.log_level.upper())
    try:
        rooms = rooms_of(arguments)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    # The kinds' toolsets, and the foundation's extension that serves the
    # page of a kind that has one (MCP Apps).
    host = build_host([*kind_extensions(rooms), apps.extension()], name="loro-sync-mcp-server")
    selection = parse_selection(arguments.toolsets) if arguments.toolsets else None

    if arguments.transport == "stdio":
        built = host.build(selection)
        if built.unknown:
            logging.getLogger(__name__).warning("Unknown toolsets: %s", ", ".join(sorted(built.unknown)))
        try:
            built.server.run(transport="stdio")
        finally:
            host.stop()
        return

    origins = arguments.cors_origin or ["*"]
    app = create_mcp_app(
        host,
        path=arguments.path,
        default_selection=selection,
        cors=None if origins == ["none"] else {"allow_origins": origins},
    )

    import uvicorn

    try:
        uvicorn.run(app, host=arguments.host, port=arguments.port, log_level=arguments.log_level)
    finally:
        host.stop()


if __name__ == "__main__":
    main()
