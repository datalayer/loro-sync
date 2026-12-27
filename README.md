[![Datalayer](https://images.datalayer.io/legacy/datalayer-25.svg)](https://datalayer.ai)

[![Become a Sponsor](https://img.shields.io/static/v1?label=Become%20a%20Sponsor&message=%E2%9D%A4&logo=GitHub&style=flat&color=1ABC9C)](https://github.com/sponsors/datalayer)

# 🦜 Loro Sync

Real-time sync of [Loro](https://github.com/loro-dev/loro) CRDT documents,
for several kinds of structure: documents, decks, spreadsheets and
notebooks. One protocol, one room API, one presence model, in TypeScript
(`@datalayer/loro-sync`) and in Python (`loro-sync`).

- **Rooms**: `joinRoom` gives a `LoroDoc` kept in sync with a server, with
  reconnection, catch-up by version vector, token renewal and a read-only mode.
- **Presence**: who is in the room and where, per room, throttled.
- **Kinds**: a Lexical binding for documents; notebooks on the notebook
  mapping of [nbmodel](https://github.com/datalayer/nbmodel); decks and spreadsheets bring their own schema.
- **Fast**: binary frames, the bytes of each edit and nothing more, no work
  per keystroke that grows with the document. See [Performance](docs/PERFORMANCE.md).

## Install

```bash
npm install @datalayer/loro-sync
pip install loro-sync
```

## A room

```ts
import { joinRoom } from '@datalayer/loro-sync';

const room = joinRoom({
  url: 'ws://localhost:3002',
  kind: 'spreadsheet',            // 'document' | 'deck' | 'spreadsheet' | 'notebook'
  id: 'workbook-1',
  token: () => fetchToken(),      // asked when a token is needed, again once when it is refused
  user: { id: 'u-1', name: 'Ada', color: '#8250df' },
});

await room.whenSynced();
room.doc.getMap('cells').set('A1', 42);
room.doc.commit();

room.presence.setLocal({ selection: { sheet: 's1', zones: [], active: { col: 0, row: 0 } }, focused: true });
room.presence.subscribe(() => console.log(room.presence.peers()));

room.on('readOnly', (readOnly) => setEditable(!readOnly));
room.close();
```

The room is at `<url>/<kind>/<id>?token=<token>`. See [Rooms](docs/ROOMS.md).

## Entry points

| Import | What it is | Needs |
| --- | --- | --- |
| `@datalayer/loro-sync` | Rooms, presence, protocol, kinds | `loro-crdt` |
| `@datalayer/loro-sync/lexical` | A Lexical editor over a document room | Lexical, React |
| `@datalayer/loro-sync/jupyter` | `LoroNotebookProvider`: a JupyterLab shared notebook of `@datalayer/nbmodel` kept in its room | `@datalayer/nbmodel` |
| `@datalayer/loro-sync/react` | `useRoom`, `useRoomState`, `usePresence`, `useCollaborators`, `useOwnPeers` | React |
| `@datalayer/loro-sync/server` | A Node relay for development and tests | Node, `ws` |

The root imports neither Lexical, nor React, nor Node.

## A document

```tsx
import { LoroCollaborationPlugin } from '@datalayer/loro-sync/lexical';
import { useRoom } from '@datalayer/loro-sync/react';

const { room } = useRoom({ url, kind: 'document', id, token, user });

<LexicalComposer initialConfig={{ namespace: 'doc', nodes, editorState: null, onError }}>
  <RichTextPlugin contentEditable={<ContentEditable />} ErrorBoundary={LexicalErrorBoundary} />
  <LoroCollaborationPlugin room={room} shouldBootstrap initialEditorState={seed} />
</LexicalComposer>
```

See [Lexical](docs/LEXICAL.md).

## A notebook

How a notebook is kept in a Loro document is [nbmodel](https://github.com/datalayer/nbmodel)'s: the notebook
mapping (nbformat to and from Loro), which this package depends on and which
has no sync of its own. A notebook room is a room whose document that model
reads and edits.

```ts
import { joinRoom } from '@datalayer/loro-sync';
import { NotebookModel } from '@datalayer/nbmodel';

const room = joinRoom({ url, kind: 'notebook', id, token, user });
await room.whenSynced();
const notebook = new NotebookModel(room.doc);

const cell = notebook.insertCell({ cell_type: 'code', source: 'print(1)' });
cell.spliceSource(6, 1, '2');
cell.appendOutput({ output_type: 'stream', name: 'stdout', text: '2\n' });
notebook.subscribe(({ origin, changes }) => {});
notebook.toJSON();              // nbformat
```

See nbmodel's [notebook model](https://github.com/datalayer/nbmodel/blob/main/docs/docs/notebook.md), and
[a notebook in its room](docs/JUPYTER.md) for JupyterLab.

## Kinds and schemas

| Kind | In the Loro document | Seeded by |
| --- | --- | --- |
| `document` | `LoroTree` `document`, one node per Lexical node | the server |
| `notebook` | `LoroTree` `notebook` (a root, its children the cells) and `LoroMap` `state` | the server |
| `deck` | `LoroTree` `deck` and `LoroMap` `components` (`@datalayer/decks`) | the first client |
| `spreadsheet` | The `@datalayer/cells` schema | the first client |

Every room has a `LoroMap` `meta`: `{kind, schema: 1}`. See [Schemas](docs/SCHEMAS.md).

## Protocol

Binary WebSocket frames, one type byte then the payload: `SYNC_REQUEST`,
`SYNC_SNAPSHOT`, `UPDATE`, `SYNC_DONE`, `PRESENCE`, `PRESENCE_REQUEST`,
`PING`, `PONG`, `ERROR`, `WELCOME`. A client says what it has with a version
vector and receives only what it misses. See [Protocol](docs/PROTOCOL.md).

## Presence

Each peer publishes `{user, kind, selection, focused, at}`. `selection`
depends on the kind: two points in a document, a zone in a spreadsheet, a
slide in a deck, a cell in a notebook. `room.presence.peers()` gives the
others, one entry per user (the local user left out, whatever its tabs), for the `Collaborators` component of
`@datalayer/primer-addons`. See [Rooms](docs/ROOMS.md#presence).

## Python

```bash
loro-sync-ws-server --host localhost --port 3002 --store .loro-sync
```

serves every kind at `ws://localhost:3002/<kind>/<id>` and keeps rooms in
`.loro-sync/<kind>/<id>.loro`. The package also has the room server as a
library (`RoomServer`), an asyncio client (`RoomClient`), a model for each
kind (`DocumentModel`, `DeckModel`, `SpreadsheetModel`, and `NotebookModel`
of `nbmodel` for notebooks) and an MCP server whose tools edit rooms with the people in them
(`loro-sync-mcp-server`). See [Python](docs/PYTHON.md) and [MCP](docs/MCP.md).

```python
from loro_sync import RoomClient
from nbmodel import NotebookModel

async with RoomClient("ws://localhost:3002", "notebook", "nb-1") as client:
    notebook = NotebookModel(client.doc)
    notebook.add_code_cell("print('hello')")
    await client.flush()
```

## Playground

```bash
pip install -e .
npm run dev          # http://localhost:3000
```

Four tabs, one per kind, each with two peers side by side. `npm run dev:node`
uses the Node relay instead of the Python server. See [Playground](docs/PLAYGROUND.md).

## Tests

```bash
npm run test:js      # vitest, then jest
npm run test:py      # pytest
```

## License

MIT
