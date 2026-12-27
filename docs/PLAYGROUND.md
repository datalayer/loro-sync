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
| Notebook | Two cell lists over the notebook model: edit, add, move, delete, a simulated run, who is in which cell |
| Deck, Spreadsheet | The raw room: the document as JSON and the presence, and a field to publish a selection |

The address bar sets it up: `?room=<id>`, `?ws=<base url>`, `?panes=1` (open
the page twice instead), `#notebook` for the tab. `?mcp=<url>` shows the MCP
tools menu on the document tab; start that server with `npm run server:py:mcp`.

## Scripts

| Script | |
| --- | --- |
| `npm run dev` | Python room server and Vite |
| `npm run dev:node` | Node relay and Vite |
| `npm run server:py` | `loro-sync-ws-server --host localhost --port 3002 --store .loro-sync` |
| `npm run server:node` | The Node relay on 3002 |
| `npm run vite` | The playground alone |
| `npm run test:js` | vitest (core, relay, notebook, Lexical binding, costs) then jest |
| `npm run test:py` | pytest |
| `npm run build:lib` | `tsc` into `lib` |

## Layout

| Path | |
| --- | --- |
| `src/core` | Protocol, room, presence: the package root |
| `src/lexical` | `./lexical` |
| `src/notebook` | `./notebook` |
| `src/react` | `./react` |
| `src/server` | `./server`, the Node relay |
| `src/example`, `src/demo.tsx` | The playground |
| `loro_sync`, `tests` | The Python package |
| `__tests__/vitest` | Tests run in Node |
| `__tests__/test_*.ts` | Tests run in jsdom |
