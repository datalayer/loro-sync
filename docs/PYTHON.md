# Python: the `loro-sync` package

The Python package implements the same contract: the [protocol](PROTOCOL.md)
and the [schemas](SCHEMAS.md). This page is written from that contract and
from the package's public names; check signatures against the docstrings of
`loro_sync` before relying on a detail.

## The room server

```bash
pip install loro-sync
loro-sync-ws-server --host localhost --port 3002 --store .loro-sync
```

It serves every kind at `ws://localhost:3002/<kind>/<id>`. Rooms are kept in
the store directory: `<store>/<kind>/<id>.loro` (the Loro snapshot) and, for
the kinds that have a canonical format, `<id>.json` (a document's Lexical
JSON) or `<id>.ipynb` (a notebook) beside it. Other options: `--autosave-interval`,
`--idle-timeout`, `--log-level`.

As a library:

```python
from loro_sync import LocalDirectoryStore, RoomServer
from loro_sync.rooms import serve_websockets

server = RoomServer(LocalDirectoryStore(".loro-sync"))
listener = await serve_websockets(server, "localhost", 3002)
```

`RoomServer` is transport-agnostic: `loro_sync.rooms` also has adapters for
Starlette (`starlette_endpoint`) and Tornado (`tornado_handler`), a
`MemoryStore`, and the `RoomStore` protocol to keep rooms elsewhere
(`load_snapshot`, `save_snapshot`, `load_canonical`, `save_canonical`). An
admission callback decides who joins and with which access (`update` or
`view`); `require_token=True` refuses a connection without a token (4001).

To confirm with the Python sources: the admission callback's name and
signature, and how a host rechecks access for a live connection (`recheck`).

## The client

```python
from loro_sync import RoomClient

client = RoomClient(...)        # url, kind, id, token, user: see its docstring
await client.connect()
await client.wait_synced()
client.doc                      # the LoroDoc
client.commit()
client.set_presence({"cell": "c1"}, focused=True)
client.peers()
await client.close()
```

It republishes its presence every 10 seconds, reconnects with its version
vector, and raises `RoomRefused` or `KindMismatchError` when the server
refuses it.

## Models

`loro_sync.NotebookModel` and `loro_sync.DocumentModel` read and edit the
`notebook` and `document` trees: cells, sources, outputs, metadata and
execution state on one side, Lexical JSON import and export on the other.
Python text indices are Unicode code points; JavaScript's are UTF-16 units.

## Snapshots

Full snapshots only. Shallow snapshots are never sent, stored or expected:
with them a peer's offline edits could be refused at catch-up.
