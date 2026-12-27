# Performance

Speed is a requirement of the design, not a tuning step. What the transport
does, and what it never does:

| | |
| --- | --- |
| Frames | Binary. Loro bytes are sent as they are, after one type byte. No JSON, no number arrays, no base64. |
| A local edit | The room subscribes to the document's local updates and sends the bytes Loro produced for the commit. It never exports the document, a snapshot or a diff per edit. |
| Several commits in one task | Exported once from the version before the first of them, sent as one frame. With `flush: 'frame'`, once per animation frame. |
| A reconnect | The client sends its version vector; the server answers with the updates since, the client with what the server lacks. The document does not travel again. |
| A first join | One full snapshot. The Node relay keeps it between joins until the room changes. |
| A relayed update | The server forwards the frame it received, without decoding or encoding it again. |
| Presence | One `EphemeralStore` per room, never a global one. `setLocal` keeps the value and publishes at most once per 50 ms; only the local entry is encoded. `peers()` is cached until presence changes. |
| Per keystroke | Nothing proportional to the size of the document: one array push, one frame allocation of the size of the edit, one version vector read. |

## Measured

`__tests__/vitest/perf.test.ts` measures these against the Node relay
(Node 22, one laptop; the numbers move with the machine, the ratios do not):

| | |
| --- | --- |
| A keystroke in a 1 KB document | about 22 µs from commit to socket, 89 bytes |
| A keystroke in a 1 MB document | about 20 µs, 91 bytes |
| A reconnect to the 1 MB document, with edits on both sides | 123 bytes sent, 173 received, about 11 ms |
| A first join of the 1 MB document | one snapshot, about 8 ms |
| 1000 selection moves in a row | 2 presence frames, about 1 µs per `setLocal` |
| Reading the version vector (`oplogVersion`) | about 0.5 µs |
| Exporting two commits from a version vector in a 240 000 character document | about 18 µs |

The test fails when a keystroke's frame grows with the document, when a
reconnect receives a snapshot, or when presence moves are not throttled.

## For bindings

- Commit once per user action; group related changes (`model.transact` in
  the notebook model).
- Do not call `doc.export` or `doc.toJSON()` on a change event: read the
  event's diff.
- Call `presence.setLocal` as often as the selection moves; do not throttle
  it again.
- Keep stream outputs as text appends (`appendOutput` does): a long output
  is sent as what was printed since the last append.
