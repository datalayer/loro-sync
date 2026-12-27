# Schemas

What each kind keeps in the room's Loro document. The names are the same in
TypeScript and in Python.

Every room: root `LoroMap` `meta` = `{kind, schema: 1}`.

## `document`

Root `LoroTree` `document`: one tree node per Lexical node. The tree has one
root node (the Lexical root); children are in document order. Node data:

| Key | Value |
| --- | --- |
| `elementType` | The Lexical node type (`root`, `paragraph`, `text`, …) |
| `lexical` | The node's Lexical JSON, without children and without key |

The server seeds a new room with an empty Lexical state and exports it as
Lexical JSON (no `__key`).

## `spreadsheet`

The schema of `@datalayer/cells`: maps and lists keyed by stable row and
column ids. Opaque here. The first client seeds the room.

## `deck`

Root `LoroTree` `deck` and root `LoroMap` `components`, owned by
`@datalayer/decks`. Opaque here. The first client seeds the room.

## `notebook`

Root `LoroTree` `notebook` with one root node, and root `LoroMap` `state`
(for example `document_id`).

Root node data:

| Key | Value |
| --- | --- |
| `nbformat`, `nbformat_minor` | numbers |
| `metadata` | `LoroMap` |

The root's children are the cells, in order. Cell node data:

| Key | Value | Cells |
| --- | --- | --- |
| `id` | The nbformat cell id | all |
| `cell_type` | `code` \| `markdown` \| `raw` | all |
| `source` | `LoroText` | all |
| `metadata` | `LoroMap` | all |
| `attachments` | A plain value | markdown, raw, when present |
| `execution_count` | number or null | code |
| `execution_state` | `idle` \| `running`; stored, not exported to nbformat | code |
| `outputs` | `LoroList` of `LoroMap`; a stream output's `text` is a `LoroText` | code |

The server seeds a new room with an empty notebook (one root, no cell).

Text indices: JavaScript counts UTF-16 units, Python Unicode code points. No
index crosses the two here: edits travel as Loro operations, and presence
carries Loro cursors, not offsets.
