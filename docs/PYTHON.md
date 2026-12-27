# Python: the `loro-sync` package

The Python package implements the same contract as the TypeScript one: the
[protocol](PROTOCOL.md) and the [schemas](SCHEMAS.md). It has the room
server, an asyncio client of a room, a model for each kind, and an
[MCP server](MCP.md). The notebook's model is not in this package: it is
`NotebookModel` of [nbmodel](https://github.com/datalayer/nbmodel), the notebook mapping, installed with it.

```python
from loro_sync import (
    RoomServer, Room, RoomStore, LocalDirectoryStore, MemoryStore,   # the server
    RoomClient, RoomError, RoomRefused, KindMismatchError,           # the client
    DocumentModel, DeckModel, SpreadsheetModel,                      # the models
)
from nbmodel import NotebookModel                                    # the notebook's
```

## The room server

```bash
pip install loro-sync
loro-sync-ws-server --host localhost --port 3002 --store .loro-sync
```

It serves every kind at `ws://localhost:3002/<kind>/<id>`. Rooms are kept in
the store directory: `<store>/<kind>/<id>.loro` (the Loro snapshot) and, for
the kinds that have a canonical format, `<id>.json` (a document's Lexical
JSON) or `<id>.ipynb` (a notebook) beside it. Other options:
`--autosave-interval`, `--idle-timeout`, `--log-level`.

As a library:

```python
from loro_sync import LocalDirectoryStore, RoomServer
from loro_sync.rooms import serve_websockets

server = RoomServer(LocalDirectoryStore(".loro-sync"))
listener = await serve_websockets(server, "localhost", 3002)
...
listener.close()
await server.shutdown()          # closes the connections (1001), saves every room
await listener.wait_closed()
```

`RoomServer` knows no transport. `loro_sync.rooms` has three hosts for it:

| Host | |
| --- | --- |
| `serve_websockets(server, host, port)` | The `websockets` library; `websockets_handler(server)` is the handler alone |
| `starlette_endpoint(server, websocket, kind, room_id, token)` | Runs one Starlette or FastAPI WebSocket until it ends |
| `tornado_handler(server)` | A Tornado `WebSocketHandler` class, routed as `(r"/api/rooms/([^/]+)/([^/]+)", tornado_handler(server))`; Jupyter Server hosts rooms with it |

Frames leave without waiting for more bytes (TCP_NODELAY) on the three:
asyncio sets it on the connections it accepts, and the Tornado handler asks
for it.

Rooms are kept by a `RoomStore` (`load_snapshot`, `save_snapshot`,
`load_canonical`, `save_canonical`): `LocalDirectoryStore`, `MemoryStore`,
or your own.

### Who may join

```python
from loro_sync.rooms import AdmissionRequest, ConnectionRefused

async def admit(request: AdmissionRequest):      # kind, room_id, token, context
    claims = verify(request.token)
    if claims is None:
        return None                               # refused: close 4003
    if open_in_another_mode(request.kind, request.room_id):
        raise ConnectionRefused(4009, "open elsewhere")
    request.user = claims["sub"]                  # kept on the connection
    return "update" if claims["write"] else "view"

server = RoomServer(store, admit=admit, require_token=True)   # no token: close 4001
```

`request.context` is what the host passed (its socket or request handler).
Access can change while a connection is open:

| | |
| --- | --- |
| `await server.recheck(connection)` | Asks `admit` again: the new access is told to the client (`WELCOME`), a refusal closes the connection |
| `await server.recheck_room(kind, room_id)` | The same for every connection of a room |
| `await server.close_connection(connection, code, reason)` | Closes one connection: `1008` when its token expired or was revoked |
| `server.connections()`, `server.stale_connections(idle_seconds)` | The live connections; those silent for too long |

The [close codes](PROTOCOL.md#close-codes) say what a client does next.

### Rooms in memory

A room is loaded at its first connection, saved a moment after each change
and when it empties, and leaves memory `idle_timeout` seconds after its last
connection closed.

| | |
| --- | --- |
| `server.get_room(kind, room_id)` | The live room, or None |
| `await server.open_room(kind, room_id)` | The live room, loaded if it is not in memory |
| `await server.pin_room(kind, room_id)` | Loads the room and keeps it in memory while nobody is connected: for a host that works on the room itself (a kernel writing a notebook's outputs) |
| `server.unpin_room(kind, room_id)` | Lets a pinned room go: with nobody connected it is saved at once and leaves after the idle timeout. False when the room is not in memory |
| `await server.flush(kind, room_id)`, `flush_all()` | Save now |
| `await server.evict(kind, room_id)` | Close its connections (`1012`), save it, forget it |

A host edits a live room through `room.doc` (a `LoroDoc`) and
`room.commit()`: the update goes to every connection.

## The client

```python
from loro_sync import RoomClient
from nbmodel import NotebookModel

async with RoomClient("ws://localhost:3002", "notebook", "nb-1", token=token) as client:
    notebook = NotebookModel(client.doc)
    notebook.add_code_cell("print('hello')")      # committed, so sent
    client.set_presence({"cell": notebook.cell_ids()[0]})
    client.peers()                                 # the others, by peer id
    await client.flush()                           # everything is on the socket
```

`RoomClient(base_url, kind, room_id, ...)` keeps `client.doc` in step with
the room: it sends every local commit, imports what the room sends, and
after a lost connection reconnects and exchanges only what each side lacks.
Updates that arrive together are imported in one pass. An observer of the
document sees a lone update as an import with the origin `loro-sync:remote`
and a burst as one event with Loro's origin `checkout`: test for
`protocol.REMOTE_ORIGINS`, or for an event that is not local.
`connect()` (or `async with`) waits for the first sync and raises
`RoomRefused`, `KindMismatchError` or `TimeoutError`; `close()` withdraws
the presence and disconnects.

| Argument | |
| --- | --- |
| `token` | A string, sent at every connection: a refusal (`4003`) is final. Or a callable (it may be a coroutine function) that gives a token: see below |
| `headers` | Extra HTTP headers of the WebSocket handshake: a cookie and an XSRF token for a Jupyter Server, an `Authorization` |
| `doc` | The `LoroDoc` to sync, a new one by default |
| `user` | `{"id", "name", "color", "avatarUrl"?}`, for presence |
| `reconnect`, `max_backoff`, `open_timeout` | Reconnection (on by default), its longest delay, how long a connection may take |
| `ping_interval`, `ping_timeout`, `presence_interval` | 20 s, 20 s, 10 s |
| `on_error` | Called with `(code, message)` for every `ERROR` frame |

| Member | |
| --- | --- |
| `doc`, `commit(origin=None)` | The document; commit its pending edits |
| `synced`, `await wait_synced(timeout)` | Whether the current connection finished its handshake |
| `access`, `read_only` | What the server allows (`update` or `view`) |
| `last_close` | The `(code, reason)` the last connection ended with, None while none did |
| `last_error` | The last `(code, message)`: an `ERROR` frame, or `("token", ...)` |
| `seeded`, `write_meta()` | For the client that seeds a deck or a spreadsheet room |
| `transaction(origin=None)` | Edits all or nothing: see below |
| `set_presence(selection, focused=True)`, `clear_presence()`, `peers()` | Presence |
| `await flush(timeout)` | Wait until everything queued is written to the socket |

### A token that expires

```python
async def room_token() -> str:
    return (await ask_the_door())["token"]

client = RoomClient(url, "document", "d1", token=room_token)
```

The callable is asked before the first connection. Its token is kept for the
reconnections, so a restart (`1012`) or a lost network asks nothing. When
the server closes with `1008` or `4003`, it is asked again, once, and the
client reconnects at once; if that connection is refused too, the client
stops and `wait_synced()` raises `RoomRefused`. The callable raises
`RoomRefused` itself to stop the client; any other exception is retried like
a lost connection (`last_error` is `("token", message)`).

A room that is open elsewhere (`4009`) is not final: the client keeps
trying, `last_close` is `(4009, reason)`, and it syncs once the other room
empties.

### All or nothing

```python
with client.transaction("my-tool"):
    model.set_cells(None, {"A1": 1, "A2": 2})
    model.insert_rows(None, 0)
```

What the block changes is sent as one update when it ends. If the block
raises, its edits are undone before anything is sent and the exception goes
on: the document is what it was. Loro cannot drop operations once made, so
the edits and what undoes them travel together in one update, and no peer
ever holds half of the change. The block does not await.

### Presence

`set_presence(selection)` publishes `{user, kind, selection, focused, at}`;
`selection` is the kind's own JSON (see [Protocol](PROTOCOL.md#presence)).
Calls may follow each other as fast as wanted: a lone call is published at
once, and of several in the same millisecond the last one is what the others
see. The value is published again every `presence_interval` seconds.

`peers()` is the presence of the other connections, by peer id: one entry
per connection, not per person. A user with the room open in two tabs has
two entries with the same `user["id"]`, and another connection of the
client's own user is listed like any other. (In TypeScript, `peers()` groups
by user and `states()` is the per-peer view.)

## Models

Each model reads and edits one kind in a `LoroDoc`, a room's or any other.
Every edit is one commit; `with model.batch():` groups several into one.

| Model | |
| --- | --- |
| `DocumentModel(doc)` | Blocks of a Lexical document: `blocks()`, `get_block`, `insert_block`, `insert_blocks`, `append_block`, `replace_block`, `set_block_text`, `delete_block`, `move_block`, `text()`, `to_lexical()`, `load_lexical()`. `loro_sync.kinds.document` has block builders: `paragraph`, `heading`, `quote`, `code`, `jupyter_cell` |
| `nbmodel.NotebookModel(doc)` | Cells, sources, outputs, metadata, execution state: `cells()`, `get_cell`, `insert_cell`, `add_code_cell`, `add_markdown_cell`, `delete_cell`, `move_cell`, `set_cell_source`, `insert_cell_source`, `delete_cell_source`, `append_output`, `set_outputs`, `clear_outputs`, `append_stream_text`, `set_execution_count`, `set_execution_state`, `as_dict()` and `from_dict()` (nbformat), `observe(callback)` |
| `DeckModel(doc)` | Slides and components of a deck: `seed(spec)`, `repair()`, `to_dict()`, `meta`, `set_meta_field`, `slides()`, `get_slide`, `insert_slide`, `duplicate_slide`, `delete_slide`, `move_slide`, `get_slide_field`, `set_slide_field`, `delete_slide_field`, `splice_slide_text`, `components()`, `get_component`, `set_component`, `delete_component` |
| `SpreadsheetModel(doc)` | Sheets and cells of a workbook: `seed(workbook)`, `repair()`, `sheets()`, `add_sheet`, `rename_sheet`, `used_range`, `read_range`, `get_cell`, `set_cells`, `set_range`, `insert_rows`, `insert_columns`, `delete_rows`, `delete_columns`. Cells are named `B3`, ranges `A1:C10`; a string starting with `=` is a formula; `read_range(..., formulas=False)` reads results, computed on demand (the `formulas` extra) and kept until a cell they read changes |

A deck or a spreadsheet room starts empty: the client that seeds it calls
`client.write_meta()` and the model's `seed(...)`.

Python text indices are Unicode code points; JavaScript's are UTF-16 units.

## Snapshots

Full snapshots only. Shallow snapshots are never sent, stored or expected:
with them a peer's offline edits could be refused at catch-up.
