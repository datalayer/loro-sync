# A notebook in its room: `@datalayer/loro-sync/jupyter`

The provider that keeps a JupyterLab shared notebook in its
[room](ROOMS.md), and where that room is on a Jupyter Server or behind a
door.

The notebook itself is not in this package. How a notebook is kept in a Loro
document, the `LoroNotebook` JupyterLab runs on (`ISharedNotebook`) and its
CodeMirror binding are [`@datalayer/nbmodel`](https://github.com/datalayer/nbmodel):
the notebook mapping, which loro-sync uses and which has no sync of its own.
See its [notebook model](https://github.com/datalayer/nbmodel/blob/main/docs/docs/notebook.md)
and its [JupyterLab binding](https://github.com/datalayer/nbmodel/blob/main/docs/docs/jupyter.md).

```ts
import { NotebookModel } from '@jupyterlab/notebook';
import { LoroNotebookProvider, jupyterServerRoom } from '@datalayer/loro-sync/jupyter';
import { LoroNotebook } from '@datalayer/nbmodel/jupyter';

const sharedModel = new LoroNotebook();
const provider = new LoroNotebookProvider({
  notebook: sharedModel,
  user: { id: 'ada', name: 'Ada', color: '#d1242f' },
  room: () => jupyterServerRoom({ baseUrl, path: 'analysis.ipynb', token }),
});
await provider.ready;                       // the notebook holds what its room holds
const model = new NotebookModel({ sharedModel });
model.readOnly = provider.readOnly;         // a viewer does not edit
```

The provider joins the room on the notebook's own Loro document
(`notebook.doc`), and gives the notebook the room's presence
(`notebook.setPresence(room.presence)`): from then on the notebook's
`awareness`, who is in which cell and the carets of the CodeMirror binding
are the room's.

## `LoroNotebookProvider`

| Member | |
| --- | --- |
| `new LoroNotebookProvider({notebook, room, user, connect?, join?})` | `room`: a `NotebookRoomAddress` (`{url, id, token?, readOnly?}`: the room is at `<url>/notebook/<id>`) or a resolver that returns one. `join`: the room's options (flush, presence throttle, reconnection delays). |
| `ready: Promise<void>` | Resolves when the notebook holds what the room holds; rejects when the room cannot be found or joined. |
| `status`, `synced`, `readOnly`, `error`, `room` | `readOnly` is what the server's welcome says: `view` access. |
| `on('status' \| 'synced' \| 'readOnly' \| 'error', fn): () => void` | |
| `connect()`, `dispose()` | The room reconnects by itself. `dispose()` withdraws the presence and closes; the notebook keeps what it holds. |

The first load is one snapshot, imported while the notebook is suspended and
read once: the notebook tells one change for all its cells.

Where the room is:

| | |
| --- | --- |
| `jupyterServerRoom({baseUrl, path, token?, wsUrl?, fetch?})` | A Jupyter server with `jupyter-server-nbmodel` and its Loro backend: `PUT /api/loro/session/{path}` answers the room, at `/api/loro/ws/notebook/{roomId}`. |
| `roomOfDoor(answer, {id, origin, token?})` | The room a door answered: `{endpoint, kind, token, access}`. `access: 'view'` makes it read-only. |
| `doorRoom({doorUrl, id, fetchDoor})` | A resolver that asks a door when the provider connects, and again for a token at each reconnection. |

## Speed

Measured by `__tests__/vitest/jupyter-provider.test.ts` on a 1,000-cell
notebook (272 KiB snapshot):

| | |
| --- | --- |
| Open through the provider and a local relay | 26 ms, 3 frames sent, 4 received: nothing per cell |

What the notebook itself costs (a keystroke, a cell inserted or moved, a
remote change) is measured in `@datalayer/nbmodel`.
