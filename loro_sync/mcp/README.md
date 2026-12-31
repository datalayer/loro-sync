# loro_sync.mcp

Tools for agents on the rooms of a loro-sync server, over
[MCP](https://modelcontextprotocol.io): read and edit a document, a deck, a
spreadsheet or a notebook while people have it open. Built on
`reactor_mcp_server`: one extension and one toolset per kind. This package
holds the frame they are written in and the notebooks' toolset; `documents`,
`decks`, `spreadsheets` and `boards` ship with the package that owns the kind
(`datalayer_docs`, `datalayer_decks`, `datalayer_cells`, `datalayer_boards`).

```bash
pip install "loro-sync[mcp,formulas]"
loro-sync-mcp-server --websocket-url ws://localhost:3002   # http://localhost:3001/mcp
```

The tools, the options, the door and how another host configures the rooms
are in [docs/MCP.md](../../docs/MCP.md).

An agent may be first in a deck or a spreadsheet: a call that finds the room
empty seeds it as the editor would, with what `Rooms.seed` answers (the
content saved for the item, or a blank one with `blank_seed`). A spreadsheet
read returns each formula with its result, computed on demand by
`loro_sync/kinds/spreadsheet_formulas.py` (the `formulas` extra) and kept
until a cell it reads changes.

| Module | |
| --- | --- |
| `locator.py` | `RoomLocator`: where a room lives for a caller. `DirectLocator` (one URL), `DoorLocator` (a door answers the endpoint and the token) |
| `sessions.py` | `RoomSessions`: one `RoomClient` per room and caller, kept while used, closed when idle |
| `extension.py` | `Rooms` (the configuration the extensions share: where rooms live, who calls, what an empty deck or spreadsheet room starts from, which items a caller may open) and `KindExtension`, the base of every kind's toolset: the frame of a tool call, the seed of an empty room, the tools every kind has |
| `pages.py` | the page of a kind, for a host of MCP Apps: the document around a kind's drawing, its policy, and the lines that speak with the host |
| `notebooks.py` | the notebooks' tools |
| `__main__.py` | the `loro-sync-mcp-server` command |
