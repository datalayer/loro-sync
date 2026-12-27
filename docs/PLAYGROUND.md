# Playground and development

## Run it

```bash
pip install -e .            # the Python room server
npm run dev                 # loro-sync-ws-server on 3002 and the playground on http://localhost:3000
```

`npm run dev:node` does the same with the Node relay instead of the Python
server, with nothing to install in Python.

The playground has one tab per kind, each with two panes that are two peers
of the room `ws://localhost:3002/<kind>/<id>`:

| Tab | What it shows |
| --- | --- |
| Document | Two Lexical editors with each other's carets and selections |
| Notebook | Two cell lists over the notebook model of `@datalayer/nbmodel`: edit, add, move, delete, a simulated run, who is in which cell |
| Deck, Spreadsheet | The raw room: the document as JSON and the presence, and a field to publish a selection |

The address bar sets it up: `?room=<id>`, `?ws=<base url>`, `?panes=1` (open
the page twice instead), `#notebook` for the tab.

### The MCP tools menu

```bash
pip install -e ".[mcp]"
npm run server:py:mcp       # loro-sync-mcp-server on http://localhost:3001/mcp, rooms at ws://localhost:3002
```

Open the playground with `?mcp` (`http://localhost:3000/?mcp#document`): each
tab gets a menu of the [MCP server](MCP.md)'s tools for its kind. The menu
connects to `http://localhost:3001/mcp?only=<toolset>` (`documents`,
`notebooks-loro`, `decks`, `spreadsheets`), lists the tools, and calls the
chosen one with `room_id` set to the playground's room. Required arguments
are asked; optional ones are left out, so an insert without `index` appends.
The result shown is the call's `structuredContent.result`, or the tool's
message when it failed (`isError`). The server joins the room as a peer:
what a tool writes shows in both panes, with the agent in the room's
presence. `?mcp=http://host:port/mcp` points the menu at another server.

A deck or a spreadsheet room is empty until its editor seeds it, and the
playground's inspector does not: their tools answer that the room is empty.

## Scripts

| Script | |
| --- | --- |
| `npm run dev` | Python room server and Vite |
| `npm run dev:node` | Node relay and Vite |
| `npm run server:py` | `loro-sync-ws-server --host localhost --port 3002 --store .loro-sync` |
| `npm run server:node` | The Node relay on 3002 |
| `npm run server:py:mcp` | `loro-sync-mcp-server` on 3001, for the MCP tools menu |
| `npm run vite` | The playground alone |
| `npm run test:js` | vitest (core, relay, notebook, Lexical binding, costs) then jest |
| `npm run test:py` | pytest |
| `npm run build:lib` | `tsc` into `lib` |

## Layout

| Path | |
| --- | --- |
| `src/core` | Protocol, room, presence: the package root |
| `src/lexical` | `./lexical` |
| `src/jupyter` | `./jupyter`, a notebook in its room |
| `src/react` | `./react` |
| `src/server` | `./server`, the Node relay |
| `src/example`, `src/demo.tsx` | The playground |
| `loro_sync`, `tests` | The Python package |
| `__tests__/vitest` | Tests run in Node |
| `__tests__/test_*.ts` | Tests run in jsdom |
