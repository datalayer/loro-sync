# Changelog

## 2.5.1

- A kind's page (MCP Apps, specification 2026-01-26): a `KindExtension` that
  names `view`, the package shipping its drawing (`<package>/view/view.js`,
  `view.css`), serves `ui://<plugin>/view.html` and offers `<kind>_show`
  (`show_spec`, answered with `shown`: a sentence, and the data the page
  draws). `loro_sync.mcp.pages` writes the document: the kind's script, the
  lines that speak with the host, and a `Content-Security-Policy` that lets
  nothing be fetched and no other script run. The host loads the
  foundation's `mcp-apps` extension; `loro-sync-mcp-server` does.
- `notebook_set_cell_source` and `notebook_edit_cell_source` are writes, not
  destructive: only `notebook_delete_cell` removes something.

## 2.5.0

- The kind `board`: its rooms are joined and relayed (`KINDS`, `KIND_BOARD`,
  an opaque handler), and a person's selection in one is the card they have
  open (`BoardSelection`).
- The MCP toolset of a kind ships with the package that owns the kind.
  `KindExtension` takes everything about a kind from its subclass: `kind`,
  `toolset`, `plugin`, `version` and `model`. The `documents`, `decks` and
  `spreadsheets` toolsets leave this package for `datalayer_docs`,
  `datalayer_decks` and `datalayer_cells` (entry points `datalayer-docs`,
  `datalayer-decks`, `datalayer-cells`; the tools keep their names); the
  entry points `loro-sync-documents`, `loro-sync-decks` and
  `loro-sync-spreadsheets`, `loro_sync.mcp.extensions` and `TOOLSETS` are
  gone. `notebooks` stays here.
- `Rooms.catalogue`: the items of a kind a caller may open. With one, every
  kind has its `<kind>_list` tool (`KindExtension.shared()`, which also gives
  `<kind>_get_presence`).
- `use_rooms`: a host that builds its `Rooms` itself says them before its
  extensions load. `kind_extensions(rooms)` answers every kind's toolset
  installed, and is what `loro-sync-mcp-server` serves.

## 2.4.0

- `room.pending` and the `pending` event: true from a local edit until the
  server confirmed it holds every local edit made so far, what an editor
  shows as unsaved. The confirmation is a `PING` carrying a number after the
  edits sent (one in flight at a time), answered by the server's `PONG`
  carrying it back. Never true on a read-only connection.
- The servers (Python and Node) answer a `PING` once the updates received
  before it on the connection are imported, without breaking up a burst: the
  `PONG` says the room holds them. A server before 2.4.0 answers as soon as
  it received them.

## 2.3.0

