# Rooms

The package root is the generic core: it imports neither Lexical, nor React,
nor Node.

```ts
import { joinRoom } from '@datalayer/loro-sync';

const room = joinRoom({
  url: 'wss://example.org/api/sync',   // the room is at <url>/<kind>/<id>
  kind: 'spreadsheet',                  // 'document' | 'deck' | 'spreadsheet' | 'notebook'
  id: 'workbook-1',
  token: () => fetchToken(),            // a string, or a function called at every connection
  user: { id: 'u-1', name: 'Ada', color: '#8250df', avatarUrl: '…' },
});

await room.whenSynced();
room.doc.getMap('cells').set('A1', 42);
room.doc.commit();                      // sent as the bytes of that commit
room.close();
```

## `joinRoom(options): Room`

| Option | Type | |
| --- | --- | --- |
| `url` | `string` | The server's base URL. |
| `kind` | `Kind` | |
| `id` | `string` | |
| `token` | `string \| (() => string \| Promise<string>)` | Sent as `?token=`. A function is called at each connection, so a token is renewed on reconnect. |
| `user` | `{id, name, color, avatarUrl?}` | Who the local peer is, for presence. |
| `doc` | `LoroDoc` | A document to sync instead of a new one, for example one loaded from a local cache. The server then sends only what it misses. |
| `readOnly` | `boolean` | What the host already knows. The server's `WELCOME` has the last word. |
| `seed` | `(doc: LoroDoc) => void` | Fill a room nobody seeded yet; see [Seeding](#seeding). |
| `connect` | `boolean` | Default `true`. With `false`, call `room.connect()`. |
| `flush` | `'microtask' \| 'frame'` | When local updates leave: at the end of the current task (default) or at the next animation frame. |
| `crossTab` | `boolean` | Also sync with the other tabs of the browser over a `BroadcastChannel`. Default `false`. |
| `presenceThrottleMs` | `number` | Default 50. |
| `presenceTimeoutMs` | `number` | Default 30 000. |
| `pingIntervalMs` | `number` | Default 25 000. |
| `reconnectMinMs`, `reconnectMaxMs` | `number` | Backoff bounds: 250 and 10 000. |
| `WebSocket` | constructor | When the global one is not wanted. |

## `Room`

| Member | |
| --- | --- |
| `kind`, `id` | |
| `doc: LoroDoc` | The document. Edit it and `commit()`. |
| `peerId: string` | The local peer id as a decimal string: the key of its presence. |
| `presence: Presence` | See below. |
| `status` | `'connecting' \| 'connected' \| 'disconnected' \| 'closed'` |
| `synced: boolean` | The room holds what the server holds, and the server what the room holds. |
| `readOnly: boolean` | The server refuses this connection's updates: disable editing. |
| `stats` | Frames and bytes sent and received, snapshots and updates counted. |
| `on(event, listener): () => void` | Events: `status`, `synced`, `readOnly`, `error` (`{code, message, fatal}`). Returns the unsubscribe function. |
| `whenSynced(): Promise<void>` | Resolves at the next `synced` (at once when synced); rejects when the room stops first. |
| `connect()`, `disconnect()` | Go online again, go offline. Local edits made offline are sent at the next sync. |
| `close()` | Leave for good: presence withdrawn, socket closed, nothing left subscribed. |

The room reconnects by itself with exponential backoff, on a lost network,
on a connection that went silent (no frame for two ping intervals) and on
the close codes `1001`, `1012`, `1013`. It stops (`status: 'closed'`, an
`error` with `fatal: true`) on `4001` (`no_token`), `4003` (`refused`),
`4004` and on a `kind_mismatch`.

## Seeding

A `document` and a `notebook` room are seeded by the server. A `deck` and a
`spreadsheet` room start empty: their clients own the schema.

After `SYNC_DONE`, when the document has no `meta` map and the connection
may write, the room calls `seed(doc)`, writes `meta` (`{kind, schema: 1}`)
and commits both as one update. A peer that joins later finds `meta` in what
the server sent: its `seed` is not called. A binding seeds through `seed`,
or itself once `room.synced` is true and its own containers are empty; never
before the sync, when an empty document only means nothing arrived yet.

Two peers that join the same empty room in the same instant can both find it
empty. Write the seed under fixed root names and map keys (no generated
ids, no list pushes): two seeds then merge into the same content, as the two
`meta` writes do.

## Presence

```ts
room.presence.setLocal({ selection: { sheet: 's1', zones: [], active: { col: 0, row: 0 } }, focused: true });
const off = room.presence.subscribe(() => render(room.presence.peers()));
```

| Member | |
| --- | --- |
| `setLocal({selection?, focused?})` | Say where the local peer is. Cheap to call on every move: published at most once per `presenceThrottleMs`, the last value always going out. |
| `setUser(user)`, `getUser()` | |
| `local()` | The local state as last set. |
| `peers(): Collaborator[]` | The others, one entry per user. The local user is never in it. The same array until presence changes. |
| `states(): Map<peerId, PresenceState>` | Every published state by peer, the local one included. |
| `subscribe(listener): () => void` | Told `{added, updated, removed, local}` at each change. |

```ts
type Collaborator<S> = {
  id: string; name: string; color: string; avatarUrl?: string;
  peerIds: string[];          // every tab and device of that user
  selection: S | null;        // of the focused peer, or else the one published last
  focused: boolean;
  peers: { peerId: string; selection: S | null; focused: boolean; at: number }[];
};
```

The package ships no avatar UI. Give the collaborators to the `Collaborators`
component of `@datalayer/primer-addons`:

```tsx
<Collaborators
  collaborators={collaborators.map((c) => ({
    id: c.id, name: c.name, color: c.color, avatarUrl: c.avatarUrl,
    focused: c.focused, detail: c.selection ? `Slide ${c.selection.slide}` : undefined,
  }))}
/>
```

## React: `@datalayer/loro-sync/react`

| Hook | |
| --- | --- |
| `useRoom(options \| null)` | Joins for as long as the component is mounted and `url`, `kind`, `id` stay the same. Returns `{room, status, synced, readOnly, error}` and re-renders when they change. |
| `useRoomState(room)` | The same state, for a room the host owns. |
| `useCollaborators(room)` | `room.presence.peers()`, re-rendering when presence changes. |
| `usePresence(room)` | `{peers, setLocal, getLocal}`. |

## Protocol helpers

Also exported by the root: `KINDS`, `isKind`, `readMeta`, `writeMeta`,
`MessageType`, `CloseCode`, `isFatalCloseCode`, `encodeFrame`, `decodeFrame`,
`encodeError`, `decodeError`, `encodeWelcome`, `decodeWelcome`,
`isEmptyVersion`, `roomUrl`, `parseRoomPath`, `bytesToBase64`,
`base64ToBytes`, the `Presence` class, and the container names
(`META_CONTAINER`, `DOCUMENT_TREE`, `DECK_TREE`, `DECK_COMPONENTS`,
`NOTEBOOK_TREE`, `NOTEBOOK_STATE`).

## The Node relay: `@datalayer/loro-sync/server`

For development and tests. It follows the same contract as the Python
server and keeps rooms in memory.

```ts
import { startRelayServer } from '@datalayer/loro-sync/server';

const server = await startRelayServer({
  port: 0,
  authorize: ({ kind, id, token }) => (token === 'reader' ? { readOnly: true } : {}),
  seed: (doc, kind, id) => {},
});
server.url;                       // ws://localhost:<port>
server.relay.getRoom('deck', 'd1');
await server.close();
```

`new Relay(options).handleConnection(ws, request)` plugs it into an existing
`ws` server.
