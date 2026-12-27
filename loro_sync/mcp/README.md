# loro_sync.mcp

Tools for agents on the rooms of a loro-sync server, over
[MCP](https://modelcontextprotocol.io): read and edit a document, a deck, a
spreadsheet or a notebook while people have it open. Built on
`reactor_mcp_server`: one extension and one toolset per kind (`documents`,
`decks`, `spreadsheets`, `notebooks-sync`).

```bash
pip install "loro-sync[mcp]"
loro-sync-mcp-server --websocket-url ws://localhost:3002   # http://localhost:3001/mcp
```

The tools, the options, the door and how another host configures the rooms
are in [docs/MCP.md](../../docs/MCP.md).

| Module | |
| --- | --- |
| `locator.py` | `RoomLocator`: where a room lives for a caller. `DirectLocator` (one URL), `DoorLocator` (a door answers the endpoint and the token) |
| `sessions.py` | `RoomSessions`: one `RoomClient` per room and caller, kept while used, closed when idle |
| `extension.py` | `Rooms` (the configuration the four extensions share) and `KindExtension`, the base of the four |
| `documents.py`, `decks.py`, `spreadsheets.py`, `notebooks.py` | the tools of each kind |
| `__main__.py` | the `loro-sync-mcp-server` command |