- A document holding blocks the editor has no node for no longer opens as a
  blank, editable page that drops every edit: the binding stops before
  changing anything, the editor turns read-only, nothing is sent to the room,
  and `onError` (on `LoroCollaborationPlugin` and `bindEditor`) receives an
  `UnreadableDocumentError` naming the types ("This document holds blocks this
  editor cannot read: excalidraw."). Only the nodes an update creates are
  checked.
- Typing into an empty room works: the first paragraph is created in the room
  with its root, and reaches the other peers.

## 2.2.2

- `loro` 1.21.3 or later (and `loro-crdt` 1.21.3 or later): the cost of
  importing concurrent edits, which grew with the history from 1.13 to 1.19,
  is fixed upstream (loro-py#40). The cap below 1.13 is gone.

## 2.2.1

- The room server (Python) sends one frame per burst. When several peers
  write in the same turn of the event loop, their updates are imported in one
  pass, exported once as one update, and that one frame goes to every synced
  connection, its authors included (importing what a peer already holds
  changes nothing). With 100 clients a round was 100 frames per client; it is
  one. One peer's updates are still relayed as received. The Node relay
  (`@datalayer/loro-sync/server`) still relays each update.
- `loro` is required below 1.13. From 1.13 to 1.19 importing concurrent edits
  costs time that grows with the history of the document
  ([loro-py#40](https://github.com/loro-dev/loro-py/issues/40)); the bound is
  lifted when a release carries the fix.

## 2.2.0

- The notebook MCP toolset is renamed from `notebooks-loro` to `notebooks`,
  the name of the Jupyter MCP server's default toolset, which opens shared
  notebooks in Loro. A host that loads both still offers one toolset. The
  old name is gone: `only=notebooks-loro` names nothing. The entry point
  `loro-sync-notebooks` and the tools `notebook_*` keep their names.

## 2.1.0

Many peers editing one room at once: the time for all to agree and the bytes
on the wire now grow with the number of edits, not faster. With 50 clients
typing in one notebook cell the room converged 14 times faster and an update
is 96 bytes instead of 315; 100 clients converge in seconds where they timed
out. The frames of the protocol are unchanged.

- Server and client (Python and TypeScript) import the updates that arrive
  in one turn of the event loop in one pass (`import_batch`, `importBatch`),
  not one by one. `RoomServer.receive` queues an update; `room.doc` holds
  everything received whenever it is read.
- The server joins the heads of a busy room: with more than `join_heads`
  (8) concurrent heads it writes `meta.join`, a counter, with the commit
  origin `sync-join`. New in the schema: `meta` may hold `join`.
  `RoomServer(join_heads=0)` and the relay's `joinHeads: 0` never join.
- Observers: a burst imported in one pass is one event that Loro reports as
  a checkout (origin `checkout`), not one import per update with the origin
  `loro-sync:remote`. `protocol.REMOTE_ORIGINS` has both, and
  `protocol.BATCH_ORIGIN`, `JOIN_ORIGIN`, `META_JOIN`, `frontier_heads` are
  new. TypeScript: `META_JOIN` and `JOIN_ORIGIN` in the core's kinds.
- The Node relay sends what is committed on a room's `doc` in process to
  its connections, as the Python server does. `RelayRoom.import` is gone:
  `receiveUpdate` takes its place.

## 2.0.0

The notebook mapping leaves this package: it is
[nbmodel](https://github.com/datalayer/nbmodel) (`nbmodel` on PyPI,
`@datalayer/nbmodel` on npm), which loro-sync now depends on. loro-sync
keeps what knows about rooms. Breaking.

- New dependency: `nbmodel>=2.0.0` (Python) and `@datalayer/nbmodel`
  `^2.0.0` (npm). nbmodel does not depend on loro-sync.
- Removed, now imported from nbmodel: Python `NotebookModel`, `new_cell`,
  `empty_notebook`, `new_cell_id`, `NotebookChange` and the schema's names
  (`from nbmodel import ...`; `loro_sync.NotebookModel` and the model in
  `loro_sync.kinds.notebook` are gone). TypeScript: the entry
  `@datalayer/loro-sync/notebook` (now `@datalayer/nbmodel`), and from
  `@datalayer/loro-sync/jupyter` `LoroNotebook`, its cells, `LoroAwareness`,
  `CellPresence`, `loroBinding`, `loroCursors`, `loroCollaboration` (now
  `@datalayer/nbmodel/jupyter`). `NOTEBOOK_TREE` and `NOTEBOOK_STATE` are no
  longer exported from the root.
- Kept: the `notebook` kind and its room handler
  (`loro_sync.kinds.notebook.NotebookHandler`), the Node relay's notebook
  seed, and `@datalayer/loro-sync/jupyter` with `LoroNotebookProvider`,
  `jupyterServerRoom`, `doorRoom`, `roomOfDoor` and their types.
- The notebook MCP toolset is renamed from `notebooks-sync` to
  `notebooks-loro`: it edits the notebook in its Loro room. It is one
  toolset: a host that also loads the Jupyter MCP server on Loro gets that
  server's tools, the ones that run cells included, under the same name. The
  old name is gone. The entry point `loro-sync-notebooks` and the tools `notebook_*`
  keep their names.
- The optional peer dependencies on CodeMirror, `@jupyter/ydoc`,
  `@jupyterlab/nbformat` and Lumino are nbmodel's.
