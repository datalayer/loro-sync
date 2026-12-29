# Protocol

One WebSocket per room, at `<base>/<kind>/<id>?token=<token>`. Kinds:
`document`, `deck`, `spreadsheet`, `notebook`. Every frame is binary: byte 0
is the type, the rest is the payload. There are no text frames and no JSON
but in `WELCOME` and `ERROR`.

| Type | Name | Direction | Payload |
| --- | --- | --- | --- |
| `0x01` | `SYNC_REQUEST` | client → server | The client's encoded version vector. Empty when it has nothing (the one byte `0x00` is read as empty too). |
| `0x02` | `SYNC_SNAPSHOT` | server → client | A full Loro snapshot, the answer to an empty `SYNC_REQUEST`. Never a shallow snapshot. |
| `0x03` | `UPDATE` | both | Loro update bytes. |
| `0x04` | `SYNC_DONE` | server → client | The server's encoded version vector, after the snapshot or the catch-up update. |
| `0x05` | `PRESENCE` | both | `EphemeralStore` encoded bytes. |
| `0x06` | `PRESENCE_REQUEST` | client → server | Empty. Answered with a `PRESENCE` frame of everyone. |
| `0x07` | `PING` | both | Anything; echoed in the `PONG`. The server answers once the `UPDATE` frames received before it on that connection are imported. |
| `0x08` | `PONG` | both | |
| `0x09` | `ERROR` | server → client | UTF-8 JSON `{"code", "message"}`. Codes: `read_only`, `kind_mismatch`, `invalid`. |
| `0x0A` | `WELCOME` | server → client | UTF-8 JSON `{"access": "update" \| "view", "kind": "<kind>"}`. The first frame of a connection, sent again when the access changes. |

## Handshake

1. The server sends `WELCOME`. With `access: "view"` the room is read-only at once.
2. The client sends `SYNC_REQUEST` with its version vector, `PRESENCE_REQUEST`, and its own presence.
3. The server answers an empty vector with `SYNC_SNAPSHOT`, a non-empty one with an `UPDATE` holding only what the client misses, then `SYNC_DONE` with its own vector.
4. The client sends one `UPDATE` with what the server lacks (nothing when it lacks nothing, or when the connection is read-only) and is `synced`.
5. From then on each side sends `UPDATE` frames for its own changes; the server relays a peer's frame to the others as it came.

A reconnect is the same exchange: the client has a document, so step 3 is an
update of the gap, never the document again.

## Confirmation of local edits

