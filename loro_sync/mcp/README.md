# loro_sync.mcp

Tools for agents on the rooms of a loro-sync server, over
[MCP](https://modelcontextprotocol.io): read and edit a document, a deck, a
spreadsheet or a notebook while people have it open. Built on
`reactor_mcp_server`: one extension and one toolset per kind (`documents`,
`decks`, `spreadsheets`, `notebooks-loro`).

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
| `extension.py` | `Rooms` (the configuration the four extensions share: where rooms live, who calls, what an empty deck or spreadsheet room starts from) and `KindExtension`, the base of the four: the frame of a tool call, the seed of an empty room |
| `documents.py`, `decks.py`, `spreadsheets.py`, `notebooks.py` | the tools of each kind |
| `__main__.py` | the `loro-sync-mcp-server` command |
