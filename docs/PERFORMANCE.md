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
| A relayed update | The server forwards the frame it received, without decoding or encoding it again, to every other peer, once. The Python server sends the updates several peers made in one turn of its event loop as one update, encoded once for all connections: one frame per burst, not one per edit. |
| A burst of updates | The updates a server or a client receives in one turn of its event loop are imported together, in one pass (`import_batch` / `importBatch`), not one by one. The busier a room, the larger the batches. |
| Many peers editing at once | An update names the heads its author knew: with N peers typing at once that is N of them in every update, and bytes and import time grow with N for every edit. The server writes one small change that follows all the heads when there are more than 8 (`meta.join`), so an update keeps the size of the edit. |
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
reconnect receives a snapshot, when presence moves are not throttled, or
when an update grows with the number of peers typing at once.

With many peers (`tests/test_fanout.py` holds the bounds; the times are
[jupyter-rtc-test](https://github.com/datalayer/jupyter-rtc-test)'s stress
scenario where every client types in one cell, 10 characters each, 2 per
round, on one laptop, server and clients in one Python process):

| Clients typing at once | One import per update, no join | Imports in one pass, heads joined |
| --- | --- | --- |
| 50: time for all to agree, all rounds | 7.2 s | 0.5 s |
| 50: an update on the wire | 315 bytes | 96 bytes |
| 100: time for all to agree, all rounds | 86 s | 2.1 s |
| 100: an update on the wire | 540 bytes | 96 bytes |
| 100: peak memory of the process | 1.2 GiB | 180 MiB |

## For bindings

- Commit once per user action; group related changes (`model.transact` in
  the notebook model).
- Do not call `doc.export` or `doc.toJSON()` on a change event: read the
  event's diff.
- Call `presence.setLocal` as often as the selection moves; do not throttle
  it again.
- Keep stream outputs as text appends (`appendOutput` does): a long output
  is sent as what was printed since the last append.