A client is `pending` from a local edit until the server confirmed it holds
every local edit made so far: what an editor shows as unsaved. After the
`UPDATE` frames of a flush (or of the handshake's step 4) it sends a `PING`
whose payload is a 4-byte big-endian number; the server answers in order,
after importing what came before, with a `PONG` carrying it back. One such
`PING` is in flight at a time: edits sent meanwhile ask again when its `PONG`
comes, so a burst of typing costs two `PING` frames, not one per keystroke. A
lost connection drops the confirmation awaited; the next handshake asks again.
A read-only connection is never `pending`.

## Read-only

A `view` connection's `UPDATE` frames are answered with `ERROR read_only`
and dropped. Its presence still flows both ways. The client learns its
access from `WELCOME` and sends no update.

## Close codes

| Code | Meaning | Client |
| --- | --- | --- |
| `4001` | No token | Stops. |
| `4003` | Refused: the token is unknown or expired, access was revoked (also sent after `ERROR kind_mismatch`) | Renews its token once and retries, when it can; else stops. |
| `4004` | Unknown kind | Stops. |
| `4009` | Open elsewhere: the room cannot be joined while another one that excludes it is open (a notebook open in another collaboration mode) | Reconnects with backoff until the other room empties. |
| `1008` | The token expired or was revoked while connected | Renews its token once and retries, when it can; else reconnects with the token it has, which the server then refuses (`4003`). |
| `1001` | Server shutting down | Reconnects with backoff. |
| `1012` | Room evicted or restarting | Reconnects. |
| `1013` | Connection too slow for the room | Reconnects. |
| other | Network loss | Reconnects with backoff. |

The server itself closes with `4001`, `4003`, `4004`, `1001`, `1012` and
`1013`. `1008` and `4009` are a host's: it closes a live connection with
`RoomServer.close_connection(connection, code, reason)`, and refuses a new
one by raising `ConnectionRefused(code, reason)` from its admission callback
(the Node relay: from `authorize`).

### Token renewal

A room token usually lives an hour. A client is given either a token or
what gives one (a function in TypeScript, a callable in Python):

- A token: sent at every connection. `4003` is final.
- What gives one: asked before the first connection; the token is kept and
  sent again at every reconnection, so a restart (`1012`) or a network loss
  costs no call. On `1008` or `4003` it is asked again, once, and the client
  reconnects at once with the new token. If that connection is closed with
  `1008` or `4003` before it synced, the client stops and tells the error.
  Once it synced, the next refusal renews again.

Both clients keep the code and reason the last connection ended with
(`room.lastClose`, `client.last_close`), so a host can tell a restart from a
refusal or from a room open elsewhere.

## Kind and `meta`

Every room has a root `LoroMap` named `meta`: `{kind, schema: 1}`. The server
writes it for the kinds it seeds (`document`, `notebook`). A `deck` or a
`spreadsheet` room starts empty: the first client that syncs and may write
seeds it and writes `meta`. An update whose `meta.kind` disagrees with the
room's is answered with `ERROR kind_mismatch` and close `4003`.

A server may add one key to `meta`: `join`, a counter. It writes it (commit
origin `sync-join`) when the room's history has more than a few concurrent
heads (8 by default: `join_heads` in Python, `joinHeads` in the Node relay),
which happens when many peers edit at once. The change follows every head,
so the next edit of each peer names one predecessor and not one per peer:
updates keep the size of the edit however many peers there are. It reaches
the clients as an ordinary `UPDATE` and says nothing about the content.

## Many updates at once

The frames do not change with load; what a receiver does with them does.
The server imports the `UPDATE` frames that arrive in one turn of its event
loop in one pass over the document. What one peer sent is relayed as it
came, to every other synced connection, once. What several peers sent in
that turn leaves as one `UPDATE`, exported once from the version before the
burst and sent to every synced connection, its authors included: a
connection gets one frame per burst, not one per edit, and importing what
it already holds changes nothing. A client imports the frames its socket
gives together in one pass too. A burst of N updates costs one import, not N: an
import against many concurrent heads is the expensive operation in Loro.

## Presence

One `EphemeralStore` per room. The key is the peer id as a decimal string,
the value:

```json
{
  "user": {"id": "…", "name": "…", "color": "…", "avatarUrl": "…"},
  "kind": "document",
  "selection": null,
  "focused": true,
  "at": 1735290000000
}
```

`selection` by kind:

| Kind | Selection |
| --- | --- |
| `document` | `{anchor, focus}`: two base64 strings, each a point in the document tree (see [Lexical](LEXICAL.md#selections)) |
| `spreadsheet` | `{sheet, zones, active, editing?}`, as `@datalayer/cells` defines them |
| `deck` | `{slide: <slide id>, path?}`; `path` is relative to the slide, for example `["items", 2, "detail"]` |
| `notebook` | `{cell: <cell id>, anchor?, focus?}`; `anchor` and `focus` are base64 encoded Loro cursors on the cell's source text |

An entry expires 30 seconds after it was last published. A client publishes
its state again every 10 seconds, withdraws it when it leaves, and the
server removes the entries of a connection that closed.

The store is last-writer-wins on a millisecond clock: of two writes of one
key in the same millisecond, the others keep the first. Both clients take
care of it: a write that follows another in the same millisecond waits for
the next one, a later value replaces the one waiting, and a lone write is
published at once. The last value written is always the one the others end
with.
