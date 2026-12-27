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
| `0x07` | `PING` | both | Anything; echoed in the `PONG`. |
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

## Read-only

A `view` connection's `UPDATE` frames are answered with `ERROR read_only`
and dropped. Its presence still flows both ways. The client learns its
access from `WELCOME` and sends no update.

## Close codes

| Code | Meaning | Client |
| --- | --- | --- |
| `4001` | No token | Stops. |
| `4003` | Refused (also sent after `ERROR kind_mismatch`) | Stops. |
| `4004` | Unknown kind | Stops. |
| `1001` | Server shutting down | Reconnects with backoff. |
| `1012` | Room evicted or restarting | Reconnects. |
| `1013` | Connection too slow for the room | Reconnects. |
| other | Network loss | Reconnects with backoff. |

## Kind and `meta`

Every room has a root `LoroMap` named `meta`: `{kind, schema: 1}`. The server
writes it for the kinds it seeds (`document`, `notebook`). A `deck` or a
`spreadsheet` room starts empty: the first client that syncs and may write
seeds it and writes `meta`. An update whose `meta.kind` disagrees with the
room's is answered with `ERROR kind_mismatch` and close `4003`.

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
