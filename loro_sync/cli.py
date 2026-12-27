# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""`loro-sync-ws-server`: a room server for every kind, kept in a local directory."""

import asyncio
import logging
import signal

import click

from .constants import DEFAULT_STORE_PATH, DEFAULT_WEBSOCKET_HOST, DEFAULT_WEBSOCKET_PORT
from .rooms import LocalDirectoryStore, RoomServer, serve_websockets


async def run(host: str, port: int, store: str, autosave_interval: float, idle_timeout: float) -> None:
    server = RoomServer(
        LocalDirectoryStore(store),
        autosave_delay=min(2.0, autosave_interval),
        autosave_max_delay=autosave_interval,
        idle_timeout=idle_timeout,
    )
    listener = await serve_websockets(server, host, port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(getattr(signal, name), stop.set)
        except (NotImplementedError, AttributeError):
            pass
    try:
        await stop.wait()
    finally:
        listener.close()
        await server.shutdown()
        await listener.wait_closed()


@click.command()
@click.option("--port", "-p", default=DEFAULT_WEBSOCKET_PORT, show_default=True, help="Port to listen on.")
@click.option("--host", "-h", default=DEFAULT_WEBSOCKET_HOST, show_default=True, help="Host to bind to.")
@click.option(
    "--store", "-s", default=DEFAULT_STORE_PATH, show_default=True,
    help="Directory the rooms are kept in: <store>/<kind>/<id>.loro and the canonical file beside it.",
)
@click.option(
    "--autosave-interval", "-a", default=30.0, show_default=True,
    help="Seconds a room that keeps changing may go unsaved. A room that goes quiet is saved after 2 seconds.",
)
@click.option("--idle-timeout", default=60.0, show_default=True, help="Seconds an empty room stays in memory.")
@click.option(
    "--log-level", "-l", default="INFO", show_default=True,
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"], case_sensitive=False),
)
def main(port: int, host: str, store: str, autosave_interval: float, idle_timeout: float, log_level: str) -> None:
    """Serve Loro rooms of every kind (document, deck, spreadsheet, notebook)
    at ws://HOST:PORT/<kind>/<id>."""
    level = getattr(logging, log_level.upper())
    logging.basicConfig(level=level, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    # The websockets library announces every connection at INFO.
    if level > logging.DEBUG:
        logging.getLogger("websockets").setLevel(logging.WARNING)
    click.echo(f"Loro Sync room server on ws://{host}:{port}/<kind>/<id>, rooms kept in {store}")
    try:
        asyncio.run(run(host, port, store, autosave_interval, idle_timeout))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
